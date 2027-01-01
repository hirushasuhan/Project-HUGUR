// HUGUR Studio ES Module: api/lifecycle.js
import { refreshMemorySummaryCount } from "../chat/archiving.js";
import { isSessionGenerating, saveTurnToSessionById, showSystemNotification, syncSendButtonForActiveSession } from "../chat/bulk_select.js";
import { activeSessionId, isTemporarySession, loadSessionMessages } from "../chat/dag_branches.js";
import { activeChatJobs, finalizeCompletedChatJob, finalizeFailedChatJob } from "../chat/dispatcher.js";
import { patchSidebarGeneratingState, renderChatHistorySidebar } from "../chat/folders.js";
import {
  __set__agencyDirectoryRendered,
  _agencyDirectoryRendered,
  agencyCatalogLoaded,
  currentChatAttachments,
  getActiveModelContextWindow,
  isSkillsViewActive,
  loadAgencyCatalog,
  renderChatAttachmentsTray,
  serverContextWindow,
} from "../chat/followups.js";
import { finalizeAbortedChatJob, renderGenerationStopped, setSendButtonState } from "../chat/generation.js";
import {
  activeProjectPath,
  escapeHtml,
  pathsMatch,
  projectsData,
  updateAssistantError,
} from "../chat/renderer.js";
import {
  AriaTabController,
  SVG_ICONS,
  applyHealthStatusPayload,
  btnAttachFile,
  btnHeaderBrowseFolder,
  chatFileInput,
  chatInput,
  checkServerHealth,
  contextMentionsPopup,
  createBoundedPoller,
  ensureContainerAccessibilityEnhanced,
  headerModelSelect,
  headerProjectSelect,
  mentionAgentsPopup,
  navItems,
  slashCommandsPopup,
  tabViews,
  toastContainer,
  toggleFactcheck,
  toggleInternet,
} from "./bridge.js";
import {
  areTabFeaturesLoaded,
  callIfLoaded,
  ensureTabFeatures,
  getLoadedFeatureModule,
  invokeLazyFeature,
} from "../core/feature_loader.js";
import { applyRuntimeLifecyclePatch } from "../diagnostics/telemetry_bar.js";
import {
  applyMemoryStatusPayload,
  isLocalModelName,
  pollHeaderMemoryStatus,
  triggerActiveMemoryPolling,
  updateModelTriggerStatusBadge,
} from "../models/header_memory.js";
import { API_BASE, _visibilityListeners, invokeTauri } from "../state/store.js";
import { chatSessions } from "../chat/history_db.js";

export let _sseConnected = false;
export let chatDrafts = {};
export let currentTab = "chat";

export { invokeTauri };


// ============================================================================
// Tauri Window Lifecycle Coordinator & Multiplexed SSE Status Stream
// ============================================================================
let _tauriWindowHidden = false;

let _sseMode = "disconnected"; // "foreground" | "background" | "disconnected"
let _sseController = null;
let _sseConnectSeq = 0;
let _sseReconnectTimer = null;
let _sseBackoffMs = 1000;
let _lastStatusSnapshotAt = 0;
let _lifecycleInitialized = false;
export const _trackedSoloCoworkTasks = new Map();


export function isAppWindowHidden() {
  return Boolean(_tauriWindowHidden || document.hidden);
}

if (window.HugurPoller && typeof window.HugurPoller.configureVisibility === "function") {
  window.HugurPoller.configureVisibility({
    isHidden: isAppWindowHidden,
    useDocumentListeners: false,
  });
}

export function hasPendingBackgroundTasks() {
  const hasSoloCowork = _trackedSoloCoworkTasks.size > 0;
  const hasChatJobs = typeof activeChatJobs !== "undefined" && activeChatJobs && activeChatJobs.size > 0;
  return hasSoloCowork || hasChatJobs;
}

export function registerVisibilityListener(fn) {
  if (typeof fn === "function") {
    _visibilityListeners.add(fn);
  }
  return () => _visibilityListeners.delete(fn);
}

export function createVisibilityDomTimer(fn, intervalMs) {
  return createManagedPoller({
    name: "visibilityDomTimer",
    intervalMs,
    hiddenIntervalMs: null,
    autoStart: true,
    immediate: false,
    refreshOnVisible: true,
    run: () => fn(),
  });
}

export function createSingleFlightPoller(fn, intervalMs, opts = {}) {
  const allowWhileHidden = Boolean(opts.allowWhileHidden);
  const hiddenIntervalMs = allowWhileHidden
    ? (opts.hiddenIntervalMs || Math.max(intervalMs, 5000))
    : null;
  const managed = createManagedPoller({
    name: opts.name || "singleFlightPoller",
    intervalMs,
    hiddenIntervalMs,
    autoStart: false,
    refreshOnVisible: false,
    run: async (ctx) => {
      if (!allowWhileHidden && isAppWindowHidden()) return;
      await fn(ctx);
    },
  });

  return {
    start(immediate = false) {
      if (managed.isRunning()) return;
      if (!allowWhileHidden && isAppWindowHidden()) return;
      managed.start();
      if (immediate) {
        managed.triggerNow();
      }
    },
    stop() {
      managed.stop();
    },
    isRunning() {
      return managed.isRunning();
    },
    isInFlight() {
      return managed.isInFlight();
    },
  };
}

export const _healthFallbackPoller = createSingleFlightPoller(() => checkServerHealth(), 5000);
export const _memoryFallbackPoller = createSingleFlightPoller(() => pollHeaderMemoryStatus(), 20000);
export const _officeFallbackPoller = (() => {
  let _poller = null;
  return {
    start() {
      if (_poller && _poller.isRunning()) return;
      const officeSub = getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription;
      if (!officeSub || isAppWindowHidden()) return;
      const { runId = "", taskId = "" } = officeSub;
      let statusPath = "/api/team/status";
      if (runId) statusPath += `?run_id=${encodeURIComponent(runId)}`;
      else if (taskId) statusPath += `?task_id=${encodeURIComponent(taskId)}`;
      _poller = createBoundedPoller({
        url: statusPath,
        intervalMs: 850,
        maxConsecutiveFailures: 5,
        timeoutMs: 8000,
        stopWhenHidden: true,
        shouldRun: () => Boolean(getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription && !isAppWindowHidden()),
        onTick: (data) => {
          const curSub = getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription;
          if (!curSub || isAppWindowHidden()) {
            return true;
          }
          if (data && data.success) {
            callIfLoaded("virtual_office", "applyOfficeStatusSnapshot", data, { fromFullFetch: true });
          }
          return !getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription;
        },
        onError: (errInfo) => {
          _poller = null;
          callIfLoaded("virtual_office", "handleOfficePollingError", errInfo, runId, taskId);
        },
      });
    },
    stop() {
      if (_poller) {
        _poller.stop();
        _poller = null;
      }
    },
    isRunning() {
      return Boolean(_poller && _poller.isRunning());
    },
  };
})();
export const _updateFallbackPoller = createSingleFlightPoller(async () => {
  if (!getLoadedFeatureModule("updater_controller")?._isSoftwareUpdateActive) {
    _updateFallbackPoller.stop();
    return;
  }
  await callIfLoaded("updater_controller", "pollSoftwareUpdateProgress");
}, 1000);
export const _coworkFallbackPoller = createSingleFlightPoller(async () => {
  if (_trackedSoloCoworkTasks.size === 0) {
    _coworkFallbackPoller.stop();
    return;
  }
  try {
    const tr = await fetch(`${API_BASE}/api/cowork/tasks`);
    if (!tr.ok) return;
    const td = await tr.json();
    if (td && td.success && Array.isArray(td.tasks)) {
      for (const task of td.tasks) {
        if (task && _trackedSoloCoworkTasks.has(task.task_id)) {
          applyCoworkTaskEvent({
            task_id: task.task_id,
            status: task.status,
            title: task.title,
            task,
          });
        }
      }
    }
  } catch { /* ignore */ }
}, 2000, { allowWhileHidden: true });
export const _supervisorPoller = createSingleFlightPoller(async () => {
  await callIfLoaded("workspace_providers", "loadSupervisorRuns", { fromPoller: true });
}, 1500);

export function stopForegroundFallbackPollers() {
  _healthFallbackPoller.stop();
  _memoryFallbackPoller.stop();
  _officeFallbackPoller.stop();
  _updateFallbackPoller.stop();
}

export function stopAllFallbackPollers() {
  stopForegroundFallbackPollers();
  _coworkFallbackPoller.stop();
}

export function syncFallbackPollers() {
  if (_sseConnected) {
    stopAllFallbackPollers();
    return;
  }
  if (isAppWindowHidden()) {
    stopForegroundFallbackPollers();
    if (_trackedSoloCoworkTasks.size > 0) {
      _coworkFallbackPoller.start(false);
    } else {
      _coworkFallbackPoller.stop();
    }
    return;
  }
  // Visible and SSE unavailable -> run single-flight fallback pollers
  _healthFallbackPoller.start(false);
  _memoryFallbackPoller.start(false);
  if (getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription) {
    _officeFallbackPoller.start(false);
  } else {
    _officeFallbackPoller.stop();
  }
  if (getLoadedFeatureModule("updater_controller")?._isSoftwareUpdateActive) {
    _updateFallbackPoller.start(false);
  } else {
    _updateFallbackPoller.stop();
  }
  if (_trackedSoloCoworkTasks.size > 0) {
    _coworkFallbackPoller.start(false);
  } else {
    _coworkFallbackPoller.stop();
  }
}

export function handleMultiplexedSseEvent(evName, rawData) {
  if (!rawData) return;
  let payload;
  try {
    payload = JSON.parse(rawData);
  } catch {
    return;
  }
  if (!payload || typeof payload !== "object") return;

  if (evName === "snapshot") {
    _lastStatusSnapshotAt = Date.now();
    if (payload.health && typeof applyHealthStatusPayload === "function") applyHealthStatusPayload(payload.health);
    if (payload.memory) applyMemoryStatusPayload(payload.memory);
    if (payload.office) callIfLoaded("virtual_office", "applyOfficeStatusSnapshot", payload.office);
    if (payload.update && payload.update.download_state) {
      const ds = payload.update.download_state;
      if (getLoadedFeatureModule("updater_controller")?._isSoftwareUpdateActive || (ds.status && ds.status !== "idle")) {
        callIfLoaded("updater_controller", "applySoftwareUpdateState", ds);
      }
    }
    if (payload.cowork && Array.isArray(payload.cowork.tasks)) {
      for (const t of payload.cowork.tasks) {
        if (t && _trackedSoloCoworkTasks.has(t.task_id)) {
          applyCoworkTaskEvent({ task_id: t.task_id, status: t.status, title: t.title, task: t });
        }
      }
    }
    return;
  }

  if (evName === "health") {
    if (typeof applyHealthStatusPayload === "function") applyHealthStatusPayload(payload);
  } else if (evName === "memory") {
    applyMemoryStatusPayload(payload);
  } else if (evName === "office") {
    callIfLoaded("virtual_office", "applyOfficeStatusSnapshot", payload);
  } else if (evName === "update") {
    const ds = payload.download_state || payload;
    if (ds && typeof ds === "object") {
      callIfLoaded("updater_controller", "applySoftwareUpdateState", ds);
    }
  } else if (evName === "cowork") {
    applyCoworkTaskEvent(payload);
  } else if (evName === "chat_job") {
    applyChatJobLifecycleEvent(payload);
  }
}

export function scheduleStatusStreamReconnect(targetMode) {
  if (_sseReconnectTimer !== null) {
    clearTimeout(_sseReconnectTimer);
    _sseReconnectTimer = null;
  }
  if (targetMode === "disconnected") return;
  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) return;

  const delay = _sseBackoffMs;
  _sseBackoffMs = Math.min(15000, Math.round(_sseBackoffMs * 2));
  _sseReconnectTimer = setTimeout(() => {
    _sseReconnectTimer = null;
    const desired = isAppWindowHidden()
      ? (hasPendingBackgroundTasks() ? "background" : "disconnected")
      : "foreground";
    if (desired !== "disconnected") {
      connectStatusStream(desired, { forceReconnect: true });
    }
  }, delay);
}

export async function connectStatusStream(targetMode = "foreground", opts = {}) {
  const forceReconnect = Boolean(opts.forceReconnect);

  if (_sseReconnectTimer !== null) {
    clearTimeout(_sseReconnectTimer);
    _sseReconnectTimer = null;
  }

  if (targetMode === "disconnected") {
    _sseConnectSeq += 1;
    if (_sseController) {
      try { _sseController.abort(); } catch { /* ignore */ }
      _sseController = null;
    }
    _sseConnected = false;
    _sseMode = "disconnected";
    stopForegroundFallbackPollers();
    if (_trackedSoloCoworkTasks.size === 0) {
      _coworkFallbackPoller.stop();
    }
    return;
  }

  // Single-flight deduplication: avoid redundant connections in the same mode
  if (!forceReconnect && _sseController && _sseMode === targetMode) {
    return;
  }

  const seq = ++_sseConnectSeq;
  if (_sseController) {
    try { _sseController.abort(); } catch { /* ignore */ }
    _sseController = null;
  }

  const controller = new AbortController();
  _sseController = controller;
  _sseMode = targetMode;

  try {
    const res = await fetch(`${API_BASE}/api/events/stream?mode=${encodeURIComponent(targetMode)}`, {
      signal: controller.signal,
      headers: { Accept: "text/event-stream" },
    });

    if (seq !== _sseConnectSeq) return;

    if (!res.ok || !res.body) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
      return;
    }

    _sseConnected = true;
    _sseBackoffMs = 1000;
    stopAllFallbackPollers();

    await consumeSseStream(res.body, {
      signal: controller.signal,
      shouldContinue: () => seq === _sseConnectSeq,
      onEvent: (evName, data) => {
        handleMultiplexedSseEvent(evName, data);
      },
    });

    if (seq === _sseConnectSeq && !controller.signal.aborted) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    if (seq === _sseConnectSeq) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
    }
  }
}

export function onAppWindowHidden(source = "unknown") {
  if (typeof flushChatDrafts === "function") {
    flushChatDrafts();
  }
  if (source === "tauri") {
    _tauriWindowHidden = true;
  }
  if (window.HugurPoller && typeof window.HugurPoller.notifyVisibilityChange === "function") {
    window.HugurPoller.notifyVisibilityChange(true);
  }
  for (const fn of _visibilityListeners) {
    try { fn(true, source); } catch { /* ignore */ }
  }
  stopForegroundFallbackPollers();

  if (hasPendingBackgroundTasks()) {
    connectStatusStream("background");
  } else {
    connectStatusStream("disconnected");
  }
}

export function onAppWindowShown(source = "unknown") {
  if (source === "tauri") {
    _tauriWindowHidden = false;
  }
  if (isAppWindowHidden()) return;

  if (window.HugurPoller && typeof window.HugurPoller.notifyVisibilityChange === "function") {
    window.HugurPoller.notifyVisibilityChange(false);
  }
  for (const fn of _visibilityListeners) {
    try { fn(false, source); } catch { /* ignore */ }
  }
  _sseBackoffMs = 1000;
  const officeMod = getLoadedFeatureModule("virtual_office");
  if (officeMod && officeMod._officeRenderDirty && officeMod._lastOfficeState && typeof officeMod.isVirtualOfficeVisible === "function" && officeMod.isVirtualOfficeVisible() && typeof officeMod.flushVirtualOfficeRender === "function") {
    officeMod.flushVirtualOfficeRender({ forceWires: true });
  }
  connectStatusStream("foreground", { forceReconnect: true });
}

export function setupWindowLifecycleCoordinator() {
  if (_lifecycleInitialized) return;
  _lifecycleInitialized = true;

  // Tauri native window hide/show events (authoritative in tray mode)
  try {
    const listenFn = window.__TAURI__?.event?.listen;
    if (typeof listenFn === "function") {
      const pHide = listenFn("hugur://window-hidden", () => onAppWindowHidden("tauri"));
      if (pHide && typeof pHide.catch === "function") pHide.catch(() => {});
      const pShow = listenFn("hugur://window-shown", () => onAppWindowShown("tauri"));
      if (pShow && typeof pShow.catch === "function") pShow.catch(() => {});
    }
  } catch { /* ignore */ }

  // Browser-mode / fallback visibilitychange coordination
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      onAppWindowHidden("visibilitychange");
    } else {
      onAppWindowShown("visibilitychange");
    }
  });

  // Read-only lifecycle telemetry & synthetic test dispatch (no secrets exposed)
  window.__HUGUR_LIFECYCLE__ = Object.freeze({
    getState() {
      return {
        hidden: isAppWindowHidden(),
        tauriHidden: _tauriWindowHidden,
        sseConnected: _sseConnected,
        sseMode: _sseMode,
        lastSnapshotAt: _lastStatusSnapshotAt,
        fallbackHealthActive: _healthFallbackPoller.isRunning(),
        fallbackMemoryActive: _memoryFallbackPoller.isRunning(),
        fallbackOfficeActive: _officeFallbackPoller.isRunning(),
        fallbackUpdateActive: _updateFallbackPoller.isRunning(),
        fallbackCoworkActive: _coworkFallbackPoller.isRunning(),
        trackedSoloCoworkCount: _trackedSoloCoworkTasks.size,
      };
    },
    emitHidden(source = "tauri") {
      onAppWindowHidden(source);
    },
    emitShown(source = "tauri") {
      onAppWindowShown(source);
    },
  });

  if (isAppWindowHidden()) {
    onAppWindowHidden("startup");
  } else {
    connectStatusStream("foreground");
  }
}

export async function applyChatJobLifecycleEvent(payload) {
  if (!payload || !payload.task_id) return;
  const taskId = payload.task_id;
  const status = String(payload.status || "").toLowerCase();
  if (status !== "completed" && status !== "error" && status !== "aborted") {
    return;
  }

  const jobInfo = typeof activeChatJobs !== "undefined" ? activeChatJobs.get(taskId) : null;
  if (!jobInfo) {
    if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
      connectStatusStream("disconnected");
    }
    return;
  }
  if (jobInfo.isCompareChild) return;

  if (status === "completed") {
    if (jobInfo._finalizing) return;
    jobInfo._finalizing = true;
    try {
      const res = await fetch(`${API_BASE}/api/chat/status?task_id=${encodeURIComponent(taskId)}`);
      if (res.ok) {
        const data = await res.json();
        if (data && data.success && data.task && activeChatJobs.has(taskId)) {
          finalizeCompletedChatJob(taskId, jobInfo, data.task.result || {});
        }
      }
    } catch { /* ignore */ } finally {
      jobInfo._finalizing = false;
    }
  } else if (status === "error") {
    const errText = payload.error || "Execution error in background engine";
    if (typeof finalizeFailedChatJob === "function") {
      finalizeFailedChatJob(taskId, jobInfo, errText);
    } else {
      activeChatJobs.delete(taskId);
      const errorRecord = {
        role: "assistant",
        status: "error",
        errorText: errText,
        text: "",
        userPrompt: jobInfo.promptToSend,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      if (typeof saveTurnToSessionById === "function") {
        saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord);
      }
      if (typeof activeSessionId !== "undefined" && activeSessionId === jobInfo.targetSessionId) {
        const botMsgEl = document.getElementById(jobInfo.botMsgId);
        if (!botMsgEl) {
          const curSes = typeof chatSessions !== "undefined" ? chatSessions.find((s) => s.id === activeSessionId) : null;
          if (curSes && typeof loadSessionMessages === "function") loadSessionMessages(curSes);
        } else if (typeof updateAssistantError === "function") {
          updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend);
        }
      }
      if (typeof syncSendButtonForActiveSession === "function") {
        syncSendButtonForActiveSession();
      } else if (typeof setSendButtonState === "function") {
        setSendButtonState("idle");
      }
      if (typeof patchSidebarGeneratingState === "function") {
        patchSidebarGeneratingState(
          jobInfo.targetSessionId,
          typeof isSessionGenerating === "function" ? isSessionGenerating(jobInfo.targetSessionId) : false
        );
      } else if (typeof renderChatHistorySidebar === "function") {
        renderChatHistorySidebar();
      }
    }
  } else if (status === "aborted") {
    if (typeof finalizeAbortedChatJob === "function") {
      finalizeAbortedChatJob(jobInfo, payload);
    } else {
      activeChatJobs.delete(taskId);
      if (typeof activeSessionId !== "undefined" && activeSessionId === jobInfo.targetSessionId) {
        if (typeof renderGenerationStopped === "function") {
          renderGenerationStopped(jobInfo.botMsgId, jobInfo.promptToSend, { sessionMsgRef: jobInfo.targetMsgRef || null });
        }
      }
      if (typeof syncSendButtonForActiveSession === "function") {
        syncSendButtonForActiveSession();
      } else if (typeof setSendButtonState === "function") {
        setSendButtonState("idle");
      }
      if (typeof patchSidebarGeneratingState === "function") {
        patchSidebarGeneratingState(
          jobInfo.targetSessionId,
          typeof isSessionGenerating === "function" ? isSessionGenerating(jobInfo.targetSessionId) : false
        );
      } else if (typeof renderChatHistorySidebar === "function") {
        renderChatHistorySidebar();
      }
    }
  }

  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
    connectStatusStream("disconnected");
  }
}

export function applyCoworkTaskEvent(payload) {
  if (!payload) return;
  const taskId = payload.task_id || payload.task?.task_id;
  if (!taskId) return;
  const status = String(payload.status || payload.task?.status || "").toUpperCase();
  const tracked = _trackedSoloCoworkTasks.get(taskId);
  if (!tracked) return;

  if (status === "COMPLETED" || status === "FAILED" || status === "CANCELLED") {
    _trackedSoloCoworkTasks.delete(taskId);
    if (_trackedSoloCoworkTasks.size === 0) {
      _coworkFallbackPoller.stop();
    }
    callIfLoaded("cowork", "loadCoworkData");
    if (status === "COMPLETED") {
      showToast(`Task #${taskId} completed!`, "success", "Cowork Complete");
      showSystemNotification(
        "HUGUR Cowork: Task Completed",
        `Task #${taskId}: "${tracked.title || payload.title || taskId}" finished successfully.`
      );
    }
    if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
      connectStatusStream("disconnected");
    }
  }
}

// Tauri Window Management & Titlebar Control
export function setupDesktopTitlebar() {
  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  const titlebar = document.getElementById("desktop-titlebar");
  const winCtrls = document.getElementById("titlebar-window-controls");
  const btnMin = document.getElementById("win-btn-minimize");
  const btnMax = document.getElementById("win-btn-maximize");
  const btnClose = document.getElementById("win-btn-close");

  if (!isTauri) {
    if (winCtrls) winCtrls.style.display = "none";
    return;
  }

  // Use native OS window frame in Tauri so Windows 11 Snap Layouts & Snap Groups work natively
  document.body.classList.add("tauri-native-titlebar");

  if (btnMin) {
    btnMin.addEventListener("click", () => invokeTauri("app_window_minimize"));
  }
  if (btnMax) {
    btnMax.addEventListener("click", () => invokeTauri("app_window_toggle_maximize"));
  }
  if (btnClose) {
    btnClose.addEventListener("click", () => {
      const closeBehavior = localStorage.getItem("pai_close_behavior") || "tray";
      if (closeBehavior === "exit") {
        invokeTauri("app_window_exit");
      } else {
        invokeTauri("app_window_close");
      }
    });
  }
  if (titlebar) {
    titlebar.addEventListener("dblclick", (e) => {
      if (!e.target.closest("#titlebar-window-controls")) {
        invokeTauri("app_window_toggle_maximize");
      }
    });
  }
}

// Shared Accessible DOM Builder Helpers
let _hugurA11yIdSeq = 0;

export function _markSvgDecorativeHtml(svgHtml) {
  return String(svgHtml || "").replace(/<svg\b(?![^>]*\baria-hidden=)/gi, '<svg aria-hidden="true"');
}

export function _assertSafeA11yAttrName(name) {
  if (!/^(?:aria-[a-z][a-z0-9-]*|data-[a-z][a-z0-9-]*|id|role|name|value|tabindex|disabled|required|placeholder|autocomplete)$/i.test(name)) {
    throw new Error("Unsupported accessible DOM attribute");
  }
}

export function renderAccessibleIconButtonHtml(opts) {
  const cfg = opts || {};
  const label = String(cfg.label || "").trim();
  if (!label) {
    throw new Error("renderAccessibleIconButtonHtml requires a non-empty accessible label");
  }
  const type = escapeHtml(cfg.type || "button");
  const classAttr = cfg.className ? ` class="${escapeHtml(cfg.className)}"` : "";
  const titleAttr = ` title="${escapeHtml(cfg.title || label)}"`;
  const ariaAttr = ` aria-label="${escapeHtml(label)}"`;
  let extraAttrs = "";
  if (cfg.attrs && typeof cfg.attrs === "object") {
    for (const [k, v] of Object.entries(cfg.attrs)) {
      if (v !== undefined && v !== null) {
        _assertSafeA11yAttrName(k);
        extraAttrs += ` ${k}="${escapeHtml(String(v))}"`;
      }
    }
  }
  let inner = "";
  if (cfg.iconHtml) {
    inner = _markSvgDecorativeHtml(cfg.iconHtml);
  } else if (cfg.iconText) {
    inner = `<span aria-hidden="true">${cfg.iconText}</span>`;
  }
  return `<button type="${type}"${classAttr}${extraAttrs}${titleAttr}${ariaAttr}>${inner}</button>`;
}

export function createAccessibleIconButton(opts) {
  const cfg = opts || {};
  const label = String(cfg.label || "").trim();
  if (!label) {
    throw new Error("createAccessibleIconButton requires a non-empty accessible label");
  }
  const btn = document.createElement("button");
  btn.type = cfg.type || "button";
  if (cfg.className) btn.className = cfg.className;
  btn.title = cfg.title || label;
  btn.setAttribute("aria-label", label);
  if (cfg.attrs && typeof cfg.attrs === "object") {
    for (const [k, v] of Object.entries(cfg.attrs)) {
      if (v !== undefined && v !== null) {
        _assertSafeA11yAttrName(k);
        btn.setAttribute(k, String(v));
      }
    }
  }
  if (cfg.iconHtml) {
    btn.innerHTML = _markSvgDecorativeHtml(cfg.iconHtml);
  } else if (cfg.iconText) {
    const sym = document.createElement("span");
    sym.setAttribute("aria-hidden", "true");
    sym.innerHTML = cfg.iconText;
    btn.appendChild(sym);
  }
  if (typeof cfg.onClick === "function") {
    btn.addEventListener("click", cfg.onClick);
  }
  return btn;
}

export function createLabeledField(opts) {
  const cfg = opts || {};
  const labelText = String(cfg.label || "").trim();
  if (!labelText) {
    throw new Error("createLabeledField requires a non-empty accessible label");
  }
  _hugurA11yIdSeq += 1;
  const id = String(cfg.id || "").trim() || `${cfg.idPrefix || "hugur-field"}-${_hugurA11yIdSeq}`;
  const labelEl = document.createElement("label");
  labelEl.htmlFor = id;
  labelEl.className = cfg.labelClass || "form-label";
  labelEl.textContent = labelText;

  const tag = (cfg.controlTag || "input").toLowerCase();
  if (!["input", "select", "textarea"].includes(tag)) {
    throw new Error("Unsupported accessible form control");
  }
  const controlEl = document.createElement(tag);
  controlEl.id = id;
  if (cfg.controlClass) controlEl.className = cfg.controlClass;
  if (cfg.attrs && typeof cfg.attrs === "object") {
    for (const [k, v] of Object.entries(cfg.attrs)) {
      if (v !== undefined && v !== null) {
        _assertSafeA11yAttrName(k);
        controlEl.setAttribute(k, String(v));
      }
    }
  }
  if (tag === "select" && Array.isArray(cfg.options)) {
    cfg.options.forEach(([val, lbl]) => {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = lbl;
      if (val === cfg.selectedValue) opt.selected = true;
      controlEl.appendChild(opt);
    });
  }
  return { labelEl, controlEl };
}

window.HugurDomHelpers = {
  createAccessibleIconButton,
  renderAccessibleIconButtonHtml,
  createLabeledField,
};

// Toast Notification System
export const MAX_VISIBLE_TOASTS = 3;
export const activeToasts = new Map();

export function evictToastEntry(entry) {
  if (!entry) return;
  entry.dismissed = true;
  if (entry.dismissTimer) {
    clearTimeout(entry.dismissTimer);
    entry.dismissTimer = null;
  }
  if (entry.removeTimer) {
    clearTimeout(entry.removeTimer);
    entry.removeTimer = null;
  }
  if (activeToasts.get(entry.key) === entry) {
    activeToasts.delete(entry.key);
  }
  entry.toast.remove();
}

export function showToast(message, type = "info", title = "", duration = null, options = null) {
  const isAlert = type === "error" || type === "warning";
  const toastOpts = options && typeof options === "object" ? options : null;
  const actionLabel =
    toastOpts && typeof toastOpts.actionLabel === "string" ? toastOpts.actionLabel.trim() : "";
  const onAction =
    toastOpts && typeof toastOpts.onAction === "function" ? toastOpts.onAction : null;
  const skipLiveAnnounce = Boolean(toastOpts && toastOpts.announce === false);
  const defaultTitle = type === "success" ? "Success" :
                       type === "error" ? "Error" :
                       type === "warning" ? "Notice" : "Information";
  const resolvedTitle = title || defaultTitle;
  const resolvedMessage = String(message ?? "");
  const announceText = resolvedTitle && resolvedMessage && !resolvedMessage.toLowerCase().startsWith(String(resolvedTitle).toLowerCase())
    ? `${resolvedTitle}: ${resolvedMessage}`
    : (resolvedMessage || resolvedTitle);

  if (!skipLiveAnnounce && typeof window !== "undefined" && window.HugurA11y) {
    if (isAlert && typeof window.HugurA11y.announceAlert === "function") {
      window.HugurA11y.announceAlert(announceText);
    } else if (!isAlert && typeof window.HugurA11y.announceStatus === "function") {
      window.HugurA11y.announceStatus(announceText);
    }
  }

  if (!toastContainer) return;

  const DEFAULT_TOAST_DURATION_MS = 4000;
  const MIN_RESUME_MS = 1000;

  let autoDismissDisabled;
  try {
    autoDismissDisabled =
      typeof localStorage !== "undefined" &&
      localStorage !== null &&
      localStorage.getItem("pai_toast_auto_dismiss") === "false";
  } catch {
    autoDismissDisabled = false;
  }

  let effectiveDuration = null;
  if (!autoDismissDisabled) {
    if (duration !== null && duration !== undefined) {
      const numericDuration = Number(duration);
      effectiveDuration = Number.isFinite(numericDuration) && numericDuration > 0 ? numericDuration : null;
    } else if (type !== "error") {
      effectiveDuration = DEFAULT_TOAST_DURATION_MS;
    }
  }

  const iconSvg = type === "success" ? SVG_ICONS.check :
                  type === "error" ? SVG_ICONS.alert :
                  type === "warning" ? SVG_ICONS.alert : SVG_ICONS.info;

  const key = actionLabel && onAction
    ? `${type}|${resolvedTitle}|${resolvedMessage}|${actionLabel}|${Date.now()}`
    : `${type}|${resolvedTitle}|${resolvedMessage}`;

  const existing = activeToasts.get(key);
  if (existing && !existing.dismissed && existing.toast.isConnected) {
    existing.effectiveDuration = effectiveDuration;
    existing.remainingMs = effectiveDuration;
    if (existing.dismissTimer !== null) {
      clearTimeout(existing.dismissTimer);
      existing.dismissTimer = null;
    }
    if (effectiveDuration !== null && !existing.isHovered && !existing.isFocused) {
      existing.startTimer(effectiveDuration);
    }
    return;
  }

  while (activeToasts.size >= MAX_VISIBLE_TOASTS) {
    let victim = null;
    for (const candidate of activeToasts.values()) {
      if (candidate.type !== "error") {
        victim = candidate;
        break;
      }
    }
    if (!victim) {
      victim = activeToasts.values().next().value;
    }
    evictToastEntry(victim);
  }

  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;
  if (!skipLiveAnnounce && typeof toast.setAttribute === "function") {
    toast.setAttribute("role", isAlert ? "alert" : "status");
    toast.setAttribute("aria-atomic", "true");
  }

  const actionHtml = actionLabel && onAction
    ? `<button type="button" class="toast-action-btn">${escapeHtml(actionLabel)}</button>`
    : "";

  toast.innerHTML = `
    <div class="toast-icon" aria-hidden="true">${iconSvg}</div>
    <div class="toast-body">
      <div class="toast-title">${escapeHtml(resolvedTitle)}</div>
      <div class="toast-msg">${escapeHtml(resolvedMessage)}</div>
    </div>
    ${actionHtml}
    ${renderAccessibleIconButtonHtml({
      label: "Dismiss notification",
      title: "Dismiss",
      className: "toast-close",
      iconText: "&times;",
    })}
  `;

  const entry = {
    key,
    type,
    toast,
    dismissTimer: null,
    removeTimer: null,
    dismissed: false,
    startedAt: 0,
    effectiveDuration,
    remainingMs: effectiveDuration,
    isHovered: false,
    isFocused: false,
    dismiss: null,
    startTimer: null,
  };

  entry.dismiss = () => {
    if (entry.dismissed) return;
    entry.dismissed = true;
    if (entry.dismissTimer !== null) {
      clearTimeout(entry.dismissTimer);
      entry.dismissTimer = null;
    }
    if (activeToasts.get(key) === entry) {
      activeToasts.delete(key);
    }
    toast.classList.add("toast-hiding");
    entry.removeTimer = setTimeout(() => {
      entry.removeTimer = null;
      toast.remove();
    }, 250);
  };

  entry.startTimer = (delay) => {
    if (entry.dismissed || delay === null) return;
    entry.startedAt = Date.now();
    entry.dismissTimer = setTimeout(entry.dismiss, delay);
  };

  const pauseTimer = () => {
    if (entry.dismissTimer !== null) {
      clearTimeout(entry.dismissTimer);
      entry.dismissTimer = null;
      const elapsed = Math.max(0, Date.now() - entry.startedAt);
      entry.remainingMs = Math.max(0, entry.remainingMs - elapsed);
    }
  };

  const resumeTimer = () => {
    if (
      entry.dismissed ||
      entry.isHovered ||
      entry.isFocused ||
      entry.remainingMs === null ||
      entry.dismissTimer !== null
    ) {
      return;
    }
    const minResume = Math.min(MIN_RESUME_MS, entry.effectiveDuration);
    const delay = Math.max(entry.remainingMs, minResume);
    entry.remainingMs = delay;
    entry.startTimer(delay);
  };

  const actionBtn = toast.querySelector(".toast-action-btn");
  if (actionBtn && onAction) {
    actionBtn.addEventListener("click", () => {
      entry.dismiss();
      try {
        onAction();
      } catch (err) {
        console.warn("Toast action callback failed:", err);
      }
    });
  }

  const closeBtn = toast.querySelector(".toast-close");
  if (closeBtn) {
    closeBtn.addEventListener("click", entry.dismiss);
  }

  if (typeof toast.addEventListener === "function") {
    toast.addEventListener("mouseenter", () => {
      entry.isHovered = true;
      pauseTimer();
    });

    toast.addEventListener("mouseleave", () => {
      entry.isHovered = false;
      resumeTimer();
    });

    toast.addEventListener("focusin", () => {
      entry.isFocused = true;
      pauseTimer();
    });

    toast.addEventListener("focusout", (event) => {
      if (event && event.relatedTarget && toast.contains(event.relatedTarget)) {
        return;
      }
      entry.isFocused = false;
      resumeTimer();
    });

    toast.addEventListener("keydown", (event) => {
      if (event && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        entry.dismiss();
      }
    });
  }

  activeToasts.set(key, entry);
  toastContainer.appendChild(toast);
  if (effectiveDuration !== null) {
    entry.startTimer(effectiveDuration);
  }
}

// 1. Navigation & Global Controls
export function toggleSidebarCollapse(forceState = null) {
  const sidebar = document.getElementById("app-sidebar") || document.querySelector(".sidebar");
  if (!sidebar) return;
  const shouldCollapse = forceState !== null ? Boolean(forceState) : !sidebar.classList.contains("collapsed");
  sidebar.classList.toggle("collapsed", shouldCollapse);
  document.body.classList.toggle("sidebar-collapsed", shouldCollapse);
  const toggleBtn = document.getElementById("btn-toggle-sidebar");
  if (toggleBtn) {
    toggleBtn.title = shouldCollapse ? "Expand Sidebar (Ctrl+B)" : "Collapse Sidebar (Ctrl+B)";
    toggleBtn.setAttribute("aria-expanded", String(!shouldCollapse));
  }
  localStorage.setItem("pai_sidebar_collapsed", shouldCollapse ? "true" : "false");
}

export function setupNavigation() {
  const savedCollapsed = localStorage.getItem("pai_sidebar_collapsed") === "true";
  if (savedCollapsed) {
    toggleSidebarCollapse(true);
  }
  const btnToggleSidebar = document.getElementById("btn-toggle-sidebar");
  if (btnToggleSidebar && !btnToggleSidebar._wired) {
    btnToggleSidebar._wired = true;
    btnToggleSidebar.addEventListener("click", () => toggleSidebarCollapse());
  }

  navItems.forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      switchTab(tab);
    });
  });

  headerModelSelect.addEventListener("change", async (e) => {
    const selected = e.target.value;
    const _callLoaded = (feat, fn, ...args) =>
      typeof callIfLoaded === "function"
        ? callIfLoaded(feat, fn, ...args)
        : (typeof globalThis[fn] === "function" ? globalThis[fn](...args) : undefined);
    const _getMod = (feat) =>
      typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule(feat) : null;
    const _clearPreset = () => {
      const _presetsMod = _getMod("presets");
      if (_presetsMod && typeof _presetsMod.clearActivePreset === "function") {
        _presetsMod.clearActivePreset({ skipRepopulate: true });
      } else if (typeof globalThis.clearActivePreset === "function") {
        globalThis.clearActivePreset({ skipRepopulate: true });
      } else {
        try {
          localStorage.removeItem("hugur_active_preset_id");
        } catch { /* ignore */ }
        if ("activePresetId" in globalThis) {
          globalThis.activePresetId = "";
        }
      }
    };
    _clearPreset();
    const isOffline = Boolean(typeof toggleInternet !== "undefined" && toggleInternet && !toggleInternet.checked);
    const selectedOpt = Array.from(headerModelSelect.options || []).find((opt) => opt.value === selected);
    const cloudProviders = (typeof window !== "undefined" && Array.isArray(window.__cloudProviders)) ? window.__cloudProviders : [];
    const configuredCloud = (typeof window !== "undefined" && Array.isArray(window.__configuredCloudModels)) ? window.__configuredCloudModels : [];
    const isCloudModel = cloudProviders.some((p) => Array.isArray(p.models) && p.models.includes(selected))
      || configuredCloud.some((cm) => cm && cm.model_name === selected);
    if (isOffline && (isCloudModel || Boolean(selectedOpt && selectedOpt.disabled))) {
      headerModelSelect.value = _getMod("hardware_fit")?.activeModel || globalThis.activeModel || "auto";
      showToast("Cloud models are disabled while Offline Air-Gap Mode is active.", "warning", "Offline Mode");
      return;
    }
    const shouldPreload = typeof isLocalModelName === "function" ? isLocalModelName(selected) : false;
    try {
      if (shouldPreload) {
        _callLoaded("hardware_fit", "__set__pendingPreloadModel", selected);
        if (typeof updateModelTriggerStatusBadge === "function") updateModelTriggerStatusBadge();
      } else {
        _callLoaded("hardware_fit", "__set__pendingPreloadModel", null);
      }
      const res = await fetch(`${API_BASE}/api/models/switch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: selected, preload: shouldPreload }),
      });
      const data = await res.json();
      if (data.success) {
        _clearPreset();
        const _hwMod = _getMod("hardware_fit");
        if (typeof _hwMod?.syncActiveModelAcrossViews === "function") {
          _hwMod.syncActiveModelAcrossViews(selected);
        } else if (typeof globalThis.syncActiveModelAcrossViews === "function") {
          globalThis.syncActiveModelAcrossViews(selected);
        } else {
          if (typeof _hwMod?.__set_activeModel === "function") {
            _hwMod.__set_activeModel(selected);
          } else {
            globalThis.activeModel = selected;
          }
          document.querySelectorAll(".phub-model-pill").forEach((pill) => {
            const isMatch = pill.getAttribute("data-model") === selected;
            pill.classList.toggle("active", isMatch);
            pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
          });
        }
        _callLoaded("hardware_fit", "updateTriggerLabel", selected);
        updateChatPlaceholderForActiveModel();
        _callLoaded("hardware_fit", "updateVirtualModelsBarActive", selected);
        if (data.lifecycle && typeof applyRuntimeLifecyclePatch === "function") {
          applyRuntimeLifecyclePatch(data.lifecycle);
        }
        if (data.preloading) {
          _callLoaded("hardware_fit", "__set__pendingPreloadModel", data.loading_model || selected);
          if (typeof updateModelTriggerStatusBadge === "function") updateModelTriggerStatusBadge();
          if (typeof triggerActiveMemoryPolling === "function") triggerActiveMemoryPolling(true);
          showToast(`Loading ${selected} into GPU memory...`, "info", "Preloading Model");
        } else {
          _callLoaded("hardware_fit", "__set__pendingPreloadModel", null);
          if (typeof updateModelTriggerStatusBadge === "function") updateModelTriggerStatusBadge();
          showToast(`Switched active model to ${selected}`, "success", "Model Changed");
        }
      } else {
        _callLoaded("hardware_fit", "__set__pendingPreloadModel", null);
        if (typeof updateModelTriggerStatusBadge === "function") updateModelTriggerStatusBadge();
      }
    } catch (err) {
      _callLoaded("hardware_fit", "__set__pendingPreloadModel", null);
      if (typeof updateModelTriggerStatusBadge === "function") updateModelTriggerStatusBadge();
      console.error("Failed to switch model:", err);
      showToast(`Failed to switch model: ${err.message}`, "error");
    }
  });

  headerProjectSelect.addEventListener("change", async (e) => {
    const selectedPath = e.target.value;
    const syncHeaderProjectSelection = () => {
      for (let i = 0; i < headerProjectSelect.options.length; i++) {
        if (pathsMatch(headerProjectSelect.options[i].value, activeProjectPath)) {
          headerProjectSelect.selectedIndex = i;
          break;
        }
      }
    };
    if (selectedPath === "__NEW_PROJECT__") {
      syncHeaderProjectSelection();
      await invokeLazyFeature("workspace_providers", "browseAndActivateProjectFolder");
      return;
    }
    if (pathsMatch(selectedPath, activeProjectPath)) {
      return;
    }
    const activated = await invokeLazyFeature("workspace_providers", "activateProject", selectedPath);
    if (!activated) {
      syncHeaderProjectSelection();
    }
  });

  const btnHeaderClearProj = document.getElementById("btn-header-clear-project");
  if (btnHeaderClearProj) {
    btnHeaderClearProj.addEventListener("click", async () => {
      btnHeaderClearProj.disabled = true;
      try {
        await invokeLazyFeature("workspace_providers", "activateProject", "");
      } finally {
        btnHeaderClearProj.disabled = false;
      }
    });
  }

  btnHeaderBrowseFolder.addEventListener("click", async () => {
    btnHeaderBrowseFolder.disabled = true;
    try {
      await invokeLazyFeature("workspace_providers", "browseAndActivateProjectFolder");
    } finally {
      btnHeaderBrowseFolder.disabled = false;
    }
  });

  initOnlineConsentModal();

  const btnComposerPrivacyAction = document.getElementById("btn-composer-privacy-action");
  if (btnComposerPrivacyAction) {
    btnComposerPrivacyAction.addEventListener("click", async () => {
      const isOnline = isInternetOnline();
      if (!isOnline) {
        openOnlineConsentModal("internet");
      } else {
        await applyInternetState(false);
      }
    });
  }

  toggleInternet.addEventListener("change", async (e) => {
    const val = e.target.checked;
    if (!val) {
      // One-click immediate switch to Offline Air-Gap with no blocking modal
      await applyInternetState(false);
      return;
    }
    // Opting in to Online mode: require explicit outbound consent disclosure first
    e.preventDefault();
    toggleInternet.checked = false;
    callIfLoaded("hardware_fit", "syncChatOptionsUI");
    openOnlineConsentModal("internet");
  });

  toggleFactcheck.addEventListener("change", async (e) => {
    const val = e.target.checked;
    if (val) {
      // Opting in to Fact-Check: require explicit outbound consent disclosure first
      e.preventDefault();
      toggleFactcheck.checked = false;
      callIfLoaded("hardware_fit", "syncChatOptionsUI");
      if (!isInternetOnline()) {
        openOnlineConsentModal("factcheck_and_internet");
      } else {
        openOnlineConsentModal("factcheck");
      }
      return;
    }
    // Disabling Fact-Check executes immediately with no modal
    await applyFactcheckState(false);
  });

  // Start fail-closed in Local-Only state until /api/status syncs persisted backend state
  updateInternetUIState(false, null, false);
}

 // "internet" | "factcheck" | "factcheck_and_internet"
export let pendingOnlineConsentMode = null;
let pendingOnlineConsentOptions = null; // { onConfirm?: () => void|Promise<void>, onCancel?: () => void }
let _onlineConsentModalBound = false;

export function isInternetOnline() {
  return Boolean(toggleInternet && toggleInternet.checked);
}

export function isCloudModelName(modelName) {
  if (!modelName) return false;
  const cloudProviders = window.__cloudProviders || [];
  for (const p of cloudProviders) {
    if (Array.isArray(p.models) && p.models.includes(modelName)) return true;
  }
  const configured = window.__configuredCloudModels || [];
  for (const cm of configured) {
    if (cm && cm.model_name === modelName) return true;
  }
  return false;
}

export function closeOnlineConsentModal() {
  const onlineConsentModal = document.getElementById("online-consent-modal");
  if (onlineConsentModal) onlineConsentModal.classList.add("hidden");
  pendingOnlineConsentMode = null;
  pendingOnlineConsentOptions = null;
  if (typeof callIfLoaded === "function") {
    callIfLoaded("workspace_providers", "__set_pendingZeroKeyPreset", null);
  } else {
    globalThis.pendingZeroKeyPreset = null;
  }
}

export function openOnlineConsentModal(mode, options) {
  const onlineConsentModal = document.getElementById("online-consent-modal");
  const onlineConsentTitle = document.getElementById("online-consent-title");
  const onlineConsentLead = document.getElementById("online-consent-lead");
  const btnCancelOnlineConsent = document.getElementById("btn-cancel-online-consent-modal");
  const btnConfirmOnlineConsent = document.getElementById("btn-confirm-online-consent-modal");

  pendingOnlineConsentMode = mode || "internet";
  pendingOnlineConsentOptions = options && typeof options === "object" ? options : null;
  const _wpMod = typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("workspace_providers") : null;
  const _zeroKeyPresets = Array.isArray(_wpMod?.ZERO_KEY_CLOUD_PRESETS)
    ? _wpMod.ZERO_KEY_CLOUD_PRESETS
    : (Array.isArray(globalThis.ZERO_KEY_CLOUD_PRESETS) ? globalThis.ZERO_KEY_CLOUD_PRESETS : null);
  const _defaultZeroKeyPreset = Array.isArray(_zeroKeyPresets) ? _zeroKeyPresets[0] : null;
  const _nextZeroKeyPreset = pendingOnlineConsentMode === "zero_key_cloud"
    ? ((options && options.preset) ||
        (options && options.model_name ? options : null) ||
        _defaultZeroKeyPreset)
    : null;
  if (typeof callIfLoaded === "function") {
    callIfLoaded("workspace_providers", "__set_pendingZeroKeyPreset", _nextZeroKeyPreset);
  } else {
    globalThis.pendingZeroKeyPreset = _nextZeroKeyPreset;
  }

  if (onlineConsentTitle && onlineConsentLead && btnConfirmOnlineConsent && btnCancelOnlineConsent) {
    if (pendingOnlineConsentMode === "factcheck") {
      onlineConsentTitle.textContent = "Enable Live Fact-Checking?";
      onlineConsentLead.textContent =
        "Enabling Fact-Check sends up to 3 factual sentences from every model reply to external web APIs (Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv) for claim verification.";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Fact-Check";
    } else if (pendingOnlineConsentMode === "factcheck_and_internet") {
      onlineConsentTitle.textContent = "Enable Online Mode & Fact-Checking?";
      onlineConsentLead.textContent =
        "Fact-Checking requires Online mode. Confirming sends chat prompts and up to 3 sentences from every model reply to external web APIs (Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv).";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Online & Fact-Check";
    } else if (pendingOnlineConsentMode === "zero_key_cloud") {
      const providerLabel = (_nextZeroKeyPreset && _nextZeroKeyPreset.name) || "Zero-Key Cloud";
      onlineConsentTitle.textContent = "Enable Online Mode for Zero-Key Cloud?";
      onlineConsentLead.textContent =
        `Enabling Online mode allows HUGUR Studio to send chat prompts to external zero-key cloud providers (such as ${providerLabel}) until local Ollama is installed.`;
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Online & Zero-Key Cloud";
    } else {
      onlineConsentTitle.textContent = "Enable Online Web Grounding?";
      onlineConsentLead.textContent =
        "Enabling Online mode allows HUGUR Studio to send chat prompts (and model replies when Fact-Check is enabled) to external web APIs for live grounding and verification.";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Online Mode";
    }
  }
  if (onlineConsentModal) {
    onlineConsentModal.classList.remove("hidden");
  }
}

export function handleOnlineConsentCancel() {
  const mode = pendingOnlineConsentMode;
  const opts = pendingOnlineConsentOptions;
  closeOnlineConsentModal();
  if (mode === "internet" || mode === "factcheck_and_internet" || mode === "zero_key_cloud") {
    if (toggleInternet) toggleInternet.checked = false;
  }
  if (mode === "factcheck" || mode === "factcheck_and_internet") {
    if (toggleFactcheck) toggleFactcheck.checked = false;
  }
  updateComposerPrivacyBar(
    Boolean(toggleInternet && toggleInternet.checked),
    Boolean(toggleFactcheck && toggleFactcheck.checked)
  );
  if (typeof callIfLoaded === "function") {
    callIfLoaded("hardware_fit", "syncChatOptionsUI");
    callIfLoaded("workspace_providers", "updateZeroKeySetupBanner");
  } else {
    if (typeof globalThis.syncChatOptionsUI === "function") globalThis.syncChatOptionsUI();
    if (typeof globalThis.updateZeroKeySetupBanner === "function") globalThis.updateZeroKeySetupBanner();
  }
  if (opts && typeof opts.onCancel === "function") {
    opts.onCancel();
  }
}

export async function handleOnlineConsentConfirm() {
  const mode = pendingOnlineConsentMode;
  const opts = pendingOnlineConsentOptions;
  const presetToActivate =
    (typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("workspace_providers")?.pendingZeroKeyPreset : null) ||
    globalThis.pendingZeroKeyPreset ||
    null;
  closeOnlineConsentModal();
  let confirmedOk = false;
  if (mode === "internet") {
    confirmedOk = await applyInternetState(true);
  } else if (mode === "factcheck") {
    confirmedOk = await applyFactcheckState(true);
  } else if (mode === "factcheck_and_internet") {
    const onlineOk = await applyInternetState(true);
    if (onlineOk) {
      confirmedOk = await applyFactcheckState(true);
    }
  } else if (mode === "zero_key_cloud") {
    confirmedOk = await applyInternetState(true);
    if (confirmedOk && presetToActivate) {
      if (typeof invokeLazyFeature === "function") {
        await invokeLazyFeature("workspace_providers", "activateZeroKeyPreset", presetToActivate, { silent: false });
      } else if (typeof globalThis.activateZeroKeyPreset === "function") {
        await globalThis.activateZeroKeyPreset(presetToActivate, { silent: false });
      }
    }
  }
  if (confirmedOk && opts && typeof opts.onConfirm === "function") {
    await opts.onConfirm();
  }
}

export function initOnlineConsentModal() {
  if (_onlineConsentModalBound) return;
  _onlineConsentModalBound = true;
  const wpMod = typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("workspace_providers") : null;
  if (wpMod && typeof wpMod.__set_openOnlineConsentModalFn === "function") {
    wpMod.__set_openOnlineConsentModalFn(openOnlineConsentModal);
  }
  globalThis.openOnlineConsentModalFn = openOnlineConsentModal;
  const btnCancelOnlineConsent = document.getElementById("btn-cancel-online-consent-modal");
  const btnCloseOnlineConsent = document.getElementById("btn-close-online-consent-modal");
  const btnConfirmOnlineConsent = document.getElementById("btn-confirm-online-consent-modal");
  const btnCloudEnableOnline = document.getElementById("btn-cloud-enable-online");

  if (btnCancelOnlineConsent) {
    btnCancelOnlineConsent.addEventListener("click", handleOnlineConsentCancel);
  }
  if (btnCloseOnlineConsent) {
    btnCloseOnlineConsent.addEventListener("click", handleOnlineConsentCancel);
  }
  if (btnConfirmOnlineConsent) {
    btnConfirmOnlineConsent.addEventListener("click", handleOnlineConsentConfirm);
  }
  if (btnCloudEnableOnline) {
    btnCloudEnableOnline.addEventListener("click", () => openOnlineConsentModal("internet"));
  }
}

export async function applyFactcheckState(val) {
  try {
    const res = await fetch(`${API_BASE}/api/settings/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "factcheck", value: Boolean(val) }),
    });
    const data = await res.json();
    const isFactcheckNow = data.factcheck_enabled !== undefined ? Boolean(data.factcheck_enabled) : Boolean(val && data.success);
    if (toggleFactcheck) toggleFactcheck.checked = isFactcheckNow;
    const isOnlineNow = Boolean(toggleInternet && toggleInternet.checked);
    updateComposerPrivacyBar(isOnlineNow, isFactcheckNow);
    if (typeof callIfLoaded === "function") {
      callIfLoaded("hardware_fit", "syncChatOptionsUI");
    } else if (typeof globalThis.syncChatOptionsUI === "function") {
      globalThis.syncChatOptionsUI();
    }
    if (data.success) {
      showToast(`Live Fact-Checking engine ${isFactcheckNow ? "enabled" : "disabled"}`, "info");
      if (typeof getLoadedFeatureModule === "function") {
        getLoadedFeatureModule("virtual_office")?.invalidateSkillsCache();
      } else if (typeof globalThis.invalidateSkillsCache === "function") {
        globalThis.invalidateSkillsCache();
      }
    } else if (data.error) {
      showToast(data.error, "warning", "Offline Mode");
    }
    return Boolean(data.success);
  } catch (err) {
    console.error("Factcheck toggle error:", err);
    showToast(`Failed to update fact-check settings: ${err.message}`, "error");
    return false;
  }
}

export async function applyInternetState(val) {
  try {
    const res = await fetch(`${API_BASE}/api/settings/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "internet", value: val }),
    });
    const data = await res.json();
    const isNowOnline = data.internet_enabled !== undefined ? Boolean(data.internet_enabled) : Boolean(val);
    const isFactcheckNow = data.factcheck_enabled !== undefined ? Boolean(data.factcheck_enabled) : false;
    if (toggleInternet) toggleInternet.checked = isNowOnline;

    updateInternetUIState(isNowOnline, data.active_model, isFactcheckNow);
    if (typeof callIfLoaded === "function") {
      callIfLoaded("hardware_fit", "syncChatOptionsUI");
    } else if (typeof globalThis.syncChatOptionsUI === "function") {
      globalThis.syncChatOptionsUI();
    }

    if (isNowOnline) {
      showToast("Real-Time Internet grounding and cloud models enabled.", "info", "Internet Online");
    } else {
      showToast("Complete Offline Air-Gap active. Cloud APIs and web services disabled.", "warning", "Air-Gap Offline");
      if (data.switched_to_local && data.active_model) {
        showToast(`Switched active model to local "${data.active_model}" for offline operation.`, "info", "Local Model Active");
      }
    }
    if (typeof getLoadedFeatureModule === "function") {
      getLoadedFeatureModule("virtual_office")?.invalidateSkillsCache();
    } else if (typeof globalThis.invalidateSkillsCache === "function") {
      globalThis.invalidateSkillsCache();
    }
    return isNowOnline;
  } catch (err) {
    console.error("Internet toggle error:", err);
    showToast(`Failed to update internet settings: ${err.message}`, "error");
    return false;
  }
}

export function updateComposerPrivacyBar(isOnline, isFactcheck) {
  const bar = document.getElementById("composer-privacy-bar");
  const textEl = document.getElementById("composer-privacy-text");
  const actionBtn = document.getElementById("btn-composer-privacy-action");
  const iconLocal = document.getElementById("composer-privacy-icon-local");
  const iconOnline = document.getElementById("composer-privacy-icon-online");
  const online = Boolean(isOnline);
  const factcheck = Boolean(online && isFactcheck);

  if (bar) {
    bar.classList.toggle("is-local-only", !online);
    bar.classList.toggle("is-online", online);
    const setupBanner = document.getElementById("zero-key-setup-banner");
    const setupVisible = Boolean(setupBanner && !setupBanner.classList.contains("hidden"));
    bar.classList.toggle("hidden", setupVisible);
    bar.setAttribute("aria-hidden", setupVisible ? "true" : "false");
  }
  if (iconLocal) iconLocal.classList.toggle("hidden", online);
  if (iconOnline) iconOnline.classList.toggle("hidden", !online);
  if (textEl) {
    if (!online) {
      textEl.textContent = "Local-Only · Prompts stay on device";
    } else if (factcheck) {
      textEl.textContent = "Online + Fact-Check · Prompts and replies sent to web APIs";
    } else {
      textEl.textContent = "Online · Prompts sent to web APIs";
    }
  }
  if (actionBtn) {
    actionBtn.textContent = online ? "Go Offline" : "Enable Online...";
    actionBtn.title = online
      ? "Switch immediately to Local-Only Air-Gap mode"
      : "Review outbound web disclosure and enable Online mode";
  }
}

export function updateInternetUIState(isOnline, switchedModel, isFactcheck) {
  const effectiveFactcheck = isFactcheck !== undefined
    ? Boolean(isOnline && isFactcheck)
    : Boolean(isOnline && toggleFactcheck && toggleFactcheck.checked);

  // 1. Factcheck toggle (keep clickable while offline so clicking opens combined consent modal)
  if (toggleFactcheck) {
    toggleFactcheck.disabled = false;
    const lbl = toggleFactcheck.closest("label");
    if (!isOnline) {
      toggleFactcheck.checked = false;
      if (lbl) {
        lbl.classList.add("is-offline-dependent");
        lbl.style.opacity = "";
        lbl.title = "Requires Online mode — click to review privacy disclosure and enable Online & Fact-Check";
      }
    } else {
      if (isFactcheck !== undefined) {
        toggleFactcheck.checked = effectiveFactcheck;
      }
      if (lbl) {
        lbl.classList.remove("is-offline-dependent");
        lbl.style.opacity = "";
        lbl.title = "Toggle real-time fact-checking & citation verification";
      }
    }
  }
  callIfLoaded("hardware_fit", "syncChatOptionsUI");

  // 1b. Composer outbound privacy status strip
  updateComposerPrivacyBar(isOnline, effectiveFactcheck);

  // 1c. Cloud AI offline status banner
  const cloudOfflineBanner = document.getElementById("cloud-offline-banner");
  if (cloudOfflineBanner) {
    cloudOfflineBanner.classList.toggle("hidden", Boolean(isOnline));
  }

  // 2. Update Model dropdown and switch away from cloud models if offline
  const _hwMod = getLoadedFeatureModule("hardware_fit");
  if (switchedModel) {
    callIfLoaded("hardware_fit", "__set_activeModel", switchedModel);
  } else if (!isOnline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));

    if (allCloudModels.includes(_hwMod?.activeModel)) {
      const local = (_hwMod?.availableModels || []).find(m => m.name && !allCloudModels.includes(m.name));
      if (local) {
        callIfLoaded("hardware_fit", "__set_activeModel", local.name);
      } else {
        callIfLoaded("hardware_fit", "__set_activeModel", "auto");
      }
    }
  }

  if (typeof _hwMod?.populateModelSelectors === "function" && Array.isArray(_hwMod?.availableModels)) {
    _hwMod.populateModelSelectors(_hwMod.availableModels);
  }
  const _preflightData = getLoadedFeatureModule("workspace_providers")?.latestPreflightData;
  if (_preflightData && _preflightData.cloud) {
    _preflightData.cloud.internet_enabled = Boolean(isOnline);
  }
  callIfLoaded("workspace_providers", "updateZeroKeySetupBanner");
  if (window.__lastTeamRosterState) {
    callIfLoaded("virtual_office", "renderTeamRoster", window.__lastTeamRosterState.roster, window.__lastTeamRosterState.availableModels);
  }
  if (Array.isArray(window.__cloudProviders) && window.__cloudProviders.length > 0) {
    callIfLoaded("workspace_providers", "renderCloudProvidersHub", window.__cloudProviders, getLoadedFeatureModule("hardware_fit")?.activeModel || "", window.__cloudHealth);
  }
}

export function isLabEnabled(labKey) {
  return localStorage.getItem(`hugur_lab_${labKey}`) === "true";
}

export function switchTab(tab) {
  callIfLoaded("hardware_fit", "closeChatOptionsPopover");
  let requestedSupervisorMode = false;
  if (tab === "search") {
    tab = "chat";
    showToast("Use /web <query> in Chat or enable the Internet toggle for live web grounding.", "info", "Web Grounding");
  } else if (tab === "humanizer" || tab === "tools") {
    if (!isLabEnabled("humanizer")) {
      tab = "settings";
      Promise.resolve(
        invokeLazyFeature("preflight_runtime", "switchSettingsCategoryTab", "integrations")
      ).catch((err) => {
        console.warn("[lifecycle] Failed to switch settings tab to integrations:", err);
      });
      showToast("Enable Humanizer & AI Detector under Settings → Labs & Optional Modules.", "info", "Labs Module");
    } else {
      tab = "tools";
    }
  }
  if (tab === "antigravity" || tab === "supervisor") {
    tab = "cowork";
    requestedSupervisorMode = true;
  } else if (tab === "team") {
    tab = "cowork";
  }
  currentTab = tab;

  const tabNames = {
    chat: "Chat & Reasoning",
    cowork: "HUGUR Cowork & AI Team Workstation",
    projects: "Project Workspaces",
    skills: "Plugins & MCPs",
    models: "Models & Hardware",
    cloud: "Cloud Models",
    tools: "Labs › Humanizer & AI Detector",
    team: "HUGUR Cowork & AI Team Workstation",
    developer: "Developer",
    settings: "Settings & System"
  };
  const viewBreadcrumb = document.getElementById("current-view-name");
  if (viewBreadcrumb) {
    viewBreadcrumb.textContent = tabNames[tab] || tab;
  }

  AriaTabController.syncAriaCurrent(
    navItems,
    (btn) => btn.getAttribute("data-tab") === tab || (tab === "cowork" && btn.getAttribute("data-tab") === "team"),
    "page"
  );

  tabViews.forEach((view) => {
    if (view.id === `view-${tab}`) {
      view.classList.add("active");
      if (typeof ensureContainerAccessibilityEnhanced === "function") {
        ensureContainerAccessibilityEnhanced(view);
      }
    } else {
      view.classList.remove("active");
    }
  });

  if (tab !== "projects") {
    callIfLoaded("workspace_providers", "setProjectsWorkspacesDrawerOpen", false, { restoreFocus: false });
  }
  if (tab !== "developer") {
    callIfLoaded("local_server", "onLeaveDeveloperTab");
  }

  const runTabActivation = () => {
    if (currentTab !== tab) return;
    if (tab === "models") {
      callIfLoaded("hardware_fit", "loadInstalledModels", { forceFit: false });
      const activeHubTab = (getLoadedFeatureModule("model_hub")?._hubState?.activeTab) || "discover";
      if (activeHubTab === "local") {
        callIfLoaded("model_hub", "loadHubWatchFolders");
      } else if (activeHubTab === "queue") {
        callIfLoaded("model_hub", "loadHubQueue");
      } else {
        callIfLoaded("model_hub", "loadHubSearch");
      }
    }
    if (tab === "cloud") {
      callIfLoaded("workspace_providers", "loadCloudModels");
    }
    if (tab === "projects") {
      callIfLoaded("workspace_providers", "setupProjects");
      Promise.resolve(callIfLoaded("workspace_providers", "loadProjects")).then(() => {
        const viewProjects = document.getElementById("view-projects");
        if (!viewProjects || !viewProjects.classList.contains("active")) return;
        const savedList = Array.isArray(projectsData.projects) ? projectsData.projects : [];
        if (!activeProjectPath && savedList.length === 0) {
          callIfLoaded("workspace_providers", "setProjectsWorkspacesDrawerOpen", true, { focus: false, inertBackground: false });
          showToast("Select a project folder to browse files and enable AI Team features.", "info", "Workspace Setup");
        }
      });
    }
    if (tab === "team" || tab === "cowork") {
      callIfLoaded("cowork", "loadCoworkData");
      callIfLoaded("virtual_office", "loadTeamRoster");
      if (typeof window.populateCoworkRunComposerSelectors === "function") {
        window.populateCoworkRunComposerSelectors();
      }
      if (requestedSupervisorMode && typeof window.setCoworkRunMode === "function") {
        window.switchCoworkSubnav?.("sessions");
        window.setCoworkRunMode("supervisor");
      }
      const officeMod = getLoadedFeatureModule("virtual_office");
      if (
        officeMod &&
        officeMod._officeRenderDirty &&
        officeMod._lastOfficeState &&
        typeof officeMod.isVirtualOfficeVisible === "function" &&
        officeMod.isVirtualOfficeVisible() &&
        typeof officeMod.flushVirtualOfficeRender === "function"
      ) {
        officeMod.flushVirtualOfficeRender({ forceWires: true });
      }
    }
    if (tab === "skills") {
      const voMod = getLoadedFeatureModule("virtual_office");
      voMod?.loadSkills(false);
      loadAgencyCatalog(false).then(() => {
        if (agencyCatalogLoaded && isSkillsViewActive() && !_agencyDirectoryRendered) {
          const officeMod = getLoadedFeatureModule("virtual_office");
          officeMod?.renderAgencyDivisionOptions();
          officeMod?.renderAgencyDirectory();
          __set__agencyDirectoryRendered(true);
        }
      });
      voMod?.loadMcpServers();
    }
    if (tab === "tools") {
      if (typeof window._refreshHumanizerStatus === "function") {
        window._refreshHumanizerStatus();
      }
      setTimeout(() => document.getElementById("humanizer-input-text")?.focus(), 50);
    }
    if (tab === "settings") {
      callIfLoaded("workspace_providers", "loadSystemCapabilities");
      callIfLoaded("workspace_providers", "loadDoctorTelemetry");
      if (typeof refreshMemorySummaryCount === "function") {
        refreshMemorySummaryCount();
      }
      callIfLoaded("preflight_runtime", "initRuntimeDiagnosticsConsole");
      callIfLoaded("preflight_runtime", "refreshRuntimeDiagnostics", { includeCounts: true });
    }
    if (tab === "developer") {
      callIfLoaded("local_server", "onEnterDeveloperTab");
    }
  };

  if (tab === "chat" || typeof ensureTabFeatures !== "function" || areTabFeaturesLoaded(tab)) {
    runTabActivation();
  } else {
    ensureTabFeatures(tab)
      .then(runTabActivation)
      .catch((err) => {
        console.warn(`[switchTab] lazy feature load failed for ${tab}:`, err);
        runTabActivation();
      });
  }
}

export function syncSettingsCategoryTabDom(categoryKey) {
  if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return;
  document.querySelectorAll(".settings-category-tab").forEach((btn) => {
    const isSelected = btn.getAttribute("data-settings-tab") === categoryKey;
    btn.classList.toggle("active", isSelected);
    btn.setAttribute("aria-selected", isSelected ? "true" : "false");
    btn.setAttribute("tabindex", isSelected ? "0" : "-1");
  });
  document.querySelectorAll(".settings-tab-panel").forEach((panel) => {
    const isSelected = panel.getAttribute("data-settings-panel") === categoryKey;
    panel.classList.toggle("hidden", !isSelected);
  });
}

// 2. Chat System with Native AI Team & Slash Commands Integration


export const attachmentThumbCache = new Map();

export const VISION_MODEL_PATTERNS = [
  "llava", "moondream", "bakllava", "vision",
  "gemma3", "gemma-3", "qwen2.5vl", "qwen2.5-vl", "qwen2-vl", "qwen3-vl", "qwen-vl",
  "minicpm-v", "pixtral", "llama4", "llama-4", "internvl", "molmo",
  "smolvlm", "paligemma", "phi-3.5-vision", "phi-4-multimodal", "granite3.2-vision",
  "yi-vl", "cogvlm", "deepseek-vl", "kimi-vl", "janus",
  "mistral-small3.1", "mistral-small3.2", "mistral-small-3.1",
  "gemini", "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-4-turbo", "gpt-4-vision",
  "claude-3", "claude-4", "claude-sonnet", "claude-opus", "claude-haiku",
  "grok-2-vision", "grok-vision", "nova-pro", "nova-lite",
];

export const CLOUD_VISION_MODEL_PATTERNS = [
  "gemini", "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-4-turbo", "gpt-4-vision",
  "claude-3", "claude-4", "claude-sonnet", "claude-opus", "claude-haiku",
  "grok-2-vision", "grok-vision", "nova-pro", "nova-lite",
];

export function isCloudVisionModelName(modelName) {
  const m = String(modelName || "").trim().toLowerCase();
  if (!m) return false;
  return CLOUD_VISION_MODEL_PATTERNS.some((tok) => m.includes(tok));
}

export function isVisionModelName(modelName) {
  const m = String(modelName || "").trim().toLowerCase();
  if (!m || isImageModelName(m)) return false;
  if (m.startsWith("gemma3:1b") || m.startsWith("gemma-3:1b")) return false;
  return VISION_MODEL_PATTERNS.some((tok) => m.includes(tok));
}

export function isModelNameVisionCapable(modelName) {
  return isVisionModelName(modelName);
}

export function modelSupportsVision(modelEntry) {
  if (!modelEntry) return false;
  if (typeof modelEntry === "string") {
    return isVisionModelName(modelEntry);
  }
  if (modelEntry.supports_vision === true) return true;
  if (modelEntry.supports_vision === false) return false;
  const name = modelEntry.name || modelEntry.model_name || modelEntry.model || "";
  return isVisionModelName(name);
}

export function hasVisionModelInstalled() {
  const isOffline = Boolean(typeof toggleInternet !== "undefined" && toggleInternet && !toggleInternet.checked);
  const _hwMod = typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("hardware_fit") : null;
  const _modelsList = Array.isArray(_hwMod?.availableModels)
    ? _hwMod.availableModels
    : (Array.isArray(globalThis.availableModels) ? globalThis.availableModels : null);
  if (Array.isArray(_modelsList) && _modelsList.some((m) => modelSupportsVision(m))) {
    return true;
  }
  const _activeModel = _hwMod?.activeModel || globalThis.activeModel || "";
  if (typeof _activeModel === "string" && _activeModel && isVisionModelName(_activeModel)) {
    if (!isOffline || !isCloudVisionModelName(_activeModel)) {
      return true;
    }
  }
  if (!isOffline) {
    const _visionReady = typeof _hwMod?.serverVisionReady === "boolean"
      ? _hwMod.serverVisionReady
      : (typeof globalThis.serverVisionReady === "boolean" ? globalThis.serverVisionReady : false);
    if (_visionReady) {
      return true;
    }
    const providers = (typeof window !== "undefined" && Array.isArray(window.__cloudProviders)) ? window.__cloudProviders : [];
    for (const prov of providers) {
      const hasAccess = Boolean((prov.key_count && prov.key_count > 0) || prov.zero_key || prov.has_key);
      if (!hasAccess) continue;
      if (Array.isArray(prov.models) && prov.models.some((mName) => isVisionModelName(mName))) {
        return true;
      }
    }
    const configured = (typeof window !== "undefined" && Array.isArray(window.__configuredCloudModels)) ? window.__configuredCloudModels : [];
    if (configured.some((cm) => isVisionModelName(cm.model_name || cm.name || ""))) {
      return true;
    }
    if (typeof headerModelSelect !== "undefined" && headerModelSelect && headerModelSelect.options) {
      const opts = Array.from(headerModelSelect.options);
      if (opts.some((o) => o.value && isVisionModelName(o.value))) {
        return true;
      }
    }
  }
  return false;
}

export function getActiveContextWindowTokens() {
  if (typeof serverContextWindow === "number" && serverContextWindow >= 2048) {
    return Number(serverContextWindow);
  }
  if (typeof getActiveModelContextWindow === "function") {
    return getActiveModelContextWindow();
  }
  return 16384;
}

export function updateAttachmentCapabilities() {
  const hasVision = hasVisionModelInstalled();
  if (chatFileInput) {
    if (hasVision) {
      chatFileInput.accept = ".txt,.md,.pdf,.doc,.docx,.xls,.xlsx,.csv,.json,.py,.js,.ts,.html,.css,.xml,.yaml,.yml,.log,.png,.jpg,.jpeg,.webp,.gif,.bmp";
      if (btnAttachFile) {
        btnAttachFile.title = "Attach images, documents, spreadsheets, PDFs, or code files (or paste with Ctrl+V)";
      }
    } else {
      chatFileInput.accept = ".txt,.md,.pdf,.doc,.docx,.xls,.xlsx,.csv,.json,.py,.js,.ts,.html,.css,.xml,.yaml,.yml,.log";
      if (btnAttachFile) {
        btnAttachFile.title = "Attach documents & code (Install a vision model like gemma3:12b, qwen2.5vl, MiniCPM-V, Pixtral, or configure a cloud vision key to enable image inspection)";
      }
    }
  }
  if (typeof renderChatAttachmentsTray === "function" && Array.isArray(currentChatAttachments) && currentChatAttachments.length > 0) {
    renderChatAttachmentsTray();
  }
}

export function isImageModelName(modelName) {
  const m = String(modelName || "").toLowerCase();
  return /imagen|dall-e|flux|z-image|sdxl|sd-turbo|stable-diffusion|pollinations/.test(m);
}

export function switchToBestChatModel() {
  if (!headerModelSelect) return;
  const opts = Array.from(headerModelSelect.options).filter((o) => !o.disabled);
  const preferred = opts.find((o) => o.value && !isImageModelName(o.value) && !o.value.startsWith("auto") && o.value !== "fusion")
    || opts.find((o) => o.value === "auto" || o.value === "auto:smart")
    || opts.find((o) => o.value && !isImageModelName(o.value));
  if (preferred) {
    headerModelSelect.value = preferred.value;
    headerModelSelect.dispatchEvent(new Event("change"));
  }
}

export function updateChatPlaceholderForActiveModel() {
  if (!chatInput) return;
  const _activeModel = getLoadedFeatureModule("hardware_fit")?.activeModel || "";
  const m = _activeModel.toLowerCase();
  const imgBanner = document.getElementById("image-mode-banner");
  const imgBannerTxt = document.getElementById("image-mode-banner-text");
  const btnSwitchChat = document.getElementById("btn-switch-chat-model");
  if (isImageModelName(m)) {
    chatInput.placeholder = `Image Mode (${_activeModel}): Describe the image to create...`;
    if (imgBanner && imgBannerTxt) {
      imgBannerTxt.textContent = `Image Model Active (${_activeModel}) — Only generates images. For text/code Q&A, switch to a Chat model.`;
      imgBanner.classList.remove("hidden");
    }
    if (btnSwitchChat && !btnSwitchChat._wired) {
      btnSwitchChat._wired = true;
      btnSwitchChat.addEventListener("click", switchToBestChatModel);
    }
  } else {
    if (imgBanner) imgBanner.classList.add("hidden");
    if (hasVisionModelInstalled()) {
      chatInput.placeholder = "Ask anything, paste images (Ctrl+V), drop large files, or type @ / #...";
    } else {
      chatInput.placeholder = "Ask anything, drop large files to auto-chunk, or type @ / # for agents, commands, and context...";
    }
  }
}

export const SLASH_COMMANDS = [
  { cmd: "/auto", desc: "Automate PC tasks (web, apps, folders, clipboard)", cat: "Automation" },
  { cmd: "/telegram", desc: "Open Telegram & stage message to @username or contact (with Approve & Send)", cat: "Automation" },
  { cmd: "/tg", desc: "Short alias for /telegram messaging", cat: "Automation" },
  { cmd: "/desktop", desc: "Control Windows mouse, keyboard, and UI elements safely", cat: "PC Control" },
  { cmd: "/mouse", desc: "Execute mouse/click/scroll actions on screen", cat: "PC Control" },
  { cmd: "/mail", desc: "Draft email & open Gmail/Outlook compose with Subject and Body", cat: "Automation" },
  { cmd: "/whatsapp", desc: "Open WhatsApp & prepare message to contact or phone", cat: "Automation" },
  { cmd: "/wa", desc: "Short alias for /whatsapp to message contacts quickly", cat: "Automation" },
  { cmd: "/youtube", desc: "Search or play video and music on YouTube in browser", cat: "Media" },
  { cmd: "/open", desc: "Launch safe desktop app (Chrome, Telegram, VS Code, Calc, Notepad, etc.)", cat: "Automation" },
  { cmd: "/internet on", desc: "Enable live real-time internet web access & RAG", cat: "Grounding" },
  { cmd: "/internet off", desc: "Disable internet access (strictly offline mode)", cat: "Grounding" },
  { cmd: "/factcheck on", desc: "Enable real-time fact-checking & audit engine", cat: "Auditing" },
  { cmd: "/factcheck off", desc: "Disable automated fact-checking", cat: "Auditing" },
  { cmd: "/deep", desc: "Run Tree-of-Thoughts + ThinkTools 5-stage deep reasoning with expanded context", cat: "Reasoning" },
  { cmd: "/tot", desc: "Explore BFS/DFS Tree-of-Thoughts branches (e.g. /tot dfs <goal>)", cat: "Reasoning" },
  { cmd: "/swarm", desc: "Dispatch autonomous multi-agent engineering swarm with deep verification", cat: "Agents" },
  { cmd: "/council", desc: "Convene multi-model deliberation council across independent local models", cat: "Reasoning" },
  { cmd: "/team", desc: "Open AI Team Cowork Run Composer", cat: "Agents" },
  { cmd: "/supervisor", desc: "Open Continuous Supervisor mode in AI Team Cowork", cat: "Agents" },
  { cmd: "/antigravity", desc: "Open Continuous Supervisor mode in AI Team Cowork", cat: "Agents" },
  { cmd: "/image", desc: "Generate image with Local FLUX (sd.cpp) or Free Cloud FLUX / Imagen / DALL-E", cat: "Creative" },
  { cmd: "/weather", desc: "Fetch live real-time weather telemetry", cat: "Tools" },
  { cmd: "/web", desc: "Search live web knowledge and display citations", cat: "Tools" },
  { cmd: "/mcp", desc: "Manage Model Context Protocol (MCP) servers & tools", cat: "System" },
  { cmd: "/models", desc: "Open Model Manager to pull or switch local models", cat: "System" },
  { cmd: "/projects", desc: "Open Project Workspace context & in-app file editor", cat: "System" },
  { cmd: "/settings", desc: "Open developer font typography, color mode, integrations & Labs", cat: "System" },
  { cmd: "/clear", desc: "Clear current conversation history", cat: "Chat" },
  { cmd: "/temporary", desc: "Start an unsaved temporary chat (not saved to history or memory)", cat: "Chat" },
  { cmd: "/temp", desc: "Short alias for /temporary chat mode", cat: "Chat" },
  { cmd: "/wifi", desc: "Scan & report currently connected Wi-Fi and all nearby networks", cat: "PC Diagnostics" },
  { cmd: "/doctor", desc: "Full workstation diagnostics (CPU, GPU, RAM, Disk, Battery, Wi-Fi, Ollama)", cat: "PC Diagnostics" },
  { cmd: "/disk", desc: "Show disk & storage free/used report across all mounted drives", cat: "PC Diagnostics" },
  { cmd: "/network", desc: "Show network adapters, IPv4, gateway, DNS & link speed", cat: "PC Diagnostics" },
  { cmd: "/battery", desc: "Show battery charge level, AC status & active Windows power plan", cat: "PC Diagnostics" },
  { cmd: "/processes", desc: "Show top running processes by RAM & CPU usage", cat: "PC Diagnostics" },
  { cmd: "/ps", desc: "Run PowerShell command on host/project (read-only instant, changes require your approval)", cat: "Terminal" },
  { cmd: "/cmd", desc: "Run CMD terminal command (read-only instant, general commands require your approval)", cat: "Terminal" },
  { cmd: "/github status", desc: "Inspect Git branch, modified files, ahead/behind & recent commits", cat: "GitHub" },
  { cmd: "/github create repo", desc: "Create a new GitHub repository and connect origin remote (requires your approval)", cat: "GitHub" },
  { cmd: "/branch", desc: "Create and checkout a new Git branch (e.g. /branch feat/auth)", cat: "GitHub" },
  { cmd: "/push", desc: "Push current branch commits to GitHub origin (requires your approval)", cat: "GitHub" },
  { cmd: "/pull", desc: "Pull latest commits from GitHub origin (requires your approval)", cat: "GitHub" },
  { cmd: "/ci", desc: "Check GitHub Actions CI/CD workflow runs & local workflow files", cat: "GitHub" },
  { cmd: "/pr", desc: "List or inspect GitHub Pull Requests for current repository", cat: "GitHub" },
  { cmd: "/deps", desc: "Run offline Dependency Doctor audit (requirements.txt, package.json)", cat: "Developer" },
  { cmd: "/release-radar", desc: "Inspect manifest issues & GitHub release updates (air-gap gated)", cat: "Developer" },
  { cmd: "/scope", desc: "Detect git diff scope creep vs stated task intent (Keep / Split / Justify)", cat: "GitHub" },
  { cmd: "/archaeology", desc: "Reconstruct git commit origin & co-edited files for a file path", cat: "GitHub" },
  { cmd: "/time", desc: "Show local computer date, time, and timezone", cat: "PC Diagnostics" },
  { cmd: "/help", desc: "Display all available commands and keyboard shortcuts", cat: "Help" },
];


export const KEYBOARD_SHORTCUTS = [
  { keys: "Ctrl+K", desc: "Open or close Command Palette (search chats, models, tabs, commands)", category: "Navigation & Workspace" },
  { keys: "Ctrl+N", desc: "Start a new chat conversation", category: "Navigation & Workspace" },
  { keys: "Ctrl+Shift+'", desc: "Toggle Temporary Chat mode (unsaved)", category: "Navigation & Workspace" },
  { keys: "Ctrl+Shift+N", desc: "Create a new chat folder", category: "Navigation & Workspace" },
  { keys: "Ctrl+/", desc: "Open or close Keyboard Shortcuts help", category: "Navigation & Workspace" },
  { keys: "Ctrl+B", desc: "Toggle collapsible left sidebar rail", category: "Navigation & Workspace" },
  { keys: "Ctrl+Shift+D", desc: "Toggle Dark / Light monochrome theme", category: "Navigation & Workspace" },
  { keys: "Ctrl+Shift+L", desc: "Toggle Developer Logs drawer", category: "Navigation & Workspace" },
  { keys: "Ctrl+Shift+F", desc: "Search saved chats in sidebar", category: "Navigation & Workspace" },
  { keys: "Ctrl+1..8", desc: "Switch workspace tabs (when focus is outside text inputs)", category: "Navigation & Workspace" },
  { keys: "Ctrl+F", desc: "Find in active chat conversation", category: "Chat & Composer" },
  { keys: "Enter", desc: "Send chat message", category: "Chat & Composer" },
  { keys: "Shift+Enter", desc: "Insert a newline in the chat composer", category: "Chat & Composer" },
  { keys: "ArrowUp", desc: "Edit your last sent message (when chat composer is empty)", category: "Chat & Composer" },
  { keys: "Escape", desc: "Close open modal/popup, or stop active chat generation", category: "Chat & Composer" },
  { keys: "Ctrl+S", desc: "Save active file in Projects editor", category: "Projects Editor" },
];

export const CHAT_DRAFTS_STORAGE_KEY = "pai_chat_drafts";
export const CHAT_DRAFTS_SAVE_DEBOUNCE_MS = 350;

let chatDraftsDirty = false;
let chatDraftsSaveTimer = null;

export function loadChatDrafts() {
  if (chatDraftsSaveTimer !== null) {
    clearTimeout(chatDraftsSaveTimer);
    chatDraftsSaveTimer = null;
  }
  chatDraftsDirty = false;
  try {
    const raw = localStorage.getItem(CHAT_DRAFTS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        chatDrafts = parsed;
        return;
      }
    }
  } catch (e) {
    console.warn("Could not read stored chat drafts:", e);
  }
  chatDrafts = {};
}

export function saveChatDrafts() {
  chatDraftsDirty = false;
  try {
    localStorage.setItem(CHAT_DRAFTS_STORAGE_KEY, JSON.stringify(chatDrafts));
  } catch {
    // Ignore localStorage quota or privacy mode errors gracefully
  }
}

export function scheduleSaveChatDrafts() {
  if (chatDraftsSaveTimer === null) {
    saveChatDrafts();
  } else {
    chatDraftsDirty = true;
    clearTimeout(chatDraftsSaveTimer);
  }
  chatDraftsSaveTimer = setTimeout(() => {
    chatDraftsSaveTimer = null;
    if (chatDraftsDirty) {
      saveChatDrafts();
    }
  }, CHAT_DRAFTS_SAVE_DEBOUNCE_MS);
}

export function flushChatDrafts() {
  if (chatDraftsSaveTimer !== null) {
    clearTimeout(chatDraftsSaveTimer);
    chatDraftsSaveTimer = null;
  }
  if (!chatDraftsDirty) return;
  saveChatDrafts();
}

export function getChatDraft(sessionId) {
  if (!sessionId) return "";
  const val = chatDrafts[sessionId];
  return typeof val === "string" ? val : "";
}

export function hasChatDraft(sessionId) {
  const val = getChatDraft(sessionId);
  return val.trim().length > 0;
}

export function setChatDraft(sessionId, text) {
  if (!sessionId) return;
  if (typeof isTemporarySession === "function" && isTemporarySession(sessionId)) return;
  const str = typeof text === "string" ? text : "";
  if (str.trim().length > 0) {
    if (chatDrafts[sessionId] === str) return;
    chatDrafts[sessionId] = str;
  } else {
    if (!(sessionId in chatDrafts)) return;
    delete chatDrafts[sessionId];
  }
  scheduleSaveChatDrafts();
}

export function clearChatDraft(sessionId) {
  if (!sessionId) return;
  if (sessionId in chatDrafts) {
    delete chatDrafts[sessionId];
    chatDraftsDirty = true;
  }
  flushChatDrafts();
}

export function clearAllChatDrafts() {
  chatDrafts = {};
  chatDraftsDirty = true;
  flushChatDrafts();
}

export function resizeChatInput() {
  if (!chatInput) return;
  chatInput.style.height = "auto";
  const scrollHeight = chatInput.scrollHeight;
  const nextH = Math.min(scrollHeight, 150);
  chatInput.style.height = `${Math.max(nextH, 42)}px`;
  chatInput.style.overflowY = scrollHeight > 150 ? "auto" : "hidden";
}

export function restoreChatDraftForSession(sessionId) {
  if (!chatInput) return;
  chatInput.value = getChatDraft(sessionId);
  resizeChatInput();
  if (slashCommandsPopup && !chatInput.value.startsWith("/")) {
    slashCommandsPopup.classList.add("hidden");
  }
  if (mentionAgentsPopup && !chatInput.value.includes("@")) {
    mentionAgentsPopup.classList.add("hidden");
  }
  if (contextMentionsPopup && !chatInput.value.includes("#")) {
    contextMentionsPopup.classList.add("hidden");
  }
}

export function refreshSkillSlashCommands(pluginCommands = [], mcpPrompts = []) {
  // Remove previous dynamic entries and rebuild cleanly for the current workspace
  for (let i = SLASH_COMMANDS.length - 1; i >= 0; i--) {
    if (SLASH_COMMANDS[i]._dynamic) SLASH_COMMANDS.splice(i, 1);
  }
  const existingSet = new Set(SLASH_COMMANDS.map((c) => c.cmd.toLowerCase()));
  (pluginCommands || []).forEach((pc) => {
    if (pc && pc.cmd && !existingSet.has(String(pc.cmd).toLowerCase())) {
      SLASH_COMMANDS.push({
        cmd: pc.cmd,
        desc: pc.desc || "Workflow Skill",
        cat: pc.cat || "Workflow Skill",
        _dynamic: true,
      });
      existingSet.add(String(pc.cmd).toLowerCase());
    }
  });
  (mcpPrompts || []).forEach((p) => {
    const cmdStr = `/mcp:${p.server_name}:${p.name}`;
    if (!existingSet.has(cmdStr.toLowerCase())) {
      SLASH_COMMANDS.push({
        cmd: cmdStr,
        desc: p.description || "MCP Server Prompt",
        cat: "MCP Prompt",
        _dynamic: true,
      });
      existingSet.add(cmdStr.toLowerCase());
    }
  });
  callIfLoaded("compare", "mergeUserPromptTemplatesIntoSlashCommands");
}

// Cross-module state setters
export function __set__sseConnected(next) {
  _sseConnected = next;
  return _sseConnected;
}
export function __set_chatDrafts(next) {
  chatDrafts = next;
  return chatDrafts;
}
export function __set_currentTab(next) {
  currentTab = next;
  return currentTab;
}
export function __set_pendingOnlineConsentMode(next) {
  pendingOnlineConsentMode = next;
  return pendingOnlineConsentMode;
}
