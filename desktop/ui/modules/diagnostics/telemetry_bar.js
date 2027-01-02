// HUGUR Studio ES Module: diagnostics/telemetry_bar.js
import { isAppWindowHidden, registerVisibilityListener, showToast } from "../client/lifecycle.js";
import {
  API_BASE,
  cloudProviders as storeCloudProviders,
  configuredCloudModels as storeConfiguredCloudModels,
} from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";

const _telemetryBarHooks = {
  getAvailableModels: null,
  renderInstalledModels: null,
  applyMemoryStatusPayload: null,
  refreshMemoryOptimizerPill: null,
  updateModelTriggerStatusBadge: null,
  getDisclosureOverlayController: null,
};

export function registerTelemetryBarHooks(hooks = {}) {
  if (!hooks || typeof hooks !== "object") return;
  if (typeof hooks.getAvailableModels === "function") {
    _telemetryBarHooks.getAvailableModels = hooks.getAvailableModels;
  }
  if (typeof hooks.renderInstalledModels === "function") {
    _telemetryBarHooks.renderInstalledModels = hooks.renderInstalledModels;
  }
  if (typeof hooks.applyMemoryStatusPayload === "function") {
    _telemetryBarHooks.applyMemoryStatusPayload = hooks.applyMemoryStatusPayload;
  }
  if (typeof hooks.refreshMemoryOptimizerPill === "function") {
    _telemetryBarHooks.refreshMemoryOptimizerPill = hooks.refreshMemoryOptimizerPill;
  }
  if (typeof hooks.updateModelTriggerStatusBadge === "function") {
    _telemetryBarHooks.updateModelTriggerStatusBadge = hooks.updateModelTriggerStatusBadge;
  }
  if (typeof hooks.getDisclosureOverlayController === "function") {
    _telemetryBarHooks.getDisclosureOverlayController = hooks.getDisclosureOverlayController;
  } else if (hooks.DisclosureOverlayController) {
    const ctrl = hooks.DisclosureOverlayController;
    _telemetryBarHooks.getDisclosureOverlayController = () => ctrl;
  }
}

export function getMissingTelemetryBarHooks() {
  return Object.entries(_telemetryBarHooks)
    .filter(([, fn]) => typeof fn !== "function")
    .map(([key]) => key);
}

export function assertTelemetryBarHooksRegistered() {
  const missing = getMissingTelemetryBarHooks();
  if (missing.length > 0) {
    throw new Error(`[diagnostics/telemetry_bar] Missing required hooks: ${missing.join(", ")}`);
  }
}

function _getTelemetryDisclosureController() {
  return typeof _telemetryBarHooks.getDisclosureOverlayController === "function"
    ? _telemetryBarHooks.getDisclosureOverlayController()
    : null;
}
export let _lastRuntimeSnapshot = null;
export let _memOptTimer = null;
export let _runtimeSseConnected = false;
export let _runtimeSseController = null;


// =========================================================================
// SSE Runtime Telemetry Bar & Collapsible VRAM Inspector Drawer Controller
// =========================================================================


let _runtimeSseReconnectAttempt = 0;
let _runtimeSseReconnectTimer = null;
let _runtimeSsePaused = false;
let _runtimeSseVisibilityBound = false;

let _lastResidencySig = "";

export function _formatGbFromMb(mb) {
  const num = Number(mb);
  if (!Number.isFinite(num) || num < 0) return "0.0";
  return (num / 1024).toFixed(1);
}

export function updateRuntimeStreamBadge(mode) {
  const badge = document.getElementById("vram-stream-badge");
  const textEl = document.getElementById("vram-stream-badge-text");
  if (!badge || !textEl) return;
  badge.classList.remove("stream-live", "stream-polling", "stream-connecting");
  if (mode === "live") {
    badge.classList.add("stream-live");
    textEl.textContent = "Live Stream";
  } else if (mode === "polling") {
    badge.classList.add("stream-polling");
    textEl.textContent = "Polling";
  } else {
    badge.classList.add("stream-connecting");
    textEl.textContent = "Connecting";
  }
}

export function setVramInspectorDrawerOpen(isOpen, options = {}) {
  const drawer = document.getElementById("vram-inspector-drawer");
  const toggleBtn = document.getElementById("btn-vram-inspector-toggle");
  const gaugeBtn = document.getElementById("rt-vram-gauge-btn");
  if (!drawer) return;
  const open = Boolean(isOpen);
  const hadFocusInside = Boolean(!open && drawer.contains(document.activeElement));
  if (open && typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("vram");
  }
  const disclosureCtrl = _getTelemetryDisclosureController();
  if (disclosureCtrl && disclosureCtrl.has("vram-inspector-drawer")) {
    if (open) {
      disclosureCtrl.open("vram-inspector-drawer", options);
    } else {
      disclosureCtrl.close("vram-inspector-drawer", {
        ...options,
        restoreFocus: options.restoreFocus !== false && (Boolean(options.restoreFocus) || hadFocusInside),
      });
    }
  } else {
    drawer.classList.toggle("hidden", !open);
    drawer.setAttribute("aria-hidden", open ? "false" : "true");
    try { drawer.inert = !open; } catch { /* ignore */ }
    if (open) {
      drawer.removeAttribute("inert");
    } else {
      drawer.setAttribute("inert", "");
    }
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", String(open));
    }
    if (gaugeBtn) {
      gaugeBtn.setAttribute("aria-expanded", String(open));
    }
    if (!open && options.restoreFocus !== false && (options.restoreFocus || hadFocusInside) && toggleBtn && typeof toggleBtn.focus === "function") {
      toggleBtn.focus();
    }
  }
  try {
    localStorage.setItem("hugur_vram_drawer_open", open ? "1" : "0");
  } catch { /* ignore */ }
}

export function applyRuntimeLifecyclePatch(lifecycle) {
  if (!lifecycle || typeof lifecycle !== "object") return;
  const merged = Object.assign({}, _lastRuntimeSnapshot || {}, lifecycle);
  renderRuntimeTelemetry(merged);
}

export function _rtModelNamesMatch(a, b) {
  const na = String(a || "").trim().toLowerCase();
  const nb = String(b || "").trim().toLowerCase();
  if (!na || !nb) return false;
  if (na === nb) return true;
  if (!na.includes(":") && `${na}:latest` === nb) return true;
  if (!nb.includes(":") && `${nb}:latest` === na) return true;
  return false;
}

export function _isLocalRuntimeModelName(modelName) {
  const clean = String(modelName || "").trim();
  if (!clean) return false;
  const low = clean.toLowerCase();
  if (low === "auto" || low === "auto:fast" || low === "auto:smart" || low === "fusion") {
    return false;
  }
  const cloudProviders = storeCloudProviders || [];
  for (const prov of cloudProviders) {
    if (Array.isArray(prov.models) && prov.models.some((m) => _rtModelNamesMatch(m, clean))) {
      return false;
    }
  }
  const configuredCloud = storeConfiguredCloudModels || [];
  if (configuredCloud.some((cm) => _rtModelNamesMatch(cm.model_name, clean))) {
    return false;
  }
  return true;
}

export function _getResidentEngineForModel(modelName, snap) {
  if (!modelName || !snap || typeof snap !== "object") return null;
  const engines = Array.isArray(snap.engines) ? snap.engines : [];
  for (const eng of engines) {
    if (!eng || eng.status !== "resident") continue;
    if (eng.engine === "ollama" && _rtModelNamesMatch(eng.name, modelName)) {
      return eng;
    }
    if (eng.engine === "llama.cpp") {
      const low = String(modelName).toLowerCase();
      if (low.includes("ternary-bonsai") || low.endsWith(".gguf") || _rtModelNamesMatch(eng.name, modelName)) {
        return eng;
      }
    }
  }
  const loadedNames = Array.isArray(snap.ollama_loaded_models) ? snap.ollama_loaded_models : [];
  for (const entry of loadedNames) {
    const eName = typeof entry === "string" ? entry : (entry && entry.name ? entry.name : "");
    if (_rtModelNamesMatch(eName, modelName)) {
      return {
        name: eName,
        engine: "ollama",
        status: "resident",
        vram_mb: typeof entry === "object" ? Number(entry.size_vram_mb || 0) : 0,
      };
    }
  }
  return null;
}

export function _getRuntimeResidencySignature(snap) {
  if (!snap || typeof snap !== "object") return "";
  const engines = Array.isArray(snap.engines) ? snap.engines : [];
  const resParts = engines
    .filter((e) => e && e.status === "resident")
    .map((e) => `${e.engine || ""}:${e.name || ""}:${Math.round(Number(e.vram_mb || 0))}`)
    .sort()
    .join(",");
  return `${String(snap.state || "IDLE").toUpperCase()}|${snap.active_model || ""}|${resParts}`;
}

export function renderRuntimeTelemetry(data) {
  if (!data || typeof data !== "object") return;
  _lastRuntimeSnapshot = data;

  const availRamMb = Number(data.avail_ram_mb || 0);
  const totalRamMb = Number(data.total_ram_mb || 0);
  const availGb = _formatGbFromMb(availRamMb);
  const totalRamGb = _formatGbFromMb(totalRamMb);

  const vramTotalMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : (data.vram_mb != null ? Number(data.vram_mb) : null);
  const vramUsedMb = data.vram_used_mb != null ? Number(data.vram_used_mb) : null;
  const vramFreeMb = data.vram_free_mb != null ? Number(data.vram_free_mb) : (
    vramTotalMb != null && vramUsedMb != null ? Math.max(0, vramTotalMb - vramUsedMb) : null
  );
  const vramPct = (vramTotalMb && vramTotalMb > 0 && vramUsedMb != null)
    ? Math.min(100, Math.max(0, Math.round((vramUsedMb / vramTotalMb) * 100)))
    : Math.min(100, Math.max(0, Math.round(Number(data.vram_used_pct || 0))));

  // 1. Sub-header Runtime Telemetry Bar
  const bar = document.getElementById("runtime-telemetry-bar");
  const badge = document.getElementById("rt-status-badge");
  const statusText = document.getElementById("rt-status-text");
  const activeModelEl = document.getElementById("rt-active-model");
  const progressWrap = document.getElementById("rt-load-progress-wrap");
  const progressFill = document.getElementById("rt-load-progress-fill");
  const progressText = document.getElementById("rt-load-progress-text");
  const vramGaugeBtn = document.getElementById("rt-vram-gauge-btn");
  const vramFill = document.getElementById("rt-vram-fill");
  const vramText = document.getElementById("rt-vram-text");
  const ramText = document.getElementById("rt-ram-text");
  const ejectBtn = document.getElementById("btn-rt-eject");

  const state = String(data.state || "IDLE").toUpperCase();
  const modelName = String(data.active_model || "").trim();
  const progressPct = Math.min(100, Math.max(0, Math.round(Number(data.progress_pct || 0))));
  const engines = Array.isArray(data.engines) ? data.engines : [];
  const hasResidentEngine = engines.some((e) => e && e.status === "resident")
    || (Array.isArray(data.active_engines) && data.active_engines.length > 0);

  const isActiveTelemetryState =
    state === "LOADING" ||
    state === "RESIDENT" ||
    state === "EVICTING" ||
    state === "ERROR";

  if (bar) {
    bar.classList.remove("state-idle", "state-loading", "state-resident", "state-evicting", "state-error");
    bar.classList.add(isActiveTelemetryState ? `state-${state.toLowerCase()}` : "state-idle");
    bar.removeAttribute("aria-hidden");
    try { bar.inert = false; } catch { /* ignore */ }
    bar.removeAttribute("inert");
  }
  if (badge && statusText) {
    badge.classList.remove("rt-badge-idle", "rt-badge-loading", "rt-badge-resident", "rt-badge-evicting", "rt-badge-error");
    if (state === "RESIDENT") {
      badge.classList.add("rt-badge-resident");
      statusText.textContent = "RESIDENT";
    } else if (state === "LOADING") {
      badge.classList.add("rt-badge-loading");
      statusText.textContent = "LOADING";
    } else if (state === "EVICTING") {
      badge.classList.add("rt-badge-evicting");
      statusText.textContent = "EVICTING";
    } else if (state === "ERROR") {
      badge.classList.add("rt-badge-error");
      statusText.textContent = "ERROR";
    } else {
      badge.classList.add("rt-badge-idle");
      statusText.textContent = "STANDBY";
    }
  }

  if (activeModelEl) {
    if (state === "ERROR") {
      activeModelEl.textContent = String(data.error || data.status_message || "Runtime error");
      activeModelEl.title = activeModelEl.textContent;
    } else if (modelName) {
      activeModelEl.textContent = modelName;
      activeModelEl.title = modelName;
    } else if (state === "IDLE") {
      activeModelEl.textContent = "No local engine loaded";
      activeModelEl.title = "Standby — no local inference engine resident";
    } else {
      activeModelEl.textContent = String(data.status_message || "Local engine");
      activeModelEl.title = activeModelEl.textContent;
    }
  }

  if (progressWrap && progressFill && progressText) {
    const showProgress = state === "LOADING" || state === "EVICTING";
    progressWrap.classList.toggle("hidden", !showProgress);
    if (showProgress) {
      progressFill.style.width = `${progressPct}%`;
      progressText.textContent = `${progressPct}%`;
    }
  }

  if (vramFill && vramText) {
    vramFill.classList.remove("vram-warn", "vram-crit");
    vramText.classList.remove("vram-warn", "vram-crit");
    const syncVramGaugeDesc = (descText) => {
      if (!vramGaugeBtn) return;
      if (vramGaugeBtn.hasAttribute("aria-label")) {
        vramGaugeBtn.removeAttribute("aria-label");
      }
      if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.setAccessibleDescription === "function") {
        window.HugurA11y.setAccessibleDescription(vramGaugeBtn, descText, { id: "rt-vram-gauge-desc" });
      } else {
        let descEl = document.getElementById("rt-vram-gauge-desc");
        if (!descEl && vramGaugeBtn.parentNode) {
          descEl = document.createElement("span");
          descEl.id = "rt-vram-gauge-desc";
          descEl.className = "sr-only";
          if (typeof vramGaugeBtn.parentNode.insertBefore === "function") {
            vramGaugeBtn.parentNode.insertBefore(descEl, vramGaugeBtn.nextSibling || null);
          } else if (typeof vramGaugeBtn.parentNode.appendChild === "function") {
            vramGaugeBtn.parentNode.appendChild(descEl);
          }
        }
        if (descEl) {
          descEl.textContent = descText;
          vramGaugeBtn.setAttribute("aria-describedby", "rt-vram-gauge-desc");
        }
      }
    };
    if (vramTotalMb && vramTotalMb > 0) {
      const usedGbStr = vramUsedMb != null ? _formatGbFromMb(vramUsedMb) : "0.0";
      const totalGbStr = _formatGbFromMb(vramTotalMb);
      vramFill.style.width = `${vramPct}%`;
      let vramStateLabel = "";
      let vramAriaState = "";
      if (vramPct >= 90) {
        vramFill.classList.add("vram-crit");
        vramText.classList.add("vram-crit");
        vramStateLabel = "(Critical)";
        vramAriaState = ", Critical VRAM";
      } else if (vramPct >= 75) {
        vramFill.classList.add("vram-warn");
        vramText.classList.add("vram-warn");
        vramStateLabel = "(High)";
        vramAriaState = ", High VRAM";
      }
      vramText.textContent = "";
      vramText.appendChild(document.createTextNode(`VRAM ${usedGbStr} / ${totalGbStr} GB (${vramPct}%)`));
      if (vramStateLabel) {
        vramText.appendChild(document.createTextNode(" "));
        const iconSpan = document.createElement("span");
        iconSpan.setAttribute("aria-hidden", "true");
        iconSpan.textContent = "\u26a0";
        vramText.appendChild(iconSpan);
        vramText.appendChild(document.createTextNode(` ${vramStateLabel}`));
      }
      syncVramGaugeDesc(
        `VRAM ${usedGbStr} of ${totalGbStr} GB used (${vramPct}%)${vramAriaState}. Toggle VRAM and Engine Inspector drawer`
      );
    } else {
      vramFill.style.width = "0%";
      vramText.textContent = "VRAM N/A (CPU)";
      syncVramGaugeDesc(
        "VRAM not available (CPU mode). Toggle VRAM and Engine Inspector drawer"
      );
    }
  }

  if (ramText) {
    ramText.textContent = totalRamMb > 0 ? `RAM ${availGb}G Free` : "RAM -- Free";
  }

  if (ejectBtn) {
    const showEject = state === "RESIDENT" || state === "LOADING" || hasResidentEngine;
    ejectBtn.classList.toggle("hidden", !showEject);
    ejectBtn.disabled = state === "EVICTING";
  }

  // 2. Collapsible Right-Side VRAM & Engine Inspector Drawer
  const drawerBarFill = document.getElementById("vram-drawer-bar-fill");
  const drawerBreakdown = document.getElementById("vram-drawer-breakdown");
  const drawerStatusNote = document.getElementById("vram-drawer-status-note");
  const drawerRam = document.getElementById("vram-drawer-ram");
  const enginesListEl = document.getElementById("vram-drawer-engines-list");
  const evictAllBtn = document.getElementById("btn-vram-evict-all");

  if (drawerBarFill && drawerBreakdown) {
    drawerBarFill.classList.remove("vram-warn", "vram-crit");
    drawerBreakdown.classList.remove("vram-warn", "vram-crit");
    if (vramTotalMb && vramTotalMb > 0) {
      drawerBarFill.style.width = `${vramPct}%`;
      let drawerSuffix = "";
      let nextLevel = "normal";
      if (vramPct >= 90) {
        drawerBarFill.classList.add("vram-crit");
        drawerBreakdown.classList.add("vram-crit");
        drawerSuffix = " \u26a0 (Critical)";
        nextLevel = "crit";
      } else if (vramPct >= 75) {
        drawerBarFill.classList.add("vram-warn");
        drawerBreakdown.classList.add("vram-warn");
        drawerSuffix = " \u26a0 (High)";
        nextLevel = "warn";
      }
      const usedGbStr = vramUsedMb != null ? _formatGbFromMb(vramUsedMb) : "0.0";
      const freeGbStr = vramFreeMb != null ? _formatGbFromMb(vramFreeMb) : _formatGbFromMb(vramTotalMb);
      const totalGbStr = _formatGbFromMb(vramTotalMb);
      drawerBreakdown.textContent = `${usedGbStr} GB Used · ${freeGbStr} GB Free · ${totalGbStr} GB Total${drawerSuffix}`;
      if (drawerStatusNote) {
        const prevLevel = drawerStatusNote.dataset.vramLevel || "normal";
        drawerStatusNote.classList.remove("vram-warn", "vram-crit");
        if (nextLevel === "crit") {
          drawerStatusNote.classList.add("vram-crit");
          drawerStatusNote.classList.remove("hidden");
          if (prevLevel !== nextLevel) {
            drawerStatusNote.textContent = `\u26a0 Critical VRAM usage (${vramPct}%): unload or switch to a smaller model to avoid memory errors.`;
          }
        } else if (nextLevel === "warn") {
          drawerStatusNote.classList.add("vram-warn");
          drawerStatusNote.classList.remove("hidden");
          if (prevLevel !== nextLevel) {
            drawerStatusNote.textContent = `\u26a0 High VRAM usage (${vramPct}%): available GPU memory headroom is tight.`;
          }
        } else {
          drawerStatusNote.classList.add("hidden");
          if (prevLevel !== nextLevel) {
            drawerStatusNote.textContent = "";
          }
        }
        drawerStatusNote.dataset.vramLevel = nextLevel;
      }
    } else {
      drawerBarFill.style.width = "0%";
      drawerBreakdown.textContent = "No dedicated NVIDIA GPU detected (CPU / Shared RAM)";
      if (drawerStatusNote) {
        drawerStatusNote.classList.remove("vram-warn", "vram-crit");
        drawerStatusNote.classList.add("hidden");
        if ((drawerStatusNote.dataset.vramLevel || "normal") !== "normal") {
          drawerStatusNote.textContent = "";
        }
        drawerStatusNote.dataset.vramLevel = "normal";
      }
    }
  }

  if (drawerRam) {
    drawerRam.textContent = totalRamMb > 0
      ? `Host RAM: ${availGb} GB Free / ${totalRamGb} GB Total`
      : "Host RAM: --";
  }

  if (enginesListEl) {
    enginesListEl.textContent = "";
    const listToRender = engines.length > 0 ? engines : [
      { id: "ollama", name: "Ollama Runtime", engine: "ollama", status: "standby", vram_mb: 0, can_unload: false },
      { id: "llama.cpp", name: "llama.cpp sidecar", engine: "llama.cpp", status: "standby", vram_mb: 0, can_unload: false },
      { id: "sd.cpp", name: "sd.cpp sidecar", engine: "sd.cpp", status: "standby", vram_mb: 0, can_unload: false },
    ];

    listToRender.forEach((eng) => {
      const isResident = eng.status === "resident";
      const card = document.createElement("div");
      card.className = `vram-engine-card${isResident ? "" : " standby"}`;

      const info = document.createElement("div");
      info.className = "vram-engine-info";

      const nameEl = document.createElement("div");
      nameEl.className = "vram-engine-name";
      nameEl.textContent = String(eng.name || eng.engine || "Engine");
      nameEl.title = nameEl.textContent;

      const metaEl = document.createElement("div");
      metaEl.className = "vram-engine-meta";
      if (isResident) {
        const engLabel = eng.engine === "ollama" ? "Ollama" : String(eng.engine || "Local");
        const vramGbStr = _formatGbFromMb(eng.vram_mb || 0);
        const parts = [engLabel, `${vramGbStr} GB VRAM`];
        if (eng.gpu_offload_pct) {
          parts.push(`${eng.gpu_offload_pct}% GPU`);
        }
        if (eng.quantization) {
          parts.push(String(eng.quantization));
        }
        metaEl.textContent = parts.join(" · ");
      } else {
        metaEl.textContent = "Standby · 0.0 GB";
      }

      info.appendChild(nameEl);
      info.appendChild(metaEl);
      card.appendChild(info);

      if (isResident && eng.can_unload !== false) {
        const unloadBtn = document.createElement("button");
        unloadBtn.type = "button";
        unloadBtn.className = "vram-engine-unload-btn";
        unloadBtn.textContent = "Unload";
        unloadBtn.disabled = state === "EVICTING";
        unloadBtn.addEventListener("click", () => {
          const targetEngine = String(eng.engine || "all");
          const targetModel = targetEngine === "ollama" ? String(eng.name || "") : "";
          ejectLocalEngine(targetEngine, targetModel, unloadBtn);
        });
        card.appendChild(unloadBtn);
      }

      enginesListEl.appendChild(card);
    });
  }

  if (evictAllBtn) {
    evictAllBtn.disabled = state === "EVICTING" || (!hasResidentEngine && state === "IDLE");
  }

  if (typeof _telemetryBarHooks.updateModelTriggerStatusBadge === "function") {
    _telemetryBarHooks.updateModelTriggerStatusBadge();
  }

  const nextSig = _getRuntimeResidencySignature(data);
  if (nextSig !== _lastResidencySig) {
    _lastResidencySig = nextSig;
    const availModels =
      typeof _telemetryBarHooks.getAvailableModels === "function"
        ? _telemetryBarHooks.getAvailableModels()
        : null;
    if (Array.isArray(availModels) && availModels.length > 0 && typeof _telemetryBarHooks.renderInstalledModels === "function") {
      _telemetryBarHooks.renderInstalledModels(availModels);
    }
  }
}

export async function ejectLocalEngine(engine = "all", model = "", triggerBtn = null) {
  const prevLabel = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Unloading...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/models/eject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine: engine || "all", model: model || "" }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.snapshot) {
      if (typeof _telemetryBarHooks.applyMemoryStatusPayload === "function") {
        _telemetryBarHooks.applyMemoryStatusPayload(Object.assign({ success: true }, data.snapshot));
      } else {
        renderRuntimeTelemetry(data.snapshot);
      }
    }
    const evictedModels = Array.isArray(data.evicted_models)
      ? data.evicted_models
      : (Array.isArray(data.evicted) ? data.evicted : []);
    const stoppedLlama = Boolean(data.stopped_llama);
    const evictedCount = typeof data.evicted_count === "number"
      ? data.evicted_count
      : (evictedModels.length + (stoppedLlama && !evictedModels.includes("llama.cpp") ? 1 : 0));
    const nothingEvicted = typeof data.nothing_evicted === "boolean"
      ? data.nothing_evicted
      : evictedCount === 0;
    const label = model || (engine === "all" ? "all local engines" : engine);
    if (nothingEvicted) {
      showToast(
        engine === "all"
          ? "No resident local engines were loaded in memory."
          : `${label} was not resident in memory.`,
        "info",
        "Nothing to Eject"
      );
    } else {
      showToast(
        data.freed_mb > 0
          ? `Unloaded ${label} (reclaimed ${data.freed_mb} MB RAM).`
          : `Unloaded ${label}.`,
        "success",
        "Engine Evicted"
      );
    }
  } catch (err) {
    showToast(`Failed to eject engine: ${err.message}`, "error");
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = prevLabel;
    }
  }
}

export function _isRuntimeWindowHidden() {
  if (typeof isAppWindowHidden === "function") {
    return Boolean(isAppWindowHidden());
  }
  return typeof document !== "undefined" && Boolean(document.hidden);
}

export function clearRuntimeSseReconnectTimer() {
  if (_runtimeSseReconnectTimer) {
    clearTimeout(_runtimeSseReconnectTimer);
    _runtimeSseReconnectTimer = null;
  }
}

export function stopRuntimePollingFallback() {
  if (_memOptTimer) {
    clearTimeout(_memOptTimer);
    _memOptTimer = null;
  }
}

export function disconnectRuntimeTelemetryStream({ paused = false } = {}) {
  _runtimeSsePaused = Boolean(paused);
  clearRuntimeSseReconnectTimer();
  stopRuntimePollingFallback();
  _runtimeSseConnected = false;
  if (_runtimeSseController) {
    const prevController = _runtimeSseController;
    _runtimeSseController = null;
    try { prevController.abort(); } catch { /* ignore */ }
  }
}

export function pauseRuntimeTelemetryStream() {
  disconnectRuntimeTelemetryStream({ paused: true });
}

export function resumeRuntimeTelemetryStream() {
  _runtimeSsePaused = false;
  _runtimeSseReconnectAttempt = 0;
  if (_isRuntimeWindowHidden()) return;
  clearRuntimeSseReconnectTimer();
  if (!_runtimeSseConnected && !_runtimeSseController) {
    connectRuntimeTelemetryStream();
  }
}

export function bindRuntimeTelemetryVisibility() {
  if (_runtimeSseVisibilityBound || typeof registerVisibilityListener !== "function") {
    return;
  }
  _runtimeSseVisibilityBound = true;
  registerVisibilityListener((hidden) => {
    if (hidden) {
      pauseRuntimeTelemetryStream();
    } else {
      resumeRuntimeTelemetryStream();
    }
  });
}

export function startRuntimePollingFallback() {
  if (_runtimeSseConnected || _runtimeSsePaused || _isRuntimeWindowHidden()) return;
  updateRuntimeStreamBadge("polling");
  if (_memOptTimer) return;
  const scheduleNext = () => {
    if (_runtimeSseConnected || _runtimeSsePaused || _isRuntimeWindowHidden()) {
      stopRuntimePollingFallback();
      return;
    }
    _memOptTimer = setTimeout(async () => {
      _memOptTimer = null;
      if (_runtimeSseConnected || _runtimeSsePaused || _isRuntimeWindowHidden()) {
        stopRuntimePollingFallback();
        return;
      }
      if (typeof _telemetryBarHooks.refreshMemoryOptimizerPill === "function") {
        await _telemetryBarHooks.refreshMemoryOptimizerPill(false);
      }
      if (!_runtimeSseConnected && !_runtimeSsePaused && !_isRuntimeWindowHidden()) {
        scheduleNext();
      }
    }, 5000);
  };
  const refreshPromise =
    typeof _telemetryBarHooks.refreshMemoryOptimizerPill === "function"
      ? Promise.resolve(_telemetryBarHooks.refreshMemoryOptimizerPill(false))
      : Promise.resolve();
  refreshPromise.finally(() => {
    if (!_runtimeSseConnected && !_runtimeSsePaused && !_isRuntimeWindowHidden() && !_memOptTimer) {
      scheduleNext();
    }
  });
}

export function scheduleRuntimeSseReconnect() {
  if (_runtimeSseReconnectTimer || _runtimeSsePaused || _isRuntimeWindowHidden()) return;
  const delayMs = Math.min(30000, 1000 * Math.pow(2, Math.min(_runtimeSseReconnectAttempt, 5)));
  _runtimeSseReconnectAttempt += 1;
  startRuntimePollingFallback();
  _runtimeSseReconnectTimer = setTimeout(() => {
    _runtimeSseReconnectTimer = null;
    if (_runtimeSsePaused || _isRuntimeWindowHidden()) return;
    connectRuntimeTelemetryStream();
  }, delayMs);
}

export async function connectRuntimeTelemetryStream() {
  clearRuntimeSseReconnectTimer();
  if (_runtimeSsePaused || _isRuntimeWindowHidden()) {
    disconnectRuntimeTelemetryStream({ paused: _runtimeSsePaused });
    return;
  }
  if (_runtimeSseController) {
    const prevController = _runtimeSseController;
    _runtimeSseController = null;
    try { prevController.abort(); } catch { /* ignore */ }
  }
  const controller = new AbortController();
  _runtimeSseController = controller;
  updateRuntimeStreamBadge("connecting");

  try {
    const res = await fetch(`${API_BASE}/api/system/runtime_stream`, {
      method: "GET",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal,
    });
    if (controller.signal.aborted || _runtimeSseController !== controller) return;
    if (!res.ok || !res.body) {
      throw new Error(`SSE status ${res.status}`);
    }

    _runtimeSseConnected = true;
    _runtimeSseReconnectAttempt = 0;
    stopRuntimePollingFallback();
    updateRuntimeStreamBadge("live");

    await consumeSseStream(res.body, {
      signal: controller.signal,
      shouldContinue: () => !controller.signal.aborted && _runtimeSseController === controller,
      onEvent: (eventName, data) => {
        if (data && (eventName === "telemetry" || eventName === "message")) {
          try {
            const payload = JSON.parse(data);
            const applyMem =
              typeof _telemetryBarHooks !== "undefined" && typeof _telemetryBarHooks.applyMemoryStatusPayload === "function"
                ? _telemetryBarHooks.applyMemoryStatusPayload
                : (typeof globalThis.applyMemoryStatusPayload === "function" ? globalThis.applyMemoryStatusPayload : null);
            if (applyMem) {
              applyMem(Object.assign({ success: true }, payload));
            } else {
              renderRuntimeTelemetry(payload);
            }
          } catch { /* ignore */ }
        }
      },
    });
  } catch {
    if (controller.signal.aborted || _runtimeSseController !== controller) return;
  }

  if (_runtimeSseController === controller) {
    _runtimeSseController = null;
  }
  _runtimeSseConnected = false;
  if (!controller.signal.aborted && !_runtimeSsePaused && !_isRuntimeWindowHidden()) {
    scheduleRuntimeSseReconnect();
  }
}

export function buildDiagnosticsPlainTextSummary(exportData) {
  const doc = (exportData && exportData.doctor) || {};
  const hw = doc.hardware || {};
  const ram = doc.ram || {};
  const sidecars = (exportData && exportData.sidecars) || {};
  const traces = Array.isArray(exportData && exportData.traces) ? exportData.traces : [];
  const logs = Array.isArray(exportData && exportData.logs) ? exportData.logs : [];
  const errCount = logs.filter((l) => String(l.level || "").toUpperCase() === "ERROR").length;
  const warnCount = logs.filter((l) => String(l.level || "").toUpperCase() === "WARN").length;
  const recentErrors = logs
    .filter((l) => String(l.level || "").toUpperCase() === "ERROR")
    .slice(-3)
    .map((l) => `  - [${l.ts || l.ts_iso || l.time || ""}] (${l.source || "bridge-server"}) ${l.message || ""}`);

  const lines = [
    "HUGUR Studio Diagnostics Summary (Redacted)",
    `Generated: ${(exportData && (exportData.generated_at || exportData.exported_at)) || new Date().toISOString()}`,
    `Version: ${(exportData && exportData.app_version) || "unknown"}`,
    `OS: ${hw.os || doc.platform || "unknown"} | Python: ${doc.python_version || "unknown"}`,
    `CPU: ${hw.cpu || "unknown"}`,
    `RAM: ${ram.total_gb ?? hw.ram_total_gb ?? "?"} GB Total (${ram.available_gb ?? "?"} GB Free)`,
    `Active Model: ${doc.active_model || "none"} | Internet: ${doc.internet_enabled ? "ON" : "OFF"}`,
    `Sidecars: llama-server=${sidecars.llama_cpp_running ? "running" : sidecars.llama_cpp_available ? "ready" : "missing"}, sd-cli=${sidecars.sd_cpp_available ? "ready" : "missing"}`,
    `Recent Traces: ${traces.length} | Buffered Logs: ${logs.length} (${errCount} ERROR, ${warnCount} WARN)`,
  ];
  if (recentErrors.length > 0) {
    lines.push("Recent Errors:");
    lines.push(...recentErrors);
  }
  return lines.join("\n");
}

// Cross-module state setters
export function __set__lastRuntimeSnapshot(next) {
  _lastRuntimeSnapshot = next;
  return _lastRuntimeSnapshot;
}
export function __set__memOptTimer(next) {
  _memOptTimer = next;
  return _memOptTimer;
}
export function __set__runtimeSseConnected(next) {
  _runtimeSseConnected = next;
  return _runtimeSseConnected;
}
export function __set__runtimeSseController(next) {
  _runtimeSseController = next;
  return _runtimeSseController;
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("vram", {
    isOpen: () => {
      const el = document.getElementById("vram-inspector-drawer");
      return Boolean(el && !el.classList.contains("hidden"));
    },
    close: (opts = {}) => {
      if (typeof setVramInspectorDrawerOpen === "function") {
        setVramInspectorDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
