from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(slots=True)
class Settings:
    root_dir: Path
    data_dir: Path
    cache_dir: Path
    tmp_dir: Path
    history_file: Path
    static_dir: Path
    index_file: Path
    history_limit: int
    selection_ttl_seconds: int
    download_token_ttl_seconds: int
    stream_chunk_size: int
    prepared_file_ttl_seconds: int

    @classmethod
    def from_env(cls, root_dir: Path | None = None) -> "Settings":
        base_dir = root_dir or PROJECT_ROOT
        data_dir = Path(os.getenv("APP_DATA_DIR", str(base_dir / "data")))
        cache_dir = Path(os.getenv("APP_CACHE_DIR", str(data_dir / "cache")))
        tmp_dir = Path(os.getenv("APP_TMP_DIR", str(data_dir / "tmp")))
        static_dir = base_dir / "static"

        return cls(
            root_dir=base_dir,
            data_dir=data_dir,
            cache_dir=cache_dir,
            tmp_dir=tmp_dir,
            history_file=Path(os.getenv("APP_HISTORY_FILE", str(data_dir / "history.json"))),
            static_dir=static_dir,
            index_file=static_dir / "index.html",
            history_limit=int(os.getenv("APP_HISTORY_LIMIT", "200")),
            selection_ttl_seconds=int(os.getenv("APP_SELECTION_TTL_SECONDS", "1800")),
            download_token_ttl_seconds=int(os.getenv("APP_DOWNLOAD_TOKEN_TTL_SECONDS", "300")),
            stream_chunk_size=int(os.getenv("APP_STREAM_CHUNK_SIZE", str(1024 * 1024))),
            prepared_file_ttl_seconds=int(os.getenv("APP_PREPARED_FILE_TTL_SECONDS", "1800")),
        )

    def ensure_runtime_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.history_file.parent.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    settings = Settings.from_env()
    settings.ensure_runtime_dirs()
    return settings
