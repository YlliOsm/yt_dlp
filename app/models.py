from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DeliveryMode = Literal["direct", "server"]
JobKind = Literal["single", "playlist"]
JobStatus = Literal["queued", "extracting", "downloading", "muxing", "zipping", "ready", "failed"]


class ExtractRequest(BaseModel):
    url: str = Field(min_length=1, max_length=4096)


class FormatOption(BaseModel):
    id: str
    kind: Literal["video", "audio"]
    label: str
    ext: str
    filesize: int | None = None
    needs_mux: bool = False


class ExtractResponse(BaseModel):
    title: str
    thumbnail: str | None = None
    formats: list[FormatOption]


class PlaylistEntry(BaseModel):
    title: str
    url: str
    thumbnail: str | None = None
    duration_seconds: int | None = None


class PlaylistExtractResponse(BaseModel):
    title: str
    thumbnail: str | None = None
    entry_count: int
    entries: list[PlaylistEntry]


class DownloadTokenRequest(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    selection: str = Field(min_length=1, max_length=512)


class PlaylistDownloadRequest(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    selection: str = Field(min_length=1, max_length=64)


class JobCreateRequest(BaseModel):
    kind: JobKind
    url: str = Field(min_length=1, max_length=4096)
    selection: str = Field(min_length=1, max_length=512)
    delivery_mode: DeliveryMode


class JobCreateResponse(BaseModel):
    job_id: str
    status: JobStatus
    requested_mode: DeliveryMode
    effective_mode: DeliveryMode
    supports_progress: bool
    fallback_notice: str | None = None


class JobStatusResponse(BaseModel):
    job_id: str
    kind: JobKind
    status: JobStatus
    stage_label: str
    requested_mode: DeliveryMode
    effective_mode: DeliveryMode
    supports_progress: bool
    progress_percent: float | None = None
    bytes_downloaded: int | None = None
    bytes_total: int | None = None
    items_completed: int | None = None
    items_total: int | None = None
    filename: str | None = None
    error: str | None = None
    fallback_notice: str | None = None


class HistoryEntry(BaseModel):
    job_id: str
    created_at: str
    kind: JobKind
    title: str
    selection_label: str
    requested_mode: DeliveryMode
    effective_mode: DeliveryMode
    status: JobStatus
    filename: str | None = None
    error: str | None = None
    fallback_notice: str | None = None
    item_count: int | None = None
    skipped_count: int | None = None


class DownloadTokenResponse(BaseModel):
    token: str
    filename: str
    mode: Literal["file"]
    item_count: int | None = None
    skipped_count: int | None = None
