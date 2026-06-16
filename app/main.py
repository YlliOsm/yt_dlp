from __future__ import annotations

import asyncio
import threading

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import media
from app.config import Settings, get_settings
from app.downloads import (
    build_direct_download_response,
    build_prepared_download_response,
    build_redirect_download_response,
    can_browser_handoff,
    cleanup_prepared_downloads,
    prepare_playlist_archive,
    prepare_selection_download,
)
from app.history import HistoryRecord, HistoryStore
from app.jobs import DownloadJob, JobStore
from app.media import CuratedMedia, CuratedPlaylist, InvalidSourceUrl, MediaExtractionError, StreamSelection, validate_public_media_url
from app.models import (
    ExtractRequest,
    ExtractResponse,
    FormatOption,
    HistoryEntry,
    JobCreateRequest,
    JobCreateResponse,
    JobStatusResponse,
    PlaylistEntry,
    PlaylistExtractResponse,
)
from app.store import ExpiringStore

PLAYLIST_SELECTION_LABELS = {
    "video-best": "Best Available",
    "video-1080": "1080p",
    "video-720": "720p",
    "video-480": "480p",
    "audio-best": "Audio Only",
}


def create_app(app_settings: Settings | None = None) -> FastAPI:
    settings = app_settings or get_settings()
    settings.ensure_runtime_dirs()
    cleanup_prepared_downloads(settings)

    app = FastAPI(title="yt-dlp web ui")
    app.state.settings = settings
    app.state.selection_store = ExpiringStore()
    app.state.job_store = JobStore()
    app.state.history_store = HistoryStore(settings.history_file, settings.history_limit)

    @app.get("/", response_class=FileResponse)
    async def index() -> FileResponse:
        return FileResponse(settings.index_file)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/history", response_model=list[HistoryEntry])
    async def get_history(request: Request) -> list[HistoryEntry]:
        history_store: HistoryStore = request.app.state.history_store
        return history_store.list_entries()

    @app.post("/api/extract", response_model=ExtractResponse)
    async def extract_media(payload: ExtractRequest, request: Request) -> ExtractResponse:
        source_url = _validated_url(payload.url)
        curated = _curated_media(source_url, settings)

        formats: list[FormatOption] = []
        selection_store: ExpiringStore = request.app.state.selection_store
        for selection in curated.selections:
            selection_id = selection_store.put(selection, settings.selection_ttl_seconds)
            formats.append(
                FormatOption(
                    id=selection_id,
                    kind=selection.kind,
                    label=selection.label,
                    ext=selection.ext,
                    filesize=selection.filesize,
                    needs_mux=selection.needs_mux,
                )
            )

        return ExtractResponse(title=curated.title, thumbnail=curated.thumbnail, formats=formats)

    @app.post("/api/playlist", response_model=PlaylistExtractResponse)
    async def extract_playlist(payload: ExtractRequest) -> PlaylistExtractResponse:
        source_url = _validated_url(payload.url)
        curated = _curated_playlist(source_url, settings)
        entries = [
            PlaylistEntry(
                title=entry.title,
                url=entry.url,
                thumbnail=entry.thumbnail,
                duration_seconds=entry.duration_seconds,
            )
            for entry in curated.entries
        ]
        return PlaylistExtractResponse(
            title=curated.title,
            thumbnail=curated.thumbnail,
            entry_count=len(entries),
            entries=entries,
        )

    @app.post("/api/jobs", response_model=JobCreateResponse)
    async def create_job(payload: JobCreateRequest, request: Request) -> JobCreateResponse:
        source_url = _validated_url(payload.url)
        selection_store: ExpiringStore = request.app.state.selection_store
        job_store: JobStore = request.app.state.job_store
        history_store: HistoryStore = request.app.state.history_store

        if payload.kind == "single":
            selection = selection_store.get(payload.selection)
            if selection is None or selection.source_url != source_url:
                raise HTTPException(status_code=404, detail="The selected format is no longer available.")

            effective_mode, supports_progress, fallback_notice = _resolve_single_mode(payload.delivery_mode, selection)
            job = job_store.create(
                kind="single",
                title=selection.title,
                selection_label=selection.label,
                requested_mode=payload.delivery_mode,
                effective_mode=effective_mode,
                supports_progress=supports_progress,
                status="ready" if effective_mode == "direct" else "queued",
                stage_label="Ready" if effective_mode == "direct" else "Queued",
                ttl_seconds=settings.prepared_file_ttl_seconds,
                filename=selection.filename,
                fallback_notice=fallback_notice,
                direct_selection=selection if effective_mode == "direct" else None,
            )
            history_store.upsert(_history_record(job))

            if effective_mode == "server":
                _start_background_job(_run_single_job, job_store, history_store, job.job_id, selection, settings)

            return job_store.to_create_response(job)

        if payload.selection not in PLAYLIST_SELECTION_LABELS:
            raise HTTPException(status_code=400, detail="The playlist format selection is not supported.")

        curated_playlist = _curated_playlist(source_url, settings)
        effective_mode = "server"
        fallback_notice = None
        if payload.delivery_mode == "direct":
            fallback_notice = "Playlist ZIP downloads are prepared on the server first."

        job = job_store.create(
            kind="playlist",
            title=curated_playlist.title,
            selection_label=PLAYLIST_SELECTION_LABELS[payload.selection],
            requested_mode=payload.delivery_mode,
            effective_mode=effective_mode,
            supports_progress=True,
            status="queued",
            stage_label="Queued",
            ttl_seconds=settings.prepared_file_ttl_seconds,
            filename=f"{media.sanitize_filename(curated_playlist.title)}.zip",
            fallback_notice=fallback_notice,
        )
        updated = job_store.update(job.job_id, items_total=len(curated_playlist.entries))
        history_store.upsert(_history_record(updated or job))
        _start_background_job(
            _run_playlist_job,
            job_store,
            history_store,
            job.job_id,
            source_url,
            curated_playlist,
            payload.selection,
            settings,
        )
        return job_store.to_create_response(updated or job)

    @app.get("/api/jobs/{job_id}", response_model=JobStatusResponse)
    async def get_job(job_id: str, request: Request) -> JobStatusResponse:
        job_store: JobStore = request.app.state.job_store
        job = job_store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="The job was not found or has expired.")

        return job_store.to_status_response(job)

    @app.get("/api/jobs/{job_id}/download")
    async def download_job(job_id: str, request: Request):
        settings: Settings = request.app.state.settings
        job_store: JobStore = request.app.state.job_store
        history_store: HistoryStore = request.app.state.history_store

        job = job_store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="The job was not found or has expired.")
        if job.status != "ready":
            raise HTTPException(status_code=409, detail="The job is not ready to download yet.")

        if job.effective_mode == "direct":
            if job.direct_selection is None:
                raise HTTPException(status_code=404, detail="The direct download is no longer available.")

            if can_browser_handoff(job.direct_selection):
                return build_redirect_download_response(job.direct_selection)

            return build_direct_download_response(
                job.direct_selection,
                settings.stream_chunk_size,
                after_send=lambda: job_store.clear_download_target(job_id),
                on_error=lambda error: _mark_job_failed(job_store, history_store, job_id, error),
            )

        if job.prepared_download is None or not job.prepared_download.path.exists():
            raise HTTPException(status_code=404, detail="The prepared download is no longer available.")

        return build_prepared_download_response(
            job.prepared_download,
            after_send=lambda: job_store.clear_download_target(job_id),
        )

    app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")
    return app


async def _run_single_job(
    job_store: JobStore,
    history_store: HistoryStore,
    job_id: str,
    selection: StreamSelection,
    settings: Settings,
) -> None:
    try:
        prepared = await prepare_selection_download(
            selection,
            settings,
            progress_callback=lambda **changes: job_store.update(job_id, **changes),
        )
        updated = job_store.set_prepared_download(job_id, prepared)
        if updated is not None:
            history_store.upsert(_history_record(updated))
    except Exception as exc:
        _mark_job_failed(job_store, history_store, job_id, str(exc))


async def _run_playlist_job(
    job_store: JobStore,
    history_store: HistoryStore,
    job_id: str,
    source_url: str,
    playlist: CuratedPlaylist,
    selection_id: str,
    settings: Settings,
) -> None:
    try:
        prepared_archive = prepare_playlist_archive(
            source_url,
            playlist,
            selection_id,
            settings,
            progress_callback=lambda **changes: job_store.update(job_id, **changes),
        )
        updated = job_store.set_prepared_download(job_id, prepared_archive.download)
        if updated is not None:
            updated = job_store.update(
                job_id,
                items_completed=prepared_archive.item_count,
                items_total=len(playlist.entries),
                skipped_count=prepared_archive.skipped_count,
            )
        if updated is not None:
            history_store.upsert(_history_record(updated))
    except Exception as exc:
        _mark_job_failed(job_store, history_store, job_id, str(exc))


def _start_background_job(coroutine_fn, *args) -> None:
    def runner() -> None:
        asyncio.run(coroutine_fn(*args))

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()


def _mark_job_failed(job_store: JobStore, history_store: HistoryStore, job_id: str, error: str) -> None:
    updated = job_store.set_failed(job_id, error)
    if updated is not None:
        history_store.upsert(_history_record(updated))


def _resolve_single_mode(
    requested_mode: str,
    selection: StreamSelection,
) -> tuple[str, bool, str | None]:
    if requested_mode == "server":
        return "server", True, None
    if selection.mode == "stream":
        return "direct", False, None
    return "server", True, "This format needs server preparation before it can be downloaded."


def _history_record(job: DownloadJob) -> HistoryRecord:
    return HistoryRecord(
        job_id=job.job_id,
        created_at=job.created_at,
        kind=job.kind,
        title=job.title,
        selection_label=job.selection_label,
        requested_mode=job.requested_mode,
        effective_mode=job.effective_mode,
        status=job.status,
        filename=job.filename,
        error=job.error,
        fallback_notice=job.fallback_notice,
        item_count=job.items_completed,
        skipped_count=job.skipped_count,
    )


def _validated_url(raw_url: str) -> str:
    try:
        return validate_public_media_url(raw_url)
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _curated_media(source_url: str, settings: Settings) -> CuratedMedia:
    try:
        info = media.extract_media_info(source_url, settings)
        return media.build_curated_media(info, source_url)
    except MediaExtractionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _curated_playlist(source_url: str, settings: Settings) -> CuratedPlaylist:
    try:
        info = media.extract_playlist_info(source_url, settings)
        return media.build_curated_playlist(info, source_url)
    except MediaExtractionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


app = create_app()
