from __future__ import annotations

import io
import os
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.history import HistoryRecord, HistoryStore, utc_now_iso
from app.main import create_app
from app.media import build_curated_media, build_curated_playlist, validate_public_media_url
from app.store import ExpiringStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def sample_info() -> dict:
    return {
        "title": "Sample Clip",
        "thumbnail": "https://img.example/thumb.jpg",
        "http_headers": {"User-Agent": "yt-dlp-test"},
        "formats": [
            {
                "format_id": "18",
                "url": "https://cdn.example/video-480.mp4",
                "protocol": "https",
                "ext": "mp4",
                "height": 480,
                "vcodec": "avc1.42001E",
                "acodec": "mp4a.40.2",
                "tbr": 900,
                "filesize": 8_000_000,
            },
            {
                "format_id": "137",
                "url": "https://cdn.example/video-720.mp4",
                "protocol": "https",
                "ext": "mp4",
                "height": 720,
                "vcodec": "avc1.64001F",
                "acodec": "none",
                "tbr": 2_400,
                "filesize": 20_000_000,
            },
            {
                "format_id": "140",
                "url": "https://cdn.example/audio.m4a",
                "protocol": "https",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
                "abr": 128,
                "filesize": 2_000_000,
            },
        ],
    }


@pytest.fixture()
def sample_playlist_info() -> dict:
    return {
        "_type": "playlist",
        "title": "Sample Playlist",
        "entries": [
            {
                "id": "one",
                "title": "First Track",
                "webpage_url": "https://example.com/watch?v=1",
                "duration": 61,
            },
            {
                "id": "two",
                "title": "Second Track",
                "url": "https://example.com/watch?v=2",
                "duration": 125,
            },
            {
                "id": "three",
                "title": "Private Track",
                "url": "http://127.0.0.1/private",
            },
        ],
    }


@pytest.fixture()
def app_settings(tmp_path: Path) -> Settings:
    settings = Settings.from_env(root_dir=PROJECT_ROOT)
    settings.data_dir = tmp_path / "data"
    settings.cache_dir = settings.data_dir / "cache"
    settings.tmp_dir = settings.data_dir / "tmp"
    settings.history_file = settings.data_dir / "history.json"
    settings.ensure_runtime_dirs()
    return settings


@pytest.fixture()
def client(app_settings: Settings) -> TestClient:
    app = create_app(app_settings)
    return TestClient(app)


def test_root_is_available_without_login(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200


def test_validate_public_media_url_rejects_private_hosts() -> None:
    with pytest.raises(ValueError):
        validate_public_media_url("http://127.0.0.1/video")

    assert validate_public_media_url("https://example.com/watch?v=1") == "https://example.com/watch?v=1"


def test_expiring_store_expires_values() -> None:
    ticks = {"value": 0.0}
    store = ExpiringStore(now_fn=lambda: ticks["value"])
    token = store.put("hello", ttl_seconds=5)

    assert store.get(token) == "hello"
    ticks["value"] = 6.0
    assert store.get(token) is None


def test_build_curated_media_marks_muxed_formats(sample_info: dict) -> None:
    curated = build_curated_media(sample_info, "https://example.com/watch?v=1")

    formats = {(selection.kind, selection.label): selection for selection in curated.selections}
    assert formats[("video", "480p")].needs_mux is False
    assert formats[("video", "720p")].needs_mux is True
    assert formats[("audio", "m4a 128k")].ext == "m4a"


def test_build_curated_playlist_skips_non_public_entries(sample_playlist_info: dict) -> None:
    curated = build_curated_playlist(sample_playlist_info, "https://example.com/playlist?id=1")

    assert curated.title == "Sample Playlist"
    assert [entry.title for entry in curated.entries] == ["First Track", "Second Track"]
    assert curated.entries[0].duration_seconds == 61


def test_history_store_persists_caps_and_normalizes_incomplete_records(app_settings: Settings) -> None:
    store = HistoryStore(app_settings.history_file, limit=200)
    for index in range(205):
        store.upsert(
            HistoryRecord(
                job_id=f"job-{index}",
                created_at=utc_now_iso(),
                kind="single",
                title=f"Title {index}",
                selection_label="480p",
                requested_mode="direct",
                effective_mode="direct",
                status="queued" if index == 204 else "ready",
            )
        )

    reloaded = HistoryStore(app_settings.history_file, limit=200)
    entries = reloaded.list_entries()
    assert len(entries) == 200
    assert entries[0].job_id == "job-204"
    assert entries[0].status == "failed"
    assert entries[-1].job_id == "job-5"


def test_extract_returns_curated_formats_without_creating_media_files(
    client: TestClient,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sample_info: dict,
) -> None:
    from app import media

    monkeypatch.setattr(media, "extract_media_info", lambda url, settings: sample_info)

    response = client.post("/api/extract", json={"url": "https://example.com/watch?v=1"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["title"] == "Sample Clip"
    assert any(item["label"] == "720p" for item in payload["formats"])
    assert _runtime_artifacts(app_settings) == []


def test_direct_single_job_redirects_browser_and_writes_history(
    client: TestClient,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sample_info: dict,
) -> None:
    from app import downloads, media

    monkeypatch.setattr(media, "extract_media_info", lambda url, settings: sample_info)
    monkeypatch.setattr(downloads.httpx, "AsyncClient", _fake_async_client_factory([b"video-data"]))

    extract_response = client.post("/api/extract", json={"url": "https://example.com/watch?v=1"})
    video_selection = next(item for item in extract_response.json()["formats"] if item["label"] == "480p")

    create_response = client.post(
        "/api/jobs",
        json={
            "kind": "single",
            "url": "https://example.com/watch?v=1",
            "selection": video_selection["id"],
            "delivery_mode": "direct",
        },
    )

    assert create_response.status_code == 200
    created = create_response.json()
    assert created["effective_mode"] == "direct"
    assert created["supports_progress"] is False

    job_response = client.get(f"/api/jobs/{created['job_id']}")
    assert job_response.status_code == 200
    assert job_response.json()["status"] == "ready"

    download_response = client.get(f"/api/jobs/{created['job_id']}/download", follow_redirects=False)
    assert download_response.status_code == 307
    assert download_response.headers["location"] == "https://cdn.example/video-480.mp4"
    assert _runtime_artifacts(app_settings) == []

    history_response = client.get("/api/history")
    entry = history_response.json()[0]
    assert entry["title"] == "Sample Clip"
    assert entry["effective_mode"] == "direct"
    assert entry["status"] == "ready"


def test_direct_single_job_keeps_proxy_for_browser_unsafe_headers(
    client: TestClient,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sample_info: dict,
) -> None:
    from app import downloads, media

    guarded_info = {
        **sample_info,
        "http_headers": {
            "User-Agent": "yt-dlp-test",
            "Cookie": "session=1",
        },
    }

    monkeypatch.setattr(media, "extract_media_info", lambda url, settings: guarded_info)
    monkeypatch.setattr(downloads.httpx, "AsyncClient", _fake_async_client_factory([b"video-data"]))

    extract_response = client.post("/api/extract", json={"url": "https://example.com/watch?v=1"})
    video_selection = next(item for item in extract_response.json()["formats"] if item["label"] == "480p")

    create_response = client.post(
        "/api/jobs",
        json={
            "kind": "single",
            "url": "https://example.com/watch?v=1",
            "selection": video_selection["id"],
            "delivery_mode": "direct",
        },
    )

    assert create_response.status_code == 200
    created = create_response.json()
    assert created["effective_mode"] == "direct"

    download_response = client.get(f"/api/jobs/{created['job_id']}/download")
    assert download_response.status_code == 200
    assert download_response.content == b"video-data"
    assert "Sample%20Clip.mp4" in download_response.headers["content-disposition"]
    assert _runtime_artifacts(app_settings) == []


def test_server_single_job_falls_back_from_direct_and_serves_prepared_file(
    client: TestClient,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sample_info: dict,
) -> None:
    from app import downloads, media

    monkeypatch.setattr(media, "extract_media_info", lambda url, settings: sample_info)
    monkeypatch.setattr(downloads.asyncio, "create_subprocess_exec", _fake_mux_process_factory(b"muxed-data"))

    extract_response = client.post("/api/extract", json={"url": "https://example.com/watch?v=1"})
    mux_selection = next(item for item in extract_response.json()["formats"] if item["label"] == "720p")

    create_response = client.post(
        "/api/jobs",
        json={
            "kind": "single",
            "url": "https://example.com/watch?v=1",
            "selection": mux_selection["id"],
            "delivery_mode": "direct",
        },
    )

    assert create_response.status_code == 200
    created = create_response.json()
    assert created["effective_mode"] == "server"
    assert created["supports_progress"] is True
    assert created["fallback_notice"]

    payload = _wait_for_job_ready(client, created["job_id"])
    assert payload["status"] == "ready"
    assert payload["filename"] == "Sample Clip.mp4"

    download_response = client.get(f"/api/jobs/{created['job_id']}/download")
    assert download_response.status_code == 200
    assert download_response.content == b"muxed-data"
    assert "Sample%20Clip.mp4" in download_response.headers["content-disposition"]
    assert _runtime_artifacts(app_settings) == []

    history_response = client.get("/api/history")
    entry = history_response.json()[0]
    assert entry["effective_mode"] == "server"
    assert entry["requested_mode"] == "direct"
    assert entry["status"] == "ready"


def test_playlist_job_builds_zip_and_records_history(
    client: TestClient,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    sample_playlist_info: dict,
) -> None:
    from app import downloads, media

    monkeypatch.setattr(media, "extract_playlist_info", lambda url, settings: sample_playlist_info)

    def fake_download_playlist_batch(source_url, playlist, option_id, destination_dir, settings, progress_callback=None):
        destination_dir.mkdir(parents=True, exist_ok=True)
        (destination_dir / "001 - First Track [one].mp3").write_bytes(b"video-data")
        (destination_dir / "002 - Second Track [two].mp3").write_bytes(b"video-data")
        if progress_callback is not None:
            progress_callback(
                status="downloading",
                stage_label="Downloading",
                items_completed=2,
                items_total=2,
                progress_percent=100.0,
            )
        return downloads.PlaylistBatchResult(item_count=2, skipped_count=0)

    monkeypatch.setattr(downloads, "_download_playlist_batch", fake_download_playlist_batch)

    create_response = client.post(
        "/api/jobs",
        json={
            "kind": "playlist",
            "url": "https://example.com/playlist?id=1",
            "selection": "video-480",
            "delivery_mode": "direct",
        },
    )

    assert create_response.status_code == 200
    created = create_response.json()
    assert created["effective_mode"] == "server"
    assert created["fallback_notice"]

    payload = _wait_for_job_ready(client, created["job_id"])
    assert payload["filename"] == "Sample Playlist.zip"
    assert payload["items_total"] == 2

    download_response = client.get(f"/api/jobs/{created['job_id']}/download")
    assert download_response.status_code == 200
    assert "Sample%20Playlist.zip" in download_response.headers["content-disposition"]

    archive = zipfile.ZipFile(io.BytesIO(download_response.content))
    assert archive.namelist() == ["001 - First Track [one].mp3", "002 - Second Track [two].mp3"]
    assert archive.read("001 - First Track [one].mp3") == b"video-data"
    assert archive.read("002 - Second Track [two].mp3") == b"video-data"
    assert _runtime_artifacts(app_settings) == []

    history_response = client.get("/api/history")
    entry = history_response.json()[0]
    assert entry["kind"] == "playlist"
    assert entry["item_count"] == 2
    assert entry["status"] == "ready"


def _wait_for_job_ready(client: TestClient, job_id: str, attempts: int = 200) -> dict:
    payload: dict = {}
    for _ in range(attempts):
        response = client.get(f"/api/jobs/{job_id}")
        payload = response.json()
        if payload["status"] in {"ready", "failed"}:
            return payload
        time.sleep(0.05)
    return payload


def _runtime_artifacts(app_settings: Settings) -> list[Path]:
    return [
        path
        for path in app_settings.data_dir.rglob("*")
        if path.is_file() and path != app_settings.history_file
    ]


def _fake_async_client_factory(chunks: list[bytes]):
    class FakeRemoteResponse:
        headers = {"content-length": str(sum(len(chunk) for chunk in chunks))}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def raise_for_status(self) -> None:
            return None

        async def aiter_bytes(self, chunk_size: int = 65536):
            for chunk in chunks:
                yield chunk

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method: str, url: str, headers=None):
            return FakeRemoteResponse()

    return FakeAsyncClient


def _fake_mux_process_factory(payload: bytes):
    class FakeProcess:
        def __init__(self, output_path: str):
            Path(output_path).write_bytes(payload)
            self.stderr = _FakeErrorPipe()
            self.returncode = None

        async def wait(self):
            self.returncode = 0
            return 0

    async def fake_create_subprocess_exec(*args, **kwargs):
        return FakeProcess(args[-1])

    return fake_create_subprocess_exec


class _FakeErrorPipe:
    async def read(self):
        return b""
