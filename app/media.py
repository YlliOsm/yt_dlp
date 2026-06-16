from __future__ import annotations

import ipaddress
import mimetypes
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from yt_dlp import DownloadError, YoutubeDL

from app.config import Settings


class InvalidSourceUrl(ValueError):
    pass


class MediaExtractionError(RuntimeError):
    pass


@dataclass(slots=True)
class StreamSelection:
    source_url: str
    title: str
    kind: Literal["video", "audio"]
    label: str
    ext: str
    filesize: int | None
    needs_mux: bool
    mode: Literal["stream", "mux"]
    content_type: str
    primary_url: str
    primary_headers: dict[str, str]
    secondary_url: str | None = None
    secondary_headers: dict[str, str] | None = None

    @property
    def filename(self) -> str:
        return f"{sanitize_filename(self.title)}.{self.ext}"


@dataclass(slots=True)
class CuratedMedia:
    title: str
    thumbnail: str | None
    selections: list[StreamSelection]


@dataclass(slots=True)
class PlaylistEntryItem:
    title: str
    url: str
    thumbnail: str | None
    duration_seconds: int | None


@dataclass(slots=True)
class CuratedPlaylist:
    title: str
    thumbnail: str | None
    entries: list[PlaylistEntryItem]


def validate_public_media_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise InvalidSourceUrl("Only public http/https URLs are supported.")

    if parsed.hostname is None:
        raise InvalidSourceUrl("The media URL is missing a valid hostname.")

    hostname = parsed.hostname.lower()
    if hostname == "localhost":
        raise InvalidSourceUrl("Localhost URLs are not allowed.")

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None

    if address and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    ):
        raise InvalidSourceUrl("Only public internet URLs are allowed.")

    return urlunsplit(parsed)


def extract_media_info(url: str, settings: Settings) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "cachedir": str(settings.cache_dir),
        "paths": {
            "home": str(settings.data_dir),
            "temp": str(settings.tmp_dir),
        },
        "restrictfilenames": False,
    }

    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise MediaExtractionError(str(exc)) from exc

    if not isinstance(info, dict):
        raise MediaExtractionError("The URL did not resolve to a downloadable media item.")

    return info


def extract_playlist_info(url: str, settings: Settings) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": False,
        "extract_flat": "in_playlist",
        "cachedir": str(settings.cache_dir),
        "paths": {
            "home": str(settings.data_dir),
            "temp": str(settings.tmp_dir),
        },
        "restrictfilenames": False,
    }

    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise MediaExtractionError(str(exc)) from exc

    if not isinstance(info, dict):
        raise MediaExtractionError("The URL did not resolve to a playlist.")

    return info


def build_curated_media(info: dict, source_url: str) -> CuratedMedia:
    title = str(info.get("title") or "download").strip() or "download"
    thumbnail = info.get("thumbnail")
    base_headers = _merge_headers(info.get("http_headers"))

    formats = info.get("formats") or []
    direct_formats = [fmt for fmt in formats if _is_direct_http_format(fmt)]

    audio_formats = [fmt for fmt in direct_formats if _is_audio_only(fmt)]
    progressive_formats = [fmt for fmt in direct_formats if _is_progressive_video(fmt)]
    adaptive_video_formats = [fmt for fmt in direct_formats if _is_video_only(fmt)]

    selections: list[StreamSelection] = []
    progressive_by_height = _pick_best_per_height(progressive_formats, _score_progressive_video)
    adaptive_by_height = _pick_best_per_height(adaptive_video_formats, _score_adaptive_video)

    for height in sorted(set(progressive_by_height) | set(adaptive_by_height), reverse=True):
        progressive = progressive_by_height.get(height)
        if progressive:
            selections.append(
                StreamSelection(
                    source_url=source_url,
                    title=title,
                    kind="video",
                    label=f"{height}p",
                    ext=str(progressive.get("ext") or "mp4"),
                    filesize=_file_size(progressive),
                    needs_mux=False,
                    mode="stream",
                    content_type=_content_type_for_ext(str(progressive.get("ext") or "mp4")),
                    primary_url=str(progressive["url"]),
                    primary_headers=_merge_headers(base_headers, progressive.get("http_headers")),
                ),
            )
            continue

        adaptive = adaptive_by_height.get(height)
        if not adaptive or not audio_formats:
            continue

        audio = _choose_audio_for_video(adaptive, audio_formats)
        if audio is None:
            continue

        output_ext = _choose_mux_extension(adaptive, audio)
        selections.append(
            StreamSelection(
                source_url=source_url,
                title=title,
                kind="video",
                label=f"{height}p",
                ext=output_ext,
                filesize=_combined_size(adaptive, audio),
                needs_mux=True,
                mode="mux",
                content_type=_content_type_for_ext(output_ext),
                primary_url=str(adaptive["url"]),
                primary_headers=_merge_headers(base_headers, adaptive.get("http_headers")),
                secondary_url=str(audio["url"]),
                secondary_headers=_merge_headers(base_headers, audio.get("http_headers")),
            ),
        )

    for audio in _unique_audio_choices(audio_formats):
        ext = str(audio.get("ext") or "m4a")
        abr = _safe_int(audio.get("abr")) or _safe_int(audio.get("tbr"))
        label = f"{ext} {abr}k" if abr else ext
        selections.append(
            StreamSelection(
                source_url=source_url,
                title=title,
                kind="audio",
                label=label,
                ext=ext,
                filesize=_file_size(audio),
                needs_mux=False,
                mode="stream",
                content_type=_content_type_for_ext(ext),
                primary_url=str(audio["url"]),
                primary_headers=_merge_headers(base_headers, audio.get("http_headers")),
            ),
        )

    if not selections and info.get("url"):
        ext = str(info.get("ext") or "mp4")
        selections.append(
            StreamSelection(
                source_url=source_url,
                title=title,
                kind="video",
                label=ext,
                ext=ext,
                filesize=_file_size(info),
                needs_mux=False,
                mode="stream",
                content_type=_content_type_for_ext(ext),
                primary_url=str(info["url"]),
                primary_headers=_merge_headers(base_headers),
            ),
        )

    if not selections:
        raise MediaExtractionError("No direct downloadable formats were available for this URL.")

    return CuratedMedia(title=title, thumbnail=str(thumbnail) if thumbnail else None, selections=selections)


def build_curated_playlist(info: dict, source_url: str) -> CuratedPlaylist:
    entries = info.get("entries") or []
    if not entries:
        raise MediaExtractionError("No playlist entries were available for this URL.")

    title = str(info.get("title") or "playlist").strip() or "playlist"
    thumbnail = info.get("thumbnail")
    curated_entries: list[PlaylistEntryItem] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        entry_url = _playlist_entry_url(entry)
        if not entry_url:
            continue

        try:
            validated_url = validate_public_media_url(entry_url)
        except InvalidSourceUrl:
            continue

        entry_title = str(entry.get("title") or entry.get("id") or "Playlist item").strip() or "Playlist item"
        curated_entries.append(
            PlaylistEntryItem(
                title=entry_title,
                url=validated_url,
                thumbnail=str(entry.get("thumbnail")) if entry.get("thumbnail") else None,
                duration_seconds=_safe_int(entry.get("duration")),
            ),
        )

    if not curated_entries:
        raise MediaExtractionError("No downloadable playlist entries were available for this URL.")

    return CuratedPlaylist(
        title=title,
        thumbnail=str(thumbnail) if thumbnail else None,
        entries=curated_entries,
    )


def choose_playlist_selection(
    selections: list[StreamSelection],
    option_id: str,
) -> StreamSelection | None:
    if option_id == "audio-best":
        return next((selection for selection in selections if selection.kind == "audio"), None)

    videos = [
        (selection, _parse_selection_height(selection.label))
        for selection in selections
        if selection.kind == "video"
    ]
    videos = [(selection, height) for selection, height in videos if height is not None]

    if not videos:
        return next((selection for selection in selections if selection.kind == "video"), None)

    videos.sort(key=lambda item: item[1], reverse=True)
    target_height = _playlist_target_height(option_id)
    if target_height is None:
        return videos[0][0]

    exact = next((selection for selection, height in videos if height == target_height), None)
    if exact is not None:
        return exact

    lower = next((selection for selection, height in videos if height < target_height), None)
    if lower is not None:
        return lower

    return videos[-1][0]


def sanitize_filename(title: str) -> str:
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title).strip().rstrip(".")
    sanitized = re.sub(r"\s+", " ", sanitized)
    return sanitized[:120] or "download"


def _playlist_target_height(option_id: str) -> int | None:
    targets = {
        "video-best": None,
        "video-1080": 1080,
        "video-720": 720,
        "video-480": 480,
    }
    return targets.get(option_id)


def _parse_selection_height(label: str) -> int | None:
    match = re.match(r"^(\d+)p$", label.strip(), re.IGNORECASE)
    if match is None:
        return None
    return int(match.group(1))


def _is_direct_http_format(fmt: dict) -> bool:
    protocol = str(fmt.get("protocol") or "").lower()
    return protocol in {"http", "https"} and bool(fmt.get("url"))


def _is_audio_only(fmt: dict) -> bool:
    return _has_audio(fmt) and not _has_video(fmt)


def _is_progressive_video(fmt: dict) -> bool:
    return _has_video(fmt) and _has_audio(fmt) and _safe_int(fmt.get("height")) is not None


def _is_video_only(fmt: dict) -> bool:
    return _has_video(fmt) and not _has_audio(fmt) and _safe_int(fmt.get("height")) is not None


def _has_audio(fmt: dict) -> bool:
    acodec = str(fmt.get("acodec") or "").lower()
    return acodec not in {"", "none"}


def _has_video(fmt: dict) -> bool:
    vcodec = str(fmt.get("vcodec") or "").lower()
    return vcodec not in {"", "none"}


def _pick_best_per_height(formats: list[dict], scorer) -> dict[int, dict]:
    selected: dict[int, dict] = {}
    for fmt in formats:
        height = _safe_int(fmt.get("height"))
        if height is None:
            continue
        current = selected.get(height)
        if current is None or scorer(fmt) > scorer(current):
            selected[height] = fmt
    return selected


def _unique_audio_choices(audio_formats: list[dict]) -> list[dict]:
    seen: set[tuple[str, int | None]] = set()
    selected: list[dict] = []

    for fmt in sorted(audio_formats, key=_score_audio, reverse=True):
        ext = str(fmt.get("ext") or "m4a")
        abr = _safe_int(fmt.get("abr")) or _safe_int(fmt.get("tbr"))
        key = (ext, abr)
        if key in seen:
            continue
        seen.add(key)
        selected.append(fmt)
        if len(selected) == 4:
            break

    return selected


def _choose_audio_for_video(video_format: dict, audio_formats: list[dict]) -> dict | None:
    if not audio_formats:
        return None

    return max(audio_formats, key=lambda fmt: _score_audio_for_video(video_format, fmt))


def _score_progressive_video(fmt: dict) -> tuple:
    return (
        1 if str(fmt.get("ext") or "") == "mp4" else 0,
        1 if "avc" in str(fmt.get("vcodec") or "").lower() else 0,
        _safe_int(fmt.get("fps")) or 0,
        _safe_int(fmt.get("tbr")) or 0,
        _file_size(fmt) or 0,
    )


def _score_adaptive_video(fmt: dict) -> tuple:
    return (
        1 if str(fmt.get("ext") or "") == "mp4" else 0,
        1 if "avc" in str(fmt.get("vcodec") or "").lower() else 0,
        _safe_int(fmt.get("fps")) or 0,
        _safe_int(fmt.get("tbr")) or 0,
        _file_size(fmt) or 0,
    )


def _score_audio(fmt: dict) -> tuple:
    return (
        1 if str(fmt.get("ext") or "") in {"m4a", "mp4"} else 0,
        _safe_int(fmt.get("abr")) or _safe_int(fmt.get("tbr")) or 0,
        _file_size(fmt) or 0,
    )


def _score_audio_for_video(video_format: dict, audio_format: dict) -> tuple:
    video_ext = str(video_format.get("ext") or "")
    audio_ext = str(audio_format.get("ext") or "")
    return (
        1 if video_ext == "mp4" and audio_ext in {"m4a", "mp4"} else 0,
        1 if video_ext == "webm" and audio_ext == "webm" else 0,
        *_score_audio(audio_format),
    )


def _file_size(fmt: dict) -> int | None:
    size = _safe_int(fmt.get("filesize"))
    if size is not None:
        return size
    return _safe_int(fmt.get("filesize_approx"))


def _combined_size(primary: dict, secondary: dict) -> int | None:
    primary_size = _file_size(primary)
    secondary_size = _file_size(secondary)
    if primary_size is None or secondary_size is None:
        return None
    return primary_size + secondary_size


def _choose_mux_extension(video_format: dict, audio_format: dict) -> str:
    video_ext = str(video_format.get("ext") or "")
    audio_ext = str(audio_format.get("ext") or "")

    if video_ext == "mp4" and audio_ext in {"m4a", "mp4"}:
        return "mp4"
    if video_ext == "webm" and audio_ext == "webm":
        return "webm"
    return "mkv"


def _merge_headers(*header_sets: dict | None) -> dict[str, str]:
    merged: dict[str, str] = {}
    for header_set in header_sets:
        if not isinstance(header_set, dict):
            continue
        for key, value in header_set.items():
            if value is None:
                continue
            merged[str(key)] = str(value)
    return merged


def _content_type_for_ext(ext: str) -> str:
    guessed, _ = mimetypes.guess_type(f"file.{ext}")
    return guessed or "application/octet-stream"


def _playlist_entry_url(entry: dict) -> str | None:
    for key in ("webpage_url", "original_url", "url"):
        value = entry.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value

    extractor = str(entry.get("ie_key") or entry.get("extractor_key") or "").lower()
    entry_id = str(entry.get("id") or "").strip()
    if extractor == "youtube" and entry_id:
        return f"https://www.youtube.com/watch?v={entry_id}"

    if extractor == "vimeo" and entry_id:
        return f"https://vimeo.com/{entry_id}"

    return None


def _safe_int(value) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None
