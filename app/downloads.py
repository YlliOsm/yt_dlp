from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import shutil
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import aiofiles
import httpx
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from yt_dlp import DownloadError, YoutubeDL

from app.config import Settings
from app.media import CuratedPlaylist, StreamSelection, sanitize_filename

ProgressCallback = Callable[..., None]


@dataclass(slots=True)
class PreparedDownload:
    filename: str
    path: Path
    content_type: str
    filesize: int | None
    mode: str = "file"


@dataclass(slots=True)
class PreparedPlaylistArchive:
    download: PreparedDownload
    item_count: int
    skipped_count: int


@dataclass(slots=True)
class PlaylistBatchResult:
    item_count: int
    skipped_count: int


def cleanup_prepared_downloads(settings: Settings) -> None:
    directory = _prepared_download_dir(settings)
    if not directory.exists():
        return

    cutoff = time.time() - settings.prepared_file_ttl_seconds
    for path in directory.iterdir():
        try:
            modified_at = path.stat().st_mtime
        except FileNotFoundError:
            continue
        if modified_at < cutoff:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()


async def prepare_selection_download(
    selection: StreamSelection,
    settings: Settings,
    progress_callback: ProgressCallback | None = None,
) -> PreparedDownload:
    cleanup_prepared_downloads(settings)
    target_path = _prepared_download_path(selection, settings)
    part_path = target_path.with_name(f"{target_path.name}.part")

    with contextlib.suppress(FileNotFoundError):
        part_path.unlink()
    with contextlib.suppress(FileNotFoundError):
        target_path.unlink()

    try:
        if selection.mode == "mux":
            _notify_progress(progress_callback, status="muxing", stage_label="Merging")
            await _prepare_muxed_download(selection, part_path)
        else:
            _notify_progress(progress_callback, status="downloading", stage_label="Downloading")
            await _prepare_remote_download(selection, part_path, settings.stream_chunk_size, progress_callback)

        part_path.replace(target_path)
        filesize = target_path.stat().st_size
        return PreparedDownload(
            filename=selection.filename,
            path=target_path,
            content_type=selection.content_type,
            filesize=filesize,
        )
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            part_path.unlink()
        with contextlib.suppress(FileNotFoundError):
            target_path.unlink()
        raise


def prepare_playlist_archive(
    source_url: str,
    playlist: CuratedPlaylist,
    option_id: str,
    settings: Settings,
    progress_callback: ProgressCallback | None = None,
) -> PreparedPlaylistArchive:
    cleanup_prepared_downloads(settings)
    archive_filename = f"{sanitize_filename(playlist.title)}.zip"
    target_path = _prepared_archive_path(archive_filename, settings)
    part_path = target_path.with_name(f"{target_path.name}.part")
    work_dir = _prepared_playlist_work_dir(settings)
    total_items = len(playlist.entries)

    with contextlib.suppress(FileNotFoundError):
        part_path.unlink()
    with contextlib.suppress(FileNotFoundError):
        target_path.unlink()
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        _notify_progress(
            progress_callback,
            status="downloading",
            stage_label="Downloading",
            items_completed=0,
            items_total=total_items,
            progress_percent=0.0,
        )
        batch_result = _download_playlist_batch(
            source_url,
            playlist,
            option_id,
            work_dir,
            settings,
            progress_callback,
        )
        downloaded_files = _playlist_downloaded_files(work_dir)
        if not downloaded_files:
            raise RuntimeError("No playlist items could be prepared for the selected format.")

        with zipfile.ZipFile(part_path, mode="w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for index, path in enumerate(downloaded_files, start=1):
                archive.write(path, path.name)
                _notify_progress(
                    progress_callback,
                    status="zipping",
                    stage_label="Building ZIP",
                    items_completed=min(index, batch_result.item_count),
                    items_total=total_items,
                    progress_percent=_item_progress(batch_result.item_count, total_items),
                )

        part_path.replace(target_path)
        filesize = target_path.stat().st_size
        return PreparedPlaylistArchive(
            download=PreparedDownload(
                filename=archive_filename,
                path=target_path,
                content_type="application/zip",
                filesize=filesize,
            ),
            item_count=batch_result.item_count,
            skipped_count=batch_result.skipped_count,
        )
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            part_path.unlink()
        with contextlib.suppress(FileNotFoundError):
            target_path.unlink()
        raise
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def build_prepared_download_response(
    prepared: PreparedDownload,
    after_send: Callable[[], None] | None = None,
) -> FileResponse:
    headers = {
        "Content-Disposition": _content_disposition(prepared.filename),
    }
    if prepared.filesize is not None:
        headers["Content-Length"] = str(prepared.filesize)

    return FileResponse(
        prepared.path,
        media_type=prepared.content_type,
        headers=headers,
        background=BackgroundTask(_cleanup_prepared_file, prepared.path, after_send),
    )


def build_direct_download_response(
    selection: StreamSelection,
    chunk_size: int,
    after_send: Callable[[], None] | None = None,
    on_error: Callable[[str], None] | None = None,
) -> StreamingResponse:
    headers = {
        "Content-Disposition": _content_disposition(selection.filename),
    }
    return StreamingResponse(
        _iter_direct_file(selection, chunk_size, after_send=after_send, on_error=on_error),
        media_type=selection.content_type,
        headers=headers,
    )


def build_redirect_download_response(
    selection: StreamSelection,
    after_redirect: Callable[[], None] | None = None,
) -> RedirectResponse:
    if after_redirect is not None:
        after_redirect()
    return RedirectResponse(selection.primary_url, status_code=307)


async def _prepare_remote_download(
    selection: StreamSelection,
    destination: Path,
    chunk_size: int,
    progress_callback: ProgressCallback | None = None,
) -> None:
    # Use larger chunk size for better performance (default 1MB -> 4MB)
    effective_chunk_size = max(chunk_size, 4 * 1024 * 1024)
    timeout = httpx.Timeout(connect=30.0, read=None, write=None, pool=None)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        async with client.stream(
            "GET",
            selection.primary_url,
            headers=_filter_remote_headers(selection.primary_headers),
        ) as response:
            response.raise_for_status()
            total = _safe_int(response.headers.get("content-length"))
            downloaded = 0
            async with aiofiles.open(destination, "wb") as file_handle:
                async for chunk in response.aiter_bytes(chunk_size=effective_chunk_size):
                    if not chunk:
                        continue
                    await file_handle.write(chunk)
                    downloaded += len(chunk)
                    # Only notify progress every 256KB to reduce overhead
                    if downloaded % (256 * 1024) < chunk_size:
                        _notify_progress(
                            progress_callback,
                            status="downloading",
                            stage_label="Downloading",
                            bytes_downloaded=downloaded,
                            bytes_total=total,
                            progress_percent=_byte_progress(downloaded, total),
                        )


async def _prepare_muxed_download(selection: StreamSelection, destination: Path) -> None:
    if selection.secondary_url is None:
        raise RuntimeError("Muxed download is missing the audio stream URL.")

    command = _build_ffmpeg_command(selection, destination)
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )

    stderr_output = await process.stderr.read()
    return_code = await process.wait()
    if return_code != 0:
        error_text = stderr_output.decode("utf-8", errors="ignore").strip() or "ffmpeg failed"
        raise RuntimeError(error_text)


async def _iter_direct_file(
    selection: StreamSelection,
    chunk_size: int,
    after_send: Callable[[], None] | None = None,
    on_error: Callable[[str], None] | None = None,
):
    # Use larger chunk size for better streaming performance
    effective_chunk_size = max(chunk_size, 4 * 1024 * 1024)
    timeout = httpx.Timeout(connect=30.0, read=None, write=None, pool=None)
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
            async with client.stream(
                "GET",
                selection.primary_url,
                headers=_filter_remote_headers(selection.primary_headers),
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=effective_chunk_size):
                    if chunk:
                        yield chunk
    except Exception as exc:
        if on_error is not None:
            on_error(str(exc))
        raise
    else:
        if after_send is not None:
            after_send()


def _build_ffmpeg_command(selection: StreamSelection, destination: Path) -> list[str]:
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    command.extend(_headers_args(selection.primary_headers))
    command.extend(["-i", selection.primary_url])
    command.extend(_headers_args(selection.secondary_headers or {}))
    command.extend(["-i", selection.secondary_url or ""])
    command.extend(["-map", "0:v:0", "-map", "1:a:0", "-c", "copy"])

    if selection.ext == "mp4":
        command.extend(["-movflags", "+faststart", "-f", "mp4"])
    elif selection.ext == "webm":
        command.extend(["-f", "webm"])
    else:
        command.extend(["-f", "matroska"])

    command.append(os.fspath(destination))
    return command


def _prepared_download_dir(settings: Settings) -> Path:
    directory = settings.tmp_dir / "downloads"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _prepared_download_path(selection: StreamSelection, settings: Settings) -> Path:
    directory = _prepared_download_dir(settings)
    suffix = Path(selection.filename).suffix or ".bin"
    return directory / f"{secrets.token_hex(12)}{suffix}"


def _prepared_archive_path(filename: str, settings: Settings) -> Path:
    directory = _prepared_download_dir(settings)
    stem = sanitize_filename(Path(filename).stem)
    return directory / f"{secrets.token_hex(12)}-{stem}.zip"


def _prepared_playlist_work_dir(settings: Settings) -> Path:
    directory = _prepared_download_dir(settings)
    return directory / f"playlist-{secrets.token_hex(12)}"


def _cleanup_prepared_file(path: Path, after_send: Callable[[], None] | None = None) -> None:
    with contextlib.suppress(FileNotFoundError, PermissionError):
        path.unlink()
    if after_send is not None:
        after_send()


def _download_playlist_batch(
    source_url: str,
    playlist: CuratedPlaylist,
    option_id: str,
    destination_dir: Path,
    settings: Settings,
    progress_callback: ProgressCallback | None = None,
) -> PlaylistBatchResult:
    total_items = len(playlist.entries)
    completed_indexes: set[int] = set()

    def progress_hook(data: dict) -> None:
        status = str(data.get("status") or "")
        info = data.get("info_dict") or {}
        playlist_index = _safe_int(info.get("playlist_index"))
        completed_count = len(completed_indexes)

        if status == "downloading":
            downloaded = _safe_int(data.get("downloaded_bytes"))
            total = _safe_int(data.get("total_bytes")) or _safe_int(data.get("total_bytes_estimate"))
            base_completed = completed_count
            if playlist_index is not None:
                base_completed = max(base_completed, max(playlist_index - 1, 0))
            file_progress = (downloaded / total) if downloaded is not None and total else 0.0
            overall = round(((base_completed + file_progress) / total_items) * 100, 2) if total_items else None
            _notify_progress(
                progress_callback,
                status="downloading",
                stage_label="Downloading",
                items_completed=completed_count,
                items_total=total_items,
                bytes_downloaded=downloaded,
                bytes_total=total,
                progress_percent=overall,
            )
            return

        if status == "finished" and playlist_index is not None:
            completed_indexes.add(playlist_index)
            _notify_progress(
                progress_callback,
                status="downloading",
                stage_label="Downloading",
                items_completed=len(completed_indexes),
                items_total=total_items,
                bytes_downloaded=None,
                bytes_total=None,
                progress_percent=_item_progress(len(completed_indexes), total_items),
            )

    def postprocessor_hook(data: dict) -> None:
        info = data.get("info_dict") or {}
        if _safe_int(info.get("playlist_index")) is None:
            return
        _notify_progress(
            progress_callback,
            status="muxing",
            stage_label="Merging",
            items_completed=len(completed_indexes),
            items_total=total_items,
            progress_percent=_item_progress(len(completed_indexes), total_items),
        )

    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "noplaylist": False,
        "cachedir": str(settings.cache_dir),
        "paths": {
            "home": str(destination_dir),
            "temp": str(destination_dir),
        },
        "outtmpl": "%(playlist_index)03d - %(title).120B [%(id)s].%(ext)s",
        "format": _playlist_format_selector(option_id),
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
        "concurrent_fragment_downloads": 4,
        "restrictfilenames": False,
    }

    try:
        with YoutubeDL(options) as ydl:
            ydl.download([source_url])
    except DownloadError as exc:
        raise RuntimeError(str(exc)) from exc

    downloaded_files = _playlist_downloaded_files(destination_dir)
    item_count = len(downloaded_files)
    skipped_count = max(total_items - item_count, 0)
    return PlaylistBatchResult(item_count=item_count, skipped_count=skipped_count)


def _playlist_downloaded_files(directory: Path) -> list[Path]:
    excluded_suffixes = {".part", ".tmp", ".ytdl"}
    return sorted(
        [
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() not in excluded_suffixes and not path.name.endswith(".ytdl")
        ]
    )


def _playlist_format_selector(option_id: str) -> str:
    if option_id == "audio-best":
        return "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best"
    if option_id == "video-best":
        return "bestvideo+bestaudio/best"

    height = _safe_int(option_id.removeprefix("video-"))
    if height is None:
        return "bestvideo+bestaudio/best"
    return f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best[height<={height}]/best"


def _notify_progress(callback: ProgressCallback | None, **changes) -> None:
    if callback is None:
        return
    callback(**changes)


def _content_disposition(filename: str) -> str:
    safe_ascii = "".join(char if 32 <= ord(char) < 127 and char not in {'"', "\\"} else "_" for char in filename)
    encoded = quote(filename, safe="")
    return f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{encoded}'


def _headers_args(headers: dict[str, str]) -> list[str]:
    if not headers:
        return []
    merged = "".join(f"{name}: {value}\r\n" for name, value in _filter_remote_headers(headers).items())
    return ["-headers", merged]


def _filter_remote_headers(headers: dict[str, str]) -> dict[str, str]:
    blocked = {"accept-encoding", "connection", "content-length", "host"}
    return {name: value for name, value in headers.items() if name.lower() not in blocked}


def can_browser_handoff(selection: StreamSelection) -> bool:
    if selection.mode != "stream":
        return False

    safe_browser_headers = {"accept", "accept-language", "user-agent"}
    for name in _filter_remote_headers(selection.primary_headers):
        lowered = name.lower()
        if lowered in safe_browser_headers or lowered.startswith("sec-"):
            continue
        return False

    return True


def _byte_progress(downloaded: int, total: int | None) -> float | None:
    if not total:
        return None
    return round((downloaded / total) * 100, 2)


def _item_progress(completed: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round((completed / total) * 100, 2)


def _safe_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
