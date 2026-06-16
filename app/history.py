from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.models import DeliveryMode, HistoryEntry, JobKind, JobStatus

TERMINAL_JOB_STATUSES = {"ready", "failed"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class HistoryRecord:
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

    def to_model(self) -> HistoryEntry:
        return HistoryEntry.model_validate(asdict(self))


class HistoryStore:
    def __init__(self, path: Path, limit: int) -> None:
        self._path = path
        self._limit = limit
        self._lock = threading.Lock()
        self._records = self._load_records()

    def list_entries(self) -> list[HistoryEntry]:
        with self._lock:
            return [record.to_model() for record in self._records]

    def upsert(self, record: HistoryRecord) -> None:
        with self._lock:
            for index, current in enumerate(self._records):
                if current.job_id == record.job_id:
                    self._records[index] = record
                    break
            else:
                self._records.insert(0, record)

            self._records = self._records[: self._limit]
            self._write_records_locked()

    def _load_records(self) -> list[HistoryRecord]:
        if not self._path.exists():
            return []

        try:
            raw_payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []

        if not isinstance(raw_payload, list):
            return []

        loaded: list[HistoryRecord] = []
        for item in raw_payload:
            if not isinstance(item, dict):
                continue

            try:
                record = HistoryRecord(**item)
            except TypeError:
                continue

            if record.status not in TERMINAL_JOB_STATUSES:
                record.status = "failed"
                record.error = record.error or "The server restarted before this job finished."

            loaded.append(record)

        return loaded[: self._limit]

    def _write_records_locked(self) -> None:
        payload = [asdict(record) for record in self._records]
        temp_path = self._path.with_suffix(f"{self._path.suffix}.tmp")
        temp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp_path.replace(self._path)
