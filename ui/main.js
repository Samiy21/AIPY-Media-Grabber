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
    facebookSession: { connected: false },
    pendingIgRetry: null,
    themeMode: document.documentElement.dataset.themeMode || "system",
    gradientMode: document.documentElement.getAttribute("data-gradient") || "animated",
    reelsPlatform: "facebook",
    reelsProjects: [],
    whisperStatus: null,
    inspectorReelId: null,
    reelsByPlatform: {
      facebook: {
        platform: "facebook",
        projectId: "",
        scanning: false,
        pageName: "",
        targetUrl: "",
        totalViewsText: "0",
        items: [],
        selectedIds: new Set(),
        renderedIds: new Set(),
        sort: "views_desc",
        exportRunning: false,
        exportFilePath: "",
        exportItems: new Map(),
        filterQuery: "",
        minViews: "",
      },
      instagram: {
        platform: "instagram",
        projectId: "",
        scanning: false,
        pageName: "",
        targetUrl: "",
        totalViewsText: "0",
        items: [],
        selectedIds: new Set(),
        renderedIds: new Set(),
        sort: "views_desc",
        exportRunning: false,
        exportFilePath: "",
        exportItems: new Map(),
        filterQuery: "",
        minViews: "",
      },
    },
    fbScan: {
      scanning: false,
      pageName: "",
      targetUrl: "",
      totalViewsText: "0",
      items: [],
      selectedIds: new Set(),
      renderedIds: new Set(),
      sort: "views_desc",
      exportRunning: false,
      exportFilePath: "",
    },
  };

  const ALLOWED_THEMES = ["light", "dark", "system"];
  const ALLOWED_GRADIENT_MODES = ["animated", "static", "off"];
  const systemThemeQuery =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-color-scheme: dark)")
      : null;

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

  const TAB_TITLES = {
    grab: "Downloader",
    history: "History",
    scanner: "Reels Hub",
    settings: "Settings",
  };

  function setActiveTab(tabName) {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("is-active", panel.id === `panel-${tabName}`);
    });
    const titleEl = el("workspace-page-title");
    if (titleEl) {
      titleEl.textContent = TAB_TITLES[tabName] || "Downloader";
    }
    const studioActive = tabName === "scanner" && !el("reels-studio-view")?.classList.contains("is-hidden");
    document.querySelector(".main-area")?.classList.toggle("is-studio-mode", studioActive);
    el("panel-scanner")?.classList.toggle("is-studio-active", studioActive);
  }

  function setSettingsSubTab(subName) {
    const target = String(subName || "appearance").trim();
    document.querySelectorAll(".settings-nav-btn").forEach((btn) => {
      const active = btn.dataset.settingsTab === target;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".settings-subpanel").forEach((pane) => {
      pane.classList.toggle("is-active", pane.id === `settings-pane-${target}`);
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

    const sideDot = el("sidebar-engine-dot");
    const sideText = el("sidebar-engine-text");
    const sidePill = el("sidebar-engine-pill");
    if (sideDot) {
      sideDot.classList.toggle("is-ok", Boolean(env.all_ok));
      sideDot.classList.toggle("is-warn", !env.all_ok);
    }
    if (sideText) {
      sideText.textContent = env.all_ok ? "Ready" : "Check";
    }
    if (sidePill) {
      sidePill.title = `yt-dlp ${ytVer} | FFmpeg ${ffFull}`;
    }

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

  function isAutoDownloadOnPaste() {
    return state.settings?.auto_download_on_paste !== false;
  }

  function syncAutoDownloadToggle(enabled) {
    const val = enabled !== false;
    const topChk = el("chk-auto-download-paste");
    const pill = el("auto-paste-pill");
    const setChk = el("set-auto-download-paste");
    const analyzeBtn = el("btn-analyze");
    if (topChk) topChk.checked = val;
    if (pill) pill.classList.toggle("is-checked", val);
    if (setChk) setChk.checked = val;
    if (analyzeBtn) analyzeBtn.classList.toggle("is-hidden", val);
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
    applyThemeMode(settings.theme || state.themeMode || "system");
    applyGradientMode(settings.gradient_mode || state.gradientMode || "animated");

    if (el("set-output-dir")) el("set-output-dir").value = outDir;
    if (el("set-default-format")) el("set-default-format").value = defaultFmt;
    if (el("set-cookies")) el("set-cookies").value = cookiesBrowser === "cookies_file" ? "none" : cookiesBrowser;
    if (el("set-ig-cookies-file")) el("set-ig-cookies-file").value = settings.ig_cookies_file || "";
    if (el("set-fb-cookies-file")) el("set-fb-cookies-file").value = settings.fb_cookies_file || "";
    if (el("quick-cookies-select")) el("quick-cookies-select").value = cookiesBrowser;
    if (el("btn-browse-cookies-quick")) {
      el("btn-browse-cookies-quick").classList.toggle("is-hidden", cookiesBrowser !== "cookies_file");
    }
    if (el("set-concurrent")) el("set-concurrent").value = String(settings.max_concurrent || 2);
    if (el("set-studio-root")) el("set-studio-root").value = settings.studio_root || "";
    if (el("set-whisper-cpu")) el("set-whisper-cpu").value = settings.whisper_cpu_mode || "balanced";
    if (el("set-whisper-model")) el("set-whisper-model").value = settings.whisper_model || "base";
    if (el("tr-editor-model")) el("tr-editor-model").value = settings.whisper_model || "base";
    if (el("set-keep-whisper-audio")) {
      el("set-keep-whisper-audio").checked = Boolean(settings.keep_whisper_audio);
    }
    if (el("set-clipboard-autodetect")) {
      el("set-clipboard-autodetect").checked = settings.clipboard_autodetect !== false;
    }
    syncAutoDownloadToggle(settings.auto_download_on_paste !== false);

    if (state.activeClipboard && !el("clipboard-banner").classList.contains("is-hidden")) {
      renderClipboardBanner(state.activeClipboard);
    }
  }

  function renderWhisperStatus(ws) {
    state.whisperStatus = ws || null;
    const statusEl = el("whisper-engine-status");
    const cpuPill = el("whisper-cpu-pill");
    const dlBtn = el("btn-download-whisper");
    if (!ws) return;
    const isCached = Boolean(ws.model_cached ?? ws.cached);
    const threads = ws.threads ?? ws.threads_balanced ?? 4;
    if (cpuPill) {
      cpuPill.textContent = `${threads} / ${ws.cpu_count || 4} CPU threads (${ws.cpu_mode || state.settings?.whisper_cpu_mode || "balanced"})`;
    }
    if (statusEl) {
      if (!ws.installed) {
        statusEl.textContent = "faster-whisper is not installed. Click 'Repair packages' above.";
      } else if (isCached) {
        statusEl.textContent = `Model '${ws.model || "base"}' (${ws.size_hint || "145 MB"}) is cached offline & ready.`;
      } else {
        statusEl.textContent = `Model '${ws.model || "base"}' (${ws.size_hint || "145 MB"}) not downloaded yet. Click 'Download Whisper Model' to cache it.`;
      }
    }
    if (dlBtn) {
      dlBtn.textContent = isCached ? `Model Ready (${ws.model || "base"})` : `Download Whisper (${ws.model || "base"})`;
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
    const clearIgBtn = el("btn-set-clear-ig-cookies");

    if (dot) dot.classList.toggle("is-connected", Boolean(data.connected));
    if (badge) {
      if (data.connected) {
        badge.textContent = data.user_id ? `Active (UID ${data.user_id})` : "Connected";
        badge.className = "tag is-done";
      } else {
        badge.textContent = "Not connected";
        badge.className = "tag";
      }
    }
    if (sub) {
      sub.textContent = data.connected
        ? `Instagram cookies active (${data.cookie_count || 0} cookies${data.updated_at ? `, ${data.updated_at}` : ""}). Reels Hub & Instagram links use this automatically.`
        : "Log in once inside the app or select exported Instagram cookies.txt (no password needed).";
    }
    if (btnConnect) btnConnect.textContent = data.connected ? "Reconnect" : "Connect Instagram";
    if (btnDisconnect) btnDisconnect.classList.toggle("is-hidden", !data.connected);
    if (clearIgBtn) clearIgBtn.classList.toggle("is-hidden", !(state.settings?.ig_cookies_file || "").trim());
    const authPill = el("reels-auth-pill");
    if (authPill && state.reelsPlatform === "instagram") {
      authPill.textContent = data.connected ? "IG Session Active" : "IG Not Connected";
      authPill.className = `tag reels-auth-pill ${data.connected ? "is-ok" : "is-warn"}`;
    }
  }

  function renderFacebookSession(session) {
    const data = session || { connected: false };
    state.facebookSession = data;
    const dot = el("fb-status-dot");
    const badge = el("fb-status-badge");
    const sub = el("fb-status-sub");
    const clearBtn = el("btn-set-clear-fb-cookies");
    const hasFile = Boolean((data.cookies_file || "").trim());

    if (dot) dot.classList.toggle("is-connected", Boolean(data.connected));
    if (badge) {
      if (data.connected) {
        badge.textContent = data.user_id ? `Active (UID ${data.user_id})` : "Active";
        badge.className = "tag is-done";
      } else if (hasFile) {
        badge.textContent = `${data.cookie_count || 0} cookies`;
        badge.className = "tag";
      } else {
        badge.textContent = "Not set";
        badge.className = "tag";
      }
    }
    if (sub) {
      sub.textContent = data.connected
        ? `Facebook cookies loaded (${data.cookie_count || 0} cookies${data.updated_at ? `, ${data.updated_at}` : ""}). Page Scanner & Facebook links will use this session automatically.`
        : "Export cookies.txt from a secondary Facebook browser session to scan full Pages without typing a password.";
    }
    if (clearBtn) clearBtn.classList.toggle("is-hidden", !hasFile);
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

  function classifyAspect(ratio) {
    if (!ratio || !Number.isFinite(ratio) || ratio <= 0) return "landscape";
    if (ratio < 0.72) return "portrait";
    if (ratio < 0.92) return "portrait-45";
    if (ratio <= 1.12) return "square";
    if (ratio < 1.5) return "standard-43";
    return "landscape";
  }

  function getAnalysisAspectRatio(data, selectedQualityId = "") {
    if (!data) return null;
    if (selectedQualityId && Array.isArray(data.qualities)) {
      const q = data.qualities.find((item) => item.id === selectedQualityId);
      if (q && q.width && q.height) return Number(q.width) / Number(q.height);
    }
    if (typeof data.aspect_ratio === "number" && data.aspect_ratio > 0) return data.aspect_ratio;
    if (data.width && data.height) return Number(data.width) / Number(data.height);
    return null;
  }

  function applyThumbWrapAspect(wrapEl, aspectRatio) {
    if (!wrapEl) return;
    wrapEl.dataset.aspect = classifyAspect(aspectRatio);
  }

  function attachAspectOnImageLoad(wrapEl, fallbackRatio) {
    if (!wrapEl) return;
    applyThumbWrapAspect(wrapEl, fallbackRatio);
    const img = wrapEl.querySelector("img");
    if (!img || fallbackRatio) return;
    const sync = () => {
      if (img.naturalWidth > 0 && img.naturalHeight > 0) {
        applyThumbWrapAspect(wrapEl, img.naturalWidth / img.naturalHeight);
      }
    };
    if (img.complete) sync();
    else img.addEventListener("load", sync, { once: true });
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
    const knownAr = getAnalysisAspectRatio(data, pickPreferredQualityId(data.qualities || []));
    previewCard.dataset.aspect = classifyAspect(knownAr);
    if (data.thumbnail) {
      thumb.onload = () => {
        if (!getAnalysisAspectRatio(state.analysis, el("quality-select")?.value) && thumb.naturalWidth > 0 && thumb.naturalHeight > 0) {
          previewCard.dataset.aspect = classifyAspect(thumb.naturalWidth / thumb.naturalHeight);
        }
      };
      thumb.src = data.thumbnail;
      thumb.style.display = "block";
    } else {
      thumb.onload = null;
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
      <div class="job-thumb-wrap" data-aspect="${classifyAspect(job.aspect_ratio)}">${thumbHtml}</div>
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
    attachAspectOnImageLoad(card.querySelector(".job-thumb-wrap"), job.aspect_ratio || null);
    patchJobCardElement(card, job, { animateInitialFill: true });
    return card;
  }

  function patchJobCardElement(card, job, { animateInitialFill = false, justCompleted = false } = {}) {
    const isDone = job.status === "done";
    const isErr = job.status === "error";

    // Thumbnail update only if changed
    const thumbKey = job.thumbnail || "";
    const thumbWrap = card.querySelector(".job-thumb-wrap");
    if (card._thumbKey !== thumbKey) {
      card._thumbKey = thumbKey;
      if (thumbWrap) {
        thumbWrap.innerHTML = thumbKey
          ? `<img class="job-thumb" src="${escapeHtml(thumbKey)}" alt="" />`
          : thumbPlaceholderSvg();
        attachAspectOnImageLoad(thumbWrap, job.aspect_ratio || null);
      }
    } else if (thumbWrap && job.aspect_ratio) {
      applyThumbWrapAspect(thumbWrap, job.aspect_ratio);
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

  function formatShortQuality(label, preset) {
    const raw = (label || preset || "").trim();
    const low = raw.toLowerCase();
    if (low.includes("2160") || low.includes("4k")) return "4K";
    if (low.includes("1440") || low.includes("2k")) return "2K";
    if (low.includes("1080")) return "1080p";
    if (low.includes("720")) return "720p";
    if (low.includes("480")) return "480p";
    if (low.includes("360")) return "360p";
    if (low.includes("mp3")) return "Audio MP3";
    if (low.includes("m4a")) return "Audio M4A";
    if (low.includes("wav")) return "Audio WAV";
    if (low.includes("best")) return "Best MP4";
    if (low.includes("sub")) return "Transcript";
    return raw.replace(/\s*MP4$/i, "") || "MP4";
  }

  function formatPrettyDate(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) {
      return String(isoStr).replace("T", " ").slice(0, 10);
    }
    try {
      return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
    } catch (_) {
      return String(isoStr).replace("T", " ").slice(0, 10);
    }
  }

  function closeAllRowMenus() {
    document.querySelectorAll(".row-menu").forEach((m) => m.classList.add("is-hidden"));
    document.querySelectorAll(".has-open-menu").forEach((c) => c.classList.remove("has-open-menu"));
  }

  function isReelsProfileOrPageUrl(rawUrl) {
    try {
      const u = new URL(String(rawUrl || "").trim());
      const host = (u.hostname || "").toLowerCase();
      const segs = (u.pathname || "/").split("/").filter(Boolean);
      if (host.includes("instagram.com") || host.includes("instagr.am")) {
        if (segs.length === 0) return false;
        const first = segs[0].toLowerCase();
        if (["reel", "p", "tv", "share", "stories", "explore", "accounts"].includes(first)) {
          return false;
        }
        return segs.length === 1 || (segs.length >= 2 && segs[1].toLowerCase() === "reels");
      }
      if (host.includes("facebook.com")) {
        if (segs.length === 0) return false;
        const lowerPath = u.pathname.toLowerCase();
        if (
          lowerPath.includes("/reel/") ||
          lowerPath.includes("/watch") ||
          lowerPath.includes("/videos/") ||
          lowerPath.includes("/share/") ||
          u.searchParams.has("v")
        ) {
          return false;
        }
        return segs.some((s) => s.toLowerCase() === "reels");
      }
    } catch (_) {}
    return false;
  }

  function openUrlInReelsHub(targetUrl) {
    const plat = String(targetUrl || "").toLowerCase().includes("instagram.com") ? "instagram" : "facebook";
    setActiveTab("scanner");
    const segBtn = document.querySelector(`#reels-platform-segmented .reels-plat-btn[data-platform="${plat}"]`);
    segBtn?.click();
    const inp = el("fb-page-url-input");
    if (inp) {
      inp.value = targetUrl;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
    }
    el("btn-fb-scan")?.click();
  }

  function renderHistoryPlatformFilters() {
    const container = el("history-platform-filters");
    if (!container) return;

    const platforms = ["All", "YouTube", "Instagram", "TikTok", "Facebook"];
    container.innerHTML = platforms
      .map((p) => {
        const active = state.historyPlatform === p ? "is-active" : "";
        return `
        <button class="filter-pill ${active}" type="button" data-platform-filter="${escapeHtml(p)}" role="tab" aria-selected="${state.historyPlatform === p}">
          <span>${escapeHtml(p)}</span>
        </button>`;
      })
      .join("");
  }

  function renderHistory() {
    renderHistoryPlatformFilters();
    const query = (el("history-search")?.value || "").trim().toLowerCase();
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

    const totalCount = state.history.length;
    if (el("history-count")) el("history-count").textContent = String(totalCount);
    if (el("history-panel-count")) el("history-panel-count").textContent = String(totalCount);
    if (el("sidebar-history-summary")) {
      el("sidebar-history-summary").textContent = `${totalCount} ${totalCount === 1 ? "item" : "items"}`;
    }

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
        if (emptySub) emptySub.textContent = "Finished videos, audio tracks, and transcripts appear here";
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

        const hasTranscript = Boolean(item.subtitle_path);
        const transcriptBadge = hasTranscript
          ? `<span class="tag is-history">Transcript</span>`
          : "";
        const studioBadge = item.sent_to_studio
          ? `<span class="tag is-studio">Studio: ${escapeHtml(item.sent_to_studio.project_name)}</span>`
          : "";
        const missingFile = item.file_exists === false;
        const missingBadge = missingFile
          ? `<span class="tag is-missing" title="File was moved or deleted from disk">File moved</span>`
          : "";

        const qualityLabel = formatShortQuality(item.format_label, item.format_preset);
        const sizeLabel = item.size_text && item.size_text !== "--" ? item.size_text : "";
        const dateLabel = formatPrettyDate(item.completed_at);
        const metaParts = [qualityLabel, sizeLabel, dateLabel].filter(Boolean);

        return `
        <div class="surface history-card">
          <div class="job-thumb-wrap" data-aspect="${classifyAspect(item.aspect_ratio)}">${thumbHtml}</div>
          <div class="history-card-body">
            <div class="history-title-line">
              <div class="job-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</div>
              ${transcriptBadge}
              ${studioBadge}
              ${missingBadge}
            </div>
            <div class="history-meta-row">
              <span class="history-platform-chip">${escapeHtml(item.platform || "Web")}</span>
              <span class="history-inline-meta tabular">${escapeHtml(metaParts.join("  •  "))}</span>
            </div>
          </div>
          <div class="job-actions">
            <button class="btn btn-secondary btn-sm" data-h-action="open-file" data-path="${escapeHtml(item.file_path)}" type="button" ${missingFile ? 'disabled title="File was moved or deleted — use ... > Re-queue"' : ""}>Open</button>
            <button class="btn btn-secondary btn-sm" data-h-action="open-folder" data-path="${escapeHtml(item.file_path)}" type="button">Open folder</button>
            <div class="row-menu-wrap">
              <button class="btn btn-secondary btn-sm btn-icon-only" data-h-action="toggle-menu" type="button" title="More options" aria-label="More options">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                  <circle cx="5" cy="12" r="1.6" />
                  <circle cx="12" cy="12" r="1.6" />
                  <circle cx="19" cy="12" r="1.6" />
                </svg>
              </button>
              <div class="row-menu is-hidden">
                <button class="row-menu-item" data-h-action="send-studio" data-path="${escapeHtml(item.file_path)}" data-id="${escapeHtml(item.id)}" type="button">Send to Studio</button>
                <button class="row-menu-item" data-h-action="copy-url" data-id="${escapeHtml(item.id)}" type="button">Copy link</button>
                <button class="row-menu-item" data-h-action="redownload" data-id="${escapeHtml(item.id)}" type="button">Re-queue</button>
                <button class="row-menu-item is-danger" data-h-action="delete" data-id="${escapeHtml(item.id)}" type="button">Delete</button>
              </div>
            </div>
          </div>
        </div>`;
      })
      .join("");

    list.querySelectorAll(".job-thumb-wrap").forEach((wrap, idx) => {
      const item = items[idx];
      attachAspectOnImageLoad(wrap, item?.aspect_ratio || null);
    });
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

  async function runAnalyze(options = {}) {
    const shouldAutoDownload = Boolean(
      options && typeof options === "object" && "autoDownload" in options && options.autoDownload
    );
    const url = el("url-input").value.trim();
    if (!url) {
      showAnalyzerError("Paste a video or playlist URL first");
      return;
    }
    const btn = el("btn-analyze");
    const cookies = getDefaultCookies();
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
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

      if (shouldAutoDownload) {
        if (res.is_playlist) {
          showToast("Playlist preview ready — select videos to download", "info");
        } else {
          await new Promise((resolve) => setTimeout(resolve, 160));
          if (state.analysis && state.analysis.url === res.url && !el("btn-download").disabled) {
            await enqueueFromPreview(false, { scrollToQueue: true, buttonEl: el("btn-download") });
          }
        }
      }
    } catch (err) {
      setSkeletonVisible(false);
      showAnalyzerError(String(err));
    } finally {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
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
        aspect_ratio: getAnalysisAspectRatio(data, el("quality-select").value),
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
    const rawVal = (el("url-input")?.value || "").trim();
    const hasVal = Boolean(rawVal);
    el("btn-clear-url")?.classList.toggle("is-hidden", !hasVal);
    el("btn-paste-url")?.classList.toggle("is-hidden", hasVal);
    const detected = hasVal ? detectPlatformLabel(rawVal) : "";
    document.querySelectorAll("#url-platform-indicators .plat-ind").forEach((node) => {
      node.classList.toggle("is-active", Boolean(detected) && node.dataset.plat === detected);
    });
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
      const isProfileLink = isReelsProfileOrPageUrl(urls[0]);
      badge.textContent = `${detectPlatformLabel(urls[0])} ${isProfileLink ? "profile" : "clipboard"}`;
      urlText.textContent = urls[0];
      urlText.title = urls[0];
      if (isProfileLink) {
        actionsEl.innerHTML = `
          <button class="btn btn-primary btn-sm" id="btn-clip-reels-hub" type="button">Scan in Reels Hub</button>
          <button class="btn btn-ghost btn-sm" id="btn-clip-dismiss" type="button">Dismiss</button>
        `;
        el("btn-clip-reels-hub").addEventListener("click", () => {
          const targetUrl = urls[0];
          hideClipboardBanner({ remember: true });
          openUrlInReelsHub(targetUrl);
        });
      } else {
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
      }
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
      runAnalyze({ autoDownload: isAutoDownloadOnPaste() });
    });
  }

  function isTypingElement(target) {
    if (!target) return false;
    if (target.isContentEditable) return true;
    const tag = (target.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  }

  function normalizeThemeMode(mode) {
    const val = String(mode || "").trim().toLowerCase();
    return ALLOWED_THEMES.includes(val) ? val : "system";
  }

  function normalizeGradientMode(mode) {
    const val = String(mode || "").trim().toLowerCase();
    return ALLOWED_GRADIENT_MODES.includes(val) ? val : "animated";
  }

  function resolveEffectiveTheme(mode) {
    const normalized = normalizeThemeMode(mode);
    if (normalized === "dark") return "dark";
    if (normalized === "light") return "light";
    return systemThemeQuery && systemThemeQuery.matches ? "dark" : "light";
  }

  function syncSegmentedRadioUi(containerId, attrName, value) {
    const container = el(containerId);
    if (!container) return;
    container.querySelectorAll(`[${attrName}]`).forEach((btn) => {
      const active = btn.getAttribute(attrName) === value;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-checked", String(active));
      btn.setAttribute("tabindex", active ? "0" : "-1");
    });
  }

  async function persistQuickSetting(key, value) {
    if (state.settings) {
      state.settings[key] = value;
    }
    try {
      const bridge = api();
      if (bridge && typeof bridge.save_setting === "function") {
        const res = await bridge.save_setting(key, value);
        if (res?.settings) state.settings = res.settings;
      } else if (bridge && typeof bridge.update_settings === "function") {
        const res = await bridge.update_settings({ [key]: value });
        if (res?.settings) state.settings = res.settings;
      }
    } catch (_) {}
  }

  function applyThemeMode(mode) {
    const normalized = normalizeThemeMode(mode);
    const effective = resolveEffectiveTheme(normalized);
    state.themeMode = normalized;
    document.documentElement.setAttribute("data-theme", effective);
    document.documentElement.dataset.themeMode = normalized;
    document.documentElement.style.colorScheme = effective;
    try {
      if (window.localStorage) {
        window.localStorage.setItem("aipy_theme", normalized);
      }
    } catch (_) {}
    syncSegmentedRadioUi("theme-segmented", "data-theme-option", normalized);
  }

  function applyGradientMode(mode) {
    const normalized = normalizeGradientMode(mode);
    state.gradientMode = normalized;
    document.documentElement.setAttribute("data-gradient", normalized);
    try {
      if (window.localStorage) {
        window.localStorage.setItem("aipy_gradient_mode", normalized);
      }
    } catch (_) {}
    syncSegmentedRadioUi("gradient-segmented", "data-gradient-option", normalized);
  }

  async function setThemeMode(mode, { persist = true } = {}) {
    const normalized = normalizeThemeMode(mode);
    applyThemeMode(normalized);
    if (persist) {
      await persistQuickSetting("theme", normalized);
    }
  }

  async function setGradientMode(mode, { persist = true } = {}) {
    const normalized = normalizeGradientMode(mode);
    applyGradientMode(normalized);
    if (persist) {
      await persistQuickSetting("gradient_mode", normalized);
    }
  }

  function bindSegmentedRadioGroup(containerId, attrName, getCurrent, onSelect) {
    const segmented = el(containerId);
    if (!segmented) return;

    segmented.addEventListener("click", (e) => {
      const btn = e.target.closest(`[${attrName}]`);
      if (!btn) return;
      onSelect(btn.getAttribute(attrName));
    });

    segmented.addEventListener("keydown", (e) => {
      const buttons = Array.from(segmented.querySelectorAll(`[${attrName}]`));
      if (buttons.length === 0) return;
      const curVal = getCurrent();
      const currentIdx = Math.max(
        0,
        buttons.findIndex((b) => b === document.activeElement || b.getAttribute(attrName) === curVal)
      );
      let nextIdx = -1;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") {
        nextIdx = (currentIdx + 1) % buttons.length;
      } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
        nextIdx = (currentIdx - 1 + buttons.length) % buttons.length;
      } else if (e.key === "Home") {
        nextIdx = 0;
      } else if (e.key === "End") {
        nextIdx = buttons.length - 1;
      } else if (e.key === "Enter" || e.key === " ") {
        const focusedBtn = document.activeElement?.closest?.(`[${attrName}]`);
        if (focusedBtn) {
          e.preventDefault();
          onSelect(focusedBtn.getAttribute(attrName));
        }
        return;
      } else {
        return;
      }
      e.preventDefault();
      const targetBtn = buttons[nextIdx];
      targetBtn.focus();
      onSelect(targetBtn.getAttribute(attrName));
    });
  }

  function bindThemeControls() {
    applyThemeMode(state.themeMode);
    applyGradientMode(state.gradientMode);

    if (systemThemeQuery) {
      const handleSystemChange = () => {
        if (state.themeMode === "system") {
          applyThemeMode("system");
        }
      };
      if (typeof systemThemeQuery.addEventListener === "function") {
        systemThemeQuery.addEventListener("change", handleSystemChange);
      } else if (typeof systemThemeQuery.addListener === "function") {
        systemThemeQuery.addListener(handleSystemChange);
      }
    }

    bindSegmentedRadioGroup(
      "theme-segmented",
      "data-theme-option",
      () => state.themeMode,
      (val) => setThemeMode(val, { persist: true })
    );
    bindSegmentedRadioGroup(
      "gradient-segmented",
      "data-gradient-option",
      () => state.gradientMode,
      (val) => setGradientMode(val, { persist: true })
    );
  }

  function bindEvents() {
    bindThemeControls();
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
    });

    setupDragAndDrop(el("analyzer-dropzone"));

    el("btn-analyze").addEventListener("click", () => runAnalyze());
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
        return;
      }
      if (urls.length === 1) {
        e.preventDefault();
        hideClipboardBanner({ remember: true });
        if (isReelsProfileOrPageUrl(urls[0])) {
          openUrlInReelsHub(urls[0]);
          return;
        }
        el("url-input").value = urls[0];
        syncUrlClearButton();
        showAnalyzerError("");
        if (isAutoDownloadOnPaste()) {
          runAnalyze({ autoDownload: true });
        }
      }
    });

    el("chk-auto-download-paste")?.addEventListener("change", async (e) => {
      const enabled = Boolean(e.target.checked);
      syncAutoDownloadToggle(enabled);
      if (state.settings) {
        state.settings.auto_download_on_paste = enabled;
      }
      try {
        const res = await api().update_settings({ auto_download_on_paste: enabled });
        if (res?.settings) renderSettings(res.settings);
      } catch (_) {}
      showToast(
        enabled ? "Auto preview & download on paste ON" : "Auto preview & download on paste OFF",
        enabled ? "ok" : "info"
      );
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
        const singleUrl = urls[0] || text.trim();
        el("url-input").value = singleUrl;
        syncUrlClearButton();
        showAnalyzerError("");
        hideClipboardBanner({ remember: true });
        flashButtonConfirmed(btn, "Pasted", 900);
        el("url-input").focus();
        if (urls.length === 1 && isAutoDownloadOnPaste()) {
          runAnalyze({ autoDownload: true });
        }
      } else {
        showToast("Clipboard is empty or blocked; press Ctrl+V inside the link box", "error");
      }
    });

    el("btn-bulk-open").addEventListener("click", () => openBulkModal());
    el("btn-close-bulk-modal").addEventListener("click", closeBulkModal);
    el("btn-cancel-bulk-modal").addEventListener("click", closeBulkModal);
    el("bulk-urls-input").addEventListener("input", updateBulkCount);
    el("btn-bulk-queue-all").addEventListener("click", submitBulkQueue);

    el("btn-shortcuts-open")?.addEventListener("click", toggleShortcutsModal);
    el("btn-close-shortcuts-modal")?.addEventListener("click", closeShortcutsModal);
    el("btn-done-shortcuts-modal")?.addEventListener("click", closeShortcutsModal);

    document.querySelectorAll(".settings-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        setSettingsSubTab(btn.dataset.settingsTab || "appearance");
      });
    });

    const settingsSubnav = document.querySelector(".settings-subnav");
    settingsSubnav?.addEventListener("keydown", (e) => {
      const btns = Array.from(settingsSubnav.querySelectorAll(".settings-nav-btn"));
      if (btns.length === 0) return;
      const curIdx = Math.max(0, btns.indexOf(document.activeElement));
      let nextIdx = -1;
      if (e.key === "ArrowDown" || e.key === "ArrowRight") nextIdx = (curIdx + 1) % btns.length;
      else if (e.key === "ArrowUp" || e.key === "ArrowLeft") nextIdx = (curIdx - 1 + btns.length) % btns.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = btns.length - 1;
      else return;
      e.preventDefault();
      btns[nextIdx].focus();
      setSettingsSubTab(btns[nextIdx].dataset.settingsTab || "appearance");
    });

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
    el("btn-download")?.addEventListener("click", () =>
      enqueueFromPreview(false, { scrollToQueue: true, buttonEl: el("btn-download") })
    );
    el("btn-add-queue")?.addEventListener("click", () =>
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
    el("btn-history-menu")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = el("history-top-menu");
      if (!menu) return;
      const wasHidden = menu.classList.contains("is-hidden");
      closeAllRowMenus();
      if (wasHidden) {
        menu.classList.remove("is-hidden");
        menu.closest(".history-top-bar")?.classList.add("has-open-menu");
      }
    });

    el("btn-history-open-folder")?.addEventListener("click", () => {
      closeAllRowMenus();
      api().open_folder("");
    });

    el("btn-clear-history")?.addEventListener("click", async () => {
      const btn = el("btn-clear-history");
      if (!state.confirmClearHistory) {
        state.confirmClearHistory = true;
        btn.textContent = "Confirm clear";
        setTimeout(() => {
          state.confirmClearHistory = false;
          if (btn) btn.textContent = "Clear history";
        }, 3000);
        return;
      }
      state.confirmClearHistory = false;
      btn.textContent = "Clear history";
      closeAllRowMenus();
      const res = await api().clear_history();
      state.history = res?.history || [];
      renderHistory();
      refreshPlaylistHistoryBadges();
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".row-menu-wrap")) {
        closeAllRowMenus();
      }
    });

    el("history-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-h-action]");
      if (!btn) return;
      const action = btn.dataset.hAction;
      const id = btn.dataset.id;
      const path = btn.dataset.path;

      if (action === "toggle-menu") {
        e.stopPropagation();
        const menu = btn.closest(".row-menu-wrap")?.querySelector(".row-menu");
        if (!menu) return;
        const wasHidden = menu.classList.contains("is-hidden");
        closeAllRowMenus();
        if (wasHidden) {
          menu.classList.remove("is-hidden");
          btn.closest(".history-card, .job-card")?.classList.add("has-open-menu");
        }
        return;
      }

      closeAllRowMenus();

      if (action === "open-file") {
        const res = await api().open_file(path);
        if (!res?.ok) showToast(res?.error || "Cannot open file", "error");
      } else if (action === "open-folder") {
        const res = await api().open_folder(path);
        if (!res?.ok) showToast(res?.error || "Cannot open folder", "error");
      } else if (action === "send-studio") {
        await openStudioModal(path, id);
      } else if (action === "copy-url") {
        const item = state.history.find((h) => h.id === id);
        if (item?.url && navigator.clipboard?.writeText) {
          await navigator.clipboard.writeText(item.url);
          showToast("Source link copied", "ok");
        }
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
          aspect_ratio: item.aspect_ratio || null,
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
    el("btn-open-save-dir")?.addEventListener("click", () => api().open_folder(""));
    el("btn-settings-update-ytdlp").addEventListener("click", (e) => runUpdateYtdlp(e.currentTarget));

    let pendingAppUpdate = null;

    const applyUpdateCheckResult = (res, { showUpToDateToast = false } = {}) => {
      const statusEl = el("app-update-status");
      const installBtn = el("btn-install-app-update");
      const banner = el("app-update-banner");
      const bannerText = el("update-banner-text");
      const bannerNow = el("btn-banner-update-now");

      if (res?.current_version && el("app-version-pill")) {
        el("app-version-pill").textContent = `v${res.current_version}`;
      }

      if (res?.ok && res.update_available && res.download_url) {
        pendingAppUpdate = res;
        const msg = `New version v${res.latest_version} is available!`;
        if (statusEl) statusEl.textContent = msg;
        if (installBtn) {
          installBtn.classList.remove("is-hidden");
          installBtn.textContent = `Update to v${res.latest_version}`;
          installBtn.disabled = false;
        }
        if (bannerText) bannerText.textContent = msg;
        if (bannerNow) {
          bannerNow.disabled = false;
          bannerNow.textContent = "Update Now";
        }
        banner?.classList.remove("is-hidden");
      } else {
        pendingAppUpdate = null;
        const msg = res?.message || res?.error || "You are running the latest version.";
        if (statusEl) statusEl.textContent = msg;
        installBtn?.classList.add("is-hidden");
        banner?.classList.add("is-hidden");
        if (showUpToDateToast) {
          showToast(msg, res?.ok ? "ok" : "error");
        }
      }
    };

    const runAppUpdateCheck = async ({ silent = false } = {}) => {
      if (!api()?.check_app_update) return;
      const btn = el("btn-check-app-update");
      if (btn && !silent) {
        btn.disabled = true;
        btn.textContent = "Checking...";
      }
      try {
        const res = await api().check_app_update();
        applyUpdateCheckResult(res, { showUpToDateToast: !silent });
      } catch (_) {
        if (!silent) showToast("Could not check for updates", "error");
      } finally {
        if (btn && !silent) {
          btn.disabled = false;
          btn.textContent = "Check for updates";
        }
      }
    };

    const triggerInstallAppUpdate = async () => {
      if (!pendingAppUpdate?.download_url || !api()?.start_app_update) return;
      const installBtn = el("btn-install-app-update");
      const bannerNow = el("btn-banner-update-now");
      if (installBtn) {
        installBtn.disabled = true;
        installBtn.textContent = "Downloading...";
      }
      if (bannerNow) {
        bannerNow.disabled = true;
        bannerNow.textContent = "Downloading...";
      }
      const res = await api().start_app_update(
        pendingAppUpdate.download_url,
        pendingAppUpdate.sha256_url || ""
      );
      if (!res?.ok) {
        showToast(res?.error || "Could not start update", "error");
        if (installBtn) {
          installBtn.disabled = false;
          installBtn.textContent = "Update Now";
        }
        if (bannerNow) {
          bannerNow.disabled = false;
          bannerNow.textContent = "Update Now";
        }
      }
    };

    window.__onAppUpdateProgress = (payload) => {
      if (!payload) return;
      const msg = payload.message || payload.error || "Updating...";
      if (el("app-update-status")) el("app-update-status").textContent = msg;
      if (el("update-banner-text")) el("update-banner-text").textContent = msg;
      if (payload.stage === "error") {
        showToast(msg, "error");
        if (el("btn-install-app-update")) {
          el("btn-install-app-update").disabled = false;
          el("btn-install-app-update").textContent = "Retry Update";
        }
        if (el("btn-banner-update-now")) {
          el("btn-banner-update-now").disabled = false;
          el("btn-banner-update-now").textContent = "Retry Update";
        }
      }
    };

    el("btn-check-app-update")?.addEventListener("click", () => runAppUpdateCheck({ silent: false }));
    el("btn-install-app-update")?.addEventListener("click", triggerInstallAppUpdate);
    el("btn-banner-update-now")?.addEventListener("click", triggerInstallAppUpdate);
    el("btn-banner-update-later")?.addEventListener("click", () => {
      el("app-update-banner")?.classList.add("is-hidden");
    });

    // Expose silent checker for bootstrap
    window.__checkAppUpdateSilent = () => runAppUpdateCheck({ silent: true });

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

    el("btn-download-whisper")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const modelName = el("set-whisper-model")?.value || state.settings?.whisper_model || "base";
      btn.disabled = true;
      const prev = btn.textContent;
      btn.textContent = `Downloading ${modelName}...`;
      try {
        const res = await api().download_whisper_model(modelName);
        if (res?.status) renderWhisperStatus(res.status);
        showToast(res?.ok ? `Whisper '${modelName}' model ready` : (res?.error || "Whisper download failed"), res?.ok ? "ok" : "error");
      } finally {
        btn.disabled = false;
        btn.textContent = prev;
      }
    });

    el("set-cookies")?.addEventListener("change", () => {
      const browserVal = el("set-cookies")?.value || "none";
      const fileVal = el("set-cookies-file")?.value || "";
      el("set-cookies-file-group")?.classList.toggle(
        "is-hidden",
        browserVal !== "cookies_file" && !fileVal
      );
    });

    el("btn-set-browse-ig-cookies")?.addEventListener("click", async () => {
      const res = await api().pick_ig_cookies_file();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        renderInstagramSession(res.instagram_session);
        showToast("Instagram cookies.txt loaded", "ok");
      } else if (res?.error) {
        showToast(res.error, "error");
      }
    });

    el("btn-set-clear-ig-cookies")?.addEventListener("click", async () => {
      const res = await api().clear_ig_cookies_file();
      if (res?.ok) {
        renderSettings(res.settings);
        renderInstagramSession(res.instagram_session);
        showToast("Instagram cookies cleared", "info");
      }
    });

    el("btn-set-browse-fb-cookies")?.addEventListener("click", async () => {
      const res = await api().pick_fb_cookies_file();
      if (res?.ok && res.settings) {
        renderSettings(res.settings);
        renderFacebookSession(res.facebook_session);
        showToast("Facebook cookies.txt updated", "ok");
      } else if (res?.error) {
        showToast(res.error, "error");
      }
    });

    el("btn-set-clear-fb-cookies")?.addEventListener("click", async () => {
      const res = await api().clear_fb_cookies_file();
      if (res?.ok) {
        renderSettings(res.settings);
        renderFacebookSession(res.facebook_session);
        showToast("Facebook cookies cleared", "info");
      }
    });

    /* --- Reels Hub (Facebook & Instagram Isolated) + Saved Pages + Transcript Studio --- */
    const activeReels = () => {
      const plat = state.reelsPlatform === "instagram" ? "instagram" : "facebook";
      return state.reelsByPlatform[plat];
    };

    const parseCompactViewsJs = (raw) => {
      const text = String(raw || "").trim().replace(/,/g, "");
      if (!text) return 0;
      const m = text.match(/^([\d.]+)\s*([KMB])?$/i);
      if (!m) return 0;
      const base = Number(m[1]);
      if (!Number.isFinite(base) || base <= 0) return 0;
      const suffix = (m[2] || "").toUpperCase();
      const mult = suffix === "B" ? 1e9 : suffix === "M" ? 1e6 : suffix === "K" ? 1e3 : 1;
      return Math.round(base * mult);
    };

    const getSelectedScanFields = () => {
      const fields = [];
      document.querySelectorAll(".js-scan-field").forEach((chk) => {
        if (chk.checked) fields.push(chk.value);
      });
      return fields;
    };

    const updateScanFieldsBadge = () => {
      const count = getSelectedScanFields().length;
      if (el("scan-fields-count")) el("scan-fields-count").textContent = String(count);
    };

    const updateReelsAuthPill = () => {
      const pill = el("reels-auth-pill");
      if (!pill) return;
      const plat = state.reelsPlatform;
      if (plat === "instagram") {
        const ok = Boolean(state.instagramSession?.connected);
        pill.textContent = ok ? "IG Session Active" : "IG Not Connected";
        pill.className = `tag reels-auth-pill ${ok ? "is-ok" : "is-warn"}`;
      } else {
        const ok = Boolean(state.facebookSession?.connected);
        pill.textContent = ok ? "FB Cookies Active" : "FB Public / No Cookies";
        pill.className = `tag reels-auth-pill ${ok ? "is-ok" : ""}`;
      }
    };

    const normPlat = (p) => (String(p || "").trim().toLowerCase() === "instagram" ? "instagram" : "facebook");

    const formatCompactViewsJs = (n) => {
      const num = Number(n || 0);
      if (!Number.isFinite(num) || num <= 0) return "0";
      if (num >= 1e9) return `${(num / 1e9).toFixed(1).replace(/\.0$/, "")}B`;
      if (num >= 1e6) return `${(num / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
      if (num >= 1e3) return `${(num / 1e3).toFixed(1).replace(/\.0$/, "")}K`;
      return String(Math.round(num));
    };

    const renderSavedProjectsDropdown = () => {
      const sel = el("saved-project-select");
      const delBtn = el("btn-delete-saved-project");
      if (!sel) return;
      const curPlat = state.reelsPlatform === "instagram" ? "instagram" : "facebook";
      const projects = (state.reelsProjects || []).filter((p) => normPlat(p.platform) === curPlat);
      const curId = activeReels().projectId || "";
      if (projects.length === 0) {
        sel.innerHTML = `<option value="">No saved ${curPlat === "instagram" ? "Instagram" : "Facebook"} pages yet</option>`;
        if (delBtn) delBtn.classList.add("is-hidden");
        return;
      }
      const opts = [`<option value="">Select saved page...</option>`];
      projects.forEach((p) => {
        const tag = normPlat(p.platform) === "instagram" ? "IG" : "FB";
        const cnt = p.count ?? p.reel_count ?? 0;
        const label = `[${tag}] ${p.page_name || "Page"} (${cnt})`;
        opts.push(
          `<option value="${escapeHtml(p.project_id)}" ${p.project_id === curId ? "selected" : ""}>${escapeHtml(label)}</option>`
        );
      });
      sel.innerHTML = opts.join("");
      if (delBtn) delBtn.classList.toggle("is-hidden", !curId);
    };

    const getSortedFilteredFbReels = () => {
      const rs = activeReels();
      const query = (el("fb-filter-input")?.value || "").trim().toLowerCase();
      const minViews = parseCompactViewsJs(el("fb-min-views-input")?.value || "");
      const sortMode = el("fb-sort-select")?.value || rs.sort || "views_desc";
      rs.filterQuery = query;
      rs.minViews = el("fb-min-views-input")?.value || "";
      rs.sort = sortMode;

      const base = (rs.items || []).filter((it) => {
        if (minViews > 0 && Number(it.views || 0) < minViews) return false;
        if (!query) return true;
        return (
          (it.title || "").toLowerCase().includes(query) ||
          (it.caption || "").toLowerCase().includes(query) ||
          String(it.id || "").includes(query)
        );
      });
      if (sortMode === "views_desc") {
        return [...base].sort((a, b) => (b.views || 0) - (a.views || 0) || (a.order || 0) - (b.order || 0));
      }
      if (sortMode === "views_asc") {
        return [...base].sort((a, b) => (a.views || 0) - (b.views || 0) || (a.order || 0) - (b.order || 0));
      }
      return [...base].sort((a, b) => (a.order || 0) - (b.order || 0));
    };

    const syncFbSelectionSummary = () => {
      const rs = activeReels();
      const selCount = rs.selectedIds.size;
      const labelEl = el("fb-selected-label");
      if (labelEl) labelEl.textContent = `${selCount} selected`;
      const toggleBtn = el("btn-fb-toggle-select-all");
      if (toggleBtn) {
        toggleBtn.textContent = selCount > 0 ? "Unselect All" : "Select All";
      }
      ["btn-fb-batch-download", "btn-fb-export-txt", "btn-fb-export-csv", "btn-fb-export-md"].forEach((id) => {
        const b = el(id);
        if (b) b.disabled = selCount === 0 || rs.exportRunning;
      });
    };

    const syncFbScanBarState = () => {
      const rs = activeReels();
      const scanning = Boolean(rs.scanning);
      el("btn-fb-scan")?.classList.toggle("is-hidden", scanning);
      el("btn-fb-stop")?.classList.toggle("is-hidden", !scanning);
      const urlVal = (el("fb-page-url-input")?.value || "").trim();
      el("btn-fb-clear-url")?.classList.toggle("is-hidden", !urlVal);
      el("btn-fb-paste-url")?.classList.toggle("is-hidden", Boolean(urlVal));
      const loadBar = el("reels-load-more-bar");
      if (loadBar) {
        const showLoadMore = !scanning && (rs.items || []).length > 0 && Boolean(rs.targetUrl || urlVal);
        loadBar.classList.toggle("is-hidden", !showLoadMore);
        if (el("reels-load-more-info")) {
          el("reels-load-more-info").textContent = `Showing ${(rs.items || []).length} reels in page order`;
        }
      }
    };

    const resolveThumbUrl = (rawUrl) => {
      const u = String(rawUrl || "").trim();
      if (!u) return "";
      if (
        window.location.protocol.startsWith("http") &&
        (u.includes("cdninstagram.com") || u.includes("fbcdn.net"))
      ) {
        const tok = typeof window.__AIPY_THUMB_TOKEN__ === "string" ? window.__AIPY_THUMB_TOKEN__ : "";
        return `/thumb-proxy?url=${encodeURIComponent(u)}&token=${encodeURIComponent(tok)}`;
      }
      return u;
    };

    const computeMedianViewsJs = (items) => {
      const vals = (items || [])
        .map((it) => Number(it.views || 0))
        .filter((v) => v > 0)
        .sort((a, b) => a - b);
      if (vals.length === 0) return 0;
      const mid = Math.floor(vals.length / 2);
      return vals.length % 2 === 1 ? vals[mid] : (vals[mid - 1] + vals[mid]) / 2;
    };

    const formatOutlierMultJs = (views, medianViews) => {
      const v = Number(views || 0);
      if (medianViews <= 0 || v <= 0) return { mult: 0, label: "" };
      const mult = v / medianViews;
      const label = mult >= 10 ? `${Math.round(mult)}x` : `${mult.toFixed(1)}x`;
      return { mult, label };
    };

    const renderFbReelsGrid = ({ resetAnimation = false } = {}) => {
      const rs = activeReels();
      state.fbScan = rs; // keep alias updated
      const grid = el("fb-reels-grid");
      const empty = el("fb-empty-state");
      const toolbar = el("fb-results-toolbar");
      const navBadge = el("fb-scan-nav-count");
      if (!grid) return;

      const activeCount = (rs.items || []).length;
      if (navBadge) {
        navBadge.textContent = String(activeCount);
        navBadge.classList.toggle("is-hidden", activeCount === 0);
      }

      const totalCount = (rs.items || []).length;
      if (el("fb-page-heading")) {
        el("fb-page-heading").textContent =
          rs.pageName || (state.reelsPlatform === "instagram" ? "Instagram Reels" : "Facebook Reels");
      }
      if (el("fb-total-count-pill")) {
        el("fb-total-count-pill").textContent = `${totalCount} ${totalCount === 1 ? "reel" : "reels"}`;
      }
      const medianViews = computeMedianViewsJs(rs.items);
      if (el("fb-total-views-pill")) {
        const medTxt = medianViews > 0 && totalCount >= 3 ? ` • ${formatCompactViewsJs(Math.round(medianViews))} median` : "";
        el("fb-total-views-pill").textContent = `${rs.totalViewsText || "0"} total views${medTxt}`;
      }

      const list = getSortedFilteredFbReels();
      const showGrid = list.length > 0 || rs.scanning;
      if (empty) empty.classList.toggle("is-hidden", showGrid);
      if (toolbar) toolbar.classList.toggle("is-hidden", totalCount === 0);

      if (resetAnimation) {
        rs.renderedIds.clear();
      }

      const showRank = rs.sort === "views_desc";
      const cardsHtml = list
        .map((item, idx) => {
          const isNew = !rs.renderedIds.has(item.id);
          rs.renderedIds.add(item.id);
          const selected = rs.selectedIds.has(item.id);
          const delayMs = isNew ? Math.min(idx, 12) * 24 : 0;
          const animStyle = isNew ? `style="animation-delay:${delayMs}ms"` : 'style="animation:none"';
          const thumbSrc = resolveThumbUrl(item.thumbnail);
          const thumbHtml = thumbSrc
            ? `<img class="reel-thumb" src="${escapeHtml(thumbSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
            : `<div class="reel-thumb-fallback">${thumbPlaceholderSvg()}</div>`;
          const hasTranscript = Boolean((item.transcript || "").trim());
          const badgeHtml = hasTranscript
            ? `<div class="fb-reel-badges-row"><span class="fb-reel-mini-badge is-transcript">Transcript</span></div>`
            : "";
          const outlier = totalCount >= 3 ? formatOutlierMultJs(item.views, medianViews) : { mult: 0, label: "" };
          const outlierHtml =
            outlier.mult >= 1.8
              ? `<span class="reel-outlier-badge ${outlier.mult >= 4 ? "is-mega" : ""}" title="${escapeHtml(outlier.label)} above page median views">${escapeHtml(outlier.label)}</span>`
              : "";

          const expInfo = rs.exportItems?.get(item.id);
          const expActive = rs.exportRunning && rs.exportActiveId === item.id;
          const expStatus = expActive ? "running" : expInfo?.status || "";
          const expCardCls =
            expStatus === "running"
              ? "is-export-active"
              : expStatus === "queued" && rs.exportRunning
              ? "is-export-queued"
              : expStatus === "done"
              ? "is-export-done"
              : expStatus === "error"
              ? "is-export-error"
              : "";
          const laserHtml =
            expStatus === "running"
              ? `<div class="reel-laser-glow" data-laser="1"></div><div class="reel-laser-beam" data-laser="1"></div>`
              : "";
          const expPillHtml =
            expStatus === "running"
              ? `<span class="reel-export-pill is-live" data-export-pill="1">Live AI</span>`
              : expStatus === "done"
              ? `<span class="reel-export-pill is-done" data-export-pill="1">✓ Done</span>`
              : expStatus === "error"
              ? `<span class="reel-export-pill is-error" data-export-pill="1">Failed</span>`
              : expStatus === "queued" && rs.exportRunning
              ? `<span class="reel-export-pill is-queued" data-export-pill="1">Queued</span>`
              : "";

          return `
            <article class="reel-card fb-reel-card ${selected ? "is-selected" : ""} ${expCardCls}" data-reel-id="${escapeHtml(item.id)}" ${animStyle} title="${escapeHtml(item.caption || item.title)}">
              ${thumbHtml}
              ${laserHtml}
              <div class="reel-top-overlay">
                <div class="reel-top-left">
                  <input type="checkbox" class="reel-select-box" data-reel-check="${escapeHtml(item.id)}" ${selected ? "checked" : ""} aria-label="Select reel ${escapeHtml(item.title)}" />
                  ${showRank ? `<span class="reel-rank-badge ${idx < 3 ? "is-top" : ""}">#${idx + 1}</span>` : ""}
                  ${outlierHtml}
                </div>
                <div class="reel-quick-actions" style="${expPillHtml ? "opacity:1" : ""}">
                  ${expPillHtml}
                  <button class="reel-icon-btn" type="button" data-reel-action="download" data-reel-id="${escapeHtml(item.id)}" title="Download video">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                      <polyline points="7 10 12 15 17 10" />
                      <line x1="12" y1="15" x2="12" y2="3" />
                    </svg>
                  </button>
                </div>
              </div>
              <div class="reel-bottom-overlay">
                <div class="reel-views-row">
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                  <span>${escapeHtml(item.views_text || "0")}</span>
                </div>
                <div class="reel-title-line">${escapeHtml(item.caption || item.title || "")}</div>
                ${badgeHtml}
              </div>
            </article>
          `;
        })
        .join("");

      let skeletonsHtml = "";
      if (rs.scanning) {
        const skelCount = list.length === 0 ? 8 : 3;
        for (let s = 0; s < skelCount; s += 1) {
          skeletonsHtml += `<div class="reel-skeleton-card skeleton-block" aria-hidden="true"></div>`;
        }
      }

      grid.classList.toggle("show-checkboxes", Boolean(el("fb-show-checkboxes")?.checked));
      grid.innerHTML = cardsHtml + skeletonsHtml;
      grid.querySelectorAll("img.reel-thumb").forEach((img) => {
        img.addEventListener("error", () => {
          const fallback = document.createElement("div");
          fallback.className = "reel-thumb-fallback";
          fallback.innerHTML = thumbPlaceholderSvg();
          img.replaceWith(fallback);
        });
      });
      syncFbSelectionSummary();
      syncFbScanBarState();
    };

    const showFbError = (msg, showCookieShortcut = false) => {
      const box = el("fb-scan-error");
      const txt = el("fb-scan-error-text");
      const btn = el("btn-fb-goto-cookies");
      if (!box || !txt) return;
      if (!msg) {
        box.classList.add("is-hidden");
        txt.textContent = "";
        btn?.classList.add("is-hidden");
        return;
      }
      txt.textContent = msg;
      if (btn) {
        btn.textContent = state.reelsPlatform === "instagram" ? "Connect Instagram" : "Set FB cookies.txt";
        btn.classList.toggle("is-hidden", !showCookieShortcut);
      }
      box.classList.remove("is-hidden");
    };

    const updateFbStatusStrip = ({ visible = true, pulsing = false, done = false, msg = "", meta = "", showCancel = false, openPath = "" }) => {
      const strip = el("fb-status-strip");
      const dot = el("fb-status-dot");
      const msgEl = el("fb-status-msg");
      const metaEl = el("fb-status-meta");
      const cancelBtn = el("btn-fb-cancel-export");
      const openBtn = el("btn-fb-open-export");
      if (!strip) return;
      strip.classList.toggle("is-hidden", !visible);
      if (dot) {
        dot.classList.toggle("is-pulsing", pulsing);
        dot.classList.toggle("is-done", done);
      }
      if (msgEl) msgEl.textContent = msg;
      if (metaEl) metaEl.textContent = meta;
      if (cancelBtn) cancelBtn.classList.toggle("is-hidden", !showCancel);
      activeReels().exportFilePath = openPath || "";
      if (openBtn) openBtn.classList.toggle("is-hidden", !openPath);
    };

    let spotlightTypeTimer = null;

    const syncGridCardsExportOverlay = (scrollActive = false) => {
      const rs = activeReels();
      const grid = el("fb-reels-grid");
      if (!grid) return;
      grid.querySelectorAll("article.fb-reel-card[data-reel-id]").forEach((card) => {
        const rid = card.getAttribute("data-reel-id") || "";
        const info = rs.exportItems?.get(rid);
        const isActive = rs.exportRunning && rs.exportActiveId === rid;
        const st = isActive ? "running" : info?.status || "";

        card.classList.toggle("is-export-active", st === "running");
        card.classList.toggle("is-export-queued", st === "queued" && Boolean(rs.exportRunning));
        card.classList.toggle("is-export-done", st === "done");
        card.classList.toggle("is-export-error", st === "error");

        const existingLaser = card.querySelectorAll("[data-laser]");
        if (st === "running" && existingLaser.length === 0) {
          const glow = document.createElement("div");
          glow.className = "reel-laser-glow";
          glow.setAttribute("data-laser", "1");
          const beam = document.createElement("div");
          beam.className = "reel-laser-beam";
          beam.setAttribute("data-laser", "1");
          card.insertBefore(beam, card.firstChild);
          card.insertBefore(glow, card.firstChild);
        } else if (st !== "running" && existingLaser.length > 0) {
          existingLaser.forEach((n) => n.remove());
        }

        const actionsWrap = card.querySelector(".reel-quick-actions");
        if (actionsWrap) {
          let pill = actionsWrap.querySelector("[data-export-pill]");
          let wantCls = "";
          let wantTxt = "";
          if (st === "running") {
            wantCls = "reel-export-pill is-live";
            wantTxt = "Live AI";
          } else if (st === "done") {
            wantCls = "reel-export-pill is-done";
            wantTxt = "✓ Done";
          } else if (st === "error") {
            wantCls = "reel-export-pill is-error";
            wantTxt = "Failed";
          } else if (st === "queued" && rs.exportRunning) {
            wantCls = "reel-export-pill is-queued";
            wantTxt = "Queued";
          }
          if (wantTxt) {
            if (!pill) {
              pill = document.createElement("span");
              pill.setAttribute("data-export-pill", "1");
              actionsWrap.insertBefore(pill, actionsWrap.firstChild);
            }
            if (pill.className !== wantCls || pill.textContent !== wantTxt) {
              pill.className = wantCls;
              pill.textContent = wantTxt;
            }
            actionsWrap.style.opacity = "1";
          } else if (pill) {
            pill.remove();
            actionsWrap.style.opacity = "";
          }
        }

        if (scrollActive && st === "running") {
          try {
            card.scrollIntoView({ block: "nearest", behavior: "smooth" });
          } catch (_) {}
        }
      });
    };

    const startSpotlightTypewriter = (rs) => {
      if (spotlightTypeTimer) return;
      spotlightTypeTimer = setInterval(() => {
        const curRs = activeReels();
        const box = document.getElementById("spotlight-tw-box");
        if (!box) return;
        const target = String(curRs.exportTargetText || "");
        let shown = String(curRs.exportShownText || "");
        if (!target.startsWith(shown)) {
          shown = "";
        }
        if (shown.length < target.length) {
          const step = Math.max(2, Math.ceil((target.length - shown.length) / 10));
          shown = target.slice(0, shown.length + step);
          curRs.exportShownText = shown;
        }
        const cursor = curRs.exportRunning ? " ▍" : "";
        box.textContent = (shown || curRs.exportPhaseMsg || "Preparing Whisper AI audio pipeline...") + cursor;
        if (!curRs.exportRunning && shown.length >= target.length) {
          clearInterval(spotlightTypeTimer);
          spotlightTypeTimer = null;
        }
      }, 34);
    };

    const renderExportDrawer = () => {
      const rs = activeReels();
      const drawer = el("reels-export-drawer");
      const itemsWrap = el("reels-export-items");
      if (!drawer || !itemsWrap) return;
      const total = rs.exportItems.size;
      if (total === 0) {
        drawer.classList.add("is-hidden");
        return;
      }
      drawer.classList.remove("is-hidden");

      let doneCount = 0;
      rs.exportItems.forEach((info) => {
        if (info.status === "done" || info.status === "error") doneCount += 1;
      });

      if (el("reels-export-summary")) {
        el("reels-export-summary").textContent = `${doneCount} / ${total}`;
      }
      const cancelBtn = el("btn-drawer-cancel");
      if (cancelBtn) cancelBtn.classList.toggle("is-hidden", !rs.exportRunning);
      const openBtn = el("btn-drawer-open-file");
      if (openBtn) {
        openBtn.classList.toggle("is-hidden", Boolean(rs.exportRunning) || !rs.exportFilePath);
        openBtn.textContent =
          rs.exportMode === "csv" ? "Open .csv" : rs.exportMode === "txt" ? "Open Folder" : "Open Ranked .md";
      }

      if (!rs.exportRunning && rs.exportSummaryMsg) {
        if (el("reels-export-title")) el("reels-export-title").textContent = "Export Complete";
        if (el("reels-spotlight-phase")) el("reels-spotlight-phase").textContent = "";
        if (el("reels-spotlight-eta")) el("reels-spotlight-eta").textContent = "100%";
        const fname = (rs.exportFilePath || "").split(/[\\/]/).pop() || "Transcripts ready";
        itemsWrap.innerHTML = `
          <div class="spotlight-done-banner">
            <div class="spotlight-done-left">
              <span class="spotlight-done-icon">✓</span>
              <div class="spotlight-done-copy">
                <div class="spotlight-done-title">${escapeHtml(rs.exportSummaryMsg)}</div>
                <div class="spotlight-done-sub">${escapeHtml(fname)}</div>
              </div>
            </div>
          </div>
        `;
        return;
      }

      if (el("reels-export-title")) el("reels-export-title").textContent = "Live Whisper Transcription";
      if (el("reels-spotlight-phase")) {
        el("reels-spotlight-phase").textContent = rs.exportPhaseMsg ? `• ${rs.exportPhaseMsg}` : "";
      }

      const activeId = rs.exportActiveId || Array.from(rs.exportItems.keys())[Math.min(doneCount, total - 1)];
      const activeInfo = rs.exportItems.get(activeId) || { title: "Preparing reel..." };
      const sortedList = getSortedFilteredFbReels();
      const rankIdx = sortedList.findIndex((it) => it.id === activeId);
      const fullItem = (rs.items || []).find((it) => it.id === activeId);
      const rankLabel = `#${rankIdx >= 0 ? rankIdx + 1 : Math.min(total, doneCount + 1)}`;
      const thumbSrc = resolveThumbUrl(fullItem?.thumbnail || "");

      const inFlightFrac = rs.exportRunning ? Math.min(0.85, ((rs.exportSegCount || 0) * 0.14) + 0.12) : 0;
      const pct = Math.min(99, Math.max(2, Math.round(((doneCount + inFlightFrac) / Math.max(1, total)) * 100)));

      let etaStr = "";
      if (rs.exportStartedAt && total > doneCount) {
        const elapsedSec = Math.max(1, (Date.now() - rs.exportStartedAt) / 1000);
        const avgPerReel = doneCount > 0 ? elapsedSec / doneCount : 6.5;
        const remSec = Math.max(2, Math.round((total - doneCount - inFlightFrac) * avgPerReel));
        etaStr = remSec >= 60 ? `~${Math.floor(remSec / 60)}m ${remSec % 60}s left` : `~${remSec}s left`;
      }
      if (el("reels-spotlight-eta")) el("reels-spotlight-eta").textContent = etaStr;

      // Update in-place if Spotlight DOM already exists so equalizer & typewriter never flicker!
      let stageRow = itemsWrap.querySelector(".spotlight-stage-row");
      if (!stageRow) {
        itemsWrap.innerHTML = `
          <div class="spotlight-stage-row">
            <div class="spotlight-thumb-card">
              <img class="spotlight-thumb-img is-hidden" id="spotlight-thumb-img" alt="" referrerpolicy="no-referrer" />
              <span class="spotlight-thumb-rank" id="spotlight-rank-pill">#1</span>
              <div class="spotlight-eq-bars" aria-hidden="true">
                <span class="spotlight-eq-bar" style="animation-delay:0ms"></span>
                <span class="spotlight-eq-bar" style="animation-delay:130ms"></span>
                <span class="spotlight-eq-bar" style="animation-delay:260ms"></span>
                <span class="spotlight-eq-bar" style="animation-delay:90ms"></span>
                <span class="spotlight-eq-bar" style="animation-delay:210ms"></span>
              </div>
            </div>
            <div class="spotlight-main-col">
              <div class="spotlight-title-row">
                <span class="spotlight-reel-title" id="spotlight-reel-title"></span>
                <span class="spotlight-pct-label tabular" id="spotlight-pct-label">0%</span>
              </div>
              <div class="spotlight-prog-track">
                <div class="spotlight-prog-fill" id="spotlight-prog-fill" style="width:2%"></div>
              </div>
              <div class="spotlight-typewriter" id="spotlight-tw-box"></div>
            </div>
          </div>
        `;
      }

      const imgEl = document.getElementById("spotlight-thumb-img");
      if (imgEl) {
        if (thumbSrc) {
          if (imgEl.getAttribute("src") !== thumbSrc) imgEl.setAttribute("src", thumbSrc);
          imgEl.classList.remove("is-hidden");
        } else {
          imgEl.classList.add("is-hidden");
        }
      }
      const rankEl = document.getElementById("spotlight-rank-pill");
      if (rankEl) rankEl.textContent = rankLabel;
      const titleEl = document.getElementById("spotlight-reel-title");
      if (titleEl) {
        titleEl.textContent = `Transcribing ${Math.min(total, doneCount + 1)} / ${total} — ${activeInfo.title || activeId}`;
      }
      const pctEl = document.getElementById("spotlight-pct-label");
      if (pctEl) pctEl.textContent = `${pct}%`;
      const fillEl = document.getElementById("spotlight-prog-fill");
      if (fillEl) fillEl.style.width = `${pct}%`;

      startSpotlightTypewriter(rs);
    };

    const switchReelsPlatform = (platform, { preserveUrl = false } = {}) => {
      const next = platform === "instagram" ? "instagram" : "facebook";
      state.reelsPlatform = next;
      document.querySelectorAll("#reels-platform-segmented .reels-plat-btn").forEach((btn) => {
        const active = btn.dataset.platform === next;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
      });
      const urlIcon = el("reels-url-icon");
      if (urlIcon) {
        urlIcon.innerHTML =
          next === "instagram"
            ? '<rect x="2" y="2" width="20" height="20" rx="5" ry="5"></rect><path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z"></path><line x1="17.5" y1="6.5" x2="17.51" y2="6.5"></line>'
            : '<path d="M18 2h-3a5 5 0 0 0-5 5v3H7v4h3v8h4v-8h3l1-4h-4V7a1 1 0 0 1 1-1h3z"></path>';
      }
      const urlInput = el("fb-page-url-input");
      if (urlInput) {
        urlInput.placeholder =
          next === "instagram"
            ? "Paste Instagram Profile URL (e.g. instagram.com/username/reels)"
            : "Paste Facebook Page URL (e.g. facebook.com/pagename/reels)";
        if (!preserveUrl) {
          urlInput.value = activeReels().targetUrl || "";
        }
      }
      if (el("reels-empty-title")) {
        el("reels-empty-title").textContent =
          next === "instagram" ? "Scan an Instagram Profile for Reels" : "Scan a Facebook Page for Reels";
      }
      const rs = activeReels();
      if (el("fb-filter-input")) el("fb-filter-input").value = rs.filterQuery || "";
      if (el("fb-min-views-input")) el("fb-min-views-input").value = rs.minViews || "";
      if (el("fb-sort-select")) el("fb-sort-select").value = rs.sort || "views_desc";

      showFbError("");
      updateReelsAuthPill();
      renderSavedProjectsDropdown();
      renderExportDrawer();
      renderFbReelsGrid({ resetAnimation: true });
    };

    const applyLoadedProject = (proj) => {
      if (!proj) return;
      const plat = normPlat(proj.platform);
      const rs = state.reelsByPlatform[plat];
      rs.projectId = proj.project_id || "";
      rs.pageName = proj.page_name || "";
      rs.targetUrl = proj.target_url || "";
      rs.totalViewsText = proj.total_views_text || formatCompactViewsJs(proj.total_views || 0);
      rs.items = proj.items || [];
      rs.selectedIds.clear();
      rs.renderedIds.clear();
      switchReelsPlatform(plat, { preserveUrl: false });
      updateFbStatusStrip({
        visible: rs.items.length > 0,
        pulsing: false,
        done: true,
        msg: `Loaded ${rs.items.length} Reels from ${rs.pageName || "Saved Page"}`,
        meta: `${rs.totalViewsText || "0"} total views`,
      });
    };

    window.__onFbScanProgress = (payload) => {
      if (!payload) return;
      const plat = payload.platform === "instagram" ? "instagram" : "facebook";
      const rs = state.reelsByPlatform[plat];
      rs.pageName = payload.page_name || rs.pageName;
      rs.targetUrl = payload.target_url || rs.targetUrl;
      rs.totalViewsText = payload.total_views_text || "0";
      rs.items = payload.items || [];
      if (state.reelsPlatform === plat) {
        updateFbStatusStrip({
          visible: true,
          pulsing: Boolean(payload.scanning),
          done: !payload.scanning,
          msg: payload.status || "Scanning...",
          meta: `${payload.count || 0} reels • ${payload.total_views_text || "0"} views`,
        });
        renderFbReelsGrid({ resetAnimation: false });
      }
    };

    window.__onFbScanDone = (res) => {
      const plat = String(res?.platform || state.reelsPlatform).trim().toLowerCase() === "instagram" ? "instagram" : "facebook";
      const rs = state.reelsByPlatform[plat];
      rs.scanning = false;
      if (state.reelsPlatform === plat) syncFbScanBarState();
      if (!res || !res.ok) {
        if (state.reelsPlatform === plat) {
          updateFbStatusStrip({ visible: false });
          showFbError(res?.error || "Scan failed.", Boolean(res?.login_required));
          renderFbReelsGrid({ resetAnimation: false });
        }
        return;
      }
      if (res.project_id) rs.projectId = res.project_id;
      if (Array.isArray(res.projects)) {
        state.reelsProjects = res.projects;
      }
      rs.pageName = res.page_name || rs.pageName;
      rs.targetUrl = res.target_url || rs.targetUrl;
      rs.totalViewsText = res.total_views_text || "0";
      rs.items = res.items || [];
      if (state.reelsPlatform === plat) {
        showFbError("");
        renderSavedProjectsDropdown();
        updateFbStatusStrip({
          visible: true,
          pulsing: false,
          done: true,
          msg: res.stopped
            ? `Scan stopped (${res.count || 0} reels loaded)`
            : `Found ${res.count || 0} Reels on ${res.page_name || "Page"}`,
          meta: `${res.total_views_text || "0"} total views`,
        });
        renderFbReelsGrid({ resetAnimation: false });
      }
      showToast(`Scanned ${res.count || 0} ${plat === "instagram" ? "Instagram" : "Facebook"} Reels`, "ok");
    };

    window.__onReelEnriched = (payload) => {
      if (!payload) return;
      const rid = payload.reel_id || payload.item?.id;
      const patch = payload.patch || payload.item;
      if (!rid || !patch) return;
      ["facebook", "instagram"].forEach((plat) => {
        const rs = state.reelsByPlatform[plat];
        if (payload.project_id && rs.projectId && rs.projectId !== payload.project_id) return;
        const item = (rs.items || []).find((i) => i.id === rid);
        if (item) {
          Object.assign(item, patch);
          if (state.reelsPlatform === plat) {
            renderFbReelsGrid({ resetAnimation: false });
          }
          if (state.inspectorReelId === item.id && !el("reels-studio-view")?.classList.contains("is-hidden")) {
            populateInspectorModal(item);
          }
        }
      });
    };

    window.__onReelRateLimited = (payload) => {
      const msg =
        payload?.message ||
        "Account Safety Shield paused metadata fetching (rate-limit detected). Wait a few minutes.";
      showToast(msg, "error");
    };

    window.__onFbExportProgress = (payload) => {
      if (!payload) return;
      const rs = activeReels();
      let switchedReel = false;
      if (payload.reel_id) {
        if (payload.item_status === "running" && rs.exportActiveId !== payload.reel_id) {
          rs.exportActiveId = payload.reel_id;
          rs.exportLiveLines = [];
          rs.exportTargetText = "";
          rs.exportShownText = "";
          rs.exportSegCount = 0;
          switchedReel = true;
        }
        const existing = rs.exportItems.get(payload.reel_id) || { title: payload.reel_id };
        rs.exportItems.set(payload.reel_id, {
          title: payload.title || existing.title,
          status: payload.item_status || "running",
          source: payload.source || "",
          error: payload.error || "",
        });
      }
      if (payload.phase_msg) {
        rs.exportPhaseMsg = payload.phase_msg;
      }
      if (payload.live_line) {
        if (!Array.isArray(rs.exportLiveLines)) rs.exportLiveLines = [];
        const lastLine = rs.exportLiveLines[rs.exportLiveLines.length - 1];
        if (lastLine !== payload.live_line) {
          rs.exportLiveLines.push(payload.live_line);
          if (rs.exportLiveLines.length > 2) {
            rs.exportLiveLines = rs.exportLiveLines.slice(-2);
          }
          rs.exportSegCount = (rs.exportSegCount || 0) + 1;
          rs.exportTargetText = rs.exportLiveLines.join("\n");
        }
      }
      renderExportDrawer();
      syncGridCardsExportOverlay(switchedReel);
    };

    window.__onFbExportDone = (res) => {
      const rs = activeReels();
      rs.exportRunning = false;
      rs.exportActiveId = "";
      syncFbSelectionSummary();
      if (!res || !res.ok) {
        rs.exportSummaryMsg = "";
        renderExportDrawer();
        syncGridCardsExportOverlay(false);
        showToast(res?.error || "Transcript export failed", "error");
        return;
      }
      if (Array.isArray(res.items) && res.items.length > 0) {
        const byId = new Map(res.items.map((it) => [String(it.id), it]));
        rs.items.forEach((it) => {
          const upd = byId.get(String(it.id));
          if (!upd) return;
          if (upd.title && upd.title !== it.title) it.title = upd.title;
          if (upd.caption && !it.caption) it.caption = upd.caption;
          if (upd.posted_at && !it.posted_at) it.posted_at = upd.posted_at;
          if (upd.transcript) {
            it.transcript = upd.transcript;
            it.transcript_source = upd.transcript_source || it.transcript_source;
          }
        });
      }
      const openTarget = res.file_path || res.output_dir || "";
      rs.exportFilePath = openTarget;
      const summary =
        res.mode === "txt"
          ? `Saved ${res.saved_count || 0} transcript files`
          : res.mode === "csv"
          ? `Saved CSV report (${res.exported_count || 0} reels)`
          : `Ranked Markdown Export Complete (${res.transcribed_count || 0}/${res.exported_count || 0} transcribed)`;
      rs.exportSummaryMsg = res.cancelled ? `${summary} (Stopped early)` : summary;
      if (el("reels-drawer-dot")) {
        el("reels-drawer-dot").classList.remove("is-pulsing");
        el("reels-drawer-dot").classList.add("is-done");
      }
      renderExportDrawer();
      renderFbReelsGrid({ resetAnimation: false });
      showToast(summary, "ok");
    };

    const runFbPageScan = async ({ appendCount = 0 } = {}) => {
      const pageUrl = (el("fb-page-url-input")?.value || "").trim();
      if (!pageUrl) {
        showFbError("Paste a Facebook Page or Instagram Profile URL first.");
        return;
      }
      // Auto-detect platform from URL
      const lower = pageUrl.toLowerCase();
      if (lower.includes("instagram.com") && state.reelsPlatform !== "instagram") {
        switchReelsPlatform("instagram", { preserveUrl: true });
      } else if ((lower.includes("facebook.com") || lower.includes("fb.watch")) && state.reelsPlatform !== "facebook") {
        switchReelsPlatform("facebook", { preserveUrl: true });
      }

      const rs = activeReels();
      showFbError("");
      rs.scanning = true;
      rs.targetUrl = pageUrl;
      if (!appendCount) {
        rs.items = [];
        rs.selectedIds.clear();
        rs.renderedIds.clear();
        rs.pageName = "";
        rs.totalViewsText = "0";
        rs.projectId = "";
      }
      syncFbScanBarState();
      updateFbStatusStrip({
        visible: true,
        pulsing: true,
        done: false,
        msg: appendCount
          ? `Loading +${appendCount} more ${state.reelsPlatform === "instagram" ? "Instagram" : "Facebook"} Reels...`
          : `Starting ${state.reelsPlatform === "instagram" ? "Instagram" : "Facebook"} Reels scanner...`,
        meta: `${rs.items.length} reels`,
      });
      renderFbReelsGrid({ resetAnimation: !appendCount });

      const baseLimit = Number(el("fb-scan-limit")?.value || 50);
      const limit = appendCount ? rs.items.length + appendCount : baseLimit;
      const fields = getSelectedScanFields();
      const appendProjectId = appendCount ? rs.projectId : "";

      const res = api().start_reels_scan
        ? await api().start_reels_scan(state.reelsPlatform, pageUrl, limit, fields, appendProjectId)
        : await api().start_fb_scan(pageUrl, limit);

      if (!res || !res.ok) {
        rs.scanning = false;
        syncFbScanBarState();
        updateFbStatusStrip({ visible: false });
        showFbError(res?.error || "Could not start scan.");
        renderFbReelsGrid({ resetAnimation: !appendCount });
      }
    };

    // Full-Tab Reel Studio, Video Switcher & Voice-Synced Transcript Helpers
    let studioStreamReqSeq = 0;
    let studioActiveCueIdx = -1;
    let studioTrMode = "sync";

    const formatCueTime = (sec) => {
      const s = Math.max(0, Math.floor(Number(sec || 0)));
      const mins = Math.floor(s / 60);
      const rem = s % 60;
      return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
    };

    const setStudioTranscriptMode = (mode) => {
      const colsEl = document.querySelector(".studio-columns");
      if (mode === "details") {
        colsEl?.classList.add("is-showing-details");
        el("btn-tr-mode-sync")?.classList.remove("active");
        el("btn-tr-mode-edit")?.classList.remove("active");
        el("btn-tr-mode-details")?.classList.add("active");
        return;
      }
      colsEl?.classList.remove("is-showing-details");
      studioTrMode = mode === "edit" ? "edit" : "sync";
      el("btn-tr-mode-sync")?.classList.toggle("active", studioTrMode === "sync");
      el("btn-tr-mode-edit")?.classList.toggle("active", studioTrMode === "edit");
      el("btn-tr-mode-details")?.classList.remove("active");
      el("btn-tr-mode-sync")?.setAttribute("aria-selected", studioTrMode === "sync" ? "true" : "false");
      el("btn-tr-mode-edit")?.setAttribute("aria-selected", studioTrMode === "edit" ? "true" : "false");
      el("tr-sync-pane")?.classList.toggle("is-hidden", studioTrMode !== "sync");
      el("tr-edit-pane")?.classList.toggle("is-hidden", studioTrMode !== "edit");
    };

    const updateTranscriptStats = () => {
      const txt = el("tr-editor-textarea")?.value || "";
      const trimmed = txt.trim();
      const words = trimmed ? trimmed.split(/\s+/).length : 0;
      if (el("tr-editor-stats")) {
        el("tr-editor-stats").textContent = `${words} words • ${txt.length} chars`;
      }
      const empty = words === 0;
      if (el("btn-tr-copy")) el("btn-tr-copy").disabled = empty;
      if (el("btn-tr-export-txt")) el("btn-tr-export-txt").disabled = empty;
      if (el("btn-tr-export-srt")) el("btn-tr-export-srt").disabled = empty;
    };

    const renderStudioSyncCues = (item) => {
      const listEl = el("tr-sync-list");
      if (!listEl || !item) return;
      studioActiveCueIdx = -1;
      const segs = Array.isArray(item.transcript_segments) ? item.transcript_segments : [];
      if (segs.length > 0) {
        listEl.innerHTML = segs
          .map((seg, idx) => {
            const start = Number(seg.start || 0);
            const end = Number(seg.end || start + 2);
            return `
              <button class="tr-sync-line" type="button" data-cue-idx="${idx}" data-cue-start="${start}" data-cue-end="${end}">
                <span class="tr-sync-time tabular">${formatCueTime(start)}</span>
                <span class="tr-sync-text">${escapeHtml((seg.text || "").trim())}</span>
              </button>
            `;
          })
          .join("");
        return;
      }
      const txt = (item.transcript || "").trim();
      if (txt) {
        const lines = txt.split(/\n+/).filter(Boolean);
        listEl.innerHTML =
          `<div class="tr-sync-hint">Saved without timestamps — click "Generate with Whisper" for live voice sync, or switch to Edit Text.</div>` +
          lines
            .map(
              (line) => `
              <div class="tr-sync-line">
                <span class="tr-sync-time tabular">—</span>
                <span class="tr-sync-text">${escapeHtml(line)}</span>
              </div>
            `
            )
            .join("");
        return;
      }
      listEl.innerHTML = `<div class="tr-sync-hint">No transcript yet. Click "Generate with Whisper" above to create a voice-synced transcript.</div>`;
    };

    const updateStudioSyncHighlight = (currentTimeSec) => {
      const listEl = el("tr-sync-list");
      if (!listEl) return;
      const cues = listEl.querySelectorAll(".tr-sync-line[data-cue-start]");
      if (!cues.length) return;
      let matchIdx = -1;
      cues.forEach((btn, idx) => {
        const s = Number(btn.dataset.cueStart || 0);
        const e = Number(btn.dataset.cueEnd || s + 2);
        if (currentTimeSec >= s && currentTimeSec <= e + 0.15) {
          matchIdx = idx;
        }
      });
      if (matchIdx === -1) {
        cues.forEach((btn, idx) => {
          const s = Number(btn.dataset.cueStart || 0);
          if (currentTimeSec >= s) matchIdx = idx;
        });
      }
      if (matchIdx !== studioActiveCueIdx) {
        studioActiveCueIdx = matchIdx;
        cues.forEach((btn, idx) => {
          const active = idx === matchIdx;
          btn.classList.toggle("is-active", active);
          if (active && studioTrMode === "sync") {
            btn.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        });
      }
    };

    const renderStudioSwitcher = () => {
      const wrap = el("studio-switcher-list");
      if (!wrap) return;
      const all = getSortedFilteredFbReels();
      const q = (el("studio-switcher-search")?.value || "").trim().toLowerCase();
      const filtered = q
        ? all.filter(
            (it) =>
              (it.title || "").toLowerCase().includes(q) ||
              (it.caption || "").toLowerCase().includes(q) ||
              String(it.id || "").includes(q)
          )
        : all;

      if (el("studio-switcher-count")) {
        el("studio-switcher-count").textContent = String(all.length);
      }

      const activeIdx = all.findIndex((i) => i.id === state.inspectorReelId);
      if (el("studio-position-pill")) {
        el("studio-position-pill").textContent =
          activeIdx >= 0 ? `${activeIdx + 1} / ${all.length}` : `${all.length}`;
      }
      if (el("btn-studio-prev")) el("btn-studio-prev").disabled = activeIdx <= 0;
      if (el("btn-studio-next")) el("btn-studio-next").disabled = activeIdx < 0 || activeIdx >= all.length - 1;

      wrap.innerHTML = filtered
        .map((item) => {
          const active = item.id === state.inspectorReelId;
          const rankIdx = all.findIndex((a) => a.id === item.id);
          const thumbSrc = resolveThumbUrl(item.thumbnail);
          const thumb = thumbSrc
            ? `<img class="studio-sw-thumb" src="${escapeHtml(thumbSrc)}" alt="" loading="lazy" referrerpolicy="no-referrer" />`
            : `<div class="studio-sw-thumb"></div>`;
          const hasTr = Boolean((item.transcript || "").trim());
          return `
            <button class="studio-switcher-item ${active ? "is-active" : ""}" type="button" data-studio-reel-id="${escapeHtml(item.id)}">
              ${thumb}
              <div class="studio-sw-meta">
                <div class="studio-sw-title">#${rankIdx + 1} ${escapeHtml(item.caption || item.title || `Reel #${item.id}`)}</div>
                <div class="studio-sw-sub tabular">
                  <span>${escapeHtml(item.views_text || "0")}</span>
                  ${hasTr ? `<span class="studio-sw-tr">• Transcript</span>` : ""}
                </div>
              </div>
            </button>
          `;
        })
        .join("");
    };

    const loadStudioVideoStream = async (item, { autoplay = false } = {}) => {
      const video = el("studio-video-player");
      const poster = el("inspector-thumb");
      const overlay = el("studio-video-overlay");
      const statusTxt = el("studio-video-status");
      const playBtn = el("btn-studio-play-toggle");
      if (!video || !item) return;

      const reqId = ++studioStreamReqSeq;
      if (overlay) overlay.classList.remove("is-hidden");
      if (statusTxt) statusTxt.textContent = "Loading video stream...";
      if (playBtn) playBtn.textContent = "Loading...";

      try {
        const res = await api().get_reel_stream_url(item.url);
        if (reqId !== studioStreamReqSeq) return;
        if (!res?.ok || !res.stream_url) {
          if (statusTxt) statusTxt.textContent = res?.error || "Could not load video stream.";
          if (playBtn) {
            playBtn.classList.remove("is-hidden");
            playBtn.textContent = "Retry Play";
          }
          return;
        }
        video.src = res.stream_url;
        video.playbackRate = state.studioPlaybackRate || 1;
        video.classList.remove("is-hidden");
        poster?.classList.add("is-hidden");
        overlay?.classList.add("is-hidden");
        if (playBtn) playBtn.classList.add("is-hidden");
        if (autoplay) {
          video.play().catch(() => {});
        }
      } catch (_) {
        if (reqId !== studioStreamReqSeq) return;
        if (statusTxt) statusTxt.textContent = "Stream load failed.";
        if (playBtn) playBtn.textContent = "Retry Play";
      }
    };

    const populateInspectorModal = (item) => {
      if (!item) return;
      state.inspectorReelId = item.id;
      const videoEl = el("studio-video-player");
      const videoVisible = Boolean(videoEl && !videoEl.classList.contains("is-hidden"));
      const thumbEl = el("inspector-thumb");
      if (thumbEl) {
        const thumbSrc = resolveThumbUrl(item.thumbnail);
        thumbEl.src = thumbSrc;
        thumbEl.classList.toggle("is-hidden", videoVisible || !thumbSrc);
      }
      if (el("inspector-modal-title")) {
        el("inspector-modal-title").textContent = item.title || `Reel #${item.id}`;
      }
      if (el("inspector-modal-sub")) {
        const rsNow = activeReels();
        const med = computeMedianViewsJs(rsNow.items);
        const out = (rsNow.items || []).length >= 3 ? formatOutlierMultJs(item.views, med) : { mult: 0, label: "" };
        const outPart = out.mult >= 1.5 ? ` • ${out.label} median` : "";
        el("inspector-modal-sub").textContent = `${rsNow.pageName || "Reels Hub"} • ${item.views_text || "0"} views${outPart}`;
      }
      if (el("inspector-rank-badge")) {
        const rankIdx = getSortedFilteredFbReels().findIndex((a) => a.id === item.id);
        el("inspector-rank-badge").textContent = `#${rankIdx >= 0 ? rankIdx + 1 : item.order || 1}`;
      }
      if (el("inspector-views")) el("inspector-views").textContent = item.views_text || "0";
      if (el("inspector-likes")) el("inspector-likes").textContent = item.likes_text || (item.likes ? String(item.likes) : "—");
      if (el("inspector-comments-count")) {
        el("inspector-comments-count").textContent = item.comments_count ? String(item.comments_count) : "—";
      }
      if (el("inspector-posted-at")) el("inspector-posted-at").textContent = item.posted_at || "—";
      if (el("inspector-caption")) {
        el("inspector-caption").textContent =
          item.caption || item.title || 'No caption extracted yet. Click "Fetch Details" to load full caption.';
        el("inspector-caption").scrollTop = 0;
      }
      const commentsWrap = el("inspector-comments-list");
      const comments = Array.isArray(item.top_comments) ? item.top_comments : [];
      if (el("studio-comments-badge")) {
        el("studio-comments-badge").textContent = String(comments.length);
      }
      if (commentsWrap) {
        commentsWrap.scrollTop = 0;
        commentsWrap.innerHTML =
          comments.length > 0
            ? comments
                .map((c) => {
                  const text =
                    typeof c === "string"
                      ? c
                      : c?.author
                      ? `${c.author}: ${c.text || ""}`
                      : c?.text || "";
                  return `<div class="inspector-comment-item">${escapeHtml(text)}</div>`;
                })
                .join("")
            : `<span class="inspector-empty-note">No comments loaded yet.</span>`;
      }
      if (el("tr-editor-textarea")) {
        el("tr-editor-textarea").value = item.transcript || "";
      }
      if (el("tr-editor-source-badge")) {
        el("tr-editor-source-badge").textContent = item.transcript_source || (item.transcript ? "Saved" : "Draft");
      }
      updateTranscriptStats();
      renderStudioSyncCues(item);
      renderStudioSwitcher();
    };

    const openInspectorModal = (item, { loadVideo = true } = {}) => {
      if (!item) return;
      const video = el("studio-video-player");
      if (video) {
        video.pause();
        video.removeAttribute("src");
        video.load();
        video.classList.add("is-hidden");
      }
      el("studio-video-overlay")?.classList.add("is-hidden");
      if (el("btn-studio-play-toggle")) {
        el("btn-studio-play-toggle").classList.remove("is-hidden");
        el("btn-studio-play-toggle").textContent = "Load & Play";
      }

      populateInspectorModal(item);
      const hasSegments = Array.isArray(item.transcript_segments) && item.transcript_segments.length > 0;
      setStudioTranscriptMode(hasSegments || !(item.transcript || "").trim() ? "sync" : "edit");

      el("reels-grid-view")?.classList.add("is-hidden");
      el("reels-studio-view")?.classList.remove("is-hidden");
      document.querySelector(".main-area")?.classList.add("is-studio-mode");
      el("panel-scanner")?.classList.add("is-studio-active");

      if (loadVideo) {
        loadStudioVideoStream(item, { autoplay: false });
      }
      // Auto-fetch missing Caption / Date+Time / Likes / Comments smoothly without blocking UI
      const needsDetails =
        !item.caption ||
        !item.posted_at ||
        !item.likes ||
        !Array.isArray(item.top_comments) ||
        item.top_comments.length === 0;
      if (needsDetails && !item._autoDetailsDone && api()?.fetch_reel_details) {
        item._autoDetailsDone = true;
        const rs = activeReels();
        api()
          .fetch_reel_details(rs.projectId || "", item.id, item.url, ["caption", "date", "likes", "comments"])
          .then((res) => {
            if (res?.ok && res.patch) {
              Object.assign(item, res.patch);
              renderFbReelsGrid({ resetAnimation: false });
              if (state.inspectorReelId === item.id && !el("reels-studio-view")?.classList.contains("is-hidden")) {
                populateInspectorModal(item);
              }
            }
          })
          .catch(() => {});
      }
    };

    const closeInspectorModal = () => {
      studioStreamReqSeq += 1;
      const video = el("studio-video-player");
      if (video) {
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      el("reels-studio-view")?.classList.add("is-hidden");
      el("reels-grid-view")?.classList.remove("is-hidden");
      document.querySelector(".main-area")?.classList.remove("is-studio-mode");
      el("panel-scanner")?.classList.remove("is-studio-active");
      state.inspectorReelId = null;
    };

    // Platform switcher & Saved Pages events
    document.querySelectorAll("#reels-platform-segmented .reels-plat-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchReelsPlatform(btn.dataset.platform));
    });

    el("saved-project-select")?.addEventListener("change", async (e) => {
      const pid = e.target.value;
      if (!pid) return;
      const res = await api().load_reels_project(pid);
      if (res?.ok && res.project) {
        if (Array.isArray(res.projects)) state.reelsProjects = res.projects;
        applyLoadedProject(res.project);
      } else {
        showToast(res?.error || "Could not load saved page", "error");
      }
    });

    el("btn-delete-saved-project")?.addEventListener("click", async () => {
      const rs = activeReels();
      if (!rs.projectId) return;
      const res = await api().delete_reels_project(rs.projectId);
      if (res?.ok) {
        state.reelsProjects = res.projects || [];
        rs.projectId = "";
        rs.items = [];
        rs.pageName = "";
        rs.targetUrl = "";
        rs.totalViewsText = "0";
        rs.selectedIds.clear();
        renderSavedProjectsDropdown();
        renderFbReelsGrid({ resetAnimation: true });
        updateFbStatusStrip({ visible: false });
        showToast("Saved page deleted", "info");
      }
    });

    // Scan Fields popover
    el("btn-scan-fields-toggle")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = el("scan-fields-menu");
      if (!menu) return;
      const hidden = menu.classList.toggle("is-hidden");
      el("fb-scanner-bar")?.classList.toggle("has-open-menu", !hidden);
      e.currentTarget.setAttribute("aria-expanded", hidden ? "false" : "true");
    });
    document.querySelectorAll(".js-scan-field").forEach((chk) => {
      chk.addEventListener("change", updateScanFieldsBadge);
    });
    document.addEventListener("click", (e) => {
      const wrap = e.target.closest(".scan-fields-wrap");
      if (!wrap) {
        el("scan-fields-menu")?.classList.add("is-hidden");
        el("fb-scanner-bar")?.classList.remove("has-open-menu");
        el("btn-scan-fields-toggle")?.setAttribute("aria-expanded", "false");
      }
    });
    updateScanFieldsBadge();

    el("fb-page-url-input")?.addEventListener("input", () => {
      const val = (el("fb-page-url-input")?.value || "").trim().toLowerCase();
      if (val.includes("instagram.com/") && state.reelsPlatform !== "instagram") {
        switchReelsPlatform("instagram", { preserveUrl: true });
      } else if ((val.includes("facebook.com/") || val.includes("fb.watch/")) && state.reelsPlatform !== "facebook") {
        switchReelsPlatform("facebook", { preserveUrl: true });
      }
      syncFbScanBarState();
    });
    el("fb-page-url-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (!activeReels().scanning) runFbPageScan();
      }
    });
    el("btn-fb-clear-url")?.addEventListener("click", () => {
      if (el("fb-page-url-input")) el("fb-page-url-input").value = "";
      syncFbScanBarState();
      showFbError("");
      el("fb-page-url-input")?.focus();
    });
    el("btn-fb-paste-url")?.addEventListener("click", async () => {
      let text = "";
      try {
        if (navigator.clipboard?.readText) text = await navigator.clipboard.readText();
      } catch (_) {}
      if (!text && api()?.read_clipboard_links) {
        try {
          const clip = await api().read_clipboard_links();
          if (clip?.urls?.length) text = clip.urls[0];
        } catch (_) {}
      }
      if (text && el("fb-page-url-input")) {
        el("fb-page-url-input").value = text.trim();
        el("fb-page-url-input").dispatchEvent(new Event("input"));
      }
    });
    el("btn-fb-scan")?.addEventListener("click", () => runFbPageScan());
    el("btn-reels-load-25")?.addEventListener("click", () => runFbPageScan({ appendCount: 25 }));
    el("btn-reels-load-50")?.addEventListener("click", () => runFbPageScan({ appendCount: 50 }));
    el("btn-fb-stop")?.addEventListener("click", () => api().stop_fb_scan());
    el("btn-fb-goto-cookies")?.addEventListener("click", () => {
      setActiveTab("settings");
      setSettingsSubTab("cookies");
    });

    el("fb-filter-input")?.addEventListener("input", () => renderFbReelsGrid({ resetAnimation: true }));
    el("fb-min-views-input")?.addEventListener("input", () => renderFbReelsGrid({ resetAnimation: true }));
    el("fb-sort-select")?.addEventListener("change", () => renderFbReelsGrid({ resetAnimation: true }));
    el("fb-show-checkboxes")?.addEventListener("change", (e) => {
      el("fb-reels-grid")?.classList.toggle("show-checkboxes", Boolean(e.target.checked));
    });

    el("btn-fb-toggle-select-all")?.addEventListener("click", () => {
      const rs = activeReels();
      if (rs.selectedIds.size > 0) {
        rs.selectedIds.clear();
      } else {
        getSortedFilteredFbReels().forEach((it) => rs.selectedIds.add(it.id));
      }
      renderFbReelsGrid({ resetAnimation: false });
    });
    el("btn-fb-select-top10")?.addEventListener("click", () => {
      const rs = activeReels();
      rs.selectedIds.clear();
      getSortedFilteredFbReels()
        .slice(0, 10)
        .forEach((it) => rs.selectedIds.add(it.id));
      renderFbReelsGrid({ resetAnimation: false });
    });
    el("btn-fb-select-top25")?.addEventListener("click", () => {
      const rs = activeReels();
      rs.selectedIds.clear();
      getSortedFilteredFbReels()
        .slice(0, 25)
        .forEach((it) => rs.selectedIds.add(it.id));
      renderFbReelsGrid({ resetAnimation: false });
    });

    el("fb-reels-grid")?.addEventListener("click", async (e) => {
      const rs = activeReels();
      const actionBtn = e.target.closest("button[data-reel-action]");
      if (actionBtn) {
        e.stopPropagation();
        const rid = actionBtn.dataset.reelId;
        const item = rs.items.find((i) => i.id === rid);
        if (!item) return;
        const preset = el("fb-dl-quality")?.value || "video_1080";
        const res = await api().enqueue_download({
          url: item.url,
          title: item.title,
          platform: state.reelsPlatform === "instagram" ? "Instagram" : "Facebook",
          thumbnail: item.thumbnail,
          duration_text: item.duration_text || "--:--",
          aspect_ratio: 9 / 16,
          format_preset: preset,
          cookies_browser: state.settings?.cookies_browser || "none",
          subtitle_mode: "none",
        });
        if (res?.ok) {
          ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
          showToast("Reel added to download queue", "ok");
        }
        return;
      }

      const checkbox = e.target.closest("input[data-reel-check]");
      if (checkbox) {
        e.stopPropagation();
        const rid = checkbox.dataset.reelCheck;
        if (checkbox.checked) rs.selectedIds.add(rid);
        else rs.selectedIds.delete(rid);
        checkbox.closest(".reel-card")?.classList.toggle("is-selected", checkbox.checked);
        syncFbSelectionSummary();
        return;
      }

      const card = e.target.closest(".reel-card[data-reel-id]");
      if (card) {
        const rid = card.dataset.reelId;
        const item = rs.items.find((i) => i.id === rid);
        if (item) openInspectorModal(item);
      }
    });

    const getSelectedSortedReels = () => {
      const rs = activeReels();
      return getSortedFilteredFbReels().filter((it) => rs.selectedIds.has(it.id));
    };

    el("btn-fb-batch-download")?.addEventListener("click", async () => {
      const selected = getSelectedSortedReels();
      if (selected.length === 0) return;
      const preset = el("fb-dl-quality")?.value || "video_1080";
      const cookiesBrowser = state.settings?.cookies_browser || "none";
      const platLabel = state.reelsPlatform === "instagram" ? "Instagram" : "Facebook";
      const payload = selected.map((item) => ({
        url: item.url,
        title: item.title,
        platform: platLabel,
        thumbnail: item.thumbnail,
        duration_text: item.duration_text || "--:--",
        aspect_ratio: 9 / 16,
        format_preset: preset,
        cookies_browser: cookiesBrowser,
        subtitle_mode: "none",
      }));
      const res = await api().enqueue_batch(payload);
      if (res?.ok) {
        (res.added || []).forEach((job) =>
          ingestJobSnapshot(job, { prependIfMissing: true, ignoreIfAlreadyTracked: true })
        );
        setActiveTab("grab");
        showToast(`Queued ${res.added.length} ${platLabel} Reels`, "ok");
      } else {
        showToast("Could not queue selected reels", "error");
      }
    });

    const startTranscriptExport = async (mode) => {
      const rs = activeReels();
      const selected = getSelectedSortedReels();
      if (selected.length === 0 || rs.exportRunning) return;
      rs.exportRunning = true;
      rs.exportMode = mode;
      rs.exportStartedAt = Date.now();
      rs.exportActiveId = selected[0]?.id || "";
      rs.exportLiveLines = [];
      rs.exportTargetText = "";
      rs.exportShownText = "";
      rs.exportSegCount = 0;
      rs.exportPhaseMsg = "Starting Whisper AI pipeline...";
      rs.exportSummaryMsg = "";
      rs.exportFilePath = "";
      rs.exportItems.clear();
      selected.forEach((it) => {
        rs.exportItems.set(it.id, { title: it.title || it.id, status: "queued", source: "", error: "" });
      });
      // Hide duplicate top scan strip while Spotlight Stage is active
      updateFbStatusStrip({ visible: false });
      if (el("reels-drawer-dot")) {
        el("reels-drawer-dot").classList.add("is-pulsing");
        el("reels-drawer-dot").classList.remove("is-done");
      }
      el("reels-export-items")?.classList.remove("is-hidden");
      if (el("btn-drawer-toggle")) el("btn-drawer-toggle").textContent = "Hide";
      renderExportDrawer();
      syncGridCardsExportOverlay(true);
      syncFbSelectionSummary();
      const useWhisper = Boolean(el("fb-use-whisper")?.checked);
      const res = await api().start_fb_transcript_export(
        mode,
        rs.pageName || (state.reelsPlatform === "instagram" ? "Instagram Profile" : "Facebook Page"),
        rs.targetUrl || (el("fb-page-url-input")?.value || "").trim(),
        selected,
        useWhisper,
        rs.projectId || ""
      );
      if (!res?.ok) {
        rs.exportRunning = false;
        rs.exportActiveId = "";
        syncFbSelectionSummary();
        renderExportDrawer();
        syncGridCardsExportOverlay(false);
        showToast(res?.error || "Could not start export", "error");
      }
    };

    el("btn-fb-export-md")?.addEventListener("click", () => startTranscriptExport("md"));
    el("btn-fb-export-txt")?.addEventListener("click", () => startTranscriptExport("txt"));
    el("btn-fb-export-csv")?.addEventListener("click", () => startTranscriptExport("csv"));
    el("btn-fb-cancel-export")?.addEventListener("click", () => api().cancel_fb_transcript_export());
    el("btn-drawer-cancel")?.addEventListener("click", () => api().cancel_fb_transcript_export());
    el("btn-fb-open-export")?.addEventListener("click", () => {
      if (activeReels().exportFilePath) api().open_folder(activeReels().exportFilePath);
    });
    el("btn-drawer-open-file")?.addEventListener("click", () => {
      if (activeReels().exportFilePath) api().open_folder(activeReels().exportFilePath);
    });
    el("btn-drawer-toggle")?.addEventListener("click", (e) => {
      const wrap = el("reels-export-items");
      if (!wrap) return;
      const hidden = wrap.classList.toggle("is-hidden");
      e.currentTarget.textContent = hidden ? "Show" : "Hide";
    });

    // Full-Tab Reel Studio Events
    el("btn-studio-back")?.addEventListener("click", closeInspectorModal);
    el("studio-switcher-search")?.addEventListener("input", renderStudioSwitcher);
    el("studio-switcher-list")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-studio-reel-id]");
      if (!btn) return;
      const rid = btn.dataset.studioReelId;
      const item = activeReels().items.find((i) => i.id === rid);
      if (item) openInspectorModal(item);
    });

    const stepStudioReel = (delta) => {
      const all = getSortedFilteredFbReels();
      const idx = all.findIndex((i) => i.id === state.inspectorReelId);
      const nextIdx = idx + delta;
      if (nextIdx >= 0 && nextIdx < all.length) {
        openInspectorModal(all[nextIdx]);
      }
    };
    el("btn-studio-prev")?.addEventListener("click", () => stepStudioReel(-1));
    el("btn-studio-next")?.addEventListener("click", () => stepStudioReel(1));

    el("btn-tr-mode-sync")?.addEventListener("click", () => setStudioTranscriptMode("sync"));
    el("btn-tr-mode-edit")?.addEventListener("click", () => setStudioTranscriptMode("edit"));
    el("btn-tr-mode-details")?.addEventListener("click", () => setStudioTranscriptMode("details"));
    el("btn-meta-back-transcript")?.addEventListener("click", () => setStudioTranscriptMode(studioTrMode || "sync"));
    el("btn-studio-toggle-rail")?.addEventListener("click", () => {
      document.querySelector(".studio-columns")?.classList.toggle("is-rail-collapsed");
    });

    el("btn-studio-play-toggle")?.addEventListener("click", () => {
      const video = el("studio-video-player");
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      if (!video || !item) return;
      if (!video.getAttribute("src")) {
        loadStudioVideoStream(item, { autoplay: true });
      } else if (video.paused) {
        video.play().catch(() => {});
      } else {
        video.pause();
      }
    });

    el("studio-video-player")?.addEventListener("play", () => {
      if (el("btn-studio-play-toggle")) el("btn-studio-play-toggle").textContent = "Pause";
    });
    el("studio-video-player")?.addEventListener("pause", () => {
      if (el("btn-studio-play-toggle")) el("btn-studio-play-toggle").textContent = "Play";
    });
    el("studio-video-player")?.addEventListener("timeupdate", (e) => {
      updateStudioSyncHighlight(e.currentTarget.currentTime || 0);
    });

    el("studio-speed-pills")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-speed]");
      if (!btn) return;
      const spd = Number(btn.dataset.speed || 1);
      state.studioPlaybackRate = spd;
      document.querySelectorAll("#studio-speed-pills .chip-btn").forEach((b) => {
        b.classList.toggle("is-active", b === btn);
      });
      const video = el("studio-video-player");
      if (video) video.playbackRate = spd;
    });

    el("tr-sync-list")?.addEventListener("click", async (e) => {
      const btn = e.target.closest(".tr-sync-line[data-cue-start]");
      if (!btn) return;
      const startSec = Number(btn.dataset.cueStart || 0);
      const video = el("studio-video-player");
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      if (!video || !item) return;
      if (!video.getAttribute("src")) {
        await loadStudioVideoStream(item, { autoplay: false });
      }
      if (video.getAttribute("src")) {
        video.currentTime = startSec;
        video.play().catch(() => {});
      }
    });

    el("tr-editor-textarea")?.addEventListener("input", updateTranscriptStats);

    el("btn-inspector-open-url")?.addEventListener("click", () => {
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      if (item?.url && /^https?:\/\//i.test(String(item.url).trim())) {
        window.open(item.url, "_blank", "noopener,noreferrer");
      }
    });

    el("btn-inspector-copy-caption")?.addEventListener("click", async () => {
      const txt = el("inspector-caption")?.textContent || "";
      if (txt && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(txt);
        showToast("Caption copied", "ok");
      }
    });

    el("btn-inspector-download")?.addEventListener("click", async () => {
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      if (!item) return;
      const preset = el("fb-dl-quality")?.value || "video_1080";
      const res = await api().enqueue_download({
        url: item.url,
        title: item.title,
        platform: state.reelsPlatform === "instagram" ? "Instagram" : "Facebook",
        thumbnail: item.thumbnail,
        duration_text: item.duration_text || "--:--",
        aspect_ratio: 9 / 16,
        format_preset: preset,
        cookies_browser: state.settings?.cookies_browser || "none",
        subtitle_mode: "none",
      });
      if (res?.ok) {
        ingestJobSnapshot(res.job, { prependIfMissing: true, ignoreIfAlreadyTracked: true });
        showToast("Reel added to download queue", "ok");
      }
    });

    el("btn-inspector-fetch-details")?.addEventListener("click", async (e) => {
      const rs = activeReels();
      const item = rs.items.find((i) => i.id === state.inspectorReelId);
      if (!item) return;
      const btn = e.currentTarget;
      btn.disabled = true;
      const prev = btn.textContent;
      btn.textContent = "Fetching...";
      try {
        const res = await api().fetch_reel_details(
          rs.projectId || "",
          item.id,
          item.url,
          ["caption", "date", "likes", "comments"]
        );
        if (res?.ok && res.patch) {
          Object.assign(item, res.patch);
          populateInspectorModal(item);
          renderFbReelsGrid({ resetAnimation: false });
          showToast("Reel details updated", "ok");
        } else {
          showToast(res?.error || "Could not fetch details", "error");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = prev;
      }
    });

    el("btn-tr-generate")?.addEventListener("click", async (e) => {
      const rs = activeReels();
      const item = rs.items.find((i) => i.id === state.inspectorReelId);
      if (!item) return;
      const btn = e.currentTarget;
      btn.disabled = true;
      const prev = btn.textContent;
      btn.textContent = "Transcribing...";
      try {
        const modelName = el("tr-editor-model")?.value || "base";
        const lang = el("tr-editor-lang")?.value || "en";
        const res = await api().transcribe_single_reel(rs.projectId || "", item.id, item.url, modelName, lang);
        if (res?.ok) {
          item.transcript = res.text || "";
          item.transcript_segments = res.segments || [];
          item.transcript_source = res.source || "whisper";
          item.hook = res.hook || item.hook || "";
          populateInspectorModal(item);
          renderFbReelsGrid({ resetAnimation: false });
          showToast("Transcript generated (temp audio auto-deleted)", "ok");
        } else {
          showToast(res?.error || "Transcription failed", "error");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = prev;
      }
    });

    el("btn-tr-replace-all")?.addEventListener("click", () => {
      const ta = el("tr-editor-textarea");
      const findVal = el("tr-find-input")?.value || "";
      const repVal = el("tr-replace-input")?.value || "";
      if (!ta || !findVal) return;
      ta.value = ta.value.split(findVal).join(repVal);
      updateTranscriptStats();
    });

    el("btn-tr-remove-ts")?.addEventListener("click", () => {
      const ta = el("tr-editor-textarea");
      if (!ta) return;
      ta.value = ta.value.replace(/\[?\b\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\]?\s*/g, "");
      updateTranscriptStats();
    });

    el("btn-tr-fix-space")?.addEventListener("click", () => {
      const ta = el("tr-editor-textarea");
      if (!ta) return;
      ta.value = ta.value
        .replace(/[ \t]+/g, " ")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
      updateTranscriptStats();
    });

    el("btn-tr-save")?.addEventListener("click", async () => {
      const rs = activeReels();
      const item = rs.items.find((i) => i.id === state.inspectorReelId);
      const txt = el("tr-editor-textarea")?.value || "";
      if (!item) return;
      const res = await api().save_reel_transcript(rs.projectId || "", item.id, txt);
      if (res?.ok) {
        item.transcript = txt;
        item.transcript_source = "edited";
        if (el("tr-editor-source-badge")) el("tr-editor-source-badge").textContent = "edited";
        renderFbReelsGrid({ resetAnimation: false });
        showToast("Transcript draft saved", "ok");
      } else {
        showToast(res?.error || "Could not save draft", "error");
      }
    });

    el("btn-tr-copy")?.addEventListener("click", async () => {
      const txt = el("tr-editor-textarea")?.value || "";
      if (txt && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(txt);
        showToast("Transcript copied", "ok");
      }
    });

    const downloadTextBlob = (filename, content) => {
      const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    };

    const saveStudioTranscriptFile = async (filename, content) => {
      const clean = (content || "").trim();
      if (!clean) {
        showToast("No transcript to export yet", "error");
        return;
      }
      if (api()?.export_single_transcript_file) {
        try {
          const res = await api().export_single_transcript_file(filename, clean);
          if (res?.ok && res.file_path) {
            showToast(`Saved: ${res.file_path.split(/[\\/]/).pop()}`, "ok");
            return;
          }
          if (res?.error) {
            showToast(res.error, "error");
            return;
          }
        } catch (_) {}
      }
      downloadTextBlob(filename, clean);
    };

    el("btn-tr-export-txt")?.addEventListener("click", () => {
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      const txt = el("tr-editor-textarea")?.value || "";
      saveStudioTranscriptFile(`reel-${item?.id || "transcript"}.txt`, txt);
    });

    el("btn-tr-export-srt")?.addEventListener("click", () => {
      const item = activeReels().items.find((i) => i.id === state.inspectorReelId);
      const segs = Array.isArray(item?.transcript_segments) ? item.transcript_segments : [];
      let srt = "";
      if (segs.length > 0) {
        const fmt = (sec) => {
          const totalMs = Math.max(0, Math.round(Number(sec || 0) * 1000));
          const ms = totalMs % 1000;
          const totalS = Math.floor(totalMs / 1000);
          const s = totalS % 60;
          const m = Math.floor(totalS / 60) % 60;
          const h = Math.floor(totalS / 3600);
          const pad = (n, w = 2) => String(n).padStart(w, "0");
          return `${pad(h)}:${pad(m)}:${pad(s)},${pad(ms, 3)}`;
        };
        srt = segs
          .map((seg, i) => `${i + 1}\n${fmt(seg.start)} --> ${fmt(seg.end)}\n${(seg.text || "").trim()}\n`)
          .join("\n");
      } else {
        const txt = (el("tr-editor-textarea")?.value || "").trim();
        srt = txt ? `1\n00:00:00,000 --> 00:00:30,000\n${txt}\n` : "";
      }
      saveStudioTranscriptFile(`reel-${item?.id || "transcript"}.srt`, srt);
    });

    el("btn-settings-connect-ig")?.addEventListener("click", () => {
      const force = Boolean(state.instagramSession?.connected);
      startInstagramConnect(null, force);
    });

    el("btn-settings-disconnect-ig")?.addEventListener("click", async () => {
      const res = await api().disconnect_instagram();
      if (res?.ok) {
        if (res.settings) renderSettings(res.settings);
        renderInstagramSession(res.instagram_session);
        showToast("Instagram session disconnected", "ok");
      }
    });

    el("set-clipboard-autodetect")?.addEventListener("change", async (e) => {
      const enabled = Boolean(e.target.checked);
      const res = await api().update_settings({ clipboard_autodetect: enabled });
      if (res?.settings) renderSettings(res.settings);
      if (!enabled) hideClipboardBanner({ remember: false });
      showToast(enabled ? "Clipboard auto-detect ON" : "Clipboard auto-detect OFF", enabled ? "ok" : "info");
    });

    el("set-auto-download-paste")?.addEventListener("change", async (e) => {
      const enabled = Boolean(e.target.checked);
      syncAutoDownloadToggle(enabled);
      const res = await api().update_settings({ auto_download_on_paste: enabled });
      if (res?.settings) renderSettings(res.settings);
      showToast(
        enabled ? "Auto preview & download on paste ON" : "Auto preview & download on paste OFF",
        enabled ? "ok" : "info"
      );
    });

    const saveAllPreferences = async (triggerBtn) => {
      const res = await api().update_settings({
        output_dir: el("set-output-dir").value.trim(),
        default_format: el("set-default-format").value,
        cookies_browser: el("set-cookies").value,
        max_concurrent: Number(el("set-concurrent").value),
        studio_root: el("set-studio-root").value.trim(),
        whisper_cpu_mode: el("set-whisper-cpu")?.value || "balanced",
        whisper_model: el("set-whisper-model")?.value || "base",
        keep_whisper_audio: Boolean(el("set-keep-whisper-audio")?.checked),
        clipboard_autodetect: Boolean(el("set-clipboard-autodetect").checked),
        auto_download_on_paste: Boolean(el("set-auto-download-paste").checked),
      });
      if (res?.ok) {
        renderSettings(res.settings);
        if (api()?.get_whisper_status) {
          try {
            const ws = await api().get_whisper_status();
            if (ws) renderWhisperStatus(ws);
          } catch (_) {}
        }
        if (res.settings?.clipboard_autodetect === false) {
          hideClipboardBanner({ remember: false });
        }
        if (triggerBtn) flashButtonConfirmed(triggerBtn, "Saved");
        showToast("Preferences saved", "ok");
      }
    };

    el("btn-save-settings")?.addEventListener("click", (e) => saveAllPreferences(e.currentTarget));
    document.querySelectorAll(".js-save-prefs").forEach((btn) => {
      btn.addEventListener("click", (e) => saveAllPreferences(e.currentTarget));
    });
    // Auto-save dropdowns & toggles on change so preferences never get lost
    [
      "set-default-format",
      "set-concurrent",
      "set-cookies",
      "set-whisper-cpu",
      "set-whisper-model",
      "set-keep-whisper-audio",
    ].forEach((ctrlId) => {
      el(ctrlId)?.addEventListener("change", () => saveAllPreferences(null));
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
        closeAllRowMenus();
        if (!el("shortcuts-modal").classList.contains("is-hidden")) closeShortcutsModal();
        if (!el("bulk-modal").classList.contains("is-hidden")) closeBulkModal();
        if (!el("studio-modal").classList.contains("is-hidden")) closeStudioModal();
        if (el("reels-studio-view") && !el("reels-studio-view").classList.contains("is-hidden")) {
          el("btn-studio-back")?.click();
        }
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

      if (mod && !e.shiftKey && !e.altKey && (e.key === "1" || e.key === "2" || e.key === "3" || e.key === "4")) {
        e.preventDefault();
        const tabMap = { 1: "grab", 2: "history", 3: "scanner", 4: "settings" };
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
    if (data.app_version && el("app-version-pill")) {
      el("app-version-pill").textContent = `v${data.app_version}`;
    }
    renderEnvironment(data.environment);
    setTimeout(() => {
      if (typeof window.__checkAppUpdateSilent === "function") {
        window.__checkAppUpdateSilent();
      }
    }, 3200);
    renderSettings(data.settings);
    renderInstagramSession(data.instagram_session);
    renderFacebookSession(data.facebook_session);
    renderWhisperStatus(data.whisper_status);
    state.reelsProjects = data.reels_projects || [];
    state.history = data.history || [];
    state.queue = [];
    (data.queue || []).forEach((job) => {
      ingestJobSnapshot(job, { prependIfMissing: false });
    });
    renderQueue();
    renderHistory();

    if (data.active_reels_project) {
      const p = data.active_reels_project;
      const plat = String(p.platform || "").trim().toLowerCase() === "instagram" ? "instagram" : "facebook";
      const rs = state.reelsByPlatform[plat];
      rs.projectId = p.project_id || "";
      rs.pageName = p.page_name || "";
      rs.targetUrl = p.target_url || "";
      const tv = Number(p.total_views || 0);
      rs.totalViewsText = p.total_views_text || (tv >= 1e6 ? `${(tv / 1e6).toFixed(1).replace(/\.0$/, "")}M` : tv >= 1e3 ? `${(tv / 1e3).toFixed(1).replace(/\.0$/, "")}K` : String(tv));
      rs.items = p.items || [];
      state.reelsPlatform = plat;
      document.querySelectorAll("#reels-platform-segmented .reels-plat-btn").forEach((btn) => {
        const active = btn.dataset.platform === plat;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
      });
      if (el("fb-page-url-input")) {
        el("fb-page-url-input").value = rs.targetUrl || "";
        el("fb-page-url-input").placeholder =
          plat === "instagram"
            ? "Paste Instagram Profile URL (e.g. instagram.com/username/reels)"
            : "Paste Facebook Page URL (e.g. facebook.com/pagename/reels)";
      }
      if (el("fb-page-heading")) el("fb-page-heading").textContent = rs.pageName || "Scanned Reels";
      if (el("fb-total-count-pill")) el("fb-total-count-pill").textContent = `${rs.items.length} reels`;
      if (el("fb-total-views-pill")) el("fb-total-views-pill").textContent = `${rs.totalViewsText || "0"} total views`;
      const sel = el("saved-project-select");
      if (sel) {
        const platProjects = state.reelsProjects.filter(
          (pm) => String(pm.platform || "").trim().toLowerCase() === plat
        );
        const opts = [`<option value="">Select saved page...</option>`];
        platProjects.forEach((projMeta) => {
          const tag = plat === "instagram" ? "IG" : "FB";
          const cnt = projMeta.count ?? projMeta.reel_count ?? 0;
          const label = `[${tag}] ${projMeta.page_name || "Page"} (${cnt})`;
          opts.push(
            `<option value="${escapeHtml(projMeta.project_id)}" ${projMeta.project_id === rs.projectId ? "selected" : ""}>${escapeHtml(label)}</option>`
          );
        });
        sel.innerHTML = opts.join("");
      }
      el("btn-delete-saved-project")?.classList.toggle("is-hidden", !rs.projectId);
      const navBadge = el("fb-scan-nav-count");
      if (navBadge) {
        navBadge.textContent = String(rs.items.length);
        navBadge.classList.toggle("is-hidden", rs.items.length === 0);
      }
      // Trigger render via sort select change or direct grid sync
      el("fb-sort-select")?.dispatchEvent(new Event("change"));
    }
    const authPill = el("reels-auth-pill");
    if (authPill) {
      const ok = state.reelsPlatform === "instagram"
        ? Boolean(state.instagramSession?.connected)
        : Boolean(state.facebookSession?.connected);
      authPill.textContent = state.reelsPlatform === "instagram"
        ? (ok ? "IG Session Active" : "IG Not Connected")
        : (ok ? "FB Cookies Active" : "FB Public / No Cookies");
      authPill.className = `tag reels-auth-pill ${ok ? "is-ok" : ""}`;
    }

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
        const nextHistory = st.history || [];
        const prevTop = state.history?.[0]?.id || "";
        const nextTop = nextHistory[0]?.id || "";
        const historyChanged = nextHistory.length !== (state.history?.length || 0) || prevTop !== nextTop;
        state.history = nextHistory;
        if (historyChanged) {
          renderHistory();
        }
      } catch (_) {}
    }, 1500);
  }

  if (window.pywebview && window.pywebview.api) {
    bootstrap();
  } else {
    window.addEventListener("pywebviewready", bootstrap);
  }
})();
