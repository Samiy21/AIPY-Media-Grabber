(() => {
  "use strict";

  const PHASE_DWELL_MS = 220;

  const PRESET_LABELS = {
    video_best: "Best MP4",
    video_2160: "4K MP4",
    video_1440: "2K MP4",
    video_1080: "1080p MP4",
    video_720: "720p MP4",
    video_480: "480p MP4",
    video_360: "360p MP4",
    audio_mp3: "MP3 320k",
    audio_m4a: "M4A Audio",
    audio_wav: "WAV Audio",
    subs_only: "Subtitles",
  };

  const PHASE_STEPS = [
    { step: 1, key: "fetching", label: "Fetching" },
    { step: 2, key: "downloading", label: "Downloading" },
    { step: 3, key: "merging", label: "Merging FFmpeg" },
    { step: 4, key: "done", label: "Done" },
  ];

  const state = {
    environment: null,
    settings: null,
    analysis: null,
    queue: [],
    history: [],
    historyPlatform: "All",
    studioProjects: [],
    studioModalContext: null,
    confirmClearHistory: false,
    seenClipboardSignatures: new Set(),
    activeClipboard: null,
    playlistSelectionKeys: new Set(),
    instagramSession: { connected: false },
    pendingIgRetry: null,
  };

  // Per-job presentation pacing state for smooth visual phase transitions
  const jobPresenters = new Map();

  const el = (id) => document.getElementById(id);

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function showToast(message, kind = "info") {
    const container = el("toast-container");
    if (!container) return;
    const node = document.createElement("div");
    node.className = `toast ${kind === "error" ? "is-error" : kind === "ok" ? "is-ok" : ""}`;
    node.textContent = message;
    container.appendChild(node);
    setTimeout(() => {
      node.classList.add("is-leaving");
      setTimeout(() => node.remove(), 170);
    }, 3400);
  }

  function openModalAnimated(modalEl) {
    if (!modalEl) return;
    if (modalEl._closeTimer) {
      clearTimeout(modalEl._closeTimer);
      modalEl._closeTimer = null;
    }
    modalEl.classList.remove("is-closing", "is-hidden");
  }

  function closeModalAnimated(modalEl) {
    if (!modalEl || modalEl.classList.contains("is-hidden")) return;
    if (modalEl._closeTimer) {
      clearTimeout(modalEl._closeTimer);
      modalEl._closeTimer = null;
    }
    modalEl.classList.add("is-closing");
    modalEl._closeTimer = setTimeout(() => {
      modalEl.classList.add("is-hidden");
      modalEl.classList.remove("is-closing");
      modalEl._closeTimer = null;
    }, 125);
  }

  function formatCompactPath(filePath) {
    const raw = String(filePath || "").trim();
    if (!raw) return { filename: "", folder: "" };
    const normalized = raw.replace(/\\/g, "/");
    const parts = normalized.split("/").filter(Boolean);
    const filename = parts.pop() || raw;
    const folder = parts.slice(-2).join("/");
    return { filename, folder };
  }

  function escapeHtml(value) {
    const div = document.createElement("div");
    div.textContent = value == null ? "" : String(value);
    return div.innerHTML;
  }

  function checkSvg16(extraClass = "") {
    const cls = extraClass ? ` class="${extraClass}"` : "";
    return `<svg${cls} width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
  }

  function thumbPlaceholderSvg() {
    return `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>`;
  }

  function flashButtonConfirmed(btn, confirmedText, durationMs = 1200) {
    if (!btn) return;
    if (btn._confirmTimer) {
      clearTimeout(btn._confirmTimer);
      btn._confirmTimer = null;
    }
    const labelSpan = btn.querySelector("span");
    if (!btn.dataset.origLabel) {
      btn.dataset.origLabel = labelSpan ? labelSpan.textContent : btn.textContent;
    }
    btn.classList.add("is-confirmed");
    if (labelSpan) {
      labelSpan.textContent = confirmedText;
    } else {
      btn.textContent = confirmedText;
    }
    btn._confirmTimer = setTimeout(() => {
      btn.classList.remove("is-confirmed");
      if (labelSpan) {
        labelSpan.textContent = btn.dataset.origLabel || "";
      } else {
        btn.textContent = btn.dataset.origLabel || "";
      }
      btn._confirmTimer = null;
    }, durationMs);
  }

  function setActiveTab(tabName) {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("is-active", panel.id === `panel-${tabName}`);
    });
  }

  function detectPlatformLabel(url) {
    try {
      const host = (new URL(url).hostname || "").toLowerCase();
      if (host.includes("youtube.com") || host.includes("youtu.be") || host.includes("music.youtube.com")) {
        return "YouTube";
      }
      if (host.includes("instagram.com") || host.includes("instagr.am")) return "Instagram";
      if (host.includes("tiktok.com")) return "TikTok";
      if (host.includes("facebook.com") || host.includes("fb.watch") || host.includes("fb.com")) return "Facebook";
      if (host.includes("twitter.com") || host.includes("x.com")) return "X";
    } catch (_) {}
    return "Web";
  }

  function extractUrlsFromTextJs(rawText) {
    if (!rawText || typeof rawText !== "string") return [];
    const regex = /https?:\/\/[^\s<>"'`]+/gi;
    const urls = [];
    const seen = new Set();
    let match;
    while ((match = regex.exec(rawText)) !== null) {
      let cand = match[0].replace(/[.,;:!?'\"<>]+$/, "");
      while (cand) {
        const closeP = (cand.match(/\)/g) || []).length;
        const openP = (cand.match(/\(/g) || []).length;
        const closeB = (cand.match(/\]/g) || []).length;
        const openB = (cand.match(/\[/g) || []).length;
        const closeC = (cand.match(/\}/g) || []).length;
        const openC = (cand.match(/\{/g) || []).length;
        if (cand.endsWith(")") && closeP > openP) {
          cand = cand.slice(0, -1).replace(/[.,;:!?'\"<>]+$/, "");
        } else if (cand.endsWith("]") && closeB > openB) {
          cand = cand.slice(0, -1).replace(/[.,;:!?'\"<>]+$/, "");
        } else if (cand.endsWith("}") && closeC > openC) {
          cand = cand.slice(0, -1).replace(/[.,;:!?'\"<>]+$/, "");
        } else {
          break;
        }
      }
      try {
        const parsed = new URL(cand);
        if ((parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.host && !seen.has(cand)) {
          seen.add(cand);
          urls.push(cand);
        }
      } catch (_) {}
    }
    return urls;
  }

  function formatBytesJs(size) {
    if (!size || size <= 0) return "--";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let val = Number(size);
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return idx > 0 ? `${val.toFixed(1)} ${units[idx]}` : `${Math.round(val)} B`;
  }

  function formatDurationJs(seconds) {
    if (seconds == null || seconds < 0 || Number.isNaN(seconds)) return "--:--";
    const total = Math.round(seconds);
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    if (hrs > 0) return `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
    return `${pad(mins)}:${pad(secs)}`;
  }

  function formatSummaryDurationJs(seconds) {
    if (!seconds || seconds <= 0) return "";
    const total = Math.round(seconds);
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hrs > 0) return `${hrs}h ${String(mins).padStart(2, "0")}m`;
    if (mins > 0) return `${mins}m ${String(secs).padStart(2, "0")}s`;
    return `${secs}s`;
  }

  function parseTimestampJs(value) {
    if (value == null) return null;
    const text = String(value).trim();
    if (!text) return null;
    const parts = text.split(":");
    if (parts.length > 3) {
      throw new Error(`Invalid timestamp: '${text}'`);
    }
    const nums = parts.map((p) => {
      const trimmed = p.trim();
      if (!trimmed || !/^\d+(\.\d+)?$/.test(trimmed)) {
        throw new Error(`Invalid timestamp: '${text}'`);
      }
      return Number(trimmed);
    });
    if (nums.some((n) => Number.isNaN(n) || n < 0)) {
      throw new Error(`Invalid timestamp: '${text}'`);
    }
    if (nums.length === 1) return nums[0];
    if (nums.length === 2) {
      if (nums[1] >= 60) throw new Error("Seconds must be under 60 in MM:SS");
      return nums[0] * 60 + nums[1];
    }
    if (nums[1] >= 60 || nums[2] >= 60) {
      throw new Error("Minutes and seconds must be under 60 in HH:MM:SS");
    }
    return nums[0] * 3600 + nums[1] * 60 + nums[2];
  }

  function validateTrimRangeJs(fromStr, toStr, totalDuration) {
    let start = null;
    let end = null;
    try {
      start = parseTimestampJs(fromStr);
      end = parseTimestampJs(toStr);
    } catch (err) {
      return { valid: false, hasTrim: true, error: err.message };
    }
    if (start === null && end === null) {
      return { valid: true, hasTrim: false, start: null, end: null, clipSeconds: null };
    }
    if (start === null && end !== null) {
      if (end <= 0) {
        return { valid: false, hasTrim: true, error: "End timestamp must be greater than 00:00" };
      }
      start = 0;
    }
    if (start !== null && end !== null && end <= start) {
      return { valid: false, hasTrim: true, error: "End timestamp must be after start timestamp" };
    }
    if (totalDuration && totalDuration > 0 && start !== null && start >= totalDuration) {
      return { valid: false, hasTrim: true, error: "Start timestamp exceeds media duration" };
    }

    let clipSeconds = null;
    if (start !== null && end !== null) {
      const effEnd = totalDuration && totalDuration > 0 ? Math.min(end, totalDuration) : end;
      clipSeconds = Math.max(0.5, effEnd - start);
    } else if (start !== null && totalDuration && totalDuration > 0) {
      clipSeconds = Math.max(0.5, totalDuration - start);
    }
    return { valid: true, hasTrim: true, start, end, clipSeconds };
  }

  function parseIndexRangeJs(expr, maxIndex) {
    if (!expr || maxIndex < 1) return [];
    const selected = new Set();
    const tokens = String(expr).split(/[,;]+/);
    for (const raw of tokens) {
      const token = raw.trim();
      if (!token) continue;
      if (/^\d+$/.test(token)) {
        const idx = Number(token);
        if (idx >= 1 && idx <= maxIndex) selected.add(idx);
        continue;
      }
      const m = /^(\d+)\s*-\s*(\d+)$/.exec(token);
      if (m) {
        const a = Number(m[1]);
        const b = Number(m[2]);
        const lo = Math.max(1, Math.min(a, b));
        const hi = Math.min(maxIndex, Math.max(a, b));
        for (let i = lo; i <= hi; i += 1) {
          selected.add(i);
        }
      }
    }
    return Array.from(selected).sort((x, y) => x - y);
  }

  function extractCanonicalMediaIdentity(url, explicitId = "") {
    const keys = new Set();
    if (explicitId) {
      keys.add(`id:${String(explicitId).trim()}`);
    }
    if (!url || typeof url !== "string") return keys;
    const raw = url.trim();
    if (!raw) return keys;
    try {
      const u = new URL(raw);
      const host = u.hostname.replace(/^(www|m)\./i, "").toLowerCase();
      if (host === "youtu.be") {
        const vid = u.pathname.replace(/^\/+/, "").split("/")[0];
        if (vid) keys.add(`yt:${vid}`);
      } else if (host === "youtube.com" || host === "music.youtube.com") {
        const vParam = u.searchParams.get("v");
        if (vParam) {
          keys.add(`yt:${vParam}`);
        } else {
          const parts = u.pathname.split("/").filter(Boolean);
          if ((parts[0] === "shorts" || parts[0] === "live" || parts[0] === "embed") && parts[1]) {
            keys.add(`yt:${parts[1]}`);
          }
        }
      } else if (host === "instagram.com" || host === "instagr.am") {
        const parts = u.pathname.split("/").filter(Boolean);
        if (parts.length >= 2 && ["reel", "p", "tv"].includes(parts[0])) {
          keys.add(`ig:${parts[1]}`);
        }
      } else if (host.endsWith("tiktok.com")) {
        const m = /\/video\/(\d+)/.exec(u.pathname);
        if (m) keys.add(`tt:${m[1]}`);
      }

      // Normalized URL without common tracking params
      const stripParams = ["si", "pp", "feature", "fbclid", "utm_source", "utm_medium", "utm_campaign", "index"];
      stripParams.forEach((p) => u.searchParams.delete(p));
      if (u.searchParams.has("v") && u.searchParams.has("list")) {
        u.searchParams.delete("list");
      }
      const normPath = u.pathname.replace(/\/+$/, "") || "/";
      const qs = u.searchParams.toString();
      keys.add(`url:${host}${normPath}${qs ? `?${qs}` : ""}`);
    } catch (_) {
      keys.add(`raw:${raw.toLowerCase()}`);
    }
    return keys;
  }

  function buildHistoryLookupSet() {
    const lookup = new Set();
    (state.history || []).forEach((item) => {
      extractCanonicalMediaIdentity(item.url, item.id).forEach((k) => lookup.add(k));
      if (item.file_path) {
        const bracketMatch = /\[([A-Za-z0-9_-]{5,})\]\.[^.\\/]+$/.exec(item.file_path);
        if (bracketMatch) {
          lookup.add(`id:${bracketMatch[1]}`);
          lookup.add(`yt:${bracketMatch[1]}`);
        }
      }
    });
    return lookup;
  }

  function isPlaylistEntryInHistory(entry, historyLookup) {
    if (!entry) return false;
    const keys = extractCanonicalMediaIdentity(entry.url, entry.id);
    if (entry.id) {
      keys.add(`yt:${entry.id}`);
      keys.add(`ig:${entry.id}`);
      keys.add(`tt:${entry.id}`);
    }
    for (const k of keys) {
      if (historyLookup.has(k)) return true;
    }
    return false;
  }

  function renderEnvironment(env) {
    state.environment = env;
    if (!env) return;

    const dot = el("engine-dot");
    const pillText = el("engine-status-text");
    const ytVer = env.yt_dlp?.version || "missing";
    const ffFull = env.ffmpeg?.version || "missing";
    const ffShort = ffFull.split("-")[0];

    dot.classList.toggle("is-ok", Boolean(env.all_ok));
    dot.classList.toggle("is-warn", !env.all_ok);
    pillText.textContent = `yt-dlp ${ytVer} | FFmpeg ${ffShort}`;
    el("engine-status-pill").title = `yt-dlp ${ytVer} | FFmpeg ${ffFull}`;

    const envList = el("env-list");
    const rows = [
      {
        name: "Python Runtime",
        path: env.python_executable,
        ok: true,
        badge: env.python_version,
      },
      {
        name: "PyWebView (Edge WebView2)",
        path: "Desktop UI host",
        ok: env.pywebview?.installed,
        badge: env.pywebview?.installed ? env.pywebview.version : "Missing",
      },
      {
        name: "yt-dlp Python Engine",
        path: "Extractor and downloader core",
        ok: env.yt_dlp?.installed,
        badge: env.yt_dlp?.installed ? env.yt_dlp.version : "Missing",
      },
      {
        name: "FFmpeg",
        path: env.ffmpeg?.path || "Not found on PATH",
        ok: env.ffmpeg?.installed,
        badge: env.ffmpeg?.installed ? env.ffmpeg.version : "Missing",
      },
    ];

    envList.innerHTML = rows
      .map(
        (r) => `
      <div class="env-row">
        <div>
          <div class="env-name">${escapeHtml(r.name)}</div>
          <div class="env-path">${escapeHtml(r.path || "")}</div>
        </div>
        <span class="env-badge tabular ${r.ok ? "" : "is-missing"}">${escapeHtml(r.badge)}</span>
      </div>`
      )
      .join("");
  }

  function getDefaultFormat() {
    return state.settings?.default_format || "video_1080";
  }

  function getDefaultCookies() {
    return state.settings?.cookies_browser || "none";
  }

  function renderSettings(settings) {
    state.settings = settings;
    if (!settings) return;

    const outDir = settings.output_dir || "";
    const openBtn = el("btn-open-save-dir");
    if (openBtn) {
      openBtn.title = outDir ? `Open save folder (${outDir})` : "Open save folder";
    }

    const defaultFmt = settings.default_format || "video_1080";
    const cookiesBrowser = settings.cookies_browser || "none";
    const cookiesFile = settings.cookies_file || "";

    if (el("set-output-dir")) el("set-output-dir").value = outDir;
    if (el("set-default-format")) el("set-default-format").value = defaultFmt;
    if (el("set-cookies")) el("set-cookies").value = cookiesBrowser;
    if (el("set-cookies-file")) el("set-cookies-file").value = cookiesFile;
    if (el("set-cookies-file-group")) {
      el("set-cookies-file-group").classList.toggle(
        "is-hidden",
        cookiesBrowser !== "cookies_file" && !cookiesFile
      );
    }
    if (el("quick-cookies-select")) el("quick-cookies-select").value = cookiesBrowser;
    if (el("btn-browse-cookies-quick")) {
      el("btn-browse-cookies-quick").classList.toggle("is-hidden", cookiesBrowser !== "cookies_file");
    }
    if (el("set-concurrent")) el("set-concurrent").value = String(settings.max_concurrent || 2);
    if (el("set-studio-root")) el("set-studio-root").value = settings.studio_root || "";
    if (el("set-clipboard-autodetect")) {
      el("set-clipboard-autodetect").checked = settings.clipboard_autodetect !== false;
    }

    if (state.activeClipboard && !el("clipboard-banner").classList.contains("is-hidden")) {
      renderClipboardBanner(state.activeClipboard);
    }
  }

  function renderInstagramSession(session) {
    const data = session || { connected: false };
    state.instagramSession = data;
    const dot = el("ig-status-dot");
    const badge = el("ig-status-badge");
    const sub = el("ig-status-sub");
    const btnConnect = el("btn-settings-connect-ig");
    const btnDisconnect = el("btn-settings-disconnect-ig");

    if (dot) dot.classList.toggle("is-connected", Boolean(data.connected));
    if (badge) {
      badge.textContent = data.connected ? "Connected" : "Not connected";
      badge.className = data.connected ? "tag is-done" : "tag";
    }
    if (sub) {
      sub.textContent = data.connected
        ? `Session active (${data.cookie_count || 0} cookies saved${data.updated_at ? `, ${data.updated_at}` : ""}). Public & login-gated Instagram reels use this automatically.`
        : "Log in once inside the app to download any public, share, or login-gated reel automatically.";
    }
    if (btnConnect) btnConnect.textContent = data.connected ? "Reconnect" : "Connect Instagram";
    if (btnDisconnect) btnDisconnect.classList.toggle("is-hidden", !data.connected);
  }

  function showAnalyzerError(msg, { needsCookies = false, needsInstagramLogin = false } = {}) {
    const box = el("analyzer-error");
    const cookieBar = el("cookies-error-bar");
    const igBtn = el("btn-connect-instagram-error");
    const captionEl = el("cookies-error-caption");
    const quickSelect = el("quick-cookies-select");
    const browseBtn = el("btn-browse-cookies-quick");
    if (!msg) {
      box.classList.add("is-hidden");
      box.textContent = "";
      cookieBar?.classList.add("is-hidden");
      return;
    }
    box.textContent = msg;
    box.classList.remove("is-hidden");
    if (cookieBar) {
      if (needsCookies) {
        if (igBtn) {
          igBtn.classList.toggle("is-hidden", !needsInstagramLogin);
          igBtn.textContent = state.instagramSession?.connected ? "Reconnect Instagram" : "Connect Instagram";
        }
        if (captionEl) {
          captionEl.textContent = needsInstagramLogin
            ? "Connect your Instagram account once inside the app (recommended), or pick cookies:"
            : "This link may require your logged-in browser session. Try browser cookies:";
        }
        if (quickSelect) {
          const cur = getDefaultCookies();
          if (cur === "none") {
            quickSelect.value = state.instagramSession?.connected ? "ig_session" : "firefox";
          } else {
            quickSelect.value = cur;
          }
        }
        if (browseBtn && quickSelect) {
          browseBtn.classList.toggle("is-hidden", quickSelect.value !== "cookies_file");
        }
        cookieBar.classList.remove("is-hidden");
        triggerEnterAnimation(cookieBar);
      } else {
        cookieBar.classList.add("is-hidden");
      }
    }
  }

  function updateQualityTelemetry() {
    const data = state.analysis;
    const telemetryEl = el("quality-telemetry");
    const trimHintEl = el("trim-validation");
    const dlBtn = el("btn-download");
    const queueBtn = el("btn-add-queue");
    if (!data || data.is_playlist || !telemetryEl) return;

    const selectedId = el("quality-select").value;
    const q = (data.qualities || []).find((item) => item.id === selectedId);
    const totalDuration = typeof data.duration === "number" && data.duration > 0 ? data.duration : null;

    const fromStr = el("trim-from").value.trim();
    const toStr = el("trim-to").value.trim();
    const trimCheck = validateTrimRangeJs(fromStr, toStr, totalDuration);

    if (trimHintEl) {
      if (!trimCheck.valid) {
        trimHintEl.textContent = trimCheck.error;
        trimHintEl.classList.add("is-error");
        trimHintEl.classList.remove("is-hidden");
      } else if (trimCheck.hasTrim && trimCheck.clipSeconds != null) {
        trimHintEl.textContent = `Clip length ${formatDurationJs(trimCheck.clipSeconds)}`;
        trimHintEl.classList.remove("is-error");
        trimHintEl.classList.remove("is-hidden");
      } else {
        trimHintEl.textContent = "";
        trimHintEl.classList.remove("is-error");
        trimHintEl.classList.add("is-hidden");
      }
    }

    if (dlBtn) dlBtn.disabled = !trimCheck.valid;
    if (queueBtn) queueBtn.disabled = !trimCheck.valid;

    if (!q) {
      telemetryEl.textContent = "";
      return;
    }

    const parts = [];
    if (q.detail_text) {
      parts.push(escapeHtml(q.detail_text));
    } else {
      if (q.width && q.height) parts.push(`${q.width}x${q.height}`);
      else if (q.height) parts.push(`${q.height}p`);
      if (q.fps) parts.push(`${q.fps}fps`);
      if (q.vcodec && q.acodec) parts.push(`${escapeHtml(q.vcodec)} + ${escapeHtml(q.acodec)}`);
      else if (q.vcodec || q.acodec) parts.push(escapeHtml(q.vcodec || q.acodec));
      if (q.tbr_kbps) {
        const br = q.tbr_kbps >= 1000 ? `~${(q.tbr_kbps / 1000).toFixed(1)} Mbps` : `~${Math.round(q.tbr_kbps)} kbps`;
        parts.push(br);
      }
    }

    if (q.est_bytes && q.est_bytes > 0) {
      if (trimCheck.valid && trimCheck.hasTrim && trimCheck.clipSeconds && totalDuration) {
        const ratio = Math.max(0.01, Math.min(1, trimCheck.clipSeconds / totalDuration));
        const scaledBytes = Math.round(q.est_bytes * ratio);
        parts.push(`<span class="telemetry-trim">~${escapeHtml(formatBytesJs(scaledBytes))} trimmed</span>`);
      } else {
        parts.push(escapeHtml(q.size_text || `~${formatBytesJs(q.est_bytes)}`));
      }
    } else if (q.size_text) {
      parts.push(escapeHtml(q.size_text));
    }

    telemetryEl.innerHTML = parts.join(" &bull; ");
  }

  function updatePlaylistSummary() {
    const data = state.analysis;
    if (!data || !data.is_playlist) return;

    const entries = data.entries || [];
    const rows = Array.from(document.querySelectorAll("#playlist-list .playlist-row"));
    const visibleBoxes = [];
    let selectedCount = 0;
    let totalDurationSec = 0;
    let timedCount = 0;

    rows.forEach((row) => {
      const cb = row.querySelector(".pl-item-check");
      if (!cb) return;
      const idx = Number(cb.dataset.index);
      const entry = entries[idx];
      if (!row.classList.contains("is-hidden")) {
        visibleBoxes.push(cb);
      }
      if (cb.checked) {
        selectedCount += 1;
        if (entry && typeof entry.duration === "number" && entry.duration > 0) {
          totalDurationSec += entry.duration;
          timedCount += 1;
        }
      }
    });

    const summaryEl = el("pl-summary");
    if (summaryEl) {
      const durStr = totalDurationSec > 0 ? ` • ~${formatSummaryDurationJs(totalDurationSec)}` : "";
      const partialNote = totalDurationSec > 0 && timedCount < selectedCount ? ` (${timedCount} timed)` : "";
      summaryEl.textContent = `${selectedCount} / ${entries.length} selected${durStr}${partialNote}`;
    }

    const toggleBtn = el("btn-pl-toggle-all");
    if (toggleBtn) {
      const targetBoxes = visibleBoxes.length > 0 ? visibleBoxes : Array.from(document.querySelectorAll(".pl-item-check"));
      const allChecked = targetBoxes.length > 0 && targetBoxes.every((b) => b.checked);
      toggleBtn.textContent = allChecked ? "Deselect all" : "Select all";
    }

    const queueBtn = el("btn-pl-queue");
    if (queueBtn) {
      queueBtn.disabled = selectedCount === 0;
      queueBtn.textContent = selectedCount > 0 ? `Queue selected (${selectedCount})` : "Queue selected";
    }
  }

  function applyPlaylistFilter() {
    const query = (el("pl-filter-input")?.value || "").trim().toLowerCase();
    const rows = Array.from(document.querySelectorAll("#playlist-list .playlist-row"));
    rows.forEach((row) => {
      const title = (row.dataset.title || "").toLowerCase();
      row.classList.toggle("is-hidden", Boolean(query) && !title.includes(query));
    });
    updatePlaylistSummary();
  }

  function refreshPlaylistHistoryBadges() {
    const data = state.analysis;
    if (!data || !data.is_playlist) return;
    const lookup = buildHistoryLookupSet();
    const entries = data.entries || [];
    document.querySelectorAll("#playlist-list .playlist-row").forEach((row) => {
      const idx = Number(row.dataset.entryIdx);
      const entry = entries[idx];
      const inHist = isPlaylistEntryInHistory(entry, lookup);
      row.dataset.inHistory = inHist ? "1" : "0";
      const badge = row.querySelector(".pl-history-badge");
      if (badge) {
        badge.classList.toggle("is-hidden", !inHist);
      }
    });
  }

  function triggerEnterAnimation(node) {
    if (!node) return;
    node.classList.remove("card-enter");
    void node.offsetWidth;
    node.classList.add("card-enter");
  }

  function pickPreferredQualityId(qualities) {
    if (!qualities || qualities.length === 0) return "";
    const def = getDefaultFormat();
    const match =
      qualities.find((q) => q.id === def) ||
      qualities.find((q) => q.id === "video_1080") ||
      qualities.find((q) => q.id === "video_best") ||
      qualities[0];
    return match ? match.id : "";
  }

  function renderPreview(data) {
    state.analysis = data;
    showAnalyzerError("");

    if (!data) {
      el("preview-card").classList.add("is-hidden");
      el("playlist-card").classList.add("is-hidden");
      return;
    }

    if (data.is_playlist) {
      el("preview-card").classList.add("is-hidden");
      const plCard = el("playlist-card");
      plCard.classList.remove("is-hidden");
      triggerEnterAnimation(plCard);

      el("pl-platform").textContent = data.platform || "Playlist";
      el("pl-count").textContent = `${data.entry_count} items`;
      el("pl-title").textContent = data.title || "Playlist";

      const plQual = el("pl-quality-select");
      const plQualities = data.qualities || [];
      plQual.innerHTML = plQualities
        .map((q) => `<option value="${escapeHtml(q.id)}">${escapeHtml(q.label)}</option>`)
        .join("");
      const prefPlId = pickPreferredQualityId(plQualities);
      if (prefPlId) plQual.value = prefPlId;

      if (el("pl-filter-input")) el("pl-filter-input").value = "";
      if (el("pl-range-input")) el("pl-range-input").value = "";

      const historyLookup = buildHistoryLookupSet();
      const plList = el("playlist-list");
      plList.innerHTML = (data.entries || [])
        .map((entry, idx) => {
          const inHist = isPlaylistEntryInHistory(entry, historyLookup);
          return `
        <label class="playlist-row" data-entry-idx="${idx}" data-title="${escapeHtml(entry.title || "")}" data-in-history="${inHist ? "1" : "0"}">
          <input type="checkbox" class="pl-item-check" data-index="${idx}" checked />
          <span class="playlist-row-idx tabular">${entry.index}.</span>
          <span class="playlist-row-title">${escapeHtml(entry.title)}</span>
          <span class="tag is-history pl-history-badge ${inHist ? "" : "is-hidden"}">In history</span>
          <span class="playlist-row-dur tabular">${escapeHtml(entry.duration_text || "--:--")}</span>
        </label>`;
        })
        .join("");

      updatePlaylistSummary();
      return;
    }

    el("playlist-card").classList.add("is-hidden");
    const previewCard = el("preview-card");
    previewCard.classList.remove("is-hidden");
    triggerEnterAnimation(previewCard);

    const thumb = el("preview-thumb");
    if (data.thumbnail) {
      thumb.src = data.thumbnail;
      thumb.style.display = "block";
    } else {
      thumb.removeAttribute("src");
      thumb.style.display = "none";
    }

    const durEl = el("preview-duration");
    const hasDuration = Boolean(data.duration_text && data.duration_text !== "--:--");
    if (durEl) {
      durEl.textContent = hasDuration ? data.duration_text : "";
      durEl.classList.toggle("is-hidden", !hasDuration);
    }
    el("preview-platform").textContent = data.platform || "Web";
    el("preview-channel").textContent = data.channel || "";
    el("preview-title").textContent = data.title || "Untitled";

    const qSelect = el("quality-select");
    const qualities = data.qualities || [];
    qSelect.innerHTML = qualities
      .map((q) => {
        const suffix = q.size_text ? ` (${q.size_text})` : "";
        return `<option value="${escapeHtml(q.id)}">${escapeHtml(q.label + suffix)}</option>`;
      })
      .join("");
    const prefId = pickPreferredQualityId(qualities);
    if (prefId) qSelect.value = prefId;

    const langSelect = el("sub-lang-select");
    const subs = data.subtitles || [];
    if (subs.length > 0) {
      langSelect.innerHTML = subs
        .map((s) => `<option value="${escapeHtml(s.code)}">${escapeHtml(s.label)}</option>`)
        .join("");
    } else {
      langSelect.innerHTML = `<option value="en">English (auto)</option>`;
    }

    updateQualityTelemetry();
  }

  function inferPhaseStep(phase) {
    if (phase === "fetching") return 1;
    if (phase === "downloading") return 2;
    if (phase === "merging" || phase === "processing") return 3;
    if (phase === "done") return 4;
    return 0;
  }

  function buildTagsMarkup(job) {
    const isDone = job.status === "done";
    const isErr = job.status === "error";
    const tags = [
      `<span class="tag">${escapeHtml(job.platform)}</span>`,
      `<span class="tag">${escapeHtml(job.format_label || PRESET_LABELS[job.format_preset] || job.format_preset)}</span>`,
    ];
    if (job.trim_start || job.trim_end) {
      tags.push(
        `<span class="tag tabular">Trim ${escapeHtml(job.trim_start || "0:00")}-${escapeHtml(job.trim_end || "end")}</span>`
      );
    }
    if (job.cookies_browser && job.cookies_browser !== "none") {
      tags.push(`<span class="tag">Cookies: ${escapeHtml(job.cookies_browser)}</span>`);
    }
    if (job.subtitle_mode && job.subtitle_mode !== "none") {
      tags.push(`<span class="tag">Subs: ${escapeHtml(job.subtitle_mode)}</span>`);
    }
    if (isDone) {
      tags.push(`<span class="tag is-done">Done</span>`);
    } else if (isErr) {
      tags.push(`<span class="tag is-error">Error</span>`);
    } else if (job.status === "cancelled") {
      tags.push(`<span class="tag">Cancelled</span>`);
    }
    return tags.join("");
  }

  function buildActionsMarkup(job) {
    const isDone = job.status === "done";
    const isActive = job.status === "queued" || job.status === "downloading" || job.status === "processing";
    if (isActive) {
      return `<button class="btn btn-secondary btn-sm" data-action="cancel" data-id="${escapeHtml(job.job_id)}" type="button">Cancel</button>`;
    }
    if (isDone) {
      return [
        `<button class="btn btn-secondary btn-sm" data-action="open-file" data-path="${escapeHtml(job.output_path)}" type="button">Open</button>`,
        `<button class="btn btn-secondary btn-sm" data-action="open-folder" data-path="${escapeHtml(job.output_path)}" type="button">Folder</button>`,
        `<button class="btn btn-secondary btn-sm" data-action="send-studio" data-path="${escapeHtml(job.output_path)}" data-id="${escapeHtml(job.job_id)}" type="button">Studio</button>`,
        `<button class="btn btn-ghost btn-sm" data-action="remove" data-id="${escapeHtml(job.job_id)}" type="button">Remove</button>`,
      ].join("");
    }
    const actions = [];
    if (job.status === "error" && (job.needs_instagram_login || job.platform === "Instagram")) {
      actions.push(
        `<button class="btn btn-primary btn-sm" data-action="connect-ig-retry" data-id="${escapeHtml(job.job_id)}" type="button">${state.instagramSession?.connected ? "Reconnect IG &amp; Retry" : "Connect IG &amp; Retry"}</button>`
      );
    }
    actions.push(
      `<button class="btn btn-secondary btn-sm" data-action="retry" data-id="${escapeHtml(job.job_id)}" type="button">Retry</button>`,
      `<button class="btn btn-ghost btn-sm" data-action="remove" data-id="${escapeHtml(job.job_id)}" type="button">Remove</button>`
    );
    return actions.join("");
  }

  function buildPhaseStepperMarkup() {
    return PHASE_STEPS.map((s, idx) => {
      const conn =
        idx < PHASE_STEPS.length - 1
          ? `<span class="phase-connector" data-conn-step="${s.step}"></span>`
          : "";
      return `<span class="phase-step" data-step="${s.step}"><span class="phase-dot"></span><span>${escapeHtml(s.label)}</span></span>${conn}`;
    }).join("");
  }

  function updatePhaseStepperElement(stepperEl, job) {
    if (!stepperEl) return;
    const phase = job.phase || job.status || "queued";
    const stepNum = typeof job.phase_step === "number" ? job.phase_step : inferPhaseStep(phase);
    const isDone = phase === "done" || job.status === "done";
    const isErr = phase === "error" || job.status === "error";
    const isCancelled = phase === "cancelled" || job.status === "cancelled";

    stepperEl.querySelectorAll(".phase-step").forEach((stepEl) => {
      const s = Number(stepEl.dataset.step);
      stepEl.classList.remove("is-complete", "is-active", "is-error", "is-cancelled");
      if (isDone) {
        stepEl.classList.add("is-complete");
      } else if (isErr) {
        if (s < stepNum) stepEl.classList.add("is-complete");
        else if (s === Math.max(1, stepNum)) stepEl.classList.add("is-error");
      } else if (isCancelled) {
        if (s < stepNum) stepEl.classList.add("is-complete");
        else if (s === Math.max(1, stepNum)) stepEl.classList.add("is-cancelled");
      } else if (stepNum > 0) {
        if (s < stepNum) stepEl.classList.add("is-complete");
        else if (s === stepNum) stepEl.classList.add("is-active");
      }
    });

    stepperEl.querySelectorAll(".phase-connector").forEach((connEl) => {
      const cStep = Number(connEl.dataset.connStep);
      connEl.classList.toggle("is-complete", isDone || cStep < stepNum);
    });
  }

  function createJobCardElement(job) {
    const card = document.createElement("div");
    card.className = "surface job-card card-enter";
    card.dataset.jobId = job.job_id;

    const thumbHtml = job.thumbnail
      ? `<img class="job-thumb" src="${escapeHtml(job.thumbnail)}" alt="" />`
      : thumbPlaceholderSvg();

    card.innerHTML = `
      <div class="job-thumb-wrap">${thumbHtml}</div>
      <div class="job-info">
        <div class="job-title-row">
          <div class="job-title"></div>
          <span class="job-done-check is-hidden" aria-hidden="true">${checkSvg16("check-anim-icon")}</span>
        </div>
        <div class="job-tags"></div>
        <div class="phase-stepper">${buildPhaseStepperMarkup()}</div>
        <div class="progress-row">
          <div class="progress-track">
            <div class="progress-fill"></div>
          </div>
          <div class="progress-stats tabular">
            <span class="stat-pct">0.0%</span>
            <span class="stat-speed">--</span>
            <span class="stat-eta">ETA --</span>
            <span class="stat-size">--</span>
          </div>
        </div>
        <div class="job-detail-line channel-name"></div>
      </div>
      <div class="job-actions"></div>
    `;

    card._thumbKey = job.thumbnail || "";
    patchJobCardElement(card, job, { animateInitialFill: true });
    return card;
  }

  function patchJobCardElement(card, job, { animateInitialFill = false, justCompleted = false } = {}) {
    const isDone = job.status === "done";
    const isErr = job.status === "error";

    // Thumbnail update only if changed
    const thumbKey = job.thumbnail || "";
    if (card._thumbKey !== thumbKey) {
      card._thumbKey = thumbKey;
      const thumbWrap = card.querySelector(".job-thumb-wrap");
      if (thumbWrap) {
        thumbWrap.innerHTML = thumbKey
          ? `<img class="job-thumb" src="${escapeHtml(thumbKey)}" alt="" />`
          : thumbPlaceholderSvg();
      }
    }

    // Title
    const titleEl = card.querySelector(".job-title");
    if (titleEl && titleEl.textContent !== (job.title || "")) {
      titleEl.textContent = job.title || "";
      titleEl.title = job.title || "";
    }

    // Completion checkmark micro-animation
    const checkEl = card.querySelector(".job-done-check");
    if (checkEl) {
      checkEl.classList.toggle("is-hidden", !isDone);
    }
    if (justCompleted || (isDone && card._prevDone === false)) {
      card.classList.remove("is-just-completed");
      void card.offsetWidth;
      card.classList.add("is-just-completed");
    }
    card._prevDone = isDone;

    // Tags (patch only when key changes)
    const tagsKey = [
      job.platform,
      job.format_preset,
      job.trim_start,
      job.trim_end,
      job.cookies_browser,
      job.subtitle_mode,
      job.status,
    ].join("|");
    if (card._tagsKey !== tagsKey) {
      card._tagsKey = tagsKey;
      const tagsEl = card.querySelector(".job-tags");
      if (tagsEl) tagsEl.innerHTML = buildTagsMarkup(job);
    }

    // 4-Step Phase Stepper
    updatePhaseStepperElement(card.querySelector(".phase-stepper"), job);

    // Progress Fill (preserved DOM node for smooth CSS transform transition + active sheen)
    const fillEl = card.querySelector(".progress-fill");
    if (fillEl) {
      const isActive = job.status === "queued" || job.status === "downloading" || job.status === "processing";
      fillEl.classList.toggle("is-active", isActive);
      fillEl.classList.toggle("is-done", isDone);
      fillEl.classList.toggle("is-error", isErr);
      const pct = Number(job.progress || 0);
      const targetScale = `scaleX(${Math.max(0, Math.min(1, pct / 100))})`;
      if (animateInitialFill && pct > 0) {
        fillEl.style.transform = "scaleX(0)";
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            fillEl.style.transform = targetScale;
          });
        });
      } else {
        fillEl.style.transform = targetScale;
      }
    }

    // Tabular stats
    const pctEl = card.querySelector(".stat-pct");
    const spdEl = card.querySelector(".stat-speed");
    const etaEl = card.querySelector(".stat-eta");
    const szEl = card.querySelector(".stat-size");
    if (pctEl) pctEl.textContent = `${Number(job.progress || 0).toFixed(1)}%`;
    if (spdEl) spdEl.textContent = job.speed_text || "--";
    if (etaEl) etaEl.textContent = `ETA ${job.eta_text || "--"}`;
    if (szEl) szEl.textContent = job.size_text || "--";

    // Detail or error message
    const detailEl = card.querySelector(".job-detail-line");
    if (detailEl) {
      if (job.error_message) {
        detailEl.className = "job-detail-line job-error-msg";
        detailEl.textContent = job.error_message;
        detailEl.title = job.error_message;
      } else {
        detailEl.className = "job-detail-line channel-name";
        detailEl.textContent = job.status_detail || "";
        detailEl.title = "";
      }
    }

    // Actions (patch only when state/path changes)
    const actionsKey = `${job.status}|${job.output_path || ""}`;
    if (card._actionsKey !== actionsKey) {
      card._actionsKey = actionsKey;
      const actionsEl = card.querySelector(".job-actions");
      if (actionsEl) actionsEl.innerHTML = buildActionsMarkup(job);
    }
  }

  function renderQueue({ justCompletedId = null } = {}) {
    const list = el("queue-list");
    const empty = el("queue-empty");
    el("queue-count").textContent = String(state.queue.length);

    if (state.queue.length === 0) {
      list.innerHTML = "";
      empty.classList.remove("is-hidden");
      return;
    }
    empty.classList.add("is-hidden");

    const existingById = new Map();
    Array.from(list.children).forEach((node) => {
      if (node.dataset && node.dataset.jobId) {
        existingById.set(node.dataset.jobId, node);
      }
    });

    const activeIds = new Set(state.queue.map((j) => j.job_id));
    existingById.forEach((node, jid) => {
      if (!activeIds.has(jid)) {
        node.remove();
        existingById.delete(jid);
      }
    });

    state.queue.forEach((job, index) => {
      let card = existingById.get(job.job_id);
      if (!card) {
        card = createJobCardElement(job);
        existingById.set(job.job_id, card);
      } else {
        patchJobCardElement(card, job, { justCompleted: justCompletedId === job.job_id });
      }
      const currentAtIdx = list.children[index];
      if (currentAtIdx !== card) {
        list.insertBefore(card, currentAtIdx || null);
      }
    });
  }

  function syncDisplayedJobToState(job, { prependIfMissing = true, justCompleted = false } = {}) {
    const idx = state.queue.findIndex((j) => j.job_id === job.job_id);
    if (idx >= 0) {
      state.queue[idx] = job;
    } else if (prependIfMissing) {
      state.queue.unshift(job);
    } else {
      state.queue.push(job);
    }
    renderQueue({ justCompletedId: justCompleted ? job.job_id : null });
  }

  function clearPresenter(jobId) {
    const p = jobPresenters.get(jobId);
    if (p && p.timerId) {
      clearTimeout(p.timerId);
    }
    jobPresenters.delete(jobId);
  }

  function scheduleNextPhaseStep(jobId) {
    const presenter = jobPresenters.get(jobId);
    if (!presenter || presenter.timerId || presenter.pending.length === 0) return;

    const elapsed = performance.now() - presenter.lastStepAt;
    const delay = Math.max(0, PHASE_DWELL_MS - elapsed);

    presenter.timerId = setTimeout(() => {
      presenter.timerId = null;
      const current = jobPresenters.get(jobId);
      if (!current || current.pending.length === 0) return;

      const nextSnap = current.pending.shift();
      const prevPhase = current.displayed.phase || current.displayed.status;
      current.displayed = nextSnap;
      current.lastStepAt = performance.now();

      const justDone = prevPhase !== "done" && (nextSnap.phase === "done" || nextSnap.status === "done");
      syncDisplayedJobToState(nextSnap, { prependIfMissing: true, justCompleted: justDone });

      if (current.pending.length > 0) {
        scheduleNextPhaseStep(jobId);
      }
    }, delay);
  }

  function ingestJobSnapshot(rawJob, { fromPoll = false, prependIfMissing = true, ignoreIfAlreadyTracked = false } = {}) {
    if (!rawJob || !rawJob.job_id) return;
    const jobId = rawJob.job_id;
    const normPhase = rawJob.phase || rawJob.status || "queued";
    const normStep = typeof rawJob.phase_step === "number" ? rawJob.phase_step : inferPhaseStep(normPhase);
    const snap = { ...rawJob, phase: normPhase, phase_step: normStep };

    let presenter = jobPresenters.get(jobId);
    if (!presenter) {
      presenter = {
        displayed: snap,
        pending: [],
        timerId: null,
        lastStepAt: performance.now(),
      };
      jobPresenters.set(jobId, presenter);
      syncDisplayedJobToState(snap, { prependIfMissing });
      return;
    }

    if (ignoreIfAlreadyTracked) {
      return;
    }

    const dispPhase = presenter.displayed.phase || presenter.displayed.status;
    const dispStep = typeof presenter.displayed.phase_step === "number" ? presenter.displayed.phase_step : inferPhaseStep(dispPhase);

    // Retry / reset backwards (only from terminal states, never from active fetching/downloading/merging)
    if (normPhase === "queued" && (dispPhase === "error" || dispPhase === "cancelled" || dispPhase === "done")) {
      if (presenter.timerId) {
        clearTimeout(presenter.timerId);
        presenter.timerId = null;
      }
      presenter.pending = [];
      presenter.displayed = snap;
      presenter.lastStepAt = performance.now();
      syncDisplayedJobToState(snap, { prependIfMissing: true });
      return;
    }

    // Never hide error or cancellation behind a dwell timer
    if (normPhase === "error" || normPhase === "cancelled") {
      if (presenter.timerId) {
        clearTimeout(presenter.timerId);
        presenter.timerId = null;
      }
      presenter.pending = [];
      presenter.displayed = snap;
      presenter.lastStepAt = performance.now();
      syncDisplayedJobToState(snap, { prependIfMissing: true });
      return;
    }

    const latest = presenter.pending.length > 0 ? presenter.pending[presenter.pending.length - 1] : presenter.displayed;
    const latestStep = typeof latest.phase_step === "number" ? latest.phase_step : inferPhaseStep(latest.phase);

    // Ignore stale poll or out-of-order updates
    if (normStep < latestStep) return;
    if (normStep === latestStep && snap.phase === latest.phase && Number(snap.progress || 0) < Number(latest.progress || 0)) {
      return;
    }
    if (fromPoll && presenter.pending.length > 0 && normStep <= latestStep && Number(snap.progress || 0) <= Number(latest.progress || 0)) {
      return;
    }

    // Same phase and no pending queue -> update immediately in place
    if (snap.phase === dispPhase && presenter.pending.length === 0) {
      presenter.displayed = snap;
      syncDisplayedJobToState(snap, { prependIfMissing: true });
      return;
    }

    // Coalesce into tail if same phase, otherwise push new phase step
    if (presenter.pending.length > 0 && snap.phase === latest.phase) {
      presenter.pending[presenter.pending.length - 1] = snap;
    } else {
      presenter.pending.push(snap);
    }
    scheduleNextPhaseStep(jobId);
  }

  function reconcileQueueFromServerList(serverJobs) {
    const incoming = serverJobs || [];
    const incomingIds = new Set(incoming.map((j) => j.job_id));

    state.queue = state.queue.filter((j) => {
      if (!incomingIds.has(j.job_id)) {
        clearPresenter(j.job_id);
        return false;
      }
      return true;
    });

    incoming.forEach((job) => {
      ingestJobSnapshot(job, { fromPoll: true, prependIfMissing: false });
    });
    renderQueue();
  }

  function scrollAndFlashJobCard(jobId) {
    if (!jobId) return;
    requestAnimationFrame(() => {
      const card = document.querySelector(`.job-card[data-job-id="${CSS.escape(jobId)}"]`);
      if (card) {
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        card.classList.add("is-focus-flash");
        setTimeout(() => card.classList.remove("is-focus-flash"), 950);
      } else {
        el("queue-section")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  }

  function renderHistoryPlatformFilters() {
    const container = el("history-platform-filters");
    if (!container) return;

    const counts = { All: state.history.length, YouTube: 0, Instagram: 0, TikTok: 0, Facebook: 0 };
    state.history.forEach((item) => {
      const p = item.platform || "Web";
      if (Object.prototype.hasOwnProperty.call(counts, p)) {
        counts[p] += 1;
      }
    });

    const platforms = ["All", "YouTube", "Instagram", "TikTok", "Facebook"];
    container.innerHTML = platforms
      .map((p) => {
        const active = state.historyPlatform === p ? "is-active" : "";
        return `
        <button class="filter-pill ${active}" type="button" data-platform-filter="${escapeHtml(p)}" role="tab" aria-selected="${state.historyPlatform === p}">
          <span>${escapeHtml(p)}</span>
          <span class="filter-pill-count tabular">${counts[p]}</span>
        </button>`;
      })
      .join("");
  }

  function renderHistory() {
    renderHistoryPlatformFilters();
    const query = (el("history-search").value || "").trim().toLowerCase();
    const activePlatform = state.historyPlatform || "All";

    const items = state.history.filter((item) => {
      if (activePlatform !== "All" && (item.platform || "Web") !== activePlatform) {
        return false;
      }
      if (!query) return true;
      return (
        (item.title || "").toLowerCase().includes(query) ||
        (item.platform || "").toLowerCase().includes(query)
      );
    });

    el("history-count").textContent = String(state.history.length);
    el("history-panel-count").textContent = String(state.history.length);

    const list = el("history-list");
    const empty = el("history-empty");
    if (items.length === 0) {
      list.innerHTML = "";
      const emptyTitle = el("history-empty-title");
      const emptySub = el("history-empty-sub");
      if (state.history.length > 0) {
        if (emptyTitle) emptyTitle.textContent = "No matching downloads";
        if (emptySub) {
          emptySub.textContent =
            activePlatform !== "All"
              ? `No ${activePlatform} downloads match your current filter`
              : "No downloads match your search query";
        }
      } else {
        if (emptyTitle) emptyTitle.textContent = "No completed downloads yet";
        if (emptySub) emptySub.textContent = "Finished videos, audio tracks, and transcripts appear here with direct AIPY Studio export";
      }
      empty.classList.remove("is-hidden");
      return;
    }
    empty.classList.add("is-hidden");

    list.innerHTML = items
      .map((item) => {
        const thumbHtml = item.thumbnail
          ? `<img class="job-thumb" src="${escapeHtml(item.thumbnail)}" alt="" />`
          : thumbPlaceholderSvg();

        const studioTag = item.sent_to_studio
          ? `<span class="tag is-studio">Studio: ${escapeHtml(item.sent_to_studio.project_name)}</span>`
          : "";

        const durationTag =
          item.duration_text && item.duration_text !== "--:--"
            ? `<span class="tag tabular">${escapeHtml(item.duration_text)}</span>`
            : "";

        const { filename, folder } = formatCompactPath(item.file_path);
        const completedStamp = (item.completed_at || "").replace("T", " ").slice(0, 16);

        return `
        <div class="surface job-card">
          <div class="job-thumb-wrap">${thumbHtml}</div>
          <div class="job-info">
            <div class="job-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</div>
            <div class="job-tags">
              <span class="tag">${escapeHtml(item.platform)}</span>
              <span class="tag">${escapeHtml(item.format_label || item.format_preset)}</span>
              <span class="tag tabular">${escapeHtml(item.size_text || "--")}</span>
              ${durationTag}
              ${studioTag}
            </div>
            <div class="history-meta-line" title="${escapeHtml(item.file_path || "")}">
              <span class="history-filename">${escapeHtml(filename || item.title)}</span>
              ${folder ? `<span class="history-folder">&bull; ${escapeHtml(folder)}</span>` : ""}
              ${completedStamp ? `<span class="history-folder tabular">&bull; ${escapeHtml(completedStamp)}</span>` : ""}
            </div>
          </div>
          <div class="job-actions">
            <button class="btn btn-secondary btn-sm" data-h-action="open-file" data-path="${escapeHtml(item.file_path)}" type="button">Open</button>
            <button class="btn btn-secondary btn-sm" data-h-action="open-folder" data-path="${escapeHtml(item.file_path)}" type="button">Folder</button>
            <button class="btn btn-secondary btn-sm" data-h-action="send-studio" data-path="${escapeHtml(item.file_path)}" data-id="${escapeHtml(item.id)}" type="button">Send to Studio</button>
            <button class="btn btn-ghost btn-sm" data-h-action="redownload" data-id="${escapeHtml(item.id)}" type="button">Re-queue</button>
            <button class="btn btn-danger-ghost btn-sm" data-h-action="delete" data-id="${escapeHtml(item.id)}" type="button">Delete</button>
          </div>
        </div>`;
      })
      .join("");
  }

  window.__onJobUpdate = function (job) {
    ingestJobSnapshot(job, { fromPoll: false, prependIfMissing: true });
    if (job && job.status === "done") {
      refreshHistoryOnly();
    }
  };

  window.__onInstagramSessionUpdate = async function (session) {
    renderInstagramSession(session);
    if (session && session.connected) {
      showToast("Instagram connected! Retrying...", "ok");
      const pending = state.pendingIgRetry;
      state.pendingIgRetry = null;
      if (pending && pending.type === "analyze") {
        await runAnalyze();
      } else if (pending && pending.type === "job" && pending.jobId) {
        const res = await api().retry_job(pending.jobId);
        if (res?.job) window.__onJobUpdate(res.job);
      }
    } else if (session && session.cancelled) {
      state.pendingIgRetry = null;
    }
  };

  async function startInstagramConnect(retryContext = null, forceRelogin = false) {
    state.pendingIgRetry = retryContext;
    const bridge = api();
    if (!bridge || typeof bridge.connect_instagram !== "function") {
      showToast("Instagram login window is unavailable in this mode", "error");
      return;
    }
    const res = await bridge.connect_instagram(Boolean(forceRelogin));
    if (res && !res.ok) {
      state.pendingIgRetry = null;
      showToast(res.error || "Could not open Instagram login window", "error");
    }
  }

  async function refreshHistoryOnly() {
    try {
      const hist = await api().get_history();
      state.history = hist || [];
      renderHistory();
      refreshPlaylistHistoryBadges();
    } catch (_) {}
  }

  function setSkeletonVisible(visible) {
    const sk = el("preview-skeleton");
    if (!sk) return;
    if (visible) {
      el("preview-card")?.classList.add("is-hidden");
      el("playlist-card")?.classList.add("is-hidden");
      sk.classList.remove("is-hidden");
      triggerEnterAnimation(sk);
    } else {
      sk.classList.add("is-hidden");
    }
  }

  async function runAnalyze() {
    const url = el("url-input").value.trim();
    if (!url) {
      showAnalyzerError("Paste a video or playlist URL first");
      return;
    }
    const btn = el("btn-analyze");
    const cookies = getDefaultCookies();
    btn.disabled = true;
    btn.querySelector("span").textContent = "Analyzing";
    showAnalyzerError("");
    setSkeletonVisible(true);

    try {
      const res = await api().analyze_url(url, cookies);
      setSkeletonVisible(false);
      if (!res || !res.ok) {
        showAnalyzerError(res?.error || "Failed to analyze link", {
          needsCookies: Boolean(res?.needs_cookies),
          needsInstagramLogin: Boolean(res?.needs_instagram_login),
        });
        return;
      }
      renderPreview(res);

      // Non-blocking background thumbnail proxy upgrade if CDN timed out during fast analyze
      if (!res.is_playlist && res.thumbnail_needs_proxy && res.thumbnail_raw && api().fetch_thumbnail_proxy) {
        api()
          .fetch_thumbnail_proxy(res.thumbnail_raw)
          .then((proxied) => {
            if (proxied?.ok && proxied.data_url && state.analysis && state.analysis.url === res.url) {
              state.analysis.thumbnail = proxied.data_url;
              const thumb = el("preview-thumb");
              if (thumb) thumb.src = proxied.data_url;
            }
          })
          .catch(() => {});
      }
    } catch (err) {
      setSkeletonVisible(false);
      showAnalyzerError(String(err));
    } finally {
      btn.disabled = false;
      btn.querySelector("span").textContent = "Analyze";
    }
  }

  async function enqueueFromPreview(subsOnly = false, { scrollToQueue = false, buttonEl = null } = {}) {
    const data = state.analysis;
    if (!data) {
      showToast("Analyze a link first before downloading", "error");
      return;
    }

    const totalDuration = typeof data.duration === "number" && data.duration > 0 ? data.duration : null;
    const fromVal = el("trim-from").value.trim();
    const toVal = el("trim-to").value.trim();
    const trimCheck = validateTrimRangeJs(fromVal, toVal, totalDuration);
    if (!trimCheck.valid) {
      showAnalyzerError(trimCheck.error);
      return;
    }

    if (buttonEl) buttonEl.disabled = true;
    try {
      const payload = {
        url: data.url,
        title: data.title,
        platform: data.platform,
        thumbnail: data.thumbnail,
        duration_text: data.duration_text,
        format_preset: subsOnly ? "subs_only" : el("quality-select").value,
        cookies_browser: getDefaultCookies(),
        trim_start: fromVal,
        trim_end: toVal,
        subtitle_mode: subsOnly
          ? el("sub-mode-select").value === "none"
            ? "txt"
            : el("sub-mode-select").value
          : el("sub-mode-select").value,
        subtitle_lang: el("sub-lang-select").value || "en",
      };

      const res = await api().enqueue_download(payload);
      if (!res || !res.ok) {
        showAnalyzerError(res?.error || "Could not start download");
        return;
      }
      showAnalyzerError("");
      ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
      if (scrollToQueue) {
        flashButtonConfirmed(buttonEl, "Started");
        scrollAndFlashJobCard(res.job.job_id);
        showToast("Download started", "ok");
      } else {
        flashButtonConfirmed(buttonEl, "Queued");
        showToast("Added to download queue", "ok");
      }
    } catch (err) {
      showAnalyzerError(String(err));
    } finally {
      if (buttonEl) buttonEl.disabled = false;
    }
  }

  async function quickQueueUrl() {
    const url = el("url-input").value.trim();
    if (!url) {
      showAnalyzerError("Paste a URL first");
      return;
    }
    const preset = getDefaultFormat();
    const presetLabel = PRESET_LABELS[preset] || preset;
    const btn = el("btn-quick-queue");
    if (btn) btn.disabled = true;

    try {
      const res = await api().enqueue_download({
        url,
        format_preset: preset,
        cookies_browser: getDefaultCookies(),
        subtitle_mode: "none",
      });
      if (!res || !res.ok) {
        showAnalyzerError(res?.error || "Invalid URL");
        return;
      }
      showAnalyzerError("");
      ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
      el("url-input").value = "";
      syncUrlClearButton();
      if (btn) flashButtonConfirmed(btn, "Queued");
      scrollAndFlashJobCard(res.job.job_id);
      showToast(`Queued with ${presetLabel} preset`, "ok");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function syncUrlClearButton() {
    const hasVal = Boolean((el("url-input")?.value || "").trim());
    el("btn-clear-url")?.classList.toggle("is-hidden", !hasVal);
  }

  /* Clipboard Auto-Detect Banner */
  function hideClipboardBanner({ remember = false } = {}) {
    if (remember && state.activeClipboard?.signature) {
      state.seenClipboardSignatures.add(state.activeClipboard.signature);
    }
    state.activeClipboard = null;
    el("clipboard-banner")?.classList.add("is-hidden");
  }

  function renderClipboardBanner(clipData) {
    const banner = el("clipboard-banner");
    const badge = el("clipboard-badge");
    const urlText = el("clipboard-url-text");
    const actionsEl = el("clipboard-actions");
    if (!banner || !badge || !urlText || !actionsEl || !clipData?.urls?.length) return;

    state.activeClipboard = clipData;
    const urls = clipData.urls;
    const defFmt = getDefaultFormat();
    const defLabel = PRESET_LABELS[defFmt] || defFmt;

    if (urls.length === 1) {
      badge.textContent = `${detectPlatformLabel(urls[0])} clipboard`;
      urlText.textContent = urls[0];
      urlText.title = urls[0];
      actionsEl.innerHTML = `
        <button class="btn btn-primary btn-sm" id="btn-clip-analyze" type="button">Analyze</button>
        <button class="btn btn-secondary btn-sm" id="btn-clip-download" type="button">Download (${escapeHtml(defLabel)})</button>
        <button class="btn btn-ghost btn-sm" id="btn-clip-dismiss" type="button">Dismiss</button>
      `;

      el("btn-clip-analyze").addEventListener("click", () => {
        const targetUrl = urls[0];
        hideClipboardBanner({ remember: true });
        el("url-input").value = targetUrl;
        syncUrlClearButton();
        runAnalyze();
      });

      el("btn-clip-download").addEventListener("click", async () => {
        const targetUrl = urls[0];
        const dlBtn = el("btn-clip-download");
        dlBtn.disabled = true;
        try {
          const res = await api().enqueue_download({
            url: targetUrl,
            format_preset: getDefaultFormat(),
            cookies_browser: getDefaultCookies(),
            subtitle_mode: "none",
          });
          if (!res || !res.ok) {
            showToast(res?.error || "Could not queue clipboard link", "error");
            return;
          }
          hideClipboardBanner({ remember: true });
          ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
          scrollAndFlashJobCard(res.job.job_id);
          showToast(`Download started (${defLabel})`, "ok");
        } finally {
          dlBtn.disabled = false;
        }
      });
    } else {
      badge.textContent = `${urls.length} clipboard links`;
      urlText.textContent = `${urls[0]} (+${urls.length - 1} more)`;
      urlText.title = urls.join("\n");
      actionsEl.innerHTML = `
        <button class="btn btn-primary btn-sm" id="btn-clip-bulk" type="button">Open in Bulk (${urls.length} links)</button>
        <button class="btn btn-ghost btn-sm" id="btn-clip-dismiss" type="button">Dismiss</button>
      `;

      el("btn-clip-bulk").addEventListener("click", () => {
        hideClipboardBanner({ remember: true });
        openBulkModal(urls.join("\n"));
      });
    }

    el("btn-clip-dismiss").addEventListener("click", () => {
      hideClipboardBanner({ remember: true });
    });

    const wasHidden = banner.classList.contains("is-hidden");
    banner.classList.remove("is-hidden");
    if (wasHidden) triggerEnterAnimation(banner);
  }

  async function checkClipboardAutoDetect() {
    if (state.settings && state.settings.clipboard_autodetect === false) {
      hideClipboardBanner({ remember: false });
      return;
    }
    const bridge = api();
    if (!bridge || typeof bridge.read_clipboard_links !== "function") return;
    try {
      const res = await bridge.read_clipboard_links();
      if (!res || !res.ok || !Array.isArray(res.urls) || res.urls.length === 0) return;
      if (res.signature && state.seenClipboardSignatures.has(res.signature)) return;

      const currentInput = (el("url-input")?.value || "").trim();
      if (res.urls.length === 1) {
        const u = res.urls[0];
        if (u === currentInput) return;
        if (state.analysis && !state.analysis.is_playlist && state.analysis.url === u) return;
      }

      renderClipboardBanner(res);
    } catch (_) {}
  }

  async function pasteAndAnalyzeClipboard() {
    let urls = [];
    const bridge = api();
    if (bridge && typeof bridge.read_clipboard_links === "function") {
      try {
        const res = await bridge.read_clipboard_links();
        if (res?.ok && Array.isArray(res.urls)) {
          urls = res.urls;
          if (res.signature) state.seenClipboardSignatures.add(res.signature);
        }
      } catch (_) {}
    }
    if (urls.length === 0 && navigator.clipboard?.readText) {
      try {
        const text = await navigator.clipboard.readText();
        urls = extractUrlsFromTextJs(text);
      } catch (_) {}
    }

    if (urls.length === 0) {
      showToast("No valid http or https link found in clipboard", "error");
      return;
    }
    hideClipboardBanner({ remember: true });
    setActiveTab("grab");
    if (urls.length >= 2) {
      openBulkModal(urls.join("\n"));
      return;
    }
    el("url-input").value = urls[0];
    syncUrlClearButton();
    runAnalyze();
  }

  function parseBulkLines(rawText) {
    const lines = String(rawText || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    const seen = new Set();
    const valid = [];
    let invalidCount = 0;

    lines.forEach((line) => {
      if (/^https?:\/\/\S+$/i.test(line)) {
        if (!seen.has(line)) {
          seen.add(line);
          valid.push(line);
        }
      } else {
        invalidCount += 1;
      }
    });
    return { valid, invalidCount, totalLines: lines.length };
  }

  function updateBulkCount() {
    const { valid, invalidCount } = parseBulkLines(el("bulk-urls-input")?.value);
    const label = el("bulk-url-count");
    if (label) {
      label.textContent =
        invalidCount > 0
          ? `${valid.length} valid links (${invalidCount} skipped)`
          : `${valid.length} valid links`;
    }
    const queueBtn = el("btn-bulk-queue-all");
    if (queueBtn) {
      queueBtn.disabled = valid.length === 0;
      queueBtn.textContent = valid.length > 0 ? `Queue all (${valid.length})` : "Queue all";
    }
  }

  function openBulkModal(prefillText = null) {
    el("bulk-cookies-select").value = getDefaultCookies();
    const defFmt = getDefaultFormat();
    const bulkQual = el("bulk-quality-select");
    if (bulkQual && Array.from(bulkQual.options).some((o) => o.value === defFmt)) {
      bulkQual.value = defFmt;
    }
    if (typeof prefillText === "string") {
      el("bulk-urls-input").value = prefillText.trim();
    }
    updateBulkCount();
    openModalAnimated(el("bulk-modal"));
    el("bulk-urls-input").focus();
  }

  function closeBulkModal() {
    closeModalAnimated(el("bulk-modal"));
  }

  function openShortcutsModal() {
    openModalAnimated(el("shortcuts-modal"));
  }

  function closeShortcutsModal() {
    closeModalAnimated(el("shortcuts-modal"));
  }

  function toggleShortcutsModal() {
    const modal = el("shortcuts-modal");
    if (!modal) return;
    if (modal.classList.contains("is-hidden")) openShortcutsModal();
    else closeShortcutsModal();
  }

  async function submitBulkQueue() {
    const { valid } = parseBulkLines(el("bulk-urls-input").value);
    if (valid.length === 0) {
      showToast("Paste at least one valid URL", "error");
      return;
    }
    const btn = el("btn-bulk-queue-all");
    btn.disabled = true;
    const preset = el("bulk-quality-select").value;
    const cookies = el("bulk-cookies-select").value;
    const subMode = el("bulk-sub-select").value;

    const items = valid.map((url) => ({
      url,
      format_preset: preset,
      cookies_browser: cookies,
      subtitle_mode: subMode,
      subtitle_lang: "en",
    }));

    try {
      const res = await api().enqueue_batch(items);
      if (res && res.ok) {
        [...(res.added || [])].reverse().forEach((job) => {
          ingestJobSnapshot(job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
        });
        el("bulk-urls-input").value = "";
        closeBulkModal();
        showToast(`Queued ${res.added.length} downloads`, "ok");
      } else {
        showToast(res?.errors?.[0] || "Failed to queue links", "error");
      }
    } finally {
      updateBulkCount();
    }
  }

  async function queueSelectedPlaylistItems() {
    const data = state.analysis;
    if (!data || !data.is_playlist) return;

    const checks = Array.from(document.querySelectorAll(".pl-item-check:checked"));
    if (checks.length === 0) {
      showToast("Select at least one playlist item", "error");
      return;
    }

    const preset = el("pl-quality-select").value;
    const subMode = el("pl-sub-select").value;
    const cookies = getDefaultCookies();

    const items = checks
      .map((cb) => data.entries[Number(cb.dataset.index)])
      .filter((entry) => entry && entry.url)
      .map((entry) => ({
        url: entry.url,
        title: entry.title,
        platform: data.platform,
        thumbnail: entry.thumbnail || data.thumbnail,
        duration_text: entry.duration_text,
        format_preset: preset,
        cookies_browser: cookies,
        subtitle_mode: subMode,
        subtitle_lang: "en",
      }));

    const btn = el("btn-pl-queue");
    btn.disabled = true;
    try {
      const res = await api().enqueue_batch(items);
      if (res && res.ok) {
        [...(res.added || [])].reverse().forEach((job) => {
          ingestJobSnapshot(job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
        });
        flashButtonConfirmed(btn, "Queued");
        showToast(`Queued ${res.added.length} playlist items`, "ok");
      } else {
        showToast("Failed to queue playlist items", "error");
      }
    } finally {
      updatePlaylistSummary();
    }
  }

  async function openStudioModal(filePath, historyId = null) {
    state.studioModalContext = { filePath, historyId };
    el("studio-source-name").textContent = filePath;

    const res = await api().list_studio_projects();
    const select = el("studio-project-select");
    if (!res || !res.ok || !res.projects || res.projects.length === 0) {
      select.innerHTML = `<option value="">No projects found in AIPY Video Studio</option>`;
      el("btn-confirm-studio-send").disabled = true;
      showToast(res?.error || "No AIPY Video Studio projects found", "error");
    } else {
      state.studioProjects = res.projects;
      select.innerHTML = res.projects
        .map(
          (p) =>
            `<option value="${escapeHtml(p.path)}">${escapeHtml(p.name)} (${p.width}x${p.height}, ${p.fps}fps)</option>`
        )
        .join("");
      el("btn-confirm-studio-send").disabled = false;
    }

    openModalAnimated(el("studio-modal"));
  }

  function closeStudioModal() {
    closeModalAnimated(el("studio-modal"));
    state.studioModalContext = null;
  }

  async function confirmSendToStudio() {
    if (!state.studioModalContext) return;
    const projectPath = el("studio-project-select").value;
    const subdir = el("studio-subdir-select").value;
    if (!projectPath) return;

    const btn = el("btn-confirm-studio-send");
    btn.disabled = true;
    const res = await api().send_to_studio(
      state.studioModalContext.filePath,
      projectPath,
      subdir,
      state.studioModalContext.historyId
    );
    btn.disabled = false;

    if (!res || !res.ok) {
      showToast(res?.error || "Copy failed", "error");
      return;
    }
    closeStudioModal();
    showToast(`Copied to ${res.project_name} (${res.subdir})`, "ok");
    await refreshHistoryOnly();
  }

  async function runUpdateYtdlp(triggerBtn) {
    const labelSpan = triggerBtn.querySelector("span");
    const original = labelSpan ? labelSpan.textContent : triggerBtn.textContent;
    triggerBtn.disabled = true;
    if (labelSpan) labelSpan.textContent = "Updating";
    else triggerBtn.textContent = "Updating";
    try {
      const res = await api().update_ytdlp();
      if (res?.environment) renderEnvironment(res.environment);
      showToast(res?.message || "Update finished", res?.ok ? "ok" : "error");
    } finally {
      triggerBtn.disabled = false;
      if (labelSpan) labelSpan.textContent = original || "Update yt-dlp";
      else triggerBtn.textContent = original || "Update yt-dlp";
    }
  }

  function setupDragAndDrop(dropEl) {
    if (!dropEl) return;
    let dragDepth = 0;

    dropEl.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragDepth += 1;
      dropEl.classList.add("is-drag-over");
    });

    dropEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      dropEl.classList.add("is-drag-over");
    });

    dropEl.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dropEl.classList.remove("is-drag-over");
    });

    dropEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      dragDepth = 0;
      dropEl.classList.remove("is-drag-over");

      let textPayload = "";
      const files = e.dataTransfer?.files;
      if (files && files.length > 0) {
        const file = files[0];
        if (file.size <= 512 * 1024) {
          try {
            textPayload = await file.text();
          } catch (_) {}
        }
      }
      if (!textPayload) {
        textPayload =
          e.dataTransfer?.getData("text/uri-list") ||
          e.dataTransfer?.getData("text/plain") ||
          "";
      }

      const urls = extractUrlsFromTextJs(textPayload);
      if (urls.length === 0) {
        showToast("No valid http or https link found in dropped item", "error");
        return;
      }
      hideClipboardBanner({ remember: true });
      if (urls.length >= 2) {
        openBulkModal(urls.join("\n"));
        return;
      }
      el("url-input").value = urls[0];
      syncUrlClearButton();
      runAnalyze();
    });
  }

  function isTypingElement(target) {
    if (!target) return false;
    if (target.isContentEditable) return true;
    const tag = (target.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  }

  function bindEvents() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
    });

    setupDragAndDrop(el("analyzer-dropzone"));

    el("btn-analyze").addEventListener("click", runAnalyze);
    el("url-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.ctrlKey && !e.metaKey) runAnalyze();
    });
    el("url-input").addEventListener("input", syncUrlClearButton);
    el("url-input").addEventListener("paste", (e) => {
      const text = e.clipboardData?.getData("text") || "";
      const urls = extractUrlsFromTextJs(text);
      if (urls.length >= 2) {
        e.preventDefault();
        openBulkModal(urls.join("\n"));
      }
    });

    el("btn-clear-url").addEventListener("click", () => {
      el("url-input").value = "";
      syncUrlClearButton();
      showAnalyzerError("");
      el("url-input").focus();
    });

    el("btn-paste-url").addEventListener("click", async () => {
      const btn = el("btn-paste-url");
      let text = "";
      try {
        if (navigator.clipboard?.readText) {
          text = await navigator.clipboard.readText();
        }
      } catch (_) {}

      if (!text && api()?.read_clipboard_links) {
        try {
          const clipRes = await api().read_clipboard_links();
          if (clipRes?.ok && Array.isArray(clipRes.urls) && clipRes.urls.length > 0) {
            text = clipRes.urls.join("\n");
          }
        } catch (_) {}
      }

      if (text) {
        const urls = extractUrlsFromTextJs(text);
        if (urls.length >= 2) {
          openBulkModal(urls.join("\n"));
          return;
        }
        el("url-input").value = urls[0] || text.trim();
        syncUrlClearButton();
        showAnalyzerError("");
        flashButtonConfirmed(btn, "Pasted", 900);
        el("url-input").focus();
      } else {
        showToast("Clipboard is empty or blocked; press Ctrl+V inside the link box", "error");
      }
    });

    el("btn-bulk-open").addEventListener("click", () => openBulkModal());
    el("btn-close-bulk-modal").addEventListener("click", closeBulkModal);
    el("btn-cancel-bulk-modal").addEventListener("click", closeBulkModal);
    el("bulk-urls-input").addEventListener("input", updateBulkCount);
    el("btn-bulk-queue-all").addEventListener("click", submitBulkQueue);

    el("btn-shortcuts-open").addEventListener("click", toggleShortcutsModal);
    el("btn-close-shortcuts-modal").addEventListener("click", closeShortcutsModal);
    el("btn-done-shortcuts-modal").addEventListener("click", closeShortcutsModal);

    // Custom frameless window controls & titlebar double-click
    el("btn-win-minimize")?.addEventListener("click", () => api()?.minimize_window?.());
    const updateMaxBtnIcon = (maximized) => {
      const btn = el("btn-win-maximize");
      if (!btn) return;
      btn.title = maximized ? "Restore" : "Maximize";
      btn.innerHTML = maximized
        ? `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="4" width="13" height="13" rx="1.5"/><path d="M4 8v10.5A1.5 1.5 0 0 0 5.5 20H16"/></svg>`
        : `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="5" width="14" height="14" rx="1.5"/></svg>`;
    };
    const handleToggleMaximize = async () => {
      const res = await api()?.toggle_maximize_window?.();
      if (res && typeof res.maximized === "boolean") {
        updateMaxBtnIcon(res.maximized);
      }
    };
    el("btn-win-maximize")?.addEventListener("click", handleToggleMaximize);
    el("btn-win-close")?.addEventListener("click", () => api()?.close_window?.());
    document.querySelectorAll(".pywebview-drag-region").forEach((region) => {
      region.addEventListener("dblclick", handleToggleMaximize);
    });

    el("btn-quick-queue")?.addEventListener("click", quickQueueUrl);
    el("btn-download").addEventListener("click", () =>
      enqueueFromPreview(false, { scrollToQueue: true, buttonEl: el("btn-download") })
    );
    el("btn-add-queue").addEventListener("click", () =>
      enqueueFromPreview(false, { scrollToQueue: false, buttonEl: el("btn-add-queue") })
    );
    el("btn-subs-only").addEventListener("click", () =>
      enqueueFromPreview(true, { scrollToQueue: false, buttonEl: el("btn-subs-only") })
    );
    el("btn-dismiss-preview").addEventListener("click", () => renderPreview(null));

    el("quality-select").addEventListener("change", updateQualityTelemetry);
    el("trim-from").addEventListener("input", updateQualityTelemetry);
    el("trim-to").addEventListener("input", updateQualityTelemetry);
    el("btn-clear-trim").addEventListener("click", () => {
      el("trim-from").value = "";
      el("trim-to").value = "";
      updateQualityTelemetry();
    });

    el("btn-connect-instagram-error")?.addEventListener("click", () => {
      const force = Boolean(state.instagramSession?.connected);
      startInstagramConnect({ type: "analyze" }, force);
    });

    el("quick-cookies-select")?.addEventListener("change", () => {
      const val = el("quick-cookies-select")?.value || "none";
      el("btn-browse-cookies-quick")?.classList.toggle("is-hidden", val !== "cookies_file");
    });

    el("btn-browse-cookies-quick")?.addEventListener("click", async () => {
      const res = await api().pick_cookies_file();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        showToast("cookies.txt loaded", "ok");
        runAnalyze();
      } else if (res?.error) {
        showToast(res.error, "error");
      }
    });

    el("btn-retry-with-cookies")?.addEventListener("click", async () => {
      const chosen = el("quick-cookies-select")?.value || "firefox";
      if (chosen === "cookies_file" && !(state.settings?.cookies_file || "").trim()) {
        const pickRes = await api().pick_cookies_file();
        if (!pickRes?.ok) return;
        if (pickRes.settings) renderSettings(pickRes.settings);
      } else {
        const res = await api().update_settings({ cookies_browser: chosen });
        if (res?.settings) renderSettings(res.settings);
      }
      runAnalyze();
    });

    /* Playlist Smart Controls */
    el("playlist-list").addEventListener("change", (e) => {
      if (e.target.classList.contains("pl-item-check")) {
        updatePlaylistSummary();
      }
    });

    el("pl-filter-input").addEventListener("input", applyPlaylistFilter);

    const applyRangeAction = () => {
      const data = state.analysis;
      if (!data || !data.is_playlist) return;
      const entries = data.entries || [];
      const expr = el("pl-range-input").value.trim();
      const indices = parseIndexRangeJs(expr, entries.length);
      if (indices.length === 0) {
        showToast("Enter a range such as 1-5, 8, 10-12", "error");
        return;
      }
      const chosen = new Set(indices);
      document.querySelectorAll("#playlist-list .pl-item-check").forEach((cb) => {
        const oneBased = Number(cb.dataset.index) + 1;
        cb.checked = chosen.has(oneBased);
      });
      updatePlaylistSummary();
      flashButtonConfirmed(el("btn-pl-apply-range"), "Applied", 900);
    };

    el("btn-pl-apply-range").addEventListener("click", applyRangeAction);
    el("pl-range-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        applyRangeAction();
      }
    });

    el("btn-pl-first5").addEventListener("click", () => {
      document.querySelectorAll("#playlist-list .pl-item-check").forEach((cb) => {
        const oneBased = Number(cb.dataset.index) + 1;
        cb.checked = oneBased <= 5;
      });
      updatePlaylistSummary();
    });

    el("btn-pl-skip-history").addEventListener("click", () => {
      let skipped = 0;
      document.querySelectorAll("#playlist-list .playlist-row").forEach((row) => {
        const cb = row.querySelector(".pl-item-check");
        if (!cb) return;
        if (row.dataset.inHistory === "1" && cb.checked) {
          cb.checked = false;
          skipped += 1;
        }
      });
      updatePlaylistSummary();
      showToast(skipped > 0 ? `Deselected ${skipped} already in history` : "No checked items matched history", "ok");
    });

    el("btn-pl-invert").addEventListener("click", () => {
      document.querySelectorAll("#playlist-list .playlist-row").forEach((row) => {
        if (row.classList.contains("is-hidden")) return;
        const cb = row.querySelector(".pl-item-check");
        if (cb) cb.checked = !cb.checked;
      });
      updatePlaylistSummary();
    });

    el("btn-pl-toggle-all").addEventListener("click", () => {
      const rows = Array.from(document.querySelectorAll("#playlist-list .playlist-row"));
      const visibleBoxes = rows
        .filter((r) => !r.classList.contains("is-hidden"))
        .map((r) => r.querySelector(".pl-item-check"))
        .filter(Boolean);
      const boxes = visibleBoxes.length > 0 ? visibleBoxes : Array.from(document.querySelectorAll(".pl-item-check"));
      const allChecked = boxes.length > 0 && boxes.every((b) => b.checked);
      boxes.forEach((b) => {
        b.checked = !allChecked;
      });
      updatePlaylistSummary();
    });

    el("btn-pl-queue").addEventListener("click", queueSelectedPlaylistItems);
    el("btn-pl-close").addEventListener("click", () => renderPreview(null));

    el("btn-clear-finished").addEventListener("click", async () => {
      const res = await api().clear_completed_jobs();
      if (res?.ok) {
        reconcileQueueFromServerList(res.queue || []);
      }
    });

    el("queue-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const id = btn.dataset.id;
      const path = btn.dataset.path;

      if (action === "cancel") {
        const res = await api().cancel_job(id);
        if (res?.job) window.__onJobUpdate(res.job);
      } else if (action === "connect-ig-retry") {
        const force = Boolean(state.instagramSession?.connected);
        await startInstagramConnect({ type: "job", jobId: id }, force);
      } else if (action === "retry") {
        const res = await api().retry_job(id);
        if (res?.job) window.__onJobUpdate(res.job);
      } else if (action === "remove") {
        const card = btn.closest(".job-card");
        await api().remove_job(id);
        clearPresenter(id);
        state.queue = state.queue.filter((j) => j.job_id !== id);
        if (card) {
          card.classList.add("card-exit");
          setTimeout(() => renderQueue(), 130);
        } else {
          renderQueue();
        }
      } else if (action === "open-file") {
        const res = await api().open_file(path);
        if (!res?.ok) showToast(res?.error || "Cannot open file", "error");
      } else if (action === "open-folder") {
        const res = await api().open_folder(path);
        if (!res?.ok) showToast(res?.error || "Cannot open folder", "error");
      } else if (action === "send-studio") {
        await openStudioModal(path, id);
      }
    });

    el("history-search").addEventListener("input", renderHistory);
    el("history-platform-filters").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-platform-filter]");
      if (!btn) return;
      state.historyPlatform = btn.dataset.platformFilter || "All";
      renderHistory();
    });
    el("btn-history-open-folder").addEventListener("click", () => api().open_folder(""));
    el("btn-clear-history").addEventListener("click", async () => {
      const btn = el("btn-clear-history");
      if (!state.confirmClearHistory) {
        state.confirmClearHistory = true;
        btn.textContent = "Confirm clear";
        setTimeout(() => {
          state.confirmClearHistory = false;
          btn.textContent = "Clear history";
        }, 3000);
        return;
      }
      state.confirmClearHistory = false;
      btn.textContent = "Clear history";
      const res = await api().clear_history();
      state.history = res?.history || [];
      renderHistory();
      refreshPlaylistHistoryBadges();
    });

    el("history-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-h-action]");
      if (!btn) return;
      const action = btn.dataset.hAction;
      const id = btn.dataset.id;
      const path = btn.dataset.path;

      if (action === "open-file") {
        const res = await api().open_file(path);
        if (!res?.ok) showToast(res?.error || "Cannot open file", "error");
      } else if (action === "open-folder") {
        const res = await api().open_folder(path);
        if (!res?.ok) showToast(res?.error || "Cannot open folder", "error");
      } else if (action === "send-studio") {
        await openStudioModal(path, id);
      } else if (action === "delete") {
        const res = await api().delete_history_item(id);
        state.history = res?.history || [];
        renderHistory();
        refreshPlaylistHistoryBadges();
      } else if (action === "redownload") {
        const item = state.history.find((h) => h.id === id);
        if (!item) return;
        const res = await api().enqueue_download({
          url: item.url,
          title: item.title,
          platform: item.platform,
          thumbnail: item.thumbnail,
          duration_text: item.duration_text,
          format_preset: item.format_preset || getDefaultFormat(),
          cookies_browser: state.settings?.cookies_browser || "none",
          subtitle_mode: "none",
        });
        if (res?.ok) {
          ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
          setActiveTab("grab");
          scrollAndFlashJobCard(res.job.job_id);
          showToast("Re-queued download", "ok");
        }
      }
    });

    el("btn-set-browse-output").addEventListener("click", async () => {
      const res = await api().pick_output_folder();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        showToast("Save folder updated", "ok");
      }
    });

    el("btn-set-browse-studio")?.addEventListener("click", async () => {
      const res = await api().pick_studio_folder();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        showToast("AIPY Video Studio folder updated", "ok");
      }
    });

    el("btn-settings-open-folder")?.addEventListener("click", () => api().open_folder(""));
    el("btn-open-save-dir").addEventListener("click", () => api().open_folder(""));
    el("btn-settings-update-ytdlp").addEventListener("click", (e) => runUpdateYtdlp(e.currentTarget));

    el("btn-recheck-env").addEventListener("click", async () => {
      const env = await api().check_environment();
      renderEnvironment(env);
      showToast("Environment status refreshed", "ok");
    });

    el("btn-install-missing").addEventListener("click", async () => {
      const res = await api().install_missing_packages();
      if (res?.environment) renderEnvironment(res.environment);
      showToast(res?.message || "Done", res?.ok ? "ok" : "error");
    });

    el("set-cookies")?.addEventListener("change", () => {
      const browserVal = el("set-cookies")?.value || "none";
      const fileVal = el("set-cookies-file")?.value || "";
      el("set-cookies-file-group")?.classList.toggle(
        "is-hidden",
        browserVal !== "cookies_file" && !fileVal
      );
    });

    el("btn-set-browse-cookies")?.addEventListener("click", async () => {
      const res = await api().pick_cookies_file();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        showToast("cookies.txt file updated", "ok");
      } else if (res?.error) {
        showToast(res.error, "error");
      }
    });

    el("btn-settings-connect-ig")?.addEventListener("click", () => {
      const force = Boolean(state.instagramSession?.connected);
      startInstagramConnect(null, force);
    });

    el("btn-settings-disconnect-ig")?.addEventListener("click", async () => {
      const res = await api().disconnect_instagram();
      if (res?.ok) {
        renderInstagramSession(res.instagram_session);
        showToast("Instagram session disconnected", "ok");
      }
    });

    el("btn-save-settings").addEventListener("click", async () => {
      const btn = el("btn-save-settings");
      const res = await api().update_settings({
        output_dir: el("set-output-dir").value.trim(),
        default_format: el("set-default-format").value,
        cookies_browser: el("set-cookies").value,
        cookies_file: el("set-cookies-file")?.value.trim() || "",
        max_concurrent: Number(el("set-concurrent").value),
        studio_root: el("set-studio-root").value.trim(),
        clipboard_autodetect: Boolean(el("set-clipboard-autodetect").checked),
      });
      if (res?.ok) {
        renderSettings(res.settings);
        if (res.settings?.clipboard_autodetect === false) {
          hideClipboardBanner({ remember: false });
        }
        flashButtonConfirmed(btn, "Saved");
        showToast("Preferences saved", "ok");
      }
    });

    el("btn-close-studio-modal").addEventListener("click", closeStudioModal);
    el("btn-cancel-studio-modal").addEventListener("click", closeStudioModal);
    el("btn-confirm-studio-send").addEventListener("click", confirmSendToStudio);

    // Close modals when clicking backdrop
    [
      ["bulk-modal", closeBulkModal],
      ["studio-modal", closeStudioModal],
      ["shortcuts-modal", closeShortcutsModal],
    ].forEach(([modalId, closer]) => {
      el(modalId)?.addEventListener("click", (e) => {
        if (e.target === el(modalId)) closer();
      });
    });

    // Global keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!el("shortcuts-modal").classList.contains("is-hidden")) closeShortcutsModal();
        if (!el("bulk-modal").classList.contains("is-hidden")) closeBulkModal();
        if (!el("studio-modal").classList.contains("is-hidden")) closeStudioModal();
        return;
      }

      const mod = e.ctrlKey || e.metaKey;
      const lower = (e.key || "").toLowerCase();

      if (mod && !e.shiftKey && !e.altKey && lower === "l") {
        e.preventDefault();
        setActiveTab("grab");
        const inp = el("url-input");
        inp?.focus();
        inp?.select();
        return;
      }

      if (mod && e.shiftKey && !e.altKey && lower === "v") {
        e.preventDefault();
        pasteAndAnalyzeClipboard();
        return;
      }

      if (mod && !e.shiftKey && !e.altKey && lower === "b") {
        e.preventDefault();
        openBulkModal();
        return;
      }

      if (mod && !e.shiftKey && !e.altKey && (e.key === "1" || e.key === "2" || e.key === "3")) {
        e.preventDefault();
        const tabMap = { 1: "grab", 2: "history", 3: "settings" };
        setActiveTab(tabMap[e.key]);
        return;
      }

      if ((mod && e.key === "/") || (!mod && !e.altKey && e.key === "?" && !isTypingElement(e.target))) {
        e.preventDefault();
        toggleShortcutsModal();
        return;
      }

      if (mod && e.key === "Enter") {
        e.preventDefault();
        if (!el("bulk-modal").classList.contains("is-hidden")) {
          if (!el("btn-bulk-queue-all").disabled) submitBulkQueue();
          return;
        }
        if (!el("studio-modal").classList.contains("is-hidden")) {
          if (!el("btn-confirm-studio-send").disabled) confirmSendToStudio();
          return;
        }
        if (el("panel-grab").classList.contains("is-active")) {
          if (!el("preview-card").classList.contains("is-hidden")) {
            if (!el("btn-download").disabled) {
              enqueueFromPreview(false, { scrollToQueue: true, buttonEl: el("btn-download") });
            }
          } else if (!el("playlist-card").classList.contains("is-hidden")) {
            if (!el("btn-pl-queue").disabled) queueSelectedPlaylistItems();
          } else if (el("url-input").value.trim()) {
            runAnalyze();
          }
        }
      }
    });

    // Window focus & visibility clipboard auto-detect
    let focusClipTimer = null;
    const scheduleClipboardCheck = () => {
      if (focusClipTimer) clearTimeout(focusClipTimer);
      focusClipTimer = setTimeout(() => {
        focusClipTimer = null;
        checkClipboardAutoDetect();
      }, 220);
    };
    window.addEventListener("focus", scheduleClipboardCheck);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        scheduleClipboardCheck();
      }
    });
  }

  async function bootstrap() {
    bindEvents();
    const data = await api().get_bootstrap();
    renderEnvironment(data.environment);
    renderSettings(data.settings);
    renderInstagramSession(data.instagram_session);
    state.history = data.history || [];
    state.queue = [];
    (data.queue || []).forEach((job) => {
      ingestJobSnapshot(job, { prependIfMissing: false });
    });
    renderQueue();
    renderHistory();

    checkClipboardAutoDetect();

    // Periodic lightweight sync fallback in case a background event is missed
    setInterval(async () => {
      const hasActive = state.queue.some(
        (j) => j.status === "queued" || j.status === "downloading" || j.status === "processing"
      );
      if (!hasActive) return;
      try {
        const st = await api().get_state();
        reconcileQueueFromServerList(st.queue || []);
        state.history = st.history || [];
        renderHistory();
      } catch (_) {}
    }, 1500);
  }

  if (window.pywebview && window.pywebview.api) {
    bootstrap();
  } else {
    window.addEventListener("pywebviewready", bootstrap);
  }
})();
