// HUGUR Studio ES Module: models/model_crud.js
import { __set_serverContextWindow, serverContextWindow } from "../chat/followups.js";
import {
  BridgeConnectionStore,
  SVG_ICONS,
  btnPullModel,
  fetchBridgeJson,
  formatPanelErrorMessage,
  installedModelsList,
  pullPercentText,
  pullProgressBar,
  pullProgressContainer,
  pullStatusText,
  recommendedModelsGrid,
  renderPanelErrorState,
} from "../client/bridge.js";
import { showToast, updateAttachmentCapabilities } from "../client/lifecycle.js";
import { _getResidentEngineForModel, _lastRuntimeSnapshot, ejectLocalEngine } from "../diagnostics/telemetry_bar.js";
import { formatCtxTokens, lookupModelFit, refreshHardwareFitCache } from "./hardware_fit.js";
import {
  _latestMemoryStatus,
  executeMemoryOptimization,
  formatFitModeInfo,
  getResidentModelEntry,
} from "./header_memory.js";
import { openModelLoadSettingsDrawer } from "./load_settings_drawer.js";
import {
  __set_activeDownloadAbortController,
  __set_activeDownloadBytes,
  __set_activeDownloadPct,
  __set_activeDownloadSpeed,
  __set_activeDownloadStatus,
  __set_activeDownloadingModelTag,
  __set_currentInstallTargetModel,
  __set_isDownloadPaused,
  __set_isModelDownloading,
  activeDownloadAbortController,
  activeDownloadBytes,
  activeDownloadPct,
  activeDownloadStatus,
  activeDownloadingModelTag,
  currentInstallTargetModel,
  currentInstallTargetPath,
  isDownloadPaused,
  isModelDownloading,
  openModelInstallModal,
  startModelDownload,
} from "./model_downloads.js";
import { populateModelSelectors, switchModel } from "./model_selector.js";
import { resetInlineSetupDownloadUI, syncInlineSetupDownloadUI } from "../projects/workspace_providers.js";
import { API_BASE, escapeHtml } from "../state/store.js";

export let availableModels = [];
export let latestRecommendedModels = [];
export let pendingDeleteBtn = null;
export let recommendedCategoryFilter = "all";
export let recommendedSearchQuery = "";
export let pendingDeleteModel = null;
export let serverVisionReady = false;

export async function loadInstalledModels(options = {}) {
  const forceFit = Boolean(options && options.forceFit);
  const [preflightResult] = await Promise.allSettled([
    fetchBridgeJson("/api/system/preflight"),
    refreshHardwareFitCache({ force: forceFit, skipRender: true }),
  ]);
  const res = preflightResult.status === "fulfilled" && preflightResult.value
    ? preflightResult.value
    : {
        ok: false,
        message: (preflightResult.reason && preflightResult.reason.message) || "Preflight request failed",
      };
  if (res.ok && res.data && res.data.models) {
    const data = res.data;
    availableModels = data.models.installed || [];
    serverVisionReady = Boolean(data.models.vision_ready);
    if (typeof data.models.active_context_window === "number" && data.models.active_context_window >= 2048) {
      __set_serverContextWindow(data.models.active_context_window);
    } else if (data.models.active_context_window) {
      __set_serverContextWindow(Number(data.models.active_context_window) || serverContextWindow);
    }
    const ollamaOffline = Boolean(data.ollama && data.ollama.running === false);

    if (ollamaOffline && availableModels.length === 0 && installedModelsList) {
      renderPanelErrorState(installedModelsList, {
        message: "Local Ollama engine is offline. Start Ollama and retry to view installed models.",
        onRetry: () => loadInstalledModels({ forceFit: true }),
        panelKey: "installed-models",
        variant: "warning",
      });
    } else {
      BridgeConnectionStore.clearFailedPanel("installed-models");
      renderInstalledModels(availableModels);
    }

    populateModelSelectors(availableModels);
    BridgeConnectionStore.clearFailedPanel("recommended-models");
    renderRecommendedModels(data.models.recommended || []);
    updateAttachmentCapabilities();
    if (data.models.storage) {
      const freeDisplay = document.getElementById("storage-free-display");
      if (freeDisplay) {
        freeDisplay.textContent = `${data.models.storage.free_gb} GB Free (${data.models.storage.drive})`;
      }
    }
    return;
  }

  console.error("Models fetch error:", res.message || res.status);
  if (installedModelsList) {
    renderPanelErrorState(installedModelsList, {
      message: formatPanelErrorMessage("installed models", res),
      onRetry: () => loadInstalledModels({ forceFit: true }),
      panelKey: "installed-models",
    });
  }
  if (recommendedModelsGrid && (recommendedModelsGrid.querySelector(".loading-spinner") || recommendedModelsGrid.children.length === 0)) {
    renderPanelErrorState(recommendedModelsGrid, {
      message: formatPanelErrorMessage("recommended models", res),
      onRetry: loadRecommendedModels,
      panelKey: "recommended-models",
    });
  }
}

export async function unlinkExternalGgufFolder(rootPath) {
  try {
    const res = await fetch(`${API_BASE}/api/models/gguf_roots?path=${encodeURIComponent(rootPath)}`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast(`Unlinked '${rootPath}'. Original files were not modified.`, "info", "Folder Unlinked");
      await loadInstalledModels({ forceFit: true });
    } else {
      showToast(data.error || "Failed to unlink folder.", "error");
    }
  } catch (err) {
    showToast(`Error unlinking folder: ${err.message}`, "error");
  }
}

export function renderInstalledModels(models) {
  if (!installedModelsList) return;
  let focusSnapshot = null;
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  if (activeEl && typeof installedModelsList.contains === "function" && installedModelsList.contains(activeEl)) {
    const focusedBtn = typeof activeEl.closest === "function" ? activeEl.closest("button") : activeEl;
    const targetEl = focusedBtn || activeEl;
    const actionClasses = [
      "btn-activate-model",
      "btn-optimize-activate-model",
      "btn-unload-model",
      "btn-delete-model",
      "btn-unlink-model",
    ];
    const matchedAction = actionClasses.find(
      (cls) => targetEl.classList && typeof targetEl.classList.contains === "function" && targetEl.classList.contains(cls)
    ) || "";
    const parentCard = typeof targetEl.closest === "function" ? targetEl.closest(".model-card") : null;
    const modelName = (typeof targetEl.getAttribute === "function" && targetEl.getAttribute("data-name"))
      || (parentCard && parentCard.dataset ? parentCard.dataset.modelName : "")
      || "";
    const sourceRoot = (typeof targetEl.getAttribute === "function" && targetEl.getAttribute("data-root"))
      || (parentCard && parentCard.dataset ? parentCard.dataset.sourceRoot : "")
      || "";
    focusSnapshot = {
      actionClass: matchedAction,
      modelName,
      sourceRoot,
    };
  }
  installedModelsList.innerHTML = "";
  const managedModels = (models || []).filter((m) => !m.external);
  const badgeEl = document.getElementById("hub-local-count-badge");
  if (badgeEl) {
    badgeEl.textContent = String((models || []).length);
  }
  if (managedModels.length === 0) {
    installedModelsList.innerHTML = `<div class="hub-empty-state">No Ollama or managed models installed yet. Browse Discover or pull a tag in Download Queue.</div>`;
    return;
  }

  managedModels.forEach((m) => {
    const fit = lookupModelFit(m.name);
    const fitInfo = fit ? formatFitModeInfo(fit.fit_mode) : null;
    const fitModeUpper = String((fit && fit.fit_mode) || "").toUpperCase();
    const isLowHeadroom = fitModeUpper === "LOW_HEADROOM_WARN";
    const isInvalidGguf = fitModeUpper === "INVALID_GGUF";
    const isCpuOnly = fitModeUpper === "CPU_RAM_ONLY";

    const residentInfo =
      (typeof _getResidentEngineForModel === "function"
        ? _getResidentEngineForModel(
            m.name,
            typeof _lastRuntimeSnapshot !== "undefined" ? _lastRuntimeSnapshot : null
          )
        : null) ||
      (typeof getResidentModelEntry === "function"
        ? getResidentModelEntry(m.name, _latestMemoryStatus)
        : null);
    const isResident = Boolean(residentInfo);
    const vramMb = residentInfo ? Number(residentInfo.vram_mb || 0) : 0;
    const vramLabel = vramMb > 0 ? `${(vramMb / 1024).toFixed(1)} GB VRAM` : "";

    const card = document.createElement("div");
    card.className = `model-card ${m.is_active ? "active" : ""}`;
    if (card.dataset) {
      card.dataset.modelName = m.name || "";
      if (m.source_root) card.dataset.sourceRoot = m.source_root;
    }
    const isExternal = !!m.is_external;
    const isGguf = (m.runtime || "").toLowerCase().includes("llama.cpp");
    const sizeVal = m.file_size_gb || m.size_gb || 0;
    const metaParts = [`${sizeVal} GB`];
    if (isGguf) metaParts.push("llama.cpp");
    else if (m.model_type !== "image") metaParts.push("Ollama Engine");
    if (m.arch) metaParts.push(m.arch);
    if (isExternal) metaParts.push("Imported");
    if (m.native_ctx) metaParts.push(`Context ${m.native_ctx}`);
    if (vramLabel) metaParts.push(vramLabel);

    let metaText = metaParts.join(" · ");
    if (fit) {
      if (isInvalidGguf) {
        metaText = `${sizeVal} GB · Invalid GGUF metadata`;
      } else {
        const ctxStr = formatCtxTokens(fit.recommended_ctx_size);
        const kvGb = Number(fit.kv_cache_gb ?? 0).toFixed(1);
        const kvDtype = fit.kv_dtype || "q8_0";
        const totalLayers = fit.arch && fit.arch.num_layers != null ? fit.arch.num_layers : null;
        const actualLayers = fit.offload_layers_actual != null
          ? fit.offload_layers_actual
          : (fitModeUpper === "GPU_FULL" && totalLayers != null ? totalLayers : fit.n_gpu_layers);
        const layersStr = isLowHeadroom
          ? "Reclaim recommended"
          : (isCpuOnly
            ? "CPU / RAM only"
            : (totalLayers != null ? `${actualLayers}/${totalLayers} GPU layers` : `${actualLayers ?? "?"} GPU layers`));
        metaText = `${sizeVal} GB · ${ctxStr} · KV ${kvGb} GB (${kvDtype}) · ${layersStr}`;
      }
      if (vramLabel) metaText += ` · ${vramLabel}`;
    }

    const statusBadge = m.is_active
      ? `<span class="active-badge">Active</span>`
      : (isExternal ? `<span class="imported-badge">Imported</span>` : "");

    const removeBtnHtml = isExternal
      ? `<button class="btn btn-sm btn-unlink-model" data-root="${escapeHtml(m.source_root || "")}" title="Unlink external folder without deleting files on disk">Unlink Folder</button>`
      : `<button class="btn btn-sm btn-delete-model" data-name="${escapeHtml(m.name)}" title="Uninstall and remove model to free disk space">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          Uninstall
        </button>`;

    card.innerHTML = `
      <div class="model-card-header">
        <span class="model-name font-mono-target">${escapeHtml(m.name)}</span>
        <div class="model-card-badges">
          ${isResident ? `<span class="resident-badge" title="${escapeHtml(vramLabel || "Loaded in GPU/RAM memory")}">Resident</span>` : ""}
          ${statusBadge}
          ${fitInfo ? `<span class="model-fit-badge ${fitInfo.cssClass}" title="${escapeHtml(fit.advisory || fitInfo.label)}">${escapeHtml(fitInfo.label)}</span>` : ""}
        </div>
      </div>
      <div class="model-meta model-fit-details font-mono-target">
        <span>${escapeHtml(metaText)}</span>
      </div>
      <div class="model-actions">
        ${!m.is_active ? (isLowHeadroom
          ? `<button type="button" class="btn btn-secondary btn-sm btn-optimize-activate-model" data-name="${escapeHtml(m.name)}" title="Free idle RAM/VRAM via Memory Optimizer before activating this model">Optimize &amp; Activate</button>`
          : `<button type="button" class="btn btn-primary btn-sm btn-activate-model" data-name="${escapeHtml(m.name)}">Activate</button>`) : ""}
        ${(isGguf || String(m.name || "").toLowerCase().endsWith(".gguf") || String(m.path || "").toLowerCase().endsWith(".gguf"))
          ? `<button type="button" class="btn btn-secondary btn-sm btn-load-settings-model" data-name="${escapeHtml(m.name)}" title="Configure context length, GPU offload layers, KV cache, Idle TTL, and Auto-Evict">Load Settings</button>`
          : ""}
        ${isResident ? `<button type="button" class="btn btn-secondary btn-sm btn-unload-model" data-name="${escapeHtml(m.name)}" aria-label="Unload ${escapeHtml(m.name)} from memory" title="Unload this model from VRAM without uninstalling from disk">
          <svg class="btn-icon-xs" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 5 5 14 19 14 12 5"></polygon><line x1="5" x2="19" y1="19" y2="19"></line></svg>
          <span>Unload</span>
        </button>` : ""}
        ${removeBtnHtml}
      </div>
    `;

    const loadSettingsBtn = card.querySelector(".btn-load-settings-model");
    if (loadSettingsBtn) {
      loadSettingsBtn.addEventListener("click", async () => {
        if (typeof openModelLoadSettingsDrawer === "function") {
          await openModelLoadSettingsDrawer(m.name);
        }
      });
    }

    const actBtn = card.querySelector(".btn-activate-model");
    if (actBtn) {
      actBtn.addEventListener("click", async () => {
        await switchModel(m.name);
      });
    }

    const optActBtn = card.querySelector(".btn-optimize-activate-model");
    if (optActBtn) {
      optActBtn.addEventListener("click", async () => {
        optActBtn.disabled = true;
        optActBtn.textContent = "Optimizing...";
        try {
          await executeMemoryOptimization({ stopAllEngines: true });
          await switchModel(m.name);
        } finally {
          optActBtn.disabled = false;
          optActBtn.textContent = "Optimize & Activate";
        }
      });
    }

    const unloadBtn = card.querySelector(".btn-unload-model");
    if (unloadBtn) {
      unloadBtn.addEventListener("click", async () => {
        const eng = (residentInfo && residentInfo.engine) ? String(residentInfo.engine) : "ollama";
        const targetModel = eng === "ollama" ? String(m.name || "") : "";
        await ejectLocalEngine(eng, targetModel, unloadBtn);
      });
    }

    const unlinkBtn = card.querySelector(".btn-unlink-model");
    if (unlinkBtn) {
      unlinkBtn.addEventListener("click", async () => {
        const root = unlinkBtn.getAttribute("data-root");
        if (root) await unlinkExternalGgufFolder(root);
      });
    }

    const delBtn = card.querySelector(".btn-delete-model");
    if (delBtn) {
      delBtn.addEventListener("click", () => {
        openDeleteModelModal(m, delBtn);
      });
    }

    installedModelsList.appendChild(card);
  });

  if (focusSnapshot && typeof installedModelsList.querySelectorAll === "function") {
    const allCards = Array.from(installedModelsList.querySelectorAll(".model-card"));
    const matchingCard = allCards.find((c) => {
      if (focusSnapshot.modelName && c.dataset && c.dataset.modelName === focusSnapshot.modelName) {
        return true;
      }
      if (focusSnapshot.sourceRoot && c.dataset && c.dataset.sourceRoot === focusSnapshot.sourceRoot) {
        return true;
      }
      return false;
    });
    let restoreTarget = null;
    if (matchingCard) {
      if (focusSnapshot.actionClass) {
        restoreTarget = matchingCard.querySelector(`.${focusSnapshot.actionClass}`);
      }
      if (!restoreTarget) {
        restoreTarget = matchingCard.querySelector("button");
      }
    }
    if (!restoreTarget) {
      const allButtons = Array.from(installedModelsList.querySelectorAll("button"));
      restoreTarget = allButtons.find((btn) => {
        if (focusSnapshot.actionClass && btn.classList && !btn.classList.contains(focusSnapshot.actionClass)) {
          return false;
        }
        if (focusSnapshot.modelName && btn.getAttribute("data-name") === focusSnapshot.modelName) {
          return true;
        }
        if (focusSnapshot.sourceRoot && btn.getAttribute("data-root") === focusSnapshot.sourceRoot) {
          return true;
        }
        return false;
      }) || allButtons[0] || null;
    }
    if (restoreTarget && typeof restoreTarget.focus === "function") {
      restoreTarget.focus();
    }
  }
}


export function openDeleteModelModal(modelObj, btnElement) {
  pendingDeleteModel = modelObj;
  pendingDeleteBtn = btnElement;

  const modal = document.getElementById("model-delete-confirm-modal");
  const nameEl = document.getElementById("delete-modal-model-name");
  const sizeEl = document.getElementById("delete-modal-model-size");
  const confirmBtn = document.getElementById("btn-confirm-delete-model");
  const confirmLabel = document.getElementById("btn-confirm-delete-label");

  if (!modal) return;

  if (nameEl) nameEl.textContent = modelObj.name;
  if (sizeEl) sizeEl.textContent = modelObj.size_gb ? `~${modelObj.size_gb} GB` : "Variable";
  if (confirmBtn) confirmBtn.disabled = false;
  if (confirmLabel) confirmLabel.textContent = "Uninstall & Free Space";

  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

export function closeDeleteModelModal() {
  const modal = document.getElementById("model-delete-confirm-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  pendingDeleteModel = null;
  pendingDeleteBtn = null;
}




export function isSameModelTag(tagA, tagB) {
  if (!tagA || !tagB) return false;
  const a = tagA.trim().toLowerCase();
  const b = tagB.trim().toLowerCase();
  if (a === b) return true;
  const cleanA = a.endsWith(":latest") ? a.slice(0, -7) : a;
  const cleanB = b.endsWith(":latest") ? b.slice(0, -7) : b;
  return cleanA === cleanB;
}

export function matchesRecommendedCategory(rec, categoryFilter) {
  if (!categoryFilter || categoryFilter === "all") return true;
  const hay = `${rec.category || ""} ${rec.name || ""} ${rec.tag || ""} ${rec.desc || ""}`.toLowerCase();
  if (categoryFilter === "coding") {
    return /(coding|coder|software engineering|starcoder|codestral|devstral|code)/.test(hay);
  }
  if (categoryFilter === "reasoning") {
    return /(reasoning|deepseek-r1|\br1\b|qwq|think|math|distill|agent|logic)/.test(hay);
  }
  if (categoryFilter === "vision") {
    return /(vision|llava|moondream|multimodal|image|flux|sdxl|\bvl\b|pixtral)/.test(hay);
  }
  return hay.includes(categoryFilter);
}

export function renderRecommendedModels(recs) {
  if (!recommendedModelsGrid) return;
  latestRecommendedModels = recs || [];
  recommendedModelsGrid.innerHTML = "";

  const q = (recommendedSearchQuery || "").trim().toLowerCase();
  const filtered = latestRecommendedModels.filter((rec) => {
    if (!matchesRecommendedCategory(rec, recommendedCategoryFilter)) return false;
    if (!q) return true;
    const hay = `${rec.name || ""} ${rec.tag || ""} ${rec.category || ""} ${rec.desc || ""}`.toLowerCase();
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    recommendedModelsGrid.innerHTML = `<div class="text-muted text-xs" style="grid-column: 1 / -1; padding: 12px 2px;">No recommended models match your current filter.</div>`;
    return;
  }

  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();

  filtered.forEach((rec) => {
    const card = document.createElement("div");
    card.className = "recommended-model-card";

    const normTag = (rec.tag || "").trim().toLowerCase();
    const normName = (rec.name || "").trim().toLowerCase();

    const isDownloadingThis = (isModelDownloading || isDownloadPaused) && normActive && (
      isSameModelTag(normActive, normTag) ||
      isSameModelTag(normActive, normName)
    );

    let footerBtnHtml;
    if (rec.is_installed) {
      footerBtnHtml = `<span class="active-badge">${SVG_ICONS.check} Installed</span>`;
    } else if (isDownloadingThis) {
      if (isDownloadPaused) {
        footerBtnHtml = `<button type="button" class="btn btn-warning btn-sm btn-download-rec downloading-paused" data-tag="${escapeHtml(rec.tag)}" title="Click to view download popup or resume"><svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct || 0}%)</span></button>`;
      } else {
        footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec downloading-active" data-tag="${escapeHtml(rec.tag)}" title="Click to view live download progress in popup"><span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct || 0}%)...</span></button>`;
      }
    } else if (isModelDownloading || isDownloadPaused) {
      footerBtnHtml = `<button type="button" class="btn btn-secondary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}" title="Download in progress (${activeDownloadingModelTag || 'another model'}). Click to view details or switch.">Install Model</button>`;
    } else {
      footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}">Install Model</button>`;
    }

    const fitMode = rec.vram_fit && rec.vram_fit.fit_mode ? String(rec.vram_fit.fit_mode) : "";
    const fitClass = fitMode === "GPU_FULL"
      ? "fit-full"
      : (fitMode.includes("HYBRID") || fitMode.includes("OFFLOAD"))
        ? "fit-hybrid"
        : (fitMode.includes("WARN") || fitMode.includes("CPU"))
          ? "fit-warn"
          : "";
    const fitBadge = fitMode
      ? `<span class="rec-fit-badge ${fitClass}" title="${escapeHtml(rec.vram_fit.advisory || "")}">${escapeHtml(fitMode)}</span>`
      : `<span></span>`;
    card.innerHTML = `
      <div class="rec-model-header">
        <span class="rec-model-name">${escapeHtml(rec.name)}</span>
        <span class="rec-model-size">${escapeHtml(rec.size)}</span>
      </div>
      <div class="rec-model-desc">${escapeHtml(rec.desc)}</div>
      <div class="rec-model-footer">
        ${fitBadge}
        ${footerBtnHtml}
      </div>
    `;

    const dlBtn = card.querySelector(".btn-download-rec");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        openModelInstallModal(rec, false);
      });
    }

    recommendedModelsGrid.appendChild(card);
  });
}

export function syncDownloadUI(pct, statusText, bytesText, isPaused = false, speedText = undefined) {
  if (pct !== undefined && pct !== null) __set_activeDownloadPct(pct);
  if (statusText) __set_activeDownloadStatus(statusText);
  if (bytesText) __set_activeDownloadBytes(bytesText);
  if (speedText !== undefined) __set_activeDownloadSpeed(speedText);

  const tag = activeDownloadingModelTag || "Model";
  const pctNum = Math.max(0, Math.min(100, Math.round(Number(activeDownloadPct) || 0)));
  const progressValueText = isPaused
    ? `Paused at ${pctNum}%${activeDownloadBytes ? ` (${activeDownloadBytes})` : ""}`
    : `${pctNum}%${activeDownloadBytes ? ` (${activeDownloadBytes})` : ""}`;
  const applyProgressA11y = (trackEl, label) => {
    if (!trackEl) return;
    if (window.HugurA11y && typeof window.HugurA11y.setProgressBar === "function") {
      window.HugurA11y.setProgressBar(trackEl, {
        value: pctNum,
        min: 0,
        max: 100,
        valueText: progressValueText,
        label,
      });
    } else {
      trackEl.setAttribute("role", "progressbar");
      trackEl.setAttribute("aria-valuemin", "0");
      trackEl.setAttribute("aria-valuemax", "100");
      trackEl.setAttribute("aria-valuenow", String(pctNum));
      trackEl.setAttribute("aria-valuetext", progressValueText);
      trackEl.setAttribute("aria-label", label);
    }
  };

  // 1. Modal Elements
  const statusEl = document.getElementById("install-modal-status-text");
  const pctEl = document.getElementById("install-modal-pct-text");
  const barEl = document.getElementById("install-modal-progress-bar");
  const modalTrackEl = document.getElementById("install-modal-progress-track") || barEl?.parentElement;
  const bytesEl = document.getElementById("install-modal-bytes-text");
  const pauseBtn = document.getElementById("btn-pause-install-download");

  if (statusEl && activeDownloadStatus) statusEl.textContent = activeDownloadStatus;
  if (pctEl) pctEl.textContent = `${activeDownloadPct}%`;
  if (barEl) barEl.style.width = `${activeDownloadPct}%`;
  applyProgressA11y(modalTrackEl, `Downloading ${tag}`);
  if (bytesEl && activeDownloadBytes) bytesEl.textContent = activeDownloadBytes;

  const playSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>`;
  const pauseSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="4" width="4" height="16"></rect><rect x="14" y="4" width="4" height="16"></rect></svg>`;

  if (pauseBtn) {
    if (isPaused) {
      pauseBtn.classList.remove("text-danger");
      pauseBtn.classList.add("btn-primary", "paused");
      pauseBtn.innerHTML = `${playSvg}<span id="btn-pause-download-label">Resume Download</span>`;
    } else {
      pauseBtn.classList.remove("btn-primary", "paused");
      pauseBtn.classList.add("text-danger");
      pauseBtn.innerHTML = `${pauseSvg}<span id="btn-pause-download-label">Pause Download</span>`;
    }
  }

  // 2. Global Floating Widget
  const floatingWidget = document.getElementById("floating-download-widget");
  const floatingName = document.getElementById("floating-dl-name");
  const floatingPct = document.getElementById("floating-dl-pct");
  const floatingBar = document.getElementById("floating-mini-bar-fill");
  const floatingBytes = document.getElementById("floating-dl-bytes");
  const floatingPauseBtn = document.getElementById("btn-floating-pause");

  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    if (floatingName) floatingName.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (floatingPct) floatingPct.textContent = `${activeDownloadPct}%`;
    if (floatingBar) floatingBar.style.width = `${activeDownloadPct}%`;
    applyProgressA11y(
      document.getElementById("floating-download-progress-track") || floatingBar?.parentElement,
      `Background download progress for ${tag}`
    );
    if (floatingBytes) floatingBytes.textContent = activeDownloadBytes;
    if (floatingPauseBtn) {
      floatingPauseBtn.classList.toggle("paused", !!isPaused);
      floatingPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-floating-pause-text">Resume</span>`
        : `${pauseSvg}<span id="btn-floating-pause-text">Pause</span>`;
    }
  }

  // 3. Header Pill
  const headerPill = document.getElementById("header-downloading-pill");
  const headerText = document.getElementById("header-download-text");
  if (headerPill) {
    headerPill.classList.remove("hidden");
    if (headerText) {
      headerText.textContent = isPaused ? `⏸ ${tag} ${activeDownloadPct}%` : `⬇ ${tag} ${activeDownloadPct}%`;
    }
  }

  // 4. Models Strip Banner on Models Page
  const strip = document.getElementById("models-active-download-strip");
  const stripTitle = document.getElementById("models-strip-title");
  const stripStatus = document.getElementById("models-strip-status");
  const stripBar = document.getElementById("models-strip-bar");
  const stripPct = document.getElementById("models-strip-pct-val");
  const stripBytes = document.getElementById("models-strip-bytes");
  const stripPauseBtn = document.getElementById("btn-models-strip-pause");

  if (strip) {
    strip.classList.remove("hidden");
    if (stripTitle) stripTitle.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (stripStatus) stripStatus.textContent = activeDownloadStatus || "In progress...";
    if (stripBar) stripBar.style.width = `${activeDownloadPct}%`;
    applyProgressA11y(
      document.getElementById("models-strip-progress-track") || stripBar?.parentElement,
      `Model download progress for ${tag}`
    );
    if (stripPct) stripPct.textContent = `${activeDownloadPct}%`;
    if (stripBytes) stripBytes.textContent = activeDownloadBytes;
    if (stripPauseBtn) {
      stripPauseBtn.classList.toggle("paused", !!isPaused);
      stripPauseBtn.classList.toggle("text-danger", !isPaused);
      stripPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-models-strip-pause-label">Resume</span>`
        : `${pauseSvg}<span id="btn-models-strip-pause-label">Pause</span>`;
    }
  }

  // 5. Card buttons live update
  const activeCardBtn = Array.from(document.querySelectorAll(".btn-download-rec")).find((el) => el.getAttribute("data-tag") === tag) ||
                        document.querySelector(`.btn-download-rec.downloading-active`) ||
                        document.querySelector(`.btn-download-rec.downloading-paused`);
  if (activeCardBtn) {
    if (isPaused) {
      activeCardBtn.className = "btn btn-warning btn-sm btn-download-rec downloading-paused";
      activeCardBtn.innerHTML = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct}%)</span>`;
    } else {
      activeCardBtn.className = "btn btn-primary btn-sm btn-download-rec downloading-active";
      activeCardBtn.innerHTML = `<span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct}%)...</span>`;
    }
  }

  // 6. Pull input progress on main page
  if (pullProgressContainer) pullProgressContainer.classList.remove("hidden");
  if (pullProgressBar) pullProgressBar.style.width = `${activeDownloadPct}%`;
  applyProgressA11y(
    document.getElementById("pull-progress-track") || pullProgressBar?.parentElement,
    `Custom model download progress for ${tag}`
  );
  if (pullPercentText) pullPercentText.textContent = `${activeDownloadPct}%`;
  if (pullStatusText && activeDownloadStatus) pullStatusText.textContent = activeDownloadStatus;

  // 7. Inline chat first-run setup card progress
  syncInlineSetupDownloadUI(isPaused);

  // Announce only major milestones (paused, 25%, 50%, 75%) so rapid 1% ticks do not flood speech.
  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function" && isModelDownloading) {
    window.HugurA11y.announceProgressMilestone(`model-download:${tag}`, {
      label: `Downloading ${tag}`,
      status: isPaused ? "paused" : "progress",
      pct: pctNum,
    });
  }
}

export function hideDownloadWidgets() {
  document.getElementById("floating-download-widget")?.classList.add("hidden");
  document.getElementById("header-downloading-pill")?.classList.add("hidden");
  document.getElementById("models-active-download-strip")?.classList.add("hidden");
  if (pullProgressContainer) pullProgressContainer.classList.add("hidden");
}

export async function loadRecommendedModels() {
  const res = await fetchBridgeJson("/api/models/recommended");
  if (res.ok && res.data && res.data.success && res.data.recommended) {
    BridgeConnectionStore.clearFailedPanel("recommended-models");
    renderRecommendedModels(res.data.recommended);
    return;
  }
  console.warn("Failed to load recommended models:", res.message || res.status);
  if (recommendedModelsGrid) {
    renderPanelErrorState(recommendedModelsGrid, {
      message: formatPanelErrorMessage("recommended models", res),
      onRetry: loadRecommendedModels,
      panelKey: "recommended-models",
    });
  }
}

export function pauseActiveDownload() {
  if (isModelDownloading) {
    if (activeDownloadAbortController) {
      activeDownloadAbortController.abort();
      __set_activeDownloadAbortController(null);
    }
    __set_isModelDownloading(false);
    __set_isDownloadPaused(true);

    syncDownloadUI(activeDownloadPct, `Download paused at ${activeDownloadPct}%. Progress saved.`, activeDownloadBytes, true);

    const confirmLabel = document.getElementById("btn-confirm-install-label");
    if (confirmLabel) confirmLabel.textContent = "Confirm & Resume Download";
    const cancelBtn = document.getElementById("btn-cancel-install-modal");
    if (cancelBtn) cancelBtn.style.display = "";

    showToast(`Model download paused for ${activeDownloadingModelTag || "model"} (${activeDownloadPct}%).`, "warning", "Download Paused");

    if (latestRecommendedModels.length > 0) {
      renderRecommendedModels(latestRecommendedModels);
    }
  } else if (isDownloadPaused) {
    resumeActiveDownload();
  }
}

export function cancelActiveDownload() {
  if (activeDownloadAbortController) {
    activeDownloadAbortController.abort();
    __set_activeDownloadAbortController(null);
  }
  const cancelledModel = activeDownloadingModelTag || "model";
  __set_isModelDownloading(false);
  __set_isDownloadPaused(false);
  __set_activeDownloadingModelTag(null);
  __set_activeDownloadPct(0);
  __set_activeDownloadBytes("0 MB / 0 MB");
  __set_activeDownloadSpeed("");
  __set_activeDownloadStatus("");

  hideDownloadWidgets();
  resetInlineSetupDownloadUI("");

  const progressSec = document.getElementById("install-modal-progress-section");
  if (progressSec) progressSec.classList.add("hidden");

  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (confirmBtn) {
    confirmBtn.disabled = false;
    confirmBtn.classList.remove("btn-secondary");
    confirmBtn.classList.add("btn-primary");
  }
  if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Cancelled download for ${cancelledModel}.`, "info", "Download Cancelled");

  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }
}

export function resumeActiveDownload() {
  __set_isDownloadPaused(false);
  if (!currentInstallTargetModel && activeDownloadingModelTag) {
    __set_currentInstallTargetModel({ tag: activeDownloadingModelTag, name: activeDownloadingModelTag });
  }
  if (currentInstallTargetModel) {
    showToast(`Resuming download for ${activeDownloadingModelTag || currentInstallTargetModel.name}...`, "info", "Download Resumed");
    startModelDownload(currentInstallTargetModel, currentInstallTargetPath);
  }
}


// Cross-module state setters
export function __set_availableModels(next) {
  availableModels = next;
  return availableModels;
}
export function __set_latestRecommendedModels(next) {
  latestRecommendedModels = next;
  return latestRecommendedModels;
}
export function __set_pendingDeleteBtn(next) {
  pendingDeleteBtn = next;
  return pendingDeleteBtn;
}
export function __set_pendingDeleteModel(next) {
  pendingDeleteModel = next;
  return pendingDeleteModel;
}
export function __set_serverVisionReady(next) {
  serverVisionReady = next;
  return serverVisionReady;
}
export function __set_recommendedCategoryFilter(next) {
  recommendedCategoryFilter = next;
  return recommendedCategoryFilter;
}
export function __set_recommendedSearchQuery(next) {
  recommendedSearchQuery = next;
  return recommendedSearchQuery;
}
