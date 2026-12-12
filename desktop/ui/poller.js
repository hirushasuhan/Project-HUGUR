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
  let wasHidden = false;

  function isDocumentHidden() {
    try {
      return Boolean(typeof document !== "undefined" && document && document.hidden === true);
    } catch (_) {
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
    if (isDocumentHidden()) {
      notifyHidden();
    } else {
      notifyVisible();
    }
  }

  function handleWindowFocus() {
    if (!isDocumentHidden() && wasHidden) {
      notifyVisible();
    }
  }

  function ensureVisibilityListeners() {
    if (visibilityListenersBound) return;
    visibilityListenersBound = true;
    wasHidden = isDocumentHidden();

    if (typeof document !== "undefined" && document && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", handleVisibilityChange);
    }
    if (typeof global !== "undefined" && global && typeof global.addEventListener === "function") {
      global.addEventListener("focus", handleWindowFocus);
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

      const hidden = isDocumentHidden();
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

      const hidden = isDocumentHidden();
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
          } catch (_) {}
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
          if (!isDocumentHidden() || hiddenIntervalMs !== null) {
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
