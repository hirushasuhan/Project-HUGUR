/**
 * Hugur Bridge Connection Store & Bounded Pollers UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurBridgePollerStore (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurBridgePollerStore = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  function createBridgePollerStore(host) {
    const h = host || root || {};
    if (!h.window) h.window = h;
    if (!h.setTimeout) h.setTimeout = setTimeout;
    if (!h.clearTimeout) h.clearTimeout = clearTimeout;
    if (!h.console) h.console = console;

const BridgeConnectionStore = {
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
    const dot = h.document.getElementById("server-status-dot");
    const label = h.document.getElementById("server-status-text");
    const reconnectBtn = h.document.getElementById("btn-bridge-reconnect");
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
    if (typeof h.updateEngineHealthPopoverState === "function") {
      const popoverState =
        this.state === "ready"
          ? "online"
          : this.state === "degraded"
            ? "degraded"
            : "offline";
      h.updateEngineHealthPopoverState(popoverState);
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
    const reconnectBtn = h.document.getElementById("btn-bridge-reconnect");
    if (reconnectBtn) {
      reconnectBtn.disabled = true;
      reconnectBtn.textContent = "Checking...";
    }
    try {
      const ok = await h.checkServerHealth({ manual: true });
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

async function fetchBridgeJson(pathOrUrl, options = {}) {
  const {
    timeoutMs = 8000,
    skipHealthSync = false,
    signal: callerSignal,
    ...fetchOpts
  } = options || {};

  const url = typeof pathOrUrl === "string" && pathOrUrl.startsWith("/")
    ? `${h.API_BASE}${pathOrUrl}`
    : pathOrUrl;

  const controller = new AbortController();
  let timedOut = false;
  const timerId = h.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, Math.max(500, Number(timeoutMs) || 8000));

  const onCallerAbort = () => controller.abort();
  if (callerSignal) {
    if (callerSignal.aborted) {
      h.clearTimeout(timerId);
      return { ok: false, kind: "aborted", status: 0, message: "Request was cancelled." };
    }
    callerSignal.addEventListener("abort", onCallerAbort, { once: true });
  }

  try {
    const res = await h.fetch(url, { ...fetchOpts, signal: controller.signal });
    h.clearTimeout(timerId);
    if (callerSignal) callerSignal.removeEventListener("abort", onCallerAbort);

    let data = null;
    try {
      data = await res.json();
    } catch (_) {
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
      h.setTimeout(() => { h.checkServerHealth(); }, 0);
    }

    return { ok: true, status: res.status, data };
  } catch (_) {
    h.clearTimeout(timerId);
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

function createBoundedPoller({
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
    if (stopWhenHidden && typeof h.isAppWindowHidden === "function" && h.isAppWindowHidden()) {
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
      h.clearTimeout(timerId);
      timerId = null;
    }
    if (activeAbortController) {
      const ctrl = activeAbortController;
      activeAbortController = null;
      try {
        ctrl.abort();
      } catch (_) {}
    }
  };

  const scheduleNext = (delay) => {
    if (stopped) return;
    if (timerId !== null) {
      h.clearTimeout(timerId);
      timerId = null;
    }
    timerId = h.setTimeout(runTick, delay);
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
      h.console.warn("Bounded poller tick callback error:", tickErr);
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

const _officeFallbackPoller = (() => {
  let _poller = null;
  return {
    start() {
      if (_poller && _poller.isRunning()) return;
      if (!h._activeOfficeSubscription || h.isAppWindowHidden()) return;
      const { runId = "", taskId = "" } = h._activeOfficeSubscription;
      let statusPath = "/api/team/status";
      if (runId) statusPath += `?run_id=${encodeURIComponent(runId)}`;
      else if (taskId) statusPath += `?task_id=${encodeURIComponent(taskId)}`;
      _poller = createBoundedPoller({
        url: statusPath,
        intervalMs: 850,
        maxConsecutiveFailures: 5,
        timeoutMs: 8000,
        stopWhenHidden: true,
        shouldRun: () => Boolean(h._activeOfficeSubscription && !h.isAppWindowHidden()),
        onTick: (data) => {
          if (!h._activeOfficeSubscription || h.isAppWindowHidden()) {
            return true;
          }
          if (data && data.success) {
            applyOfficeStatusSnapshot(data, { fromFullFetch: true });
          }
          return !h._activeOfficeSubscription;
        },
        onError: (errInfo) => {
          _poller = null;
          handleOfficePollingError(errInfo, runId, taskId);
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

function stopForegroundFallbackPollers() {
  h._healthFallbackPoller.stop();
  h._memoryFallbackPoller.stop();
  _officeFallbackPoller.stop();
  h._updateFallbackPoller.stop();
}

function stopAllFallbackPollers() {
  stopForegroundFallbackPollers();
  h._coworkFallbackPoller.stop();
}

function syncFallbackPollers() {
  if (h._sseConnected) {
    stopAllFallbackPollers();
    return;
  }
  if (h.isAppWindowHidden()) {
    stopForegroundFallbackPollers();
    if (h._trackedSoloCoworkTasks.size > 0) {
      h._coworkFallbackPoller.start(false);
    } else {
      h._coworkFallbackPoller.stop();
    }
    return;
  }
  // Visible and SSE unavailable -> run single-flight fallback pollers
  h._healthFallbackPoller.start(false);
  h._memoryFallbackPoller.start(false);
  if (h._activeOfficeSubscription) {
    _officeFallbackPoller.start(false);
  } else {
    _officeFallbackPoller.stop();
  }
  if (h._isSoftwareUpdateActive) {
    h._updateFallbackPoller.start(false);
  } else {
    h._updateFallbackPoller.stop();
  }
  if (h._trackedSoloCoworkTasks.size > 0) {
    h._coworkFallbackPoller.start(false);
  } else {
    h._coworkFallbackPoller.stop();
  }
}

function handleOfficePollingError(errInfo, runId = "", taskId = "") {
  const sub = h._activeOfficeSubscription;
  h._activeOfficeSubscription = null;
  h._activeOfficeRunId = "";
  if (h.btnRunTeam) h.btnRunTeam.disabled = false;

  const errMsg = errInfo && errInfo.status === 404
    ? "Virtual Office sprint status was not found (the local bridge may have restarted)."
    : errInfo && errInfo.status === 403
      ? "Bridge rejected Virtual Office status polling (HTTP 403). Check your local session token or origin."
      : ((errInfo && errInfo.message) || "Lost connection to the local HUGUR bridge during the sprint.");

  if (h.teamActivityFeed) {
    h.renderPanelErrorState(h.teamActivityFeed, {
      message: errMsg,
      onRetry: () => h.fetchOfficeStatusOnce(runId, taskId, false),
      panelKey: "team-status",
    });
  }
  if (sub && typeof sub.onComplete === "function") {
    sub.onComplete({ status: "FAILED", error: errMsg });
  } else if (typeof h.showToast === "function") {
    h.showToast(errMsg, "error");
  }
}

function mergeOfficeDeltaIntoState(delta) {
  const runId = delta.run_id || "";
  const incomingSeq = Number(delta.seq || 0);
  const sameRun = Boolean(h._lastOfficeState && (!runId || !h._lastOfficeState.run_id || h._lastOfficeState.run_id === runId));

  if (sameRun && incomingSeq > 0 && h._lastOfficeSeq > 0) {
    if (incomingSeq <= h._lastOfficeSeq) {
      return { ignored: true, state: h._lastOfficeState, hasNewMessages: false };
    }
    if (incomingSeq > h._lastOfficeSeq + 1) {
      h.triggerOfficeResync(runId);
    }
  } else if (!sameRun && runId && incomingSeq > 1) {
    h.triggerOfficeResync(runId);
  }

  const base = sameRun && h._lastOfficeState
    ? h._lastOfficeState
    : {
        run_id: runId,
        status: delta.status || "RUNNING",
        overall_progress_pct: Number(delta.overall_progress_pct || 0),
        active_role: delta.active_role || "project_manager",
        current_handoff: null,
        execution_policy: (h._lastOfficeState && h._lastOfficeState.execution_policy) || {},
        roles: {},
        tickets: (h._lastOfficeState && h._lastOfficeState.tickets) || {},
        budget: (h._lastOfficeState && h._lastOfficeState.budget) || {},
        office_control: (h._lastOfficeState && h._lastOfficeState.office_control) || h._lastOfficeControlSnapshot || {},
        messages: [],
      };

  const merged = { ...base };
  const scalarKeys = [
    "run_id",
    "seq",
    "status",
    "overall_progress_pct",
    "active_role",
    "current_handoff",
    "execution_policy",
    "task",
    "cowork_task_id",
    "error",
    "updated_at",
    "tickets",
    "budget",
    "office_control",
    "plan",
    "specialist_assets",
    "code_updates",
    "qa_verdict",
    "explorer_findings",
    "citations",
    "critical_files",
    "debug_report",
  ];
  scalarKeys.forEach((k) => {
    if (Object.prototype.hasOwnProperty.call(delta, k)) {
      merged[k] = delta[k];
    }
  });

  const roleUpdates = (delta.roles_patch && typeof delta.roles_patch === "object")
    ? delta.roles_patch
    : ((delta.roles && typeof delta.roles === "object") ? delta.roles : null);
  if (roleUpdates) {
    merged.roles = { ...(base.roles || {}) };
    Object.keys(roleUpdates).forEach((rid) => {
      merged.roles[rid] = roleUpdates[rid];
    });
  }

  let hasNewMessages = false;
  if (Array.isArray(delta.messages_append) && delta.messages_append.length > 0) {
    const existingMsgs = Array.isArray(base.messages) ? base.messages.slice() : [];
    const seen = new Set(existingMsgs.map((m) => (m && m.id !== undefined ? `id:${m.id}` : JSON.stringify(m))));
    delta.messages_append.forEach((m) => {
      const key = m && m.id !== undefined ? `id:${m.id}` : JSON.stringify(m);
      if (!seen.has(key)) {
        seen.add(key);
        existingMsgs.push(m);
        hasNewMessages = true;
      }
    });
    merged.messages = existingMsgs.length > 200 ? existingMsgs.slice(-200) : existingMsgs;
  } else if (Array.isArray(delta.messages) && delta.messages.length > 0) {
    merged.messages = delta.messages;
    hasNewMessages = true;
  }

  if (delta.revisions && typeof delta.revisions === "object") {
    h._lastOfficeRevisions = { ...(h._lastOfficeRevisions || {}), ...delta.revisions };
    merged.revisions = { ...h._lastOfficeRevisions };
  }

  if (runId) h._lastOfficeRunId = runId;
  if (incomingSeq > 0) h._lastOfficeSeq = incomingSeq;
  return { ignored: false, state: merged, hasNewMessages };
}

function updateCurrentDeliverablesFromSnap(snap) {
  if (!snap || typeof snap !== "object") return;
  if (snap.plan || snap.explorer_findings || snap.specialist_assets || snap.qa_verdict || (snap.code_updates && Object.keys(snap.code_updates).length > 0)) {
    h.currentDeliverables = {
      plan: snap.plan || h.currentDeliverables.plan || "",
      specialist: snap.specialist_assets || h.currentDeliverables.specialist || "",
      code: (snap.code_updates && Object.keys(snap.code_updates).length > 0) ? snap.code_updates : (h.currentDeliverables.code || {}),
      qa: snap.qa_verdict || h.currentDeliverables.qa || "",
      explorer_findings: snap.explorer_findings || h.currentDeliverables.explorer_findings || "",
      citations: snap.citations || h.currentDeliverables.citations || [],
      critical_files: snap.critical_files || h.currentDeliverables.critical_files || [],
      debug_report: snap.debug_report || h.currentDeliverables.debug_report || {},
    };
  }
}

function applyOfficeStatusSnapshot(snap, opts = {}) {
  if (!snap || typeof snap !== "object") return;
  let merged = snap;
  let hasNewMessages = false;

  if (snap.delta === true) {
    const res = mergeOfficeDeltaIntoState(snap);
    if (res.ignored) return;
    merged = res.state;
    hasNewMessages = res.hasNewMessages;
  } else {
    merged = snap;
    if (snap.run_id) h._lastOfficeRunId = snap.run_id;
    if (typeof snap.seq === "number") h._lastOfficeSeq = snap.seq;
    if (snap.revisions && typeof snap.revisions === "object") {
      h._lastOfficeRevisions = { ...(h._lastOfficeRevisions || {}), ...snap.revisions };
    }
    hasNewMessages = Array.isArray(snap.messages) && snap.messages.length > 0;
  }

  h._lastOfficeState = merged;
  if (merged.office_control) {
    h._lastOfficeControlSnapshot = { ...(merged.office_control || {}), budget: merged.budget || (merged.office_control || {}).budget };
  }

  updateCurrentDeliverablesFromSnap(merged);

  if (!opts.silentRender) {
    h.scheduleVirtualOfficeRender({ messages: hasNewMessages });
  }

  const st = String(merged.status || "").toUpperCase();
  if (st === "RUNNING" && merged.run_id && !h._activeOfficeSubscription) {
    h._activeOfficeRunId = merged.run_id;
    ensureOfficePolling(merged.run_id, "");
  } else if (st === "COMPLETED" || st === "FAILED" || st === "CANCELLED") {
    const sub = h._activeOfficeSubscription;
    const expectedRunId = sub ? (sub.runId || (sub.taskId ? `cowork_${sub.taskId}` : "")) : "";
    if (!expectedRunId || !merged.run_id || merged.run_id === expectedRunId) {
      h._activeOfficeSubscription = null;
      _officeFallbackPoller.stop();
      h._activeOfficeRunId = "";
      if (h.btnRunTeam) h.btnRunTeam.disabled = false;

      const finishLifecycle = (finalSnap) => {
        updateCurrentDeliverablesFromSnap(finalSnap);
        if (st === "COMPLETED") {
          if (typeof h.renderDeliverableTab === "function") h.renderDeliverableTab("plan");
          if (h.activeProjectPath && typeof h.loadProjectFiles === "function") h.loadProjectFiles(h.activeProjectPath);
        }
        if (typeof h.loadCoworkData === "function") h.loadCoworkData();
        if (sub && typeof sub.onComplete === "function") {
          sub.onComplete(finalSnap);
        }
      };

      const needsFullDeliverables = (
        st === "COMPLETED" &&
        snap.delta === true &&
        !opts.fromFullFetch &&
        merged.run_id &&
        !merged.plan &&
        !merged.qa_verdict &&
        !(merged.code_updates && Object.keys(merged.code_updates).length > 0) &&
        typeof h.fetch === "function"
      );
      if (needsFullDeliverables) {
        h.fetchOfficeStatusOnce(merged.run_id, "", false, { silentRender: !h.isVirtualOfficeVisible() })
          .then((fullSnap) => finishLifecycle(fullSnap || merged))
          .catch(() => finishLifecycle(merged));
      } else {
        finishLifecycle(merged);
      }
    }
  }
}

function ensureOfficePolling(runId = "", taskId = "", onComplete = null) {
  _officeFallbackPoller.stop();
  h._activeOfficeSubscription = { runId, taskId, onComplete };
  if (!h._sseConnected && !h.isAppWindowHidden()) {
    _officeFallbackPoller.start();
  }
}

    return {
      BridgeConnectionStore,
      fetchBridgeJson,
      createBoundedPoller,
      _officeFallbackPoller,
      stopForegroundFallbackPollers,
      stopAllFallbackPollers,
      syncFallbackPollers,
      handleOfficePollingError,
      mergeOfficeDeltaIntoState,
      updateCurrentDeliverablesFromSnap,
      applyOfficeStatusSnapshot,
      ensureOfficePolling,
    };
  }

  let _defaultInstance = null;

  function bindHost(host) {
    _defaultInstance = createBridgePollerStore(host);
    return _defaultInstance;
  }

  return {
    createBridgePollerStore,
    bindHost,
    get instance() {
      if (!_defaultInstance) _defaultInstance = createBridgePollerStore(root);
      return _defaultInstance;
    },
  };
});
