// HUGUR Studio ES Module: settings/updater_controller.js
import { isSessionGenerating } from "../chat/bulk_select.js";
import {
  __set_lastSentPrompt,
  activeDagState,
  activeSessionId,
  buildCleanHistoryFromMessages,
  confirmLeaveTemporaryChatIfNeeded,
  createNewChatSession,
  discardTemporarySession,
  ensureMessageId,
  lastSentPrompt,
  toggleTemporaryChatMode,
} from "../chat/dag_branches.js";
import { dispatchChatRequest } from "../chat/dispatcher.js";
import { createChatFolder } from "../chat/folders.js";
import {
  abortPendingFollowupRequest,
  cancelPendingAttachment,
  clearFollowupGhostText,
  clearRenderedFollowupChips,
  currentChatAttachments,
  deactivateRagCollection,
  openAttachmentPreviewModal,
  removeChatAttachment,
  renderedAttachmentPreviewRegistry,
  setChatAttachmentFitMode,
  toggleAttachmentInspectorDock,
} from "../chat/followups.js";
import { stopCurrentChatGeneration } from "../chat/generation.js";
import {
  activeProjectName,
  activeProjectPath,
  appendAssistantPlaceholder,
  openNativeFolderDialog,
  pathsMatch,
  resetAssistantBubbleToLoading,
} from "../chat/renderer.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  SVG_ICONS,
  btnNewFile,
  btnSaveFile,
  chatInput,
  fetchBridgeJson,
  getInitialBridgeStatusPayload,
  messagesList,
  runBridgeAction,
  teamTargetProjNote,
  toggleAgTeamMode,
  toggleInternet,
} from "../client/bridge.js";
import {
  _sseConnected,
  _updateFallbackPoller,
  currentTab,
  isAppWindowHidden,
  showToast,
  switchTab,
  toggleSidebarCollapse,
} from "../client/lifecycle.js";
import { loadCoworkData, loadCoworkVoiceProfile } from "../cowork/cowork_controller.js";
import { updateActiveVersionDisplay } from "../diagnostics/health_logs.js";
import { shouldBlockGlobalShortcutForModal } from "../models/model_hub.js";
import {
  _activeOfficeRunId,
  _lastOfficeState,
  _officeRenderDirty,
  buildGroupedModelOptionsHtml,
  fetchOfficeStatusOnce,
  flushVirtualOfficeRender,
  isVirtualOfficeVisible,
  loadTeamRoster,
  renderOfficeWires,
} from "../office/virtual_office.js";
import {
  TrustStateStore,
  openDeliverableProjectFile,
  renderUpdateVerificationUI,
  saveCurrentProjectFile,
  showPaiAlert,
} from "../security/trust_drawer.js";
import { currentColorMode, setColorMode } from "./preflight_runtime.js";
import {
  API_BASE,
  getSharedUiAction,
  invokeTauri,
  registerSharedUiAction,
  sanitizeImageDataUrl,
  sanitizeUrl,
} from "../state/store.js";
import { WorkspaceContextStore } from "../state/workspace_context_store.js";
import {
  CHAT_CONTENT_SURFACE_SELECTOR,
  closeChatFindBar,
  closeCommandPalette,
  closeShortcutsHelpModal,
  closeTopmostGenericModal,
  focusSidebarChatSearch,
  hasOpenOverlayForEscape,
  isElementVisibleOverlay,
  openChatFindBar,
  toggleCommandPalette,
  toggleShortcutsHelpModal,
} from "../ui/command_palette.js";
import { chatSessions } from "../chat/history_db.js";
import { availableModels } from "../models/hardware_fit.js";

export let _isSoftwareUpdateActive = false;


// ==========================================================================
// Software Update System Controller (ADR-005 & GitHub Releases)
// ==========================================================================
let currentCachedUpdate = null;

export function setupUpdateSystem() {
  const btnCheckUpdate = document.getElementById("btn-check-update");
  const btnDownloadUpdate = document.getElementById("btn-download-update");
  const btnOpenUpdateModal = document.getElementById("btn-open-update-modal");
  const btnCloseUpdateModal = document.getElementById("btn-close-update-modal");
  const btnCancelUpdateModal = document.getElementById("btn-cancel-update-modal");
  const btnModalDownload = document.getElementById("btn-modal-download");
  const btnRestartForUpdate = document.getElementById("btn-restart-for-update");
  const btnModalRestart = document.getElementById("btn-modal-restart");
  const btnSimulateUpdateDev = document.getElementById("btn-simulate-update-dev");
  const updateModal = document.getElementById("update-modal");
  const selectChannel = document.getElementById("setting-update-channel");
  const autoCheckToggle = document.getElementById("setting-auto-check-update");

  const floatingWidget = document.getElementById("floating-update-widget");
  const btnFloatingUpdateDetails = document.getElementById("btn-floating-update-details");
  const btnFloatingUpdateRestart = document.getElementById("btn-floating-update-restart");
  const btnFloatingUpdateClose = document.getElementById("btn-floating-update-close");
  const headerUpdatePill = document.getElementById("header-update-pill");

  // Restore saved preferences & sync developer update simulator visibility
  function syncTestFlowVisibility() {
    if (!btnSimulateUpdateDev) return;
    let devSimEnabled = false;
    try {
      devSimEnabled = localStorage.getItem("pai_dev_update_sim") === "true";
    } catch { /* ignore */ }
    if (devSimEnabled) {
      btnSimulateUpdateDev.classList.remove("hidden");
    } else {
      btnSimulateUpdateDev.classList.add("hidden");
    }
  }

  if (selectChannel) {
    const savedChannel = localStorage.getItem("pai_update_channel") || (/-(?:beta|alpha|rc|dev|preview)\b/i.test(window.__pai_active_version || "") ? "beta" : "stable");
    selectChannel.value = savedChannel;
    selectChannel.addEventListener("change", () => {
      localStorage.setItem("pai_update_channel", selectChannel.value);
      syncTestFlowVisibility();
      showToast(`Update channel set to ${selectChannel.value.toUpperCase()}`, "info");
    });
  }
  syncTestFlowVisibility();

  if (autoCheckToggle) {
    const savedAuto = localStorage.getItem("pai_auto_check_update") !== "false";
    autoCheckToggle.checked = savedAuto;
    autoCheckToggle.addEventListener("change", () => {
      localStorage.setItem("pai_auto_check_update", autoCheckToggle.checked ? "true" : "false");
    });
  }

  // Check update button click
  btnCheckUpdate?.addEventListener("click", () => {
    checkSoftwareUpdates(true);
  });

  // Modal controls & minimize
  btnOpenUpdateModal?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });
  btnCloseUpdateModal?.addEventListener("click", () => {
    updateModal?.classList.add("hidden");
  });
  btnCancelUpdateModal?.addEventListener("click", () => {
    updateModal?.classList.add("hidden");
  });

  const btnMinimizeUpdateModal = document.getElementById("btn-minimize-update-modal");
  btnMinimizeUpdateModal?.addEventListener("click", () => {
    minimizeSoftwareUpdateModal();
  });

  // Download actions (Single clear download action with background streaming)
  btnDownloadUpdate?.addEventListener("click", () => {
    startSoftwareUpdateDownload();
  });
  btnModalDownload?.addEventListener("click", () => {
    if (_isSoftwareUpdateActive) {
      minimizeSoftwareUpdateModal();
    } else {
      startSoftwareUpdateDownload();
    }
  });

  // Pause & Resume actions
  const btnModalPauseUpdate = document.getElementById("btn-modal-pause-update");
  const btnPanelPauseUpdate = document.getElementById("btn-panel-pause-update");
  const btnFloatingUpdatePause = document.getElementById("btn-floating-update-pause");

  btnModalPauseUpdate?.addEventListener("click", () => {
    toggleSoftwareUpdatePause();
  });
  btnPanelPauseUpdate?.addEventListener("click", () => {
    toggleSoftwareUpdatePause();
  });
  btnFloatingUpdatePause?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSoftwareUpdatePause();
  });

  // Cancel actions
  const btnModalCancelUpdate = document.getElementById("btn-modal-cancel-update");
  const btnPanelCancelUpdate = document.getElementById("btn-panel-cancel-update");
  const btnFloatingUpdateCancel = document.getElementById("btn-floating-update-cancel");
  const btnPanelOpenModal = document.getElementById("btn-panel-open-modal");

  btnModalCancelUpdate?.addEventListener("click", () => {
    cancelSoftwareUpdateDownload();
  });
  btnPanelCancelUpdate?.addEventListener("click", () => {
    cancelSoftwareUpdateDownload();
  });
  btnFloatingUpdateCancel?.addEventListener("click", (e) => {
    e.stopPropagation();
    cancelSoftwareUpdateDownload();
  });
  btnPanelOpenModal?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });

  // Floating widget & header pill actions
  btnFloatingUpdateDetails?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });
  btnFloatingUpdateRestart?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });
  btnFloatingUpdateClose?.addEventListener("click", () => {
    if (floatingWidget) {
      floatingWidget.classList.add("hidden");
      floatingWidget.dataset.dismissed = "true";
    }
  });
  headerUpdatePill?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });

  // Restart actions
  btnRestartForUpdate?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });
  btnModalRestart?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });

  btnSimulateUpdateDev?.addEventListener("click", () => {
    simulateSoftwareUpdateFlow();
  });

  // Startup auto-check after 3.5 seconds
  const autoCheckOn = localStorage.getItem("pai_auto_check_update") !== "false";
  if (autoCheckOn) {
    setTimeout(() => {
      checkSoftwareUpdates(false);
    }, 3500);
  }

  const applyInitialVersionStatus = (data) => {
    if (data && data.version) {
      updateActiveVersionDisplay(data.version);
      if (selectChannel && !localStorage.getItem("pai_update_channel") && /-(?:beta|alpha|rc|dev|preview)\b/i.test(data.version)) {
        selectChannel.value = "beta";
        syncTestFlowVisibility();
      }
    }
  };

  const cachedStartupStatus = typeof getInitialBridgeStatusPayload === "function"
    ? getInitialBridgeStatusPayload()
    : null;
  if (cachedStartupStatus && typeof cachedStartupStatus === "object") {
    applyInitialVersionStatus(cachedStartupStatus);
  } else if (typeof BridgeConnectionStore === "undefined" || BridgeConnectionStore.state !== "offline") {
    // Immediately query status to synchronize version badge & beta channel default on startup
    fetch(`${API_BASE}/api/status`)
      .then(r => r.json())
      .then(applyInitialVersionStatus)
      .catch(() => {});
  }
}

export async function checkSoftwareUpdates(interactive = false) {
  const textCheckUpdate = document.getElementById("text-check-update");
  const iconCheck = document.getElementById("icon-check-update");
  const statusTitle = document.getElementById("update-status-title");
  const lastCheckedLabel = document.getElementById("update-last-checked-time");
  const dotStatus = document.getElementById("dot-update-status");
  const callout = document.getElementById("update-available-callout");
  const selectChannel = document.getElementById("setting-update-channel");
  const isPreVer = /-(?:beta|alpha|rc|dev|preview)\b/i.test(window.__pai_active_version || "");
  if (selectChannel && !localStorage.getItem("pai_update_channel") && isPreVer && selectChannel.value === "stable") {
    selectChannel.value = "beta";
  }
  const channel = selectChannel ? selectChannel.value : (localStorage.getItem("pai_update_channel") || (isPreVer ? "beta" : "stable"));

  if (toggleInternet && !toggleInternet.checked) {
    if (textCheckUpdate) textCheckUpdate.textContent = "Check for Updates";
    if (iconCheck) iconCheck.classList.remove("spin");
    if (statusTitle) statusTitle.textContent = "Offline Air-Gap Active";
    if (dotStatus) dotStatus.className = "status-indicator-dot offline";
    if (interactive) {
      showToast("Cannot check for updates: Complete Offline Air-Gap Mode is active. Turn on Internet in top bar.", "warning", "Offline Mode");
    }
    return;
  }

  if (textCheckUpdate) textCheckUpdate.textContent = "Checking...";
  if (iconCheck) iconCheck.classList.add("spin");
  if (statusTitle) statusTitle.textContent = "Checking GitHub Releases...";

  try {
    const res = await fetch(`${API_BASE}/api/update/check?channel=${encodeURIComponent(channel)}`);
    const data = await res.json();

    if (lastCheckedLabel) {
      lastCheckedLabel.textContent = `Last checked: ${data.last_checked || new Date().toLocaleTimeString()}`;
    }

    const activeVer = data.current_version || (data.update_available ? data.current_version : data.latest_version) || "1.5.0-beta.4";
    updateActiveVersionDisplay(activeVer);

    if (data.success === false || data.rate_limited) {
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot warning";
      }
      const errMsg = data.message || data.error || "Could not verify remote releases.";
      if (statusTitle) {
        statusTitle.textContent = data.rate_limited ? "Update Check Rate-Limited — Retry Later" : "Update Check Failed";
      }
      if (callout) {
        callout.classList.add("hidden");
      }
      if (interactive) {
        showToast(errMsg, "warning", "Update Check Unavailable");
      }
    } else if (data.update_available) {
      currentCachedUpdate = data;
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot warning";
      }
      if (statusTitle) {
        statusTitle.textContent = `Update Available: v${data.latest_version}`;
      }
      if (callout) {
        callout.classList.remove("hidden");
        const tag = document.getElementById("callout-version-tag");
        const notes = document.getElementById("callout-release-notes");
        const dateSpan = document.getElementById("callout-release-date");
        if (tag) tag.textContent = `v${data.latest_version} Available (${data.release_name || "New Release"})`;
        if (notes) notes.textContent = data.release_notes || "A new verified update is available.";
        if (dateSpan) dateSpan.textContent = data.published_at ? new Date(data.published_at).toLocaleDateString() : "New";
      }

      if (interactive) {
        showToast(`New update v${data.latest_version} is available!`, "success", "Update Found");
        openSoftwareUpdateModal();
      } else {
        showToast(`HUGUR Studio update v${data.latest_version} is available in Settings`, "info", "Update Ready");
      }
    } else {
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot online";
      }
      if (statusTitle) {
        statusTitle.textContent = `HUGUR Studio is Up to Date (v${activeVer})`;
      }
      if (callout) {
        callout.classList.add("hidden");
      }
      if (interactive) {
        showToast(`You are using the latest version of HUGUR Studio (v${activeVer})`, "info", "Up to Date");
      }
    }
  } catch (err) {
    console.error("Update check failed:", err);
    if (statusTitle) statusTitle.textContent = "Could not check for updates";
    if (interactive) {
      showToast(`Failed to connect to update server: ${err.message}`, "error", "Check Failed");
    }
  } finally {
    if (textCheckUpdate) textCheckUpdate.textContent = "Check for Updates";
    if (iconCheck) iconCheck.classList.remove("spin");
  }
}

export function getUpdateVerificationMeta(mode) {
  switch (mode) {
    case "ed25519_verified":
      return {
        label: "ADR-005 Ed25519 Verified",
        detail: "Payload signature verified against trust.json (ADR-005). Restart HUGUR Studio to apply.",
        floatingReady: "ADR-005 Ed25519 Verified • Restart to finish",
        badgeClass: "badge-success",
        pillToneClass: "tone-verified",
        textToneClass: "text-success",
        accentColor: "var(--accent-green)",
      };
    case "sha256_only":
      return {
        label: "SHA-256 Verified (Unsigned)",
        detail: "Payload SHA-256 digest verified (no Ed25519 signature was checked). Restart HUGUR Studio to apply.",
        floatingReady: "SHA-256 Verified (Unsigned) • Restart to finish",
        badgeClass: "badge-warn",
        pillToneClass: "tone-warn",
        textToneClass: "text-warning",
        accentColor: "var(--accent-amber)",
      };
    case "simulated":
      return {
        label: "Simulated Test Update",
        detail: "Simulated developer test update (no real archive or signature verified). Restart to test flow.",
        floatingReady: "Simulated Test Update • Restart to finish",
        badgeClass: "badge-info",
        pillToneClass: "tone-simulated",
        textToneClass: "text-muted",
        accentColor: "var(--text-muted)",
      };
    default:
      return {
        label: "Unverified Release",
        detail: "Cryptographic signature has not been verified for this release.",
        floatingReady: "Unverified Release • Restart to finish",
        badgeClass: "badge-warn",
        pillToneClass: "tone-warn",
        textToneClass: "text-warning",
        accentColor: "var(--accent-amber)",
      };
  }
}

export function applyUpdateVerificationUI(mode, targetVer = "", isReady = false) {
  const meta = getUpdateVerificationMeta(mode);
  const modalBadge = document.getElementById("modal-security-badge");
  if (modalBadge) {
    modalBadge.textContent = meta.label;
    modalBadge.classList.remove("badge-success", "badge-warn", "badge-info");
    modalBadge.classList.add(meta.badgeClass);
  }
  const readyDesc = document.getElementById("update-ready-desc");
  if (readyDesc) {
    readyDesc.textContent = meta.detail;
  }
  const headerPill = document.getElementById("header-update-pill");
  const headerText = document.getElementById("header-update-text");
  if (headerPill && isReady) {
    headerPill.classList.remove("hidden", "tone-verified", "tone-warn", "tone-simulated");
    headerPill.style.background = "";
    headerPill.style.borderColor = "";
    headerPill.classList.add(meta.pillToneClass);
    if (headerText) {
      const vPrefix = targetVer ? (String(targetVer).startsWith("v") ? targetVer : `v${targetVer}`) : "";
      headerText.textContent = vPrefix ? `Update ${vPrefix} · ${meta.label}` : meta.label;
    }
  }
  return meta;
}

export function openSoftwareUpdateModal() {
  const modal = document.getElementById("update-modal");
  if (!modal) return;

  const data = currentCachedUpdate || {};
  const targetVer = data.latest_version || data.target_version || "1.4.3";
  const currVer = data.current_version || window.__pai_active_version || "1.5.0-beta.4";
  const relName = data.release_name || `HUGUR Studio v${targetVer}`;
  const relNotes = data.release_notes || `### What's New in HUGUR Studio v${targetVer}\n\n- Native desktop auto-updater & background atomic swap\n- Memory-safe stateless reasoning engine\n- Real-time hardware telemetry and background download progress strip`;
  const verifMode = data.verification_mode || (data.is_simulated ? "simulated" : "unverified");
  applyUpdateVerificationUI(verifMode, targetVer, false);

  const currEl = document.getElementById("modal-curr-ver");
  const targetEl = document.getElementById("modal-target-ver");
  const nameEl = document.getElementById("modal-rel-name");
  const dateEl = document.getElementById("modal-rel-date");
  const sizeEl = document.getElementById("modal-rel-size");
  const notesEl = document.getElementById("modal-release-notes-content");
  const titleTextEl = document.getElementById("update-modal-title-text");

  if (titleTextEl) {
    titleTextEl.textContent = data.is_simulated
      ? "HUGUR Studio Software Update (Simulation Mode)"
      : "HUGUR Studio Software Update";
  }

  if (currEl) currEl.textContent = currVer.startsWith("v") ? currVer : `v${currVer}`;
  if (targetEl) targetEl.textContent = targetVer.startsWith("v") ? targetVer : `v${targetVer}`;
  if (nameEl) nameEl.textContent = relName;
  if (dateEl) dateEl.textContent = data.published_at ? new Date(data.published_at).toLocaleDateString() : new Date().toLocaleDateString();
  if (sizeEl) {
    const mb = data.size_bytes ? (data.size_bytes / (1024 * 1024)).toFixed(1) + " MB" : "~2.3 MB";
    sizeEl.textContent = mb;
  }
  if (notesEl) {
    let htmlNotes = escapeHtml(relNotes)
      .replace(/### (.*)/g, '<h4 style="font-size: 13px; font-weight: 600; margin: 6px 0; color: var(--text-normal);">$1</h4>')
      .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
      .replace(/^- (.*)/gm, '<li style="margin-left: 18px; margin-bottom: 4px; color: var(--text-dim);">$1</li>')
      .replace(/(?:<li[^>]*>[\s\S]*?<\/li>\s*)+/g, (match) => `<ul style="margin: 4px 0 8px 0; padding: 0;">${match}</ul>`);
    notesEl.innerHTML = htmlNotes;
  }

  // Sync structured update verification checklist from TrustStateStore
  if (typeof TrustStateStore !== "undefined" && TrustStateStore) {
    if (TrustStateStore.updateVerification && typeof renderUpdateVerificationUI === "function") {
      renderUpdateVerificationUI({
        ...TrustStateStore.updateVerification,
        target_version: targetVer,
      });
    } else if (typeof TrustStateStore.syncFromServer === "function") {
      TrustStateStore.syncFromServer();
    }
  }

  // Update primary action button state
  const btnModalDownload = document.getElementById("btn-modal-download");
  const btnModalRestart = document.getElementById("btn-modal-restart");
  const modalProgressBox = document.getElementById("modal-download-progress-box");
  if (btnModalRestart) btnModalRestart.classList.add("hidden");
  if (btnModalDownload) {
    btnModalDownload.classList.remove("hidden");
    btnModalDownload.disabled = false;
    if (_isSoftwareUpdateActive) {
      btnModalDownload.title = "Click to minimize to background and continue working";
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span id="btn-modal-download-text">Download in Background</span>
      `;
      if (modalProgressBox) modalProgressBox.classList.remove("hidden");
    } else {
      btnModalDownload.title = "Start downloading this verified update";
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span id="btn-modal-download-text">Download & Install Now</span>
      `;
    }
  }

  modal.classList.remove("hidden");
}

export async function simulateSoftwareUpdateFlow() {
  showToast("Simulating update discovery...", "info");
  try {
    const res = await fetch(`${API_BASE}/api/update/simulate_test`, { method: "POST" });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok || !data || data.success === false) {
      const msg = (data && data.error) || `Simulated updates are disabled (HTTP ${res.status})`;
      showToast(msg, "error");
      return;
    }
    currentCachedUpdate = data;

    const callout = document.getElementById("update-available-callout");
    const statusTitle = document.getElementById("update-status-title");
    const dotStatus = document.getElementById("dot-update-status");

    if (dotStatus) dotStatus.className = "status-indicator-dot warning";
    if (statusTitle) statusTitle.textContent = `New Update Available: v${data.latest_version || "1.4.3"}`;
    if (callout) {
      callout.classList.remove("hidden");
      const tag = document.getElementById("callout-version-tag");
      const notes = document.getElementById("callout-release-notes");
      if (tag) tag.textContent = `v${data.latest_version || "1.4.3"} Available (${data.release_name || "Preview Build"})`;
      if (notes) notes.textContent = data.release_notes || "A new signed release is available for HUGUR Studio.";
    }

    openSoftwareUpdateModal();
    showToast(`Simulated update v${data.latest_version || "1.4.3"} is ready for review!`, "success");
  } catch (err) {
    showToast(`Simulation failed: ${err.message}`, "error");
  }
}

let isSoftwareUpdatePaused = false;

export function minimizeSoftwareUpdateModal() {
  const updateModal = document.getElementById("update-modal");
  const floatingWidget = document.getElementById("floating-update-widget");
  const headerPill = document.getElementById("header-update-pill");

  if (updateModal) updateModal.classList.add("hidden");
  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    delete floatingWidget.dataset.dismissed;
  }
  if (headerPill) headerPill.classList.remove("hidden");
  showToast("HUGUR update is downloading in the background. You can continue working.", "info", "Background Update", 4000);

  if (!_isSoftwareUpdateActive) {
    startSoftwareUpdateDownload({ minimize: true });
  }
}

export async function toggleSoftwareUpdatePause() {
  if (isSoftwareUpdatePaused) {
    await resumeSoftwareUpdateDownload();
  } else {
    await pauseSoftwareUpdateDownload();
  }
}

export async function pauseSoftwareUpdateDownload() {
  try {
    const res = await fetch(`${API_BASE}/api/update/pause`, { method: "POST" });
    const data = await res.json();
    if (data.success) {
      isSoftwareUpdatePaused = true;
      updatePauseUI(true);
      showToast("HUGUR update download paused.", "info", "Download Paused");
    } else {
      showToast(data.error || "Could not pause download", "warning");
    }
  } catch (err) {
    showToast(`Failed to pause download: ${err.message}`, "error");
  }
}

export async function resumeSoftwareUpdateDownload() {
  try {
    const res = await fetch(`${API_BASE}/api/update/resume`, { method: "POST" });
    const data = await res.json();
    if (data.success) {
      isSoftwareUpdatePaused = false;
      updatePauseUI(false);
      showToast("Resuming HUGUR update download...", "info", "Download Resumed");
    } else {
      showToast(data.error || "Could not resume download", "warning");
    }
  } catch (err) {
    showToast(`Failed to resume download: ${err.message}`, "error");
  }
}

export function updatePauseUI(isPaused) {
  const modalPauseText = document.getElementById("btn-modal-pause-text");
  const modalPauseIcon = document.getElementById("btn-modal-pause-icon");
  const panelPauseText = document.getElementById("btn-panel-pause-text");
  const panelPauseIcon = document.getElementById("btn-panel-pause-icon");
  const floatingPauseText = document.getElementById("btn-floating-update-pause-text");
  const modalProgressLabel = document.getElementById("modal-progress-label");
  const updateProgressLabel = document.getElementById("update-progress-label");

  const text = isPaused ? "Resume" : "Pause";
  const icon = isPaused ? "▶" : "⏸";

  if (modalPauseText) modalPauseText.textContent = text;
  if (modalPauseIcon) modalPauseIcon.textContent = icon;
  if (panelPauseText) panelPauseText.textContent = text;
  if (panelPauseIcon) panelPauseIcon.textContent = icon;
  if (floatingPauseText) floatingPauseText.textContent = text;

  if (modalProgressLabel) {
    modalProgressLabel.textContent = isPaused ? "⏸ Download paused" : "Downloading update payload...";
  }
  if (updateProgressLabel) {
    updateProgressLabel.textContent = isPaused ? "⏸ Download paused" : "Downloading release payload...";
  }
}

export async function cancelSoftwareUpdateDownload() {
  try {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    await fetch(`${API_BASE}/api/update/cancel`, { method: "POST" });
    isSoftwareUpdatePaused = false;
    updatePauseUI(false);

    // Reset UI elements
    const downloadingPanel = document.getElementById("update-downloading-panel");
    const modalProgressBox = document.getElementById("modal-download-progress-box");
    const progressBar = document.getElementById("update-progress-bar");
    const modalProgressBar = document.getElementById("modal-progress-bar");
    const btnDownloadUpdate = document.getElementById("btn-download-update");
    const btnModalDownload = document.getElementById("btn-modal-download");
    const floatingWidget = document.getElementById("floating-update-widget");
    const headerPill = document.getElementById("header-update-pill");

    if (downloadingPanel) downloadingPanel.classList.add("hidden");
    if (modalProgressBox) modalProgressBox.classList.add("hidden");
    if (floatingWidget) floatingWidget.classList.add("hidden");
    if (headerPill) headerPill.classList.add("hidden");

    if (progressBar) progressBar.style.width = "0%";
    if (modalProgressBar) modalProgressBar.style.width = "0%";

    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `
        <svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span>Download & Install Update</span>
      `;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span>Download & Install Now</span>
      `;
    }

    showToast("HUGUR update download cancelled.", "info", "Download Cancelled");
  } catch (err) {
    showToast(`Error cancelling download: ${err.message}`, "error");
  }
}

export async function startSoftwareUpdateDownload(options = {}) {
  const shouldMinimize = options.minimize === true;
  const downloadingPanel = document.getElementById("update-downloading-panel");
  const modalProgressBox = document.getElementById("modal-download-progress-box");
  const btnDownloadUpdate = document.getElementById("btn-download-update");
  const btnModalDownload = document.getElementById("btn-modal-download");

  // Floating widget & header pill
  const floatingWidget = document.getElementById("floating-update-widget");
  const floatingBar = document.getElementById("floating-update-bar-fill");
  const floatingPct = document.getElementById("floating-update-pct");
  const floatingBytes = document.getElementById("floating-update-bytes");
  const floatingTitle = document.getElementById("floating-update-title");
  const floatingPulse = document.getElementById("floating-update-pulse");
  const headerPill = document.getElementById("header-update-pill");
  const progressBar = document.getElementById("update-progress-bar");
  const modalProgressBar = document.getElementById("modal-progress-bar");
  const metricsLabel = document.getElementById("update-progress-metrics");
  const modalMetrics = document.getElementById("modal-progress-metrics");

  const targetVer = currentCachedUpdate?.latest_version || "1.4.0-beta.1";

  if (btnDownloadUpdate) {
    btnDownloadUpdate.disabled = true;
    btnDownloadUpdate.innerHTML = `<span class="spinner-small"></span><span>Downloading...</span>`;
  }
  if (btnModalDownload) {
    btnModalDownload.disabled = false;
    btnModalDownload.title = "Click to minimize to background and continue working";
    btnModalDownload.innerHTML = `
      <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
      </svg>
      <span id="btn-modal-download-text">Download in Background</span>
    `;
  }

  if (downloadingPanel) downloadingPanel.classList.remove("hidden");
  if (modalProgressBox) modalProgressBox.classList.remove("hidden");
  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    delete floatingWidget.dataset.dismissed;
  }
  if (headerPill) headerPill.classList.remove("hidden");

  // Immediate responsive UI feedback so user never sees a stuck 0% state
  if (floatingTitle) floatingTitle.textContent = `Downloading HUGUR v${targetVer}...`;
  if (floatingPct) {
    floatingPct.textContent = "3%";
    floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
    floatingPct.style.color = "";
  }
  if (floatingBar) {
    floatingBar.style.width = "3%";
    floatingBar.style.background = "";
  }
  if (floatingPulse) {
    floatingPulse.style.background = "";
    floatingPulse.style.animation = "";
  }
  if (floatingBytes) floatingBytes.textContent = "Connecting... • ~2.3 MB";
  if (progressBar) progressBar.style.width = "3%";
  if (modalProgressBar) modalProgressBar.style.width = "3%";
  if (metricsLabel) metricsLabel.textContent = "Connecting to update server... (3%)";
  if (modalMetrics) modalMetrics.textContent = "Connecting to update server...";

  const updateLabel = `HUGUR Studio update v${targetVer} download progress`;
  const initUpdateProgressA11y = (trackEl) => {
    if (!trackEl) return;
    if (window.HugurA11y && typeof window.HugurA11y.setProgressBar === "function") {
      window.HugurA11y.setProgressBar(trackEl, {
        value: 3,
        min: 0,
        max: 100,
        valueText: "3% — Connecting to update server",
        label: updateLabel,
      });
    }
  };
  initUpdateProgressA11y(document.getElementById("floating-update-progress-track") || floatingBar?.parentElement);
  initUpdateProgressA11y(document.getElementById("update-progress-track") || progressBar?.parentElement);
  initUpdateProgressA11y(document.getElementById("modal-update-progress-track") || modalProgressBar?.parentElement);
  window.HugurA11y?.resetProgressMilestones?.(`software-update:${targetVer}`);

  // Reset pause state
  isSoftwareUpdatePaused = false;
  updatePauseUI(false);

  if (shouldMinimize) {
    const updateModal = document.getElementById("update-modal");
    if (updateModal) updateModal.classList.add("hidden");
    showToast("HUGUR update is downloading in the background. You can continue working.", "info", "Background Update", 4000);
  } else {
    showToast("Downloading update payload. You can minimize to background and continue working.", "info", "Download Started", 4500);
  }

  // Track active update download via SSE push (single-flight fallback only if SSE is unavailable)
  _isSoftwareUpdateActive = true;
  if (!_sseConnected && !isAppWindowHidden()) {
    _updateFallbackPoller.start(false);
  } else {
    _updateFallbackPoller.stop();
  }

  try {
    const payload = currentCachedUpdate || { is_simulated: true, target_version: "1.4.0-beta.1" };
    fetch(`${API_BASE}/api/update/download`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(err => {
      console.warn("Background update download trigger error:", err);
    });
  } catch (err) {
    showToast(`Failed to initiate download: ${err.message}`, "error");
    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `<span>Download & Install Update</span>`;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `<span>Download & Install Now</span>`;
    }
  }
}

let _updateProgressDomCache = null;

export function getUpdateProgressDom() {
  if (_updateProgressDomCache) return _updateProgressDomCache;
  _updateProgressDomCache = {
    progressBar: document.getElementById("update-progress-bar"),
    modalProgressBar: document.getElementById("modal-progress-bar"),
    metricsLabel: document.getElementById("update-progress-metrics"),
    modalMetrics: document.getElementById("modal-progress-metrics"),
    progressLabel: document.getElementById("update-progress-label"),
    modalProgressLabel: document.getElementById("modal-progress-label"),
    floatingWidget: document.getElementById("floating-update-widget"),
    floatingBar: document.getElementById("floating-update-bar-fill"),
    floatingPct: document.getElementById("floating-update-pct"),
    floatingBytes: document.getElementById("floating-update-bytes"),
    floatingTitle: document.getElementById("floating-update-title"),
    floatingRestartBtn: document.getElementById("btn-floating-update-restart"),
    floatingPulse: document.getElementById("floating-update-pulse"),
    headerPill: document.getElementById("header-update-pill"),
    headerText: document.getElementById("header-update-text"),
  };
  return _updateProgressDomCache;
}

export function applySoftwareUpdateState(state, currentVersion) {
  if (!state || typeof state !== "object") return;

  const isHidden = isAppWindowHidden();
  const {
    progressBar,
    modalProgressBar,
    metricsLabel,
    modalMetrics,
    progressLabel,
    modalProgressLabel,
    floatingWidget,
    floatingBar,
    floatingPct,
    floatingBytes,
    floatingTitle,
    floatingRestartBtn,
    floatingPulse,
    headerPill,
    headerText,
  } = getUpdateProgressDom();

  const pct = state.percentage || 0;
  const mbDownloaded = (state.bytes_downloaded / (1024 * 1024)).toFixed(1);
  const mbTotal = (state.total_bytes / (1024 * 1024)).toFixed(1);
  const dispTotal = (mbTotal && mbTotal !== "0.0") ? mbTotal : "2.3";
  const speed = state.speed_mbps ? `${state.speed_mbps} MB/s` : "Normal";
  const targetVer = state.target_version || (currentCachedUpdate?.latest_version) || "1.4.0-beta.1";

  const pctRounded = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));

  if (!isHidden) {
    if (progressBar) progressBar.style.width = `${pct}%`;
    if (modalProgressBar) modalProgressBar.style.width = `${pct}%`;
    if (floatingBar) floatingBar.style.width = `${Math.max(pct, 2)}%`;

    const updateLabel = `HUGUR Studio update v${targetVer} download progress`;
    const updateValText = state.status === "paused"
      ? `Paused at ${pctRounded}% (${mbDownloaded} MB / ${dispTotal} MB)`
      : state.status === "verifying"
        ? `Verifying cryptographic signatures (${pctRounded}%)`
        : state.status === "ready"
          ? "100% — Ready to install"
          : `${pctRounded}% (${mbDownloaded} MB / ${dispTotal} MB)`;
    const syncUpdateTrackA11y = (trackEl, val) => {
      if (!trackEl) return;
      if (window.HugurA11y && typeof window.HugurA11y.setProgressBar === "function") {
        window.HugurA11y.setProgressBar(trackEl, {
          value: val,
          min: 0,
          max: 100,
          valueText: updateValText,
          label: updateLabel,
        });
      }
    };
    const effectivePct = state.status === "ready" ? 100 : pctRounded;
    syncUpdateTrackA11y(document.getElementById("floating-update-progress-track") || floatingBar?.parentElement, effectivePct);
    syncUpdateTrackA11y(document.getElementById("update-progress-track") || progressBar?.parentElement, effectivePct);
    syncUpdateTrackA11y(document.getElementById("modal-update-progress-track") || modalProgressBar?.parentElement, effectivePct);

    const metricsText = `${mbDownloaded} MB / ${dispTotal} MB (${pct}%) • ${speed}`;
    if (metricsLabel) metricsLabel.textContent = metricsText;
    if (modalMetrics) modalMetrics.textContent = `${pct}% (${mbDownloaded} MB / ${dispTotal} MB)`;
    if (floatingPct) floatingPct.textContent = `${pct}%`;
    if (floatingBytes) floatingBytes.textContent = `${mbDownloaded} / ${dispTotal} MB • ${speed}`;
  }

  if (state.status === "paused") {
    _isSoftwareUpdateActive = true;
    isSoftwareUpdatePaused = true;
    if (!isHidden) {
      updatePauseUI(true);
      if (floatingTitle) floatingTitle.textContent = `⏸ Paused: HUGUR v${targetVer}`;
      if (headerText) headerText.textContent = `⏸ HUGUR Update: ${pct}%`;
    }
    window.HugurA11y?.announceProgressMilestone?.(`software-update:${targetVer}`, {
      label: `HUGUR update v${targetVer}`,
      status: "paused",
      pct: pctRounded,
    });
    return;
  } else if (state.status === "downloading") {
    _isSoftwareUpdateActive = true;
    isSoftwareUpdatePaused = false;
    if (!isHidden) {
      updatePauseUI(false);
      if (floatingTitle) floatingTitle.textContent = `Downloading HUGUR v${targetVer}...`;
      if (floatingPct) {
        floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
        floatingPct.style.color = "";
      }
      if (floatingBar) floatingBar.style.background = "";
      if (floatingPulse) {
        floatingPulse.style.background = "";
        floatingPulse.style.animation = "";
      }
      if (headerText) headerText.textContent = `HUGUR Update: ${pct}%`;
      if (headerPill) headerPill.classList.remove("hidden");
      if (floatingWidget && !floatingWidget.dataset.dismissed) floatingWidget.classList.remove("hidden");
    }
    window.HugurA11y?.announceProgressMilestone?.(`software-update:${targetVer}`, {
      label: `HUGUR update v${targetVer}`,
      status: "progress",
      pct: pctRounded,
    });
  }

  if (state.status === "verifying") {
    _isSoftwareUpdateActive = true;
    if (!isHidden) {
      if (progressLabel) progressLabel.textContent = "Verifying package signatures and SHA-256 digest...";
      if (modalProgressLabel) modalProgressLabel.textContent = "Verifying signatures and digest...";
      if (floatingTitle) floatingTitle.textContent = `Verifying HUGUR v${targetVer}...`;
      if (headerText) headerText.textContent = "Verifying...";
    }
    window.HugurA11y?.announceProgressMilestone?.(`software-update:${targetVer}`, {
      label: `HUGUR update v${targetVer}`,
      status: "verifying",
      pct: pctRounded,
    });
  }

  if (state.verification) {
    TrustStateStore.updateVerification = {
      status: state.status,
      current_version: currentVersion || TrustStateStore.updateVerification?.current_version,
      target_version: targetVer,
      is_simulated: !!state.is_simulated,
      verification: state.verification,
    };
    renderUpdateVerificationUI(TrustStateStore.updateVerification);
  }

  if (state.status === "ready") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    isSoftwareUpdatePaused = false;

    const verifMode = state.verification_mode || (state.is_simulated ? "simulated" : "unverified");
    if (currentCachedUpdate && typeof currentCachedUpdate === "object") {
      currentCachedUpdate.verification_mode = verifMode;
    }
    const verifMeta = applyUpdateVerificationUI(verifMode, targetVer, true);

    // Update UI to Ready state
    const downloadingPanel = document.getElementById("update-downloading-panel");
    const readyBanner = document.getElementById("update-ready-banner");
    const callout = document.getElementById("update-available-callout");
    const modalProgressBox = document.getElementById("modal-download-progress-box");
    const btnModalDownload = document.getElementById("btn-modal-download");
    const btnModalRestart = document.getElementById("btn-modal-restart");

    if (downloadingPanel) downloadingPanel.classList.add("hidden");
    if (callout) callout.classList.add("hidden");
    if (readyBanner) readyBanner.classList.remove("hidden");
    if (modalProgressBox) modalProgressBox.classList.add("hidden");
    if (btnModalDownload) btnModalDownload.classList.add("hidden");
    if (btnModalRestart) btnModalRestart.classList.remove("hidden");

    // Floating widget -> Ready
    if (floatingWidget) {
      floatingWidget.classList.remove("hidden");
      delete floatingWidget.dataset.dismissed;
    }
    if (floatingTitle) floatingTitle.textContent = `HUGUR v${targetVer} Ready to Install`;
    if (floatingBar) {
      floatingBar.style.width = "100%";
      floatingBar.style.background = verifMeta.accentColor;
    }
    if (floatingPct) {
      floatingPct.textContent = "100%";
      floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
      if (verifMeta.textToneClass) floatingPct.classList.add(verifMeta.textToneClass);
      floatingPct.style.color = "";
    }
    if (floatingBytes) floatingBytes.textContent = verifMeta.floatingReady;
    if (floatingRestartBtn) floatingRestartBtn.classList.remove("hidden");
    if (floatingPulse) {
      floatingPulse.style.background = verifMeta.accentColor;
      floatingPulse.style.animation = "none";
    }

    const sigStatus = state.verification?.signature?.status || "not_present";
    if (headerPill) {
      headerPill.classList.remove("hidden");
      headerPill.style.background = sigStatus === "verified" ? "rgba(16, 185, 129, 0.2)" : "rgba(245, 158, 11, 0.2)";
      headerPill.style.borderColor = verifMeta.accentColor;
    }
    if (headerText) headerText.textContent = `HUGUR v${targetVer} Ready (Restart)`;

    window.HugurA11y?.announceProgressMilestone?.(`software-update:${targetVer}`, {
      label: `HUGUR update v${targetVer}`,
      status: "completed",
      pct: 100,
      silent: true,
    });
    showToast(`HUGUR Studio update v${targetVer} ready (${verifMeta.label}). Restart to apply.`, "success", "Update Ready", 8000);
  } else if (state.status === "error") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    isSoftwareUpdatePaused = false;
    window.HugurA11y?.announceProgressMilestone?.(`software-update:${targetVer}`, {
      label: `HUGUR update v${targetVer}`,
      status: "failed",
      pct: pctRounded,
      silent: true,
    });
    showToast(`Update download failed: ${state.error_message}`, "error", "Download Failed");
    const btnDownloadUpdate = document.getElementById("btn-download-update");
    const btnModalDownload = document.getElementById("btn-modal-download");
    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `<span>Download & Install Update</span>`;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `<span>Download & Install Now</span>`;
    }
    if (floatingWidget) floatingWidget.classList.add("hidden");
    if (headerPill) headerPill.classList.add("hidden");
  } else if (state.status === "idle") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
  }
}

export async function pollSoftwareUpdateProgress() {
  try {
    const res = await fetch(`${API_BASE}/api/update/status`);
    const data = await res.json();
    if (data && data.download_state) {
      applySoftwareUpdateState(data.download_state, data.current_version);
    }
  } catch (err) {
    console.warn("Polling update status error:", err);
  }
}

export async function applySoftwareUpdateAndRestart() {
  showToast("Staging update and restarting HUGUR Studio...", "info", "Restarting");
  try {
    await fetch(`${API_BASE}/api/update/apply`, { method: "POST" });
    setTimeout(() => {
      if (window.__TAURI__ && window.__TAURI__.core) {
        invokeTauri("app_window_exit");
      } else {
        window.location.reload();
      }
    }, 1200);
  } catch (err) {
    showToast(`Restart failed: ${err.message}`, "error");
  }
}

// Helpers
export function escapeHtml(text) {
  return window.HugurMarkdownCore.escapeHtml(text);
}

export function renderScrollableCodeRegion(contentHtml, options = {}) {
  return window.HugurMarkdownCore.renderScrollableCodeRegion(contentHtml, options);
}

export function renderAccessibleTable(headersHtml, rowsHtml, options = {}) {
  return window.HugurMarkdownCore.renderAccessibleTable(headersHtml, rowsHtml, options);
}

export function _visPctClass(pct, invertHighGood = false) {
  const n = Number(pct) || 0;
  if (invertHighGood) return n >= 65 ? "good" : (n >= 35 ? "warn" : "crit");
  return n >= 88 ? "crit" : (n >= 70 ? "warn" : "good");
}

export function renderRichVisualCard(v) {
  if (!v || typeof v !== "object") return "";
  const kind = String(v.kind || "").toLowerCase();

  if (kind === "wifi") {
    const ifaces = Array.isArray(v.interfaces) ? v.interfaces : [];
    const nets = Array.isArray(v.networks) ? v.networks : [];
    const conn = ifaces.find((i) => String(i.state || "").toLowerCase() === "connected");
    const heroSig = conn ? parseInt(String(conn.signal || "0").replace(/[^0-9]/g, ""), 10) || 0 : 0;

    let heroHtml;
    if (conn) {
      heroHtml = `
        <div class="hugur-visual-card">
          <div class="vis-card-head">
            <div>
              <div class="vis-card-title">${SVG_ICONS.globe} Connected Wi-Fi: <strong>${escapeHtml(conn.ssid || "Unknown")}</strong></div>
              <div class="vis-card-sub">${escapeHtml(conn.name || "Wi-Fi")} &bull; ${escapeHtml(conn.description || "Wireless Adapter")}</div>
            </div>
            <span class="vis-pill good">CONNECTED &bull; ${heroSig}%</span>
          </div>
          <div class="vis-meter-track mb-2">
            <div class="vis-meter-fill ${_visPctClass(heroSig, true)}" style="width: ${Math.min(100, Math.max(4, heroSig))}%;"></div>
          </div>
          <div class="vis-kpi-row">
            <div class="vis-kpi"><span class="vis-kpi-lbl">Band / Ch</span><span class="vis-kpi-val">${escapeHtml(conn.band || "-")} (Ch ${escapeHtml(conn.channel || "-")})</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Radio</span><span class="vis-kpi-val">${escapeHtml(conn.radio_type || "-")}</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Speed (Rx/Tx)</span><span class="vis-kpi-val">${escapeHtml(conn.rx_mbps || "-")} / ${escapeHtml(conn.tx_mbps || "-")} Mbps</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Security</span><span class="vis-kpi-val">${escapeHtml(conn.authentication || "-")}</span></div>
            ${conn.rssi ? `<div class="vis-kpi"><span class="vis-kpi-lbl">RSSI</span><span class="vis-kpi-val">${escapeHtml(conn.rssi)} dBm</span></div>` : ""}
          </div>
        </div>
      `;
    } else {
      heroHtml = `
        <div class="hugur-visual-card">
          <div class="vis-card-head">
            <div class="vis-card-title">${SVG_ICONS.globe} Wi-Fi Adapter Status</div>
            <span class="vis-pill warn">NOT CONNECTED</span>
          </div>
        </div>
      `;
    }

    const netRows = nets.map((n) => {
      const pct = Number(n.max_signal_pct || 0);
      const isConn = conn && String(n.ssid || "").toLowerCase() === String(conn.ssid || "").toLowerCase();
      return `
        <div class="vis-net-row ${isConn ? "connected" : ""}">
          <div class="vis-net-main">
            <span class="vis-net-ssid">${escapeHtml(n.ssid || "(Hidden)")}</span>
            ${isConn ? `<span class="vis-pill good">Connected</span>` : `<span class="vis-pill muted">Available</span>`}
          </div>
          <div class="vis-net-meta">${escapeHtml(n.band || "-")} &bull; Ch ${escapeHtml(n.channel || "-")} &bull; ${escapeHtml(n.auth || "-")}</div>
          <div class="vis-net-sig">
            <div class="vis-meter-track compact"><div class="vis-meter-fill ${_visPctClass(pct, true)}" style="width: ${Math.min(100, Math.max(4, pct))}%;"></div></div>
            <span class="vis-sig-pct">${pct}%</span>
          </div>
        </div>
      `;
    }).join("");

    return `
      ${heroHtml}
      <div class="hugur-visual-card mt-2">
        <div class="vis-card-head">
          <div class="vis-card-title">Nearby Visible Wi-Fi Networks (${nets.length})</div>
        </div>
        <div class="vis-net-list">${netRows || `<div class="text-muted text-sm">No nearby Wi-Fi networks returned by adapter scan.</div>`}</div>
      </div>
    `;
  }

  if (kind === "disk" && Array.isArray(v.drives)) {
    const driveCards = v.drives.map((d) => `
      <div class="vis-kpi">
        <div class="flex-between mb-1">
          <strong>${escapeHtml(d.drive)}</strong>
          <span class="vis-pill ${_visPctClass(d.used_pct)}">${d.used_pct}% Used</span>
        </div>
        <div class="vis-meter-track compact mb-1">
          <div class="vis-meter-fill ${_visPctClass(d.used_pct)}" style="width: ${Math.min(100, Number(d.used_pct || 0))}%;"></div>
        </div>
        <div class="text-xs text-muted">${d.free_gb} GB free of ${d.total_gb} GB</div>
      </div>
    `).join("");
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head"><div class="vis-card-title">${SVG_ICONS.layers} Local Disk &amp; Storage Volumes</div></div>
        <div class="vis-grid">${driveCards}</div>
      </div>
    `;
  }

  if (kind === "battery" && v.power) {
    const p = v.power;
    const pct = p.percent !== null && p.percent !== undefined ? Number(p.percent) : 100;
    const hasBatt = p.has_battery !== false;
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div class="vis-card-title">${SVG_ICONS.cpu} Power &amp; Battery Health</div>
          <span class="vis-pill ${p.ac_connected ? "good" : "warn"}">${p.ac_connected ? "AC Plugged In" : "On Battery"}</span>
        </div>
        ${hasBatt ? `
          <div class="vis-meter-track mb-2"><div class="vis-meter-fill ${_visPctClass(pct, true)}" style="width: ${pct}%;"></div></div>
          <div class="text-sm"><strong>${pct}%</strong> ${p.charging ? "(Charging)" : ""}</div>
        ` : `<div class="text-sm text-muted">Desktop AC Power Source (no internal battery).</div>`}
      </div>
    `;
  }

  if (kind === "github") {
    const runs = Array.isArray(v.ci_runs) ? v.ci_runs : [];
    const prs = Array.isArray(v.prs) ? v.prs : [];
    const branches = Array.isArray(v.branches) ? v.branches : [];
    const repoUrl = v.repo_url ? sanitizeUrl(v.repo_url) : "";
    const runHtml = runs.map((r) => {
      const concl = String(r.conclusion || r.status || "unknown").toLowerCase();
      const cls = concl === "success" ? "good" : (concl === "failure" || concl === "cancelled" ? "crit" : "warn");
      const href = r.html_url ? sanitizeUrl(r.html_url) : "#";
      return `
        <div class="vis-net-row">
          <div class="vis-net-main">
            <a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(r.name || "Workflow")}</a>
            <span class="vis-pill ${cls}">${escapeHtml((r.conclusion || r.status || "pending").toUpperCase())}</span>
          </div>
          <div class="vis-net-meta">Branch: <code>${escapeHtml(r.branch || "-")}</code> &bull; ${escapeHtml(r.event || "push")} &bull; #${escapeHtml(String(r.run_number || ""))}</div>
        </div>
      `;
    }).join("");
    const prHtml = prs.map((pr) => `
      <div class="vis-net-row">
        <div class="vis-net-main">
          <a href="${escapeHtml(sanitizeUrl(pr.html_url || "#"))}" target="_blank" rel="noopener noreferrer" class="vis-link">#${escapeHtml(String(pr.number || ""))} ${escapeHtml(pr.title || "")}</a>
          <span class="vis-pill ${pr.state === "open" ? "good" : "muted"}">${escapeHtml(String(pr.state || "open").toUpperCase())}</span>
        </div>
        <div class="vis-net-meta">${escapeHtml(pr.head || "")} &rarr; ${escapeHtml(pr.base || "")} (${escapeHtml(pr.user || "")})</div>
      </div>
    `).join("");

    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div>
            <div class="vis-card-title">${SVG_ICONS.globe} GitHub / Git: <strong>${escapeHtml(v.repo || v.title || "Workspace")}</strong></div>
            ${repoUrl ? `<div class="vis-card-sub"><a href="${escapeHtml(repoUrl)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(repoUrl)}</a></div>` : ""}
          </div>
          ${v.branch ? `<span class="vis-pill good">${escapeHtml(v.branch)}</span>` : ""}
        </div>
        ${v.dirty_count !== undefined ? `
          <div class="vis-kpi-row mb-2">
            <div class="vis-kpi"><span class="vis-kpi-lbl">Changed Files</span><span class="vis-kpi-val">${Number(v.dirty_count || 0)}</span></div>
            ${v.ahead !== undefined ? `<div class="vis-kpi"><span class="vis-kpi-lbl">Ahead / Behind</span><span class="vis-kpi-val">+${Number(v.ahead || 0)} / -${Number(v.behind || 0)}</span></div>` : ""}
            ${branches.length ? `<div class="vis-kpi"><span class="vis-kpi-lbl">Local Branches</span><span class="vis-kpi-val">${branches.length}</span></div>` : ""}
          </div>
        ` : ""}
        ${runHtml ? `<div class="vis-subhead mt-2">GitHub Actions CI Runs (${runs.length})</div><div class="vis-net-list">${runHtml}</div>` : ""}
        ${prHtml ? `<div class="vis-subhead mt-2">Pull Requests (${prs.length})</div><div class="vis-net-list">${prHtml}</div>` : ""}
      </div>
    `;
  }

  if (kind === "terminal") {
    const ok = Number(v.exit_code ?? (v.success ? 0 : 1)) === 0;
    const outText = String(v.stdout || v.output || "").trim();
    const errText = String(v.stderr || "").trim();
    const shellName = String(v.shell || "TERMINAL").toUpperCase();
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div>
            <div class="vis-card-title">${SVG_ICONS.dev} ${escapeHtml(shellName)} Task</div>
            <div class="vis-card-sub font-mono-target">${escapeHtml(v.command || "")}</div>
          </div>
          <span class="vis-pill ${ok ? "good" : "crit"}">EXIT ${escapeHtml(String(v.exit_code ?? (ok ? 0 : 1)))} &bull; ${Number(v.duration_ms || 0)}ms</span>
        </div>
        ${v.cwd ? `<div class="text-xs text-muted mb-2">Directory: <code>${escapeHtml(v.cwd)}</code></div>` : ""}
        ${renderScrollableCodeRegion(escapeHtml(outText || errText || "(No terminal output)"), {
          preClass: "vis-terminal-out font-mono-target",
          label: `${shellName} task output`,
        })}
      </div>
    `;
  }

  if (kind === "terminal_dev_server") {
    const srvUrl = v.url ? sanitizeUrl(v.url) : "";
    const prevBadge = (v.preview && v.preview.ok)
      ? `<span class="badge badge-subtle">HTTP ${escapeHtml(String(v.preview.status_code || 200))} &bull; ${escapeHtml(v.preview.title || "Ready")}</span>`
      : "";
    return `
      <div class="hugur-visual-card">
        <div class="dev-server-bar">
          <div>
            <div class="vis-card-title">${SVG_ICONS.dev} Dev Server Running (PID ${escapeHtml(String(v.pid || ""))})</div>
            <div class="vis-card-sub font-mono-target">${escapeHtml(v.command || "")}</div>
          </div>
          <div class="flex-center-gap">
            <span class="dev-server-url-slot flex-center-gap">
              ${srvUrl ? `<button type="button" class="btn btn-primary btn-xs btn-open-dev-preview" data-url="${escapeHtml(srvUrl)}">Open ${escapeHtml(v.url)}</button>` : `<span class="vis-pill good">RUNNING</span>`}
            </span>
            ${prevBadge}
            ${v.server_id ? `<button type="button" class="btn btn-secondary btn-xs btn-refresh-dev-preview" data-server-id="${escapeHtml(v.server_id)}">Check Link</button>` : ""}
            ${v.server_id ? `<button type="button" class="btn btn-secondary btn-xs btn-stop-dev-server" data-server-id="${escapeHtml(v.server_id)}">Stop Server</button>` : ""}
          </div>
        </div>
        ${v.cwd ? `<div class="text-xs text-muted mb-2">Directory: <code>${escapeHtml(v.cwd)}</code></div>` : ""}
        ${renderScrollableCodeRegion(escapeHtml(String(v.stdout || "Dev server started in background.")), {
          preClass: "vis-terminal-out font-mono-target",
          label: "Dev server terminal output",
        })}
      </div>
    `;
  }

  return "";
}

export function _renderColorProgressBar(pct, inverse = false, note = "") {
  return window.HugurMarkdownCore._renderColorProgressBar(pct, inverse, note);
}

export function _applyInlineMd(rawEscaped) {
  return window.HugurMarkdownCore._applyInlineMd(rawEscaped);
}

export function _isMdTableRow(line) {
  return window.HugurMarkdownCore._isMdTableRow(line);
}

export function _isMdTableSep(line) {
  return window.HugurMarkdownCore._isMdTableSep(line);
}

export function _splitTableCells(line) {
  return window.HugurMarkdownCore._splitTableCells(line);
}

export function _buildCodeBlockHeaderInnerHtml(language, previewLang, isRunnablePython) {
  return window.HugurMarkdownCore._buildCodeBlockHeaderInnerHtml(language, previewLang, isRunnablePython);
}

export function _buildCodeBlockHtml(lang, code) {
  return window.HugurMarkdownCore._buildCodeBlockHtml(lang, code);
}

export function _buildMdTableHeaderMeta(headers) {
  return window.HugurMarkdownCore._buildMdTableHeaderMeta(headers);
}

export function _renderMdTableRowCellsHtml(escapedLine, headerMeta) {
  return window.HugurMarkdownCore._renderMdTableRowCellsHtml(escapedLine, headerMeta);
}

export function formatMarkdown(text) {
  return window.HugurMarkdownCore.formatMarkdown(text);
}

// Clipboard & Regenerate Utilities
export function copyToClipboard(content, btnEl) {
  if (!content) return;
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    Promise.resolve()
      .then(() => navigator.clipboard.writeText(content))
      .then(() => {
        onCopySuccess(btnEl);
      })
      .catch(() => {
        showToast("Could not copy to clipboard", "error");
      });
  } else {
    showToast("Could not copy to clipboard", "error");
  }
}

export function onCopySuccess(btnEl) {
  showToast("Copied to clipboard!", "success");
  if (btnEl) {
    const originalText = btnEl.innerHTML;
    btnEl.innerHTML = `<svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg> <span>Copied!</span>`;
    btnEl.classList.add("copied");
    setTimeout(() => {
      btnEl.innerHTML = originalText;
      btnEl.classList.remove("copied");
    }, 2000);
  }
}

export function copyCodeBlock(btn) {
  const wrapper = btn.closest(".code-block-wrapper");
  const codeEl = wrapper ? wrapper.querySelector("code") : null;
  const text = codeEl ? (codeEl.textContent || codeEl.innerText || "") : "";
  if (!text) return;
  copyToClipboard(text, btn);
}

// Delegated click handler for dynamic UI controls under strict script-src 'self' CSP
document.addEventListener("click", (e) => {
  if (!e.target || typeof e.target.closest !== "function") return;

  const previewBtn = e.target.closest(".btn-preview-code, [data-action='preview-code-block']");
  if (previewBtn) {
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.openFromCodeBlockButton === "function") {
      window.HugurArtifactPreviewHost.openFromCodeBlockButton(previewBtn);
    }
    return;
  }

  const stopCodeBtn = e.target.closest("[data-action='stop-code-block']");
  if (stopCodeBtn) {
    const pyRunner = getSharedUiAction("HugurPythonRunner");
    if (pyRunner && typeof pyRunner.stopFromButton === "function") {
      pyRunner.stopFromButton(stopCodeBtn);
    }
    return;
  }

  const runCodeBtn = e.target.closest("[data-action='run-code-block'], .btn-run-code");
  if (runCodeBtn) {
    const pyRunner = getSharedUiAction("HugurPythonRunner");
    if (pyRunner && typeof pyRunner.runFromButton === "function") {
      pyRunner.runFromButton(runCodeBtn);
    }
    return;
  }

  const rerunCodeBtn = e.target.closest("[data-action='rerun-code-block']");
  if (rerunCodeBtn) {
    const pyRunner = getSharedUiAction("HugurPythonRunner");
    if (pyRunner && typeof pyRunner.rerunFromButton === "function") {
      pyRunner.rerunFromButton(rerunCodeBtn);
    }
    return;
  }

  const clearCodeOutputBtn = e.target.closest("[data-action='clear-code-output']");
  if (clearCodeOutputBtn) {
    const pyRunner = getSharedUiAction("HugurPythonRunner");
    if (pyRunner && typeof pyRunner.clearFromButton === "function") {
      pyRunner.clearFromButton(clearCodeOutputBtn);
    }
    return;
  }

  const copyBtn = e.target.closest(".btn-copy-code, [data-action='copy-code-block']");
  if (copyBtn) {
    copyCodeBlock(copyBtn);
    return;
  }

  const cancelPendingAttBtn = e.target.closest("[data-action='cancel-pending-attachment']");
  if (cancelPendingAttBtn) {
    cancelPendingAttachment(cancelPendingAttBtn.dataset.pendingId || "");
    return;
  }

  const previewChatAttBtn = e.target.closest("[data-action='preview-chat-attachment']");
  if (previewChatAttBtn) {
    const idx = Number(previewChatAttBtn.dataset.attIdx);
    if (!Number.isNaN(idx) && idx >= 0 && idx < currentChatAttachments.length) {
      openAttachmentPreviewModal(currentChatAttachments[idx]);
    }
    return;
  }

  const previewHistoryAttBtn = e.target.closest("[data-action='preview-history-attachment']");
  if (previewHistoryAttBtn) {
    const key = previewHistoryAttBtn.dataset.attPreviewKey || "";
    const att = key ? renderedAttachmentPreviewRegistry.get(key) : null;
    if (att) {
      openAttachmentPreviewModal(att);
    }
    return;
  }

  if (
    typeof window !== "undefined" &&
    window.HugurRichRender &&
    typeof window.HugurRichRender.handleActionClick === "function" &&
    window.HugurRichRender.handleActionClick(e.target, copyToClipboard)
  ) {
    return;
  }

  const removeAttBtn = e.target.closest("[data-action='remove-chat-attachment']");
  if (removeAttBtn) {
    const idx = Number(removeAttBtn.dataset.attIdx);
    if (!Number.isNaN(idx)) {
      removeChatAttachment(idx);
    }
    return;
  }

  const deactivateColBtn = e.target.closest("[data-action='deactivate-rag-collection']");
  if (deactivateColBtn) {
    deactivateRagCollection(deactivateColBtn.dataset.colId || "");
    return;
  }

  const fitModeBtn = e.target.closest("[data-action='set-chat-attachment-fit-mode']");
  if (fitModeBtn) {
    const idx = Number(fitModeBtn.dataset.attIdx);
    const mode = fitModeBtn.dataset.fitMode;
    if (!Number.isNaN(idx) && mode) {
      setChatAttachmentFitMode(idx, mode);
    }
    return;
  }

  const toggleDockBtn = e.target.closest("[data-action='toggle-attachment-inspector-dock']");
  if (toggleDockBtn) {
    toggleAttachmentInspectorDock();
    return;
  }

  const teamFilePill = e.target.closest("[data-action='open-team-file']");
  if (teamFilePill) {
    const projectPath = teamFilePill.dataset.projectPath || "";
    const filePath = teamFilePill.dataset.filePath || "";
    openDeliverableProjectFile(projectPath, filePath);
    return;
  }

  const genImg = e.target.closest("[data-action='open-generated-image']");
  if (genImg) {
    const imgUrl = sanitizeImageDataUrl(genImg.dataset.imageUrl || genImg.getAttribute("src") || "");
    if (imgUrl) {
      window.open(imgUrl, "_blank");
    }
    return;
  }

  const createFirstFileBtn = e.target.closest("[data-action='create-first-file']");
  if (createFirstFileBtn) {
    if (btnNewFile) btnNewFile.click();
  }
});

// Delegated keyboard activation for role="button" KaTeX copy controls (WCAG 2.2 SC 2.1.1)
document.addEventListener("keydown", (e) => {
  if (!e || !e.target || typeof e.target.closest !== "function") return;
  const isEnter = e.key === "Enter";
  const isSpace = e.key === " " || e.key === "Spacebar";
  if (!isEnter && !isSpace) return;
  if (e.altKey || e.ctrlKey || e.metaKey) return;
  const mathEl = e.target.closest("[data-action='copy-latex']");
  if (!mathEl) return;
  if (isSpace) {
    e.preventDefault();
  }
  if (
    typeof window !== "undefined" &&
    window.HugurRichRender &&
    typeof window.HugurRichRender.handleActionClick === "function"
  ) {
    window.HugurRichRender.handleActionClick(mathEl, copyToClipboard);
  }
});

export function regeneratePrompt(promptOrTarget, targetOpts = {}) {
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before regenerating", "info");
    return;
  }
  abortPendingFollowupRequest();
  clearFollowupGhostText();
  clearRenderedFollowupChips();

  let promptHint;
  let opts = targetOpts || {};
  if (promptOrTarget && typeof promptOrTarget === "object") {
    opts = promptOrTarget;
    promptHint = opts.prompt || opts.promptToRetry || "";
  } else {
    promptHint = String(promptOrTarget || "");
  }

  const session = chatSessions.find(s => s.id === activeSessionId);
  const messages = (session && Array.isArray(session.messages)) ? session.messages : [];

  let targetIdx = -1;
  if (typeof opts.msgIndex === "number" && opts.msgIndex >= 0 && opts.msgIndex < messages.length) {
    targetIdx = opts.msgIndex;
  }
  if (targetIdx === -1 && opts.sessionMsgRef) {
    targetIdx = messages.indexOf(opts.sessionMsgRef);
  }
  if (targetIdx === -1 && opts.sessionMsgId) {
    targetIdx = messages.findIndex(m => m && m.id === opts.sessionMsgId);
  }
  if (targetIdx === -1 && opts.botMsgId) {
    const el = document.getElementById(opts.botMsgId);
    const sid = el?.dataset?.sessionMsgId;
    if (sid) {
      targetIdx = messages.findIndex(m => m && m.id === sid);
    }
  }
  if (targetIdx === -1 && messages.length > 0 && !opts.botMsgId) {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i] && messages[i].role === "assistant") {
        targetIdx = i;
        break;
      }
    }
  }

  const targetRecord = targetIdx >= 0 ? messages[targetIdx] : (opts.sessionMsgRef || null);
  const targetMsgId = targetRecord ? ensureMessageId(targetRecord) : (opts.sessionMsgId || "");

  // Locate the preceding user message for this turn
  let userIdx = -1;
  const searchStart = targetIdx > 0 ? (targetIdx - 1) : (messages.length - 1);
  for (let i = searchStart; i >= 0; i--) {
    if (messages[i] && messages[i].role === "user") {
      userIdx = i;
      break;
    }
  }
  const userRecord = userIdx >= 0 ? messages[userIdx] : null;
  const promptToSend = promptHint || (targetRecord && targetRecord.userPrompt) || (userRecord && userRecord.text) || lastSentPrompt;

  if (!promptToSend) {
    showToast("No previous instruction to regenerate", "info");
    return;
  }

  // Strictly build history from messages before the target turn
  const historyCutoff = userIdx >= 0 ? userIdx : (targetIdx >= 0 ? targetIdx : messages.length);
  const effectiveHistory = buildCleanHistoryFromMessages(messages, historyCutoff);
  const attachments = (userRecord && Array.isArray(userRecord.attachments)) ? userRecord.attachments : [];
  const isTeam = typeof opts.isTeam === "boolean" ? opts.isTeam : !!(targetRecord && targetRecord.is_team) || !!(typeof toggleAgTeamMode !== "undefined" && toggleAgTeamMode && toggleAgTeamMode.checked);

  // Locate or reuse existing assistant bubble DOM element
  let botMsgId = opts.botMsgId || "";
  let botMsgEl = botMsgId ? document.getElementById(botMsgId) : null;
  if (!botMsgEl && targetMsgId && messagesList) {
    botMsgEl = messagesList.querySelector(`.message.assistant[data-session-msg-id="${targetMsgId}"]`);
    if (botMsgEl) {
      if (!botMsgEl.id) botMsgEl.id = "msg-" + Date.now();
      botMsgId = botMsgEl.id;
    }
  }
  if (!botMsgEl && messagesList) {
    const allBotEls = messagesList.querySelectorAll(".message.assistant:not(.welcome)");
    if (allBotEls.length > 0) {
      botMsgEl = allBotEls[allBotEls.length - 1];
      if (!botMsgEl.id) botMsgEl.id = "msg-" + Date.now();
      botMsgId = botMsgEl.id;
    }
  }

  const normalizeDagId = (val) => (typeof val === "string" ? val.trim() : "");
  const hasMatchingDagState =
    typeof activeDagState === "object" &&
    activeDagState !== null &&
    Boolean(activeSessionId) &&
    activeDagState.sessionId === activeSessionId;
  const activeDagPath = hasMatchingDagState && Array.isArray(activeDagState.activePath)
    ? activeDagState.activePath
    : [];

  let parentTurnId =
    normalizeDagId(opts.parentTurnId) ||
    normalizeDagId(botMsgEl?.getAttribute?.("data-parent-turn-id")) ||
    normalizeDagId(targetRecord?.parent_turn_id) ||
    normalizeDagId(userRecord?.turn_id);

  let matchedDagNode = null;
  if (!parentTurnId && activeDagPath.length > 0) {
    const targetTurnId =
      normalizeDagId(botMsgEl?.getAttribute?.("data-turn-id")) ||
      normalizeDagId(targetRecord?.turn_id);
    if (targetTurnId) {
      const dagTargetIdx = activeDagPath.findIndex((n) => n && normalizeDagId(n.turn_id) === targetTurnId);
      if (dagTargetIdx >= 0) {
        matchedDagNode = activeDagPath[dagTargetIdx];
        parentTurnId = normalizeDagId(matchedDagNode.parent_turn_id);
        if (!parentTurnId) {
          for (let i = dagTargetIdx - 1; i >= 0; i--) {
            if (activeDagPath[i] && activeDagPath[i].role === "user" && normalizeDagId(activeDagPath[i].turn_id)) {
              parentTurnId = normalizeDagId(activeDagPath[i].turn_id);
              break;
            }
          }
        }
      }
    }
    if (!parentTurnId) {
      const expectedPrompt = String((userRecord && userRecord.text) || promptToSend || "").trim();
      if (expectedPrompt) {
        for (let i = activeDagPath.length - 1; i >= 0; i--) {
          const node = activeDagPath[i];
          if (
            node &&
            node.role === "user" &&
            normalizeDagId(node.turn_id) &&
            String(node.content || "").trim() === expectedPrompt
          ) {
            matchedDagNode = node;
            parentTurnId = normalizeDagId(node.turn_id);
            break;
          }
        }
      }
    }
  }

  const topicId =
    normalizeDagId(opts.topicId) ||
    normalizeDagId(targetRecord?.topic_id) ||
    normalizeDagId(userRecord?.topic_id) ||
    normalizeDagId(matchedDagNode?.topic_id) ||
    (hasMatchingDagState ? normalizeDagId(activeDagState.activeTopicId) : "");

  if (botMsgEl) {
    resetAssistantBubbleToLoading(botMsgId, isTeam);
  } else {
    botMsgId = "msg-" + Date.now();
    appendAssistantPlaceholder(botMsgId, isTeam);
  }

  const dispatchOptions = {
    isRegenerate: true,
    regenerate: true,
    targetSessionId: activeSessionId,
    targetMsgRef: targetRecord,
    targetMsgId: targetMsgId,
    effectiveHistory,
  };
  if (parentTurnId) {
    dispatchOptions.hasExplicitParent = true;
    dispatchOptions.parentTurnId = parentTurnId;
  }
  if (topicId) {
    dispatchOptions.topicId = topicId;
  }

  if (typeof __set_lastSentPrompt === "function") {
    __set_lastSentPrompt(promptToSend);
  }
  dispatchChatRequest(promptToSend, botMsgId, attachments, userRecord, isTeam, dispatchOptions);
}


// 12. Native Desktop Context Menu & Browser Action Interception

export function formatSelectionAsBlockquote(rawText) {
  const normalized = String(rawText || "").replace(/\r\n?/g, "\n").trim();
  if (!normalized) return "";
  return normalized
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"))
    .join("\n");
}

export function insertQuoteIntoChatInput(selectedText, mode = "ask") {
  const quoteBlock = formatSelectionAsBlockquote(selectedText);
  if (!quoteBlock) return false;
  if (typeof switchTab === "function") {
    switchTab("chat");
  }
  const inputEl = chatInput || document.getElementById("chat-input");
  if (!inputEl) return false;

  const existingDraft = String(inputEl.value || "");
  const trimmedDraft = existingDraft.trim();
  let nextValue;
  if (mode === "explain") {
    nextValue = trimmedDraft
      ? `${quoteBlock}\n\nExplain this:\n${existingDraft}`
      : `${quoteBlock}\n\nExplain this in detail.`;
  } else {
    nextValue = trimmedDraft
      ? `${quoteBlock}\n\n${existingDraft}`
      : `${quoteBlock}\n\n`;
  }

  inputEl.value = nextValue;
  inputEl.dispatchEvent(new Event("input", { bubbles: true }));
  inputEl.focus();
  if (typeof inputEl.setSelectionRange === "function") {
    const endPos = inputEl.value.length;
    inputEl.setSelectionRange(endPos, endPos);
  }
  return true;
}

export function setupMessageSelectionPopover() {
  const popover = document.getElementById("msg-selection-popover");
  const btnAsk = document.getElementById("btn-sel-popover-ask");
  const btnExplain = document.getElementById("btn-sel-popover-explain");
  if (!popover) return;

  let currentSelectionText = "";

  function hidePopover() {
    if (!popover.classList.contains("hidden")) {
      popover.classList.add("hidden");
    }
    currentSelectionText = "";
  }

  function isEditableOrExcludedNode(node) {
    const el = node && node.nodeType === 1 ? node : node?.parentElement;
    if (!el || typeof el.closest !== "function") return true;
    if (
      el.closest(
        "input, textarea, [contenteditable='true'], .msg-header, .msg-footer-actions, .code-copy-btn, .btn-copy-code, .compare-col-header, .compare-col-actions, .compare-toolbar, .compare-footer-bar, .compare-council-header, summary, button, #msg-selection-popover"
      )
    ) {
      return true;
    }
    return false;
  }

  function updatePopoverFromSelection() {
    const sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      hidePopover();
      return;
    }
    const text = sel.toString().trim();
    if (!text) {
      hidePopover();
      return;
    }
    const range = sel.getRangeAt(0);
    const commonEl = range.commonAncestorContainer.nodeType === 1
      ? range.commonAncestorContainer
      : range.commonAncestorContainer.parentElement;
    if (!commonEl || typeof commonEl.closest !== "function") {
      hidePopover();
      return;
    }
    const surface = commonEl.closest(CHAT_CONTENT_SURFACE_SELECTOR);
    const startEl = range.startContainer.nodeType === 1
      ? range.startContainer
      : range.startContainer.parentElement;
    const endEl = range.endContainer.nodeType === 1
      ? range.endContainer
      : range.endContainer.parentElement;
    const startCol = startEl && typeof startEl.closest === "function"
      ? startEl.closest(".compare-column")
      : null;
    const endCol = endEl && typeof endEl.closest === "function"
      ? endEl.closest(".compare-column")
      : null;
    if (
      !surface ||
      !surface.closest(".message") ||
      startCol !== endCol ||
      isEditableOrExcludedNode(range.startContainer) ||
      isEditableOrExcludedNode(range.endContainer)
    ) {
      hidePopover();
      return;
    }

    const rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hidePopover();
      return;
    }

    currentSelectionText = text;
    popover.classList.remove("hidden");

    const popW = popover.offsetWidth || 152;
    const popH = popover.offsetHeight || 36;
    const margin = 8;
    const viewportW = window.innerWidth || 1280;
    const viewportH = window.innerHeight || 720;

    let left = rect.left + (rect.width / 2) - (popW / 2);
    let top = rect.top - popH - 8;
    if (top < margin) {
      top = rect.bottom + 8;
    }
    left = Math.max(margin, Math.min(left, viewportW - popW - margin));
    top = Math.max(margin, Math.min(top, viewportH - popH - margin));

    popover.style.left = `${Math.round(left)}px`;
    popover.style.top = `${Math.round(top)}px`;
  }

  document.addEventListener("mouseup", (e) => {
    if (popover.contains(e.target)) return;
    setTimeout(updatePopoverFromSelection, 0);
  });

  document.addEventListener("keyup", (e) => {
    if (e.key === "Escape") {
      hidePopover();
      return;
    }
    if (popover.contains(e.target)) return;
    updatePopoverFromSelection();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !popover.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      hidePopover();
    }
  });

  document.addEventListener("mousedown", (e) => {
    if (!popover.contains(e.target)) {
      hidePopover();
    }
  });

  const msgContainer = messagesList || document.getElementById("messages-list");
  if (msgContainer) {
    msgContainer.addEventListener("scroll", hidePopover, { passive: true });
  }
  window.addEventListener("scroll", hidePopover, { passive: true });
  window.addEventListener("resize", hidePopover);
  window.addEventListener("blur", hidePopover);

  btnAsk?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const quoted = currentSelectionText || (window.getSelection ? window.getSelection().toString().trim() : "");
    hidePopover();
    window.getSelection?.()?.removeAllRanges();
    insertQuoteIntoChatInput(quoted, "ask");
  });

  btnExplain?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const quoted = currentSelectionText || (window.getSelection ? window.getSelection().toString().trim() : "");
    hidePopover();
    window.getSelection?.()?.removeAllRanges();
    insertQuoteIntoChatInput(quoted, "explain");
  });
}

export function setupDesktopContextMenu() {
  const ctxMenu = document.getElementById("desktop-context-menu");
  const ctxCopy = document.getElementById("ctx-copy");
  const ctxCut = document.getElementById("ctx-cut");
  const ctxPaste = document.getElementById("ctx-paste");
  const ctxQuoteChat = document.getElementById("ctx-quote-chat");
  const ctxExplainSelection = document.getElementById("ctx-explain-selection");
  const ctxWebSearch = document.getElementById("ctx-web-search");
  const ctxSearchDivider = document.getElementById("ctx-search-divider");
  const ctxSelectAll = document.getElementById("ctx-select-all");

  let activeTarget = null;
  let activeSelectedText = "";

  function getMenuItems() {
    return ctxMenu ? Array.from(ctxMenu.querySelectorAll(".ctx-item")) : [];
  }

  function getFocusableItems() {
    return getMenuItems().filter((btn) => btn.style.display !== "none" && !btn.disabled);
  }

  function setRovingFocus(targetBtn) {
    getMenuItems().forEach((btn) => {
      btn.setAttribute("tabindex", btn === targetBtn ? "0" : "-1");
    });
    if (targetBtn) targetBtn.focus();
  }

  function hideContextMenu(options = {}) {
    if (!ctxMenu || ctxMenu.classList.contains("hidden")) return;
    const { restoreFocus = false } = options || {};
    ctxMenu.classList.add("hidden");
    getMenuItems().forEach((btn) => btn.setAttribute("tabindex", "-1"));
    if (restoreFocus && activeTarget && activeTarget.isConnected && typeof activeTarget.focus === "function") {
      activeTarget.focus();
    }
  }

  // Intercept Right-Click Globally to Eliminate Browser Devtools/Save-As Menu
  window.addEventListener("contextmenu", (e) => {
    e.preventDefault(); // Eliminates default browser context menu (Inspect, Save as, etc.)

    activeTarget = e.target;
    activeSelectedText = window.getSelection() ? window.getSelection().toString().trim() : "";

    const isEditable = activeTarget && (
      activeTarget.tagName === "INPUT" ||
      activeTarget.tagName === "TEXTAREA" ||
      activeTarget.isContentEditable
    );

    // If neither editable nor has selected text, keep clean desktop window feel (no popup)
    if (!isEditable && !activeSelectedText) {
      hideContextMenu({ restoreFocus: false });
      return;
    }

    if (!ctxMenu) return;

    // Toggle menu actions
    if (ctxCut) ctxCut.style.display = isEditable ? "flex" : "none";
    if (ctxPaste) ctxPaste.style.display = isEditable ? "flex" : "none";
    if (ctxCopy) ctxCopy.disabled = !activeSelectedText && !isEditable;

    if (activeSelectedText) {
      if (ctxQuoteChat) ctxQuoteChat.style.display = "flex";
      if (ctxExplainSelection) ctxExplainSelection.style.display = "flex";
      if (ctxWebSearch) {
        ctxWebSearch.style.display = "flex";
        const shortQ = activeSelectedText.length > 20 ? activeSelectedText.slice(0, 18) + "..." : activeSelectedText;
        const textSpan = document.getElementById("ctx-web-search-text");
        if (textSpan) textSpan.textContent = `Search Web for "${shortQ}"`;
      }
      if (ctxSearchDivider) ctxSearchDivider.style.display = "block";
    } else {
      if (ctxQuoteChat) ctxQuoteChat.style.display = "none";
      if (ctxExplainSelection) ctxExplainSelection.style.display = "none";
      if (ctxWebSearch) ctxWebSearch.style.display = "none";
      if (ctxSearchDivider) ctxSearchDivider.style.display = "none";
    }

    // Position context menu
    ctxMenu.classList.remove("hidden");
    const menuWidth = ctxMenu.offsetWidth || 200;
    const menuHeight = ctxMenu.offsetHeight || 160;
    let posX = e.clientX;
    let posY = e.clientY;

    // Keyboard-triggered contextmenu (Shift+F10 / ContextMenu key) reports (0, 0)
    if (posX === 0 && posY === 0 && activeTarget && typeof activeTarget.getBoundingClientRect === "function") {
      const rect = activeTarget.getBoundingClientRect();
      posX = rect.left + Math.min(24, rect.width / 2);
      posY = rect.bottom + 4;
    }

    if (posX + menuWidth > window.innerWidth) posX = window.innerWidth - menuWidth - 8;
    if (posY + menuHeight > window.innerHeight) posY = window.innerHeight - menuHeight - 8;

    ctxMenu.style.left = `${Math.max(8, posX)}px`;
    ctxMenu.style.top = `${Math.max(8, posY)}px`;

    // Move roving focus to the first visible enabled item
    const focusable = getFocusableItems();
    if (focusable.length > 0) {
      setRovingFocus(focusable[0]);
    }
  });

  // Keyboard navigation within context menu (WAI-ARIA APG Menu pattern)
  ctxMenu?.addEventListener("keydown", (e) => {
    if (ctxMenu.classList.contains("hidden")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    if (e.key === "Tab") {
      e.preventDefault();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    const focusable = getFocusableItems();
    if (focusable.length === 0) return;

    const currentIndex = focusable.indexOf(document.activeElement);

    if (e.key === "ArrowDown") {
      e.preventDefault();
      const nextIndex = currentIndex === -1 ? 0 : (currentIndex + 1) % focusable.length;
      setRovingFocus(focusable[nextIndex]);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const prevIndex = currentIndex === -1 ? focusable.length - 1 : (currentIndex - 1 + focusable.length) % focusable.length;
      setRovingFocus(focusable[prevIndex]);
    } else if (e.key === "Home") {
      e.preventDefault();
      setRovingFocus(focusable[0]);
    } else if (e.key === "End") {
      e.preventDefault();
      setRovingFocus(focusable[focusable.length - 1]);
    }
  });

  // Hide context menu on click, blur, or resize
  window.addEventListener("click", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("blur", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("resize", () => hideContextMenu({ restoreFocus: false }));

  // Context Actions
  ctxCopy?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeSelectedText) {
      copyToClipboard(activeSelectedText);
    } else if (activeTarget && typeof activeTarget.value === "string") {
      copyToClipboard(activeTarget.value);
    }
  });

  ctxCut?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      const start = activeTarget.selectionStart || 0;
      const end = activeTarget.selectionEnd || activeTarget.value.length;
      const sel = activeTarget.value.substring(start, end);
      if (sel) {
        copyToClipboard(sel);
        activeTarget.setRangeText("", start, end, "end");
        activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
  });

  ctxPaste?.addEventListener("click", async () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      try {
        const text = await navigator.clipboard?.readText();
        if (text) {
          const start = activeTarget.selectionStart || activeTarget.value.length;
          const end = activeTarget.selectionEnd || start;
          activeTarget.setRangeText(text, start, end, "end");
          activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } catch {
        showToast("Please press Ctrl+V to paste into field", "info");
      }
    }
  });

  ctxQuoteChat?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      insertQuoteIntoChatInput(activeSelectedText, "ask");
    }
  });

  ctxExplainSelection?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      insertQuoteIntoChatInput(activeSelectedText, "explain");
    }
  });

  ctxWebSearch?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      switchTab("chat");
      if (chatInput) {
        chatInput.value = `/web ${activeSelectedText}`;
        chatInput.focus();
      }
    }
  });

  ctxSelectAll?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.select === "function") {
      activeTarget.focus();
      activeTarget.select();
    } else {
      window.getSelection()?.selectAllChildren(document.body);
    }
  });

  // Capture-phase Escape tracker: ensures open modals/popups take precedence over generation abort
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const paletteModal = document.getElementById("command-palette-modal");
    if (paletteModal && !paletteModal.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      closeCommandPalette();
      return;
    }
    const shortcutsModal = document.getElementById("shortcuts-help-modal");
    if (shortcutsModal && !shortcutsModal.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      closeShortcutsHelpModal();
      return;
    }
    const chatFindBar = document.getElementById("chat-find-bar");
    const hasModalBackdrop = Array.from(document.querySelectorAll(".modal-backdrop")).some(isElementVisibleOverlay);
    if (!hasModalBackdrop && isElementVisibleOverlay(chatFindBar)) {
      e.preventDefault();
      e.stopPropagation();
      if (typeof closeChatFindBar === "function") {
        closeChatFindBar({ restoreFocus: true });
      }
      return;
    }
    if (hasOpenOverlayForEscape()) {
      e.__hugurEscapeHandledOverlay = true;
    }
  }, true);

  // Desktop Global Shortcuts & Browser Interceptions
  window.addEventListener("keydown", (e) => {
    if (shouldBlockGlobalShortcutForModal(e)) return;
    const modKey = e.ctrlKey || e.metaKey;
    const target = e.target;
    const isEditableTarget = Boolean(
      target &&
        (target.isContentEditable ||
          target.closest?.("input, textarea, select, [contenteditable='true']"))
    );

    // 1. Toggle Light / Dark Mode: Ctrl + Shift + D (Ctrl + Shift + L is dedicated to Developer Logs)
    if (modKey && e.shiftKey && !e.altKey && (e.key === "D" || e.key === "d")) {
      e.preventDefault();
      const next = (currentColorMode === "light") ? "dark" : "light";
      setColorMode(next);
      showToast(`Switched to ${next.toUpperCase()} mode theme!`, "info", "Theme Changed");
      return;
    }

    // 1b. Toggle Sidebar Rail: Ctrl + B
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "b" || e.key === "B")) {
      e.preventDefault();
      toggleSidebarCollapse();
      return;
    }

    // 2. Toggle Command Palette: Ctrl + K / Cmd + K
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      toggleCommandPalette();
      return;
    }

    // 2a. In-Chat Find Bar: Ctrl + F / Cmd + F (only on Chat tab; let Projects editor handle its own find)
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "f" || e.key === "F")) {
      if (currentTab === "chat" && typeof openChatFindBar === "function") {
        e.preventDefault();
        openChatFindBar();
        return;
      }
    }

    // 2a-ii. Sidebar Saved Chats Search: Ctrl + Shift + F / Cmd + Shift + F
    if (modKey && e.shiftKey && !e.altKey && (e.key === "f" || e.key === "F")) {
      if (typeof focusSidebarChatSearch === "function") {
        e.preventDefault();
        focusSidebarChatSearch();
        return;
      }
    }

    // 2b. New Chat Session: Ctrl + N / Cmd + N
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      (async () => {
        if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
        const prevTemp = chatSessions.find((s) => s.id === activeSessionId && s.ephemeral);
        if (prevTemp) discardTemporarySession(prevTemp.id);
        createNewChatSession();
      })();
      return;
    }

    // Temporary Chat: Ctrl + Shift + Quote
    if (modKey && e.shiftKey && !e.altKey && (e.key === "'" || e.key === '"' || e.code === "Quote")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      toggleTemporaryChatMode();
      return;
    }

    // New Chat Folder: Ctrl + Shift + N
    if (modKey && e.shiftKey && !e.altKey && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      if (typeof createChatFolder === "function") createChatFolder({ startRename: true });
      return;
    }

    // Keyboard Shortcuts Help: Ctrl + / or Cmd + /
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "/" || e.code === "Slash")) {
      e.preventDefault();
      toggleShortcutsHelpModal();
      return;
    }

    // 2d. Escape: Close remaining open modal/popup first, else stop active chat generation
    if (e.key === "Escape") {
      if (e.__hugurEscapeHandledOverlay) {
        if (!e.defaultPrevented) {
          closeTopmostGenericModal();
        }
        return;
      }
      if (!e.defaultPrevented && isSessionGenerating(activeSessionId)) {
        e.preventDefault();
        stopCurrentChatGeneration();
      }
      return;
    }

    // 3. Tab switching shortcuts: Ctrl/Cmd + 1..8 (when not inside an editable target)
    if (modKey && !e.shiftKey && !e.altKey && e.key >= "1" && e.key <= "8") {
      if (!isEditableTarget) {
        e.preventDefault();
        const tabs = ["chat", "cowork", "projects", "skills", "models", "cloud", "developer", "settings"];
        const idx = parseInt(e.key, 10) - 1;
        if (tabs[idx]) {
          switchTab(tabs[idx]);
        }
        return;
      }
    }

    // 4. Block Developer Tools and Save-As Browser Key Shortcuts
    if (
      e.key === "F12" ||
      (e.ctrlKey && e.shiftKey && ["I", "i", "J", "j", "C", "c"].includes(e.key)) ||
      (e.ctrlKey && ["u", "U", "s", "S", "p", "P"].includes(e.key))
    ) {
      // Allow Ctrl+S specifically inside code editor to save file
      if ((e.key === "s" || e.key === "S") && currentTab === "projects") {
        e.preventDefault();
        if (!btnSaveFile?.disabled) {
          saveCurrentProjectFile();
        }
        return;
      }
      e.preventDefault();
    }
  });

  // Cowork Subnav Switcher
  let coworkSubnavController = null;
  function handleCoworkSubnavSideEffects(subview) {
    if (subview === "team") {
      loadTeamRoster();
    } else if (subview === "sessions") {
      if (_officeRenderDirty && _lastOfficeState && isVirtualOfficeVisible()) {
        flushVirtualOfficeRender({ forceWires: true });
      } else if (_lastOfficeState) {
        requestAnimationFrame(() => renderOfficeWires(_lastOfficeState.current_handoff || null, { force: true }));
      } else {
        fetchOfficeStatusOnce(_activeOfficeRunId, "");
      }
    }
  }

  function switchCoworkSubnav(subview) {
    if (coworkSubnavController) {
      coworkSubnavController.sync(subview);
    }
    handleCoworkSubnavSideEffects(subview);
  }
  registerSharedUiAction("switchCoworkSubnav", switchCoworkSubnav);

  function initCoworkSubnav() {
    coworkSubnavController = AriaTabController.createTablist({
      container: ".cowork-subnav-bar",
      tabSelector: ".cowork-subnav-btn",
      idPrefix: "cowork-tab",
      label: "Cowork workstation views",
      getKey: (btn) => btn.getAttribute("data-subview"),
      getPanel: (key) => document.getElementById(`cowork-subview-${key}`),
      onSelect: (target) => handleCoworkSubnavSideEffects(target),
    });
  }
  initCoworkSubnav();

  // Attach Cowork UI Handlers
  document.getElementById("btn-refresh-cowork")?.addEventListener("click", () => {
    loadCoworkData();
    loadTeamRoster();
  });

  async function handleMountCoworkFolderClick(e) {
    const mountBtn = e.currentTarget || e.target?.closest?.("button");
    const pickRes = await fetchBridgeJson("/api/utils/select_folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Select Local Folder to Mount in Cowork" }),
      timeoutMs: 120000,
    });
    if (!pickRes.ok || !pickRes.data) {
      const msg = pickRes.message || "Could not open folder picker.";
      WorkspaceContextStore.setError(msg);
      showToast(msg, "error", "Mount Failed");
      return;
    }
    const picked = pickRes.data;
    if (!picked.success || !picked.path) {
      if (picked.error && !picked.cancelled) {
        WorkspaceContextStore.setError(picked.error);
        showToast(picked.error, "error", "Mount Failed");
      }
      return;
    }
    const folderName = picked.name || picked.path.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
    const connectRes = await WorkspaceContextStore.connectFolder({
      path: picked.path,
      name: folderName,
      button: mountBtn,
      busyLabel: "Mounting...",
    });
    if (connectRes.ok) {
      showToast(`Mounted folder '${folderName}' into Cowork.`, "success", "Folder Connected");
    }
  }

  document.getElementById("btn-cowork-mount-folder")?.addEventListener("click", handleMountCoworkFolderClick);
  document.getElementById("btn-cowork-hub-mount-folder")?.addEventListener("click", handleMountCoworkFolderClick);

  // Unified Run Composer Advanced Options: Folder & Model Selectors
  const coworkFolderSelect = document.getElementById("cowork-run-folder");
  const btnCoworkBrowseFolder = document.getElementById("btn-cowork-browse-folder");
  const coworkFolderHint = document.getElementById("cowork-run-folder-hint");
  const coworkFolderError = document.getElementById("cowork-run-folder-error");

  function _setRunFolderError(msg) {
    if (!coworkFolderError) return;
    const text = String(msg || "").trim();
    coworkFolderError.textContent = text;
    coworkFolderError.classList.toggle("hidden", !text);
  }

  function _renderRunComposerFolderOptions(folders, { preferredValue = null } = {}) {
    if (!coworkFolderSelect) return;
    const prevVal = preferredValue !== null ? String(preferredValue) : coworkFolderSelect.value;
    coworkFolderSelect.innerHTML = `<option value="">Use Active Project Directory</option>`;
    let matched = false;
    if (activeProjectPath) {
      const opt = document.createElement("option");
      opt.value = activeProjectPath;
      opt.textContent = `Active Project: ${activeProjectName || activeProjectPath}`;
      if (!prevVal || pathsMatch(prevVal, activeProjectPath)) {
        opt.selected = true;
        matched = true;
      }
      coworkFolderSelect.appendChild(opt);
    }
    if (Array.isArray(folders)) {
      folders.forEach((f) => {
        if (f && f.host_path && (!activeProjectPath || !pathsMatch(f.host_path, activeProjectPath))) {
          const opt = document.createElement("option");
          opt.value = f.host_path;
          opt.textContent = `Mounted: ${f.name} (${f.host_path})`;
          if (prevVal && pathsMatch(prevVal, f.host_path)) {
            opt.selected = true;
            matched = true;
          }
          coworkFolderSelect.appendChild(opt);
        }
      });
    }
    if (!matched) {
      coworkFolderSelect.value = "";
    }
    const finalVal = coworkFolderSelect.value;
    if (coworkFolderHint) {
      if (finalVal && (!activeProjectPath || !pathsMatch(finalVal, activeProjectPath))) {
        coworkFolderHint.textContent = `Target folder override: ${finalVal}`;
      } else if (activeProjectPath) {
        coworkFolderHint.textContent = `Active target: ${activeProjectPath}`;
      } else {
        coworkFolderHint.textContent = "Defaults to the active project directory in the top bar.";
      }
    }
    WorkspaceContextStore.setActiveRunFolder(finalVal || activeProjectPath || "");
  }

  function populateCoworkRunComposerSelectors(options = {}) {
    if (coworkFolderSelect) {
      if (options && Array.isArray(options.folders)) {
        _renderRunComposerFolderOptions(options.folders, {
          preferredValue: options.preferredValue !== undefined ? options.preferredValue : null,
        });
      } else {
        const snap = WorkspaceContextStore.getSnapshot();
        _renderRunComposerFolderOptions(snap.folders);
        if (!snap.loaded) {
          WorkspaceContextStore.refreshFolders().then((res) => {
            if (res && res.ok) {
              _renderRunComposerFolderOptions(res.folders);
            }
          });
        }
      }
    }

    const modelSel = document.getElementById("cowork-run-model");
    if (modelSel) {
      const prevModel = modelSel.value || "";
      modelSel.innerHTML = buildGroupedModelOptionsHtml(prevModel, true, availableModels);
    }
  }
  registerSharedUiAction("populateCoworkRunComposerSelectors", populateCoworkRunComposerSelectors);

  coworkFolderSelect?.addEventListener("change", () => {
    _setRunFolderError("");
    const val = coworkFolderSelect.value;
    WorkspaceContextStore.setActiveRunFolder(val || activeProjectPath || "");
    if (coworkFolderHint) {
      coworkFolderHint.textContent = val
        ? `Target folder override: ${val}`
        : "Defaults to the active project directory in the top bar.";
    }
    if (teamTargetProjNote) {
      if (val) {
        teamTargetProjNote.textContent = `Target: ${val}`;
      } else if (activeProjectPath && activeProjectName) {
        teamTargetProjNote.textContent = `Target: ${activeProjectName} (${activeProjectPath})`;
      } else {
        teamTargetProjNote.textContent = "Target: Active project directory";
      }
    }
  });

  btnCoworkBrowseFolder?.addEventListener("click", async () => {
    const origHtml = btnCoworkBrowseFolder.innerHTML;
    try {
      btnCoworkBrowseFolder.disabled = true;
      btnCoworkBrowseFolder.innerHTML = "<span>Browsing...</span>";
      const picked = await openNativeFolderDialog("Select Cowork Workspace Folder", activeProjectPath || "");
      btnCoworkBrowseFolder.disabled = false;
      btnCoworkBrowseFolder.innerHTML = origHtml;

      if (picked && picked.path) {
        const folderPath = picked.path;
        const folderName = picked.name || folderPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
        const prevValue = coworkFolderSelect ? coworkFolderSelect.value : "";
        const prevHint = coworkFolderHint ? coworkFolderHint.textContent : "";
        const prevNote = teamTargetProjNote ? teamTargetProjNote.textContent : "";
        let tempOption = null;

        _setRunFolderError("");
        let found = false;
        if (coworkFolderSelect) {
          for (let i = 0; i < coworkFolderSelect.options.length; i++) {
            if (pathsMatch(coworkFolderSelect.options[i].value, folderPath)) {
              coworkFolderSelect.selectedIndex = i;
              found = true;
              break;
            }
          }
          if (!found) {
            tempOption = document.createElement("option");
            tempOption.value = folderPath;
            tempOption.textContent = `Connecting: ${folderName} (${folderPath})`;
            tempOption.selected = true;
            coworkFolderSelect.appendChild(tempOption);
          }
        }

        const connectRes = await WorkspaceContextStore.connectFolder({
          path: folderPath,
          name: folderName,
        });

        if (!connectRes.ok) {
          if (tempOption && tempOption.parentNode) {
            tempOption.remove();
          }
          if (coworkFolderSelect) {
            coworkFolderSelect.value = prevValue;
          }
          if (coworkFolderHint) coworkFolderHint.textContent = prevHint;
          if (teamTargetProjNote) teamTargetProjNote.textContent = prevNote;
          const errMsg = connectRes.error || `Could not connect folder '${folderName}'.`;
          _setRunFolderError(errMsg);
          showToast(errMsg, "error", "Mount Failed");
          return;
        }

        _setRunFolderError("");
        _renderRunComposerFolderOptions(connectRes.folders || WorkspaceContextStore.getSnapshot().folders, {
          preferredValue: folderPath,
        });
        if (coworkFolderHint) {
          coworkFolderHint.textContent = `Target folder override: ${folderPath}`;
        }
        if (teamTargetProjNote) {
          teamTargetProjNote.textContent = `Target: ${folderName} (${folderPath})`;
        }
        showToast(`Workspace folder connected: ${folderName}`, "success", "Folder Connected");
      }
    } catch (err) {
      btnCoworkBrowseFolder.disabled = false;
      btnCoworkBrowseFolder.innerHTML = origHtml;
      console.error("Browse folder error:", err);
      const errMsg = `Error browsing folder: ${err?.message || err}`;
      _setRunFolderError(errMsg);
      showToast(errMsg, "error", "Browse Failed");
    }
  });


  // Modal Handlers for Author Writing Style & Tone Calibration
  const styleModal = document.getElementById("writing-style-modal");
  const styleModalForm = document.getElementById("writing-style-modal-form");
  const btnCloseStyleModal = document.getElementById("btn-close-style-modal");
  const btnCancelStyleModal = document.getElementById("btn-cancel-style-modal");

  function openStyleModal() {
    if (!styleModal) return;
    const sampleInp = document.getElementById("style-modal-samples");
    if (sampleInp) sampleInp.value = "";
    styleModal.classList.remove("hidden");
    sampleInp?.focus();
  }

  function closeStyleModal() {
    if (styleModal) styleModal.classList.add("hidden");
  }

  document.getElementById("btn-cowork-voice-setup")?.addEventListener("click", openStyleModal);
  btnCloseStyleModal?.addEventListener("click", closeStyleModal);
  btnCancelStyleModal?.addEventListener("click", closeStyleModal);
  styleModal?.addEventListener("click", (e) => {
    if (e.target === styleModal) closeStyleModal();
  });

  styleModalForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const samples = document.getElementById("style-modal-samples")?.value?.trim();
    const tone = document.getElementById("style-modal-tone")?.value || "concise, direct, technical";

    if (!samples || samples.length < 20) {
      showToast("Please provide at least 20 characters of authentic writing.", "info", "Calibration");
      return;
    }

    const submitBtn = document.getElementById("btn-submit-style-modal");
    const result = await runBridgeAction("/api/cowork/voice/analyze", {
      body: { samples: [samples], tone },
      button: submitBtn,
      busyLabel: "Analyzing...",
      errorTitle: "Style Error",
      errorMessage: "Could not calibrate writing style.",
    });
    if (result.ok) {
      showToast("Author writing style & tone persona successfully calibrated!", "success", "Style Calibrated");
      closeStyleModal();
      await loadCoworkVoiceProfile();
    }
  });

  // Modal Handlers for Cowork Author Handoff Verification
  const handoffModal = document.getElementById("cowork-handoff-modal");
  const handoffForm = document.getElementById("cowork-handoff-form");
  const btnCloseHandoffModal = document.getElementById("btn-close-cowork-handoff-modal");
  const btnCancelHandoffModal = document.getElementById("btn-cancel-cowork-handoff-modal");

  function closeCoworkHandoffModal() {
    if (!handoffModal) return;
    handoffModal.classList.add("hidden");
    delete handoffModal.dataset.taskId;
  }
  registerSharedUiAction("closeCoworkHandoffModal", closeCoworkHandoffModal);

  function openCoworkHandoffModal(task) {
    if (!handoffModal || !task) return;
    const tid = String(task.task_id || "").trim();
    if (!tid) return;

    handoffModal.dataset.taskId = tid;
    const idBadge = document.getElementById("cowork-handoff-task-id");
    const summaryEl = document.getElementById("cowork-handoff-summary");
    const decisionsEl = document.getElementById("cowork-handoff-decisions");
    const risksEl = document.getElementById("cowork-handoff-risks");
    const verifiedEl = document.getElementById("cowork-handoff-verified");

    if (idBadge) idBadge.textContent = `#${tid}`;

    const checklist = Array.isArray(task.checklist) ? task.checklist : [];
    const completedItems = checklist
      .filter((item) => item && item.completed)
      .map((item) => String(item.description || item.title || item.step || "").trim())
      .filter(Boolean);
    const pendingItems = checklist
      .filter((item) => item && !item.completed)
      .map((item) => String(item.description || item.title || item.step || "").trim())
      .filter(Boolean);

    if (summaryEl) {
      summaryEl.innerHTML = "";
      const titleRow = document.createElement("div");
      titleRow.className = "text-xs font-semibold";
      titleRow.textContent = `${task.title || "Cowork Task"} (${String(task.status || "PENDING").toUpperCase()})`;
      summaryEl.appendChild(titleRow);

      const summaryText = String(task.result_summary || task.goal || "").trim();
      if (summaryText) {
        const descRow = document.createElement("div");
        descRow.className = "text-xs text-muted";
        descRow.textContent = summaryText;
        summaryEl.appendChild(descRow);
      }

      const checklistRow = document.createElement("div");
      checklistRow.className = "text-xs font-mono text-muted";
      checklistRow.textContent = `Checklist: ${completedItems.length}/${checklist.length} completed`;
      summaryEl.appendChild(checklistRow);
    }

    const defaultDecisions = [];
    if (completedItems.length > 0) {
      defaultDecisions.push(...completedItems);
    } else if (typeof task.result_summary === "string" && task.result_summary.trim()) {
      defaultDecisions.push(task.result_summary.trim());
    }
    if (decisionsEl) decisionsEl.value = defaultDecisions.join("\n");

    const defaultRisks = [];
    if (typeof task.last_stall_reason === "string" && task.last_stall_reason.trim()) {
      defaultRisks.push(`Last stall recovery: ${task.last_stall_reason.trim()}`);
    }
    if (pendingItems.length > 0) {
      defaultRisks.push(...pendingItems.map((p) => `Remaining checklist item: ${p}`));
    }
    if (risksEl) risksEl.value = defaultRisks.join("\n");

    // Never fabricate default verification commands; start blank for user confirmation.
    if (verifiedEl) verifiedEl.value = "";

    handoffModal.classList.remove("hidden");
    decisionsEl?.focus();
  }
  registerSharedUiAction("openCoworkHandoffModal", openCoworkHandoffModal);

  btnCloseHandoffModal?.addEventListener("click", closeCoworkHandoffModal);
  btnCancelHandoffModal?.addEventListener("click", closeCoworkHandoffModal);
  handoffModal?.addEventListener("click", (e) => {
    if (e.target === handoffModal) closeCoworkHandoffModal();
  });

  handoffForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const tid = String(handoffModal?.dataset?.taskId || "").trim();
    if (!tid) return;

    const parseLines = (raw) =>
      String(raw || "")
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);

    const decisions = parseLines(document.getElementById("cowork-handoff-decisions")?.value);
    const risks = parseLines(document.getElementById("cowork-handoff-risks")?.value);
    const verified = parseLines(document.getElementById("cowork-handoff-verified")?.value);
    const submitBtn = document.getElementById("btn-submit-cowork-handoff-modal");

    const result = await runBridgeAction("/api/cowork/tasks/handoff", {
      body: {
        task_id: tid,
        decisions,
        risks,
        verified,
      },
      button: submitBtn,
      busyLabel: "Generating...",
      errorTitle: "Handoff Error",
      errorMessage: "Could not generate author handoff.",
    });

    if (result.ok) {
      closeCoworkHandoffModal();
      showToast(`Author handoff generated for task #${tid}!`, "success", "Handoff Created");
      await showPaiAlert({
        title: `Author Handoff (#${tid})`,
        badge: "Code Tour & Handoff",
        message: "Structured architectural handoff and verification summary.",
        code: (result.data && result.data.handoff) || "",
        confirmText: "Close",
      });
    }
  });
}

// Cross-module state setters
export function __set__isSoftwareUpdateActive(next) {
  _isSoftwareUpdateActive = next;
  return _isSoftwareUpdateActive;
}
