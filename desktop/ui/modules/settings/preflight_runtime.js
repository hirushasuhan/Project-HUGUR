// HUGUR Studio ES Module: settings/preflight_runtime.js
import { onDomReady } from "../compat/globals.js";
import { syncMemoryToggleUI } from "../chat/archiving.js";
import {
  getTitleGenerationModel,
  isAutoTitleEnabled,
  populateTitleGenerationModelSelectors,
  setAutoTitleEnabled,
  setTitleGenerationModel,
} from "../chat/bulk_select.js";
import { TEMP_CHAT_DEFAULT_KEY } from "../chat/dag_branches.js";
import { AUDIO_SETTINGS_STORAGE_KEY, DEFAULT_AUDIO_SETTINGS, syncAudioSettingsControls } from "../chat/folders.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  SVG_ICONS,
  btnClosePreflight,
  btnDismissPreflight,
  btnResetSettings,
  codeEditorTextarea,
  fetchBridgeJson,
  formatPanelErrorMessage,
  preflightActionBox,
  preflightActionButtons,
  preflightActionText,
  preflightModal,
  preflightStatusItems,
  renderPanelErrorState,
  settingFontFamily,
  settingFontSize,
  toggleFactcheck,
  toggleInternet,
} from "../client/bridge.js";
import {
  invokeTauri,
  isLabEnabled,
  showToast,
  switchTab,
  updateAttachmentCapabilities,
  updateComposerPrivacyBar,
  updateInternetUIState,
} from "../client/lifecycle.js";
import {
  copyDiagnosticsSummary,
  exportDiagnosticsBundle,
  openDeveloperLogDrawer,
  openReportIssuePage,
  updateActiveVersionDisplay,
} from "../diagnostics/health_logs.js";
import {
  __set_availableModels,
  availableModels,
  populateModelSelectors,
  renderInstalledModels,
  renderRecommendedModels,
  startModelDownload,
} from "../models/hardware_fit.js";
import {
  __set_latestPreflightData,
  __set_preflightDismissed,
  dismissPreflightModal,
  fetchSystemPreflight,
  getOllamaOsGuidance,
  loadDoctorTelemetry,
  preflightDismissed,
  startPreflightPolling,
  stopPreflightPolling,
  updateZeroKeySetupBanner,
} from "../projects/workspace_providers.js";
import { escapeHtml } from "./updater_controller.js";
import {
  API_BASE,
  registerUiActionHandlers,
  sanitizeUrl,
  uiActionHandlers,
} from "../state/store.js";
import { _modalA11yController } from "../models/model_hub.js";

export let currentColorMode = "dark";


// Startup Preflight Check (non-blocking; modal only opens on explicit user request)
export async function checkStartupPreflight() {
  try {
    const data = await fetchSystemPreflight();
    if (data && data.success) {
      __set_latestPreflightData(data);
    }
    if (data.success && data.models) {
      __set_availableModels(data.models.installed || []);
      renderInstalledModels(availableModels);
      populateModelSelectors(availableModels);
      renderRecommendedModels(data.models.recommended || []);
      updateAttachmentCapabilities();
      if (data.models.storage) {
        const freeDisplay = document.getElementById("storage-free-display");
        if (freeDisplay) {
          freeDisplay.textContent = `${data.models.storage.free_gb} GB Free (${data.models.storage.drive})`;
        }
      }
      updateZeroKeySetupBanner();
    }
    return data;
  } catch (err) {
    console.warn("Preflight check warning:", err);
    return null;
  }
}

export function showPreflightModal(data, forceOpen = false) {
  if (forceOpen) {
    __set_preflightDismissed(false);
  }
  if (preflightDismissed) return;
  if (data && data.success) {
    __set_latestPreflightData(data);
  }
  preflightStatusItems.innerHTML = "";

  const pyItem = document.createElement("div");
  pyItem.className = "preflight-item";
  pyItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Python Runtime</span>
      <span class="preflight-item-detail">v${escapeHtml(String(data.python?.version || "3.12"))}</span>
    </div>
    <span class="preflight-badge healthy">Ready</span>
  `;
  preflightStatusItems.appendChild(pyItem);

  const olItem = document.createElement("div");
  olItem.className = "preflight-item";
  const olHealthy = Boolean(data.ollama && data.ollama.running);
  const olInstalled = Boolean(data.ollama && data.ollama.installed);
  olItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Ollama Local Engine</span>
      <span class="preflight-item-detail">${olHealthy ? "127.0.0.1:11434 Active" : (olInstalled ? "Service Starting... (Checking localhost:11434)" : "Not Installed")}</span>
    </div>
    <span class="preflight-badge ${olHealthy ? 'healthy' : (olInstalled ? 'warning' : 'error')}">
      ${olHealthy ? 'Online' : (olInstalled ? 'Standby' : 'Missing')}
    </span>
  `;
  preflightStatusItems.appendChild(olItem);

  if (data.cloud) {
    const cloudItem = document.createElement("div");
    cloudItem.className = "preflight-item";
    const cloudReady = Boolean(data.cloud.has_cloud_chat);
    const zkCount = Array.isArray(data.cloud.zero_key_providers) ? data.cloud.zero_key_providers.length : 0;
    const cloudDetail = !data.cloud.internet_enabled
      ? "Offline Air-Gap Mode active"
      : `${zkCount} built-in zero-key provider${zkCount === 1 ? "" : "s"} available`;
    cloudItem.innerHTML = `
      <div class="preflight-item-info">
        <span class="preflight-item-title">Zero-Key Cloud Fallback</span>
        <span class="preflight-item-detail">${escapeHtml(cloudDetail)}</span>
      </div>
      <span class="preflight-badge ${cloudReady ? 'healthy' : 'warning'}">
        ${cloudReady ? 'Ready' : 'Offline'}
      </span>
    `;
    preflightStatusItems.appendChild(cloudItem);
  }

  if (data.hardware) {
    const hwItem = document.createElement("div");
    hwItem.className = "preflight-item";
    const gpuName = data.hardware.gpus && data.hardware.gpus.length ? data.hardware.gpus[0] : "Graphics Adapter";
    hwItem.innerHTML = `
      <div class="preflight-item-info">
        <span class="preflight-item-title">System & Hardware</span>
        <span class="preflight-item-detail">${escapeHtml(data.hardware.cpu || 'CPU')} &bull; ${escapeHtml(gpuName)} &bull; ${escapeHtml(String(data.hardware.ram_total_gb || 16))} GB RAM</span>
      </div>
      <span class="preflight-badge healthy">Detected</span>
    `;
    preflightStatusItems.appendChild(hwItem);
  }

  const mdItem = document.createElement("div");
  mdItem.className = "preflight-item";
  const mdCount = (data.models && data.models.count) || 0;
  mdItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Local AI Models</span>
      <span class="preflight-item-detail">${mdCount} model${mdCount === 1 ? '' : 's'} installed</span>
    </div>
    <span class="preflight-badge ${mdCount > 0 ? 'healthy' : 'warning'}">
      ${mdCount > 0 ? `${mdCount} Available` : 'None Downloaded'}
    </span>
  `;
  preflightStatusItems.appendChild(mdItem);

  const osGuidance = getOllamaOsGuidance(data);
  const safeDownloadUrl = sanitizeUrl(osGuidance.downloadUrl) || "https://ollama.com/download";

  if (!olInstalled) {
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = `Ollama is required to run local AI models privately on your ${osGuidance.label} device. ${osGuidance.installHint}`;
    const cmdRowHtml = osGuidance.installCommand
      ? `
        <div class="preflight-cmd-row">
          <code id="preflight-ollama-cmd">${escapeHtml(osGuidance.installCommand)}</code>
          <button type="button" class="btn btn-secondary btn-xs" id="btn-preflight-copy-cmd">Copy</button>
        </div>
      `
      : "";
    preflightActionButtons.innerHTML = `
      <a href="${escapeHtml(safeDownloadUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-primary btn-sm">
        ${SVG_ICONS.globe} Download Ollama for ${escapeHtml(osGuidance.label)}
      </a>
      ${cmdRowHtml}
    `;
    document.getElementById("btn-preflight-copy-cmd")?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(osGuidance.installCommand);
        showToast(`Copied ${osGuidance.label} Ollama install command.`, "success");
      } catch {
        showToast(osGuidance.installCommand, "info", "Install Command");
      }
    });
    stopPreflightPolling();
  } else if (!olHealthy) {
    // Ollama is installed but starting/standby: poll automatically and provide manual start trigger
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = "Connecting to Ollama local daemon on 127.0.0.1:11434...";
    preflightActionButtons.innerHTML = `
      <button type="button" class="btn btn-primary btn-sm" id="btn-preflight-boot-ollama">
        ${SVG_ICONS.cpu} Start Ollama Engine Now
      </button>
    `;
    document.getElementById("btn-preflight-boot-ollama")?.addEventListener("click", async () => {
      const btn = document.getElementById("btn-preflight-boot-ollama");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-inline"></span> Starting Ollama...`;
      }
      try {
        const res = await fetch(`${API_BASE}/api/system/preflight`);
        const updated = await res.json();
        if (updated.success) showPreflightModal(updated, true);
      } catch { /* ignore */ }
    });
    startPreflightPolling();
  } else if (mdCount === 0) {
    const rec = data.recommended_first_model || { tag: "llama3.2:3b", name: "llama3.2:3b", size: "2.0 GB", fit_label: "CPU Fit" };
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = `No local models are currently installed. Recommended for your hardware: ${rec.name || rec.tag} (${rec.size || "Compact"}) · ${rec.fit_label || "CPU Fit"}.`;
    preflightActionButtons.innerHTML = `
      <button type="button" class="btn btn-primary btn-sm" id="btn-preflight-pull-llama">
        ${SVG_ICONS.cpu} Download ${escapeHtml(rec.name || rec.tag)} (Recommended)
      </button>
    `;
    document.getElementById("btn-preflight-pull-llama")?.addEventListener("click", () => {
      dismissPreflightModal();
      startModelDownload({
        tag: rec.tag || rec.name || "llama3.2:3b",
        name: rec.name || rec.tag || "llama3.2:3b",
        size: rec.size || "2.0 GB",
        desc: rec.desc || "Hardware-matched local AI model.",
      });
    });
    stopPreflightPolling();
  } else {
    preflightActionBox.classList.add("hidden");
    stopPreflightPolling();
  }

  if (btnDismissPreflight) {
    if (olHealthy || data.ready) {
      btnDismissPreflight.textContent = "Continue to HUGUR Studio";
      btnDismissPreflight.className = "btn btn-primary";
    } else {
      btnDismissPreflight.textContent = "Close";
      btnDismissPreflight.className = "btn btn-secondary";
    }
  }

  if (forceOpen || !preflightDismissed) {
    preflightModal.classList.remove("hidden");
  }
}

onDomReady(() => {
  btnClosePreflight?.addEventListener("click", dismissPreflightModal);
  btnDismissPreflight?.addEventListener("click", dismissPreflightModal);
});

 // "dark" | "light" | "auto"

export function setColorMode(mode, save = true) {
  currentColorMode = mode;
  let effectiveMode = mode;
  if (mode === "auto") {
    effectiveMode = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  const themeMeta = document.querySelector('meta[name="theme-color"]');
  if (effectiveMode === "light") {
    document.documentElement.setAttribute("data-theme", "light");
    if (themeMeta) themeMeta.setAttribute("content", "#ffffff");
    const iconMoon = document.querySelector(".theme-icon.icon-moon");
    const iconSun = document.querySelector(".theme-icon.icon-sun");
    const text = document.getElementById("theme-mode-text");
    if (iconMoon) iconMoon.classList.add("hidden");
    if (iconSun) iconSun.classList.remove("hidden");
    if (text) text.textContent = "Light";
  } else {
    document.documentElement.setAttribute("data-theme", "dark");
    if (themeMeta) themeMeta.setAttribute("content", "#000000");
    const iconMoon = document.querySelector(".theme-icon.icon-moon");
    const iconSun = document.querySelector(".theme-icon.icon-sun");
    const text = document.getElementById("theme-mode-text");
    if (iconMoon) iconMoon.classList.remove("hidden");
    if (iconSun) iconSun.classList.add("hidden");
    if (text) text.textContent = "Dark";
  }

  const radio = document.querySelector(`input[name="setting-color-mode"][value="${mode}"]`);
  if (radio) radio.checked = true;

  invokeTauri("set_window_theme", { dark: effectiveMode !== "light" });

  if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.rehydrateForTheme === "function") {
    window.HugurRichRender.rehydrateForTheme(document);
  }

  if (save) {
    localStorage.setItem("pai_color_mode", mode);
  }
}

let currentMotionMode = "auto"; // "auto" | "reduce" | "full"

export function setMotionMode(mode, save = true) {
  const normalized = (mode === "reduce" || mode === "full" || mode === "auto") ? mode : "auto";
  currentMotionMode = normalized;
  let reduced = false;
  if (normalized === "reduce") {
    reduced = true;
  } else if (normalized === "auto") {
    reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  document.documentElement.setAttribute("data-reduced-motion", reduced ? "true" : "false");

  const radio = document.querySelector(`input[name="setting-motion-mode"][value="${normalized}"]`);
  if (radio) radio.checked = true;

  if (save) {
    localStorage.setItem("pai_reduced_motion", normalized);
  }
}

// 11. Settings & Appearance View
export function setupSettings() {
  const btnThemeModeToggle = document.getElementById("btn-theme-mode-toggle");
  if (btnThemeModeToggle && !btnThemeModeToggle._themeWired) {
    btnThemeModeToggle._themeWired = true;
    btnThemeModeToggle.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const isCurrentlyLight = document.documentElement.getAttribute("data-theme") === "light";
      const nextMode = isCurrentlyLight ? "dark" : "light";
      setColorMode(nextMode);
      showToast(`Switched to ${nextMode.toUpperCase()} mode workstation`, "info", "Color Mode Changed");
    });
  }

  document.querySelectorAll('input[name="setting-color-mode"]').forEach((r) => {
    r.addEventListener("change", (e) => {
      setColorMode(e.target.value);
      showToast(`Color mode set to ${e.target.value.toUpperCase()}`, "info");
    });
  });

  document.querySelectorAll('input[name="setting-motion-mode"]').forEach((r) => {
    r.addEventListener("change", (e) => {
      setMotionMode(e.target.value);
      const labels = { auto: "Follow System OS", reduce: "Reduced Motion", full: "Full Motion" };
      showToast(`Motion preference set to ${labels[e.target.value] || e.target.value}`, "info");
    });
  });

  try {
    window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
      if (currentColorMode === "auto") {
        setColorMode("auto", false);
      }
    });
  } catch { /* ignore */ }

  try {
    window.matchMedia("(prefers-reduced-motion: reduce)").addEventListener("change", () => {
      if (currentMotionMode === "auto") {
        setMotionMode("auto", false);
      }
    });
  } catch { /* ignore */ }

  function persistTypographySettings(toastMessage) {
    const font = settingFontFamily ? settingFontFamily.value : "jetbrains";
    const size = settingFontSize ? settingFontSize.value : "13px";
    applySettings({ font, size });
    try {
      localStorage.setItem("pai_settings", JSON.stringify({ font, size }));
    } catch { /* ignore */ }
    if (toastMessage) {
      showToast(toastMessage, "info", "Appearance");
    }
  }

  settingFontFamily?.addEventListener("change", () => {
    const label = settingFontFamily.options?.[settingFontFamily.selectedIndex]?.textContent?.split("(")[0]?.trim() || settingFontFamily.value;
    persistTypographySettings(`Editor typography set to ${label}`);
  });

  settingFontSize?.addEventListener("change", () => {
    const label = settingFontSize.options?.[settingFontSize.selectedIndex]?.textContent?.split("(")[0]?.trim() || "Medium";
    persistTypographySettings(`Font size set to ${label}`);
  });

  document.getElementById("setting-notify-complete")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target && e.target.checked);
    try {
      localStorage.setItem("pai_notify_complete", enabled ? "true" : "false");
    } catch { /* ignore */ }
    showToast(
      enabled
        ? "Desktop notifications enabled for completed background tasks"
        : "Desktop notifications disabled",
      "info",
      "Desktop Notifications"
    );
  });

  const resetModal = document.getElementById("settings-reset-confirm-modal");
  const resetScopeAppearance = document.getElementById("reset-scope-appearance");
  const resetScopeTitleGeneration = document.getElementById("reset-scope-title-generation");
  const resetScopeAudio = document.getElementById("reset-scope-audio");
  const resetScopeLifecycle = document.getElementById("reset-scope-lifecycle");
  const btnCloseResetModal = document.getElementById("btn-close-settings-reset-modal");
  const btnCancelResetModal = document.getElementById("btn-cancel-settings-reset");
  const btnConfirmResetModal = document.getElementById("btn-confirm-settings-reset");

  function syncSettingsResetConfirmState() {
    if (!btnConfirmResetModal) return;
    const anyChecked = Boolean(
      resetScopeAppearance?.checked ||
      resetScopeTitleGeneration?.checked ||
      resetScopeAudio?.checked ||
      resetScopeLifecycle?.checked
    );
    btnConfirmResetModal.disabled = !anyChecked;
  }

  function openSettingsResetModal() {
    if (!resetModal) return;
    if (resetScopeAppearance) resetScopeAppearance.checked = true;
    if (resetScopeTitleGeneration) resetScopeTitleGeneration.checked = false;
    if (resetScopeAudio) resetScopeAudio.checked = false;
    if (resetScopeLifecycle) resetScopeLifecycle.checked = false;
    syncSettingsResetConfirmState();
    resetModal.classList.remove("hidden");
    resetModal.style.display = "flex";
  }

  function closeSettingsResetModal() {
    if (!resetModal) return;
    if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
      _modalA11yController.closeModal(resetModal);
      return;
    }
    resetModal.classList.add("hidden");
    resetModal.style.display = "none";
  }

  registerUiActionHandlers({ _closeSettingsResetModal: closeSettingsResetModal });

  [resetScopeAppearance, resetScopeTitleGeneration, resetScopeAudio, resetScopeLifecycle].forEach((chk) => {
    chk?.addEventListener("change", syncSettingsResetConfirmState);
  });

  btnResetSettings?.addEventListener("click", openSettingsResetModal);
  btnCloseResetModal?.addEventListener("click", closeSettingsResetModal);
  btnCancelResetModal?.addEventListener("click", closeSettingsResetModal);
  resetModal?.addEventListener("click", (e) => {
    if (e.target === resetModal) closeSettingsResetModal();
  });

  btnConfirmResetModal?.addEventListener("click", () => {
    const resetAppearance = Boolean(resetScopeAppearance?.checked);
    const resetTitleGeneration = Boolean(resetScopeTitleGeneration?.checked);
    const resetAudio = Boolean(resetScopeAudio?.checked);
    const resetLifecycle = Boolean(resetScopeLifecycle?.checked);
    const resetGroups = [];

    if (resetAppearance) {
      if (settingFontFamily) settingFontFamily.value = "jetbrains";
      if (settingFontSize) settingFontSize.value = "13px";
      setColorMode("dark", false);
      setMotionMode("auto", false);
      applySettings({ font: "jetbrains", size: "13px" });
      try {
        localStorage.removeItem("pai_settings");
        localStorage.removeItem("pai_color_mode");
        localStorage.removeItem("pai_reduced_motion");
      } catch { /* ignore */ }
      resetGroups.push("Appearance & Developer Fonts");
    }

    if (resetTitleGeneration) {
      if (typeof setAutoTitleEnabled === "function") setAutoTitleEnabled(true);
      if (typeof setTitleGenerationModel === "function") setTitleGenerationModel("");
      resetGroups.push("Title Generation");
    }

    if (resetAudio) {
      try {
        localStorage.removeItem(AUDIO_SETTINGS_STORAGE_KEY);
      } catch { /* ignore */ }
      syncAudioSettingsControls(DEFAULT_AUDIO_SETTINGS);
      resetGroups.push("Audio & Voice");
    }

    if (resetLifecycle) {
      try {
        localStorage.setItem("pai_close_behavior", "tray");
        localStorage.setItem("pai_notify_complete", "true");
        localStorage.removeItem(TEMP_CHAT_DEFAULT_KEY);
      } catch { /* ignore */ }
      const trayRadio = document.querySelector('input[name="setting-close-behavior"][value="tray"]');
      if (trayRadio) trayRadio.checked = true;
      invokeTauri("set_close_behavior", { toTray: true });
      const chkNotifyReset = document.getElementById("setting-notify-complete");
      if (chkNotifyReset) chkNotifyReset.checked = true;
      const chkTempReset = document.getElementById("setting-temp-chat-default");
      if (chkTempReset) chkTempReset.checked = false;
      resetGroups.push("Lifecycle & Chat Privacy");
    }

    closeSettingsResetModal();
    if (resetGroups.length > 0) {
      showToast(`Reset ${resetGroups.join(", ")} to defaults`, "info", "Settings Reset");
    }
  });

  // Settings Category Tabs & Cross-Category Search
  setupSettingsCategoryNavigation();

  document.getElementById("setting-auto-generate-titles")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target && e.target.checked);
    setAutoTitleEnabled(enabled);
  });

  document.getElementById("setting-title-generation-model")?.addEventListener("change", (e) => {
    setTitleGenerationModel(e.target ? e.target.value : "");
  });

  document.getElementById("setting-temp-chat-default")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target && e.target.checked);
    try {
      localStorage.setItem(TEMP_CHAT_DEFAULT_KEY, enabled ? "true" : "false");
    } catch { /* ignore */ }
    showToast(
      enabled
        ? "New sessions will open in Temporary Chat mode by default"
        : "Temporary Chat by Default disabled",
      "info",
      "Chat Privacy"
    );
  });

  // Real-time listener on close behavior radio buttons
  document.querySelectorAll('input[name="setting-close-behavior"]').forEach(radio => {
    radio.addEventListener("change", (e) => {
      const val = e.target.value;
      localStorage.setItem("pai_close_behavior", val);
      invokeTauri("set_close_behavior", { toTray: val === "tray" });
      if (val === "tray") {
        showToast("Window will minimize to System Tray on close", "info", "Background Execution");
      } else {
        showToast("Window will quit HUGUR Studio completely on close", "info", "Exit Mode");
      }
    });
  });

  document.getElementById("btn-refresh-diagnostics")?.addEventListener("click", () => {
    loadDoctorTelemetry({ fresh: true });
    refreshRuntimeDiagnostics({ includeCounts: true });
    showToast("System diagnostics refreshed!", "info");
  });

  // Labs & Optional Modules opt-in toggles (off by default in localStorage)
  const applyLabsVisibility = () => {
    const hmOn = isLabEnabled("humanizer");
    const ftOn = isLabEnabled("finetune");

    const chkHm = document.getElementById("setting-lab-humanizer");
    const chkFt = document.getElementById("setting-lab-finetune");
    const btnHm = document.getElementById("btn-launch-lab-humanizer");
    const btnFt = document.getElementById("btn-launch-lab-finetune");
    const ftCard = document.getElementById("finetune-lab-card");

    if (chkHm) {
      chkHm.checked = hmOn;
      const hmLabel = chkHm.closest(".toggle-pill")?.querySelector(".toggle-text");
      if (hmLabel) hmLabel.textContent = hmOn ? "Enabled" : "Off";
    }
    if (chkFt) {
      chkFt.checked = ftOn;
      const ftLabel = chkFt.closest(".toggle-pill")?.querySelector(".toggle-text");
      if (ftLabel) ftLabel.textContent = ftOn ? "Enabled" : "Off";
    }
    if (btnHm) btnHm.classList.toggle("hidden", !hmOn);
    if (btnFt) btnFt.classList.toggle("hidden", !ftOn);
    if (ftCard) ftCard.classList.toggle("hidden", !ftOn);
  };

  applyLabsVisibility();

  document.getElementById("setting-lab-humanizer")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target.checked);
    localStorage.setItem("hugur_lab_humanizer", enabled ? "true" : "false");
    applyLabsVisibility();
    showToast(
      enabled ? "Humanizer & AI Detector enabled. Click 'Open Humanizer' to launch." : "Humanizer & AI Detector disabled.",
      "info",
      "Labs Module"
    );
  });

  document.getElementById("setting-lab-finetune")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target.checked);
    localStorage.setItem("hugur_lab_finetune", enabled ? "true" : "false");
    applyLabsVisibility();
    if (enabled && typeof uiActionHandlers._refreshFineTuneStatus === "function") {
      uiActionHandlers._refreshFineTuneStatus();
    }
    showToast(
      enabled ? "Local Fine-Tune Lab enabled in Model Manager." : "Local Fine-Tune Lab hidden from Model Manager.",
      "info",
      "Labs Module"
    );
  });

  document.getElementById("btn-launch-lab-humanizer")?.addEventListener("click", () => {
    switchTab("humanizer");
  });

  document.getElementById("btn-launch-lab-finetune")?.addEventListener("click", () => {
    switchTab("models");
    setTimeout(() => {
      document.getElementById("finetune-lab-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 80);
  });

  document.getElementById("btn-open-preflight-modal")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${API_BASE}/api/system/preflight`);
      const data = await res.json();
      if (data && data.success) {
        showPreflightModal(data, true);
      } else {
        showToast("Unable to load system preflight diagnostics.", "error");
      }
    } catch (err) {
      showToast(`Preflight check failed: ${err.message}`, "error");
    }
  });

  document.getElementById("btn-view-live-logs")?.addEventListener("click", () => {
    openDeveloperLogDrawer();
  });

  document.getElementById("btn-export-diagnostics")?.addEventListener("click", () => {
    exportDiagnosticsBundle();
  });

  document.getElementById("btn-copy-diagnostics-summary")?.addEventListener("click", () => {
    copyDiagnosticsSummary();
  });

  document.getElementById("btn-report-issue")?.addEventListener("click", () => {
    openReportIssuePage();
  });
}

export function applySettings(cfg) {
  // Fonts
  document.body.classList.remove("font-jetbrains", "font-fira", "font-cascadia", "font-consolas", "font-inter");
  document.body.classList.add(`font-${cfg.font || 'jetbrains'}`);

  if (cfg.size) {
    const sizeMap = {
      "12px": "12px",
      "13px": "13.5px",
      "14px": "15px",
      "16px": "17px",
      small: "12px",
      medium: "13.5px",
      large: "15px",
      xlarge: "17px",
    };
    const rawSize = String(cfg.size).trim().toLowerCase();
    const resolvedEditorSize = sizeMap[rawSize] || cfg.size;
    const chatSizeMap = {
      "12px": "13px",
      "13px": "14px",
      "14px": "16px",
      "16px": "18px",
      small: "13px",
      medium: "14px",
      large: "16px",
      xlarge: "18px",
    };
    const resolvedChatSize = chatSizeMap[rawSize] || resolvedEditorSize;
    document.documentElement.style.setProperty("--font-mono-size", resolvedEditorSize);
    document.documentElement.style.setProperty("--app-chat-font-size", resolvedChatSize);
    if (codeEditorTextarea) {
      codeEditorTextarea.style.fontSize = resolvedEditorSize;
      codeEditorTextarea.style.lineHeight = "1.55";
    }
  }

  // Strip any legacy multi-color themes; only pure monochrome Dark/Light mode applies
  document.body.classList.remove("theme-pai-cyber", "theme-electric-cyan", "theme-neon-purple", "theme-monokai-matrix");
}

export function applyStoredSettings() {
  try {
    document.body.classList.remove("theme-pai-cyber", "theme-electric-cyan", "theme-neon-purple", "theme-monokai-matrix");
    const savedColorMode = localStorage.getItem("pai_color_mode") || "dark";
    setColorMode(savedColorMode, false);

    const savedMotionMode = localStorage.getItem("pai_reduced_motion") || "auto";
    setMotionMode(savedMotionMode, false);

    const stored = localStorage.getItem("pai_settings");
    if (stored) {
      const cfg = JSON.parse(stored);
      applySettings(cfg);
      if (settingFontFamily) settingFontFamily.value = cfg.font || "jetbrains";
      if (settingFontSize) settingFontSize.value = cfg.size || "13px";
    }

    const savedCloseBehavior = localStorage.getItem("pai_close_behavior") || "tray";
    const radioClose = document.querySelector(`input[name="setting-close-behavior"][value="${savedCloseBehavior}"]`);
    if (radioClose) radioClose.checked = true;
    invokeTauri("set_close_behavior", { toTray: savedCloseBehavior === "tray" });

    const savedNotify = localStorage.getItem("pai_notify_complete") !== "false";
    const chkNotify = document.getElementById("setting-notify-complete");
    if (chkNotify) chkNotify.checked = savedNotify;

    const savedTempDefault = localStorage.getItem(TEMP_CHAT_DEFAULT_KEY) === "true";
    const chkTempDefault = document.getElementById("setting-temp-chat-default");
    if (chkTempDefault) chkTempDefault.checked = savedTempDefault;

    setAutoTitleEnabled(isAutoTitleEnabled());
    populateTitleGenerationModelSelectors(typeof availableModels !== "undefined" ? availableModels : []);
    setTitleGenerationModel(getTitleGenerationModel());
  } catch (e) {
    console.warn("Could not read stored settings:", e);
  }
}

// Runtime Diagnostics Console & Server Health Heartbeat
export const HUGUR_REPORT_ISSUE_URL = "https://github.com/hirushasuhan/Project-HUGUR/issues/new/choose";

let _diagConsoleInitialized = false;
let _diagActiveSubTab = "sidecars";
let _diagTabsController = null;
let _diagRequestInFlight = false;
let _settingsHealthMenusInitialized = false;

export function _diagCreateCell(text, className) {
  const td = document.createElement("td");
  if (className) td.className = className;
  td.textContent = text == null ? "" : String(text);
  return td;
}

export function renderDiagnosticsTableError(tbodyId, colSpan, subject, err, onRetry, panelKey) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  tbody.replaceChildren();
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = colSpan;
  td.className = "runtime-diag-error-cell";
  tr.appendChild(td);
  tbody.appendChild(tr);
  const errDetail = err && typeof err === "object" && err.message ? err.message : String(err || "");
  renderPanelErrorState(td, {
    message: formatPanelErrorMessage(subject, errDetail),
    onRetry,
    panelKey,
  });
}

export function renderSidecarsTable(data) {
  const tbody = document.getElementById("diag-sidecars-tbody");
  const tabBtn = document.getElementById("diag-tab-sidecars");
  const sidecarRows = [];

  if (data && typeof data === "object") {
    const llamaAvail = Boolean(data.llama_cpp_available);
    const llamaRunning = Boolean(data.llama_cpp_running);
    sidecarRows.push({
      name: "llama-server",
      status: llamaRunning ? "RUNNING" : llamaAvail ? "READY" : "NOT INSTALLED",
      statusClass: llamaRunning ? "diag-status-ok" : llamaAvail ? "diag-level-info" : "diag-level-debug",
      details: `Binary: ${llamaAvail ? "Installed" : "Missing"} · Installed GGUF models: ${Array.isArray(data.installed_gguf) ? data.installed_gguf.length : 0}`,
    });

    const sdAvail = Boolean(data.sd_cpp_available);
    sidecarRows.push({
      name: "sd-cli",
      status: sdAvail ? "READY" : "NOT INSTALLED",
      statusClass: sdAvail ? "diag-status-ok" : "diag-level-debug",
      details: `Binary: ${sdAvail ? "Installed" : "Missing"} · Local image models: ${Array.isArray(data.installed_local_image) ? data.installed_local_image.length : 0}`,
    });

    const fit = data.hardware_fit || {};
    Object.entries(fit).forEach(([modelKey, info]) => {
      if (!info || typeof info !== "object") return;
      const canRun = Boolean(info.can_run || info.fits);
      sidecarRows.push({
        name: modelKey,
        status: canRun ? "FIT" : "CONSTRAINED",
        statusClass: canRun ? "diag-status-ok" : "diag-status-warn",
        details: info.reason || info.summary || `Est. RAM/VRAM: ${info.required_gb ?? "?"} GB`,
      });
    });
  }

  const activeCount = sidecarRows.filter((r) => r.name === "llama-server" || r.name === "sd-cli").length;
  if (tabBtn) tabBtn.textContent = `Sidecars (${activeCount})`;

  if (!tbody) return;
  tbody.replaceChildren();
  if (sidecarRows.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 3;
    td.className = "runtime-diag-empty";
    td.textContent = "No sidecar telemetry available.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  sidecarRows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.appendChild(_diagCreateCell(row.name, "col-source"));
    tr.appendChild(_diagCreateCell(row.status, `col-level ${row.statusClass}`));
    tr.appendChild(_diagCreateCell(row.details, "col-msg"));
    tbody.appendChild(tr);
  });
}

export function renderRecentTracesTable(spans) {
  const tbody = document.getElementById("diag-traces-tbody");
  const tabBtn = document.getElementById("diag-tab-traces");
  const rows = Array.isArray(spans) ? spans : [];
  if (tabBtn) tabBtn.textContent = `Recent Traces (${rows.length})`;
  if (!tbody) return;
  tbody.replaceChildren();

  if (rows.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 5;
    td.className = "runtime-diag-empty";
    td.textContent = "No recent execution traces recorded yet.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  rows.forEach((sp) => {
    const tr = document.createElement("tr");
    let tsLabel = "--:--:--";
    if (typeof sp.started_at === "number" && sp.started_at > 0) {
      const d = new Date(sp.started_at * 1000);
      tsLabel = d.toTimeString().split(" ")[0];
    }
    const status = String(sp.status || "ok").toUpperCase();
    const statusClass = status === "ERROR" ? "col-level diag-status-err" : "col-level diag-status-ok";
    const dur = typeof sp.duration_s === "number" ? `${Math.round(sp.duration_s * 1000)}ms` : "--";
    const spanDesc = `${sp.name || "agent.run"} (${dur})${sp.tool_name ? ` · tool=${sp.tool_name}` : ""}`;
    tr.appendChild(_diagCreateCell(tsLabel, "col-time"));
    tr.appendChild(_diagCreateCell(status, statusClass));
    tr.appendChild(_diagCreateCell(sp.capability_id || sp.span_type || "general", "col-source"));
    tr.appendChild(_diagCreateCell(sp.model_id || sp.provider || "--", "col-source"));
    tr.appendChild(_diagCreateCell(spanDesc, "col-msg"));
    tbody.appendChild(tr);
  });
}

export async function fetchRuntimeSidecars() {
  const res = await fetch(`${API_BASE}/api/system/sidecars`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  renderSidecarsTable(data);
}

export async function fetchRuntimeTraces() {
  const res = await fetch(`${API_BASE}/api/traces/recent`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  renderRecentTracesTable(data.spans || []);
}

export async function retryRuntimeDiagnosticsPanel(panel) {
  if (panel === "traces") {
    try {
      await fetchRuntimeTraces();
    } catch (err) {
      renderDiagnosticsTableError(
        "diag-traces-tbody",
        5,
        "recent execution traces",
        err,
        () => retryRuntimeDiagnosticsPanel("traces"),
        "runtime-diag-traces"
      );
    }
    return;
  }
  try {
    await fetchRuntimeSidecars();
  } catch (err) {
    renderDiagnosticsTableError(
      "diag-sidecars-tbody",
      3,
      "local sidecars status",
      err,
      () => retryRuntimeDiagnosticsPanel("sidecars"),
      "runtime-diag-sidecars"
    );
  }
}

export async function refreshRuntimeDiagnostics(options = {}) {
  if (_diagRequestInFlight) return;
  _diagRequestInFlight = true;
  try {
    const includeCounts = Boolean(options.includeCounts);
    if (includeCounts) {
      const [sidecarResult, traceResult] = await Promise.allSettled([
        fetchRuntimeSidecars(),
        fetchRuntimeTraces(),
      ]);
      if (sidecarResult.status === "rejected") {
        renderDiagnosticsTableError(
          "diag-sidecars-tbody",
          3,
          "local sidecars status",
          sidecarResult.reason,
          () => retryRuntimeDiagnosticsPanel("sidecars"),
          "runtime-diag-sidecars"
        );
      }
      if (traceResult.status === "rejected") {
        renderDiagnosticsTableError(
          "diag-traces-tbody",
          5,
          "recent execution traces",
          traceResult.reason,
          () => retryRuntimeDiagnosticsPanel("traces"),
          "runtime-diag-traces"
        );
      }
    } else if (_diagActiveSubTab === "traces") {
      try {
        await fetchRuntimeTraces();
      } catch (err) {
        renderDiagnosticsTableError(
          "diag-traces-tbody",
          5,
          "recent execution traces",
          err,
          () => retryRuntimeDiagnosticsPanel("traces"),
          "runtime-diag-traces"
        );
      }
    } else {
      try {
        await fetchRuntimeSidecars();
      } catch (err) {
        renderDiagnosticsTableError(
          "diag-sidecars-tbody",
          3,
          "local sidecars status",
          err,
          () => retryRuntimeDiagnosticsPanel("sidecars"),
          "runtime-diag-sidecars"
        );
      }
    }
  } finally {
    _diagRequestInFlight = false;
  }
}

export function switchRuntimeDiagSubTab(subTab) {
  _diagActiveSubTab = subTab === "traces" ? "traces" : "sidecars";
  if (_diagTabsController) {
    _diagTabsController.sync(_diagActiveSubTab);
  } else {
    document.querySelectorAll(".runtime-diag-tab").forEach((btn) => {
      const active = btn.getAttribute("data-diag-tab") === _diagActiveSubTab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.setAttribute("tabindex", active ? "0" : "-1");
    });
    ["sidecars", "traces"].forEach((key) => {
      const panel = document.getElementById(`diag-panel-${key}`);
      if (panel) panel.classList.toggle("hidden", key !== _diagActiveSubTab);
    });
  }
  refreshRuntimeDiagnostics({ includeCounts: false });
}

export function setupSettingsHealthMenus() {
  if (_settingsHealthMenusInitialized) return;
  const menuSpecs = [
    {
      trigger: document.getElementById("btn-export-diagnostics-menu"),
      menu: document.getElementById("settings-export-diagnostics-menu"),
    },
    {
      trigger: document.getElementById("btn-health-tools-menu"),
      menu: document.getElementById("settings-health-tools-menu"),
    },
  ].filter((spec) => spec.trigger && spec.menu);

  if (menuSpecs.length === 0) return;
  _settingsHealthMenusInitialized = true;

  const closeAllMenus = ({ exceptMenu = null, restoreFocusTrigger = null } = {}) => {
    menuSpecs.forEach(({ trigger, menu }) => {
      if (menu === exceptMenu) return;
      menu.classList.add("hidden");
      trigger.setAttribute("aria-expanded", "false");
    });
    if (restoreFocusTrigger && typeof restoreFocusTrigger.focus === "function") {
      restoreFocusTrigger.focus();
    }
  };

  menuSpecs.forEach(({ trigger, menu }) => {
    const isMenuOpen = () => !menu.classList.contains("hidden");
    let controller = null;

    const openMenu = ({ focusMode = "first" } = {}) => {
      closeAllMenus({ exceptMenu: menu });
      menu.classList.remove("hidden");
      trigger.setAttribute("aria-expanded", "true");
      if (controller) {
        controller.syncRovingTabindex();
        if (focusMode === "last") {
          controller.focusLastItem();
        } else if (focusMode === "first") {
          controller.focusFirstItem();
        }
      }
    };

    const closeMenu = ({ restoreFocus = false } = {}) => {
      menu.classList.add("hidden");
      trigger.setAttribute("aria-expanded", "false");
      if (restoreFocus && typeof trigger.focus === "function") {
        trigger.focus();
      }
    };

    if (
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createCompositeMenuController === "function"
    ) {
      controller = window.HugurKeyboardMenu.createCompositeMenuController({
        trigger,
        menu,
        itemSelector: '[role="menuitem"]',
        isOpen: isMenuOpen,
        closeOnTab: true,
        onOpenMenu: ({ focusMode } = {}) => {
          openMenu({ focusMode: focusMode || "first" });
        },
        onCloseMenu: ({ restoreFocus = false } = {}) => {
          closeMenu({ restoreFocus });
        },
        onActivateItem: (itemEl) => {
          closeMenu({ restoreFocus: false });
          itemEl.click();
        },
      });
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      if (isMenuOpen()) {
        closeMenu({ restoreFocus: false });
      } else {
        openMenu({ focusMode: "none" });
      }
    });

    menu.addEventListener("click", (e) => {
      const item = e.target && typeof e.target.closest === "function"
        ? e.target.closest('[role="menuitem"]')
        : null;
      if (item) {
        closeMenu({ restoreFocus: false });
      }
    });
  });

  document.addEventListener("click", (e) => {
    const insideAny = menuSpecs.some(
      ({ trigger, menu }) => menu.contains(e.target) || trigger.contains(e.target)
    );
    if (!insideAny) {
      closeAllMenus();
    }
  });
}

export function initRuntimeDiagnosticsConsole() {
  if (_diagConsoleInitialized) return;
  _diagConsoleInitialized = true;

  setupSettingsHealthMenus();

  if (typeof AriaTabController !== "undefined" && AriaTabController && typeof AriaTabController.createTablist === "function") {
    _diagTabsController = AriaTabController.createTablist({
      container: ".runtime-diag-tabs",
      tabSelector: ".runtime-diag-tab",
      idPrefix: "diag-tab",
      label: "Runtime Diagnostics Views",
      getKey: (btn) => btn.getAttribute("data-diag-tab"),
      getPanel: (key) => document.getElementById(`diag-panel-${key}`),
      onSelect: (key) => {
        _diagActiveSubTab = key === "traces" ? "traces" : "sidecars";
        refreshRuntimeDiagnostics({ includeCounts: false });
      },
    });
  } else {
    document.querySelectorAll(".runtime-diag-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchRuntimeDiagSubTab(btn.getAttribute("data-diag-tab") || "sidecars");
      });
    });
  }

  const btnDiagRefresh = document.getElementById("btn-diag-refresh");
  if (btnDiagRefresh) {
    btnDiagRefresh.addEventListener("click", () => {
      refreshRuntimeDiagnostics({ includeCounts: true });
    });
  }

  const btnExportJson = document.getElementById("btn-export-diagnostics-json");
  if (btnExportJson) {
    btnExportJson.addEventListener("click", async () => {
      btnExportJson.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/diagnostics/bundle?format=json`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload = await res.json();
        const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
        const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `hugur-diagnostics-${stamp}.json`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast("Redacted diagnostics JSON snapshot downloaded.", "success", "Diagnostics Exported");
      } catch (err) {
        showToast(`Diagnostics export failed: ${err.message}`, "error");
      } finally {
        btnExportJson.disabled = false;
      }
    });
  }
}

export function navigateToSettingsDiagnostics() {
  switchTab("settings");
  if (typeof switchSettingsCategoryTab === "function") {
    switchSettingsCategoryTab("updates");
  }
  const card = document.getElementById("settings-system-health-card");
  if (card && typeof card.scrollIntoView === "function") {
    requestAnimationFrame(() => {
      card.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
}

const SETTINGS_ACTIVE_TAB_STORAGE_KEY = "pai_settings_active_tab";
const SETTINGS_VALID_TABS = ["general", "voice", "integrations", "updates"];
let _settingsTabsController = null;
let _settingsActiveCategory = "general";

export function switchSettingsCategoryTab(categoryKey, opts = {}) {
  const normalized = SETTINGS_VALID_TABS.includes(categoryKey) ? categoryKey : "general";
  _settingsActiveCategory = normalized;
  try {
    sessionStorage.setItem(SETTINGS_ACTIVE_TAB_STORAGE_KEY, normalized);
  } catch { /* ignore */ }

  const searchInput = document.getElementById("settings-search-input");
  if (searchInput && searchInput.value) {
    searchInput.value = "";
    applySettingsSearchFilter("");
  }

  if (_settingsTabsController) {
    _settingsTabsController.sync(normalized);
  } else {
    document.querySelectorAll(".settings-category-tab").forEach((btn) => {
      const isSelected = btn.getAttribute("data-settings-tab") === normalized;
      btn.classList.toggle("active", isSelected);
      btn.setAttribute("aria-selected", isSelected ? "true" : "false");
      btn.setAttribute("tabindex", isSelected ? "0" : "-1");
    });
    document.querySelectorAll(".settings-tab-panel").forEach((panel) => {
      const isSelected = panel.getAttribute("data-settings-panel") === normalized;
      panel.classList.toggle("hidden", !isSelected);
    });
  }

  if (opts.focus) {
    document.getElementById(`settings-tab-${normalized}`)?.focus();
  }
  return normalized;
}

registerUiActionHandlers({ switchSettingsCategoryTab });

function applySettingsSearchFilter(rawQuery) {
  const trimmedQuery = String(rawQuery || "").trim();
  const query = trimmedQuery.toLowerCase();
  const clearBtn = document.getElementById("btn-clear-settings-search");
  const emptyState = document.getElementById("settings-search-empty");
  const emptyTitle = document.getElementById("settings-search-empty-title");
  const resultsBar = document.getElementById("settings-search-results-bar");
  const resultsSummary = document.getElementById("settings-search-results-summary");
  const statusEl = document.getElementById("settings-search-status");
  const tabs = Array.from(document.querySelectorAll("#settings-category-tabs .settings-category-tab"));
  const panels = Array.from(document.querySelectorAll("#settings-content-pane .settings-tab-panel"));
  const cards = Array.from(document.querySelectorAll("#settings-content-pane [data-settings-card]"));

  if (clearBtn) {
    clearBtn.classList.toggle("hidden", !query);
  }

  if (!query) {
    cards.forEach((card) => card.classList.remove("hidden"));
    if (emptyState) emptyState.classList.add("hidden");
    if (resultsBar) resultsBar.classList.add("hidden");
    tabs.forEach((tab) => {
      const badge = tab.querySelector(".settings-tab-match-count");
      if (badge) {
        badge.classList.add("hidden");
        badge.classList.remove("is-zero");
        badge.textContent = "";
      }
    });
    if (_settingsTabsController) {
      _settingsTabsController.sync(_settingsActiveCategory);
    } else {
      tabs.forEach((btn) => {
        const isSelected = btn.getAttribute("data-settings-tab") === _settingsActiveCategory;
        btn.classList.toggle("active", isSelected);
        btn.setAttribute("aria-selected", isSelected ? "true" : "false");
        btn.setAttribute("tabindex", isSelected ? "0" : "-1");
      });
      panels.forEach((panel) => {
        const isSelected = panel.getAttribute("data-settings-panel") === _settingsActiveCategory;
        panel.classList.toggle("hidden", !isSelected);
      });
    }
    if (statusEl) statusEl.textContent = "";
    return;
  }

  let matchCount = 0;
  const countsByCategory = {};
  panels.forEach((panel) => {
    const panelKey = panel.getAttribute("data-settings-panel") || "";
    const panelCards = Array.from(panel.querySelectorAll("[data-settings-card]"));
    let panelMatches = 0;
    panelCards.forEach((card) => {
      const haystack = (card.textContent || "").toLowerCase();
      const matched = haystack.includes(query);
      card.classList.toggle("hidden", !matched);
      if (matched) {
        panelMatches += 1;
        matchCount += 1;
      }
    });
    countsByCategory[panelKey] = panelMatches;
    panel.classList.toggle("hidden", panelMatches === 0);
  });

  tabs.forEach((tab) => {
    const tabKey = tab.getAttribute("data-settings-tab") || "";
    tab.classList.remove("active");
    tab.setAttribute("aria-selected", "false");
    const badge = tab.querySelector(".settings-tab-match-count");
    if (badge) {
      const catCount = countsByCategory[tabKey] || 0;
      badge.textContent = String(catCount);
      badge.classList.remove("hidden");
      badge.classList.toggle("is-zero", catCount === 0);
    }
  });

  if (resultsBar) {
    resultsBar.classList.toggle("hidden", matchCount === 0);
  }
  if (resultsSummary && matchCount > 0) {
    resultsSummary.textContent = `Showing ${matchCount} matching section${matchCount === 1 ? "" : "s"} for "${trimmedQuery}"`;
  }

  if (emptyState) {
    emptyState.classList.toggle("hidden", matchCount > 0);
  }
  if (emptyTitle && matchCount === 0) {
    emptyTitle.textContent = `No settings match "${trimmedQuery}".`;
  }
  if (statusEl) {
    statusEl.textContent = matchCount === 0
      ? `No settings match ${trimmedQuery}.`
      : `Showing ${matchCount} matching settings section${matchCount === 1 ? "" : "s"}.`;
  }
}

function setupSettingsCategoryNavigation() {
  const tablist = document.getElementById("settings-category-tabs");
  if (!tablist || tablist._settingsNavWired) return;
  tablist._settingsNavWired = true;

  let savedTab = "general";
  try {
    const stored = sessionStorage.getItem(SETTINGS_ACTIVE_TAB_STORAGE_KEY);
    if (stored && SETTINGS_VALID_TABS.includes(stored)) {
      savedTab = stored;
    }
  } catch { /* ignore */ }
  _settingsActiveCategory = savedTab;

  if (typeof AriaTabController !== "undefined" && AriaTabController && typeof AriaTabController.createTablist === "function") {
    _settingsTabsController = AriaTabController.createTablist({
      container: "#settings-category-tabs",
      tabSelector: ".settings-category-tab",
      idPrefix: "settings-tab",
      label: "Settings categories",
      orientation: "vertical",
      getKey: (btn) => btn.getAttribute("data-settings-tab"),
      getPanel: (key) => document.getElementById(`settings-panel-${key}`),
      onSelect: (key) => {
        _settingsActiveCategory = SETTINGS_VALID_TABS.includes(key) ? key : "general";
        try {
          sessionStorage.setItem(SETTINGS_ACTIVE_TAB_STORAGE_KEY, _settingsActiveCategory);
        } catch { /* ignore */ }
        const searchInput = document.getElementById("settings-search-input");
        if (searchInput && searchInput.value) {
          searchInput.value = "";
          applySettingsSearchFilter("");
        }
      },
    });
    if (_settingsTabsController) {
      _settingsTabsController.sync(savedTab);
    }
  } else {
    document.querySelectorAll(".settings-category-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchSettingsCategoryTab(btn.getAttribute("data-settings-tab") || "general");
      });
    });
    switchSettingsCategoryTab(savedTab);
  }

  const searchInput = document.getElementById("settings-search-input");
  const clearBtn = document.getElementById("btn-clear-settings-search");
  const clearBarBtn = document.getElementById("btn-clear-settings-search-bar");
  const resetEmptyBtn = document.getElementById("btn-reset-settings-search");

  const clearSettingsSearch = () => {
    if (searchInput) {
      searchInput.value = "";
      searchInput.focus();
    }
    applySettingsSearchFilter("");
  };

  searchInput?.addEventListener("input", (e) => {
    applySettingsSearchFilter(e.target ? e.target.value : "");
  });
  searchInput?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && searchInput.value) {
      e.preventDefault();
      searchInput.value = "";
      applySettingsSearchFilter("");
    }
  });
  clearBtn?.addEventListener("click", clearSettingsSearch);
  clearBarBtn?.addEventListener("click", clearSettingsSearch);
  resetEmptyBtn?.addEventListener("click", clearSettingsSearch);
}

// Server Health Heartbeat
export function applyHealthStatusPayload(data) {
  if (!data || typeof data !== "object") return false;
  const bridgeOk = data.bridge_ok !== false;
  const ollamaOnline = data.ollama_online !== undefined
    ? Boolean(data.ollama_online)
    : undefined;
  const effectiveStatus = data.engine_status || data.status || (ollamaOnline ? "ready" : "degraded");

  BridgeConnectionStore.setStatus({
    bridgeOk,
    ollamaOnline,
    status: effectiveStatus,
  });

  if (data.version) {
    updateActiveVersionDisplay(data.version);
  }
  if (data.internet_enabled !== undefined || data.factcheck_enabled !== undefined) {
    const isOnline = data.internet_enabled !== undefined
      ? Boolean(data.internet_enabled)
      : Boolean(toggleInternet && toggleInternet.checked);
    const isFactcheck = data.factcheck_enabled !== undefined
      ? Boolean(isOnline && data.factcheck_enabled)
      : Boolean(isOnline && toggleFactcheck && toggleFactcheck.checked);
    const internetChanged = Boolean(toggleInternet && toggleInternet.checked !== isOnline);
    const factcheckChanged = Boolean(toggleFactcheck && toggleFactcheck.checked !== isFactcheck);
    if (toggleInternet) toggleInternet.checked = isOnline;
    if (toggleFactcheck) toggleFactcheck.checked = isFactcheck;
    if (internetChanged || factcheckChanged) {
      updateInternetUIState(isOnline, data.active_model, isFactcheck);
    } else {
      updateComposerPrivacyBar(isOnline, isFactcheck);
    }
  }
  if (data.memory_enabled !== undefined && typeof syncMemoryToggleUI === "function") {
    syncMemoryToggleUI(Boolean(data.memory_enabled));
  }
  return bridgeOk;
}

export async function checkServerHealth({ manual = false, statusPayload = null } = {}) {
  if (!manual && statusPayload && typeof statusPayload === "object") {
    return applyHealthStatusPayload(statusPayload);
  }

  const res = await fetchBridgeJson("/api/status", {
    timeoutMs: manual ? 3000 : 2500,
    skipHealthSync: true,
  });

  if (!res.ok || !res.data) {
    BridgeConnectionStore.markOffline(res.message || "The local HUGUR bridge is unreachable.");
    return false;
  }

  return applyHealthStatusPayload(res.data);
}

// Cross-module state setters
export function __set_currentColorMode(next) {
  currentColorMode = next;
  return currentColorMode;
}
