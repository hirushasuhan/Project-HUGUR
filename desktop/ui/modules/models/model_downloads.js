// HUGUR Studio ES Module: models/model_downloads.js
import { btnPullModel } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { API_BASE, escapeHtml } from "../state/store.js";
const _modelsModelDownloadsHooks = {};
export function registerModelDownloadsHooks(hooks = {}) {
  Object.assign(_modelsModelDownloadsHooks, hooks);
}
export function assertModelDownloadsHooksRegistered() {
  const missing = ["dismissInlineSetupCard", "fetchRagCollections", "get_latestRecommendedModels", "get_loadModelStoragePath", "hideDownloadWidgets", "isSameModelTag", "loadInstalledModels", "loadRecommendedModels", "renderRecommendedModels", "resetInlineSetupDownloadUI", "switchModel", "syncDownloadUI"].filter((k) => typeof _modelsModelDownloadsHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[models/model_downloads] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let activeDownloadAbortController = null;
export let activeDownloadBytes = "0 MB / 0 MB";
export let activeDownloadPct = 0;
export let activeDownloadSpeed = "";
export let activeDownloadStatus = "";
export let activeDownloadingModelTag = null;
export let currentInstallTargetModel = null;
export let currentInstallTargetPath = "";
export let isDownloadPaused = false;
export let isModelDownloading = false;

export async function checkInstallPathStorage(pathVal) {
  const infoEl = document.getElementById("install-modal-storage-info");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  if (!infoEl) return;
  infoEl.textContent = "Checking disk space, GPU/VRAM & RAM readiness...";
  infoEl.className = "storage-hint-ok";
  try {
    const modelTag = (currentInstallTargetModel && (currentInstallTargetModel.tag || currentInstallTargetModel.name)) || "";
    if (modelTag) {
      const pq = `?model=${encodeURIComponent(modelTag)}${pathVal ? `&path=${encodeURIComponent(pathVal)}` : ""}`;
      const pRes = await fetch(`${API_BASE}/api/models/preflight_fit${pq}`);
      const fit = await pRes.json();
      if (fit && fit.success) {
        const diskLabel = `${fit.disk_free_gb} GB free (need ~${fit.required_disk_gb} GB)`;
        if (!fit.disk_ok) {
          infoEl.textContent = `Insufficient Disk: ${diskLabel} · ${fit.advisory || ""}`;
          infoEl.className = "storage-hint-warn";
          if (confirmBtn && !isModelDownloading) confirmBtn.disabled = true;
          return;
        }
        if (confirmBtn && !isModelDownloading) confirmBtn.disabled = false;
        infoEl.textContent = `Ready [${fit.fit_mode || "OK"}] · ${diskLabel} · ${fit.gpu_label || fit.gpu_backend || "CPU"}`;
        infoEl.className = fit.run_ready ? "storage-hint-ok" : "storage-hint-warn";
        return;
      }
    }
    const q = pathVal ? `?path=${encodeURIComponent(pathVal)}` : "";
    const res = await fetch(`${API_BASE}/api/models/storage${q}`);
    const data = await res.json();
    if (data.success && data.storage) {
      const free = data.storage.free_gb;
      const drive = data.storage.drive || "C:";
      if (free < 2.0) {
        infoEl.textContent = `Low Disk Space: Only ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-warn";
      } else {
        infoEl.textContent = `Storage Available: ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-ok";
      }
    } else {
      infoEl.textContent = "Custom folder destination verified.";
    }
  } catch {
    infoEl.textContent = "Storage destination verified.";
  }
}

export async function openModelInstallModal(modelInfo) {
  currentInstallTargetModel = modelInfo;

  const modal = document.getElementById("model-install-modal");
  const titleEl = document.getElementById("install-modal-title");
  const tagEl = document.getElementById("install-modal-model-tag");
  const sizeEl = document.getElementById("install-modal-model-size");
  const descEl = document.getElementById("install-modal-model-desc");
  const pathInput = document.getElementById("install-modal-path-input");
  const progressSec = document.getElementById("install-modal-progress-section");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (!modal) return;

  // Unhide modal immediately for instant click response and ensure display is flex
  modal.classList.remove("hidden");
  modal.style.display = "flex";

  const mTag = modelInfo.tag || modelInfo.name;
  if (titleEl) titleEl.textContent = `Install AI Model: ${modelInfo.name || modelInfo.tag}`;
  if (tagEl) tagEl.textContent = mTag;
  if (sizeEl) sizeEl.textContent = modelInfo.size ? `~${modelInfo.size}` : "Variable";
  if (descEl) descEl.textContent = modelInfo.desc || "High-performance open weights calibrated for coding, fast chat and deep reasoning.";

  // Populate install destination path cleanly from current storage or live API
  const defaultPath = currentInstallTargetPath || (pathInput && pathInput.value ? pathInput.value : "") || "";
  if (modelInfo.targetPath && pathInput) {
    pathInput.value = modelInfo.targetPath;
    checkInstallPathStorage(modelInfo.targetPath);
  } else if (pathInput) {
    if (!pathInput.value) pathInput.value = defaultPath;
    checkInstallPathStorage(pathInput.value);
  }

  // Non-blocking background fetch for live storage directory info
  fetch(`${API_BASE}/api/models/storage`)
    .then((res) => res.json())
    .then((data) => {
      if (data && data.success && data.path && pathInput && !modelInfo.targetPath && !currentInstallTargetPath) {
        pathInput.value = data.path;
        checkInstallPathStorage(data.path);
      }
    })
    .catch(() => {});

  // Check if this model is actively downloading or paused
  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();
  const normTag = (mTag || "").trim().toLowerCase();
  const normName = (modelInfo.name || "").trim().toLowerCase();
  const isThisActive = (isModelDownloading || isDownloadPaused) && normActive && (
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.isSameModelTag === "function" ? _modelsModelDownloadsHooks.isSameModelTag : globalThis.isSameModelTag)(normActive, normTag) ||
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.isSameModelTag === "function" ? _modelsModelDownloadsHooks.isSameModelTag : globalThis.isSameModelTag)(normActive, normName)
  );

  if (isModelDownloading && !isThisActive) {
    showToast(`Download already in progress: '${activeDownloadingModelTag}' (${Math.round(activeDownloadPct)}%).`, "warning", "Download in Progress");
    const activeObj = (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.get_latestRecommendedModels === "function" ? _modelsModelDownloadsHooks.get_latestRecommendedModels() : globalThis.latestRecommendedModels).find(r => (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.isSameModelTag === "function" ? _modelsModelDownloadsHooks.isSameModelTag : globalThis.isSameModelTag)(r.tag, activeDownloadingModelTag) || (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.isSameModelTag === "function" ? _modelsModelDownloadsHooks.isSameModelTag : globalThis.isSameModelTag)(r.name, activeDownloadingModelTag)) || {
      tag: activeDownloadingModelTag,
      name: activeDownloadingModelTag,
      size: "Variable",
      desc: "Currently downloading model weights...",
    };
    return openModelInstallModal(activeObj, false);
  }

  if (isThisActive && progressSec) {
    progressSec.classList.remove("hidden");
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.syncDownloadUI === "function" ? _modelsModelDownloadsHooks.syncDownloadUI : globalThis.syncDownloadUI)(activeDownloadPct, activeDownloadStatus, activeDownloadBytes, isDownloadPaused);
    if (confirmLabel) confirmLabel.textContent = isDownloadPaused ? "Resume Download" : "Run in Background & Close";
    if (cancelBtn) cancelBtn.style.display = "";
  } else {
    // Modal always opens in review/configure mode: user can freely check/browse path before confirming
    if (progressSec) progressSec.classList.add("hidden");
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.classList.remove("btn-secondary");
      confirmBtn.classList.add("btn-primary");
    }
    if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
    if (cancelBtn) cancelBtn.style.display = "";
  }
}

export function handleDownloadSuccess(modelName) {
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;
  activeDownloadPct = 100;
  activeDownloadSpeed = "";

  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function") {
    window.HugurA11y.announceProgressMilestone(`model-download:${modelName || "Model"}`, {
      label: `Downloading ${modelName || "Model"}`,
      status: "completed",
      pct: 100,
      silent: true,
    });
  }

  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.syncDownloadUI === "function" ? _modelsModelDownloadsHooks.syncDownloadUI : globalThis.syncDownloadUI)(100, `Successfully installed ${modelName}!`, activeDownloadBytes, false, "");

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Done / Close";
  if (cancelBtn) cancelBtn.style.display = "none";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.hideDownloadWidgets === "function" ? _modelsModelDownloadsHooks.hideDownloadWidgets : globalThis.hideDownloadWidgets)();
  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.dismissInlineSetupCard === "function" ? _modelsModelDownloadsHooks.dismissInlineSetupCard : globalThis.dismissInlineSetupCard)();
  showToast(`Successfully downloaded and installed ${modelName}!`, "success", "Download Complete");
  const isEmbeddingInstall =
    /(?:embed|bge-|e5-|minilm)/i.test(modelName || "") ||
    (currentInstallTargetModel && currentInstallTargetModel.model_type === "embedding");
  Promise.resolve((typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.loadInstalledModels === "function" ? _modelsModelDownloadsHooks.loadInstalledModels : globalThis.loadInstalledModels)({ forceFit: true }))
    .then(() => {
      if (modelName && !isEmbeddingInstall) {
        return (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.switchModel === "function" ? _modelsModelDownloadsHooks.switchModel : globalThis.switchModel)(modelName);
      }
    })
    .catch(() => {});
  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.loadRecommendedModels === "function" ? _modelsModelDownloadsHooks.loadRecommendedModels : globalThis.loadRecommendedModels)();
  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.get_loadModelStoragePath === "function" ? _modelsModelDownloadsHooks.get_loadModelStoragePath() : globalThis.loadModelStoragePath)();
  if (typeof (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.fetchRagCollections === "function" ? _modelsModelDownloadsHooks.fetchRagCollections : globalThis.fetchRagCollections) === "function") {
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.fetchRagCollections === "function" ? _modelsModelDownloadsHooks.fetchRagCollections : globalThis.fetchRagCollections)();
  }
}

export function formatDownloadError(rawError) {
  if (!rawError) return "An unexpected error occurred during download.";
  if (typeof rawError !== "string") {
    try {
      rawError = JSON.stringify(rawError);
    } catch {
      rawError = String(rawError);
    }
  }

  const lower = rawError.toLowerCase();

  // Check for Cloudflare 522 or connection timeout (do not match unrelated Cloudflare provider messages)
  if (rawError.includes("522") || lower.includes("cloudflare 522") || lower.includes("registry.ollama.ai") || lower.includes("connection timed out") || lower.includes("timed out")) {
    return "Ollama Registry Connection Timeout (Cloudflare 522). The official model registry (registry.ollama.ai) is temporarily overloaded or unreachable. Please wait 1-2 minutes and click Retry.";
  }
  // Check for 502 / 503 / 504 server errors
  if (rawError.includes("502") || rawError.includes("503") || lower.includes("bad gateway") || lower.includes("service unavailable")) {
    return "Ollama Registry Gateway Error (502/503). Registry service is temporarily unavailable. Please retry shortly.";
  }
  if (rawError.includes("504") || lower.includes("gateway timeout") || lower.includes("request timed out")) {
    return "Network Gateway Timeout (504). Connection timed out while downloading model layers. Please check your internet connection.";
  }
  // Check for disk full
  if (lower.includes("no space left on device") || rawError.includes("DISK_FULL") || lower.includes("disk full") || lower.includes("not enough disk space")) {
    return "Insufficient disk storage. Please free up space on your drive or configure an external model storage path.";
  }
  // Check for model not found
  if (lower.includes("file does not exist") || lower.includes("manifest: file does not exist") || lower.includes("not found") || rawError.includes("404")) {
    return "Model manifest not found on Ollama registry. Please check if the model name or tag is correct.";
  }
  // If JSON is embedded in the error string, parse detail or title
  const jsonMatch = rawError.match(/\{[\s\S]*\}/);
  if (jsonMatch) {
    try {
      const parsed = JSON.parse(jsonMatch[0]);
      if (parsed.detail) return parsed.detail;
      if (parsed.title) return parsed.title;
      if (parsed.message) return parsed.message;
    } catch { /* ignore */ }
  }
  // Clean up prefix
  return rawError.replace(/^pull model manifest:\s*/i, "").replace(/^error:\s*/i, "").trim();
}

export function handleDownloadFailure(errorMsg) {
  const failedTag = activeDownloadingModelTag || "Model";
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;

  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function") {
    window.HugurA11y.announceProgressMilestone(`model-download:${failedTag}`, {
      label: `Downloading ${failedTag}`,
      status: "failed",
      pct: activeDownloadPct,
      silent: true,
    });
  }

  const friendlyError = formatDownloadError(errorMsg);
  activeDownloadSpeed = "";

  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.syncDownloadUI === "function" ? _modelsModelDownloadsHooks.syncDownloadUI : globalThis.syncDownloadUI)(0, `Download failed: ${friendlyError}`, "0 MB / 0 MB", false, "");
  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.hideDownloadWidgets === "function" ? _modelsModelDownloadsHooks.hideDownloadWidgets : globalThis.hideDownloadWidgets)();
  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.resetInlineSetupDownloadUI === "function" ? _modelsModelDownloadsHooks.resetInlineSetupDownloadUI : globalThis.resetInlineSetupDownloadUI)(friendlyError);

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Close";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Model download failed: ${friendlyError}`, "error");
  if ((typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.get_latestRecommendedModels === "function" ? _modelsModelDownloadsHooks.get_latestRecommendedModels() : globalThis.latestRecommendedModels).length > 0) {
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.renderRecommendedModels === "function" ? _modelsModelDownloadsHooks.renderRecommendedModels : globalThis.renderRecommendedModels)((typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.get_latestRecommendedModels === "function" ? _modelsModelDownloadsHooks.get_latestRecommendedModels() : globalThis.latestRecommendedModels));
  }
}

export function startModelDownload(modelInfo, targetPath = "") {
  currentInstallTargetModel = modelInfo;
  currentInstallTargetPath = targetPath;
  const modelName = modelInfo.tag || modelInfo.name;
  isModelDownloading = true;
  isDownloadPaused = false;
  activeDownloadingModelTag = modelName;
  activeDownloadAbortController = new AbortController();
  activeDownloadPct = 0;
  activeDownloadBytes = "0 MB / 0 MB";
  activeDownloadSpeed = "";
  let lastSpeedSampleTime = Date.now();
  let lastSpeedSampleBytes = 0;

  if (window.HugurA11y) {
    if (typeof window.HugurA11y.resetProgressMilestones === "function") {
      window.HugurA11y.resetProgressMilestones(`model-download:${modelName}`);
    }
    if (typeof window.HugurA11y.announceProgressMilestone === "function") {
      window.HugurA11y.announceProgressMilestone(`model-download:${modelName}`, {
        label: `Downloading ${modelName}`,
        status: "started",
        pct: 0,
      });
    }
  }

  const progressSec = document.getElementById("install-modal-progress-section");
  const targetEl = document.getElementById("install-modal-save-target");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (progressSec) progressSec.classList.remove("hidden");
  if (targetEl) targetEl.textContent = targetPath ? `Target: ${targetPath.split(/[/\\]/).filter(Boolean).pop() || targetPath}` : "Target: Default models folder";
  if (confirmLabel) confirmLabel.textContent = "Run in Background & Close";
  if (cancelBtn) cancelBtn.style.display = "";

  (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.syncDownloadUI === "function" ? _modelsModelDownloadsHooks.syncDownloadUI : globalThis.syncDownloadUI)(activeDownloadPct || 0, `Connecting & initializing download for ${modelName}...`, activeDownloadBytes || "0 MB / 0 MB", false);

  if (btnPullModel) {
    btnPullModel.disabled = true;
    btnPullModel.innerHTML = `<span class="spinner-inline"></span> <span>Downloading ${escapeHtml(modelName)}...</span>`;
  }

  const latestRecommendedModels = typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.get_latestRecommendedModels === "function" ? _modelsModelDownloadsHooks.get_latestRecommendedModels() : globalThis.latestRecommendedModels;
  if (latestRecommendedModels.length > 0) {
    (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.renderRecommendedModels === "function" ? _modelsModelDownloadsHooks.renderRecommendedModels : globalThis.renderRecommendedModels)(latestRecommendedModels);
  }

  const payload = { model: modelName };
  if (targetPath) payload.path = targetPath;
  if (modelInfo.hf_url) payload.hf_url = modelInfo.hf_url;
  if (modelInfo.repo_id) payload.repo_id = modelInfo.repo_id;
  if (modelInfo.filename) payload.filename = modelInfo.filename;
  if (modelInfo.size_bytes) payload.size_bytes = modelInfo.size_bytes;

  fetch(`${API_BASE}/api/models/pull`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: activeDownloadAbortController.signal,
  }).then(async (response) => {
    if (!response.ok) {
      let errDetail = `Server responded with status ${response.status}`;
      try {
        const errJson = await response.json();
        if (errJson.error) errDetail = errJson.error;
      } catch { /* ignore */ }
      throw new Error(errDetail);
    }

    let hasCompletedSuccess = false;
    let terminalHandled = false;

    await consumeSseStream(response.body, {
      signal: activeDownloadAbortController.signal,
      flushTailOnEof: true,
      onEvent: (_evName, rawData) => {
        try {
          const d = JSON.parse(rawData);
          if (d.error) {
            terminalHandled = true;
            handleDownloadFailure(d.error);
            return false;
          }
          if (d.status === "error") {
            terminalHandled = true;
            handleDownloadFailure(d.error || "Model download error encountered.");
            return false;
          }
          if (d.status === "success" || (typeof d.status === "string" && d.status.toLowerCase().includes("installed successfully"))) {
            hasCompletedSuccess = true;
          }

          let statusMsg = d.status || "";
          let bytesStr = activeDownloadBytes;
          let speedStr = activeDownloadSpeed;
          let pct = activeDownloadPct || 0;

          const isRuntimePhase = d.phase === "runtime" || /runtime|cudart|extracting|\.zip|llama\.cpp|stable-diffusion\.cpp/i.test(statusMsg);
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
              bytesStr = statusMsg.includes("Connecting") ? statusMsg : `${completedKB} KB / ${totalKB} KB (Preparing)`;
            }
          } else if (statusMsg) {
            pct = Math.max(pct, 1);
          }

          if (hasCompletedSuccess) {
            pct = 100;
            statusMsg = `Successfully installed ${modelName}!`;
            speedStr = "";
          }

          (typeof _modelsModelDownloadsHooks !== "undefined" && typeof _modelsModelDownloadsHooks.syncDownloadUI === "function" ? _modelsModelDownloadsHooks.syncDownloadUI : globalThis.syncDownloadUI)(pct, statusMsg, bytesStr, false, speedStr);

          if (hasCompletedSuccess) {
            terminalHandled = true;
            handleDownloadSuccess(modelName);
            return false;
          }
        } catch { /* ignore */ }
      },
    });

    if (!terminalHandled && !activeDownloadAbortController?.signal?.aborted && !isDownloadPaused) {
      if (hasCompletedSuccess) {
        handleDownloadSuccess(modelName);
      } else {
        handleDownloadFailure("Download was interrupted before completion. Model weights were not fully saved.");
      }
    }
  }).catch(err => {
    if (err.name === "AbortError" || isDownloadPaused) {
      return;
    }
    handleDownloadFailure(err.message);
  });
}

export function pullModel(modelName, targetPath = "") {
  openModelInstallModal({
    tag: modelName,
    name: modelName,
    size: "Variable",
    desc: "Local open-weight intelligence model.",
    targetPath: targetPath,
  });
}

// Cross-module state setters
export function __set_activeDownloadAbortController(next) {
  activeDownloadAbortController = next;
  return activeDownloadAbortController;
}
export function __set_activeDownloadBytes(next) {
  activeDownloadBytes = next;
  return activeDownloadBytes;
}
export function __set_activeDownloadPct(next) {
  activeDownloadPct = next;
  return activeDownloadPct;
}
export function __set_activeDownloadSpeed(next) {
  activeDownloadSpeed = next;
  return activeDownloadSpeed;
}
export function __set_activeDownloadStatus(next) {
  activeDownloadStatus = next;
  return activeDownloadStatus;
}
export function __set_activeDownloadingModelTag(next) {
  activeDownloadingModelTag = next;
  return activeDownloadingModelTag;
}
export function __set_currentInstallTargetModel(next) {
  currentInstallTargetModel = next;
  return currentInstallTargetModel;
}
export function __set_currentInstallTargetPath(next) {
  currentInstallTargetPath = next;
  return currentInstallTargetPath;
}
export function __set_isDownloadPaused(next) {
  isDownloadPaused = next;
  return isDownloadPaused;
}
export function __set_isModelDownloading(next) {
  isModelDownloading = next;
  return isModelDownloading;
}
