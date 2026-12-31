// HUGUR Studio ES Module: models/header_memory.js
import { fetchBridgeJson, headerModelSelect } from "../client/bridge.js";
import { isAppWindowHidden, showToast } from "../client/lifecycle.js";
import {
  __set__memOptTimer,
  _isRuntimeWindowHidden,
  _lastRuntimeSnapshot,
  _memOptTimer,
  _runtimeSseConnected,
  _runtimeSseController,
  bindRuntimeTelemetryVisibility,
  connectRuntimeTelemetryStream,
  disconnectRuntimeTelemetryStream,
  ejectLocalEngine,
  renderRuntimeTelemetry,
  setVramInspectorDrawerOpen,
  stopRuntimePollingFallback,
} from "../diagnostics/telemetry_bar.js";
import {
  __set__pendingPreloadModel,
  _activeTriggerLabel,
  _pendingPreloadModel,
  activeModel,
  availableModels,
  closeCustomModelMenu,
  compareModels,
  formatLiveMemorySummary,
  hwFitCache,
  populateModelSelectors,
  refreshHardwareFitCache,
  renderInstalledModels,
} from "./hardware_fit.js";
import { openModelLoadSettingsDrawer } from "./load_settings_drawer.js";
import { DisclosureOverlayController } from "./model_hub.js";
import { loadDoctorTelemetry } from "../projects/workspace_providers.js";
import { API_BASE } from "../state/store.js";
import { compareMode } from "../chat/compare.js";

export let _activeHwProfile = "auto_balanced";
export let _hwProfileInitialized = false;
export let _latestFitMatrixByModel = {};
export let _latestMemoryStatus = null;


// =========================================================================
// Unified Header Model, Live VRAM Meter, Preload Status, 1-Click Eject & Memory Popover
// =========================================================================

let _latestFitMatrixList = [];


let _memEjectInFlight = false;

export function _formatMemGb(mb, decimals = 1) {
  return (Number(mb || 0) / 1024).toFixed(decimals);
}

export const MEM_POLL_ACTIVE_MS = 5000;

let _lastShownPreloadErrorTs = null;
let _memFastPollsRemaining = 0;

export function modelNamesMatch(a, b) {
  const na = String(a || "").trim().toLowerCase();
  const nb = String(b || "").trim().toLowerCase();
  if (!na || !nb) return false;
  if (na === nb) return true;
  if (!na.includes(":") && `${na}:latest` === nb) return true;
  if (!nb.includes(":") && `${nb}:latest` === na) return true;
  return false;
}

export function isLocalModelName(modelName) {
  const clean = String(modelName || "").trim();
  if (!clean) return false;
  const low = clean.toLowerCase();
  if (low === "auto" || low === "auto:fast" || low === "auto:smart" || low === "fusion") {
    return false;
  }
  const cloudProviders = window.__cloudProviders || [];
  for (const prov of cloudProviders) {
    if (Array.isArray(prov.models) && prov.models.some((m) => modelNamesMatch(m, clean))) {
      return false;
    }
  }
  const configuredCloud = window.__configuredCloudModels || [];
  if (configuredCloud.some((cm) => modelNamesMatch(cm.model_name, clean))) {
    return false;
  }
  return true;
}

export function getNormalizedLoadedModels(memStatus) {
  if (!memStatus) return [];
  const src = Array.isArray(memStatus.ollama_models_detail) && memStatus.ollama_models_detail.length > 0
    ? memStatus.ollama_models_detail
    : (Array.isArray(memStatus.ollama_loaded_models) ? memStatus.ollama_loaded_models : []);
  return src
    .map((entry) => {
      if (typeof entry === "string") {
        return { name: entry, engine: "ollama", vram_mb: 0, size_mb: 0 };
      }
      if (entry && typeof entry === "object" && entry.name) {
        return {
          ...entry,
          engine: entry.engine || "ollama",
          vram_mb: Number(entry.vram_mb || 0),
        };
      }
      return null;
    })
    .filter(Boolean);
}

export function getResidentModelEntry(modelName, memStatus) {
  if (!modelName || !memStatus) return null;
  const loaded = getNormalizedLoadedModels(memStatus);
  const hit = loaded.find((m) => modelNamesMatch(m.name, modelName));
  if (hit) return hit;
  if (memStatus.llama_running) {
    const low = String(modelName).toLowerCase();
    if (low.includes("ternary-bonsai") || low.endsWith(".gguf")) {
      return { name: modelName, engine: "llama.cpp", vram_mb: Number(memStatus.vram_used_mb || 0), size_mb: 0 };
    }
  }
  return null;
}

export function hasAnyResidentLocalModel(memStatus) {
  if (!memStatus) return false;
  return getNormalizedLoadedModels(memStatus).length > 0 || Boolean(memStatus.llama_running);
}

export function getResidencySignature(memStatus) {
  if (!memStatus) return "";
  const names = getNormalizedLoadedModels(memStatus)
    .map((m) => `${m.name}:${Number(m.vram_mb || 0).toFixed(0)}`)
    .sort()
    .join(",");
  return `${names}|llama:${memStatus.llama_running ? 1 : 0}|load:${memStatus.loading_model || ""}`;
}

export function updateModelTriggerDescription() {
  const trigger = document.getElementById("custom-model-trigger");
  if (!trigger) return;

  // Derive accessible name directly from visible DOM text (WCAG 2.2 SC 2.5.3 / G211).
  if (trigger.hasAttribute("aria-label")) {
    trigger.removeAttribute("aria-label");
  }

  const descParts = ["Model selector"];
  const statusBadge = document.getElementById("cmd-model-status-badge");
  if (statusBadge && !statusBadge.classList.contains("hidden") && statusBadge.textContent.trim()) {
    descParts.push(`Status: ${statusBadge.textContent.trim()}`);
  }

  const fitEl = document.getElementById("cmd-trigger-fit");
  if (fitEl && !fitEl.classList.contains("hidden") && fitEl.textContent.trim()) {
    descParts.push(`Fit: ${fitEl.textContent.trim()}`);
  }

  const memEl = document.getElementById("cmd-trigger-mem");
  if (_latestMemoryStatus) {
    const availMb = Number(_latestMemoryStatus.avail_ram_mb || 0);
    const totalRamMb = Number(_latestMemoryStatus.total_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const ramDesc = totalRamMb > 0
      ? `RAM: ${availGb} of ${_formatMemGb(totalRamMb, 1)} GB free`
      : `RAM: ${availGb} GB free`;
    const vramTotalMb = _latestMemoryStatus.vram_total_mb != null
      ? Number(_latestMemoryStatus.vram_total_mb)
      : (_latestMemoryStatus.vram_mb != null ? Number(_latestMemoryStatus.vram_mb) : 0);
    const hasVram = Number.isFinite(vramTotalMb) && vramTotalMb > 0;
    const vramUsedMb = _latestMemoryStatus.vram_used_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_used_mb))
      ? Number(_latestMemoryStatus.vram_used_mb)
      : null;
    let vramDesc = "VRAM: CPU mode";
    if (hasVram && vramUsedMb != null) {
      vramDesc = `VRAM: ${_formatMemGb(vramUsedMb, 1)} of ${_formatMemGb(vramTotalMb, 1)} GB used`;
    } else if (hasVram) {
      vramDesc = `VRAM: ${_formatMemGb(vramTotalMb, 1)} GB available`;
    } else if (vramUsedMb != null && vramUsedMb > 0) {
      vramDesc = `VRAM: ${_formatMemGb(vramUsedMb, 1)} GB used`;
    }
    descParts.push(`${ramDesc}, ${vramDesc}`);
  } else if (memEl && memEl.textContent.trim()) {
    descParts.push(memEl.textContent.trim());
  }

  const barFill = document.getElementById("header-vram-bar-fill");
  const warningLabels = [];
  if (barFill && barFill.classList.contains("vram-crit")) {
    warningLabels.push("Critical VRAM");
  } else if (barFill && barFill.classList.contains("vram-warn")) {
    warningLabels.push("High VRAM");
  }
  if (trigger.classList.contains("mem-low")) {
    warningLabels.push("Low memory");
  }
  if (warningLabels.length > 0) {
    descParts.push(`Warning: ${warningLabels.join(", ")}`);
  }

  descParts.push("Select AI model, inspect VRAM fit, switch KV profile, and optimize memory");
  const descText = `${descParts.join(". ")}.`;

  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.setAccessibleDescription === "function") {
    window.HugurA11y.setAccessibleDescription(trigger, descText, { id: "custom-model-trigger-desc" });
  } else {
    let descEl = document.getElementById("custom-model-trigger-desc");
    if (!descEl && trigger.parentNode) {
      descEl = document.createElement("span");
      descEl.id = "custom-model-trigger-desc";
      descEl.className = "sr-only";
      if (typeof trigger.parentNode.insertBefore === "function") {
        trigger.parentNode.insertBefore(descEl, trigger.nextSibling || null);
      } else if (typeof trigger.parentNode.appendChild === "function") {
        trigger.parentNode.appendChild(descEl);
      }
    }
    if (descEl) {
      descEl.textContent = descText;
      trigger.setAttribute("aria-describedby", "custom-model-trigger-desc");
    }
  }
}

export function updateModelTriggerStatusBadge() {
  const badge = document.getElementById("cmd-model-status-badge");
  if (!badge) {
    updateModelTriggerDescription();
    return;
  }

  const current = activeModel || (headerModelSelect ? headerModelSelect.value : "");
  if (!isLocalModelName(current)) {
    badge.classList.add("hidden");
    badge.classList.remove("is-loaded", "is-loading", "is-standby", "is-error");
    updateModelTriggerDescription();
    return;
  }

  const loadingName = (_latestMemoryStatus && _latestMemoryStatus.loading_model) || _pendingPreloadModel;
  const isLoading = Boolean(loadingName && modelNamesMatch(loadingName, current));
  const preloadErr = _latestMemoryStatus && _latestMemoryStatus.preload_error && typeof _latestMemoryStatus.preload_error === "object"
    ? _latestMemoryStatus.preload_error
    : null;
  const hasPreloadError = Boolean(preloadErr && preloadErr.model && modelNamesMatch(preloadErr.model, current));
  const isLoaded = Boolean(getResidentModelEntry(current, _latestMemoryStatus));

  badge.classList.remove("hidden", "is-loaded", "is-loading", "is-standby", "is-error");
  if (isLoading) {
    badge.textContent = "Loading";
    badge.classList.add("is-loading");
    badge.title = `Warming ${current} weights into memory...`;
  } else if (hasPreloadError) {
    badge.textContent = "Load Failed";
    badge.classList.add("is-error");
    badge.title = preloadErr.message || `Failed to load ${current}`;
  } else if (isLoaded) {
    badge.textContent = "Loaded";
    badge.classList.add("is-loaded");
    badge.title = `${current} is resident in GPU/RAM memory`;
  } else {
    badge.textContent = "Standby";
    badge.classList.add("is-standby");
    badge.title = `${current} is installed on disk (not loaded in VRAM)`;
  }

  updateModelTriggerDescription();
}

export async function retryPreloadModel(modelName, triggerBtn = null) {
  const target = String(modelName || activeModel || "").trim();
  if (!target) return;
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Retrying...";
  }
  (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(target) : (globalThis._pendingPreloadModel = (target)));
  if (_latestMemoryStatus && typeof _latestMemoryStatus === "object") {
    _latestMemoryStatus = { ..._latestMemoryStatus, preload_error: null, loading_model: target };
  }
  updateModelTriggerStatusBadge();
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }
  try {
    const res = await fetch(`${API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: target, preload: true }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.preloading) {
      (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(data.loading_model || target) : (globalThis._pendingPreloadModel = (data.loading_model || target)));
      updateModelTriggerStatusBadge();
      triggerActiveMemoryPolling(true);
      showToast(`Retrying load for ${target}...`, "info", "Preloading Model");
    } else {
      (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(null) : (globalThis._pendingPreloadModel = (null)));
      updateModelTriggerStatusBadge();
    }
  } catch (err) {
    (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(null) : (globalThis._pendingPreloadModel = (null)));
    updateModelTriggerStatusBadge();
    showToast(`Failed to retry loading ${target}: ${err.message}`, "error", "Retry Failed");
    await refreshMemoryOptimizerPill(false);
  } finally {
    if (triggerBtn && document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = "Retry Load";
    }
  }
}

const _ALLOWED_LOAD_CONFIG_OVERRIDE_KEYS = [
  "ctx_size",
  "n_gpu_layers",
  "kv_cache_k",
  "kv_cache_v",
  "flash_attention",
  "offload_kv_cache_to_gpu",
  "idle_ttl_minutes",
  "auto_evict",
];

async function applyPreloadRecoveryAction(modelName, action, triggerBtn = null) {
  const target = String(modelName || activeModel || "").trim();
  if (!target || !action || typeof action !== "object") return;

  const actionId = String(action.id || "").trim();
  if (actionId !== "lower_context" && actionId !== "reduce_gpu_offload") return;

  const rawOverrides = action.overrides && typeof action.overrides === "object" ? action.overrides : {};
  const overridePatch = {};
  if (actionId === "lower_context" && Number.isInteger(rawOverrides.ctx_size) && rawOverrides.ctx_size >= 512) {
    overridePatch.ctx_size = rawOverrides.ctx_size;
  } else if (actionId === "reduce_gpu_offload" && Number.isInteger(rawOverrides.n_gpu_layers) && rawOverrides.n_gpu_layers >= 0) {
    overridePatch.n_gpu_layers = rawOverrides.n_gpu_layers;
  } else {
    return;
  }

  const origLabel = triggerBtn ? triggerBtn.textContent : "";
  const advEl = document.getElementById("popover-mem-advisory");
  const siblingBtns = advEl ? Array.from(advEl.querySelectorAll("button")) : [];
  siblingBtns.forEach((b) => {
    b.disabled = true;
  });
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Retrying...";
  }

  const mergedConfig = {};
  try {
    const getPath = `/api/models/load_config?model=${encodeURIComponent(target)}`;
    let existingRes = null;
    if (typeof fetchBridgeJson === "function") {
      existingRes = await fetchBridgeJson(getPath);
    } else {
      const r = await fetch(`${API_BASE}${getPath}`);
      const d = await r.json();
      existingRes = { ok: r.ok, status: r.status, data: d };
    }
    const savedOverride = existingRes && existingRes.ok && existingRes.data && existingRes.data.saved_override;
    if (savedOverride && typeof savedOverride === "object") {
      _ALLOWED_LOAD_CONFIG_OVERRIDE_KEYS.forEach((key) => {
        if (Object.prototype.hasOwnProperty.call(savedOverride, key) && savedOverride[key] !== undefined && savedOverride[key] !== null) {
          mergedConfig[key] = savedOverride[key];
        }
      });
    }
  } catch {
    // Fall back to posting the selected recovery override alone if reading current overrides fails.
  }
  Object.assign(mergedConfig, overridePatch);

  (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(target) : (globalThis._pendingPreloadModel = (target)));
  if (_latestMemoryStatus && typeof _latestMemoryStatus === "object") {
    _latestMemoryStatus = { ..._latestMemoryStatus, preload_error: null, loading_model: target };
  }
  updateModelTriggerStatusBadge();
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }

  try {
    const postOpts = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: target,
        config: mergedConfig,
        load_now: true,
      }),
    };
    let resObj = null;
    if (typeof fetchBridgeJson === "function") {
      resObj = await fetchBridgeJson("/api/models/load_config", postOpts);
    } else {
      const r = await fetch(`${API_BASE}/api/models/load_config`, postOpts);
      const d = await r.json();
      resObj = { ok: r.ok, status: r.status, data: d };
    }
    const data = resObj && resObj.data;
    if (!resObj || !resObj.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${(resObj && resObj.status) || 500}`);
    }
    if (typeof refreshHardwareFitCache === "function") {
      refreshHardwareFitCache({ force: true });
    }
    if (data.reloading === true) {
      (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(target) : (globalThis._pendingPreloadModel = (target)));
      updateModelTriggerStatusBadge();
      triggerActiveMemoryPolling(true);
      const detail = actionId === "lower_context"
        ? `ctx ${overridePatch.ctx_size}`
        : `${overridePatch.n_gpu_layers} GPU layers`;
      showToast(`Retrying ${target} with ${detail}...`, "info", "Preloading Model");
    } else {
      (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(null) : (globalThis._pendingPreloadModel = (null)));
      updateModelTriggerStatusBadge();
      const reason = String(data.reload_reason || "Model reload did not start.").trim();
      showToast(`Settings saved, but reload did not start: ${reason}`, "warning", "Reload Not Started");
    }
  } catch (err) {
    (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(null) : (globalThis._pendingPreloadModel = (null)));
    updateModelTriggerStatusBadge();
    showToast(`Failed to apply recovery settings for ${target}: ${err.message}`, "error", "Recovery Failed");
    await refreshMemoryOptimizerPill(false);
  } finally {
    siblingBtns.forEach((b) => {
      if (document.body.contains(b)) {
        b.disabled = false;
      }
    });
    if (triggerBtn && document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origLabel || "Retry Load";
    }
  }
}

export function formatFitModeInfo(fitMode) {
  const mode = String(fitMode || "").toUpperCase();
  if (mode === "GPU_FULL") return { label: "GPU Full", cssClass: "fit-gpu fit-gpu-full" };
  if (mode === "GPU_PARTIAL" || mode === "HYBRID_GPU_RAM_OFFLOAD") return { label: "Hybrid Split", cssClass: "fit-hybrid" };
  if (mode === "CPU_RAM_ONLY") return { label: "CPU Only", cssClass: "fit-hybrid" };
  if (mode === "LOW_HEADROOM_WARN") return { label: "Low Headroom", cssClass: "fit-warn fit-low-headroom" };
  if (mode === "INVALID_GGUF") return { label: "Invalid GGUF", cssClass: "fit-warn fit-low-headroom" };
  return { label: "Checking Fit", cssClass: "fit-hybrid" };
}

export function formatLoadSettingsFitMode(fitMode, spillRisk = false) {
  const mode = String(fitMode || "").toUpperCase();
  const base = formatFitModeInfo(mode);
  if (mode === "GPU_FULL") {
    return spillRisk
      ? { label: "Fits in GPU memory (spillover risk)", statusClass: "fit-warn", shortLabel: base.label }
      : { label: "Fits in GPU memory", statusClass: "fit-ok", shortLabel: base.label };
  }
  if (mode === "GPU_PARTIAL" || mode === "HYBRID_GPU_RAM_OFFLOAD") {
    return spillRisk
      ? { label: "Split across GPU and RAM (spillover risk)", statusClass: "fit-warn", shortLabel: base.label }
      : { label: "Split across GPU and RAM", statusClass: "fit-warn", shortLabel: base.label };
  }
  if (mode === "CPU_RAM_ONLY") {
    return { label: "CPU memory only", statusClass: "fit-warn", shortLabel: base.label };
  }
  if (mode === "LOW_HEADROOM_WARN") {
    return { label: "Low memory headroom", statusClass: "fit-danger", shortLabel: base.label };
  }
  if (mode === "INVALID_GGUF") {
    return { label: "Unreadable model file", statusClass: "fit-danger", shortLabel: base.label };
  }
  return { label: "Checking memory fit...", statusClass: "fit-neutral", shortLabel: base.label };
}

export function formatPopoverCtxTokens(ctxSize) {
  const n = Number(ctxSize || 0);
  if (!n || Number.isNaN(n)) return "?";
  if (n >= 1024) return `${Math.round(n / 1024)}k`;
  return String(n);
}

export function syncHardwareProfileSelects(profileVal) {
  if (!profileVal) return;
  const popSel = document.getElementById("popover-hw-profile");
  if (popSel && popSel.value !== profileVal) popSel.value = profileVal;
  const setSel = document.getElementById("setting-hw-profile");
  if (setSel && setSel.value !== profileVal) setSel.value = profileVal;
}

export function applyFitMatrixRows(rows) {
  _latestFitMatrixList = Array.isArray(rows) ? rows : [];
  const nextMap = {};
  _latestFitMatrixList.forEach((row) => {
    const key = row && (row.model || row.model_id || row.name);
    if (key) nextMap[key] = row;
  });
  _latestFitMatrixByModel = nextMap;
  updateUnifiedHeaderTrigger();
  if (Array.isArray(availableModels) && availableModels.length > 0) {
    populateModelSelectors(availableModels);
  }
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }
}

export function updateUnifiedHeaderTrigger() {
  const trigger = document.getElementById("custom-model-trigger");
  const lblEl = document.getElementById("cmd-trigger-text");
  const fitSep = document.getElementById("cmd-trigger-fit-sep");
  const fitEl = document.getElementById("cmd-trigger-fit");
  const memEl = document.getElementById("cmd-trigger-mem");
  const warnEl = document.getElementById("cmd-trigger-warn");
  const barFill = document.getElementById("header-vram-bar-fill");

  let displayName = _activeTriggerLabel || activeModel || "Auto (Balanced Routing)";
  const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
  const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
  if (isCompareActive) {
    if (activeCompareModels.length >= 2) {
      const head = activeCompareModels.slice(0, 2).join(" + ");
      displayName = activeCompareModels.length > 2 ? `${head} (+${activeCompareModels.length - 2})` : head;
    } else if (activeCompareModels.length === 1) {
      displayName = `${activeCompareModels[0]} + pick 1 more`;
    } else {
      displayName = "Select 2–4 models...";
    }
  }
  if (lblEl) {
    lblEl.textContent = displayName;
    lblEl.setAttribute("title", displayName);
  }

  const activeFit = _latestFitMatrixByModel[activeModel] || null;
  if (fitEl && fitSep) {
    if (activeFit) {
      const fmt = formatFitModeInfo(activeFit.fit_mode);
      fitEl.textContent = fmt.label;
      fitEl.className = `cmd-trigger-fit ${fmt.cssClass}`;
      fitEl.classList.remove("hidden");
      fitSep.classList.remove("hidden");
    } else {
      fitEl.textContent = "";
      fitEl.classList.add("hidden");
      fitSep.classList.add("hidden");
    }
  }

  if (memEl && _latestMemoryStatus) {
    const availMb = Number(_latestMemoryStatus.avail_ram_mb || 0);
    const totalRamMb = Number(_latestMemoryStatus.total_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = _latestMemoryStatus.vram_total_mb != null
      ? Number(_latestMemoryStatus.vram_total_mb)
      : (_latestMemoryStatus.vram_mb != null ? Number(_latestMemoryStatus.vram_mb) : 0);
    const hasVram = Number.isFinite(vramTotalMb) && vramTotalMb > 0;
    const vramUsedMb = _latestMemoryStatus.vram_used_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_used_mb))
      ? Number(_latestMemoryStatus.vram_used_mb)
      : null;
    const vramFreeMb = _latestMemoryStatus.vram_free_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_free_mb))
      ? Number(_latestMemoryStatus.vram_free_mb)
      : (hasVram && vramUsedMb != null ? Math.max(0, vramTotalMb - vramUsedMb) : null);

    let vramStr = "CPU";
    let pct = 0;
    if (hasVram && vramUsedMb != null) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = Math.max(0, Math.min(100, (vramUsedMb / vramTotalMb) * 100));
    } else if (hasVram) {
      vramStr = `${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = 0;
    } else if (vramUsedMb != null && vramUsedMb > 0) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}G VRAM`;
      pct = totalRamMb > 0 ? Math.max(8, Math.min(100, (vramUsedMb / totalRamMb) * 100)) : 40;
    } else if (totalRamMb > 0) {
      const usedRamMb = Math.max(0, totalRamMb - availMb);
      pct = Math.max(0, Math.min(100, (usedRamMb / totalRamMb) * 100));
    }
    memEl.textContent = `${availGb}G RAM · ${vramStr}`;
    const vramTight = hasVram && vramFreeMb != null && (vramFreeMb < 1024 || (vramFreeMb / vramTotalMb) < 0.15);
    const isMemLow = Boolean(availMb < 1500 || vramTight);
    const isVramCrit = Boolean(hasVram && pct >= 95);
    const isVramWarn = Boolean(hasVram && pct >= 80 && pct < 95);
    if (trigger) {
      trigger.classList.toggle("mem-low", isMemLow);
    }
    if (barFill) {
      barFill.style.width = `${pct.toFixed(0)}%`;
      barFill.classList.toggle("vram-crit", isVramCrit);
      barFill.classList.toggle("vram-warn", isVramWarn);
    }
    if (warnEl) {
      warnEl.classList.remove("is-crit");
      warnEl.textContent = "";
      if (isVramCrit || isVramWarn || isMemLow) {
        const shortText = isVramCrit ? " Crit" : (isVramWarn ? " High" : " Low");
        const detailText = isVramCrit ? "ical VRAM" : (isVramWarn ? " VRAM" : " memory");
        const warnContent = document.createElement("span");
        const iconSpan = document.createElement("span");
        iconSpan.setAttribute("aria-hidden", "true");
        iconSpan.textContent = "\u26a0";
        warnContent.appendChild(iconSpan);
        warnContent.appendChild(document.createTextNode(shortText));
        const detailSpan = document.createElement("span");
        detailSpan.className = "cmd-trigger-warn-detail";
        detailSpan.textContent = detailText;
        warnContent.appendChild(detailSpan);
        warnEl.appendChild(warnContent);
        if (isVramCrit) {
          warnEl.classList.add("is-crit");
        }
        warnEl.classList.remove("hidden");
      } else {
        warnEl.classList.add("hidden");
      }
    }
  }

  updateModelTriggerStatusBadge();
}

export function renderUnifiedMemoryPane(data) {
  if (!data) return;
  const ramValEl = document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = document.getElementById("popover-mem-ram-badge");
  const vramValEl = document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = document.getElementById("popover-mem-vram-badge");
  const enginesValEl = document.getElementById("popover-mem-engines-val");
  const appsWrapEl = document.getElementById("popover-mem-apps-wrap");
  const appsListEl = document.getElementById("popover-mem-apps-list");
  const advEl = document.getElementById("popover-mem-advisory");

  const availMb = Number(data.avail_ram_mb || 0);
  const totalGb = (Number(data.total_ram_mb || 0) / 1024).toFixed(1);
  const availGb = (availMb / 1024).toFixed(1);
  const ramState = availMb >= 2048 ? { text: "Healthy", cls: "healthy" } : (availMb >= 1024 ? { text: "Tight", cls: "warning" } : { text: "Critical", cls: "error" });

  if (ramValEl) ramValEl.textContent = `${availGb} GB free / ${totalGb} GB`;
  if (ramBadgeEl) {
    ramBadgeEl.textContent = ramState.text;
    ramBadgeEl.className = `cmd-mem-badge ${ramState.cls}`;
  }

  const totalVramMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
  const hasVram = Number.isFinite(totalVramMb) && totalVramMb > 0;
  const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
  const sampleFit = _latestFitMatrixList.length > 0 ? _latestFitMatrixList[0] : null;
  const freeVramMb = data.vram_free_mb != null && Number.isFinite(Number(data.vram_free_mb))
    ? Number(data.vram_free_mb)
    : (hasVram && vramUsedMb != null
      ? Math.max(0, totalVramMb - vramUsedMb)
      : (sampleFit && sampleFit.vram_free_mb != null ? Number(sampleFit.vram_free_mb) : null));
  if (vramValEl) {
    if (hasVram && vramUsedMb != null) {
      vramValEl.textContent = `${_formatMemGb(vramUsedMb, 1)} / ${_formatMemGb(totalVramMb, 1)} GB used (${_formatMemGb(freeVramMb, 1)} GB free)`;
    } else if (hasVram && freeVramMb != null && freeVramMb >= 0) {
      vramValEl.textContent = `${(freeVramMb / 1024).toFixed(1)} GB free / ${(totalVramMb / 1024).toFixed(1)} GB`;
    } else if (hasVram) {
      vramValEl.textContent = `${(totalVramMb / 1024).toFixed(1)} GB dedicated`;
    } else {
      vramValEl.textContent = "Shared / CPU (Vulkan)";
    }
  }
  if (vramBadgeEl) {
    const vramTight = hasVram && freeVramMb != null && (freeVramMb < 1024 || (freeVramMb / totalVramMb) < 0.15);
    vramBadgeEl.textContent = hasVram ? (vramTight ? "Tight" : "Ready") : "CPU";
    vramBadgeEl.className = `cmd-mem-badge ${vramTight ? "warning" : "healthy"}`;
  }

  if (enginesValEl) {
    const engines = Array.isArray(data.active_engines) ? data.active_engines : [];
    enginesValEl.textContent = engines.length > 0 ? engines.join(", ") : "Idle (none resident)";
  }

  renderResidentModelsList(data);

  const topApps = Array.isArray(data.top_external_apps) ? data.top_external_apps : [];
  if (appsWrapEl && appsListEl) {
    if (topApps.length > 0) {
      appsWrapEl.classList.remove("hidden");
      appsListEl.textContent = topApps
        .map((a) => `${String(a.name || "app")}: ${Number(a.ram_mb || 0).toFixed(0)} MB`)
        .join(" | ");
    } else {
      appsWrapEl.classList.add("hidden");
      appsListEl.textContent = "";
    }
  }

  syncHardwareProfileSelects(_activeHwProfile);

  if (advEl) {
    const preloadErr = data.preload_error && typeof data.preload_error === "object" && data.preload_error.message
      ? data.preload_error
      : null;
    if (preloadErr) {
      advEl.textContent = "";
      advEl.className = "cmd-mem-advisory error";
      const bodyEl = document.createElement("div");
      bodyEl.className = "cmd-mem-advisory-body";

      const iconSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      iconSvg.setAttribute("class", "cmd-mem-advisory-icon");
      iconSvg.setAttribute("viewBox", "0 0 24 24");
      iconSvg.setAttribute("width", "15");
      iconSvg.setAttribute("height", "15");
      iconSvg.setAttribute("fill", "none");
      iconSvg.setAttribute("stroke", "currentColor");
      iconSvg.setAttribute("stroke-width", "2");
      iconSvg.setAttribute("aria-hidden", "true");
      const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", "12");
      circle.setAttribute("cy", "12");
      circle.setAttribute("r", "10");
      const line1 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line1.setAttribute("x1", "12");
      line1.setAttribute("y1", "8");
      line1.setAttribute("x2", "12");
      line1.setAttribute("y2", "12");
      const line2 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line2.setAttribute("x1", "12");
      line2.setAttribute("y1", "16");
      line2.setAttribute("x2", "12.01");
      line2.setAttribute("y2", "16");
      iconSvg.appendChild(circle);
      iconSvg.appendChild(line1);
      iconSvg.appendChild(line2);

      const textEl = document.createElement("span");
      textEl.className = "cmd-mem-advisory-text";
      const errModel = String(preloadErr.model || activeModel || "local model");
      textEl.textContent = `Preload failed for ${errModel}: ${String(preloadErr.message)}`;

      bodyEl.appendChild(iconSvg);
      bodyEl.appendChild(textEl);

      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "cmd-mem-retry-btn";
      retryBtn.id = "btn-popover-retry-load";
      retryBtn.textContent = "Retry Load";
      retryBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        retryPreloadModel(errModel, retryBtn);
      });

      const errCode = String(preloadErr.error_code || "").trim().toLowerCase();
      const rawRecoveryActions = Array.isArray(preloadErr.recovery_actions)
        ? preloadErr.recovery_actions
        : [];
      const recoveryActions = errCode === "oom"
        ? rawRecoveryActions.filter(
            (act) =>
              act &&
              typeof act === "object" &&
              (act.id === "lower_context" ||
                act.id === "reduce_gpu_offload" ||
                act.id === "open_load_settings")
          )
        : [];

      advEl.appendChild(bodyEl);
      if (recoveryActions.length > 0) {
        advEl.className = "cmd-mem-advisory error has-recovery-actions";
        const actionsRow = document.createElement("div");
        actionsRow.className = "cmd-mem-advisory-actions";

        recoveryActions.forEach((act) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = act.id === "lower_context"
            ? "cmd-mem-recovery-btn is-primary"
            : "cmd-mem-recovery-btn";
          btn.setAttribute("data-recovery-action", String(act.id));
          if (act.id === "lower_context") {
            btn.id = "btn-popover-recovery-lower-ctx";
            btn.textContent = String(act.label || "Retry with Lower Context");
            btn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              applyPreloadRecoveryAction(errModel, act, btn);
            });
          } else if (act.id === "reduce_gpu_offload") {
            btn.id = "btn-popover-recovery-fewer-layers";
            btn.textContent = String(act.label || "Offload Fewer Layers");
            btn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              applyPreloadRecoveryAction(errModel, act, btn);
            });
          } else if (act.id === "open_load_settings") {
            btn.id = "btn-popover-recovery-load-settings";
            btn.textContent = String(act.label || "Open Load Settings");
            btn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              if (typeof closeCustomModelMenu === "function") {
                closeCustomModelMenu({ restoreFocus: false });
              }
              if (typeof openModelLoadSettingsDrawer === "function") {
                openModelLoadSettingsDrawer(errModel);
              }
            });
          }
          actionsRow.appendChild(btn);
        });

        actionsRow.appendChild(retryBtn);
        advEl.appendChild(actionsRow);
      } else {
        advEl.appendChild(retryBtn);
      }
    } else if (data.freed_mb && Number(data.freed_mb) > 0) {
      const actionsTxt = Array.isArray(data.actions) && data.actions.length ? ` · ${data.actions.join(" · ")}` : "";
      advEl.textContent = `Reclaimed ${data.freed_mb} MB RAM${actionsTxt}`;
      advEl.className = `cmd-mem-advisory${availMb < 1500 ? " warn" : ""}`;
    } else if (data.advisory) {
      advEl.textContent = data.advisory;
      advEl.className = "cmd-mem-advisory warn";
    } else if (availMb > 0 && availMb < 1500) {
      advEl.textContent = "Low free RAM detected. Click Optimize & Free Memory before loading large models.";
      advEl.className = "cmd-mem-advisory warn";
    } else {
      advEl.textContent = "";
      advEl.className = "cmd-mem-advisory hidden";
    }
  }
}

export function applyMemoryStatusPayload(data) {
  if (!data || !data.success) return null;
  const prevSig = getResidencySignature(_latestMemoryStatus);
  _latestMemoryStatus = data;
  if (typeof hwFitCache !== "undefined") {
    hwFitCache.memoryStatus = data;
  }

  if (data.loading_model) {
    (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(data.loading_model) : (globalThis._pendingPreloadModel = (data.loading_model)));
  } else if (Object.prototype.hasOwnProperty.call(data, "loading_model") && _pendingPreloadModel) {
    (typeof __set__pendingPreloadModel === "function" ? __set__pendingPreloadModel(null) : (globalThis._pendingPreloadModel = (null)));
  }

  const preloadErr = data.preload_error && typeof data.preload_error === "object" ? data.preload_error : null;
  if (preloadErr && preloadErr.timestamp && preloadErr.timestamp !== _lastShownPreloadErrorTs) {
    _lastShownPreloadErrorTs = preloadErr.timestamp;
    const errModel = preloadErr.model || activeModel || "local model";
    const errMsg = preloadErr.message || "Could not warm model into memory.";
    if (typeof showToast === "function") {
      showToast(`Preload failed for ${errModel}: ${errMsg}`, "error", "Model Load Failed");
    }
  }
  updateUnifiedHeaderTrigger();
  renderUnifiedMemoryPane(data);
  if (typeof renderRuntimeTelemetry === "function") {
    renderRuntimeTelemetry(data);
  }

  const ejectBtn = document.getElementById("btn-header-eject-model");
  const anyResident = hasAnyResidentLocalModel(data);
  if (ejectBtn) {
    const wasFocused = typeof document !== "undefined" && document.activeElement === ejectBtn;
    ejectBtn.classList.toggle("hidden", !anyResident);
    if (anyResident) {
      const loadedNames = getNormalizedLoadedModels(data).map((m) => m.name);
      if (data.llama_running) loadedNames.push("llama.cpp");
      ejectBtn.title = `Unload resident model(s): ${loadedNames.join(", ")}`;
    } else if (wasFocused && typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.recoverFocus({
        fallbacks: ["#custom-model-trigger", "#chat-input"],
        force: true,
      });
    }
  }

  const nextSig = getResidencySignature(data);
  if (
    prevSig !== nextSig &&
    typeof renderInstalledModels === "function" &&
    Array.isArray(availableModels) &&
    availableModels.length > 0
  ) {
    renderInstalledModels(availableModels);
  }
  // Coexistence hook: if a legacy or workbench #header-memory-pill is mounted, keep it in sync
  const legacyPill = document.getElementById("header-memory-pill");
  const legacyPillText = document.getElementById("header-memory-text");
  if (legacyPill || legacyPillText) {
    const availMb = Number(data.avail_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
    const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
    const vramGb = vramTotalMb > 0
      ? (vramUsedMb != null ? `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G` : `${_formatMemGb(vramTotalMb, 1)}G`)
      : "CPU";
    if (legacyPillText) legacyPillText.textContent = `RAM ${availGb}G · ${vramGb}`;
    if (legacyPill) legacyPill.classList.toggle("mem-low", availMb < 1500);
  }
  if (typeof window.__hugurOnMemoryStatus === "function") {
    try {
      window.__hugurOnMemoryStatus(data);
    } catch { /* ignore */ }
  }
  const footerStatus = document.querySelector("#cmd-hw-footer .cmd-hw-footer-status span:last-child");
  if (footerStatus && typeof formatLiveMemorySummary === "function") {
    footerStatus.textContent = formatLiveMemorySummary();
  }
  return data;
}

export function scheduleNextMemoryPoll() {
  if (_memOptTimer) {
    clearTimeout(_memOptTimer);
    (typeof __set__memOptTimer === "function" ? __set__memOptTimer(null) : (globalThis._memOptTimer = (null)));
  }
  const isActiveTransition = Boolean(
    _memEjectInFlight ||
    _pendingPreloadModel ||
    (_latestMemoryStatus && _latestMemoryStatus.loading_model) ||
    _memFastPollsRemaining > 0
  );
  if (!isActiveTransition) return;
  (typeof __set__memOptTimer === "function" ? __set__memOptTimer(setTimeout(async () => {
    if (_memFastPollsRemaining > 0) _memFastPollsRemaining -= 1;
    if (typeof isAppWindowHidden === "function" && isAppWindowHidden()) {
      scheduleNextMemoryPoll();
      return;
    }
    await refreshMemoryOptimizerPill(false);
    scheduleNextMemoryPoll();
  }, MEM_POLL_ACTIVE_MS)) : (globalThis._memOptTimer = (setTimeout(async () => {
    if (_memFastPollsRemaining > 0) _memFastPollsRemaining -= 1;
    if (typeof isAppWindowHidden === "function" && isAppWindowHidden()) {
      scheduleNextMemoryPoll();
      return;
    }
    await refreshMemoryOptimizerPill(false);
    scheduleNextMemoryPoll();
  }, MEM_POLL_ACTIVE_MS))));
}

export function triggerActiveMemoryPolling(immediate = false) {
  _memFastPollsRemaining = Math.max(_memFastPollsRemaining, 2);
  if (immediate) {
    refreshMemoryOptimizerPill(false).finally(() => scheduleNextMemoryPoll());
  } else {
    scheduleNextMemoryPoll();
  }
}

export function renderUnifiedMemoryUnavailable() {
  const ramValEl = document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = document.getElementById("popover-mem-ram-badge");
  const vramValEl = document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = document.getElementById("popover-mem-vram-badge");
  const memEl = document.getElementById("cmd-trigger-mem");
  if (ramValEl && ramValEl.textContent === "Checking RAM...") {
    ramValEl.textContent = "Unavailable (bridge offline)";
  }
  if (ramBadgeEl && ramBadgeEl.textContent === "--") {
    ramBadgeEl.textContent = "Offline";
    ramBadgeEl.className = "cmd-mem-badge warning";
  }
  if (vramValEl && vramValEl.textContent === "Checking VRAM...") {
    vramValEl.textContent = "Unavailable";
  }
  if (vramBadgeEl && vramBadgeEl.textContent === "--") {
    vramBadgeEl.textContent = "--";
    vramBadgeEl.className = "cmd-mem-badge";
  }
  if (memEl && !_latestMemoryStatus) {
    memEl.textContent = "RAM --";
  }
}

export async function pollHeaderMemoryStatus() {
  return refreshMemoryOptimizerPill(false);
}

export async function refreshModelFitMatrix(profileOverride = null) {
  try {
    let prof = profileOverride || _activeHwProfile || "auto_balanced";
    if (!profileOverride && !_hwProfileInitialized) {
      try {
        const dRes = await fetch(`${API_BASE}/api/hardware/deep_status`);
        const dJson = await dRes.json();
        if (dJson && dJson.profile) {
          prof = dJson.profile;
          _activeHwProfile = prof;
        }
      } catch { /* ignore */ }
      _hwProfileInitialized = true;
      syncHardwareProfileSelects(prof);
    }
    const res = await fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(prof)}`);
    const data = await res.json();
    if (!data || !data.success) return null;
    if (data.profile) {
      _activeHwProfile = data.profile;
      syncHardwareProfileSelects(data.profile);
    }
    applyFitMatrixRows(data.matrix || []);
    return data;
  } catch {
    return null;
  }
}

export async function refreshMemoryOptimizerPill(includeApps = false) {
  if (
    !includeApps
    && typeof _runtimeSseConnected !== "undefined"
    && _runtimeSseConnected
    && typeof _lastRuntimeSnapshot !== "undefined"
    && _lastRuntimeSnapshot
  ) {
    return _lastRuntimeSnapshot;
  }
  try {
    const res = await fetch(`${API_BASE}/api/system/memory_status${includeApps ? "?apps=1" : ""}`);
    const data = await res.json();
    const applied = applyMemoryStatusPayload(data);
    if (!applied && !_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return applied;
  } catch {
    if (!_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return null;
  }
}

export function renderResidentModelsList(data) {
  const listEl = document.getElementById("mem-pop-engines-list");
  const ejectAllBtn = document.getElementById("btn-eject-all-models");
  if (!data) return;

  let resident = Array.isArray(data.resident_models) ? data.resident_models : null;
  if (!resident) {
    resident = [];
    const olList = Array.isArray(data.ollama_loaded_models) ? data.ollama_loaded_models : [];
    for (const mName of olList) {
      resident.push({ name: String(mName), engine: "ollama", vram_mb: null, size_mb: null, status: "resident" });
    }
    if (data.llama_running) {
      resident.push({ name: "llama.cpp (Bonsai 2.5)", engine: "llama.cpp", vram_mb: null, size_mb: null, status: "running" });
    }
  }

  if (listEl) {
    const prevBtns = Array.from(listEl.querySelectorAll(".mem-pop-eject-btn"));
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    const hadFocusInList = Boolean(activeEl && listEl.contains(activeEl));
    const prevIdx = hadFocusInList ? prevBtns.indexOf(activeEl) : -1;

    listEl.textContent = "";
    for (const item of resident) {
      const eng = String(item.engine || "ollama").toLowerCase();
      const rawName = String(item.name || "").trim();
      if (!rawName) continue;

      const row = document.createElement("div");
      row.className = "mem-pop-engine-row";

      const info = document.createElement("div");
      info.className = "mem-pop-engine-info";

      const nameEl = document.createElement("div");
      nameEl.className = "mem-pop-engine-name";
      nameEl.textContent = eng === "ollama" ? `${rawName} (Ollama)` : rawName;
      nameEl.title = nameEl.textContent;

      const metaEl = document.createElement("div");
      metaEl.className = "mem-pop-engine-meta";
      if (eng === "ollama") {
        const mVram = Number(item.vram_mb || 0);
        const mSize = Number(item.size_mb || 0);
        if (mVram >= 1024) {
          metaEl.textContent = `${_formatMemGb(mVram, 1)} GB VRAM`;
        } else if (mVram > 0) {
          metaEl.textContent = `${Math.round(mVram)} MB VRAM`;
        } else if (mSize >= 1024) {
          metaEl.textContent = `${_formatMemGb(mSize, 1)} GB RAM`;
        } else if (mSize > 0) {
          metaEl.textContent = `${Math.round(mSize)} MB RAM`;
        } else {
          metaEl.textContent = "Resident";
        }
      } else {
        metaEl.textContent = item.status === "running" ? "Active sidecar" : "Idle";
      }

      info.appendChild(nameEl);
      info.appendChild(metaEl);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mem-pop-eject-btn";
      btn.textContent = eng === "llama.cpp" ? "Stop" : "Eject";
      btn.disabled = _memEjectInFlight;
      btn.setAttribute("data-eject-engine", eng);
      btn.setAttribute("data-eject-model", rawName);
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ejectResidentModel({ model: rawName, engine: eng, ejectAll: false, triggerBtn: btn });
      });

      row.appendChild(info);
      row.appendChild(btn);
      listEl.appendChild(row);
    }

    if (hadFocusInList && typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.recoverFocus({
        container: listEl,
        itemSelector: ".mem-pop-eject-btn:not([disabled])",
        previousIndex: prevIdx >= 0 ? prevIdx : 0,
        fallbacks: ["#btn-popover-optimize-mem", "#popover-hw-profile", "#custom-model-trigger"],
        force: true,
      });
    }
  }

  if (ejectAllBtn) {
    ejectAllBtn.disabled = _memEjectInFlight || resident.length === 0;
  }
}

export async function ejectResidentModel({ model = "", engine = "ollama", ejectAll = false, triggerBtn = null } = {}) {
  if (_memEjectInFlight) return;
  _memEjectInFlight = true;
  const ejectAllBtn = document.getElementById("btn-eject-all-models");
  const headerEjectBtn = document.getElementById("btn-header-eject-model");
  const listEl = document.getElementById("mem-pop-engines-list");
  const activeBefore = typeof document !== "undefined" ? document.activeElement : null;
  const triggerWasHeaderEject = Boolean(
    triggerBtn === headerEjectBtn || activeBefore === headerEjectBtn
  );
  const prevListBtns = listEl ? Array.from(listEl.querySelectorAll(".mem-pop-eject-btn")) : [];
  const triggerListIdx = triggerBtn ? prevListBtns.indexOf(triggerBtn) : (activeBefore ? prevListBtns.indexOf(activeBefore) : -1);
  const triggerHadFocus = Boolean(
    triggerBtn && (activeBefore === triggerBtn || (listEl && activeBefore && listEl.contains(activeBefore)))
  ) || Boolean(ejectAll && activeBefore === ejectAllBtn) || triggerWasHeaderEject;

  const triggerLabelEl = triggerBtn ? (triggerBtn.querySelector("span") || triggerBtn) : null;
  const prevLabel = triggerLabelEl ? triggerLabelEl.textContent : "";

  if (triggerBtn) {
    triggerBtn.disabled = true;
    if (triggerLabelEl) {
      triggerLabelEl.textContent = engine === "llama.cpp" ? "Stopping..." : "Ejecting...";
    }
  }
  if (ejectAllBtn) {
    ejectAllBtn.disabled = true;
    if (ejectAll) ejectAllBtn.textContent = "Ejecting...";
  }

  try {
    const res = await fetch(`${API_BASE}/api/models/eject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: ejectAll ? "" : model,
        engine: ejectAll ? "ollama" : engine,
        eject_all: Boolean(ejectAll),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.status && typeof data.status === "object") {
      applyMemoryStatusPayload({ success: true, ...data.status });
    } else {
      await refreshMemoryOptimizerPill(false);
    }
    const evictedModels = Array.isArray(data.evicted_models)
      ? data.evicted_models
      : (Array.isArray(data.evicted) ? data.evicted : []);
    const stoppedLlama = Boolean(data.stopped_llama);
    const evictedCount = typeof data.evicted_count === "number"
      ? data.evicted_count
      : (evictedModels.length + (stoppedLlama ? 1 : 0));
    const nothingEvicted = typeof data.nothing_evicted === "boolean"
      ? data.nothing_evicted
      : evictedCount === 0;

    if (nothingEvicted) {
      if (ejectAll) {
        showToast("No resident local models were loaded in memory.", "info", "Nothing to Eject");
      } else if (engine === "llama.cpp") {
        showToast("llama.cpp sidecar was not running.", "info", "Nothing to Stop");
      } else {
        showToast(`${model || "Model"} was not resident in memory.`, "info", "Not Loaded");
      }
    } else if (ejectAll) {
      showToast("Ejected all resident local models.", "success", "VRAM Cleared");
    } else if (engine === "llama.cpp") {
      showToast("Stopped llama.cpp sidecar.", "success", "Engine Stopped");
    } else {
      showToast(`Ejected ${evictedModels[0] || model} from memory.`, "success", "Model Ejected");
    }
  } catch (err) {
    showToast(`Failed to eject model: ${err.message}`, "error");
    await refreshMemoryOptimizerPill(false);
  } finally {
    _memEjectInFlight = false;
    if (triggerBtn && document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      if (triggerLabelEl) triggerLabelEl.textContent = prevLabel;
    }
    if (ejectAllBtn) {
      ejectAllBtn.textContent = "Eject All";
    }
    if (_latestMemoryStatus) {
      renderResidentModelsList(_latestMemoryStatus);
    }
    if (triggerHadFocus && typeof DisclosureOverlayController !== "undefined") {
      if (triggerWasHeaderEject && headerEjectBtn && headerEjectBtn.classList.contains("hidden")) {
        DisclosureOverlayController.recoverFocus({
          fallbacks: ["#custom-model-trigger", "#chat-input"],
          force: true,
        });
      } else {
        DisclosureOverlayController.recoverFocus({
          container: listEl,
          itemSelector: ".mem-pop-eject-btn:not([disabled])",
          previousIndex: triggerListIdx >= 0 ? triggerListIdx : 0,
          fallbacks: ["#btn-popover-optimize-mem", "#popover-hw-profile", "#custom-model-trigger", "#chat-input"],
        });
      }
    }
    triggerActiveMemoryPolling(false);
  }
}

export async function applyHardwareResourceProfile(nextProf) {
  if (!nextProf) return;
  try {
    const r = await fetch(`${API_BASE}/api/hardware/tune_profile`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: nextProf }),
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || "Profile update failed");
    _activeHwProfile = j.profile || nextProf;
    _hwProfileInitialized = true;
    syncHardwareProfileSelects(_activeHwProfile);
    await refreshModelFitMatrix(_activeHwProfile);
    if (typeof window.__refreshSettingsInlineMatrix === "function") {
      await window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    showToast(`KV & Context Profile set to ${_activeHwProfile}`, "success");
  } catch (err) {
    syncHardwareProfileSelects(_activeHwProfile);
    showToast(`Could not save profile: ${err.message}`, "error");
  }
}

export async function runSharedMemoryOptimization({
  triggerBtn = null,
  idleLabel = "Optimize Memory",
  busyLabel = "Optimizing RAM & VRAM...",
  refreshSettings = false,
} = {}) {
  const popBtn = document.getElementById("btn-popover-optimize-mem");
  const setBtn = document.getElementById("btn-settings-optimize-mem");
  if (popBtn) popBtn.disabled = true;
  if (setBtn) setBtn.disabled = true;
  if (triggerBtn) triggerBtn.textContent = busyLabel;

  try {
    const res = await fetch(`${API_BASE}/api/system/optimize_memory`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stop_all_engines: true }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || "Memory optimization failed");
    }
    _latestMemoryStatus = data;
    if (typeof hwFitCache !== "undefined") {
      hwFitCache.memoryStatus = data;
    }
    updateUnifiedHeaderTrigger();
    renderUnifiedMemoryPane(data);
    if (data.snapshot && typeof renderRuntimeTelemetry === "function") {
      renderRuntimeTelemetry(data.snapshot);
    }
    await Promise.allSettled([
      refreshMemoryOptimizerPill(true),
      refreshModelFitMatrix(_activeHwProfile),
      typeof refreshHardwareFitCache === "function" ? refreshHardwareFitCache({ force: true }) : Promise.resolve(),
    ]);
    if (refreshSettings && typeof loadDoctorTelemetry === "function") {
      await loadDoctorTelemetry({ fresh: true });
    } else if (typeof window.__refreshSettingsInlineMatrix === "function") {
      await window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    showToast(
      Number(data.freed_mb || 0) > 0
        ? `Freed ${data.freed_mb} MB RAM (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`
        : `Engines cleared & working sets trimmed (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`,
      "success",
      "Memory Optimized"
    );
    return data;
  } catch (err) {
    showToast(`Memory optimization error: ${err.message}`, "error");
    return null;
  } finally {
    if (popBtn) {
      popBtn.disabled = false;
      popBtn.textContent = "Optimize Memory";
    }
    if (setBtn) {
      setBtn.disabled = false;
      setBtn.textContent = "Optimize RAM / VRAM";
    }
    if (triggerBtn && triggerBtn !== popBtn && triggerBtn !== setBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = idleLabel;
    }
  }
}

export async function executeMemoryOptimization({ stopAllEngines = true } = {}) {
  const res = await fetch(`${API_BASE}/api/system/optimize_memory`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ stop_all_engines: stopAllEngines }),
  });
  const data = await res.json();
  if (!res.ok || !data || !data.success) {
    throw new Error((data && data.error) || "Memory optimization failed");
  }
  _latestMemoryStatus = data;
  if (typeof hwFitCache !== "undefined") {
    hwFitCache.memoryStatus = data;
  }
  if (typeof updateUnifiedHeaderTrigger === "function") {
    updateUnifiedHeaderTrigger();
  }
  if (typeof renderUnifiedMemoryPane === "function") {
    renderUnifiedMemoryPane(data);
  }
  await refreshMemoryOptimizerPill(false);
  await refreshHardwareFitCache({ force: true });
  showToast(
    data.freed_mb > 0
      ? `Freed ${data.freed_mb} MB RAM (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`
      : `Engines cleared & working sets trimmed (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`,
    "success",
    "Memory Optimized"
  );
  return data;
}

export function openMemoryOptimizerModal(options = {}) {
  const triggerBtn = options && options.triggerBtn ? options.triggerBtn : null;
  const idleLabel = (options && options.idleLabel) || (triggerBtn ? triggerBtn.textContent.trim() : "Optimize RAM / VRAM");
  const refreshSettings = Boolean(options && options.refreshSettings);
  return runSharedMemoryOptimization({
    triggerBtn,
    idleLabel,
    busyLabel: "Optimizing RAM & VRAM...",
    refreshSettings,
  });
}

export function closeMemoryOptimizerModal() {
  const legacyModal = document.getElementById("memory-optimizer-modal");
  if (legacyModal) {
    legacyModal.classList.add("hidden");
    legacyModal.setAttribute("aria-hidden", "true");
  }
  if (typeof closeCustomModelMenu === "function") {
    const menu = document.getElementById("custom-model-menu");
    if (menu && !menu.classList.contains("hidden")) {
      closeCustomModelMenu({ restoreFocus: false });
    }
  }
}

export function setupMemoryOptimizer() {
  const pill = document.getElementById("header-memory-pill");
  const btnModelsOpt = document.getElementById("btn-models-optimize-ram");
  const btnSettingsOpt = document.getElementById("btn-settings-optimize-mem");
  const btnClose = document.getElementById("btn-close-mem-opt");
  const btnCancel = document.getElementById("btn-cancel-mem-opt");
  const btnRun = document.getElementById("btn-run-mem-opt");
  const ejectBtn = document.getElementById("btn-header-eject-model");
  const popProfileSel = document.getElementById("popover-hw-profile");
  const popOptBtn = document.getElementById("btn-popover-optimize-mem");
  const btnEjectAll = document.getElementById("btn-eject-all-models");

  if (ejectBtn && !ejectBtn._boundEject) {
    ejectBtn._boundEject = true;
    ejectBtn.addEventListener("click", async () => {
      await ejectResidentModel({ ejectAll: true, triggerBtn: ejectBtn });
    });
  }

  if (pill && !pill._boundMemOpt) {
    pill._boundMemOpt = true;
    pill.addEventListener("click", () => {
      openMemoryOptimizerModal({ triggerBtn: pill });
    });
  }
  if (btnModelsOpt && !btnModelsOpt._boundMemOpt) {
    btnModelsOpt._boundMemOpt = true;
    btnModelsOpt.addEventListener("click", () => {
      openMemoryOptimizerModal({
        triggerBtn: btnModelsOpt,
        idleLabel: btnModelsOpt.textContent.trim() || "Optimize RAM / VRAM",
      });
    });
  }
  if (btnSettingsOpt && !btnSettingsOpt._boundMemOpt) {
    btnSettingsOpt._boundMemOpt = true;
    btnSettingsOpt.addEventListener("click", () => {
      openMemoryOptimizerModal({
        triggerBtn: btnSettingsOpt,
        idleLabel: "Optimize RAM / VRAM",
        refreshSettings: true,
      });
    });
  }
  if (btnClose && !btnClose._boundMemOpt) {
    btnClose._boundMemOpt = true;
    btnClose.addEventListener("click", () => {
      closeMemoryOptimizerModal();
    });
  }
  if (btnCancel && !btnCancel._boundMemOpt) {
    btnCancel._boundMemOpt = true;
    btnCancel.addEventListener("click", () => {
      closeMemoryOptimizerModal();
    });
  }
  if (btnRun && !btnRun._boundMemOpt) {
    btnRun._boundMemOpt = true;
    btnRun.addEventListener("click", async () => {
      btnRun.disabled = true;
      const origText = btnRun.textContent;
      btnRun.textContent = "Optimizing RAM & VRAM...";
      try {
        await executeMemoryOptimization({ stopAllEngines: true });
      } catch (err) {
        showToast(`Memory optimization error: ${err.message}`, "error");
      } finally {
        btnRun.disabled = false;
        btnRun.textContent = origText;
      }
    });
  }

  if (popProfileSel && !popProfileSel._boundHwProf) {
    popProfileSel._boundHwProf = true;
    popProfileSel.addEventListener("change", async (e) => {
      e.stopPropagation();
      await applyHardwareResourceProfile(popProfileSel.value, "popover");
    });
  }

  const btnVramToggle = document.getElementById("btn-vram-inspector-toggle");
  const btnVramGauge = document.getElementById("rt-vram-gauge-btn");
  const btnVramClose = document.getElementById("btn-vram-inspector-close");
  const btnRtEject = document.getElementById("btn-rt-eject");
  const btnEvictAll = document.getElementById("btn-vram-evict-all");
  const drawer = document.getElementById("vram-inspector-drawer");

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("vram-inspector-drawer", {
      panel: "#vram-inspector-drawer",
      triggers: ["#btn-vram-inspector-toggle", "#rt-vram-gauge-btn"],
      hiddenClass: "hidden",
      initialFocus: "#btn-vram-inspector-close",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        try {
          localStorage.setItem("hugur_vram_drawer_open", "0");
        } catch { /* ignore */ }
      },
    });
  }

  const toggleDrawer = (e) => {
    if (!drawer || typeof setVramInspectorDrawerOpen !== "function") return;
    setVramInspectorDrawerOpen(drawer.classList.contains("hidden"), {
      trigger: e && e.currentTarget ? e.currentTarget : undefined,
    });
  };

  if (btnVramToggle) btnVramToggle.addEventListener("click", toggleDrawer);
  if (btnVramGauge) btnVramGauge.addEventListener("click", toggleDrawer);
  if (btnVramClose) {
    btnVramClose.addEventListener("click", () => {
      if (typeof setVramInspectorDrawerOpen === "function") {
        setVramInspectorDrawerOpen(false, { restoreFocus: true });
      }
    });
  }

  if (btnRtEject) {
    btnRtEject.addEventListener("click", () => {
      const snap = (typeof _lastRuntimeSnapshot !== "undefined" && _lastRuntimeSnapshot) ? _lastRuntimeSnapshot : {};
      const eng = snap.active_engine || "all";
      const model = eng === "ollama" ? (snap.active_model || "") : "";
      if (typeof ejectLocalEngine === "function") {
        ejectLocalEngine(eng, model, btnRtEject);
      }
    });
  }

  if (btnEvictAll) {
    btnEvictAll.addEventListener("click", () => {
      if (typeof ejectLocalEngine === "function") {
        ejectLocalEngine("all", "", btnEvictAll);
      }
    });
  }

  try {
    if (
      typeof localStorage !== "undefined"
      && localStorage.getItem("hugur_vram_drawer_open") === "1"
      && typeof setVramInspectorDrawerOpen === "function"
    ) {
      setVramInspectorDrawerOpen(true, { focus: false });
    }
  } catch { /* ignore */ }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("beforeunload", () => {
      if (typeof disconnectRuntimeTelemetryStream === "function") {
        disconnectRuntimeTelemetryStream({ paused: true });
      } else {
        if (typeof _runtimeSseController !== "undefined" && _runtimeSseController) {
          try { _runtimeSseController.abort(); } catch { /* ignore */ }
        }
        if (typeof stopRuntimePollingFallback === "function") {
          stopRuntimePollingFallback();
        }
      }
    });
  }

  if (typeof bindRuntimeTelemetryVisibility === "function") {
    bindRuntimeTelemetryVisibility();
  }

  if (
    typeof connectRuntimeTelemetryStream === "function"
    && !(typeof _isRuntimeWindowHidden === "function" && _isRuntimeWindowHidden())
  ) {
    connectRuntimeTelemetryStream();
  }

  if (btnEjectAll && !btnEjectAll._boundEjectAll) {
    btnEjectAll._boundEjectAll = true;
    btnEjectAll.addEventListener("click", (ev) => {
      ev.stopPropagation();
      ejectResidentModel({ ejectAll: true });
    });
  }
  if (popOptBtn && !popOptBtn._boundOpt) {
    popOptBtn._boundOpt = true;
    popOptBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await runSharedMemoryOptimization({
        triggerBtn: popOptBtn,
        idleLabel: "Optimize Memory",
        busyLabel: "Optimizing RAM & VRAM...",
        refreshSettings: false,
      });
    });
  }

  // Initial memory status is fetched once during DOMContentLoaded startupTasks and polled via _memoryFallbackPoller
  refreshModelFitMatrix();
}

// Cross-module state setters
export function __set__activeHwProfile(next) {
  _activeHwProfile = next;
  return _activeHwProfile;
}
export function __set__hwProfileInitialized(next) {
  _hwProfileInitialized = next;
  return _hwProfileInitialized;
}
export function __set__latestFitMatrixByModel(next) {
  _latestFitMatrixByModel = next;
  return _latestFitMatrixByModel;
}
export function __set__latestMemoryStatus(next) {
  _latestMemoryStatus = next;
  return _latestMemoryStatus;
}
