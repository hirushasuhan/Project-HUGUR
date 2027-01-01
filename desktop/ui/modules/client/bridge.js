// HUGUR Studio ES Module: api/bridge.js
import { isAppWindowHidden, showToast } from "./lifecycle.js";
import { API_BASE, invokeTauri } from "../state/store.js";
export let _ignoreProgrammaticMessagesScroll = false;
export let _programmaticMessagesScrollToken = 0;
export let isMessagesListSticky = true;

const _bridgeHooks = {
  onEngineHealthStateChange: null,
  onMessagesScrollNearTop: null,
  onHydrateDeferredStartupCatalogs: null,
  checkServerHealth: null,
};
let _bridgeHooksRegistered = false;

export function isBridgeHooksRegistered() {
  return _bridgeHooksRegistered;
}

export function registerBridgeHooks(hooks = {}) {
  if (!hooks || typeof hooks !== "object") return;
  if (typeof hooks.onEngineHealthStateChange === "function") {
    _bridgeHooks.onEngineHealthStateChange = hooks.onEngineHealthStateChange;
  }
  if (typeof hooks.onMessagesScrollNearTop === "function") {
    _bridgeHooks.onMessagesScrollNearTop = hooks.onMessagesScrollNearTop;
  }
  if (typeof hooks.onHydrateDeferredStartupCatalogs === "function") {
    _bridgeHooks.onHydrateDeferredStartupCatalogs = hooks.onHydrateDeferredStartupCatalogs;
  }
  if (typeof hooks.checkServerHealth === "function") {
    _bridgeHooks.checkServerHealth = hooks.checkServerHealth;
  }
  _bridgeHooksRegistered = true;
}

// Note: desktop/ui/index.html loads modules/main.js via <script type="module">,
// which is always deferred until HTML parsing completes (DOM is ready in browser/WebView).
// The `typeof document !== "undefined"` guards exist so client/bridge.js can also be
// imported cleanly in bare Node.js unit tests without browser DOM shims.
function _getById(id) {
  return typeof document !== "undefined" ? document.getElementById(id) : null;
}

function _queryAll(selector) {
  return typeof document !== "undefined" ? document.querySelectorAll(selector) : [];
}


// ==========================================================================
// Shared Bridge Connection Store, Fetch Helper, Error Renderer & Bounded Poller
// ==========================================================================
export const BridgeConnectionStore = {
  state: "connecting", // "connecting" | "ready" | "degraded" | "offline"
  bridgeOk: false,
  ollamaOnline: false,
  lastError: null,
  failedPanels: new Map(),
  reloadingOnReconnect: false,

  registerFailedPanel(panelKey, reloadFn) {
    if (!panelKey || typeof reloadFn !== "function") return;
    this.failedPanels.set(String(panelKey), reloadFn);
  },

  clearFailedPanel(panelKey) {
    if (!panelKey) return;
    this.failedPanels.delete(String(panelKey));
  },

  updateFooter() {
    const dot = document.getElementById("server-status-dot");
    const label = document.getElementById("server-status-text");
    const reconnectBtn = document.getElementById("btn-bridge-reconnect");
    if (dot && label) {
      if (this.state === "ready") {
        dot.className = "status-dot online";
        label.textContent = "Engine Ready";
        label.title = "Local HUGUR bridge and Ollama engine are ready";
      } else if (this.state === "degraded") {
        dot.className = "status-dot degraded";
        label.textContent = "Degraded";
        label.title = "Bridge online; local Ollama engine is offline";
      } else if (this.state === "offline") {
        dot.className = "status-dot offline";
        label.textContent = "Bridge Offline";
        label.title = this.lastError || "Local HUGUR bridge is unreachable";
      } else {
        dot.className = "status-dot connecting";
        label.textContent = "Connecting...";
        label.title = "Connecting to local HUGUR bridge";
      }
    }
    if (reconnectBtn) {
      const showBtn = this.state === "offline" || this.state === "degraded";
      reconnectBtn.classList.toggle("hidden", !showBtn);
      if (this.state === "offline") {
        reconnectBtn.textContent = "Reconnect";
      } else if (this.state === "degraded") {
        reconnectBtn.textContent = "Retry";
      }
    }
    const enginePopoverFn =
      typeof _bridgeHooks !== "undefined"
        ? (typeof _bridgeHooks.onEngineHealthStateChange === "function"
          ? _bridgeHooks.onEngineHealthStateChange
          : null)
        : typeof globalThis.updateEngineHealthPopoverState === "function"
          ? globalThis.updateEngineHealthPopoverState
          : null;
    if (enginePopoverFn) {
      const popoverState =
        this.state === "ready"
          ? "online"
          : this.state === "degraded"
            ? "degraded"
            : "offline";
      enginePopoverFn(popoverState);
    }
  },

  async reloadFailedPanelsOnce() {
    if (this.reloadingOnReconnect || this.failedPanels.size === 0) return;
    this.reloadingOnReconnect = true;
    const entries = Array.from(this.failedPanels.entries());
    this.failedPanels.clear();
    try {
      await Promise.allSettled(
        entries.map(([, fn]) => Promise.resolve().then(() => fn()))
      );
    } finally {
      this.reloadingOnReconnect = false;
    }
  },

  setStatus({ bridgeOk, ollamaOnline, status, error = null }) {
    const wasOffline = this.state === "offline";
    this.bridgeOk = Boolean(bridgeOk);
    this.ollamaOnline = Boolean(ollamaOnline);
    this.lastError = error || null;

    if (!this.bridgeOk) {
      this.state = "offline";
    } else if (status === "checking" || status === "connecting") {
      this.state = "connecting";
    } else if (typeof ollamaOnline === "boolean") {
      this.state = ollamaOnline ? "ready" : "degraded";
    } else if (status === "ready" || status === "ok") {
      this.state = "ready";
    } else {
      this.state = "degraded";
    }
    this.updateFooter();

    if (wasOffline && this.bridgeOk) {
      this.reloadFailedPanelsOnce();
    }
  },

  markOffline(reason = "The local HUGUR bridge is unreachable.") {
    this.bridgeOk = false;
    this.ollamaOnline = false;
    this.lastError = reason;
    this.state = "offline";
    this.updateFooter();
  },

  async reconnect() {
    const reconnectBtn = document.getElementById("btn-bridge-reconnect");
    if (reconnectBtn) {
      reconnectBtn.disabled = true;
      reconnectBtn.textContent = "Checking...";
    }
    try {
      const healthFn =
        typeof _bridgeHooks !== "undefined"
          ? (typeof _bridgeHooks.checkServerHealth === "function"
            ? _bridgeHooks.checkServerHealth
            : null)
          : typeof globalThis.checkServerHealth === "function"
            ? globalThis.checkServerHealth
            : null;
      const ok = healthFn ? await healthFn({ manual: true }) : false;
      if (ok) {
        await this.reloadFailedPanelsOnce();
      }
    } finally {
      if (reconnectBtn) {
        reconnectBtn.disabled = false;
      }
      this.updateFooter();
    }
  },
};

export async function fetchBridgeJson(pathOrUrl, options = {}) {
  const {
    timeoutMs = 8000,
    skipHealthSync = false,
    signal: callerSignal,
    ...fetchOpts
  } = options || {};

  const url = typeof pathOrUrl === "string" && pathOrUrl.startsWith("/")
    ? `${API_BASE}${pathOrUrl}`
    : pathOrUrl;

  const controller = new AbortController();
  let timedOut = false;
  const timerId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, Math.max(500, Number(timeoutMs) || 8000));

  const onCallerAbort = () => controller.abort();
  if (callerSignal) {
    if (callerSignal.aborted) {
      clearTimeout(timerId);
      return { ok: false, kind: "aborted", status: 0, message: "Request was cancelled." };
    }
    callerSignal.addEventListener("abort", onCallerAbort, { once: true });
  }

  try {
    const res = await fetch(url, { ...fetchOpts, signal: controller.signal });
    clearTimeout(timerId);
    if (callerSignal) callerSignal.removeEventListener("abort", onCallerAbort);

    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }

    if (!res.ok) {
      if (res.status === 403) {
        return {
          ok: false,
          kind: "forbidden",
          status: 403,
          data,
          message: "Bridge access was rejected (HTTP 403). Check your local session token or origin.",
        };
      }
      if (res.status === 404) {
        return {
          ok: false,
          kind: "not_found",
          status: 404,
          data,
          message: "The requested bridge endpoint or task was not found (HTTP 404).",
        };
      }
      if (res.status >= 500) {
        return {
          ok: false,
          kind: "server",
          status: res.status,
          data,
          message: "The local HUGUR bridge encountered a server error. Try again shortly.",
        };
      }
      const safeServerMsg = (data && typeof data.error === "string" && data.error.trim().length > 0 && data.error.trim().length < 180)
        ? data.error.trim()
        : `Request failed (HTTP ${res.status}).`;
      return {
        ok: false,
        kind: "http",
        status: res.status,
        data,
        message: safeServerMsg,
      };
    }

    if (data === null) {
      return {
        ok: false,
        kind: "parse",
        status: res.status,
        data: null,
        message: "Received an unreadable response from the local HUGUR bridge.",
      };
    }

    if (!skipHealthSync && BridgeConnectionStore.state === "offline") {
      setTimeout(() => {
        const healthFn =
          typeof _bridgeHooks !== "undefined"
            ? (typeof _bridgeHooks.checkServerHealth === "function"
              ? _bridgeHooks.checkServerHealth
              : null)
            : typeof globalThis.checkServerHealth === "function"
              ? globalThis.checkServerHealth
              : null;
        if (healthFn) {
          healthFn();
        }
      }, 0);
    }

    return { ok: true, status: res.status, data };
  } catch {
    clearTimeout(timerId);
    if (callerSignal) callerSignal.removeEventListener("abort", onCallerAbort);
    if (callerSignal && callerSignal.aborted && !timedOut) {
      return { ok: false, kind: "aborted", status: 0, message: "Request was cancelled." };
    }
    const msg = timedOut
      ? "The local HUGUR bridge timed out. Check that it is running and try again."
      : "The local HUGUR bridge is unreachable.";
    if (!skipHealthSync) {
      BridgeConnectionStore.markOffline(msg);
    }
    return {
      ok: false,
      kind: timedOut ? "timeout" : "network",
      status: 0,
      data: null,
      message: msg,
    };
  }
}

export async function runBridgeAction(pathOrUrl, options = {}) {
  const {
    method = "POST",
    body = undefined,
    headers = undefined,
    timeoutMs = 8000,
    button = null,
    busyLabel = "Working...",
    errorTitle = "Action Failed",
    errorMessage = "Could not complete the requested action.",
    skipHealthSync = false,
    signal = undefined,
  } = options || {};

  let prevDisabled = false;
  let prevText = "";
  let prevBusy = null;
  if (button) {
    prevDisabled = Boolean(button.disabled);
    prevText = button.textContent || "";
    prevBusy = button.getAttribute("aria-busy");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    if (busyLabel) button.textContent = busyLabel;
  }

  try {
    const fetchOpts = { method, timeoutMs, skipHealthSync, signal };
    if (body !== undefined) {
      fetchOpts.headers = { "Content-Type": "application/json", ...(headers || {}) };
      fetchOpts.body = typeof body === "string" ? body : JSON.stringify(body);
    } else if (headers) {
      fetchOpts.headers = headers;
    }

    const res = await fetchBridgeJson(pathOrUrl, fetchOpts);
    const data = res && res.data && typeof res.data === "object" ? res.data : null;
    if (!res.ok || !data || data.success === false) {
      const serverErr =
        data && typeof data.error === "string" && data.error.trim().length > 0 && data.error.trim().length < 180
          ? data.error.trim()
          : "";
      const detail = serverErr || (res && res.message) || errorMessage;
      if (typeof showToast === "function") {
        showToast(detail, "error", errorTitle);
      }
      return {
        ok: false,
        status: (res && res.status) || 0,
        kind: (res && res.kind) || "error",
        data,
        message: detail,
      };
    }

    return { ok: true, status: res.status, data };
  } finally {
    if (button && button.isConnected) {
      button.disabled = prevDisabled;
      if (busyLabel) button.textContent = prevText;
      if (prevBusy === null) button.removeAttribute("aria-busy");
      else button.setAttribute("aria-busy", prevBusy);
    }
  }
}

export const FIPA_PERFORMATIVE_LABELS = Object.freeze({
  HANDOFF: "Handed off",
  INFORM: "Update",
  REQUEST: "Request",
  PROPOSE: "Proposal",
  ACCEPT_PROPOSAL: "Approved",
  REJECT_PROPOSAL: "Declined",
  FAILURE: "Blocked",
});

export function formatPerformativeLabel(rawPerformative) {
  const key = String(rawPerformative || "INFORM").trim().toUpperCase();
  if (FIPA_PERFORMATIVE_LABELS[key]) {
    return FIPA_PERFORMATIVE_LABELS[key];
  }
  const readable = key.replace(/_/g, " ").toLowerCase();
  return readable ? readable.charAt(0).toUpperCase() + readable.slice(1) : "Update";
}

export function formatPanelErrorMessage(subject, resultOrMsg) {
  const detail = (resultOrMsg && typeof resultOrMsg === "object" && resultOrMsg.message)
    ? resultOrMsg.message
    : (typeof resultOrMsg === "string" && resultOrMsg.trim() ? resultOrMsg.trim() : "The local HUGUR bridge is unreachable.");
  return subject ? `Could not load ${subject}. ${detail}` : detail;
}

export function renderPanelErrorState(container, { message, onRetry, panelKey = "", variant = "error" } = {}) {
  if (!container) return;
  if (panelKey && typeof onRetry === "function") {
    BridgeConnectionStore.registerFailedPanel(panelKey, onRetry);
  }

  container.innerHTML = "";

  const row = document.createElement("div");
  row.className = variant === "warning" ? "bridge-inline-error is-warning" : "bridge-inline-error";
  row.setAttribute("role", "alert");

  const body = document.createElement("div");
  body.className = "bridge-inline-error-body";

  const iconWrap = document.createElement("span");
  iconWrap.className = "bridge-inline-error-icon";
  iconWrap.setAttribute("aria-hidden", "true");
  iconWrap.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"></path></svg>`;

  const textSpan = document.createElement("span");
  textSpan.className = "bridge-inline-error-msg";
  textSpan.textContent = message || "The local HUGUR bridge is unreachable.";

  body.appendChild(iconWrap);
  body.appendChild(textSpan);
  row.appendChild(body);

  if (typeof onRetry === "function") {
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "bridge-inline-retry-btn";
    retryBtn.textContent = "Retry";
    retryBtn.addEventListener("click", async () => {
      retryBtn.disabled = true;
      retryBtn.textContent = "Retrying...";
      try {
        await onRetry();
      } finally {
        if (retryBtn.isConnected) {
          retryBtn.disabled = false;
          retryBtn.textContent = "Retry";
        }
      }
    });
    row.appendChild(retryBtn);
  }

  container.appendChild(row);
}

export function createBoundedPoller({
  url,
  intervalMs = 1000,
  maxConsecutiveFailures = 5,
  backoffMultiplier = 1.5,
  maxIntervalMs = 8000,
  timeoutMs = 8000,
  stopWhenHidden = false,
  shouldRun = null,
  onTick,
  onError,
} = {}) {
  let stopped = false;
  let timerId = null;
  let consecutiveFailures = 0;
  let inFlight = false;
  let activeAbortController = null;

  const isBlockedByVisibilityOrGuard = () => {
    if (stopWhenHidden && typeof isAppWindowHidden === "function" && isAppWindowHidden()) {
      return true;
    }
    if (typeof shouldRun === "function" && !shouldRun()) {
      return true;
    }
    return false;
  };

  const stop = () => {
    stopped = true;
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
    if (activeAbortController) {
      const ctrl = activeAbortController;
      activeAbortController = null;
      try {
        ctrl.abort();
      } catch { /* ignore */ }
    }
  };

  const scheduleNext = (delay) => {
    if (stopped) return;
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
    timerId = setTimeout(runTick, delay);
  };

  const runTick = async () => {
    if (stopped || inFlight) return;
    timerId = null;

    if (isBlockedByVisibilityOrGuard()) {
      stop();
      return;
    }

    inFlight = true;
    const reqController = typeof AbortController === "function" ? new AbortController() : null;
    activeAbortController = reqController;

    let res;
    try {
      const targetUrl = typeof url === "function" ? url() : url;
      res = await fetchBridgeJson(targetUrl, {
        timeoutMs,
        signal: reqController ? reqController.signal : undefined,
      });
    } finally {
      if (activeAbortController === reqController) {
        activeAbortController = null;
      }
      inFlight = false;
    }

    if (stopped || isBlockedByVisibilityOrGuard()) {
      stop();
      return;
    }

    if (!res.ok) {
      if (res.kind === "aborted" && stopped) {
        return;
      }
      if (res.status === 403 || res.status === 404) {
        stop();
        if (typeof onError === "function") {
          onError({
            fatal: true,
            status: res.status,
            kind: res.kind,
            consecutiveFailures: consecutiveFailures + 1,
            message: res.message,
          });
        }
        return;
      }

      consecutiveFailures += 1;
      if (consecutiveFailures >= maxConsecutiveFailures) {
        stop();
        if (typeof onError === "function") {
          onError({
            fatal: true,
            status: res.status,
            kind: res.kind,
            consecutiveFailures,
            message: res.message || "Polling stopped after repeated connection failures.",
          });
        }
        return;
      }

      const nextDelay = Math.min(
        maxIntervalMs,
        Math.round(intervalMs * Math.pow(backoffMultiplier, consecutiveFailures))
      );
      scheduleNext(nextDelay);
      return;
    }

    consecutiveFailures = 0;
    let shouldStop = false;
    try {
      if (typeof onTick === "function") {
        shouldStop = (await onTick(res.data, stop)) === true;
      }
    } catch (tickErr) {
      console.warn("Bounded poller tick callback error:", tickErr);
    }
    if (shouldStop || stopped || isBlockedByVisibilityOrGuard()) {
      stop();
      return;
    }
    scheduleNext(intervalMs);
  };

  if (isBlockedByVisibilityOrGuard()) {
    stopped = true;
  } else {
    scheduleNext(intervalMs);
  }

  return {
    stop,
    isRunning: () => !stopped,
    isInFlight: () => inFlight,
  };
}

// State
export const COMPARE_MIN_MODELS = 2;
export const COMPARE_MAX_MODELS = 4;


export const projectEditorState = {
  projectPath: "",
  filePath: "",
  savedContent: "",
  isDirty: false,
  isNewUnsaved: false,
  isLoading: false,
  isSaving: false,
  loadError: "",
};


// SVG Icon Library
export const SVG_ICONS = {
  check: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg>`,
  alert: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`,
  info: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>`,
  trash: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
  folder: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>`,
  file: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path><polyline points="13 2 13 9 20 9"></polyline></svg>`,
  pm: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="8.5" cy="7" r="4"></circle><line x1="20" y1="8" x2="20" y2="14"></line><line x1="23" y1="11" x2="17" y2="11"></line></svg>`,
  dev: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>`,
  specialist: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"></path></svg>`,
  qa: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path><polyline points="9 12 11 14 15 10"></polyline></svg>`,
  shield: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>`,
  globe: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg>`,
  users: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><path d="M23 21v-2a4 4 0 0 0-3-3.87"></path><path d="M16 3.13a4 4 0 0 1 0 7.75"></path></svg>`,
  image: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>`,
  layers: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 2 7 12 12 22 7 12 2"></polygon><polyline points="2 17 12 22 22 17"></polyline><polyline points="2 12 12 17 22 12"></polyline></svg>`,
  cpu: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2" ry="2"></rect><rect x="9" y="9" width="6" height="6"></rect><line x1="9" y1="1" x2="9" y2="4"></line><line x1="15" y1="1" x2="15" y2="4"></line><line x1="9" y1="20" x2="9" y2="23"></line><line x1="15" y1="20" x2="15" y2="23"></line><line x1="20" y1="9" x2="23" y2="9"></line><line x1="20" y1="14" x2="23" y2="14"></line><line x1="1" y1="9" x2="4" y2="9"></line><line x1="1" y1="14" x2="4" y2="14"></line></svg>`,
  retry: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>`,
};

// DOM Elements
export const navItems = _queryAll(".nav-item");
export const tabViews = _queryAll(".tab-view");
export const serverStatusDot = _getById("server-status-dot");
export const serverStatusText = _getById("server-status-text");
export const headerModelSelect = _getById("header-model-select");
export const headerProjectControl = _getById("header-project-control");
export const headerProjectSelect = _getById("header-project-select");
export const btnHeaderClearProject = _getById("btn-header-clear-project");
export const btnHeaderBrowseFolder = _getById("btn-header-browse-folder");
export const toggleInternet = _getById("toggle-internet");
export const toggleFactcheck = _getById("toggle-factcheck");

// Chat DOM
export const messagesList = _getById("messages-list");


export function _scrollMessagesListToBottom() {
  if (!messagesList) return;
  isMessagesListSticky = true;
  _ignoreProgrammaticMessagesScroll = true;
  const token = ++_programmaticMessagesScrollToken;
  messagesList.scrollTop = 1e9;
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(() => {
      if (_programmaticMessagesScrollToken === token) {
        _ignoreProgrammaticMessagesScroll = false;
      }
    });
  } else {
    _ignoreProgrammaticMessagesScroll = false;
  }
}
if (messagesList) {
  messagesList.addEventListener(
    "scroll",
    () => {
      if (_ignoreProgrammaticMessagesScroll) {
        _ignoreProgrammaticMessagesScroll = false;
        return;
      }
      const distFromBottom = messagesList.scrollHeight - messagesList.scrollTop - messagesList.clientHeight;
      isMessagesListSticky = distFromBottom < 220;
      if (messagesList.scrollTop < 300 && typeof _bridgeHooks.onMessagesScrollNearTop === "function") {
        _bridgeHooks.onMessagesScrollNearTop();
      }
    },
    { passive: true }
  );
}
export const chatForm = _getById("chat-form");
export const chatInput = _getById("chat-input");
export const btnSend = _getById("btn-send");
export const chatProjectBanner = _getById("chat-project-banner");
export const chatProjectName = _getById("chat-project-name");
export const chatProjectPath = _getById("chat-project-path");
export const btnClearChatProj = _getById("btn-clear-chat-proj");
export const btnAttachFile = _getById("btn-attach-file");
export const chatFileInput = _getById("chat-file-input");
export const chatAttachmentsTray = _getById("chat-attachments-tray");
export const chatDropOverlay = _getById("chat-drop-overlay");

// Chat History & Saved Sessions DOM
export const chatHistorySidebar = _getById("chat-history-sidebar");
export const btnNewChat = _getById("btn-new-chat");
export const chatHistorySearchInput = _getById("chat-history-search");
export const btnClearChatSearch = _getById("btn-clear-chat-search");
export const chatTagFilterBar = _getById("chat-history-tag-filter-bar");
export const chatHistoryList = _getById("chat-history-list");
export const btnExportAllHistory = _getById("btn-export-all-history");
export const btnClearAllHistory = _getById("btn-clear-all-history");
export const btnToggleChatHistory = _getById("btn-toggle-chat-history");
export const chatSessionIndicator = _getById("chat-session-indicator");
export const currentChatTitle = _getById("current-chat-title");
export const btnChatHeaderTags = _getById("btn-chat-header-tags");
export const chatHeaderTagsLabel = _getById("chat-header-tags-label");
export const btnExportCurrentChat = _getById("btn-export-current-chat");
export const chatHeaderExportMenu = _getById("chat-header-export-menu");

export const CHAT_TAG_MAX_LEN = 32;
export const CHAT_TAGS_MAX_PER_SESSION = 20;
export const CHAT_TAG_UNTAGGED_FILTER = "__untagged__";
export const activeChatTagFilters = new Set();


// Projects DOM
export const createProjectForm = _getById("create-project-form");
export const projNameInput = _getById("proj-name-input");
export const projPathInput = _getById("proj-path-input");
export const btnBrowseProjFolder = _getById("btn-browse-proj-folder");
export const btnEmptyBrowseFolder = _getById("btn-empty-browse-folder");
export const projectsListContainer = _getById("projects-list-container");
export const savedProjectsCount = _getById("saved-projects-count");
export const projectsWorkspacesDrawer = _getById("projects-workspaces-drawer");
export const projectsWorkspacesDrawerBackdrop = _getById("projects-workspaces-drawer-backdrop");
export const btnToggleProjectsWorkspacesDrawer = _getById("btn-toggle-projects-workspaces-drawer");
export const btnToggleProjectsWorkspacesLabel = _getById("btn-toggle-projects-workspaces-label");
export const btnCloseProjectsWorkspacesDrawer = _getById("btn-close-projects-workspaces-drawer");
export const btnToggleFileTree = _getById("btn-toggle-file-tree");
export const editorSplitBody = _getById("editor-split-body");
export const currentOpenFilename = _getById("current-open-filename");
export const editorDirtyBadge = _getById("editor-dirty-badge");
export const editorStatusLive = _getById("editor-status-live");
export const btnRefreshFiles = _getById("btn-refresh-files");
export const btnNewFile = _getById("btn-new-file");
export const btnSaveFile = _getById("btn-save-file");
export const btnSaveFileLabel = _getById("btn-save-file-label");
export const fileTreeContainer = _getById("file-tree-container");
export const editorLoadErrorBanner = _getById("editor-load-error-banner");
export const editorLoadErrorText = _getById("editor-load-error-text");
export const btnRetryOpenFile = _getById("btn-retry-open-file");
export const codeEditorTextarea = _getById("code-editor-textarea");

// Team DOM
export const teamRosterCards = _getById("team-roster-cards");
export const teamSprintForm = _getById("team-sprint-form");
export const teamTaskInput = _getById("team-task-input");
export const btnRunTeam = _getById("btn-run-team");
export const teamTargetProjNote = _getById("team-target-proj-note");
export const teamActivityFeed = _getById("team-activity-feed");
export const teamDeliverableView = _getById("team-deliverable-view");
export const delivTabBtns = typeof document !== "undefined" ? document.querySelectorAll(".deliverables-tab-bar .deliv-tab-btn") : [];

export const btnCopyDeliverable = _getById("btn-copy-deliverable");

/**
 * Shared ARIA tablist, navigation current-page, and toggle-group controller
 * (WCAG 2.2 1.3.1, 4.1.2, G108, H97).
 */
export const AriaTabController = (() => {
  function syncAriaCurrent(buttons, isMatch, currentValue = "page") {
    Array.from(buttons || []).forEach((btn) => {
      const active = Boolean(isMatch(btn));
      btn.classList.toggle("active", active);
      if (active) {
        btn.setAttribute("aria-current", currentValue);
      } else {
        btn.removeAttribute("aria-current");
      }
    });
  }

  function syncAriaPressed(buttons, isMatch) {
    Array.from(buttons || []).forEach((btn) => {
      const pressed = Boolean(isMatch(btn));
      btn.classList.toggle("active", pressed);
      btn.setAttribute("aria-pressed", pressed ? "true" : "false");
    });
  }

  function createTablist(options) {
    const container = typeof options.container === "string"
      ? document.querySelector(options.container)
      : options.container;
    if (!container) return null;

    const tabSelector = options.tabSelector || "button";
    const tabs = Array.from(container.querySelectorAll(tabSelector));
    if (tabs.length === 0) return null;

    const getKey = options.getKey || ((tab, idx) => tab.getAttribute("data-tab") || String(idx));
    const getPanel = typeof options.getPanel === "function" ? options.getPanel : null;
    const sharedPanel = typeof options.sharedPanel === "string"
      ? document.getElementById(options.sharedPanel)
      : (options.sharedPanel || null);
    const idPrefix = options.idPrefix || "aria-tab";
    const onSelect = typeof options.onSelect === "function" ? options.onSelect : null;

    if (!container.hasAttribute("role")) {
      container.setAttribute("role", "tablist");
    }
    if (options.label && !container.hasAttribute("aria-label")) {
      container.setAttribute("aria-label", options.label);
    }

    if (sharedPanel) {
      sharedPanel.setAttribute("role", "tabpanel");
    }

    tabs.forEach((tab, idx) => {
      const key = getKey(tab, idx);
      if (!tab.id) {
        tab.id = `${idPrefix}-${key}`;
      }
      tab.setAttribute("role", "tab");

      const panel = sharedPanel || (getPanel ? getPanel(key, tab) : null);
      if (panel) {
        if (!panel.id) {
          panel.id = `${idPrefix}-panel-${key}`;
        }
        panel.setAttribute("role", "tabpanel");
        tab.setAttribute("aria-controls", panel.id);
        if (!sharedPanel) {
          panel.setAttribute("aria-labelledby", tab.id);
        }
      }
    });

    function applyState(targetKeyOrTab, { focus = false, notify = false } = {}) {
      let activeTab = null;
      if (targetKeyOrTab instanceof Element) {
        activeTab = tabs.includes(targetKeyOrTab) ? targetKeyOrTab : null;
      } else {
        activeTab = tabs.find((tab, idx) => getKey(tab, idx) === targetKeyOrTab) || null;
      }
      if (!activeTab) return null;

      const activeKey = getKey(activeTab, tabs.indexOf(activeTab));

      tabs.forEach((tab, idx) => {
        const isSelected = tab === activeTab;
        tab.classList.toggle("active", isSelected);
        tab.setAttribute("aria-selected", isSelected ? "true" : "false");
        tab.setAttribute("tabindex", isSelected ? "0" : "-1");

        if (!sharedPanel && getPanel) {
          const panel = getPanel(getKey(tab, idx), tab);
          if (panel) {
            panel.classList.toggle("hidden", !isSelected);
          }
        }
      });

      if (sharedPanel) {
        sharedPanel.setAttribute("aria-labelledby", activeTab.id);
      }

      if (focus) {
        activeTab.focus();
      }
      if (notify && onSelect) {
        onSelect(activeKey, activeTab);
      }
      return activeKey;
    }

    if (!container._ariaTablistBound) {
      container._ariaTablistBound = true;
      tabs.forEach((tab) => {
        tab.addEventListener("click", () => {
          applyState(tab, { focus: false, notify: true });
        });
      });

      container.addEventListener("keydown", (e) => {
        const currentIndex = tabs.indexOf(document.activeElement);
        if (currentIndex === -1) return;

        const isVertical =
          options.orientation === "vertical" ||
          container.getAttribute("aria-orientation") === "vertical";

        let nextIndex = null;
        if (e.key === "ArrowRight" || (isVertical && e.key === "ArrowDown")) {
          nextIndex = (currentIndex + 1) % tabs.length;
        } else if (e.key === "ArrowLeft" || (isVertical && e.key === "ArrowUp")) {
          nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
        } else if (e.key === "Home") {
          nextIndex = 0;
        } else if (e.key === "End") {
          nextIndex = tabs.length - 1;
        }

        if (nextIndex !== null) {
          e.preventDefault();
          applyState(tabs[nextIndex], { focus: true, notify: true });
        }
      });
    }

    const initialTab = tabs.find((t) => t.classList.contains("active")) || tabs[0];
    applyState(initialTab, { focus: false, notify: false });

    return {
      activate: (keyOrTab, opts = {}) => applyState(keyOrTab, { focus: false, notify: true, ...opts }),
      sync: (keyOrTab) => applyState(keyOrTab, { focus: false, notify: false }),
      getActiveKey: () => {
        const active = tabs.find((t) => t.getAttribute("aria-selected") === "true") || tabs[0];
        return active ? getKey(active, tabs.indexOf(active)) : null;
      },
      tabs,
    };
  }

  return {
    createTablist,
    syncAriaCurrent,
    syncAriaPressed,
  };
})();

// Skills DOM
export const skillsCatalogGrid = _getById("skills-catalog-grid");

// Models DOM
export const installedModelsList = _getById("installed-models-list");
export const recommendedModelsGrid = _getById("recommended-models-grid");
export const btnRefreshModels = _getById("btn-refresh-models");
export const pullModelNameInput = _getById("pull-model-name");
export const btnPullModel = _getById("btn-pull-model");
export const pullProgressContainer = _getById("pull-progress-container");
export const pullProgressBar = _getById("pull-progress-bar");
export const pullStatusText = _getById("pull-status-text");
export const pullPercentText = _getById("pull-percent-text");

// Cloud DOM
export const cloudForm = _getById("cloud-model-form");
export const cfgModelName = _getById("cfg-model-name");
export const cfgProviderUrl = _getById("cfg-provider-url");
export const cfgApiKey = _getById("cfg-api-key");
export const btnToggleKeyVis = _getById("btn-toggle-key-visibility");

// Antigravity Supervisor Log & Toggle (inside Unified Run Composer)
export const antigravityLog = _getById("antigravity-log");
export const toggleAgTeamMode = _getById("toggle-ag-team-mode");

// Toast Container & Modals
export const toastContainer = _getById("toast-container");
export const btnResetSettings = _getById("btn-reset-settings");
export const settingFontFamily = _getById("setting-font-family");
export const settingFontSize = _getById("setting-font-size");

// Slash Commands & @Agent Mentions DOM
export const slashCommandsPopup = _getById("slash-commands-popup");
export const slashCommandsList = _getById("slash-commands-list");
export const mentionAgentsPopup = _getById("mention-agents-popup");
export const mentionAgentsList = _getById("mention-agents-list");
export const mentionDivisionPills = _getById("mention-division-pills");
export const mentionPopupTitle = _getById("mention-popup-title");
export const contextMentionsPopup = _getById("context-mentions-popup");
export const contextMentionsList = _getById("context-mentions-list");
export const contextPopupTitle = _getById("context-popup-title");
export const chatAutocompleteStatus = _getById("chat-autocomplete-status");

// MCP & Plugins DOM
export const mcpStudioSplit = _getById("mcp-studio-split");
export const mcpJsonEditor = _getById("mcp-json-editor");
export const mcpJsonStatusBadge = _getById("mcp-json-status-badge");
export const mcpJsonErrorBar = _getById("mcp-json-error-bar");
export const mcpSecretWarningBanner = _getById("mcp-secret-warning-banner");
export const mcpSecretWarningText = _getById("mcp-secret-warning-text");
export const btnMcpMoveToVault = _getById("btn-mcp-move-to-vault");
export const mcpSyncBanner = _getById("mcp-sync-banner");
export const mcpSyncBannerText = _getById("mcp-sync-banner-text");
export const btnMcpReloadLatest = _getById("btn-mcp-reload-latest");
export const btnMcpKeepDraft = _getById("btn-mcp-keep-draft");
export const btnMcpImportFile = _getById("btn-mcp-import-file");
export const mcpJsonFileInput = _getById("mcp-json-file-input");
export const btnMcpFormatJson = _getById("btn-mcp-format-json");
export const btnMcpVaultSecret = _getById("btn-mcp-vault-secret");
export const btnMcpProbeChanges = _getById("btn-mcp-probe-changes");
export const btnMcpValidateApply = _getById("btn-mcp-validate-apply");
export const mcpInspectorSummary = _getById("mcp-inspector-summary");
export const mcpInspectorServerStrip = _getById("mcp-inspector-server-strip");
export const mcpInspectorServerBar = _getById("mcp-inspector-server-bar");
export const mcpInspectorServerBadges = _getById("mcp-inspector-server-badges");
export const btnMcpInspectorConnect = _getById("btn-mcp-inspector-connect");
export const mcpProbeStatusBanner = _getById("mcp-probe-status-banner");
export const mcpProbeStatusContent = _getById("mcp-probe-status-content");
export const btnMcpDismissProbe = _getById("btn-mcp-dismiss-probe");
export const mcpToolFilterInput = _getById("mcp-tool-filter-input");
export const mcpInspectorToolsList = _getById("mcp-inspector-tools-list");
export const mcpServersCount = _getById("mcp-servers-count");

export const formAddPlugin = _getById("form-add-plugin");
export const pluginNameInput = _getById("plugin-name-input");
export const pluginCatInput = _getById("plugin-cat-input");
export const pluginDescInput = _getById("plugin-desc-input");

export const preflightModal = _getById("preflight-modal");
export const btnClosePreflight = _getById("btn-close-preflight");
export const btnDismissPreflight = _getById("btn-dismiss-preflight");
export const preflightStatusItems = _getById("preflight-status-items");
export const preflightActionBox = _getById("preflight-action-box");
export const preflightActionText = _getById("preflight-action-text");
export const preflightActionButtons = _getById("preflight-action-buttons");

export async function reportStartupProgress(stage, percent) {
  try {
    const stageEl = document.getElementById("startup-overlay-stage");
    if (stageEl && stage) stageEl.textContent = stage;
    await invokeTauri("set_startup_progress", { stage: String(stage || ""), percent: Math.round(Number(percent) || 0) });
  } catch { /* ignore */ }
}

let _initialBridgeStatusPayload = null;

export function getInitialBridgeStatusPayload() {
  return _initialBridgeStatusPayload;
}

export function _markStartupPerf(name) {
  try {
    if (typeof performance !== "undefined" && typeof performance.mark === "function") {
      performance.mark(name);
    }
  } catch { /* ignore */ }
}

export async function waitForBridgeReady(maxAttempts = 12, delayMs = 250) {
  _initialBridgeStatusPayload = null;
  for (let i = 0; i < maxAttempts; i++) {
    let tId = null;
    try {
      const controller = new AbortController();
      tId = setTimeout(() => controller.abort(), 1200);
      const res = await fetch(`${API_BASE}/api/status`, { signal: controller.signal });
      clearTimeout(tId);
      tId = null;
      if (res && res.ok) {
        let payload = null;
        if (typeof res.json === "function") {
          try {
            payload = await res.json();
          } catch {
            payload = null;
          }
        }
        if (payload && typeof payload === "object") {
          _initialBridgeStatusPayload = payload;
          return payload;
        }
        return true;
      }
    } catch {
      if (tId !== null) clearTimeout(tId);
    }
    await new Promise((r) => setTimeout(r, delayMs));
  }
  return false;
}

// Runtime Accessibility Enhancer (WCAG 2.2 AA: H44, ARIA6, ARIA14, G131)
export const CONTROL_ACCESSIBLE_LABELS = Object.freeze({
  "cid-custom-input": "Custom clarification answer",
  "chat-file-input": "Attach file",
  "chat-input": "Chat message",
  "code-editor-textarea": "Code editor",
  "mcp-registry-search": "Filter MCP registry",
  "ecc-skills-search-input": "Search ECC skills",
  "agency-search-input": "Search Agency and ECC roles",
  "agency-division-filter": "Filter by division",
  "github-token-input": "GitHub Personal Access Token",
  "humanizer-voice-sample": "Writing voice sample",
  "humanizer-file-input": "Upload document for humanizer",
  "humanizer-input-text": "Input text to analyze or humanize",
  "humanizer-output-text": "Humanized output text",
  "hire-role-title": "Specialist role title",
  "hire-reports-to": "Reports to role",
  "hire-charter": "Specialist mission charter",
  "hire-skills": "Specialist skills",
  "ticket-new-title": "New ticket title",
  "ticket-new-assignee": "New ticket assignee",
  "routine-new-title": "Recurring routine title",
  "routine-new-role": "Recurring routine role",
  "pai-dialog-input": "Dialog input",
  "rag-new-collection-name": "New collection name",
  "rag-file-input": "Upload document to local RAG collection",
});

let _a11yGeneratedIdCounter = 0;
let _a11yObserver = null;
let _a11yVisibilityObserver = null;
let _a11yEnhancedContainers = new WeakSet();
let _a11yDeferredScheduled = false;

const DEFERRED_OVERLAY_SELECTOR = [
  '.modal-backdrop',
  '[role="dialog"][aria-modal="true"]',
  '#cowork-handoff-modal',
  '#security-verification-drawer',
  '#vram-inspector-drawer',
  '#model-load-settings-drawer',
  '#desktop-context-menu',
  '#msg-selection-popover',
  '#floating-download-widget',
  '#floating-update-widget',
  '#hugur-mcp-app-drawer',
].join(', ');

function _isElementVisibleForA11y(el) {
  if (!el || el.nodeType !== 1) return false;
  if (el.hasAttribute && el.hasAttribute("hidden")) return false;
  if (el.classList) {
    if (el.classList.contains("hidden") || el.classList.contains("collapsed")) return false;
    if (el.classList.contains("tab-view") && !el.classList.contains("active")) return false;
  }
  if (el.style && el.style.display === "none") return false;
  return true;
}

function _dedupeContainerRoots(candidates) {
  const unique = [];
  for (const el of candidates) {
    if (!el || el.nodeType !== 1) continue;
    if (unique.includes(el)) continue;
    unique.push(el);
  }
  return unique.filter(
    (el) => !unique.some((other) => other !== el && typeof other.contains === "function" && other.contains(el))
  );
}

export function getVisibleStartupAccessibilityRoots() {
  if (typeof document === "undefined") return [];
  const candidates = [];
  const pushById = (id) => {
    const el = typeof document.getElementById === "function" ? document.getElementById(id) : null;
    if (el) candidates.push(el);
  };

  pushById("desktop-titlebar");
  pushById("app-sidebar");
  if (typeof document.querySelector === "function") {
    const topNav = document.querySelector(".top-nav");
    if (topNav) candidates.push(topNav);
  }
  pushById("runtime-telemetry-bar");

  const activeViews = typeof document.querySelectorAll === "function"
    ? Array.from(document.querySelectorAll(".tab-view.active"))
    : [];
  if (activeViews.length > 0) {
    activeViews.forEach((view) => candidates.push(view));
  } else {
    pushById("view-chat");
  }

  pushById("startup-resource-overlay");
  pushById("toast-container");

  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll(DEFERRED_OVERLAY_SELECTOR).forEach((el) => {
      if (_isElementVisibleForA11y(el)) {
        candidates.push(el);
      }
    });
  }

  return _dedupeContainerRoots(candidates);
}

export function getDeferredAccessibilityRoots() {
  if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return [];
  const candidates = [];
  document.querySelectorAll(".tab-view").forEach((view) => {
    if (!_a11yEnhancedContainers.has(view) && !_isElementVisibleForA11y(view)) {
      candidates.push(view);
    }
  });
  document.querySelectorAll(DEFERRED_OVERLAY_SELECTOR).forEach((el) => {
    if (!_a11yEnhancedContainers.has(el) && !_isElementVisibleForA11y(el)) {
      candidates.push(el);
    }
  });
  return _dedupeContainerRoots(candidates);
}

export function ensureContainerAccessibilityEnhanced(container) {
  if (!container || container.nodeType !== 1) return false;
  if (_a11yEnhancedContainers.has(container)) return false;
  enhanceControlAccessibility(container);
  _a11yEnhancedContainers.add(container);
  return true;
}

export function scheduleDeferredAccessibilityEnhancement() {
  if (_a11yDeferredScheduled) return;
  const queue = getDeferredAccessibilityRoots();
  if (queue.length === 0) {
    _markStartupPerf("hugur:startup:a11y-deferred-end");
    return;
  }
  _a11yDeferredScheduled = true;

  const scheduleSlice = (cb) => {
    if (typeof window !== "undefined" && typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(cb, { timeout: 1500 });
    } else {
      setTimeout(() => cb({ timeRemaining: () => 8, didTimeout: true }), 32);
    }
  };

  let idx = 0;
  const runSlice = (deadline) => {
    let processedInSlice = 0;
    while (idx < queue.length) {
      const container = queue[idx++];
      if (container && container.isConnected !== false) {
        ensureContainerAccessibilityEnhanced(container);
      }
      processedInSlice += 1;
      const remaining = deadline && typeof deadline.timeRemaining === "function" ? deadline.timeRemaining() : 0;
      if (remaining < 4 && processedInSlice >= 2) {
        break;
      }
    }
    if (idx < queue.length) {
      scheduleSlice(runSlice);
    } else {
      if (_a11yVisibilityObserver) {
        _a11yVisibilityObserver.disconnect();
        _a11yVisibilityObserver = null;
      }
      _a11yDeferredScheduled = false;
      _markStartupPerf("hugur:startup:a11y-deferred-end");
    }
  };

  scheduleSlice(runSlice);
}

export function _escapeCssIdent(value) {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(value);
  }
  return String(value).replace(/([^\w-])/g, "\\$1");
}

export function _hasProgrammaticLabel(control) {
  if (!control || control.nodeType !== 1) return true;
  if ((control.getAttribute("aria-label") || "").trim()) return true;
  if ((control.getAttribute("aria-labelledby") || "").trim()) return true;
  if (control.closest("label")) return true;
  if (control.id) {
    const escapedId = _escapeCssIdent(control.id);
    if (document.querySelector(`label[for="${escapedId}"]`)) return true;
  }
  return false;
}

export function _isLabelableFormControl(el) {
  if (!el || el.nodeType !== 1) return false;
  const tag = el.tagName;
  if (tag === "SELECT" || tag === "TEXTAREA") return true;
  if (tag === "INPUT") {
    const type = (el.getAttribute("type") || "text").toLowerCase();
    return type !== "hidden" && type !== "submit" && type !== "button" && type !== "reset";
  }
  return false;
}

export function _collectMatchingElements(root, selector) {
  const results = [];
  if (!root) return results;
  if (root.nodeType === 1 && typeof root.matches === "function" && root.matches(selector)) {
    results.push(root);
  }
  if (typeof root.querySelectorAll === "function") {
    root.querySelectorAll(selector).forEach((el) => results.push(el));
  }
  return results;
}

export function enhanceControlAccessibility(root = document) {
  if (!root) return;

  // 1. Pair .form-group <label class="form-label"> missing `for` with its sibling control (H44)
  const formGroups = _collectMatchingElements(root, ".form-group");
  formGroups.forEach((group) => {
    const labels = group.querySelectorAll("label.form-label:not([for])");
    labels.forEach((label) => {
      if (label.closest(".form-group") !== group) return;
      if (label.querySelector("input, select, textarea")) return;

      const candidates = group.querySelectorAll("input, select, textarea");
      let target = null;
      for (const candidate of candidates) {
        if (candidate.closest(".form-group") !== group) continue;
        if (!_isLabelableFormControl(candidate)) continue;
        if (_hasProgrammaticLabel(candidate)) continue;
        target = candidate;
        break;
      }

      if (target) {
        if (!target.id) {
          _a11yGeneratedIdCounter += 1;
          target.id = `hugur-a11y-field-${_a11yGeneratedIdCounter}`;
        }
        label.htmlFor = target.id;
      }
    });
  });

  // 2. Apply concise labels from central ID map (G131) or fallback for unlabeled controls
  const controls = _collectMatchingElements(root, "input, select, textarea");
  controls.forEach((control) => {
    if (!_isLabelableFormControl(control)) return;
    if (_hasProgrammaticLabel(control)) return;

    const mappedLabel = control.id ? CONTROL_ACCESSIBLE_LABELS[control.id] : "";
    if (mappedLabel) {
      control.setAttribute("aria-label", mappedLabel);
      return;
    }

    const fallback = (control.getAttribute("title") || control.getAttribute("placeholder") || "").trim();
    if (fallback) {
      control.setAttribute("aria-label", fallback);
    }
  });

  // 3. Promote `title` to `aria-label` (ARIA6/ARIA14) and hide inner SVGs on icon-only buttons
  const buttons = _collectMatchingElements(root, "button");
  buttons.forEach((btn) => {
    const visibleText = (btn.textContent || "").trim();
    const hasReadableText = /[A-Za-z0-9]/.test(visibleText);
    if (hasReadableText) return;

    if (!(btn.getAttribute("aria-label") || "").trim() && !(btn.getAttribute("aria-labelledby") || "").trim()) {
      const title = (btn.getAttribute("title") || "").trim();
      if (title) {
        btn.setAttribute("aria-label", title);
      }
    }

    btn.querySelectorAll("svg").forEach((svg) => {
      if (!svg.hasAttribute("aria-hidden")) {
        svg.setAttribute("aria-hidden", "true");
      }
    });
  });
}

export function initAccessibilityEnhancer({ deferHidden = true } = {}) {
  _a11yEnhancedContainers = new WeakSet();
  _a11yDeferredScheduled = false;

  const visibleRoots = deferHidden ? getVisibleStartupAccessibilityRoots() : [];
  if (deferHidden && visibleRoots.length > 0) {
    visibleRoots.forEach((root) => {
      ensureContainerAccessibilityEnhanced(root);
    });
  } else {
    enhanceControlAccessibility(document);
  }

  if (_a11yVisibilityObserver) {
    _a11yVisibilityObserver.disconnect();
    _a11yVisibilityObserver = null;
  }

  if (deferHidden && typeof MutationObserver === "function") {
    const deferredRoots = getDeferredAccessibilityRoots();
    if (deferredRoots.length > 0) {
      _a11yVisibilityObserver = new MutationObserver((mutations) => {
        for (const mutation of mutations) {
          const target = mutation.target;
          if (!target || target.nodeType !== 1) continue;
          if (_a11yEnhancedContainers.has(target)) continue;
          if (_isElementVisibleForA11y(target)) {
            ensureContainerAccessibilityEnhanced(target);
          }
        }
      });
      deferredRoots.forEach((root) => {
        _a11yVisibilityObserver.observe(root, {
          attributes: true,
          attributeFilter: ["class", "style", "hidden"],
        });
      });
    }
  }

  if (_a11yObserver) {
    _a11yObserver.disconnect();
  }

  const excludedContainers = ["messages-list", "chat-messages"]
    .map((id) => document.getElementById(id))
    .filter(Boolean);
  const isExcludedNode = (node) =>
    excludedContainers.some((excluded) => node === excluded || excluded.contains(node));

  _a11yObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      if (mutation.type !== "childList" || !mutation.addedNodes.length) continue;
      for (const node of mutation.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (isExcludedNode(node)) continue;
        if (node.dataset && node.dataset.a11yEnhanced === "true") continue;
        enhanceControlAccessibility(node);
      }
    }
  });

  const observedContainers = new Set();
  const containerIds = [
    "toast-container",
    "chat-attachments-tray",
    "chat-history-list",
    "cloud-providers-hub",
    "mcp-studio-split",
    "mcp-verified-registry-grid",
    "skills-catalog-grid",
    "ecc-skills-grid",
    "agency-catalog-grid",
    "team-roster-cards",
  ];
  containerIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el && !isExcludedNode(el)) observedContainers.add(el);
  });
  document.querySelectorAll(".modal-backdrop").forEach((modal) => {
    if (!isExcludedNode(modal)) observedContainers.add(modal);
  });

  observedContainers.forEach((container) => {
    _a11yObserver.observe(container, { childList: true, subtree: true });
  });
}

export function hydrateDeferredStartupCatalogs() {
  if (typeof _bridgeHooks.onHydrateDeferredStartupCatalogs === "function") {
    return _bridgeHooks.onHydrateDeferredStartupCatalogs();
  }
  if (typeof console !== "undefined" && typeof console.warn === "function") {
    console.warn("[bridge] hydrateDeferredStartupCatalogs() invoked before registerBridgeHooks()");
  }
  return undefined;
}

// Cross-module state setters
export function __set__ignoreProgrammaticMessagesScroll(next) {
  _ignoreProgrammaticMessagesScroll = next;
  return _ignoreProgrammaticMessagesScroll;
}
export function __set__programmaticMessagesScrollToken(next) {
  _programmaticMessagesScrollToken = next;
  return _programmaticMessagesScrollToken;
}
export function __set_isMessagesListSticky(next) {
  isMessagesListSticky = next;
  return isMessagesListSticky;
}
