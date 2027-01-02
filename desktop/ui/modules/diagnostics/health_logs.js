// HUGUR Studio ES Module: diagnostics/health_logs.js
import { AriaTabController } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { API_BASE, hugurOpenExternalUrl } from "../state/store.js";

const _healthLogsHooks = {
  getDisclosureOverlayController: null,
  shouldBlockGlobalShortcutForModal: null,
  navigateToSettingsDiagnostics: null,
  reportIssueUrl: "https://github.com/hirushasuhan/Project-HUGUR/issues/new/choose",
};

export function registerHealthLogsHooks(hooks = {}) {
  if (!hooks || typeof hooks !== "object") return;
  if (typeof hooks.getDisclosureOverlayController === "function") {
    _healthLogsHooks.getDisclosureOverlayController = hooks.getDisclosureOverlayController;
  } else if (hooks.DisclosureOverlayController) {
    const ctrl = hooks.DisclosureOverlayController;
    _healthLogsHooks.getDisclosureOverlayController = () => ctrl;
  }
  if (typeof hooks.shouldBlockGlobalShortcutForModal === "function") {
    _healthLogsHooks.shouldBlockGlobalShortcutForModal = hooks.shouldBlockGlobalShortcutForModal;
  }
  if (typeof hooks.navigateToSettingsDiagnostics === "function") {
    _healthLogsHooks.navigateToSettingsDiagnostics = hooks.navigateToSettingsDiagnostics;
  }
  if (typeof hooks.reportIssueUrl === "string" && hooks.reportIssueUrl) {
    _healthLogsHooks.reportIssueUrl = hooks.reportIssueUrl;
  }
}

export function getMissingHealthLogsHooks() {
  const missing = [];
  if (typeof _healthLogsHooks.getDisclosureOverlayController !== "function") missing.push("getDisclosureOverlayController");
  if (typeof _healthLogsHooks.shouldBlockGlobalShortcutForModal !== "function") missing.push("shouldBlockGlobalShortcutForModal");
  if (typeof _healthLogsHooks.navigateToSettingsDiagnostics !== "function") missing.push("navigateToSettingsDiagnostics");
  return missing;
}

export function assertHealthLogsHooksRegistered() {
  const missing = getMissingHealthLogsHooks();
  if (missing.length > 0) {
    throw new Error(`[diagnostics/health_logs] Missing required hooks: ${missing.join(", ")}`);
  }
}

function _getDisclosureOverlayController() {
  return typeof _healthLogsHooks.getDisclosureOverlayController === "function"
    ? _healthLogsHooks.getDisclosureOverlayController()
    : null;
}


// ==========================================================================
// Engine Health Popover, Developer Log Drawer (SSE) & Diagnostics Exporter
// ==========================================================================
export const DEV_LOG_MAX_BUFFER = 2000;

let devLogBuffer = [];
let devLogActiveLevel = "ALL";
let devLogSearchQuery = "";
let devLogPaused = false;
let devLogDrawerOpen = false;
let devLogLastId = 0;
let devLogStreamAbort = null;
let devLogReconnectTimer = null;

export function openReportIssuePage() {
  hugurOpenExternalUrl(_healthLogsHooks.reportIssueUrl);
}

export function updateEngineHealthPopoverState(state) {
  const badge = document.getElementById("popover-health-badge");
  const label = document.getElementById("popover-health-label");
  const bridgeVal = document.getElementById("popover-bridge-status");
  const norm = state === "online" || state === "degraded" || state === "offline" ? state : "offline";
  if (badge) {
    badge.className = `engine-popover-badge ${norm}`;
  }
  if (label) {
    label.textContent = norm === "online" ? "Healthy" : norm === "degraded" ? "Degraded" : "Offline";
  }
  if (bridgeVal) {
    bridgeVal.className = `engine-popover-val ${norm}`;
    bridgeVal.textContent = norm === "online" ? "Connected" : norm === "degraded" ? "Degraded" : "Disconnected";
  }
}

export function formatSidecarSummary(sidecarData) {
  if (!sidecarData || typeof sidecarData !== "object") return "Unavailable";
  const availableCount = (sidecarData.llama_cpp_available ? 1 : 0) + (sidecarData.sd_cpp_available ? 1 : 0);
  const runningCount = sidecarData.llama_cpp_running ? 1 : 0;
  const ggufCount = Array.isArray(sidecarData.installed_gguf) ? sidecarData.installed_gguf.length : 0;
  const imgCount = Array.isArray(sidecarData.installed_local_image) ? sidecarData.installed_local_image.length : 0;
  if (availableCount === 0) {
    return "0/2 Installed";
  }
  if (runningCount > 0) {
    return `${runningCount}/${availableCount} Running (${ggufCount} LLM, ${imgCount} Img)`;
  }
  return `${availableCount}/2 Ready (Idle · ${ggufCount} LLM)`;
}

export async function refreshRuntimeDiagnosticsSummary() {
  const docSidecarsEl = document.getElementById("doc-sidecars");
  const docTracesEl = document.getElementById("doc-traces");
  const popSidecarsEl = document.getElementById("popover-sidecar-status");

  const [sidecarRes, traceRes] = await Promise.allSettled([
    fetch(`${API_BASE}/api/system/sidecars`).then((r) => (r.ok ? r.json() : null)),
    fetch(`${API_BASE}/api/traces/recent?summary=1`).then((r) => (r.ok ? r.json() : null)),
  ]);

  if (sidecarRes.status === "fulfilled" && sidecarRes.value) {
    const summary = formatSidecarSummary(sidecarRes.value);
    if (docSidecarsEl) docSidecarsEl.textContent = summary;
    if (popSidecarsEl) popSidecarsEl.textContent = summary;
  } else {
    if (docSidecarsEl) docSidecarsEl.textContent = "Unavailable";
    if (popSidecarsEl) popSidecarsEl.textContent = "Unavailable";
  }

  if (docTracesEl) {
    if (traceRes.status === "fulfilled" && traceRes.value) {
      const tv = traceRes.value;
      const summary = tv.summary && typeof tv.summary === "object" ? tv.summary : tv;
      if (typeof summary.count === "number") {
        if (summary.count === 0) {
          docTracesEl.textContent = "0 recent spans";
        } else {
          const cap = summary.latest_capability_id || summary.latest_name || "span";
          const errCount = typeof summary.error_count === "number" ? summary.error_count : 0;
          docTracesEl.textContent = `${summary.count} spans (${errCount} err · last: ${cap})`;
        }
      } else if (Array.isArray(tv.spans)) {
        const spans = tv.spans;
        if (spans.length === 0) {
          docTracesEl.textContent = "0 recent spans";
        } else {
          const latest = spans[0];
          const cap = latest.capability_id || latest.name || "span";
          const errCount = spans.filter((s) => s.status === "error" || s.ok === false).length;
          docTracesEl.textContent = `${spans.length} spans (${errCount} err · last: ${cap})`;
        }
      } else {
        docTracesEl.textContent = "Unavailable";
      }
    } else {
      docTracesEl.textContent = "Unavailable";
    }
  }
}

export async function exportDiagnosticsBundle() {
  const btn = document.getElementById("btn-export-diagnostics");
  const prevText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Exporting...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/diagnostics/bundle`, { method: "GET" });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="?([^"]+)"?/i);
    const filename = (match && match[1]) || `hugur-diagnostics-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.zip`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(`Diagnostics bundle downloaded (${filename})`, "success", "Diagnostics Exported");
  } catch (err) {
    showToast(`Failed to export diagnostics bundle: ${err.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "Download ZIP Bundle";
    }
  }
}

export function buildDiagnosticsPlainTextSummary(exportData) {
  const doc = (exportData && exportData.doctor) || {};
  const hw = doc.hardware || {};
  const ram = doc.ram || {};
  const sidecars = (exportData && exportData.sidecars) || {};
  const traces = Array.isArray(exportData && exportData.traces) ? exportData.traces : [];
  const logs = Array.isArray(exportData && exportData.logs) ? exportData.logs : [];
  const errCount = logs.filter((l) => String(l.level || "").toUpperCase() === "ERROR").length;
  const warnCount = logs.filter((l) => String(l.level || "").toUpperCase() === "WARN").length;
  const recentErrors = logs
    .filter((l) => String(l.level || "").toUpperCase() === "ERROR")
    .slice(-3)
    .map((l) => `  - [${l.ts || l.ts_iso || l.time || ""}] (${l.source || "bridge-server"}) ${l.message || ""}`);

  const lines = [
    "HUGUR Studio Diagnostics Summary (Redacted)",
    `Generated: ${(exportData && (exportData.generated_at || exportData.exported_at)) || new Date().toISOString()}`,
    `Version: ${(exportData && exportData.app_version) || "unknown"}`,
    `OS: ${hw.os || doc.platform || "unknown"} | Python: ${doc.python_version || "unknown"}`,
    `CPU: ${hw.cpu || "unknown"}`,
    `RAM: ${ram.total_gb ?? hw.ram_total_gb ?? "?"} GB Total (${ram.available_gb ?? "?"} GB Free)`,
    `Active Model: ${doc.active_model || "none"} | Internet: ${doc.internet_enabled ? "ON" : "OFF"}`,
    `Sidecars: llama-server=${sidecars.llama_cpp_running ? "running" : sidecars.llama_cpp_available ? "ready" : "missing"}, sd-cli=${sidecars.sd_cpp_available ? "ready" : "missing"}`,
    `Recent Traces: ${traces.length} | Buffered Logs: ${logs.length} (${errCount} ERROR, ${warnCount} WARN)`,
  ];
  if (recentErrors.length > 0) {
    lines.push("Recent Errors:");
    lines.push(...recentErrors);
  }
  return lines.join("\n");
}

export async function copyTextToClipboardSafe(text) {
  if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
    return false;
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export async function copyDiagnosticsSummary() {
  const btn = document.getElementById("btn-copy-diagnostics-summary");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(`${API_BASE}/api/diagnostics/bundle?format=json`, { method: "GET" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const payload = await res.json();
    const summary = buildDiagnosticsPlainTextSummary(payload);
    const copied = await copyTextToClipboardSafe(summary);
    if (copied) {
      showToast("Redacted diagnostics summary copied to clipboard.", "success", "Summary Copied");
    } else {
      showToast("Clipboard access unavailable in this context.", "warning");
    }
  } catch (err) {
    showToast(`Failed to copy diagnostics summary: ${err.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

export function _entryMatchesDevLogFilters(entry) {
  if (!entry) return false;
  const lvl = String(entry.level || "INFO").toUpperCase();
  if (devLogActiveLevel !== "ALL" && lvl !== devLogActiveLevel) {
    return false;
  }
  if (devLogSearchQuery) {
    const hay = `${entry.ts || ""} ${lvl} ${entry.source || ""} ${entry.message || ""}`.toLowerCase();
    if (!hay.includes(devLogSearchQuery)) {
      return false;
    }
  }
  return true;
}

export function _createDevLogRowElement(entry) {
  const lvl = String(entry.level || "INFO").toUpperCase();
  const row = document.createElement("div");
  row.className = `log-entry-row level-${lvl}`;
  row.dataset.level = lvl;
  if (entry.id != null) row.dataset.logId = String(entry.id);

  const tsSpan = document.createElement("span");
  tsSpan.className = "log-entry-ts";
  tsSpan.textContent = `[${entry.ts || "--:--:--"}]`;

  const lvlSpan = document.createElement("span");
  lvlSpan.className = `log-entry-level level-${lvl}`;
  lvlSpan.textContent = lvl;

  const srcSpan = document.createElement("span");
  srcSpan.className = "log-entry-source";
  srcSpan.textContent = `[${entry.source || "bridge-server"}]`;

  const msgSpan = document.createElement("span");
  msgSpan.className = "log-entry-msg";
  msgSpan.textContent = String(entry.message || "");

  row.appendChild(tsSpan);
  row.appendChild(lvlSpan);
  row.appendChild(srcSpan);
  row.appendChild(msgSpan);
  return row;
}

export function renderDevLogDrawerBody(scrollToBottom = true) {
  const body = document.getElementById("log-stream-body");
  if (!body) return;
  body.textContent = "";

  const visible = devLogBuffer.filter(_entryMatchesDevLogFilters);
  if (visible.length === 0) {
    const empty = document.createElement("div");
    empty.className = "log-empty-state";
    empty.textContent = devLogBuffer.length === 0
      ? "No runtime log entries yet."
      : "No log entries match the active level or search filter.";
    body.appendChild(empty);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const entry of visible) {
    frag.appendChild(_createDevLogRowElement(entry));
  }
  body.appendChild(frag);
  if (scrollToBottom && !devLogPaused) {
    body.scrollTop = body.scrollHeight;
  }
}

export function appendDevLogEntry(entry) {
  if (!entry || typeof entry !== "object") return;
  const eid = Number(entry.id || 0);
  if (eid > 0 && devLogBuffer.some((e) => Number(e.id || 0) === eid)) {
    return;
  }
  if (eid > devLogLastId) {
    devLogLastId = eid;
  }
  devLogBuffer.push(entry);
  if (devLogBuffer.length > DEV_LOG_MAX_BUFFER) {
    devLogBuffer = devLogBuffer.slice(devLogBuffer.length - DEV_LOG_MAX_BUFFER);
  }
  if (!devLogDrawerOpen || devLogPaused) return;

  if (_entryMatchesDevLogFilters(entry)) {
    const body = document.getElementById("log-stream-body");
    if (!body) return;
    const empty = body.querySelector(".log-empty-state");
    if (empty) empty.remove();
    body.appendChild(_createDevLogRowElement(entry));
    while (body.childElementCount > DEV_LOG_MAX_BUFFER) {
      body.firstElementChild.remove();
    }
    body.scrollTop = body.scrollHeight;
  }
}

export function _setDevLogLiveIndicator(state) {
  const dot = document.getElementById("log-drawer-live-dot");
  const title = document.getElementById("log-drawer-title");
  if (dot) {
    dot.className = `log-drawer-live-dot${state === "paused" ? " paused" : state === "offline" ? " offline" : ""}`;
  }
  if (title) {
    title.textContent = state === "paused"
      ? "Developer Logs · Paused"
      : state === "offline"
        ? "Developer Logs · Reconnecting..."
        : "Developer Logs · Live";
  }
}

export function stopDeveloperLogStream() {
  if (devLogReconnectTimer) {
    clearTimeout(devLogReconnectTimer);
    devLogReconnectTimer = null;
  }
  if (devLogStreamAbort) {
    try {
      devLogStreamAbort.abort();
    } catch { /* ignore */ }
    devLogStreamAbort = null;
  }
}

export async function startDeveloperLogStream() {
  stopDeveloperLogStream();
  if (!devLogDrawerOpen) return;

  // 1. Load buffered logs immediately so drawer is populated on open
  try {
    const initRes = await fetch(`${API_BASE}/api/logs?limit=300&compact=1`);
    if (initRes.ok) {
      const initData = await initRes.json();
      if (Array.isArray(initData.entries)) {
        devLogBuffer = initData.entries.slice(-DEV_LOG_MAX_BUFFER);
        devLogLastId = devLogBuffer.reduce((m, e) => Math.max(m, Number(e.id || 0)), devLogLastId);
        renderDevLogDrawerBody(true);
      }
    }
  } catch { /* ignore */ }

  if (!devLogDrawerOpen) return;

  // 2. Connect authenticated SSE stream via fetch ReadableStream
  const controller = new AbortController();
  devLogStreamAbort = controller;
  _setDevLogLiveIndicator(devLogPaused ? "paused" : "live");

  try {
    const streamUrl = `${API_BASE}/api/logs/stream?tail=0&after_id=${encodeURIComponent(String(devLogLastId))}`;
    const resp = await fetch(streamUrl, {
      method: "GET",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal,
    });
    if (!resp.ok || !resp.body) {
      throw new Error(`SSE stream HTTP ${resp.status}`);
    }
    await consumeSseStream(resp.body, {
      signal: controller.signal,
      shouldContinue: () => devLogDrawerOpen && !controller.signal.aborted,
      onEvent: (_evName, rawJson) => {
        if (!rawJson) return;
        try {
          const entry = JSON.parse(rawJson);
          appendDevLogEntry(entry);
        } catch { /* ignore */ }
      },
    });
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    _setDevLogLiveIndicator("offline");
  }

  if (devLogDrawerOpen && !controller.signal.aborted) {
    devLogReconnectTimer = setTimeout(() => {
      if (devLogDrawerOpen) startDeveloperLogStream();
    }, 2000);
  }
}

let devLogPreviousFocus = null;

export function openDeveloperLogDrawer(opts = {}) {
  const drawer = document.getElementById("developer-log-drawer");
  if (!drawer) return;
  if (!devLogDrawerOpen) {
    const active = document.activeElement;
    devLogPreviousFocus =
      active && active instanceof HTMLElement && !drawer.contains(active)
        ? active
        : null;
  }
  devLogDrawerOpen = true;
  const disclosureCtrl = _getDisclosureOverlayController();
  if (disclosureCtrl && disclosureCtrl.has("developer-log-drawer")) {
    disclosureCtrl.open("developer-log-drawer", {
      ...opts,
      trigger: opts.trigger || devLogPreviousFocus || undefined,
    });
  } else {
    drawer.classList.remove("hidden");
    drawer.removeAttribute("inert");
    try { drawer.inert = false; } catch { /* ignore */ }
    drawer.setAttribute("aria-hidden", "false");
    const focusTarget =
      document.getElementById("log-search-input") ||
      document.getElementById("log-close-btn");
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  }
  renderDevLogDrawerBody(true);
  startDeveloperLogStream();
}

export function closeDeveloperLogDrawer(options = {}) {
  const drawer = document.getElementById("developer-log-drawer");
  const hadFocusInside = Boolean(drawer && drawer.contains(document.activeElement));
  devLogDrawerOpen = false;
  stopDeveloperLogStream();
  const disclosureCtrl = _getDisclosureOverlayController();
  if (disclosureCtrl && disclosureCtrl.has("developer-log-drawer")) {
    disclosureCtrl.close("developer-log-drawer", {
      restoreFocus: options.restoreFocus !== false && (Boolean(options.restoreFocus) || hadFocusInside),
      _fromDevLogClose: true,
    });
    devLogPreviousFocus = null;
    return;
  }
  if (drawer) {
    drawer.classList.add("hidden");
    drawer.setAttribute("inert", "");
    try { drawer.inert = true; } catch { /* ignore */ }
    drawer.setAttribute("aria-hidden", "true");
  }
  const restoreTarget =
    (devLogPreviousFocus && devLogPreviousFocus.isConnected ? devLogPreviousFocus : null) ||
    document.getElementById("engine-ready-btn");
  devLogPreviousFocus = null;
  if (options.restoreFocus !== false && (options.restoreFocus || hadFocusInside) && restoreTarget && typeof restoreTarget.focus === "function") {
    restoreTarget.focus();
  }
}

export function toggleDeveloperLogDrawer(opts = {}) {
  if (devLogDrawerOpen) {
    closeDeveloperLogDrawer(opts);
  } else {
    openDeveloperLogDrawer(opts);
  }
}

export function setupDeveloperLogsAndHealth() {
  const engineBtn = document.getElementById("engine-ready-btn");
  const popover = document.getElementById("engine-health-popover");

  const disclosureCtrl = _getDisclosureOverlayController();
  if (disclosureCtrl) {
    disclosureCtrl.register("engine-health-popover", {
      panel: "#engine-health-popover",
      triggers: ["#engine-ready-btn"],
      hiddenClass: "hidden",
      initialFocus: "#popover-view-logs-btn",
      closeOnOutsideClick: true,
      closeOnEscape: true,
      onOpen: () => {
        refreshRuntimeDiagnosticsSummary();
      },
    });
    disclosureCtrl.register("developer-log-drawer", {
      panel: "#developer-log-drawer",
      triggers: [],
      hiddenClass: "hidden",
      initialFocus: "#log-search-input",
      restoreFocusFallback: "#engine-ready-btn",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: (_panel, opts) => {
        devLogDrawerOpen = false;
        if (!opts || !opts._fromDevLogClose) {
          stopDeveloperLogStream();
        }
      },
    });
  }

  const closePopover = (opts = {}) => {
    const ctrl = _getDisclosureOverlayController();
    if (ctrl && ctrl.has("engine-health-popover")) {
      ctrl.close("engine-health-popover", {
        restoreFocus: Boolean(opts.restoreFocus),
      });
      return;
    }
    if (popover) popover.classList.add("hidden");
    if (engineBtn) engineBtn.setAttribute("aria-expanded", "false");
  };

  if (engineBtn && popover) {
    engineBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const ctrl = _getDisclosureOverlayController();
      if (ctrl && ctrl.has("engine-health-popover")) {
        ctrl.toggle("engine-health-popover", { trigger: engineBtn });
        return;
      }
      const willOpen = popover.classList.contains("hidden");
      popover.classList.toggle("hidden", !willOpen);
      engineBtn.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) {
        refreshRuntimeDiagnosticsSummary();
      }
    });
  }

  document.getElementById("popover-open-diagnostics-btn")?.addEventListener("click", () => {
    closePopover();
    if (typeof _healthLogsHooks.navigateToSettingsDiagnostics === "function") {
      _healthLogsHooks.navigateToSettingsDiagnostics();
    }
  });

  document.getElementById("popover-view-logs-btn")?.addEventListener("click", () => {
    closePopover({ restoreFocus: false });
    openDeveloperLogDrawer({ trigger: engineBtn });
  });

  document.getElementById("popover-export-diagnostics-btn")?.addEventListener("click", () => {
    closePopover({ restoreFocus: true });
    exportDiagnosticsBundle();
  });

  document.getElementById("popover-report-issue-btn")?.addEventListener("click", () => {
    closePopover({ restoreFocus: true });
    openReportIssuePage();
  });

  // Developer Log Drawer controls
  const filterBtns = document.querySelectorAll(".log-filter-btn");
  const syncFilterPressed = () => {
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed(
        filterBtns,
        (b) => (b.getAttribute("data-log-filter") || "ALL").toUpperCase() === devLogActiveLevel
      );
    } else {
      filterBtns.forEach((b) => {
        const active = (b.getAttribute("data-log-filter") || "ALL").toUpperCase() === devLogActiveLevel;
        b.classList.toggle("active", active);
        b.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }
  };
  syncFilterPressed();
  filterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      devLogActiveLevel = (btn.getAttribute("data-log-filter") || "ALL").toUpperCase();
      syncFilterPressed();
      renderDevLogDrawerBody(true);
    });
  });

  const searchInput = document.getElementById("log-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      devLogSearchQuery = searchInput.value.trim().toLowerCase();
      renderDevLogDrawerBody(true);
    });
  }

  const pauseBtn = document.getElementById("log-pause-btn");
  if (pauseBtn) {
    const syncPausePressed = () => {
      if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
        AriaTabController.syncAriaPressed([pauseBtn], () => Boolean(devLogPaused));
      } else {
        pauseBtn.classList.toggle("active", Boolean(devLogPaused));
        pauseBtn.setAttribute("aria-pressed", devLogPaused ? "true" : "false");
      }
    };
    syncPausePressed();
    pauseBtn.addEventListener("click", () => {
      devLogPaused = !devLogPaused;
      pauseBtn.textContent = devLogPaused ? "Resume" : "Pause";
      syncPausePressed();
      _setDevLogLiveIndicator(devLogPaused ? "paused" : "live");
      if (!devLogPaused) {
        renderDevLogDrawerBody(true);
      }
    });
  }

  const copyBtn = document.getElementById("log-copy-btn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const visible = devLogBuffer.filter(_entryMatchesDevLogFilters);
      const text = visible.map((e) => `[${e.ts || ""}] [${e.level || "INFO"}] [${e.source || "bridge-server"}] ${e.message || ""}`).join("\n");
      if (!text) {
        showToast("No visible logs to copy.", "info");
        return;
      }
      try {
        await navigator.clipboard.writeText(text);
        showToast(`Copied ${visible.length} log line(s) to clipboard.`, "success");
      } catch {
        showToast("Could not copy logs to clipboard.", "warning");
      }
    });
  }

  const clearBtn = document.getElementById("log-clear-btn");
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      devLogBuffer = [];
      const body = document.getElementById("log-stream-body");
      if (body) {
        body.textContent = "";
        const cleared = document.createElement("div");
        cleared.className = "log-empty-state";
        cleared.textContent = "Log display cleared.";
        body.appendChild(cleared);
      }
    });
  }

  document.getElementById("log-close-btn")?.addEventListener("click", () => {
    closeDeveloperLogDrawer({ restoreFocus: true });
  });

  // Global keyboard shortcut: Ctrl+Shift+L (Cmd+Shift+L on macOS); Escape handled by DisclosureOverlayController
  document.addEventListener("keydown", (e) => {
    if (typeof _healthLogsHooks.shouldBlockGlobalShortcutForModal === "function" && _healthLogsHooks.shouldBlockGlobalShortcutForModal(e)) return;
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && String(e.key || "").toLowerCase() === "l") {
      e.preventDefault();
      closePopover({ restoreFocus: false });
      toggleDeveloperLogDrawer();
    }
  });
}

export function updateActiveVersionDisplay(version) {
  if (!version) return;
  const cleanV = String(version).trim().replace(/^v/, "");
  const badgeVer = document.getElementById("badge-current-version");
  const statusTitle = document.getElementById("update-status-title");
  const modalCurrVer = document.getElementById("modal-curr-ver");
  if (badgeVer) {
    badgeVer.textContent = `v${cleanV} (Installed)`;
  }
  if (
    statusTitle &&
    (statusTitle.textContent.trim() === "Checking update status..." ||
      /^HUGUR Studio v/.test(statusTitle.textContent.trim()))
  ) {
    statusTitle.textContent = `HUGUR Studio v${cleanV}`;
  }
  if (modalCurrVer) {
    modalCurrVer.textContent = `v${cleanV}`;
  }
}
