# yt-dlp Web UI

Small FastAPI + vanilla JS frontend for browsing yt-dlp format options and downloading media through a single Docker container.

## What it does

- Paste a public media URL into the `Single Link` tab.
- Load a playlist in the `Playlist` tab and download it as one ZIP archive.
- Use the `Settings` tab to choose between:
  - `Direct to this device`
  - `Prepare on server first`
- Watch server-prepared jobs in a live progress panel with stage updates.
- Open the `History` tab to see shared recent downloads and failures across the container.

## Delivery modes

- `Direct to this device` is the default for each browser and is stored in `localStorage`.
- Direct mode streams simple single-file downloads without staging them on disk first.
- Formats that need server work, such as muxed video or playlist ZIP creation, automatically fall back to server preparation.
- `Prepare on server first` stages the file under `data/tmp/downloads`, reports progress, then forwards the finished file to the browser.
- Playlist ZIP jobs use one yt-dlp batch download pass into a temp folder before the archive is built, instead of extracting and downloading each item separately through the app.

## Scope and limits

- Public `http/https` URLs only.
- Home LAN oriented, with no login prompt in the UI.
- The container rejects obvious local/private IP URLs to reduce proxy abuse risk.
- Playlist downloads are always prepared as ZIP archives on the server first.
- History is shared and persisted under `data/history.json`.
- History stores records only, not reusable file copies.
- Prepared downloads remain temporary and are deleted after serving or later TTL cleanup.

## Project-local runtime data

Runtime directories live under [`/mnt/e/Projects/yt_dlp/data`](/mnt/e/Projects/yt_dlp/data):

- [`/mnt/e/Projects/yt_dlp/data/cache`](/mnt/e/Projects/yt_dlp/data/cache) for yt-dlp cache
- [`/mnt/e/Projects/yt_dlp/data/tmp`](/mnt/e/Projects/yt_dlp/data/tmp) for temporary prepared downloads
- [`/mnt/e/Projects/yt_dlp/data/history.json`](/mnt/e/Projects/yt_dlp/data/history.json) for shared history

Optional tuning:

- `APP_STREAM_CHUNK_SIZE` controls the staged-download write chunk size. Default: `1048576`
- `APP_PREPARED_FILE_TTL_SECONDS` controls temp-file cleanup timing. Default: `1800`
- `APP_HISTORY_LIMIT` controls how many history records are kept. Default: `200`

## Run with Docker

```bash
docker compose up --build
```

Open:

```text
http://localhost:8000
```

To access it from another device on your LAN, replace `localhost` with the host machine's LAN IP and make sure the chosen host port is reachable.

## Local development

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

## Tests

```bash
pytest
```

The included tests cover:

- URL validation for public-only sources
- History persistence and capping
- Delivery-mode resolution for direct and server-prepared jobs
- Direct single downloads
- Server-prepared single downloads with fallback
- Playlist ZIP job creation and download
