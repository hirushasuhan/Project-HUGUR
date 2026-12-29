/**
 * Hugur SSE Consumers UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurSseConsumers (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurSseConsumers = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  let _host = null;

  function bindHost(host) {
    _host = host || null;
  }

  function _ctx(hostOverride) {
    return hostOverride || _host || root || {};
  }

  function _getConsumeSseStream(h) {
    if (typeof h.consumeSseStream === "function") return h.consumeSseStream;
    if (root && typeof root.consumeSseStream === "function") return root.consumeSseStream;
    if (root && root.HugurSseStream && typeof root.HugurSseStream.consumeSseStream === "function") {
      return root.HugurSseStream.consumeSseStream;
    }
    if (typeof require === "function") {
      try {
        const mod = require("../../sse_stream.js");
        if (mod && typeof mod.consumeSseStream === "function") return mod.consumeSseStream;
      } catch (_) {}
    }
    throw new Error("consumeSseStream is not available");
  }

  function _read(h, getter, prop, fallback) {
    if (typeof h[getter] === "function") return h[getter]();
    if (prop in h) return h[prop];
    return fallback;
  }

  function _write(h, setter, prop, value) {
    if (typeof h[setter] === "function") {
      h[setter](value);
    } else {
      h[prop] = value;
    }
  }

  async function connectRuntimeTelemetryStream(hostOverride) {
    const h = _ctx(hostOverride);
    const consumeSseStream = _getConsumeSseStream(h);
    const apiBase = _read(h, "getApiBase", "API_BASE", "");
    const fetchFn = h.fetch || (root && root.fetch);
    const isPaused = () => Boolean(_read(h, "getRuntimeSsePaused", "_runtimeSsePaused", false));
    const isHidden = () => (typeof h._isRuntimeWindowHidden === "function" ? h._isRuntimeWindowHidden() : false);

    if (typeof h.clearRuntimeSseReconnectTimer === "function") h.clearRuntimeSseReconnectTimer();
    if (isPaused() || isHidden()) {
      if (typeof h.disconnectRuntimeTelemetryStream === "function") {
        h.disconnectRuntimeTelemetryStream({ paused: isPaused() });
      }
      return;
    }

    const prevController = _read(h, "getRuntimeSseController", "_runtimeSseController", null);
    if (prevController) {
      _write(h, "setRuntimeSseController", "_runtimeSseController", null);
      try {
        prevController.abort();
      } catch (_) {}
    }

    const controller = new AbortController();
    _write(h, "setRuntimeSseController", "_runtimeSseController", controller);
    if (typeof h.updateRuntimeStreamBadge === "function") h.updateRuntimeStreamBadge("connecting");

    try {
      const res = await fetchFn(`${apiBase}/api/system/runtime_stream`, {
        method: "GET",
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (controller.signal.aborted || _read(h, "getRuntimeSseController", "_runtimeSseController", null) !== controller) {
        return;
      }
      if (!res.ok || !res.body) {
        throw new Error(`SSE status ${res.status}`);
      }

      _write(h, "setRuntimeSseConnected", "_runtimeSseConnected", true);
      _write(h, "setRuntimeSseReconnectAttempt", "_runtimeSseReconnectAttempt", 0);
      if (typeof h.stopRuntimePollingFallback === "function") h.stopRuntimePollingFallback();
      if (typeof h.updateRuntimeStreamBadge === "function") h.updateRuntimeStreamBadge("live");

      await consumeSseStream(res.body, {
        signal: controller.signal,
        shouldContinue: () =>
          !controller.signal.aborted &&
          _read(h, "getRuntimeSseController", "_runtimeSseController", null) === controller,
        onEvent: (eventName, data) => {
          if (data && (eventName === "telemetry" || eventName === "message")) {
            try {
              const payload = JSON.parse(data);
              if (typeof h.applyMemoryStatusPayload === "function") {
                h.applyMemoryStatusPayload(Object.assign({ success: true }, payload));
              } else if (typeof h.renderRuntimeTelemetry === "function") {
                h.renderRuntimeTelemetry(payload);
              }
            } catch (_) {}
          }
        },
      });
    } catch (_) {
      if (controller.signal.aborted || _read(h, "getRuntimeSseController", "_runtimeSseController", null) !== controller) {
        return;
      }
    }

    if (_read(h, "getRuntimeSseController", "_runtimeSseController", null) === controller) {
      _write(h, "setRuntimeSseController", "_runtimeSseController", null);
    }
    _write(h, "setRuntimeSseConnected", "_runtimeSseConnected", false);
    if (!controller.signal.aborted && !isPaused() && !isHidden()) {
      if (typeof h.scheduleRuntimeSseReconnect === "function") h.scheduleRuntimeSseReconnect();
    }
  }

  function startModelDownload(modelInfo, targetPath = "", hostOverride = null) {
    const h = _ctx(hostOverride);
    const consumeSseStream = _getConsumeSseStream(h);
    const apiBase = _read(h, "getApiBase", "API_BASE", "");
    const fetchFn = h.fetch || (root && root.fetch);
    const doc = h.document || (root && root.document);
    const a11y = h.HugurA11y || (root && root.HugurA11y);
    const btnPullModel = _read(h, "getBtnPullModel", "btnPullModel", null);
    const latestRecommendedModels = _read(h, "getLatestRecommendedModels", "latestRecommendedModels", []);
    const escapeHtml = h.escapeHtml || ((s) => String(s));

    _write(h, "setCurrentInstallTargetModel", "currentInstallTargetModel", modelInfo);
    _write(h, "setCurrentInstallTargetPath", "currentInstallTargetPath", targetPath);
    const modelName = modelInfo.tag || modelInfo.name;
    _write(h, "setIsModelDownloading", "isModelDownloading", true);
    _write(h, "setIsDownloadPaused", "isDownloadPaused", false);
    _write(h, "setActiveDownloadingModelTag", "activeDownloadingModelTag", modelName);
    const abortController = new AbortController();
    _write(h, "setActiveDownloadAbortController", "activeDownloadAbortController", abortController);
    _write(h, "setActiveDownloadPct", "activeDownloadPct", 0);
    _write(h, "setActiveDownloadBytes", "activeDownloadBytes", "0 MB / 0 MB");
    _write(h, "setActiveDownloadSpeed", "activeDownloadSpeed", "");
    let lastSpeedSampleTime = Date.now();
    let lastSpeedSampleBytes = 0;

    if (a11y) {
      if (typeof a11y.resetProgressMilestones === "function") {
        a11y.resetProgressMilestones(`model-download:${modelName}`);
      }
      if (typeof a11y.announceProgressMilestone === "function") {
        a11y.announceProgressMilestone(`model-download:${modelName}`, {
          label: `Downloading ${modelName}`,
          status: "started",
          pct: 0,
        });
      }
    }

    const progressSec = doc ? doc.getElementById("install-modal-progress-section") : null;
    const targetEl = doc ? doc.getElementById("install-modal-save-target") : null;
    const confirmLabel = doc ? doc.getElementById("btn-confirm-install-label") : null;
    const cancelBtn = doc ? doc.getElementById("btn-cancel-install-modal") : null;

    if (progressSec) progressSec.classList.remove("hidden");
    if (targetEl) {
      targetEl.textContent = targetPath
        ? `Target: ${targetPath.split(/[\/\\]/).filter(Boolean).pop() || targetPath}`
        : "Target: Default models folder";
    }
    if (confirmLabel) confirmLabel.textContent = "Run in Background & Close";
    if (cancelBtn) cancelBtn.style.display = "";

    if (typeof h.syncDownloadUI === "function") {
      h.syncDownloadUI(
        _read(h, "getActiveDownloadPct", "activeDownloadPct", 0) || 0,
        `Connecting & initializing download for ${modelName}...`,
        _read(h, "getActiveDownloadBytes", "activeDownloadBytes", "0 MB / 0 MB") || "0 MB / 0 MB",
        false
      );
    }

    if (btnPullModel) {
      btnPullModel.disabled = true;
      btnPullModel.innerHTML = `<span class="spinner-inline"></span> <span>Downloading ${escapeHtml(modelName)}...</span>`;
    }

    if (latestRecommendedModels.length > 0 && typeof h.renderRecommendedModels === "function") {
      h.renderRecommendedModels(latestRecommendedModels);
    }

    const payload = { model: modelName };
    if (targetPath) payload.path = targetPath;
    if (modelInfo.hf_url) payload.hf_url = modelInfo.hf_url;
    if (modelInfo.repo_id) payload.repo_id = modelInfo.repo_id;
    if (modelInfo.filename) payload.filename = modelInfo.filename;
    if (modelInfo.size_bytes) payload.size_bytes = modelInfo.size_bytes;

    return fetchFn(`${apiBase}/api/models/pull`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abortController.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          let errDetail = `Server responded with status ${response.status}`;
          try {
            const errJson = await response.json();
            if (errJson.error) errDetail = errJson.error;
          } catch (_) {}
          throw new Error(errDetail);
        }

        let hasCompletedSuccess = false;
        let terminalHandled = false;

        await consumeSseStream(response.body, {
          signal: abortController.signal,
          flushTailOnEof: true,
          onEvent: (_evName, rawData) => {
            try {
              const d = JSON.parse(rawData);
              if (d.error) {
                terminalHandled = true;
                if (typeof h.handleDownloadFailure === "function") h.handleDownloadFailure(d.error);
                return false;
              }
              if (d.status === "error") {
                terminalHandled = true;
                if (typeof h.handleDownloadFailure === "function") {
                  h.handleDownloadFailure(d.error || "Model download error encountered.");
                }
                return false;
              }
              if (
                d.status === "success" ||
                (typeof d.status === "string" && d.status.toLowerCase().includes("installed successfully"))
              ) {
                hasCompletedSuccess = true;
              }

              let statusMsg = d.status || "";
              let bytesStr = _read(h, "getActiveDownloadBytes", "activeDownloadBytes", "");
              let speedStr = _read(h, "getActiveDownloadSpeed", "activeDownloadSpeed", "");
              let pct = _read(h, "getActiveDownloadPct", "activeDownloadPct", 0) || 0;

              const isRuntimePhase =
                d.phase === "runtime" || /runtime|cudart|extracting|\.zip|llama\.cpp|stable-diffusion\.cpp/i.test(statusMsg);
              if (typeof d.total === "number" && d.total > 0 && typeof d.completed === "number") {
                const nowMs = Date.now();
                const deltaMs = nowMs - lastSpeedSampleTime;
                if (d.completed < lastSpeedSampleBytes) {
                  lastSpeedSampleBytes = d.completed;
                  lastSpeedSampleTime = nowMs;
                } else if (deltaMs >= 450 && d.completed > lastSpeedSampleBytes) {
                  const bytesPerSec = ((d.completed - lastSpeedSampleBytes) * 1000) / deltaMs;
                  if (bytesPerSec >= 1024 * 1024) {
                    speedStr = `${(bytesPerSec / (1024 * 1024)).toFixed(1)} MB/s`;
                  } else if (bytesPerSec >= 1024) {
                    speedStr = `${Math.round(bytesPerSec / 1024)} KB/s`;
                  }
                  lastSpeedSampleBytes = d.completed;
                  lastSpeedSampleTime = nowMs;
                }
                if (isRuntimePhase) {
                  pct = Math.max(pct, Math.max(1, Math.min(12, Math.round((d.completed / d.total) * 12))));
                  const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
                  const totalMB = (d.total / (1024 * 1024)).toFixed(1);
                  bytesStr = `Runtime ${completedMB} MB / ${totalMB} MB`;
                } else if (d.total >= 5 * 1024 * 1024) {
                  const baseOffset = pct <= 12 && statusMsg.includes("[1/") ? 12 : 0;
                  const rawPct = Math.round((d.completed / d.total) * 100);
                  pct = Math.min(99, Math.max(baseOffset > 0 ? 12 : 2, rawPct));
                  if (d.completed === 0) pct = Math.max(pct, 1);
                  const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
                  const totalMB = (d.total / (1024 * 1024)).toFixed(1);
                  bytesStr = `${completedMB} MB / ${totalMB} MB`;
                } else {
                  pct = Math.max(pct, 1);
                  const completedKB = (d.completed / 1024).toFixed(0);
                  const totalKB = (d.total / 1024).toFixed(0);
                  bytesStr = statusMsg.includes("Connecting")
                    ? statusMsg
                    : `${completedKB} KB / ${totalKB} KB (Preparing)`;
                }
              } else if (statusMsg) {
                pct = Math.max(pct, 1);
              }

              if (hasCompletedSuccess) {
                pct = 100;
                statusMsg = `Successfully installed ${modelName}!`;
                speedStr = "";
              }

              if (typeof h.syncDownloadUI === "function") {
                h.syncDownloadUI(pct, statusMsg, bytesStr, false, speedStr);
              }

              if (hasCompletedSuccess) {
                terminalHandled = true;
                if (typeof h.handleDownloadSuccess === "function") h.handleDownloadSuccess(modelName);
                return false;
              }
            } catch (_) {}
          },
        });

        const curAbort = _read(h, "getActiveDownloadAbortController", "activeDownloadAbortController", abortController);
        const paused = Boolean(_read(h, "getIsDownloadPaused", "isDownloadPaused", false));
        if (!terminalHandled && !curAbort?.signal?.aborted && !paused) {
          if (hasCompletedSuccess) {
            if (typeof h.handleDownloadSuccess === "function") h.handleDownloadSuccess(modelName);
          } else if (typeof h.handleDownloadFailure === "function") {
            h.handleDownloadFailure("Download was interrupted before completion. Model weights were not fully saved.");
          }
        }
      })
      .catch((err) => {
        const paused = Boolean(_read(h, "getIsDownloadPaused", "isDownloadPaused", false));
        if ((err && err.name === "AbortError") || paused) {
          return;
        }
        if (typeof h.handleDownloadFailure === "function") h.handleDownloadFailure(err.message);
      });
  }

  async function startDeveloperLogStream(hostOverride) {
    const h = _ctx(hostOverride);
    const consumeSseStream = _getConsumeSseStream(h);
    const apiBase = _read(h, "getApiBase", "API_BASE", "");
    const fetchFn = h.fetch || (root && root.fetch);
    const setTimeoutFn = h.setTimeout || setTimeout;
    const maxBuffer = _read(h, "getDevLogMaxBuffer", "DEV_LOG_MAX_BUFFER", 500);
    const isDrawerOpen = () => Boolean(_read(h, "getDevLogDrawerOpen", "devLogDrawerOpen", false));

    if (typeof h.stopDeveloperLogStream === "function") h.stopDeveloperLogStream();
    if (!isDrawerOpen()) return;

    // 1. Load buffered logs immediately so drawer is populated on open
    try {
      const initRes = await fetchFn(`${apiBase}/api/logs?limit=300`);
      if (initRes.ok) {
        const initData = await initRes.json();
        if (Array.isArray(initData.entries)) {
          const buf = initData.entries.slice(-maxBuffer);
          _write(h, "setDevLogBuffer", "devLogBuffer", buf);
          const prevLastId = _read(h, "getDevLogLastId", "devLogLastId", 0);
          const nextLastId = buf.reduce((m, e) => Math.max(m, Number(e.id || 0)), prevLastId);
          _write(h, "setDevLogLastId", "devLogLastId", nextLastId);
          if (typeof h.renderDevLogDrawerBody === "function") h.renderDevLogDrawerBody(true);
        }
      }
    } catch (_) {}

    if (!isDrawerOpen()) return;

    // 2. Connect authenticated SSE stream via fetch ReadableStream
    const controller = new AbortController();
    _write(h, "setDevLogStreamAbort", "devLogStreamAbort", controller);
    const isPaused = Boolean(_read(h, "getDevLogPaused", "devLogPaused", false));
    if (typeof h._setDevLogLiveIndicator === "function") {
      h._setDevLogLiveIndicator(isPaused ? "paused" : "live");
    }

    try {
      const lastId = _read(h, "getDevLogLastId", "devLogLastId", 0);
      const streamUrl = `${apiBase}/api/logs/stream?tail=0&after_id=${encodeURIComponent(String(lastId))}`;
      const resp = await fetchFn(streamUrl, {
        method: "GET",
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (!resp.ok || !resp.body) {
        throw new Error(`SSE stream HTTP ${resp.status}`);
      }
      await consumeSseStream(resp.body, {
        signal: controller.signal,
        shouldContinue: () => isDrawerOpen() && !controller.signal.aborted,
        onEvent: (_evName, rawJson) => {
          if (!rawJson) return;
          try {
            const entry = JSON.parse(rawJson);
            if (typeof h.appendDevLogEntry === "function") h.appendDevLogEntry(entry);
          } catch (_) {}
        },
      });
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      if (typeof h._setDevLogLiveIndicator === "function") h._setDevLogLiveIndicator("offline");
    }

    if (isDrawerOpen() && !controller.signal.aborted) {
      const timer = setTimeoutFn(() => {
        if (isDrawerOpen()) startDeveloperLogStream(h);
      }, 2000);
      _write(h, "setDevLogReconnectTimer", "devLogReconnectTimer", timer);
    }
  }

  return {
    bindHost,
    connectRuntimeTelemetryStream,
    startModelDownload,
    startDeveloperLogStream,
  };
});
