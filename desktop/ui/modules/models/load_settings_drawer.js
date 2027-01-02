// HUGUR Studio ES Module: models/load_settings_drawer.js
import { fetchBridgeJson } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { onDomReady } from "../compat/globals.js";

import { RightDrawerCoordinator } from "../ui/drawers.js";
const _modelsLoadSettingsDrawerHooks = {};
export function registerLoadSettingsDrawerHooks(hooks = {}) {
  Object.assign(_modelsLoadSettingsDrawerHooks, hooks);
}
export function assertLoadSettingsDrawerHooksRegistered() {
  const missing = ["formatLoadSettingsFitMode", "get_DisclosureOverlayController", "get__hubState", "get__modalA11yController", "get_activeModel", "get_availableModels", "loadInstalledModels", "refreshHardwareFitCache"].filter((k) => typeof _modelsLoadSettingsDrawerHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[models/load_settings_drawer] Missing required hooks: ${missing.join(", ")}`);
  }
}



// ============================================================================
// Per-Model Load Settings Slide-Over Drawer (Live VRAM Fit & Runtime Wiring)
// ============================================================================
export const _modelLoadDrawerState = {
  initialized: false,
  modelName: "",
  nativeCtx: 32768,
  totalLayers: 32,
  hasCustomOverride: false,
  compatibleDraftModels: [],
  status: "idle",
  loadSeq: 0,
  previewTimer: null,
  previewSeq: 0,
  lastTriggerEl: null,
  savedPayload: "",
};

export function _syncLoadSettingsDirtyState() {
  const drawer = document.getElementById("model-load-settings-drawer");
  const saveBtn = document.getElementById("btn-load-settings-save");
  if (!drawer || !saveBtn) return;
  const dirty = _modelLoadDrawerState.status === "ready" &&
    JSON.stringify(_collectLoadSettingsPayload()) !== _modelLoadDrawerState.savedPayload;
  drawer.setAttribute("data-dirty", dirty ? "true" : "false");
  saveBtn.textContent = dirty ? "Save Changes" : "Save";
}

export function _isLocalGgufModelEntry(m) {
  if (!m || typeof m !== "object") return false;
  const rt = String(m.runtime || m.preferred_runtime || "").toLowerCase();
  const name = String(m.name || "").toLowerCase();
  const pathStr = String(m.path || "").toLowerCase();
  return rt.includes("llama.cpp") || name.endsWith(".gguf") || pathStr.endsWith(".gguf");
}

export function _findActiveLocalGgufModel() {
  const models = Array.isArray((typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_availableModels === "function" ? _modelsLoadSettingsDrawerHooks.get_availableModels() : globalThis.availableModels)) ? (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_availableModels === "function" ? _modelsLoadSettingsDrawerHooks.get_availableModels() : globalThis.availableModels) : [];
  const activeInstalled = models.find((m) => m && m.is_active && _isLocalGgufModelEntry(m));
  if (activeInstalled) return activeInstalled.name;
  const indexed = (typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__hubState === "function" ? _modelsLoadSettingsDrawerHooks.get__hubState() : globalThis._hubState) !== "undefined" && Array.isArray((typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__hubState === "function" ? _modelsLoadSettingsDrawerHooks.get__hubState() : globalThis._hubState).indexedModels))
    ? (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__hubState === "function" ? _modelsLoadSettingsDrawerHooks.get__hubState() : globalThis._hubState).indexedModels
    : [];
  const curName = (typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_activeModel === "function" ? _modelsLoadSettingsDrawerHooks.get_activeModel() : globalThis.activeModel) === "string" && (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_activeModel === "function" ? _modelsLoadSettingsDrawerHooks.get_activeModel() : globalThis.activeModel)) ? (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_activeModel === "function" ? _modelsLoadSettingsDrawerHooks.get_activeModel() : globalThis.activeModel).toLowerCase() : "";
  if (curName) {
    const matchInst = models.find((m) => _isLocalGgufModelEntry(m) && String(m.name || "").toLowerCase() === curName);
    if (matchInst) return matchInst.name;
    const matchIdx = indexed.find((m) => String(m.name || "").toLowerCase() === curName);
    if (matchIdx) return matchIdx.name;
  }
  const firstInstGguf = models.find((m) => _isLocalGgufModelEntry(m));
  if (firstInstGguf) return firstInstGguf.name;
  if (indexed.length > 0 && indexed[0] && indexed[0].name) return indexed[0].name;
  return "";
}

export function _getLoadSettingsSwitchState(id) {
  const el = document.getElementById(id);
  return el ? el.getAttribute("aria-checked") === "true" : true;
}

export function _setLoadSettingsSwitchState(id, checked) {
  const el = document.getElementById(id);
  if (el) el.setAttribute("aria-checked", checked ? "true" : "false");
}

export function _readLoadSettingsIdleTtlMinutes() {
  const sel = document.getElementById("load-settings-idle-ttl");
  const customInput = document.getElementById("load-settings-idle-ttl-custom");
  if (!sel) return 5;
  if (sel.value === "custom") {
    const parsed = parseInt((customInput && customInput.value) || "45", 10);
    return Number.isFinite(parsed) && parsed >= 1 ? Math.min(10080, parsed) : 45;
  }
  const parsed = parseInt(sel.value, 10);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : 5;
}

export function _applyLoadSettingsIdleTtlMinutes(mins) {
  const sel = document.getElementById("load-settings-idle-ttl");
  const customInput = document.getElementById("load-settings-idle-ttl-custom");
  if (!sel) return;
  const presets = ["5", "15", "30", "60", "0"];
  const strVal = String(Math.max(0, parseInt(mins, 10) || 0));
  if (presets.includes(strVal)) {
    sel.value = strVal;
    if (customInput) customInput.classList.add("hidden");
  } else {
    sel.value = "custom";
    if (customInput) {
      customInput.value = strVal;
      customInput.classList.remove("hidden");
    }
  }
}

export function _readLoadSettingsDraftConfig() {
  const draftSel = document.getElementById("load-settings-draft-model");
  const draftMaxEl = document.getElementById("load-settings-draft-max-tokens");
  const draftPMinEl = document.getElementById("load-settings-draft-p-min");
  const draftModel = draftSel ? String(draftSel.value || "").trim() : "";
  const rawMax = parseInt((draftMaxEl && draftMaxEl.value) || "16", 10);
  const draftMaxTokens = Math.max(1, Math.min(64, Number.isFinite(rawMax) ? rawMax : 16));
  const rawPMin = parseFloat((draftPMinEl && draftPMinEl.value) || "0.25");
  const draftPMin = Number.isFinite(rawPMin) ? Math.max(0, Math.min(1, rawPMin)) : 0.25;
  return {
    draft_model: draftModel || null,
    draft_max_tokens: draftMaxTokens,
    draft_p_min: Math.round(draftPMin * 10000) / 10000,
  };
}

export function _syncLoadSettingsDraftUi() {
  const draftSel = document.getElementById("load-settings-draft-model");
  const statusEl = document.getElementById("load-settings-draft-status");
  const statusTextEl = document.getElementById("load-settings-draft-status-text");
  const advEl = document.getElementById("load-settings-draft-advanced");
  const selected = draftSel ? String(draftSel.value || "").trim() : "";

  if (!selected) {
    if (statusEl) statusEl.classList.add("hidden");
    if (advEl) {
      advEl.classList.add("hidden");
      advEl.open = false;
    }
    return;
  }

  const candidates = Array.isArray(_modelLoadDrawerState.compatibleDraftModels)
    ? _modelLoadDrawerState.compatibleDraftModels
    : [];
  const match = candidates.find((c) => c && String(c.name || "") === selected);
  const label = (match && match.compatibility_label) || "Shared vocabulary";
  if (statusTextEl) {
    statusTextEl.textContent = `Tokenizer verified · ${label}`;
  }
  if (statusEl) statusEl.classList.remove("hidden");
  if (advEl) advEl.classList.remove("hidden");
}

export function _collectLoadSettingsPayload() {
  const ctxInput = document.getElementById("load-settings-ctx-input");
  const nglSlider = document.getElementById("load-settings-ngl-slider");
  const kvK = document.getElementById("load-settings-kv-k");
  const kvV = document.getElementById("load-settings-kv-v");
  const rawCtx = parseInt((ctxInput && ctxInput.value) || "8192", 10);
  const ctxSize = Math.max(512, Math.min(_modelLoadDrawerState.nativeCtx || 131072, Number.isFinite(rawCtx) ? rawCtx : 8192));
  const rawNgl = parseInt((nglSlider && nglSlider.value) || "0", 10);
  const nGpuLayers = Math.max(0, Math.min(_modelLoadDrawerState.totalLayers || 32, Number.isFinite(rawNgl) ? rawNgl : 0));
  const draftCfg = _readLoadSettingsDraftConfig();
  const payload = {
    ctx_size: ctxSize,
    n_gpu_layers: nGpuLayers,
    kv_cache_k: (kvK && kvK.value) || "q8_0",
    kv_cache_v: (kvV && kvV.value) || "q8_0",
    flash_attention: _getLoadSettingsSwitchState("load-settings-flash-attn"),
    offload_kv_cache_to_gpu: _getLoadSettingsSwitchState("load-settings-kv-offload"),
    idle_ttl_minutes: _readLoadSettingsIdleTtlMinutes(),
    auto_evict: _getLoadSettingsSwitchState("load-settings-auto-evict"),
    draft_model: draftCfg.draft_model,
  };
  if (draftCfg.draft_model) {
    payload.draft_max_tokens = draftCfg.draft_max_tokens;
    payload.draft_p_min = draftCfg.draft_p_min;
  }
  return payload;
}

export function _setLoadSettingsReloadNotice(message) {
  const noticeEl = document.getElementById("load-settings-reload-notice");
  const textEl = document.getElementById("load-settings-reload-notice-text");
  if (!noticeEl) return;
  const clean = String(message || "").trim();
  if (!clean) {
    noticeEl.classList.add("hidden");
    if (textEl) textEl.textContent = "";
    return;
  }
  if (textEl) textEl.textContent = clean;
  noticeEl.classList.remove("hidden");
}

export function _setLoadSettingsControlsDisabled(disabled) {
  const controlIds = [
    "load-settings-ctx-slider",
    "load-settings-ctx-input",
    "load-settings-ngl-slider",
    "load-settings-kv-k",
    "load-settings-kv-v",
    "load-settings-draft-model",
    "load-settings-draft-max-tokens",
    "load-settings-draft-p-min",
    "load-settings-flash-attn",
    "load-settings-kv-offload",
    "load-settings-idle-ttl",
    "load-settings-idle-ttl-custom",
    "load-settings-auto-evict",
    "btn-load-settings-reset",
    "btn-load-settings-save",
    "btn-load-settings-save-load",
  ];
  controlIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.disabled = Boolean(disabled);
  });
}

export function _resetLoadSettingsDrawerInputs() {
  _modelLoadDrawerState.savedPayload = "";
  _modelLoadDrawerState.nativeCtx = 32768;
  _modelLoadDrawerState.totalLayers = 32;
  _modelLoadDrawerState.hasCustomOverride = false;
  _modelLoadDrawerState.compatibleDraftModels = [];

  const badgeEl = document.getElementById("load-settings-mode-badge");
  if (badgeEl) {
    badgeEl.textContent = "Loading...";
    badgeEl.classList.remove("is-custom");
  }

  const nativeCtxEl = document.getElementById("load-settings-native-ctx");
  if (nativeCtxEl) nativeCtxEl.textContent = "Native max: --";

  const ctxSlider = document.getElementById("load-settings-ctx-slider");
  const ctxInput = document.getElementById("load-settings-ctx-input");
  if (ctxSlider) {
    ctxSlider.max = "32768";
    ctxSlider.value = "8192";
  }
  if (ctxInput) {
    ctxInput.max = "32768";
    ctxInput.value = "8192";
  }

  const nglSlider = document.getElementById("load-settings-ngl-slider");
  const nglReadout = document.getElementById("load-settings-ngl-readout");
  if (nglSlider) {
    nglSlider.max = "32";
    nglSlider.value = "0";
  }
  if (nglReadout) nglReadout.textContent = "-- / -- layers";

  const kvK = document.getElementById("load-settings-kv-k");
  const kvV = document.getElementById("load-settings-kv-v");
  if (kvK) kvK.value = "q8_0";
  if (kvV) kvV.value = "q8_0";

  const draftSel = document.getElementById("load-settings-draft-model");
  if (draftSel) {
    draftSel.textContent = "";
    const noneOpt = document.createElement("option");
    noneOpt.value = "";
    noneOpt.textContent = "None (Off)";
    draftSel.appendChild(noneOpt);
    draftSel.value = "";
  }
  const draftMaxEl = document.getElementById("load-settings-draft-max-tokens");
  if (draftMaxEl) draftMaxEl.value = "16";
  const draftPMinEl = document.getElementById("load-settings-draft-p-min");
  if (draftPMinEl) draftPMinEl.value = "0.25";
  _syncLoadSettingsDraftUi();

  _setLoadSettingsSwitchState("load-settings-flash-attn", true);
  _setLoadSettingsSwitchState("load-settings-kv-offload", true);
  _setLoadSettingsSwitchState("load-settings-auto-evict", true);

  const ttlSel = document.getElementById("load-settings-idle-ttl");
  const ttlCustom = document.getElementById("load-settings-idle-ttl-custom");
  if (ttlSel) ttlSel.value = "15";
  if (ttlCustom) ttlCustom.classList.add("hidden");

  const fitCard = document.getElementById("load-settings-vram-fit-bar");
  if (fitCard) fitCard.classList.remove("is-unavailable");
  const vramTextEl = document.getElementById("load-settings-fit-vram-text");
  if (vramTextEl) vramTextEl.textContent = "Memory estimate";
  const modeTextEl = document.getElementById("load-settings-fit-mode-text");
  if (modeTextEl) {
    modeTextEl.textContent = "Checking memory fit...";
    modeTextEl.className = "model-load-fit-status fit-neutral";
  }
  const fillEl = document.getElementById("load-settings-fit-fill");
  if (fillEl) {
    fillEl.style.width = "0%";
    fillEl.className = "model-load-fit-fill fit-ok";
  }
  const draftFillEl = document.getElementById("load-settings-fit-fill-draft");
  if (draftFillEl) {
    draftFillEl.style.width = "0%";
    draftFillEl.className = "model-load-fit-fill-draft fit-ok";
  }
  const progressEl = document.getElementById("load-settings-fit-progress");
  if (progressEl) progressEl.setAttribute("aria-valuenow", "0");
  const subtextEl = document.getElementById("load-settings-fit-subtext");
  if (subtextEl) subtextEl.textContent = "KV Cache: -- · RAM: --";
  const previewErrRow = document.getElementById("load-settings-preview-error-row");
  if (previewErrRow) previewErrRow.classList.add("hidden");

  _setLoadSettingsReloadNotice("");
}

export function _setLoadSettingsDrawerState(state, errorMessage = "") {
  _modelLoadDrawerState.status = state;
  const drawer = document.getElementById("model-load-settings-drawer");
  const bodyEl = document.getElementById("load-settings-drawer-body");
  const errBanner = document.getElementById("load-settings-error-banner");
  const errText = document.getElementById("load-settings-error-text");
  const badgeEl = document.getElementById("load-settings-mode-badge");
  const vramTextEl = document.getElementById("load-settings-fit-vram-text");
  const modeTextEl = document.getElementById("load-settings-fit-mode-text");

  if (drawer) drawer.setAttribute("data-load-state", state);
  if (bodyEl) {
    bodyEl.classList.toggle("is-loading", state === "loading");
    bodyEl.classList.toggle("is-error", state === "error");
    bodyEl.setAttribute("aria-busy", state === "loading" ? "true" : "false");
  }

  if (state === "ready") {
    _setLoadSettingsControlsDisabled(false);
    _syncLoadSettingsDirtyState();
    if (errBanner) errBanner.classList.add("hidden");
  } else if (state === "error") {
    _setLoadSettingsControlsDisabled(true);
    if (badgeEl) {
      badgeEl.textContent = "Unavailable";
      badgeEl.classList.remove("is-custom");
    }
    if (vramTextEl) vramTextEl.textContent = "Memory estimate unavailable";
    if (modeTextEl) {
      modeTextEl.textContent = "Load failed";
      modeTextEl.className = "model-load-fit-status fit-danger";
    }
    if (errText) {
      errText.textContent = errorMessage || "Unable to load model settings.";
    }
    if (errBanner) errBanner.classList.remove("hidden");
  } else {
    _setLoadSettingsControlsDisabled(true);
    if (errBanner) errBanner.classList.add("hidden");
  }
}

export function _renderLoadSettingsPreviewUnavailable(reasonText = "") {
  const fitCard = document.getElementById("load-settings-vram-fit-bar");
  const vramTextEl = document.getElementById("load-settings-fit-vram-text");
  const modeTextEl = document.getElementById("load-settings-fit-mode-text");
  const fillEl = document.getElementById("load-settings-fit-fill");
  const progressEl = document.getElementById("load-settings-fit-progress");
  const subtextEl = document.getElementById("load-settings-fit-subtext");
  const previewErrRow = document.getElementById("load-settings-preview-error-row");
  const previewErrText = document.getElementById("load-settings-preview-error-text");

  if (fitCard) fitCard.classList.add("is-unavailable");
  if (vramTextEl) vramTextEl.textContent = "Memory preview unavailable";
  if (modeTextEl) {
    modeTextEl.textContent = "Estimate stale";
    modeTextEl.className = "model-load-fit-status fit-warn";
  }
  if (fillEl) {
    fillEl.style.width = "0%";
    fillEl.className = "model-load-fit-fill fit-warn";
  }
  const draftFillEl = document.getElementById("load-settings-fit-fill-draft");
  if (draftFillEl) {
    draftFillEl.style.width = "0%";
    draftFillEl.className = "model-load-fit-fill-draft fit-warn";
  }
  if (progressEl) progressEl.setAttribute("aria-valuenow", "0");
  if (subtextEl) subtextEl.textContent = "KV Cache: unavailable · Host RAM: unavailable";
  if (previewErrText) {
    previewErrText.textContent = reasonText
      ? `Preview failed: ${reasonText}. You can retry or still save.`
      : "Could not refresh memory estimate. You can retry or still save.";
  }
  if (previewErrRow) previewErrRow.classList.remove("hidden");
}

export function _renderLoadSettingsFitBar(fit) {
  const fitCard = document.getElementById("load-settings-vram-fit-bar");
  const vramTextEl = document.getElementById("load-settings-fit-vram-text");
  const modeTextEl = document.getElementById("load-settings-fit-mode-text");
  const fillEl = document.getElementById("load-settings-fit-fill");
  const draftFillEl = document.getElementById("load-settings-fit-fill-draft");
  const progressEl = document.getElementById("load-settings-fit-progress");
  const subtextEl = document.getElementById("load-settings-fit-subtext");
  const previewErrRow = document.getElementById("load-settings-preview-error-row");
  if (!fit || typeof fit !== "object") return;

  if (fitCard) fitCard.classList.remove("is-unavailable");
  if (previewErrRow) previewErrRow.classList.add("hidden");

  const fitMode = String(fit.fit_mode || "CPU_RAM_ONLY").toUpperCase();
  const vramTotalMb = Number(fit.vram_total_mb || fit.vram_free_mb || 0);
  const vramTotalGb = vramTotalMb > 0 ? vramTotalMb / 1024 : 0;
  const vramUsedGb = Number(
    fit.vram_used_est_gb != null
      ? fit.vram_used_est_gb
      : (Number(fit.gpu_weights_gb || 0) + (fit.kv_on_gpu ? Number(fit.kv_cache_gb || 0) : 0))
  );
  const hasDraft = Boolean(fit.draft_model);
  const draftVramGb = hasDraft ? Math.max(0, Number(fit.draft_vram_est_gb || 0)) : 0;
  const mainVramGb = hasDraft
    ? Math.max(0, Number(fit.main_vram_est_gb != null ? fit.main_vram_est_gb : (vramUsedGb - draftVramGb)))
    : vramUsedGb;
  const ramUsedGb = Number(fit.ram_weights_gb || 0);
  const effRamGb = Number(fit.effective_ram_mb || 0) / 1024;
  const kvGb = Number(fit.kv_cache_gb || 0);
  const spillRisk = Boolean(fit.vram_spillover_risk || fit.wddm_spillover_risk);

  let pct = 0;
  let mainPct = 0;
  let draftPct = 0;
  if (vramTotalGb > 0) {
    pct = Math.max(0, Math.min(100, Math.round((vramUsedGb / vramTotalGb) * 100)));
    if (hasDraft && draftVramGb > 0) {
      mainPct = Math.max(0, Math.min(100, Math.round((mainVramGb / vramTotalGb) * 100)));
      draftPct = Math.max(1, Math.min(100 - mainPct, pct - mainPct));
    } else {
      mainPct = pct;
      draftPct = 0;
    }
  } else if (effRamGb > 0) {
    pct = Math.max(0, Math.min(100, Math.round((ramUsedGb / effRamGb) * 100)));
    mainPct = pct;
    draftPct = 0;
  }

  const formatted = (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.formatLoadSettingsFitMode === "function" ? _modelsLoadSettingsDrawerHooks.formatLoadSettingsFitMode : globalThis.formatLoadSettingsFitMode)(fitMode, spillRisk);
  const statusClass = formatted.statusClass;
  const statusLabel = formatted.label;

  if (vramTextEl) {
    vramTextEl.textContent = vramTotalGb > 0
      ? `${vramUsedGb.toFixed(1)} / ${vramTotalGb.toFixed(1)} GB VRAM`
      : `${ramUsedGb.toFixed(1)} / ${effRamGb.toFixed(1)} GB RAM`;
  }
  if (modeTextEl) {
    modeTextEl.textContent = statusLabel;
    modeTextEl.className = `model-load-fit-status ${statusClass}`;
  }
  if (fillEl) {
    fillEl.style.width = `${mainPct}%`;
    fillEl.className = `model-load-fit-fill ${statusClass}`;
  }
  if (draftFillEl) {
    draftFillEl.style.width = `${draftPct}%`;
    draftFillEl.className = `model-load-fit-fill-draft ${statusClass}`;
  }
  if (progressEl) {
    progressEl.setAttribute("aria-valuenow", String(pct));
  }
  if (subtextEl) {
    const kvLoc = fit.kv_on_gpu ? "GPU" : "RAM";
    if (hasDraft) {
      const draftTotalGb = draftVramGb > 0 ? draftVramGb : Number(fit.draft_ram_est_gb || fit.draft_weights_gb || 0);
      subtextEl.textContent = `Main: ${mainVramGb.toFixed(1)} GB · Draft: ${draftTotalGb.toFixed(1)} GB · KV Cache: ${kvGb.toFixed(2)} GB (${fit.kv_dtype || "q8_0"}, ${kvLoc})`;
    } else {
      subtextEl.textContent = `KV Cache: ${kvGb.toFixed(2)} GB (${fit.kv_dtype || "q8_0"}, ${kvLoc}) · Host RAM: ${ramUsedGb.toFixed(1)} / ${effRamGb.toFixed(1)} GB Free`;
    }
  }
}

export function _applyLoadConfigResponseToDrawer(data) {
  if (!data || !data.effective) return;
  const eff = data.effective;
  _modelLoadDrawerState.nativeCtx = Math.max(512, Number(eff.native_ctx || 32768));
  _modelLoadDrawerState.totalLayers = Math.max(1, Number(eff.total_layers || 32));
  _modelLoadDrawerState.hasCustomOverride = Boolean(data.has_custom_override);

  const badgeEl = document.getElementById("load-settings-mode-badge");
  if (badgeEl) {
    badgeEl.textContent = data.has_custom_override ? "Custom Override" : "Auto Profile";
    badgeEl.classList.toggle("is-custom", Boolean(data.has_custom_override));
  }

  const nativeCtxEl = document.getElementById("load-settings-native-ctx");
  if (nativeCtxEl) nativeCtxEl.textContent = `Native max: ${_modelLoadDrawerState.nativeCtx}`;

  const ctxSlider = document.getElementById("load-settings-ctx-slider");
  const ctxInput = document.getElementById("load-settings-ctx-input");
  if (ctxSlider) {
    ctxSlider.max = String(_modelLoadDrawerState.nativeCtx);
    ctxSlider.value = String(eff.ctx_size);
  }
  if (ctxInput) {
    ctxInput.max = String(_modelLoadDrawerState.nativeCtx);
    ctxInput.value = String(eff.ctx_size);
  }

  const nglSlider = document.getElementById("load-settings-ngl-slider");
  const nglReadout = document.getElementById("load-settings-ngl-readout");
  if (nglSlider) {
    nglSlider.max = String(_modelLoadDrawerState.totalLayers);
    nglSlider.value = String(eff.n_gpu_layers);
  }
  if (nglReadout) {
    nglReadout.textContent = `${eff.n_gpu_layers} / ${_modelLoadDrawerState.totalLayers} layers`;
  }

  const kvK = document.getElementById("load-settings-kv-k");
  const kvV = document.getElementById("load-settings-kv-v");
  if (kvK) kvK.value = eff.kv_cache_k || "q8_0";
  if (kvV) kvV.value = eff.kv_cache_v || "q8_0";

  const compatibleDrafts = Array.isArray(data.compatible_draft_models)
    ? data.compatible_draft_models
    : [];
  _modelLoadDrawerState.compatibleDraftModels = compatibleDrafts;
  const draftSel = document.getElementById("load-settings-draft-model");
  if (draftSel) {
    draftSel.textContent = "";
    const noneOpt = document.createElement("option");
    noneOpt.value = "";
    noneOpt.textContent = "None (Off)";
    draftSel.appendChild(noneOpt);
    compatibleDrafts.forEach((cand) => {
      if (!cand || !cand.name) return;
      const opt = document.createElement("option");
      opt.value = String(cand.name);
      const sz = Number(cand.size_gb || 0);
      opt.textContent = sz > 0 ? `${cand.name} (${sz.toFixed(2)} GB)` : String(cand.name);
      draftSel.appendChild(opt);
    });
    const effDraft = eff.draft_model ? String(eff.draft_model) : "";
    if (effDraft && !compatibleDrafts.some((c) => c && String(c.name) === effDraft)) {
      const savedOpt = document.createElement("option");
      savedOpt.value = effDraft;
      savedOpt.textContent = effDraft;
      draftSel.appendChild(savedOpt);
    }
    draftSel.value = effDraft;
  }
  const draftMaxEl = document.getElementById("load-settings-draft-max-tokens");
  if (draftMaxEl) {
    draftMaxEl.value = String(eff.draft_max_tokens != null ? eff.draft_max_tokens : 16);
  }
  const draftPMinEl = document.getElementById("load-settings-draft-p-min");
  if (draftPMinEl) {
    draftPMinEl.value = String(eff.draft_p_min != null ? eff.draft_p_min : 0.25);
  }
  _syncLoadSettingsDraftUi();
  const advEl = document.getElementById("load-settings-draft-advanced");
  if (advEl && eff.draft_model) {
    const customTuning = (eff.draft_max_tokens != null && Number(eff.draft_max_tokens) !== 16) ||
      (eff.draft_p_min != null && Math.abs(Number(eff.draft_p_min) - 0.25) > 0.0001);
    if (customTuning) advEl.open = true;
  }

  _setLoadSettingsSwitchState("load-settings-flash-attn", eff.flash_attention !== false);
  _setLoadSettingsSwitchState("load-settings-kv-offload", eff.offload_kv_cache_to_gpu !== false);
  _setLoadSettingsSwitchState("load-settings-auto-evict", eff.auto_evict !== false);
  _applyLoadSettingsIdleTtlMinutes(eff.idle_ttl_minutes);

  if (data.fit) _renderLoadSettingsFitBar(data.fit);
  _modelLoadDrawerState.savedPayload = JSON.stringify(_collectLoadSettingsPayload());
  _syncLoadSettingsDirtyState();
}

export function _scheduleLoadSettingsFitPreview(immediate = false) {
  if (!_modelLoadDrawerState.modelName || _modelLoadDrawerState.status !== "ready") return;
  if (_modelLoadDrawerState.previewTimer) {
    clearTimeout(_modelLoadDrawerState.previewTimer);
    _modelLoadDrawerState.previewTimer = null;
  }
  const runPreview = async () => {
    _modelLoadDrawerState.previewTimer = null;
    if (!_modelLoadDrawerState.modelName || _modelLoadDrawerState.status !== "ready") return;
    const seq = ++_modelLoadDrawerState.previewSeq;
    const targetModel = _modelLoadDrawerState.modelName;
    const payload = _collectLoadSettingsPayload();
    const qs = new URLSearchParams({
      model: targetModel,
      ctx_size: String(payload.ctx_size),
      n_gpu_layers: String(payload.n_gpu_layers),
      kv_cache_k: payload.kv_cache_k,
      kv_cache_v: payload.kv_cache_v,
      flash_attention: payload.flash_attention ? "1" : "0",
      offload_kv_cache_to_gpu: payload.offload_kv_cache_to_gpu ? "1" : "0",
      draft_model: payload.draft_model || "",
    });
    if (payload.draft_model) {
      qs.set("draft_max_tokens", String(payload.draft_max_tokens));
      qs.set("draft_p_min", String(payload.draft_p_min));
    }
    let res;
    try {
      res = await fetchBridgeJson(`/api/models/load_config?${qs.toString()}`);
    } catch (err) {
      res = { ok: false, data: { error: err && err.message ? err.message : "Network error" } };
    }
    if (
      seq !== _modelLoadDrawerState.previewSeq ||
      _modelLoadDrawerState.status !== "ready" ||
      _modelLoadDrawerState.modelName !== targetModel
    ) {
      return;
    }
    if (res && res.ok && res.data && res.data.fit) {
      _renderLoadSettingsFitBar(res.data.fit);
    } else {
      _renderLoadSettingsPreviewUnavailable((res && res.data && res.data.error) || "");
    }
  };
  if (immediate) {
    void runPreview();
  } else {
    _modelLoadDrawerState.previewTimer = setTimeout(runPreview, 120);
  }
}

function _getLoadSettingsRestoreFocusFallback() {
  if (typeof document === "undefined") return null;
  const preferred = [
    document.getElementById("btn-vram-inspector-toggle"),
    document.getElementById("rt-vram-gauge-btn"),
    document.getElementById("btn-chat-tools"),
    document.getElementById("chat-input"),
  ];
  return (
    preferred.find(
      (el) =>
        el &&
        el.isConnected !== false &&
        !el.disabled &&
        (!el.classList || !el.classList.contains("hidden"))
    ) || null
  );
}

export function _initModelLoadSettingsDrawer() {
  if (_modelLoadDrawerState.initialized) return;
  _modelLoadDrawerState.initialized = true;

  const managedByDisclosure =
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" &&
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register === "function";
  if (managedByDisclosure) {
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register("model-load-settings-drawer", {
      panel: "#model-load-settings-drawer",
      hiddenClass: "hidden",
      initialFocus: "#btn-close-load-settings-drawer",
      restoreFocusFallback: _getLoadSettingsRestoreFocusFallback,
      closeOnOutsideClick: false,
      closeOnEscape: true,
    });
  }

  const closeBtn = document.getElementById("btn-close-load-settings-drawer");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => closeModelLoadSettingsDrawer());
  }

  const retryLoadBtn = document.getElementById("btn-load-settings-retry");
  if (retryLoadBtn) {
    retryLoadBtn.addEventListener("click", () => {
      if (_modelLoadDrawerState.modelName) {
        void openModelLoadSettingsDrawer(_modelLoadDrawerState.modelName);
      }
    });
  }

  const retryPreviewBtn = document.getElementById("btn-load-settings-preview-retry");
  if (retryPreviewBtn) {
    retryPreviewBtn.addEventListener("click", () => {
      _scheduleLoadSettingsFitPreview(true);
    });
  }

  const ctxSlider = document.getElementById("load-settings-ctx-slider");
  const ctxInput = document.getElementById("load-settings-ctx-input");
  if (ctxSlider && ctxInput) {
    ctxSlider.addEventListener("input", () => {
      if (_modelLoadDrawerState.status !== "ready") return;
      ctxInput.value = ctxSlider.value;
      _syncLoadSettingsDirtyState();
      _scheduleLoadSettingsFitPreview();
    });
    ctxInput.addEventListener("input", () => {
      if (_modelLoadDrawerState.status !== "ready") return;
      const v = parseInt(ctxInput.value, 10);
      if (Number.isFinite(v)) {
        ctxSlider.value = String(Math.max(512, Math.min(_modelLoadDrawerState.nativeCtx, v)));
        _syncLoadSettingsDirtyState();
        _scheduleLoadSettingsFitPreview();
      }
    });
  }

  const nglSlider = document.getElementById("load-settings-ngl-slider");
  const nglReadout = document.getElementById("load-settings-ngl-readout");
  if (nglSlider) {
    nglSlider.addEventListener("input", () => {
      if (_modelLoadDrawerState.status !== "ready") return;
      if (nglReadout) {
        nglReadout.textContent = `${nglSlider.value} / ${_modelLoadDrawerState.totalLayers} layers`;
      }
      _syncLoadSettingsDirtyState();
      _scheduleLoadSettingsFitPreview();
    });
  }

  ["load-settings-kv-k", "load-settings-kv-v"].forEach((id) => {
    const sel = document.getElementById(id);
    if (sel) sel.addEventListener("change", () => { _syncLoadSettingsDirtyState(); _scheduleLoadSettingsFitPreview(); });
  });

  const draftSel = document.getElementById("load-settings-draft-model");
  if (draftSel) {
    draftSel.addEventListener("change", () => {
      if (_modelLoadDrawerState.status !== "ready") return;
      _syncLoadSettingsDraftUi();
      _syncLoadSettingsDirtyState();
      _scheduleLoadSettingsFitPreview();
    });
  }

  ["load-settings-draft-max-tokens", "load-settings-draft-p-min"].forEach((id) => {
    const inp = document.getElementById(id);
    if (inp) {
      inp.addEventListener("input", () => {
        if (_modelLoadDrawerState.status !== "ready") return;
        _syncLoadSettingsDirtyState();
        _scheduleLoadSettingsFitPreview();
      });
    }
  });

  ["load-settings-flash-attn", "load-settings-kv-offload", "load-settings-auto-evict"].forEach((id) => {
    const sw = document.getElementById(id);
    if (!sw) return;
    sw.addEventListener("click", () => {
      if (_modelLoadDrawerState.status !== "ready" || sw.disabled) return;
      const next = sw.getAttribute("aria-checked") !== "true";
      sw.setAttribute("aria-checked", next ? "true" : "false");
      _syncLoadSettingsDirtyState();
      if (id !== "load-settings-auto-evict") {
        _scheduleLoadSettingsFitPreview();
      }
    });
  });

  const ttlSel = document.getElementById("load-settings-idle-ttl");
  const ttlCustom = document.getElementById("load-settings-idle-ttl-custom");
  if (ttlSel && ttlCustom) {
    ttlSel.addEventListener("change", () => {
      if (_modelLoadDrawerState.status !== "ready") return;
      if (ttlSel.value === "custom") {
        ttlCustom.classList.remove("hidden");
        ttlCustom.focus();
      } else {
        ttlCustom.classList.add("hidden");
      }
      _syncLoadSettingsDirtyState();
    });
  }
  if (ttlCustom) ttlCustom.addEventListener("input", _syncLoadSettingsDirtyState);

  const resetBtn = document.getElementById("btn-load-settings-reset");
  if (resetBtn) {
    resetBtn.addEventListener("click", async () => {
      if (!_modelLoadDrawerState.modelName || _modelLoadDrawerState.status !== "ready") return;
      const targetModel = _modelLoadDrawerState.modelName;
      resetBtn.disabled = true;
      _setLoadSettingsReloadNotice("");
      try {
        const res = await fetchBridgeJson("/api/models/load_config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: targetModel, reset: true }),
        });
        if (_modelLoadDrawerState.modelName !== targetModel) return;
        if (res.ok && res.data && res.data.success) {
          _applyLoadConfigResponseToDrawer(res.data);
          if (typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache === "function" ? _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache : globalThis.refreshHardwareFitCache) === "function") {
            await (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache === "function" ? _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache : globalThis.refreshHardwareFitCache)({ force: true });
          }
          showToast(`Reset load settings for ${targetModel} to Auto profile.`, "success");
        } else {
          showToast((res.data && res.data.error) || "Failed to reset load settings.", "error");
        }
      } finally {
        if (_modelLoadDrawerState.status === "ready") {
          resetBtn.disabled = false;
        }
      }
    });
  }

  const saveHandler = async (loadNow) => {
    if (!_modelLoadDrawerState.modelName || _modelLoadDrawerState.status !== "ready") return;
    const targetModel = _modelLoadDrawerState.modelName;
    const btn = document.getElementById(loadNow ? "btn-load-settings-save-load" : "btn-load-settings-save");
    const origText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = loadNow ? "Loading..." : "Saving...";
    }
    _setLoadSettingsReloadNotice("");
    try {
      const cfg = _collectLoadSettingsPayload();
      const res = await fetchBridgeJson("/api/models/load_config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: targetModel,
          config: cfg,
          load_now: Boolean(loadNow),
        }),
      });
      if (_modelLoadDrawerState.modelName !== targetModel) return;
      if (res.ok && res.data && res.data.success) {
        _applyLoadConfigResponseToDrawer(res.data);
        if (typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache === "function" ? _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache : globalThis.refreshHardwareFitCache) === "function") {
          await (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache === "function" ? _modelsLoadSettingsDrawerHooks.refreshHardwareFitCache : globalThis.refreshHardwareFitCache)({ force: true });
        }
        if (loadNow && res.data.reloading === true && typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.loadInstalledModels === "function" ? _modelsLoadSettingsDrawerHooks.loadInstalledModels : globalThis.loadInstalledModels) === "function") {
          await (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.loadInstalledModels === "function" ? _modelsLoadSettingsDrawerHooks.loadInstalledModels : globalThis.loadInstalledModels)();
        }
        if (loadNow) {
          if (res.data.reloading === true) {
            _setLoadSettingsReloadNotice("");
            showToast(`Saved settings & reloading ${targetModel}...`, "success");
          } else {
            const reason = String(res.data.reload_reason || "Model reload did not start.").trim();
            const noticeMsg = `Settings saved. Model reload did not start: ${reason}`;
            _setLoadSettingsReloadNotice(noticeMsg);
            showToast(noticeMsg, "warning");
          }
        } else {
          _setLoadSettingsReloadNotice("");
          showToast(`Saved load settings for ${targetModel}.`, "success");
        }
      } else {
        showToast((res.data && res.data.error) || "Failed to save load settings.", "error");
      }
    } finally {
      if (btn) {
        btn.disabled = _modelLoadDrawerState.status !== "ready";
        btn.textContent = origText;
      }
      _syncLoadSettingsDirtyState();
    }
  };

  const saveBtn = document.getElementById("btn-load-settings-save");
  if (saveBtn) saveBtn.addEventListener("click", () => saveHandler(false));

  const saveLoadBtn = document.getElementById("btn-load-settings-save-load");
  if (saveLoadBtn) saveLoadBtn.addEventListener("click", () => saveHandler(true));

  if (!managedByDisclosure) {
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        const drawer = document.getElementById("model-load-settings-drawer");
        if (drawer && !drawer.classList.contains("hidden")) {
          closeModelLoadSettingsDrawer();
        }
      }
    });
  }
}

export async function openModelLoadSettingsDrawer(modelName) {
  if (!modelName) return;
  _initModelLoadSettingsDrawer();
  const drawer = document.getElementById("model-load-settings-drawer");
  if (!drawer) return;

  const targetModel = String(modelName);
  const seq = ++_modelLoadDrawerState.loadSeq;
  _modelLoadDrawerState.previewSeq += 1;
  if (_modelLoadDrawerState.previewTimer) {
    clearTimeout(_modelLoadDrawerState.previewTimer);
    _modelLoadDrawerState.previewTimer = null;
  }

  _modelLoadDrawerState.lastTriggerEl = document.activeElement;
  _modelLoadDrawerState.modelName = targetModel;

  // Coordinate with other right-hand drawers so only one interactive drawer is open
  if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("model-load-settings");
  } else {
    const vramDrawer = document.getElementById("vram-inspector-drawer");
    if (vramDrawer && !vramDrawer.classList.contains("hidden")) {
      vramDrawer.classList.add("hidden");
    }
  }

  const nameEl = document.getElementById("load-settings-model-name");
  if (nameEl) nameEl.textContent = targetModel;

  _resetLoadSettingsDrawerInputs();
  _setLoadSettingsDrawerState("loading");

  const managedByDisclosure =
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" &&
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has === "function" &&
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("model-load-settings-drawer");
  if (managedByDisclosure) {
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).open("model-load-settings-drawer", {
      trigger: _modelLoadDrawerState.lastTriggerEl,
      focus: true,
    });
  } else {
    drawer.classList.remove("hidden");
    drawer.setAttribute("aria-hidden", "false");
    try { drawer.inert = false; } catch { /* ignore */ }
    if (typeof drawer.removeAttribute === "function") {
      drawer.removeAttribute("inert");
    }

    const closeBtn = document.getElementById("btn-close-load-settings-drawer");
    if (closeBtn) closeBtn.focus();
  }

  let res;
  try {
    res = await fetchBridgeJson(
      `/api/models/load_config?model=${encodeURIComponent(targetModel)}`
    );
  } catch (err) {
    res = { ok: false, data: { error: err && err.message ? err.message : "Unable to load model settings." } };
  }
  if (seq !== _modelLoadDrawerState.loadSeq) return;

  if (res && res.ok && res.data && res.data.success) {
    _applyLoadConfigResponseToDrawer(res.data);
    _setLoadSettingsDrawerState("ready");
  } else {
    const errMsg = (res && res.data && res.data.error) || "Unable to load model settings.";
    _setLoadSettingsDrawerState("error", errMsg);
    showToast(errMsg, "error");
  }
}

export function closeModelLoadSettingsDrawer(opts = {}) {
  const drawer = document.getElementById("model-load-settings-drawer");
  if (!drawer) return;
  _modelLoadDrawerState.loadSeq += 1;
  _modelLoadDrawerState.previewSeq += 1;
  if (_modelLoadDrawerState.previewTimer) {
    clearTimeout(_modelLoadDrawerState.previewTimer);
    _modelLoadDrawerState.previewTimer = null;
  }
  _modelLoadDrawerState.status = "idle";
  if (
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__modalA11yController === "function" ? _modelsLoadSettingsDrawerHooks.get__modalA11yController() : globalThis._modalA11yController) !== "undefined" &&
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__modalA11yController === "function" ? _modelsLoadSettingsDrawerHooks.get__modalA11yController() : globalThis._modalA11yController) &&
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__modalA11yController === "function" ? _modelsLoadSettingsDrawerHooks.get__modalA11yController() : globalThis._modalA11yController).closeModalSync === "function"
  ) {
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get__modalA11yController === "function" ? _modelsLoadSettingsDrawerHooks.get__modalA11yController() : globalThis._modalA11yController).closeModalSync(drawer, { skipRestoreFocus: true });
  }
  const managedByDisclosure =
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" &&
    typeof (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has === "function" &&
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("model-load-settings-drawer");
  if (managedByDisclosure) {
    (typeof _modelsLoadSettingsDrawerHooks !== "undefined" && typeof _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController === "function" ? _modelsLoadSettingsDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).close("model-load-settings-drawer", {
      restoreFocus: opts.restoreFocus !== false,
    });
    return;
  }
  drawer.classList.add("hidden");
  drawer.setAttribute("aria-hidden", "true");
  try { drawer.inert = true; } catch { /* ignore */ }
  drawer.setAttribute("inert", "");
  if (opts.restoreFocus !== false) {
    const trig = _modelLoadDrawerState.lastTriggerEl;
    if (trig && trig.isConnected !== false && typeof trig.focus === "function") {
      trig.focus();
    } else {
      const fallback = _getLoadSettingsRestoreFocusFallback();
      if (fallback && typeof fallback.focus === "function") {
        fallback.focus();
      }
    }
  }
}
if (typeof onDomReady === "function") {
  onDomReady(() => _initModelLoadSettingsDrawer());
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("model-load-settings", {
    isOpen: () => {
      const el = document.getElementById("model-load-settings-drawer");
      return Boolean(el && !el.classList.contains("hidden"));
    },
    close: (opts = {}) => closeModelLoadSettingsDrawer({ restoreFocus: opts.restoreFocus !== false }),
  });
}
