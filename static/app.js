const state = {
  status: null,
  recordings: [],
  audioRecordings: [],
  currentView: "library",
  selectedId: null,
  selected: null,
  folder: "",
  tag: "",
  libraryView: "all",
  detailTab: "summary",
  syncTimer: null,
  wasSyncing: false,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.method && options.method !== "GET") headers["X-Pocket-Archive"] = "1";
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
    delete options.json;
  }
  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.add("hidden"), 5200);
}

function formatDate(value) {
  if (!value) return "Date unknown";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    weekday: "short", year: "numeric", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit",
  }).format(date);
}

function formatDuration(seconds) {
  const total = Math.round(Number(seconds || 0));
  if (!total) return "Duration unknown";
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}h ${m}m` : `${m}m ${String(s).padStart(2, "0")}s`;
}

function formatBytes(bytes) {
  const value = Number(bytes || 0);
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let size = value / 1024;
  let unit = units[0];
  for (let i = 1; i < units.length && size >= 1024; i++) {
    size /= 1024;
    unit = units[i];
  }
  return `${size.toFixed(size >= 100 ? 0 : 1)} ${unit}`;
}

function timestamp(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds || 0)));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function inlineMarkdown(text) {
  let out = esc(text);
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  return out;
}

function markdownToHtml(markdown) {
  const lines = String(markdown || "").split(/\r?\n/);
  const html = [];
  let listType = null;
  let inCode = false;
  let code = [];
  let table = [];

  const closeList = () => {
    if (listType) html.push(`</${listType}>`);
    listType = null;
  };
  const flushTable = () => {
    if (!table.length) return;
    const rows = table.filter((row) => !/^\s*\|?\s*:?-{3,}/.test(row));
    html.push("<table>");
    rows.forEach((row, index) => {
      const cells = row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const tag = index === 0 ? "th" : "td";
      html.push(`<tr>${cells.map((cell) => `<${tag}>${inlineMarkdown(cell)}</${tag}>`).join("")}</tr>`);
    });
    html.push("</table>");
    table = [];
  };

  for (const rawLine of lines) {
    const line = rawLine.trimEnd();
    if (line.trim().startsWith("```")) {
      closeList(); flushTable();
      if (inCode) {
        html.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
        code = []; inCode = false;
      } else inCode = true;
      continue;
    }
    if (inCode) { code.push(rawLine); continue; }
    if (/^\s*\|.*\|\s*$/.test(line)) { closeList(); table.push(line); continue; }
    flushTable();
    if (!line.trim()) { closeList(); continue; }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      closeList();
      const level = Math.min(4, heading[1].length);
      html.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    const unordered = line.match(/^\s*[-*]\s+(.*)$/);
    const ordered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (unordered || ordered) {
      const wanted = unordered ? "ul" : "ol";
      if (listType !== wanted) { closeList(); html.push(`<${wanted}>`); listType = wanted; }
      let content = (unordered || ordered)[1];
      const task = content.match(/^\[([ xX])\]\s+(.*)$/);
      if (task) content = `${task[1].toLowerCase() === "x" ? "☑" : "☐"} ${task[2]}`;
      html.push(`<li>${inlineMarkdown(content)}</li>`);
      continue;
    }
    closeList();
    if (line.trim().startsWith(">")) {
      html.push(`<blockquote>${inlineMarkdown(line.trim().replace(/^>\s?/, ""))}</blockquote>`);
    } else if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) {
      html.push("<hr>");
    } else {
      html.push(`<p>${inlineMarkdown(line.trim())}</p>`);
    }
  }
  closeList(); flushTable();
  if (inCode) html.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
  return html.join("\n");
}

async function loadStatus() {
  state.status = await api("/api/status");
  renderStatus();
  return state.status;
}

function renderStatus() {
  const status = state.status;
  if (!status) return;
  $("#versionFooter").textContent = `Pocket Archive ${status.version}`;
  $("#setupBanner").classList.toggle("hidden", status.configured);
  const sync = status.sync || {};
  $("#syncStatus").textContent = sync.message || (status.last_sync_at ? `Last sync ${formatDate(status.last_sync_at)}` : "Not synced yet");
  $("#syncBtn").disabled = Boolean(sync.running);
  $("#syncBtn").textContent = sync.running ? "Syncing…" : "Sync now";
  $("#syncDetail").textContent = sync.running
    ? `${sync.message || "Syncing…"} (${sync.current || 0}/${sync.total || 0})`
    : (sync.message || "No sync has run yet.");
  const syncErrors = (sync.errors && sync.errors.length)
    ? sync.errors
    : ((status.last_sync_result || {}).errors || []);
  $("#syncErrors").innerHTML = syncErrors.map((error) => `<li>${esc(error)}</li>`).join("");
  $("#syncErrors").classList.toggle("hidden", !syncErrors.length);
  const syncWarnings = (sync.warnings && sync.warnings.length)
    ? sync.warnings
    : ((status.last_sync_result || {}).warnings || []);
  $("#syncWarnings").innerHTML = syncWarnings.map((warning) => `<li>${esc(warning)}</li>`).join("");
  $("#syncWarnings").classList.toggle("hidden", !syncWarnings.length);
  const stats = status.stats || {};
  $("#stats").innerHTML = [
    [stats.recordings || 0, "recordings kept locally"],
    [stats.hours || 0, "hours recorded"],
    [formatBytes(stats.bytes), "local archive size"],
    [formatBytes(stats.audio_bytes), "audio size"],
    [stats.missing_audio || 0, "missing audio"],
    [stats.missing_summary || 0, "missing summary"],
    [stats.missing_transcript || 0, "missing transcript"],
  ].map(([value, label]) => `<div class="stat"><strong>${esc(value)}</strong><span>${esc(label)}</span></div>`).join("");

  const folders = status.folders || [];
  $("#folderList").innerHTML = `
    <button class="folder-btn ${state.folder === "" ? "active" : ""}" data-folder="">
      <span>All folders</span><span class="count">${stats.recordings || 0}</span>
    </button>
    ${folders.map((folder) => `
      <button class="folder-btn ${state.folder === folder.name ? "active" : ""}" data-folder="${esc(folder.name)}">
        <span>${esc(folder.name)}<small class="folder-size">${esc(formatBytes(folder.total_bytes))} total · ${esc(formatBytes(folder.audio_bytes))} audio</small></span><span class="count">${folder.count}</span>
      </button>`).join("")}`;
  $$("#folderList .folder-btn").forEach((button) => {
    button.addEventListener("click", () => {
      state.folder = button.dataset.folder;
      renderStatus();
      loadRecordings();
    });
  });
  $("#renameFolderBtn").classList.toggle("hidden", !state.folder);

  const tags = status.tags || [];
  $("#tagList").innerHTML = tags.length ? tags.map((tag) => `
    <button class="tag-btn ${state.tag === tag.name ? "active" : ""}" data-tag="${esc(tag.name)}">
      <span>${esc(tag.name)}</span><span class="count">${tag.count}</span>
    </button>`).join("") : `<p class="muted small">Tags appear after sync or import.</p>`;
  $$("#tagList .tag-btn").forEach((button) => {
    button.addEventListener("click", () => {
      state.tag = state.tag === button.dataset.tag ? "" : button.dataset.tag;
      renderStatus();
      loadRecordings();
    });
  });

  $("#apiKeyState").textContent = status.configured
    ? `Saved key: ${status.api_key_masked}. It is stored only in the local config file.`
    : "No key saved yet.";
  $("#archivePathInput").value = status.archive_path_setting || status.archive_path || "~/PocketArchive";
  $("#autoSyncSelect").value = String(status.auto_sync_minutes || 0);
  $("#downloadAudioInput").checked = Boolean(status.download_audio);
  $("#compressAudioInput").checked = status.compress_audio !== false;
  $("#audioBitrateSelect").value = String(status.audio_bitrate_kbps || 32);
  const compression = status.compression || {};
  $("#compressionDetail").textContent = compression.message || "Existing audio has not been compressed in this session.";
  $("#compressExistingBtn").disabled = Boolean(compression.running || sync.running);
  $("#compressExistingBtn").textContent = compression.running ? "Compressing existing audio…" : "Compress existing audio in library";
  $("#hostSelect").value = status.host || "127.0.0.1";
  $("#portInput").value = status.port || 8766;
  $("#accessNote").textContent = status.host === "0.0.0.0"
    ? `Home-network access is selected. After restarting, open ${status.network_url || "the Mac's LAN address"} from another device on your Wi-Fi. There is no login.`
    : `This computer only: ${status.local_url || "http://127.0.0.1:8766"}. Choose Home network, save, and restart to use ${status.network_url || "the Mac's LAN address"} from another device. There is no login on the home network.`;

  const google = status.google || {};
  $("#googleStatus").textContent = google.connected && google.granted_scopes && !google.drive_scope_granted
    ? "Connected to Google, but Drive access was not granted. Add the drive.file scope under Google Auth Platform → Data Access, then Disconnect and Connect Google again."
    : google.connected
    ? `Connected to Google${google.email ? ` as ${google.email}` : ""}. Docs go to ${google.root_folder_name || "Pocket Archive"} / Local folder / Year / Month.`
    : google.configured
      ? "Google OAuth credentials are saved. Choose Connect Google to authorize access."
      : "Google is not connected. Add OAuth credentials from your Google Cloud project to begin.";
  if (document.activeElement !== $("#googleClientIdInput")) $("#googleClientIdInput").value = google.client_id || "";
  $("#googleSecretState").textContent = google.client_secret_saved ? "A client secret is saved locally." : "No client secret saved yet.";
  if (document.activeElement !== $("#googleRootFolderInput")) $("#googleRootFolderInput").value = google.root_folder_name || "Pocket Archive";
  $("#googleAutoSyncInput").checked = Boolean(google.auto_sync);
  $("#googleIncludeTranscriptInput").checked = Boolean(google.include_transcript);
  $("#googleConnectBtn").disabled = !google.configured;
  $("#googleDisconnectBtn").disabled = !google.connected;
  $("#googleSyncAllBtn").disabled = !google.connected || Boolean(google.sync?.running);
  $("#googleSyncFolderBtn").disabled = !google.connected || Boolean(google.sync?.running);
  $("#googleSyncAllBtn").textContent = google.sync?.running ? "Syncing to Google Docs…" : "Sync all summaries to Google Docs";
  $("#googleSyncDetail").textContent = google.sync?.message || "";
  const googleErrors = google.sync?.errors || [];
  $("#googleSyncErrors").innerHTML = googleErrors.map((error) => `<li>${esc(error)}</li>`).join("");
  $("#googleSyncErrors").classList.toggle("hidden", !googleErrors.length);
  const googleRootLink = $("#googleRootLink");
  googleRootLink.href = google.root_folder_url || "#";
  googleRootLink.classList.toggle("hidden", !google.root_folder_url);

  if ((sync.running || (status.compression || {}).running || google.sync?.running) && !state.syncTimer) {
    state.wasSyncing = true;
    state.syncTimer = setInterval(pollSync, 1200);
  }
}

async function pollSync() {
  try {
    await loadStatus();
    if (!state.status.sync.running && !(state.status.compression || {}).running && !state.status.google?.sync?.running) {
      clearInterval(state.syncTimer);
      state.syncTimer = null;
      await loadRecordings();
      if (state.currentView === "audio") await loadAudioRecordings();
      if (state.selectedId) await selectRecording(state.selectedId, false);
      if (state.wasSyncing) toast(state.status.sync.message || "Sync finished.");
      state.wasSyncing = false;
    }
  } catch (error) {
    clearInterval(state.syncTimer);
    state.syncTimer = null;
    toast(error.message);
  }
}

async function startSync(options = {}) {
  if (!state.status?.configured) {
    showView("settings");
    toast("Add your Pocket API key first.");
    return;
  }
  try {
    await api("/api/sync", { method: "POST", json: options });
    state.wasSyncing = true;
    await loadStatus();
    if (!state.syncTimer) state.syncTimer = setInterval(pollSync, 1200);
  } catch (error) {
    toast(error.message);
  }
}

async function loadRecordings() {
  const params = new URLSearchParams({
    q: $("#searchInput").value.trim(),
    folder: state.folder,
    tag: state.tag,
    view: state.libraryView,
    sort: $("#sortSelect").value,
  });
  const data = await api(`/api/recordings?${params}`);
  state.recordings = data.recordings;
  renderRecordings();
}

function badges(record) {
  const tags = [...(record.tags || []).map((t) => t.name), ...(record.local_tags || [])].filter(Boolean);
  return `<div class="badges">
    <span class="badge ${record.has_audio ? "good" : "warn"}">${record.has_audio ? "Audio saved" : "No audio"}</span>
    <span class="badge ${record.has_summary ? "good" : "warn"}">${record.has_summary ? "Summary" : "No summary"}</span>
    <span class="badge ${record.has_transcript ? "good" : "warn"}">${record.has_transcript ? "Transcript" : "No transcript"}</span>
    ${tags.slice(0, 4).map((tag) => `<span class="badge tag">${esc(tag)}</span>`).join("")}
  </div>`;
}

function renderRecordings() {
  $("#listMeta").textContent = `${state.recordings.length} recording${state.recordings.length === 1 ? "" : "s"}${state.folder ? ` in ${state.folder}` : ""}${state.tag ? ` tagged ${state.tag}` : ""}`;
  const list = $("#recordingList");
  if (!state.recordings.length) {
    list.innerHTML = `<div class="empty-detail"><h2>Nothing here yet</h2><p>${state.status?.configured ? "Run Sync now, or change the search/filter." : "Connect Pocket in Settings, then sync. You can also import exported files."}</p></div>`;
    return;
  }
  list.innerHTML = state.recordings.map((record) => `
    <button class="recording-card ${record.id === state.selectedId ? "active" : ""}" data-id="${esc(record.id)}">
      <h3>${record.favorite ? "★ " : ""}${esc(record.title || "Untitled recording")}</h3>
      <div class="recording-meta">
        <span>${esc(formatDate(record.recording_at))}</span>
        <span>${esc(formatDuration(record.duration))}</span>
        <span>${esc(record.local_folder || "Inbox")}</span>
      </div>
      ${record.snippet ? `<p class="snippet">${esc(record.snippet)}</p>` : ""}
      ${badges(record)}
    </button>`).join("");
  $$("#recordingList .recording-card").forEach((card) => {
    card.addEventListener("click", () => selectRecording(card.dataset.id));
  });
}

async function selectRecording(id, scroll = true) {
  state.selectedId = id;
  renderRecordings();
  const data = await api(`/api/recordings/${encodeURIComponent(id)}`);
  state.selected = data.recording;
  renderDetail();
  if (scroll && window.innerWidth <= 980) $("#detailPanel").scrollIntoView({ behavior: "smooth" });
}

function actionCompleted(action) {
  return action.local_completed !== undefined ? Boolean(action.local_completed) : Boolean(action.completed);
}


const ACTION_ICONS = {
  bundle: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 17v3h16v-3"/>',
  summary: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v5h5"/><path d="M10 13h5M10 17h5"/>',
  transcript: '<path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  audio: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
  copy: '<rect x="9" y="9" width="11" height="11"/><path d="M5 15V4h11"/>',
  clipboard: '<rect x="6" y="4" width="12" height="17"/><path d="M9 4a3 3 0 0 1 6 0"/><path d="M9 12h6M9 16h4"/>',
  folder: '<path d="M3 7h6l2 2h10v10H3z"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 3v5h-5"/>',
  upload: '<path d="M12 16V5"/><path d="m7 9 5-5 5 5"/><path d="M5 20h14"/>',
  external: '<path d="M14 4h6v6"/><path d="M20 4 11 13"/><path d="M19 14v6H5V5h6"/>',
};
function actionIcon(name, label) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">${ACTION_ICONS[name]}</svg><span>${label}</span>`;
}

function renderDetail() {
  const record = state.selected;
  if (!record) return;
  const tags = [...(record.tags || []).map((t) => t.name), ...(record.local_tags || [])].filter(Boolean);
  const speakers = (record.speakers || []).map((s) => s.name).filter(Boolean);
  const folders = state.status?.folders || [];
  const isTrash = Boolean(record.trashed_at);
  $("#detailPanel").innerHTML = `
    <div class="detail-head">
      <div>
        <h2>${esc(record.title || "Untitled recording")}</h2>
        <div class="detail-meta">
          ${esc(formatDate(record.recording_at))} · ${esc(formatDuration(record.duration))} · ${esc(record.local_folder || "Inbox")} · Audio: ${record.file_info?.audio ? `${esc(formatBytes(record.file_info.audio.size))} (${esc(record.file_info.audio.name)}${record.audio_compressed ? `, ${esc(record.audio_bitrate_kbps || "")} kbps AAC` : ""})` : (record.audio_unavailable ? "unavailable from Pocket" : "not saved")}
          ${speakers.length ? `<br>Speakers: ${esc([...new Set(speakers)].join(", "))}` : ""}
          ${tags.length ? `<br>Tags: ${esc([...new Set(tags)].join(", "))}` : ""}
          <br><span title="${esc(record.path)}">Local folder: ${esc(record.relative_path || record.path)}</span>
          ${record.remote_summary_available === false && record.has_summary ? `<br><strong>Pocket no longer returns this summary; your local copy is preserved.</strong>` : ""}
        </div>
      </div>
      <button id="favoriteBtn" class="favorite-btn ${record.favorite ? "on" : ""}" title="Favorite" aria-label="Toggle favorite">★</button>
    </div>

    ${record.has_audio ? `
      <div class="audio-box">
        <div class="audio-controls">
          <strong>Audio</strong>
          <button class="btn small" data-seek="-15">−15s</button>
          <button class="btn small" data-seek="15">+15s</button>
          <label style="margin:0">Speed
            <select id="speedSelect">
              <option>0.75</option><option selected>1</option><option>1.25</option><option>1.5</option><option>2</option>
            </select>
          </label>
          <span id="audioTime">00:00</span>
        </div>
        <audio id="audioPlayer" controls preload="metadata" src="/api/recordings/${encodeURIComponent(record.id)}/audio"></audio>
      </div>` : `<div class="audio-box"><strong>No local audio file yet.</strong><br>Run sync again, or check “Needs attention” after Pocket finishes processing.</div>`}

    <h3 class="actions-heading">Actions</h3>
    <div class="detail-actions action-toolbar">
      <a class="btn action-btn" data-tip="Download bundle (.zip)" title="Download bundle (.zip)" aria-label="Download bundle (.zip)" href="/api/recordings/${encodeURIComponent(record.id)}/bundle">${actionIcon("bundle", "Bundle")}</a>
      ${record.has_summary ? `<a class="btn action-btn" data-tip="Download Summary .md" title="Download Summary .md" aria-label="Download Summary .md" href="/api/recordings/${encodeURIComponent(record.id)}/download?kind=summary">${actionIcon("summary", "Summary")}</a>` : ""}
      ${record.file_info?.summary_original ? `<a class="btn action-btn" data-tip="Download original summary" title="Download original summary" aria-label="Download original summary" href="/api/recordings/${encodeURIComponent(record.id)}/download?kind=summary_original">${actionIcon("summary", "Orig. summary")}</a>` : ""}
      ${record.has_transcript ? `<a class="btn action-btn" data-tip="Download Transcript .txt" title="Download Transcript .txt" aria-label="Download Transcript .txt" href="/api/recordings/${encodeURIComponent(record.id)}/download?kind=transcript_text">${actionIcon("transcript", "Transcript")}</a>` : ""}
      ${record.file_info?.transcript_original ? `<a class="btn action-btn" data-tip="Download original transcript" title="Download original transcript" aria-label="Download original transcript" href="/api/recordings/${encodeURIComponent(record.id)}/download?kind=transcript_original">${actionIcon("transcript", "Orig. transcript")}</a>` : ""}
      ${record.has_audio ? `<a class="btn action-btn" data-tip="Download audio file" title="Download audio file" aria-label="Download audio file" href="/api/recordings/${encodeURIComponent(record.id)}/download?kind=audio">${actionIcon("audio", "Audio")}</a>` : ""}
      <button class="btn action-btn" data-tip="Copy summary" title="Copy summary" aria-label="Copy summary" id="copySummaryBtn">${actionIcon("copy", "Copy summary")}</button>
      <button class="btn action-btn" data-tip="Copy transcript" title="Copy transcript" aria-label="Copy transcript" id="copyTranscriptBtn">${actionIcon("clipboard", "Copy transcript")}</button>
      <button class="btn action-btn" data-tip="Reveal folder" title="Reveal folder" aria-label="Reveal folder" id="revealBtn">${actionIcon("folder", "Folder")}</button>
      ${!isTrash ? `<button class="btn action-btn" data-tip="Refresh from Pocket (replace audio)" title="Refresh from Pocket (replace audio)" aria-label="Refresh from Pocket (replace audio)" id="refreshPocketBtn">${actionIcon("refresh", "Refresh")}</button>` : ""}
      ${!isTrash ? `<button class="btn action-btn" data-tip="${record.google_doc_id ? "Update Google Doc" : "Sync to Google Docs"}" title="${record.google_doc_id ? "Update Google Doc" : "Sync to Google Docs"}" aria-label="${record.google_doc_id ? "Update Google Doc" : "Sync to Google Docs"}" id="googleSyncBtn">${actionIcon("upload", record.google_doc_id ? "Update Doc" : "Sync Doc")}</button>` : ""}
      ${record.google_doc_url ? `<a class="btn action-btn" data-tip="Open Google Doc" title="Open Google Doc" aria-label="Open Google Doc" href="${esc(record.google_doc_url)}" target="_blank" rel="noopener">${actionIcon("external", "Open Doc")}</a>` : ""}
    </div>

    <div class="organize-grid">
      <label>Local folder
        <select id="moveFolderSelect">
          ${folders.map((folder) => `<option value="${esc(folder.name)}" ${folder.name === record.local_folder ? "selected" : ""}>${esc(folder.name)}</option>`).join("")}
        </select>
      </label>
      <label>Local tags (comma-separated)
        <input id="localTagsInput" value="${esc((record.local_tags || []).join(", "))}" placeholder="client, follow-up">
      </label>
      <label>Local title
        <input id="localTitleInput" value="${esc(record.title || "")}">
      </label>
      <div>
        <span class="field-note">Folder, title, tags, favorite, notes, and action-item checks are local and survive sync.</span><br>
        <button class="btn" id="saveOrganizeBtn" style="margin-top:8px">Save organization</button>
      </div>
    </div>

    <div class="tabs" role="tablist">
      ${[["summary", "Summary"], ["mindmap", "Mind map"], ["actions", `Action items (${(record.action_items || []).length})`], ["transcript", "Transcript"], ["notes", "My notes"]].map(([key, label]) => `
        <button class="tab-btn ${state.detailTab === key ? "active" : ""}" data-tab="${key}">${label}</button>`).join("")}
    </div>
    <div id="detailTabContent"></div>

    <hr style="border:0;border-top:1px solid var(--line);margin:28px 0">
    <div class="detail-actions">
      ${isTrash ? `
        <button class="btn primary" id="restoreBtn">Restore local copy</button>
        <button class="btn danger-outline" id="deleteBtn">Permanently delete local copy</button>
      ` : `<button class="btn danger-outline" id="trashBtn">Move local copy to trash</button>`}
      <span class="muted small">These actions never change or delete anything in Pocket.</span>
    </div>`;

  $("#favoriteBtn").addEventListener("click", async () => {
    await updateSelected({ favorite: !record.favorite });
  });
  $$("[data-seek]").forEach((button) => button.addEventListener("click", () => {
    const audio = $("#audioPlayer");
    if (audio) audio.currentTime = Math.max(0, audio.currentTime + Number(button.dataset.seek));
  }));
  const audio = $("#audioPlayer");
  if (audio) {
    $("#speedSelect").addEventListener("change", (event) => { audio.playbackRate = Number(event.target.value); });
    audio.addEventListener("timeupdate", () => {
      $("#audioTime").textContent = `${timestamp(audio.currentTime)} / ${timestamp(audio.duration || record.duration)}`;
      highlightSegment(audio.currentTime);
    });
  }
  $("#copySummaryBtn").addEventListener("click", () => copyText(record.summary_markdown || "", "Summary copied."));
  $("#copyTranscriptBtn").addEventListener("click", () => copyText(record.transcript_text || "", "Transcript copied."));
  $("#revealBtn").addEventListener("click", async () => {
    try {
      const data = await api(`/api/recordings/${encodeURIComponent(record.id)}/reveal`, { method: "POST", json: {} });
      toast(data.message || record.path);
    } catch (error) { toast(error.message); }
  });
  const refreshPocketBtn = $("#refreshPocketBtn");
  if (refreshPocketBtn) refreshPocketBtn.addEventListener("click", async () => {
    if (!confirm("Replace the local audio, summary, and transcript with Pocket's current version? Use this after trimming in Pocket. Your local notes, folder, tags, and favorite stay.")) return;
    refreshPocketBtn.disabled = true;
    refreshPocketBtn.textContent = "Refreshing from Pocket…";
    try {
      const data = await api(`/api/recordings/${encodeURIComponent(record.id)}/refresh`, { method: "POST", json: {} });
      state.selected = data.recording;
      await loadStatus();
      await loadRecordings();
      renderDetail();
      toast(data.message || "Refreshed from Pocket.");
    } catch (error) {
      toast(error.message);
      refreshPocketBtn.disabled = false;
      refreshPocketBtn.textContent = "Refresh from Pocket (replace audio)";
    }
  });
  const googleSyncBtn = $("#googleSyncBtn");
  if (googleSyncBtn) googleSyncBtn.addEventListener("click", async () => {
    googleSyncBtn.disabled = true;
    googleSyncBtn.textContent = "Syncing to Google Docs…";
    try {
      const data = await api(`/api/recordings/${encodeURIComponent(record.id)}/google-sync`, { method: "POST", json: { force: true } });
      state.selected = data.recording;
      await loadStatus();
      await loadRecordings();
      renderDetail();
      toast(data.message || "Synced to Google Docs.");
    } catch (error) {
      toast(error.message);
      googleSyncBtn.disabled = false;
      googleSyncBtn.textContent = record.google_doc_id ? "Update Google Doc" : "Sync to Google Docs";
    }
  });
  $("#saveOrganizeBtn").addEventListener("click", async () => {
    await updateSelected({
      local_folder: $("#moveFolderSelect").value,
      local_tags: $("#localTagsInput").value,
      title: $("#localTitleInput").value,
    });
    toast("Organization saved locally.");
  });
  $$(".tab-btn").forEach((button) => button.addEventListener("click", () => {
    state.detailTab = button.dataset.tab;
    renderDetail();
  }));
  const trashBtn = $("#trashBtn");
  if (trashBtn) trashBtn.addEventListener("click", async () => {
    if (!confirm("Move this local copy to Pocket Archive trash? Pocket itself will not be changed, and sync will not recreate it until you restore it.")) return;
    await api(`/api/recordings/${encodeURIComponent(record.id)}/trash`, { method: "POST", json: {} });
    state.selected = null; state.selectedId = null;
    $("#detailPanel").innerHTML = `<div class="empty-detail"><h2>Moved to local trash</h2><p>Restore it from the Local trash view if needed.</p></div>`;
    await loadStatus(); await loadRecordings();
  });
  const restoreBtn = $("#restoreBtn");
  if (restoreBtn) restoreBtn.addEventListener("click", async () => {
    const data = await api(`/api/recordings/${encodeURIComponent(record.id)}/restore`, { method: "POST", json: {} });
    state.selected = data.recording;
    await loadStatus(); await loadRecordings(); renderDetail();
  });
  const deleteBtn = $("#deleteBtn");
  if (deleteBtn) deleteBtn.addEventListener("click", async () => {
    if (!confirm("Permanently delete this local copy? This cannot be undone. Pocket itself will not be changed.")) return;
    await api(`/api/recordings/${encodeURIComponent(record.id)}/delete`, { method: "POST", json: { confirm: "DELETE" } });
    state.selected = null; state.selectedId = null;
    $("#detailPanel").innerHTML = `<div class="empty-detail"><h2>Local copy deleted</h2></div>`;
    await loadStatus(); await loadRecordings();
  });
  renderDetailTab();
}


function mindMapRoots(record) {
  const nodes = record.mind_map?.nodes || [];
  if (nodes.length) {
    const byId = new Map(nodes.map((node) => [String(node.node_id), { ...node, children: [] }]));
    const roots = [];
    byId.forEach((node) => {
      const parent = byId.get(String(node.parent_node_id || ""));
      if (parent && parent !== node) parent.children.push(node);
      else roots.push(node);
    });
    return { roots, source: "Pocket mind map" };
  }
  const root = { title: record.title || "Recording", color: "#ea580c", children: [] };
  let current = null;
  String(record.summary_markdown || "").split("\n").forEach((line) => {
    const heading = line.match(/^#{2,4}\s+(.+)$/);
    const bullet = line.match(/^\s*[-*+]\s+(?:\[[ xX]\]\s+)?(.+)$/);
    if (heading && !/^summary$/i.test(heading[1].trim())) {
      current = { title: heading[1].replace(/\*\*/g, "").trim(), children: [] };
      root.children.push(current);
    } else if (bullet) {
      const text = bullet[1].replace(/\*\*/g, "").trim();
      if (!text) return;
      if (!current) {
        current = { title: "Key points", children: [] };
        root.children.push(current);
      }
      if (current.children.length < 8) current.children.push({ title: text, children: [] });
    }
  });
  if ((record.action_items || []).length) {
    root.children.push({
      title: "Action items",
      children: record.action_items.slice(0, 8).map((action) => ({ title: action.text, children: [] })),
    });
  }
  return { roots: root.children.length ? [root] : [], source: "Generated from the summary" };
}

function renderMindMap(record) {
  const { roots, source } = mindMapRoots(record);
  if (!roots.length) return `<p class="muted">No mind map or summary outline is available for this recording yet.</p>`;
  const renderNode = (node, depth = 0) => `
    <li class="mind-node depth-${Math.min(depth, 4)}">
      <details ${depth < 2 ? "open" : ""}>
        <summary><span class="mind-dot" style="background:${esc(node.color || "#ea580c")}"></span><span>${esc(node.title)}</span>${node.children?.length ? `<small>${node.children.length}</small>` : ""}</summary>
        ${node.children?.length ? `<ul>${node.children.map((child) => renderNode(child, depth + 1)).join("")}</ul>` : ""}
      </details>
    </li>`;
  return `<div class="mind-map-wrap"><p class="muted small">${esc(source)} · click a branch to expand or collapse it.</p><ul class="mind-map">${roots.map((root) => renderNode(root)).join("")}</ul></div>`;
}

function renderDetailTab() {
  const record = state.selected;
  const container = $("#detailTabContent");
  if (!record || !container) return;
  if (state.detailTab === "summary") {
    container.innerHTML = record.summary_markdown
      ? `<article class="markdown">${markdownToHtml(record.summary_markdown)}</article>`
      : `<p class="muted">No summary has been downloaded for this recording yet. Pocket may still be processing it, the plan may not include it, or it may have expired before the first sync.</p>`;
    return;
  }
  if (state.detailTab === "mindmap") {
    container.innerHTML = renderMindMap(record);
    return;
  }
  if (state.detailTab === "actions") {
    const actions = record.action_items || [];
    container.innerHTML = actions.length ? `<div class="action-list">${actions.map((action) => {
      const key = String(action.id || action.text);
      const done = actionCompleted(action);
      return `<label class="action-item ${done ? "done" : ""}">
        <input type="checkbox" data-action-key="${esc(key)}" ${done ? "checked" : ""}>
        <span>${esc(action.text)}${action.assignee ? `<br><small>Owner: ${esc(action.assignee)}</small>` : ""}${action.due_date ? `<br><small>Due: ${esc(action.due_date)}</small>` : ""}</span>
      </label>`;
    }).join("")}</div>` : `<p class="muted">No action items were downloaded for this recording.</p>`;
    $$("[data-action-key]").forEach((checkbox) => checkbox.addEventListener("change", async () => {
      await updateSelected({ action_completed: { [checkbox.dataset.actionKey]: checkbox.checked } }, false);
      renderDetailTab();
    }));
    return;
  }
  if (state.detailTab === "transcript") {
    const segments = record.transcript_segments || [];
    container.innerHTML = `
      <div class="transcript-tools">
        <input id="transcriptSearch" type="search" placeholder="Find in transcript…">
        <label class="check-row" style="margin:0"><input id="followAudio" type="checkbox" checked> Follow audio</label>
      </div>
      <div id="segmentList">${segments.length ? segments.map((segment, index) => `
        <button class="segment" data-index="${index}" data-start="${Number(segment.start || 0)}" data-end="${Number(segment.end || 0)}">
          <time>${timestamp(segment.start)}</time>
          <span class="speaker">${esc(segment.speaker_name || segment.speaker || "Speaker")}</span>
          <span class="text">${esc(segment.text)}</span>
        </button>`).join("") : `<p class="muted">No transcript has been downloaded yet.</p>`}</div>`;
    $$("#segmentList .segment").forEach((segment) => segment.addEventListener("click", () => {
      const audio = $("#audioPlayer");
      if (audio) {
        audio.currentTime = Number(segment.dataset.start || 0);
        audio.play();
      }
    }));
    $("#transcriptSearch").addEventListener("input", (event) => {
      const q = event.target.value.trim().toLowerCase();
      $$("#segmentList .segment").forEach((segment) => {
        segment.style.display = !q || segment.textContent.toLowerCase().includes(q) ? "" : "none";
      });
    });
    return;
  }
  if (state.detailTab === "notes") {
    container.innerHTML = `
      <label>My notes
        <textarea id="notesInput" rows="14" placeholder="Add your own notes. They are saved as notes.md inside this recording's folder and are never overwritten by sync.">${esc(record.notes || "")}</textarea>
      </label>
      <button class="btn primary" id="saveNotesBtn">Save notes</button>`;
    $("#saveNotesBtn").addEventListener("click", async () => {
      await updateSelected({ notes: $("#notesInput").value }, false);
      toast("Notes saved in the recording folder.");
    });
  }
}

function highlightSegment(currentTime) {
  if (state.detailTab !== "transcript") return;
  let active = null;
  $$("#segmentList .segment").forEach((segment) => {
    const start = Number(segment.dataset.start || 0);
    const end = Number(segment.dataset.end || 0);
    const isActive = currentTime >= start && (end === 0 || currentTime < Math.max(end, start + 1));
    segment.classList.toggle("active", isActive);
    if (isActive) active = segment;
  });
  if (active && $("#followAudio")?.checked) {
    active.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

async function updateSelected(updates, rerender = true) {
  const record = state.selected;
  const data = await api(`/api/recordings/${encodeURIComponent(record.id)}/update`, {
    method: "POST",
    json: updates,
  });
  state.selected = data.recording;
  await loadStatus();
  await loadRecordings();
  if (rerender) renderDetail();
}

async function copyText(text, message) {
  if (!text) { toast("Nothing to copy yet."); return; }
  // navigator.clipboard only works in secure contexts (https or localhost).
  // On the home network (http://10.0.0.x) browsers block it, so fall back to
  // the legacy textarea copy, which still works over plain http.
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      toast(message);
      return;
    } catch { /* fall through to legacy copy */ }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.top = "0";
  area.style.left = "0";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.focus();
  area.select();
  area.setSelectionRange(0, area.value.length);
  let copied = false;
  try { copied = document.execCommand("copy"); } catch { copied = false; }
  if (copied) {
    area.remove();
    toast(message);
    return;
  }
  // Last resort: leave the text visible and selected for manual copy.
  area.style.opacity = "1";
  area.style.top = "16px";
  area.style.left = "16px";
  area.style.width = "min(720px, calc(100vw - 32px))";
  area.style.height = "240px";
  area.style.zIndex = "100";
  area.select();
  toast("Press Ctrl+C (or Cmd+C) to copy the selected text, then click elsewhere to close.");
  area.addEventListener("blur", () => area.remove(), { once: true });
}

async function loadAudioRecordings() {
  const data = await api("/api/recordings?view=all&sort=newest");
  state.audioRecordings = data.recordings;
  renderAudio();
}

function audioSize(record) {
  return Number(record.file_info?.audio?.size || 0);
}

function renderAudio() {
  const folders = [...(state.status?.folders || [])].sort((a, b) => Number(b.total_bytes || 0) - Number(a.total_bytes || 0));
  const totalFolderBytes = folders.reduce((sum, folder) => sum + Number(folder.total_bytes || 0), 0);
  $("#folderSpace").innerHTML = folders.map((folder) => {
    const percent = totalFolderBytes ? (Number(folder.total_bytes || 0) / totalFolderBytes) * 100 : 0;
    return `<div class="folder-space-card">
      <div class="folder-space-head"><strong>${esc(folder.name)}</strong><span>${esc(formatBytes(folder.total_bytes))}</span></div>
      <div class="space-bar"><span style="width:${percent.toFixed(1)}%"></span></div>
      <div class="folder-space-meta">${folder.count} recording${folder.count === 1 ? "" : "s"} · ${folder.audio_count || 0} audio file${folder.audio_count === 1 ? "" : "s"} · ${esc(formatBytes(folder.audio_bytes))} audio · ${percent.toFixed(1)}% of folders</div>
    </div>`;
  }).join("") || `<p class="muted">No folders yet.</p>`;

  const query = $("#audioSearchInput").value.trim().toLowerCase();
  const sort = $("#audioSortSelect").value;
  let records = state.audioRecordings.filter((record) =>
    !query || `${record.title || ""} ${record.local_folder || ""}`.toLowerCase().includes(query)
  );
  records = [...records].sort((a, b) => {
    if (sort === "size-asc") return audioSize(a) - audioSize(b);
    if (sort === "newest") return String(b.recording_at || "").localeCompare(String(a.recording_at || ""));
    if (sort === "title") return String(a.title || "").localeCompare(String(b.title || ""));
    if (sort === "longest") return Number(b.duration || 0) - Number(a.duration || 0);
    return audioSize(b) - audioSize(a);
  });
  const all = state.audioRecordings;
  const withAudio = all.filter((record) => audioSize(record) > 0);
  const totalAudio = withAudio.reduce((sum, record) => sum + audioSize(record), 0);
  const compressed = withAudio.filter((record) => record.audio_compressed).length;
  $("#audioSummary").textContent = `${withAudio.length} audio files · ${formatBytes(totalAudio)} total audio · ${compressed} compressed · ${all.length - withAudio.length} without local audio · ${formatBytes(totalFolderBytes)} across all folders.`;
  $("#audioTableBody").innerHTML = records.map((record) => {
    const info = record.file_info?.audio;
    const format = info ? info.name.split(".").pop().toUpperCase() : "—";
    const status = info
      ? (record.audio_compressed ? `Compressed${record.audio_bitrate_kbps ? ` · ${record.audio_bitrate_kbps} kbps` : ""}` : "Original")
      : (record.audio_unavailable ? "Unavailable from Pocket" : "No local audio");
    return `<tr class="audio-row" data-id="${esc(record.id)}" title="Open recording">
      <td><strong>${esc(record.title || "Untitled recording")}</strong></td>
      <td>${esc(record.local_folder || "Inbox")}</td>
      <td>${esc(formatDate(record.recording_at))}</td>
      <td>${esc(formatDuration(record.duration))}</td>
      <td>${esc(format)}</td>
      <td>${esc(status)}</td>
      <td class="numeric"><strong>${info ? esc(formatBytes(info.size)) : "—"}</strong></td>
    </tr>`;
  }).join("") || `<tr><td colspan="7" class="muted">No recordings match.</td></tr>`;
  $$("#audioTableBody .audio-row").forEach((row) => {
    row.addEventListener("click", async () => {
      showView("library");
      await selectRecording(row.dataset.id);
    });
  });
}

function showView(name) {
  state.currentView = name;
  $$(".nav-btn").forEach((button) => button.classList.toggle("active", button.dataset.view === name));
  $("#libraryView").classList.toggle("hidden", name !== "library");
  $("#audioView").classList.toggle("hidden", name !== "audio");
  $("#settingsView").classList.toggle("hidden", name !== "settings");
  $("#helpView").classList.toggle("hidden", name !== "help");
  if (name === "audio") loadAudioRecordings().catch((error) => toast(error.message));
}

function setSettingsMessage(message, type = "") {
  const el = $("#settingsMessage");
  el.textContent = message;
  el.className = `message ${type}`;
}

async function init() {
  $$(".nav-btn").forEach((button) => button.addEventListener("click", () => showView(button.dataset.view)));
  $("#setupGo").addEventListener("click", () => showView("settings"));
  $("#syncBtn").addEventListener("click", () => startSync());
  $("#syncAgainBtn").addEventListener("click", () => startSync());
  $("#fullSyncBtn").addEventListener("click", () => startSync({ full_refresh: true }));
  $("#forceAudioBtn").addEventListener("click", () => startSync({ full_refresh: true, force_audio: true }));
  $("#compressExistingBtn").addEventListener("click", async () => {
    try {
      const data = await api("/api/compress-audio", { method: "POST", json: {} });
      if (!data.started) toast("Sync or compression is already running.");
      state.wasSyncing = true;
      await loadStatus();
      if (!state.syncTimer) state.syncTimer = setInterval(pollSync, 1200);
    } catch (error) { toast(error.message); }
  });
  $("#audioRefreshBtn").addEventListener("click", async () => { await loadStatus(); await loadAudioRecordings(); });
  $("#audioSearchInput").addEventListener("input", debounce(renderAudio, 150));
  $("#audioSortSelect").addEventListener("change", renderAudio);
  $("#searchInput").addEventListener("input", debounce(loadRecordings, 220));
  $("#sortSelect").addEventListener("change", loadRecordings);
  $$("[data-library-view]").forEach((button) => button.addEventListener("click", () => {
    state.libraryView = button.dataset.libraryView;
    $$("[data-library-view]").forEach((b) => b.classList.toggle("active", b === button));
    loadRecordings();
  }));
  $("#newFolderBtn").addEventListener("click", async () => {
    const name = prompt("New local folder name:");
    if (!name) return;
    try {
      await api("/api/folders", { method: "POST", json: { name } });
      await loadStatus();
      toast(`Folder “${name}” created. Move recordings into it from their detail view.`);
    } catch (error) { toast(error.message); }
  });
  $("#renameFolderBtn").addEventListener("click", async () => {
    if (!state.folder) return;
    const name = prompt(`Rename folder “${state.folder}” to:`, state.folder);
    if (!name || name === state.folder) return;
    try {
      await api("/api/folders/rename", { method: "POST", json: { old: state.folder, new: name } });
      state.folder = name;
      await loadStatus();
      await loadRecordings();
      toast("Folder renamed on this computer. Pocket was not changed.");
    } catch (error) { toast(error.message); }
  });
  $("#importBtn").addEventListener("click", () => $("#importDialog").showModal());
  $("#closeImportBtn").addEventListener("click", () => $("#importDialog").close());
  $("#cancelImportBtn").addEventListener("click", () => $("#importDialog").close());
  $("#importForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = $("#importMessage");
    message.textContent = "Importing…";
    try {
      const formData = new FormData(event.currentTarget);
      const data = await api("/api/import", { method: "POST", body: formData });
      $("#importDialog").close();
      event.currentTarget.reset();
      await loadStatus();
      await loadRecordings();
      await selectRecording(data.recording.id);
      toast("Recording imported into your local archive.");
    } catch (error) {
      message.textContent = error.message;
      message.className = "message error";
    }
  });
  $("#testBtn").addEventListener("click", async () => {
    setSettingsMessage("Testing connection to Pocket…");
    try {
      const data = await api("/api/test-connection", {
        method: "POST",
        json: { api_key: $("#apiKeyInput").value.trim() },
      });
      setSettingsMessage(data.message, "success");
    } catch (error) {
      setSettingsMessage(error.message, "error");
    }
  });
  $("#removeKeyBtn").addEventListener("click", async () => {
    if (!confirm("Remove the saved Pocket API key from this computer? Downloaded recordings will remain.")) return;
    await api("/api/settings", { method: "POST", json: { remove_api_key: true } });
    $("#apiKeyInput").value = "";
    await loadStatus();
    setSettingsMessage("Saved API key removed. Your local archive was not changed.", "success");
  });

  const setGoogleMessage = (message, kind = "") => {
    const el = $("#googleMessage");
    el.textContent = message;
    el.className = `message ${kind}`;
  };
  $("#googleForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("/api/settings", { method: "POST", json: {
        google_client_id: $("#googleClientIdInput").value.trim(),
        google_client_secret: $("#googleClientSecretInput").value.trim(),
        google_root_folder_name: $("#googleRootFolderInput").value.trim(),
        google_auto_sync: $("#googleAutoSyncInput").checked,
        google_include_transcript: $("#googleIncludeTranscriptInput").checked,
      }});
      $("#googleClientSecretInput").value = "";
      await loadStatus();
      setGoogleMessage("Google settings saved. Choose Connect Google to authorize access.", "success");
    } catch (error) { setGoogleMessage(error.message, "error"); }
  });

  $("#googleClientJsonInput").addEventListener("change", async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
      const client = parsed.installed || parsed.web || parsed;
      const clientId = String(client.client_id || "").trim();
      const clientSecret = String(client.client_secret || "").trim();
      if (!clientId || !clientSecret) throw new Error("That JSON does not contain a Google OAuth client ID and secret.");
      if (parsed.web && !parsed.installed) throw new Error("That is a Web application client. Create a Desktop app client instead.");
      await api("/api/settings", { method: "POST", json: {
        google_client_id: clientId,
        google_client_secret: clientSecret,
        google_root_folder_name: $("#googleRootFolderInput").value.trim(),
        google_auto_sync: $("#googleAutoSyncInput").checked,
        google_include_transcript: $("#googleIncludeTranscriptInput").checked,
      }});
      await loadStatus();
      setGoogleMessage("Google OAuth client imported and saved locally. Enable the Google Drive API in that project, then choose Connect Google.", "success");
    } catch (error) {
      setGoogleMessage(error.message, "error");
    } finally {
      event.target.value = "";
    }
  });
  $("#googleConnectBtn").addEventListener("click", async () => {
    try {
      const data = await api("/api/google/auth-url", { method: "POST", json: {} });
      window.open(data.url, "_blank", "noopener");
      setGoogleMessage("Approve access in the Google tab, then return here and refresh Settings status by reloading Pocket Archive.");
    } catch (error) { setGoogleMessage(error.message, "error"); }
  });
  $("#googleDisconnectBtn").addEventListener("click", async () => {
    if (!confirm("Disconnect Google? Docs already created in Drive will not be deleted.")) return;
    const data = await api("/api/google/disconnect", { method: "POST", json: {} });
    await loadStatus();
    setGoogleMessage(data.message, "success");
  });
  const startGoogleSync = async (folder) => {
    try {
      const data = await api("/api/google/sync", { method: "POST", json: { folder: folder || "" } });
      setGoogleMessage(data.started ? "Google Docs sync started." : "Google Docs sync is already running.", "success");
      await loadStatus();
    } catch (error) { setGoogleMessage(error.message, "error"); }
  };
  $("#googleSyncAllBtn").addEventListener("click", () => startGoogleSync(""));
  $("#googleSyncFolderBtn").addEventListener("click", () => {
    if (!state.folder) { setGoogleMessage("Select a folder in the Library first, then return to Settings.", "error"); return; }
    startGoogleSync(state.folder);
  });
  $("#settingsForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("/api/settings", {
        method: "POST",
        json: {
          api_key: $("#apiKeyInput").value.trim(),
          archive_path: $("#archivePathInput").value.trim(),
          auto_sync_minutes: Number($("#autoSyncSelect").value),
          download_audio: $("#downloadAudioInput").checked,
          compress_audio: $("#compressAudioInput").checked,
          audio_bitrate_kbps: Number($("#audioBitrateSelect").value),
          host: $("#hostSelect").value,
          port: Number($("#portInput").value),
        },
      });
      $("#apiKeyInput").value = "";
      await loadStatus();
      await loadRecordings();
      setSettingsMessage("Settings saved. Restart Pocket Archive if you changed access or port.", "success");
    } catch (error) {
      setSettingsMessage(error.message, "error");
    }
  });

  await loadStatus();
  await loadRecordings();
  if (state.recordings.length) await selectRecording(state.recordings[0].id, false);
}

function debounce(fn, delay) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

init().catch((error) => {
  $("#syncStatus").textContent = error.message;
  toast(error.message);
});
