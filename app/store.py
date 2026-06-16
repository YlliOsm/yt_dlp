from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar


T = TypeVar("T")


@dataclass(slots=True)
class StoredValue(Generic[T]):
    value: T
    expires_at: float


class ExpiringStore(Generic[T]):
    def __init__(self, now_fn: Callable[[], float] | None = None) -> None:
        self._values: dict[str, StoredValue[T]] = {}
        self._lock = threading.Lock()
        self._now = now_fn or time.monotonic

    def put(self, value: T, ttl_seconds: int) -> str:
        token = secrets.token_urlsafe(24)
        entry = StoredValue(value=value, expires_at=self._now() + ttl_seconds)
        with self._lock:
            self._cleanup_locked()
            self._values[token] = entry
        return token

    def get(self, token: str) -> T | None:
        with self._lock:
            self._cleanup_locked()
            entry = self._values.get(token)
            return entry.value if entry else None

    def pop(self, token: str) -> T | None:
        with self._lock:
            self._cleanup_locked()
            entry = self._values.pop(token, None)
            return entry.value if entry else None

    def _cleanup_locked(self) -> None:
        now = self._now()
        expired = [token for token, entry in self._values.items() if entry.expires_at <= now]
        for token in expired:
            self._values.pop(token, None)

