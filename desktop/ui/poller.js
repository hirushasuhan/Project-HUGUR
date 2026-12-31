/**
 * HUGUR Studio Visibility-Aware Single-Flight Poller
 * - Schedules polling loops with recursive setTimeout after each run finishes
 * - Enforces a per-poller inFlight guard so slow responses never stack concurrent requests
 * - Registers one central document visibilitychange listener (with deduplicated window focus fallback)
 *   to pause idle pollers or throttle active job pollers when the window is hidden in the system tray
 */
(function (global) {
  "use strict";

  const activePollers = new Set();
  let visibilityListenersBound = false;
  let useDocumentListeners = true;
  let boundDomListenerCount = 0;
  let wasHidden = false;

  function isDocumentHidden() {
    try {
      return Boolean(typeof document !== "undefined" && document && document.hidden === true);
    } catch {
      return false;
    }
  }

  let isHiddenFn = isDocumentHidden;

  function getHiddenState() {
    try {
      return Boolean(isHiddenFn());
    } catch {
      return false;
    }
  }

  function notifyHidden() {
    wasHidden = true;
    for (const entry of Array.from(activePollers)) {
      entry.onBecameHidden();
    }
  }

  function notifyVisible() {
    const shouldResume = wasHidden || Array.from(activePollers).some((entry) => entry.isHiddenState());
    wasHidden = false;
    if (!shouldResume) return;
    for (const entry of Array.from(activePollers)) {
      entry.onBecameVisible();
    }
  }

  function handleVisibilityChange() {
    if (getHiddenState()) {
      notifyHidden();
    } else {
      notifyVisible();
    }
  }

  function handleWindowFocus() {
    if (!getHiddenState() && wasHidden) {
      notifyVisible();
    }
  }

  function detachVisibilityListeners() {
    if (!visibilityListenersBound) return;
    visibilityListenersBound = false;
    if (typeof document !== "undefined" && document && typeof document.removeEventListener === "function") {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    }
    if (typeof global !== "undefined" && global && typeof global.removeEventListener === "function") {
      global.removeEventListener("focus", handleWindowFocus);
    }
    boundDomListenerCount = 0;
  }

  function ensureVisibilityListeners() {
    wasHidden = getHiddenState();
    if (!useDocumentListeners || visibilityListenersBound) return;
    visibilityListenersBound = true;
    boundDomListenerCount = 0;

    if (typeof document !== "undefined" && document && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", handleVisibilityChange);
      boundDomListenerCount += 1;
    }
    if (typeof global !== "undefined" && global && typeof global.addEventListener === "function") {
      global.addEventListener("focus", handleWindowFocus);
      boundDomListenerCount += 1;
    }
  }

  function configureVisibility(opts) {
    const cfg = opts || {};
    if (typeof cfg.isHidden === "function") {
      isHiddenFn = cfg.isHidden;
    } else if (cfg.isHidden === null) {
      isHiddenFn = isDocumentHidden;
    }
    if (typeof cfg.useDocumentListeners === "boolean") {
      useDocumentListeners = cfg.useDocumentListeners;
      if (!useDocumentListeners) {
        detachVisibilityListeners();
      } else if (activePollers.size > 0) {
        ensureVisibilityListeners();
      }
    }
    wasHidden = getHiddenState();
  }

  function notifyVisibilityChange(hidden) {
    const isNowHidden = typeof hidden === "boolean" ? hidden : getHiddenState();
    if (isNowHidden) {
      notifyHidden();
    } else {
      notifyVisible();
    }
  }

  /**
   * Create a managed single-flight, visibility-aware poller.
   *
   * @param {Object} options
   * @param {Function} options.run - Async or sync tick callback receiving { hidden, reason }
   * @param {number} options.intervalMs - Polling delay in ms while window is visible
   * @param {number|null} [options.hiddenIntervalMs=null] - Delay in ms while hidden; null/0 pauses completely
   * @param {boolean} [options.immediate=false] - Run immediately on start() when permitted by visibility
   * @param {boolean} [options.refreshOnVisible=true] - Run one immediate guarded tick on hidden -> visible
   * @param {boolean} [options.autoStart=true] - Start automatically upon creation
   * @param {string} [options.name="poller"] - Diagnostic label
   * @param {Function|null} [options.onError=null] - Optional error handler
   */
  function createManagedPoller(options) {
    const opts = options || {};
    if (typeof opts.run !== "function") {
      throw new TypeError("createManagedPoller requires a run() function");
    }

    const intervalMs = Math.max(1, Number(opts.intervalMs) || 1000);
    const hiddenIntervalMs =
      opts.hiddenIntervalMs && Number(opts.hiddenIntervalMs) > 0
        ? Number(opts.hiddenIntervalMs)
        : null;
    const immediate = Boolean(opts.immediate);
    const refreshOnVisible = opts.refreshOnVisible !== false;
    const autoStart = opts.autoStart !== false;
    const name = String(opts.name || "poller");
    const onError = typeof opts.onError === "function" ? opts.onError : null;

    ensureVisibilityListeners();

    let active = false;
    let inFlight = false;
    let timeoutId = null;
    let pausedWhileHidden = false;
    let throttledWhileHidden = false;

    function clearPendingTimer() {
      if (timeoutId !== null) {
        clearTimeout(timeoutId);
        timeoutId = null;
      }
    }

    function scheduleNext() {
      clearPendingTimer();
      if (!active) return;

      const hidden = getHiddenState();
      if (hidden) {
        if (hiddenIntervalMs !== null) {
          pausedWhileHidden = false;
          throttledWhileHidden = true;
          timeoutId = setTimeout(() => {
            timeoutId = null;
            trigger("interval");
          }, hiddenIntervalMs);
        } else {
          pausedWhileHidden = true;
          throttledWhileHidden = false;
        }
        return;
      }

      pausedWhileHidden = false;
      throttledWhileHidden = false;
      timeoutId = setTimeout(() => {
        timeoutId = null;
        trigger("interval");
      }, intervalMs);
    }

    async function trigger(reason) {
      if (!active || inFlight) return;
      clearPendingTimer();

      const hidden = getHiddenState();
      if (hidden && hiddenIntervalMs === null && reason !== "manual") {
        pausedWhileHidden = true;
        throttledWhileHidden = false;
        return;
      }

      inFlight = true;
      try {
        await opts.run({ hidden, reason });
      } catch (err) {
        if (onError) {
          try {
            onError(err);
          } catch { /* ignore */ }
        } else if (typeof console !== "undefined" && console.warn) {
          console.warn(`[Poller:${name}] tick error:`, err);
        }
      } finally {
        inFlight = false;
        if (active) {
          scheduleNext();
        }
      }
    }

    const registryEntry = {
      name,
      isHiddenState() {
        return pausedWhileHidden || throttledWhileHidden;
      },
      onBecameHidden() {
        if (!active) return;
        clearPendingTimer();
        if (!inFlight) {
          scheduleNext();
        }
      },
      onBecameVisible() {
        if (!active) return;
        clearPendingTimer();
        pausedWhileHidden = false;
        throttledWhileHidden = false;
        if (refreshOnVisible) {
          trigger("visible");
        } else if (!inFlight) {
          scheduleNext();
        }
      },
      stop() {
        handle.stop();
      },
    };

    const handle = {
      name,
      start() {
        if (active) return handle;
        active = true;
        pausedWhileHidden = false;
        throttledWhileHidden = false;
        activePollers.add(registryEntry);

        if (immediate) {
          if (!getHiddenState() || hiddenIntervalMs !== null) {
            trigger("initial");
          } else {
            pausedWhileHidden = true;
          }
        } else {
          scheduleNext();
        }
        return handle;
      },
      stop() {
        if (!active && timeoutId === null) return handle;
        active = false;
        pausedWhileHidden = false;
        throttledWhileHidden = false;
        clearPendingTimer();
        activePollers.delete(registryEntry);
        return handle;
      },
      triggerNow() {
        return trigger("manual");
      },
      isRunning() {
        return active;
      },
      isInFlight() {
        return inFlight;
      },
    };

    if (autoStart) {
      handle.start();
    }

    return handle;
  }

  const api = {
    createManagedPoller,
    configureVisibility,
    notifyVisibilityChange,
    getBoundDomListenerCount() {
      return boundDomListenerCount;
    },
    getActivePollerCount() {
      return activePollers.size;
    },
    stopAll() {
      for (const entry of Array.from(activePollers)) {
        entry.stop();
      }
    },
  };

  global.createManagedPoller = createManagedPoller;
  global.HugurPoller = api;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
