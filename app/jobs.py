from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from app.downloads import PreparedDownload
from app.history import utc_now_iso
from app.media import StreamSelection
from app.models import DeliveryMode, JobCreateResponse, JobKind, JobStatus, JobStatusResponse


@dataclass(slots=True)
class DownloadJob:
    job_id: str
    kind: JobKind
    title: str
    selection_label: str
    requested_mode: DeliveryMode
    effective_mode: DeliveryMode
    supports_progress: bool
    status: JobStatus
    stage_label: str
    created_at: str
    updated_at: str
    expires_at: float
    filename: str | None = None
    progress_percent: float | None = None
    bytes_downloaded: int | None = None
    bytes_total: int | None = None
    items_completed: int | None = None
    items_total: int | None = None
    skipped_count: int | None = None
    error: str | None = None
    fallback_notice: str | None = None
    prepared_download: PreparedDownload | None = None
    direct_selection: StreamSelection | None = None


class JobStore:
    def __init__(self, now_fn: Callable[[], float] | None = None) -> None:
        self._jobs: dict[str, DownloadJob] = {}
        self._lock = threading.Lock()
        self._now = now_fn or time.monotonic

    def create(
        self,
        *,
        kind: JobKind,
        title: str,
        selection_label: str,
        requested_mode: DeliveryMode,
        effective_mode: DeliveryMode,
        supports_progress: bool,
        status: JobStatus,
        stage_label: str,
        ttl_seconds: int,
        filename: str | None = None,
        fallback_notice: str | None = None,
        direct_selection: StreamSelection | None = None,
    ) -> DownloadJob:
        created_at = utc_now_iso()
        job = DownloadJob(
            job_id=secrets.token_urlsafe(24),
            kind=kind,
            title=title,
            selection_label=selection_label,
            requested_mode=requested_mode,
            effective_mode=effective_mode,
            supports_progress=supports_progress,
            status=status,
            stage_label=stage_label,
            created_at=created_at,
            updated_at=created_at,
            expires_at=self._now() + ttl_seconds,
            filename=filename,
            fallback_notice=fallback_notice,
            direct_selection=direct_selection,
        )
        with self._lock:
            self._cleanup_locked()
            self._jobs[job.job_id] = job
        return replace(job)

    def get(self, job_id: str) -> DownloadJob | None:
        with self._lock:
            self._cleanup_locked()
            job = self._jobs.get(job_id)
            return replace(job) if job is not None else None

    def update(self, job_id: str, **changes) -> DownloadJob | None:
        with self._lock:
            self._cleanup_locked()
            job = self._jobs.get(job_id)
            if job is None:
                return None

            for key, value in changes.items():
                setattr(job, key, value)
            job.updated_at = utc_now_iso()
            return replace(job)

    def set_prepared_download(self, job_id: str, prepared: PreparedDownload) -> DownloadJob | None:
        return self.update(
            job_id,
            prepared_download=prepared,
            filename=prepared.filename,
            status="ready",
            stage_label="Ready",
            progress_percent=100.0,
            error=None,
        )

    def set_failed(self, job_id: str, error: str, stage_label: str = "Failed") -> DownloadJob | None:
        return self.update(
            job_id,
            status="failed",
            stage_label=stage_label,
            error=error,
            progress_percent=None,
        )

    def clear_download_target(self, job_id: str) -> DownloadJob | None:
        return self.update(job_id, prepared_download=None, direct_selection=None)

    def to_create_response(self, job: DownloadJob) -> JobCreateResponse:
        return JobCreateResponse(
            job_id=job.job_id,
            status=job.status,
            requested_mode=job.requested_mode,
            effective_mode=job.effective_mode,
            supports_progress=job.supports_progress,
            fallback_notice=job.fallback_notice,
        )

    def to_status_response(self, job: DownloadJob) -> JobStatusResponse:
        return JobStatusResponse(
            job_id=job.job_id,
            kind=job.kind,
            status=job.status,
            stage_label=job.stage_label,
            requested_mode=job.requested_mode,
            effective_mode=job.effective_mode,
            supports_progress=job.supports_progress,
            progress_percent=job.progress_percent,
            bytes_downloaded=job.bytes_downloaded,
            bytes_total=job.bytes_total,
            items_completed=job.items_completed,
            items_total=job.items_total,
            filename=job.filename,
            error=job.error,
            fallback_notice=job.fallback_notice,
        )

    def _cleanup_locked(self) -> None:
        now = self._now()
        expired = [job_id for job_id, job in self._jobs.items() if job.expires_at <= now]
        for job_id in expired:
            self._jobs.pop(job_id, None)
