const DELIVERY_MODE_KEY = "yt_dlp_delivery_mode";
const DEFAULT_DELIVERY_MODE = "direct";

const tabButtons = Array.from(document.querySelectorAll(".tab-button"));
const tabPanes = Array.from(document.querySelectorAll(".tab-pane"));

const form = document.getElementById("extract-form");
const urlInput = document.getElementById("media-url");
const convertButton = document.getElementById("convert-button");
const statusNode = document.getElementById("status");
const summaryNode = document.getElementById("summary");
const titleNode = document.getElementById("media-title");
const thumbnailNode = document.getElementById("media-thumbnail");
const modalNode = document.getElementById("modal");
const closeModalButton = document.getElementById("close-modal");
const videoGroup = document.getElementById("video-group");
const audioGroup = document.getElementById("audio-group");
const videoOptionsNode = document.getElementById("video-options");
const audioOptionsNode = document.getElementById("audio-options");

const playlistForm = document.getElementById("playlist-form");
const playlistUrlInput = document.getElementById("playlist-url");
const playlistConvertButton = document.getElementById("playlist-convert-button");
const playlistStatusNode = document.getElementById("playlist-status");
const playlistSummaryNode = document.getElementById("playlist-summary");
const playlistTitleNode = document.getElementById("playlist-title");
const playlistCountNode = document.getElementById("playlist-count");
const playlistPreviewNode = document.getElementById("playlist-preview");
const playlistModalNode = document.getElementById("playlist-modal");
const closePlaylistModalButton = document.getElementById("close-playlist-modal");
const playlistOptionsNode = document.getElementById("playlist-options");

const historyStatusNode = document.getElementById("history-status");
const historyListNode = document.getElementById("history-list");
const refreshHistoryButton = document.getElementById("refresh-history-button");

const deliveryModeInputs = Array.from(document.querySelectorAll('input[name="delivery-mode"]'));
const deliveryModeSummaryNode = document.getElementById("delivery-mode-summary");

const progressPanelNode = document.getElementById("progress-panel");
const progressStageNode = document.getElementById("progress-stage");
const progressMetaNode = document.getElementById("progress-meta");
const progressTrackNode = document.getElementById("progress-track");
const progressFillNode = document.getElementById("progress-fill");
const progressCopyNode = document.getElementById("progress-copy");
const progressNoteNode = document.getElementById("progress-note");

let currentUrl = "";
let currentPlaylist = { url: "", title: "", entries: [] };
let activeJobId = null;

const playlistDownloadOptions = [
  {
    id: "video-best",
    label: "Best Available",
    meta: "Creates one ZIP with the highest video found for each playlist item.",
  },
  {
    id: "video-1080",
    label: "1080p",
    meta: "Creates one ZIP using 1080p when possible, otherwise the closest match.",
  },
  {
    id: "video-720",
    label: "720p",
    meta: "Creates one ZIP using 720p when possible, otherwise the closest match.",
  },
  {
    id: "video-480",
    label: "480p",
    meta: "Creates one ZIP using 480p when possible, otherwise the closest match.",
  },
  {
    id: "audio-best",
    label: "Audio Only",
    meta: "Creates one ZIP with the best audio-only download for each item.",
  },
];

tabButtons.forEach((button) => {
  button.addEventListener("click", () => activateTab(button.dataset.tab));
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = urlInput.value.trim();
  if (!url) {
    setStatus("Paste a public media URL first.", true);
    return;
  }

  currentUrl = url;
  setBusy(true);
  setStatus("Looking up available formats...");
  closeModal();

  try {
    const payload = await postJson("/api/extract", { url });
    renderSummary(payload);
    renderOptions(payload.formats || []);
    setStatus("Pick a format to start the download.");
    openModal();
  } catch (error) {
    setStatus(error.message || "The request failed.", true);
  } finally {
    setBusy(false);
  }
});

playlistForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = playlistUrlInput.value.trim();
  if (!url) {
    setPlaylistStatus("Paste a public playlist URL first.", true);
    return;
  }

  setBusy(true);
  setPlaylistStatus("Loading playlist entries...");
  closePlaylistModal();

  try {
    const payload = await postJson("/api/playlist", { url });
    currentPlaylist = {
      url,
      title: payload.title || "Playlist",
      entries: payload.entries || [],
    };

    renderPlaylistSummary(payload);
    renderPlaylistOptions();
    setPlaylistStatus("Pick a batch format to prepare the ZIP download.");
    openPlaylistModal();
  } catch (error) {
    setPlaylistStatus(error.message || "The playlist request failed.", true);
  } finally {
    setBusy(false);
  }
});

closeModalButton.addEventListener("click", closeModal);
closePlaylistModalButton.addEventListener("click", closePlaylistModal);
refreshHistoryButton.addEventListener("click", () => {
  void refreshHistory();
});

modalNode.addEventListener("click", (event) => {
  if (event.target === modalNode) {
    closeModal();
  }
});

playlistModalNode.addEventListener("click", (event) => {
  if (event.target === playlistModalNode) {
    closePlaylistModal();
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeModal();
    closePlaylistModal();
  }
});

deliveryModeInputs.forEach((input) => {
  input.addEventListener("change", () => {
    if (!input.checked) {
      return;
    }
    saveDeliveryMode(input.value);
    renderDeliveryModeSummary(input.value);
  });
});

applyDeliveryMode(loadDeliveryMode());
void refreshHistory();
window.setInterval(() => {
  void refreshHistory();
}, 10000);

function renderSummary(payload) {
  titleNode.textContent = payload.title || "Ready to download";
  const thumbnail = payload.thumbnail;
  if (thumbnail) {
    thumbnailNode.src = thumbnail;
    thumbnailNode.alt = payload.title || "Media thumbnail";
    thumbnailNode.classList.remove("hidden");
  } else {
    thumbnailNode.removeAttribute("src");
    thumbnailNode.alt = "";
    thumbnailNode.classList.add("hidden");
  }

  summaryNode.classList.remove("hidden");
}

function renderPlaylistSummary(payload) {
  playlistTitleNode.textContent = payload.title || "Playlist ready";
  playlistCountNode.textContent = `${payload.entry_count || 0} item${payload.entry_count === 1 ? "" : "s"} ready for batch download.`;
  playlistPreviewNode.innerHTML = "";

  const previewEntries = (payload.entries || []).slice(0, 8);
  previewEntries.forEach((entry, index) => {
    const item = document.createElement("article");
    item.className = "playlist-item";
    item.innerHTML = [
      `<strong>${escapeHtml(`${index + 1}. ${entry.title || "Untitled item"}`)}</strong>`,
      `<span>${escapeHtml(buildPlaylistEntryMeta(entry))}</span>`,
    ].join("");
    playlistPreviewNode.appendChild(item);
  });

  if ((payload.entries || []).length > previewEntries.length) {
    const more = document.createElement("article");
    more.className = "playlist-item";
    more.innerHTML = [
      "<strong>More items</strong>",
      `<span>${escapeHtml(`${payload.entries.length - previewEntries.length} more item(s) will be included in the ZIP.`)}</span>`,
    ].join("");
    playlistPreviewNode.appendChild(more);
  }

  playlistSummaryNode.classList.remove("hidden");
}

function renderOptions(formats) {
  const videos = formats.filter((format) => format.kind === "video");
  const audios = formats.filter((format) => format.kind === "audio");

  renderGroup(videoGroup, videoOptionsNode, videos, (format) => void triggerSingleJob(format));
  renderGroup(audioGroup, audioOptionsNode, audios, (format) => void triggerSingleJob(format));
}

function renderPlaylistOptions() {
  playlistOptionsNode.innerHTML = "";

  playlistDownloadOptions.forEach((option) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "option-card";
    button.innerHTML = [
      `<strong>${escapeHtml(option.label)}</strong>`,
      `<span>${escapeHtml(option.meta)}</span>`,
    ].join("");
    button.addEventListener("click", () => void triggerPlaylistJob(option));
    playlistOptionsNode.appendChild(button);
  });
}

function renderGroup(groupNode, listNode, formats, onSelect) {
  listNode.innerHTML = "";

  if (!formats.length) {
    groupNode.classList.add("hidden");
    return;
  }

  groupNode.classList.remove("hidden");
  formats.forEach((format) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "option-card";
    button.innerHTML = [
      `<strong>${escapeHtml(format.label)}</strong>`,
      `<span>${escapeHtml(buildMetaLabel(format))}</span>`,
    ].join("");
    button.addEventListener("click", () => onSelect(format));
    listNode.appendChild(button);
  });
}

async function triggerSingleJob(format) {
  closeModal();
  setBusy(true);
  setStatus(`Starting ${format.label}...`);
  await startJobFlow(
    {
      kind: "single",
      url: currentUrl,
      selection: format.id,
      delivery_mode: loadDeliveryMode(),
    },
    {
      setMessage: setStatus,
      successText: `Download started for ${format.label}.`,
    }
  );
}

async function triggerPlaylistJob(option) {
  if (!(currentPlaylist.entries || []).length) {
    setPlaylistStatus("Load a playlist before starting a download.", true);
    return;
  }

  closePlaylistModal();
  setBusy(true);
  setPlaylistStatus(`Starting ${option.label} ZIP job...`);
  await startJobFlow(
    {
      kind: "playlist",
      url: currentPlaylist.url,
      selection: option.id,
      delivery_mode: loadDeliveryMode(),
    },
    {
      setMessage: setPlaylistStatus,
      successText: `ZIP download started for ${option.label}.`,
    }
  );
}

async function startJobFlow(payload, handlers) {
  try {
    const created = await postJson("/api/jobs", payload);
    if (created.fallback_notice) {
      setProgressNote(created.fallback_notice);
    } else {
      setProgressNote("");
    }

    if (!created.supports_progress || created.status === "ready") {
      hideProgressPanel();
      startBrowserDownload(`/api/jobs/${created.job_id}/download`, "");
      handlers.setMessage(buildReadyMessage(created, handlers.successText));
      await refreshHistory();
      return;
    }

    activeJobId = created.job_id;
    renderProgress({
      stage_label: "Queued",
      status: created.status,
      progress_percent: null,
      fallback_notice: created.fallback_notice || null,
      items_completed: null,
      items_total: null,
      bytes_downloaded: null,
      bytes_total: null,
      filename: null,
      error: null,
    });
    handlers.setMessage("Server job started. Waiting for progress...");
    await monitorJob(created.job_id, handlers);
  } catch (error) {
    handlers.setMessage(error.message || "Could not start the download job.", true);
  } finally {
    setBusy(false);
  }
}

async function monitorJob(jobId, handlers) {
  showProgressPanel();

  while (activeJobId === jobId) {
    try {
      const payload = await getJson(`/api/jobs/${jobId}`);
      renderProgress(payload);

      if (payload.status === "ready") {
        startBrowserDownload(`/api/jobs/${jobId}/download`, payload.filename || "");
        handlers.setMessage(buildReadyMessage(payload, handlers.successText));
        activeJobId = null;
        window.setTimeout(hideProgressPanel, 2000);
        await refreshHistory();
        return;
      }

      if (payload.status === "failed") {
        handlers.setMessage(payload.error || "The server job failed.", true);
        activeJobId = null;
        await refreshHistory();
        return;
      }
    } catch (error) {
      handlers.setMessage(error.message || "Could not read the job status.", true);
      activeJobId = null;
      return;
    }

    await pause(1000);
  }
}

function renderProgress(payload) {
  showProgressPanel();
  progressStageNode.textContent = payload.stage_label || buildStatusLabel(payload.status);
  progressCopyNode.textContent = buildProgressCopy(payload);

  if (payload.error) {
    progressCopyNode.textContent = payload.error;
  }

  if (payload.fallback_notice) {
    setProgressNote(payload.fallback_notice);
  } else {
    setProgressNote("");
  }

  const meta = buildProgressMeta(payload);
  progressMetaNode.textContent = meta;

  if (typeof payload.progress_percent === "number") {
    progressTrackNode.classList.remove("indeterminate");
    progressFillNode.style.width = `${Math.max(0, Math.min(100, payload.progress_percent))}%`;
  } else {
    progressFillNode.style.width = "38%";
    progressTrackNode.classList.add("indeterminate");
  }

  if (payload.status === "ready") {
    progressTrackNode.classList.remove("indeterminate");
    progressFillNode.style.width = "100%";
  }
}

async function refreshHistory() {
  try {
    historyStatusNode.classList.remove("error");
    historyStatusNode.textContent = "Loading shared history.";
    const entries = await getJson("/api/history");
    renderHistory(entries);
    historyStatusNode.textContent = entries.length
      ? `${entries.length} shared history item${entries.length === 1 ? "" : "s"} loaded.`
      : "No downloads have been recorded yet.";
  } catch (error) {
    historyStatusNode.textContent = error.message || "Could not load shared history.";
    historyStatusNode.classList.add("error");
  }
}

function renderHistory(entries) {
  historyListNode.innerHTML = "";

  if (!entries.length) {
    const empty = document.createElement("article");
    empty.className = "history-item";
    empty.innerHTML = [
      "<header><h3>No history yet</h3><p class=\"history-time\">Waiting</p></header>",
      "<p class=\"status muted\">Completed and failed downloads will appear here.</p>",
    ].join("");
    historyListNode.appendChild(empty);
    return;
  }

  entries.forEach((entry) => {
    const item = document.createElement("article");
    item.className = "history-item";

    const pills = [
      buildPill(entry.kind === "playlist" ? "Playlist" : "Single", ""),
      buildPill(entry.selection_label, ""),
      buildPill(`Requested: ${formatMode(entry.requested_mode)}`, ""),
      buildPill(`Used: ${formatMode(entry.effective_mode)}`, ""),
      buildPill(buildStatusLabel(entry.status), `status-${entry.status}`),
    ];

    if (typeof entry.item_count === "number") {
      pills.push(buildPill(`${entry.item_count} item${entry.item_count === 1 ? "" : "s"}`, ""));
    }
    if (typeof entry.skipped_count === "number" && entry.skipped_count > 0) {
      pills.push(buildPill(`Skipped ${entry.skipped_count}`, ""));
    }

    item.innerHTML = [
      "<header>",
      `<h3>${escapeHtml(entry.title)}</h3>`,
      `<p class="history-time">${escapeHtml(formatTimestamp(entry.created_at))}</p>`,
      "</header>",
      `<div class="history-meta">${pills.join("")}</div>`,
      entry.filename ? `<p class="status muted">${escapeHtml(entry.filename)}</p>` : "",
      entry.fallback_notice ? `<p class="status">${escapeHtml(entry.fallback_notice)}</p>` : "",
      entry.error ? `<p class="history-error">${escapeHtml(entry.error)}</p>` : "",
    ].join("");
    historyListNode.appendChild(item);
  });
}

function activateTab(tabName) {
  tabButtons.forEach((button) => {
    const isActive = button.dataset.tab === tabName;
    button.classList.toggle("active", isActive);
    button.setAttribute("aria-selected", isActive ? "true" : "false");
  });

  tabPanes.forEach((pane) => {
    pane.classList.toggle("hidden", pane.id !== `${tabName}-pane`);
  });

  if (tabName === "history") {
    void refreshHistory();
  }
}

function applyDeliveryMode(mode) {
  const effectiveMode = mode === "server" ? "server" : DEFAULT_DELIVERY_MODE;
  deliveryModeInputs.forEach((input) => {
    input.checked = input.value === effectiveMode;
  });
  renderDeliveryModeSummary(effectiveMode);
}

function renderDeliveryModeSummary(mode) {
  deliveryModeSummaryNode.textContent = `Current mode: ${formatMode(mode)}.`;
}

function loadDeliveryMode() {
  return localStorage.getItem(DELIVERY_MODE_KEY) || DEFAULT_DELIVERY_MODE;
}

function saveDeliveryMode(mode) {
  localStorage.setItem(DELIVERY_MODE_KEY, mode);
}

function buildMetaLabel(format) {
  const bits = [format.ext.toUpperCase()];
  if (format.filesize) {
    bits.push(formatBytes(format.filesize));
  }
  bits.push(format.needs_mux ? "Server merge required" : "Direct eligible");
  return bits.join(" • ");
}

function buildPlaylistEntryMeta(entry) {
  const bits = [entry.url];
  if (entry.duration_seconds) {
    bits.unshift(formatDuration(entry.duration_seconds));
  }
  return bits.join(" • ");
}

function buildProgressMeta(payload) {
  if (typeof payload.progress_percent === "number") {
    return `${payload.progress_percent.toFixed(0)}%`;
  }
  if (typeof payload.bytes_downloaded === "number" && typeof payload.bytes_total === "number") {
    return `${formatBytes(payload.bytes_downloaded)} / ${formatBytes(payload.bytes_total)}`;
  }
  if (typeof payload.items_completed === "number" && typeof payload.items_total === "number") {
    return `${payload.items_completed} / ${payload.items_total} items`;
  }
  return buildStatusLabel(payload.status);
}

function buildProgressCopy(payload) {
  const bits = [];
  if (payload.filename) {
    bits.push(payload.filename);
  }
  if (typeof payload.bytes_downloaded === "number" && typeof payload.bytes_total === "number") {
    bits.push(`${formatBytes(payload.bytes_downloaded)} of ${formatBytes(payload.bytes_total)}`);
  } else if (typeof payload.items_completed === "number" && typeof payload.items_total === "number") {
    bits.push(`${payload.items_completed} of ${payload.items_total} items processed`);
  } else {
    bits.push("Waiting for the next update.");
  }
  return bits.join(" • ");
}

function buildReadyMessage(payload, fallbackText) {
  const filename = payload.filename ? ` ${payload.filename}` : "";
  return fallbackText || `Download started for${filename}.`;
}

function buildPill(label, className) {
  const classes = ["meta-pill"];
  if (className) {
    classes.push(className);
  }
  return `<span class="${classes.join(" ")}">${escapeHtml(label)}</span>`;
}

function buildStatusLabel(status) {
  switch (status) {
    case "queued":
      return "Queued";
    case "extracting":
      return "Extracting";
    case "downloading":
      return "Downloading";
    case "muxing":
      return "Merging";
    case "zipping":
      return "Building ZIP";
    case "ready":
      return "Ready";
    case "failed":
      return "Failed";
    default:
      return "Waiting";
  }
}

function formatMode(mode) {
  return mode === "server" ? "Prepare on server first" : "Direct to this device";
}

function formatTimestamp(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString();
}

function formatDuration(totalSeconds) {
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

function formatBytes(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(value >= 10 || index === 0 ? 0 : 1)} ${units[index]}`;
}

function setBusy(isBusy) {
  convertButton.disabled = isBusy;
  playlistConvertButton.disabled = isBusy;
}

function setStatus(message, isError = false) {
  statusNode.textContent = message;
  statusNode.classList.toggle("error", Boolean(isError));
}

function setPlaylistStatus(message, isError = false) {
  playlistStatusNode.textContent = message;
  playlistStatusNode.classList.toggle("error", Boolean(isError));
}

function showProgressPanel() {
  progressPanelNode.classList.remove("hidden");
}

function hideProgressPanel() {
  progressPanelNode.classList.add("hidden");
  progressTrackNode.classList.remove("indeterminate");
  progressFillNode.style.width = "0";
  setProgressNote("");
}

function setProgressNote(message) {
  progressNoteNode.textContent = message;
  progressNoteNode.classList.toggle("hidden", !message);
}

function openModal() {
  modalNode.classList.remove("hidden");
}

function closeModal() {
  modalNode.classList.add("hidden");
}

function openPlaylistModal() {
  playlistModalNode.classList.remove("hidden");
}

function closePlaylistModal() {
  playlistModalNode.classList.add("hidden");
}

function startBrowserDownload(href, filename) {
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

function pause(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseJsonResponse(response);
}

async function getJson(url) {
  const response = await fetch(url);
  return parseJsonResponse(response);
}

async function parseJsonResponse(response) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || "The request failed.");
  }
  return payload;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}
