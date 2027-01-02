// HUGUR Studio ES Module: models/hardware_fit.js
import { showToast, switchTab } from "../client/lifecycle.js";
import { syncLegacyApiBaseGlobal } from "../compat/globals.js";
import { _findActiveLocalGgufModel, openModelLoadSettingsDrawer } from "./load_settings_drawer.js";
import { availableModels, renderInstalledModels } from "./model_crud.js";
import { switchHubTab } from "./model_hub.js";
import { populateModelSelectors } from "./model_selector.js";
import { _detectedPlatformOs } from "../projects/workspace_providers.js";
import { API_BASE } from "../state/store.js";

// =========================================================================
// Shared Hardware Readiness & Model Fit Matrix Cache
// =========================================================================
export const hwFitCache = {
  profile: "auto_balanced",
  deepHardware: null,
  fitMatrix: [],
  fitByModel: new Map(),
  memoryStatus: null,
  lastFetchedAt: 0,
  inFlight: null,
};

export function formatCtxTokens(ctxSize) {
  const n = Number(ctxSize || 0);
  if (!Number.isFinite(n) || n <= 0) return "? ctx";
  if (n >= 1024 && n % 1024 === 0) return `${Math.round(n / 1024)}k ctx`;
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k ctx`;
  return `${n} ctx`;
}

export function formatHwProfileLabel(profile) {
  const p = String(profile || "auto_balanced").toLowerCase();
  const labels = {
    auto_balanced: "Auto Balanced",
    max_context: "Max Context",
    max_speed: "Max Speed",
    qlora_training_guard: "QLoRA Guard",
  };
  return labels[p] || "Auto Balanced";
}

export function formatComputeTierLabel(tier) {
  const t = String(tier || "BALANCED").toUpperCase();
  if (t === "COMPRESSED") return "Compressed Tier";
  if (t === "PERFORMANCE" || t === "HIGH") return "Performance Tier";
  if (t === "BALANCED") return "Balanced Tier";
  return `${t.charAt(0) + t.slice(1).toLowerCase()} Tier`;
}

export function normalizeFitModelKey(name) {
  return String(name || "").trim().toLowerCase();
}

export function lookupModelFit(modelName) {
  const key = normalizeFitModelKey(modelName);
  if (!key) return null;
  if (hwFitCache.fitByModel.has(key)) return hwFitCache.fitByModel.get(key);
  const stripped = key.endsWith(":latest") ? key.slice(0, -7) : `${key}:latest`;
  if (hwFitCache.fitByModel.has(stripped)) return hwFitCache.fitByModel.get(stripped);
  return null;
}

export function formatLiveMemorySummary() {
  const mem = hwFitCache.memoryStatus;
  if (mem && mem.avail_ram_mb != null) {
    const availGb = (Number(mem.avail_ram_mb || 0) / 1024).toFixed(1);
    const vramPart = mem.vram_mb ? `VRAM ${(Number(mem.vram_mb) / 1024).toFixed(1)}G` : "CPU";
    return `RAM ${availGb}G · ${vramPart}`;
  }
  const deep = hwFitCache.deepHardware;
  if (deep) {
    const ramMb = deep.memory
      ? (deep.memory.avail_phys_mb != null ? deep.memory.avail_phys_mb : deep.memory.ram_available_mb)
      : null;
    const gpus = (deep.gpu && deep.gpu.gpus) || [];
    const g0 = gpus[0] || {};
    const ramPart = ramMb != null ? `RAM ${(Number(ramMb) / 1024).toFixed(1)}G` : "RAM --";
    const hasGpuVram = (g0.vram_free_mb != null && Number(g0.vram_free_mb) > 0) || (g0.vram_total_mb != null && Number(g0.vram_total_mb) > 0);
    const vramPart = hasGpuVram && g0.vram_free_mb != null ? `VRAM ${(Number(g0.vram_free_mb) / 1024).toFixed(1)}G` : "CPU";
    return `${ramPart} · ${vramPart}`;
  }
  const pillText = document.getElementById("header-memory-text");
  return (pillText && pillText.textContent) || "RAM --";
}

export function renderHardwareReadinessSummary() {
  const deep = hwFitCache.deepHardware || {};
  const tier = (deep.budget && deep.budget.compute_tier) || "BALANCED";
  const spillRisk = deep.vram_spillover_risk != null ? deep.vram_spillover_risk : deep.wddm_spillover_risk;
  const spillTag = _detectedPlatformOs === "windows" ? " · WDDM Spill" : " · VRAM Spill";
  const tierLabel = `${formatComputeTierLabel(tier)}${spillRisk ? spillTag : ""}`;

  const profSel = document.getElementById("setting-hw-profile");
  if (profSel && hwFitCache.profile && profSel.value !== hwFitCache.profile) {
    profSel.value = hwFitCache.profile;
  }

  const tierBadge = document.getElementById("hw-compute-tier-badge");
  if (tierBadge) {
    tierBadge.textContent = tierLabel;
    tierBadge.className = "badge hw-tier-pill " + (tier === "COMPRESSED" ? "badge-unverified" : "badge-subtle");
  }

  const advEl = document.getElementById("hw-inline-advisory");
  if (advEl) {
    const advs = Array.isArray(deep.advisories) ? deep.advisories : [];
    if (advs.length > 0) {
      advEl.textContent = advs.join(" | ");
      advEl.classList.remove("hidden");
      advEl.classList.add("warn");
    } else {
      advEl.textContent = "";
      advEl.classList.add("hidden");
      advEl.classList.remove("warn");
    }
  }

  // Update concise read-only Settings summary
  const settingsProfEl = document.getElementById("settings-hw-profile-summary");
  if (settingsProfEl) {
    settingsProfEl.textContent = formatHwProfileLabel(hwFitCache.profile);
  }
  const settingsTierEl = document.getElementById("settings-hw-tier-summary");
  if (settingsTierEl) {
    settingsTierEl.textContent = tierLabel;
  }
  const settingsModelsEl = document.getElementById("settings-hw-models-summary");
  if (settingsModelsEl) {
    const count = hwFitCache.fitMatrix.length;
    settingsModelsEl.textContent = count > 0
      ? `${count} local model${count === 1 ? "" : "s"} sized in Model Manager.`
      : "Per-model VRAM fit & KV sizing available in Model Manager.";
  }
}

export async function refreshHardwareFitCache({ profileOverride = null, force = false, skipRender = false } = {}) {
  const now = Date.now();
  if (!force && !profileOverride && hwFitCache.inFlight) {
    return hwFitCache.inFlight;
  }
  if (!force && !profileOverride && hwFitCache.lastFetchedAt > 0 && (now - hwFitCache.lastFetchedAt) < 8000) {
    return hwFitCache;
  }

  const profSel = document.getElementById("setting-hw-profile");
  const requestedProf = profileOverride || hwFitCache.profile || (profSel && profSel.value) || "auto_balanced";

  const task = (async () => {
    try {
      const [deepRes, initialFitRes] = await Promise.all([
        fetch(`${API_BASE}/api/hardware/deep_status`),
        fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(requestedProf)}`),
      ]);
      const [deepData, initialFitData] = await Promise.all([
        deepRes.json(),
        initialFitRes.json(),
      ]);
      const effectiveProf = profileOverride || (deepData && deepData.profile) || requestedProf || "auto_balanced";
      let fitData = initialFitData;
      if (!profileOverride && effectiveProf !== requestedProf) {
        const refetchedFitRes = await fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(effectiveProf)}`);
        fitData = await refetchedFitRes.json();
      }

      hwFitCache.profile = effectiveProf;
      if (deepData && deepData.deep_hardware) {
        hwFitCache.deepHardware = deepData.deep_hardware;
      }
      const rows = (fitData && Array.isArray(fitData.matrix)) ? fitData.matrix : [];
      hwFitCache.fitMatrix = rows;
      hwFitCache.fitByModel = new Map();
      rows.forEach((row) => {
        const key = normalizeFitModelKey(row.model || row.model_id || row.name);
        if (key) hwFitCache.fitByModel.set(key, row);
      });
      hwFitCache.lastFetchedAt = Date.now();

      renderHardwareReadinessSummary();
      if (!skipRender) {
        if (Array.isArray(availableModels) && availableModels.length > 0) {
          renderInstalledModels(availableModels);
          populateModelSelectors(availableModels);
        } else {
          populateModelSelectors(availableModels || []);
        }
      }
    } catch {
      // Non-blocking fallback: preserve any existing cached state
    } finally {
      if (hwFitCache.inFlight === task) {
        hwFitCache.inFlight = null;
      }
    }
    return hwFitCache;
  })();

  hwFitCache.inFlight = task;
  return task;
}

export function setupHardwareReadinessControls() {
  const profSel = document.getElementById("setting-hw-profile");
  if (profSel && !profSel._boundHwProf) {
    profSel._boundHwProf = true;
    profSel.addEventListener("change", async () => {
      const nextProf = profSel.value;
      try {
        const r = await fetch(`${API_BASE}/api/hardware/tune_profile`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ profile: nextProf }),
        });
        const j = await r.json();
        if (!r.ok || !j.success) throw new Error(j.error || "Profile update failed");
        hwFitCache.profile = nextProf;
        await refreshHardwareFitCache({ profileOverride: nextProf, force: true });
        showToast(`KV & Context Profile set to ${formatHwProfileLabel(nextProf)}`, "success");
      } catch (err) {
        showToast(`Could not save profile: ${err.message}`, "error");
      }
    });
  }

  const btnSettingsOpenModels = document.getElementById("btn-settings-open-models");
  if (btnSettingsOpenModels && !btnSettingsOpenModels._boundOpenModels) {
    btnSettingsOpenModels._boundOpenModels = true;
    btnSettingsOpenModels.addEventListener("click", async () => {
      switchTab("models");
      if (typeof switchHubTab === "function") {
        switchHubTab("local");
      }
      const activeLocalGguf = _findActiveLocalGgufModel();
      if (activeLocalGguf && typeof openModelLoadSettingsDrawer === "function") {
        await openModelLoadSettingsDrawer(activeLocalGguf);
      }
    });
  }

  const btnOpenHw = document.getElementById("btn-open-hw-inspector");
  if (btnOpenHw && !btnOpenHw._boundHw) {
    btnOpenHw._boundHw = true;
    btnOpenHw.addEventListener("click", async () => {
      syncLegacyApiBaseGlobal(API_BASE);
      if (window.HugurMcpAppHost && typeof window.HugurMcpAppHost.openPane === "function") {
        try {
          const profSelEl = document.getElementById("setting-hw-profile");
          const activeProf = (profSelEl && profSelEl.value) || hwFitCache.profile || "auto_balanced";
          const [deepRes, fitRes] = await Promise.all([
            fetch(`${API_BASE}/api/hardware/deep_status`),
            fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(activeProf)}`),
          ]);
          const deepData = await deepRes.json();
          const fitData = await fitRes.json();
          const payload = {
            ...(deepData.deep_hardware || hwFitCache.deepHardware || {}),
            profile: deepData.profile || activeProf,
            sidecar_slots: (deepData.sidecar_telemetry && deepData.sidecar_telemetry.slots) || [],
            fit_matrix: fitData.matrix || [],
          };
          await window.HugurMcpAppHost.openPane("ui://hugur/hardware-resource-inspector", payload);
        } catch (err) {
          showToast(`Hardware Inspector error: ${err.message}`, "error");
        }
      }
    });
  }
}
// Thin domain facade re-exports for backward compatibility
export { availableModels, latestRecommendedModels, pendingDeleteBtn, recommendedCategoryFilter, recommendedSearchQuery, pendingDeleteModel, serverVisionReady, loadInstalledModels, unlinkExternalGgufFolder, renderInstalledModels, openDeleteModelModal, closeDeleteModelModal, isSameModelTag, matchesRecommendedCategory, renderRecommendedModels, syncDownloadUI, hideDownloadWidgets, loadRecommendedModels, pauseActiveDownload, cancelActiveDownload, resumeActiveDownload, __set_availableModels, __set_latestRecommendedModels, __set_pendingDeleteBtn, __set_pendingDeleteModel, __set_serverVisionReady, __set_recommendedCategoryFilter, __set_recommendedSearchQuery } from "./model_crud.js";
export { _activeTriggerLabel, _pendingPreloadModel, activeModel, compareModels, getNavigableCustomModelItems, focusCustomModelItem, focusInitialCustomModelItem, setProviderSubmenuExpanded, activateCustomModelOption, setupCustomModelDropdown, positionProviderSubmenu, positionUnifiedPopover, openCustomModelMenu, closeCustomModelMenu, MODEL_TIER_KEYWORDS, MODEL_TIER_BADGES, MODEL_TIER_STRATEGY, classifyModelTier, getModelCategoryBadge, updateTriggerLabel, selectCustomModel, populateModelSelectors, syncActiveModelAcrossViews, switchModel, __set__activeTriggerLabel, __set__pendingPreloadModel, __set_activeModel, __set_compareModels } from "./model_selector.js";
export { registerModelDownloadsHooks, assertModelDownloadsHooksRegistered, activeDownloadAbortController, activeDownloadBytes, activeDownloadPct, activeDownloadSpeed, activeDownloadStatus, activeDownloadingModelTag, currentInstallTargetModel, currentInstallTargetPath, isDownloadPaused, isModelDownloading, checkInstallPathStorage, openModelInstallModal, handleDownloadSuccess, formatDownloadError, handleDownloadFailure, startModelDownload, pullModel, __set_activeDownloadAbortController, __set_activeDownloadBytes, __set_activeDownloadPct, __set_activeDownloadSpeed, __set_activeDownloadStatus, __set_activeDownloadingModelTag, __set_currentInstallTargetModel, __set_currentInstallTargetPath, __set_isDownloadPaused, __set_isModelDownloading } from "./model_downloads.js";
export { registerCloudApiKeysHooks, assertCloudApiKeysHooksRegistered, pendingRemoveProviderId, pendingRemoveProviderName, setupCloudKeys, PROVIDER_KEY_LINKS, openApiKeyModal, closeApiKeyModal, openRemoveKeyModal, closeRemoveKeyModal, initApiKeyModals, __set_pendingRemoveProviderId, __set_pendingRemoveProviderName } from "./cloud_api_keys.js";
export { registerHeaderPopoversHooks, assertHeaderPopoversHooksRegistered, classifyModelStrategy, CHAT_OPTION_MODE_CHIPS, positionHeaderFloatingPopover, syncChatToolsBadge, closeChatToolsMenu, syncChatHeaderCompactMode, setupChatToolsMenu, closeChatOptionsPopover, syncChatOptionsUI, setupChatOptionsPopover, updateVirtualModelsBarActive } from "../chat/header_popovers.js";
