// HUGUR Studio ES Module: models/model_storage.js
import { openNativeFileDialog, openNativeFolderDialog } from "../chat/renderer.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  btnPullModel,
  btnRefreshModels,
  fetchBridgeJson,
  pullModelNameInput,
} from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import {
  __set_currentInstallTargetPath,
  activeDownloadingModelTag,
  cancelActiveDownload,
  checkInstallPathStorage,
  closeDeleteModelModal,
  currentInstallTargetModel,
  currentInstallTargetPath,
  isDownloadPaused,
  isModelDownloading,
  isSameModelTag,
  latestRecommendedModels,
  loadInstalledModels,
  loadRecommendedModels,
  openModelInstallModal,
  pauseActiveDownload,
  pendingDeleteBtn,
  pendingDeleteModel,
  renderRecommendedModels,
  resumeActiveDownload,
  startModelDownload,
} from "./hardware_fit.js";
import {
  _modalA11yController,
  addHubWatchFolder,
  initModelHub,
  loadHubWatchFolders,
} from "./model_hub.js";
import { escapeHtml } from "../settings/updater_controller.js";
import {
  API_BASE,
  hugurCapabilities,
  registerUiActionHandlers,
  uiActionHandlers,
} from "../state/store.js";

export let recommendedCategoryFilter = "all";
export let recommendedSearchQuery = "";

export function openHubImportDrawer(...args) {
  return uiActionHandlers.openHubImportDrawer?.(...args);
}
export function closeHubImportDrawer(...args) {
  return uiActionHandlers.closeHubImportDrawer?.(...args);
}
// 6. Models Management & Recommended Models
export function setupModels() {
  if (btnRefreshModels) {
    btnRefreshModels.addEventListener("click", () => {
      loadInstalledModels({ forceFit: true });
      if (typeof loadHubWatchFolders === "function") loadHubWatchFolders();
    });
  }
  if (typeof initModelHub === "function") {
    initModelHub();
  }

  const btnRefreshRec = document.getElementById("btn-refresh-recommended");
  const recSyncStatus = document.getElementById("recommended-sync-status");
  if (btnRefreshRec) {
    btnRefreshRec.addEventListener("click", async () => {
      btnRefreshRec.disabled = true;
      if (recSyncStatus) recSyncStatus.textContent = "Checking remote catalog...";
      try {
        const res = await fetch(`${API_BASE}/api/models/recommended/refresh`, { method: "POST" });
        const data = await res.json();
        if (data.recommended) {
          renderRecommendedModels(data.recommended);
          const sync = data.sync || {};
          if (sync.synced) {
            if (recSyncStatus) {
              recSyncStatus.textContent = sync.added_count > 0
                ? `Synced just now (+${sync.added_count} new)`
                : "Synced just now";
            }
            showToast(sync.message || "Recommended models catalog synced from remote feed.", "success", "Catalog Synced");
          } else if (sync.source === "offline_cache") {
            if (recSyncStatus) recSyncStatus.textContent = "Offline · cached defaults";
            showToast(sync.message || "Offline Mode active; using cached default catalog.", "info", "Offline Catalog");
          } else {
            if (recSyncStatus) recSyncStatus.textContent = "Fallback · cached defaults";
            showToast(sync.message || "Remote feed unavailable; using cached defaults.", "warning", "Cached Defaults");
          }
        }
      } catch (err) {
        if (recSyncStatus) recSyncStatus.textContent = "Sync failed";
        showToast(`Failed to refresh catalog: ${err.message}`, "error");
      } finally {
        btnRefreshRec.disabled = false;
      }
    });
  }

  // Recommended Models inline search & category filter pills
  const recFilterInput = document.getElementById("recommended-filter-input");
  if (recFilterInput) {
    recFilterInput.addEventListener("input", () => {
      recommendedSearchQuery = recFilterInput.value.trim().toLowerCase();
      renderRecommendedModels(latestRecommendedModels);
    });
  }

  const recCategoryPills = document.getElementById("recommended-category-pills");
  if (recCategoryPills) {
    recCategoryPills.addEventListener("click", (e) => {
      const btn = e.target.closest(".rec-category-pill");
      if (!btn) return;
      const cat = (btn.getAttribute("data-category") || "all").toLowerCase();
      recommendedCategoryFilter = cat;
      recCategoryPills.querySelectorAll(".rec-category-pill").forEach((pill) => {
        const isActive = pill === btn;
        pill.classList.toggle("active", isActive);
        pill.setAttribute("aria-pressed", isActive ? "true" : "false");
      });
      renderRecommendedModels(latestRecommendedModels);
    });
  }

  // Unified Import Local Model Slide-Over Drawer (Single GGUF File | Watch Folder)
  const hubImportDrawer = document.getElementById("hub-import-drawer");
  const hubImportDrawerBackdrop = document.getElementById("hub-import-drawer-backdrop");
  const btnCloseHubImportDrawer = document.getElementById("btn-close-hub-import-drawer");
  const tabImportSingleGguf = document.getElementById("tab-import-single-gguf");
  const tabImportWatchFolder = document.getElementById("tab-import-watch-folder");
  const panelImportSingleGguf = document.getElementById("panel-import-single-gguf");
  const panelImportWatchFolder = document.getElementById("panel-import-watch-folder");
  const ggufPathInput = document.getElementById("gguf-import-path");
  const btnBrowseGguf = document.getElementById("btn-browse-gguf");
  const ggufPreviewBox = document.getElementById("gguf-inspect-preview");
  const ggufErrorBox = document.getElementById("gguf-import-error");
  const btnRegisterGguf = document.getElementById("btn-register-gguf");
  const watchFolderPathInput = document.getElementById("hub-watch-folder-path");
  const btnBrowseWatchFolder = document.getElementById("btn-browse-watch-folder");
  const watchFolderErrorBox = document.getElementById("hub-watch-folder-error");
  const btnSubmitWatchFolder = document.getElementById("btn-submit-watch-folder");
  let ggufInspectTimer = null;
  const hubImportModeToggle = hubImportDrawer
    ? hubImportDrawer.querySelector(".hub-import-mode-toggle")
    : null;

  const updateHubImportFooterActions = (mode) => {
    const isFolder = mode === "folder";
    if (btnRegisterGguf) btnRegisterGguf.classList.toggle("hidden", isFolder);
    if (btnSubmitWatchFolder) btnSubmitWatchFolder.classList.toggle("hidden", !isFolder);
  };

  const hubImportTabController =
    hubImportModeToggle &&
    typeof AriaTabController !== "undefined" &&
    typeof AriaTabController.createTablist === "function"
      ? AriaTabController.createTablist({
          container: hubImportModeToggle,
          tabSelector: ".hub-import-mode-btn",
          idPrefix: "hub-import-mode",
          getKey: (tab) => (tab.id === "tab-import-watch-folder" ? "folder" : "single"),
          getPanel: (key) => (key === "folder" ? panelImportWatchFolder : panelImportSingleGguf),
          onSelect: (key) => updateHubImportFooterActions(key),
        })
      : null;

  function switchHubImportMode(mode) {
    const targetMode = mode === "folder" ? "folder" : "single";
    if (hubImportTabController) {
      hubImportTabController.activate(targetMode, { focus: false, notify: true });
      return;
    }
    const isFolder = targetMode === "folder";
    if (tabImportSingleGguf) {
      tabImportSingleGguf.classList.toggle("active", !isFolder);
      tabImportSingleGguf.setAttribute("aria-selected", !isFolder ? "true" : "false");
      tabImportSingleGguf.setAttribute("tabindex", !isFolder ? "0" : "-1");
    }
    if (tabImportWatchFolder) {
      tabImportWatchFolder.classList.toggle("active", isFolder);
      tabImportWatchFolder.setAttribute("aria-selected", isFolder ? "true" : "false");
      tabImportWatchFolder.setAttribute("tabindex", isFolder ? "0" : "-1");
    }
    if (panelImportSingleGguf) panelImportSingleGguf.classList.toggle("hidden", isFolder);
    if (panelImportWatchFolder) panelImportWatchFolder.classList.toggle("hidden", !isFolder);
    updateHubImportFooterActions(targetMode);
  }

  function _openHubImportDrawer(mode = "single", triggerEl = null) {
    if (
      triggerEl &&
      triggerEl !== document.activeElement &&
      typeof triggerEl.focus === "function" &&
      document.contains(triggerEl)
    ) {
      try { triggerEl.focus(); } catch { /* ignore */ }
    }
    switchHubImportMode(mode);
    if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.classList.remove("hidden");
    if (hubImportDrawer) {
      hubImportDrawer.classList.remove("hidden");
      const firstFocus = mode === "folder" ? watchFolderPathInput : ggufPathInput;
      if (firstFocus) {
        firstFocus.focus();
      } else if (btnCloseHubImportDrawer) {
        btnCloseHubImportDrawer.focus();
      }
    }
  }

  function _closeHubImportDrawer() {
    if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.classList.add("hidden");
    if (hubImportDrawer) {
      if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
        _modalA11yController.closeModal(hubImportDrawer);
      } else {
        hubImportDrawer.classList.add("hidden");
      }
    }
  }

  registerUiActionHandlers({
    openHubImportDrawer: _openHubImportDrawer,
    closeHubImportDrawer: _closeHubImportDrawer,
  });

  if (btnCloseHubImportDrawer) btnCloseHubImportDrawer.addEventListener("click", () => closeHubImportDrawer());
  if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.addEventListener("click", () => closeHubImportDrawer());

  document.querySelectorAll('input[name="gguf-runtime"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      document.querySelectorAll(".hub-import-runtime-card").forEach((card) => {
        const inp = card.querySelector('input[name="gguf-runtime"]');
        card.classList.toggle("selected", Boolean(inp && inp.checked));
      });
    });
  });

  function showGgufError(msg) {
    if (ggufPreviewBox) {
      ggufPreviewBox.classList.add("hidden");
      ggufPreviewBox.innerHTML = "";
    }
    if (ggufErrorBox) {
      ggufErrorBox.textContent = msg || "Invalid GGUF file or path.";
      ggufErrorBox.classList.remove("hidden");
    }
  }

  function clearGgufError() {
    if (ggufErrorBox) {
      ggufErrorBox.textContent = "";
      ggufErrorBox.classList.add("hidden");
    }
  }

  function showWatchFolderError(msg) {
    if (watchFolderErrorBox) {
      watchFolderErrorBox.textContent = msg || "Invalid watch folder path.";
      watchFolderErrorBox.classList.remove("hidden");
    }
  }

  function clearWatchFolderError() {
    if (watchFolderErrorBox) {
      watchFolderErrorBox.textContent = "";
      watchFolderErrorBox.classList.add("hidden");
    }
  }

  function formatFitBadgeClass(fitMode) {
    const m = String(fitMode || "").toUpperCase();
    if (m === "GPU_FULL") return "fit-full";
    if (m.includes("HYBRID") || m.includes("OFFLOAD")) return "fit-hybrid";
    if (m.includes("WARN") || m.includes("CPU")) return "fit-warn";
    return "";
  }

  function renderGgufInspectPreview(data) {
    if (!ggufPreviewBox) return;
    const models = data.models || [];
    if (!models.length) {
      ggufPreviewBox.classList.add("hidden");
      ggufPreviewBox.innerHTML = "";
      return;
    }
    clearGgufError();
    const first = models[0];
    const firstFit = (first.vram_fit && first.vram_fit.fit_mode) || first.fit_badge || first.fit_mode || "";
    const headerFitHtml = firstFit
      ? `<span class="rec-fit-badge ${formatFitBadgeClass(firstFit)}">${escapeHtml(firstFit)}</span>`
      : "";
    const lines = [
      `<div class="gguf-preview-header"><span class="hub-import-label">Metadata Inspection</span>${headerFitHtml}</div>`,
    ];
    models.slice(0, 5).forEach((m) => {
      const sizeStr = typeof m.file_size_gb === "number" ? `${m.file_size_gb.toFixed(2)} GB` : "-- GB";
      lines.push(`
        <div class="gguf-preview-line">
          <span>Arch: ${escapeHtml(m.arch || "unknown")}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(String(m.num_layers || 0))} layers</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>Context: ${escapeHtml(String(m.native_ctx || 0))}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(sizeStr)}</span>
        </div>
      `);
    });
    if (models.length > 5) {
      lines.push(`<div class="text-muted text-xs">+ ${models.length - 5} more valid GGUF file(s) in folder</div>`);
    }
    if (data.rejected && data.rejected.length > 0) {
      lines.push(`<div class="text-muted text-xs">Skipped ${data.rejected.length} invalid/symlinked file(s).</div>`);
    }
    ggufPreviewBox.innerHTML = lines.join("");
    ggufPreviewBox.classList.remove("hidden");
  }

  async function inspectGgufPath(rawPath) {
    const trimmed = (rawPath || "").trim();
    if (!trimmed) {
      clearGgufError();
      if (ggufPreviewBox) {
        ggufPreviewBox.classList.add("hidden");
        ggufPreviewBox.innerHTML = "";
      }
      return null;
    }
    try {
      const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: trimmed, action: "inspect" }),
      });
      const data = await res.json();
      if (data.success) {
        renderGgufInspectPreview(data);
        return data;
      } else {
        showGgufError(data.error || "Failed to inspect GGUF file.");
        return null;
      }
    } catch (err) {
      showGgufError(`Inspection error: ${err.message}`);
      return null;
    }
  }

  if (btnBrowseGguf) {
    btnBrowseGguf.addEventListener("click", async () => {
      const origText = btnBrowseGguf.textContent;
      btnBrowseGguf.disabled = true;
      btnBrowseGguf.textContent = "Browsing...";
      try {
        const initPath = ggufPathInput ? ggufPathInput.value.trim() : "";
        const picked = await openNativeFileDialog("Select Local GGUF Model (.gguf)", initPath);
        if (picked && picked.path && ggufPathInput) {
          ggufPathInput.value = picked.path;
          await inspectGgufPath(picked.path);
        }
      } catch (err) {
        console.error("GGUF file browse error:", err);
      } finally {
        btnBrowseGguf.disabled = false;
        btnBrowseGguf.textContent = origText;
      }
    });
  }

  if (btnBrowseWatchFolder) {
    btnBrowseWatchFolder.addEventListener("click", async () => {
      const origText = btnBrowseWatchFolder.textContent;
      btnBrowseWatchFolder.disabled = true;
      btnBrowseWatchFolder.textContent = "Browsing...";
      try {
        const initPath = watchFolderPathInput ? watchFolderPathInput.value.trim() : "";
        const picked = await openNativeFolderDialog("Select Folder Containing Local GGUF Models", initPath);
        if (picked && picked.path && watchFolderPathInput) {
          watchFolderPathInput.value = picked.path;
          clearWatchFolderError();
        }
      } catch (err) {
        console.error("Watch folder browse error:", err);
      } finally {
        btnBrowseWatchFolder.disabled = false;
        btnBrowseWatchFolder.textContent = origText;
      }
    });
  }

  if (ggufPathInput) {
    ggufPathInput.addEventListener("input", () => {
      clearTimeout(ggufInspectTimer);
      ggufInspectTimer = setTimeout(() => {
        inspectGgufPath(ggufPathInput.value);
      }, 450);
    });
    ggufPathInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearTimeout(ggufInspectTimer);
        inspectGgufPath(ggufPathInput.value);
      }
    });
  }

  if (btnRegisterGguf) {
    btnRegisterGguf.addEventListener("click", async () => {
      const targetPath = ggufPathInput ? ggufPathInput.value.trim() : "";
      if (!targetPath) {
        showGgufError("Please select or enter a path to a .gguf file.");
        return;
      }
      const selectedRuntime = document.querySelector('input[name="gguf-runtime"]:checked')?.value || "ollama";
      const origText = btnRegisterGguf.textContent;
      btnRegisterGguf.disabled = true;
      btnRegisterGguf.textContent = "Registering...";
      clearGgufError();
      try {
        const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: targetPath,
            action: "register",
            runtime: selectedRuntime,
          }),
        });
        const data = await res.json();
        if (data.success) {
          showToast(data.message || "Local GGUF model registered successfully.", "success", "Model Registered");
          await loadHubWatchFolders();
          await loadInstalledModels({ forceFit: true });
          closeHubImportDrawer();
        } else {
          showGgufError(data.error || "Failed to register local GGUF model.");
          showToast(data.error || "Failed to register local GGUF model.", "error", "Import Failed");
        }
      } catch (err) {
        showGgufError(`Registration failed: ${err.message}`);
        showToast(`Registration failed: ${err.message}`, "error", "Import Failed");
      } finally {
        btnRegisterGguf.disabled = false;
        btnRegisterGguf.textContent = origText;
      }
    });
  }

  if (btnSubmitWatchFolder) {
    btnSubmitWatchFolder.addEventListener("click", async () => {
      const folderPath = watchFolderPathInput ? watchFolderPathInput.value.trim() : "";
      if (!folderPath) {
        showWatchFolderError("Please select or enter a local watch folder path.");
        return;
      }
      const origText = btnSubmitWatchFolder.textContent;
      btnSubmitWatchFolder.disabled = true;
      btnSubmitWatchFolder.textContent = "Indexing...";
      clearWatchFolderError();
      try {
        const res = await addHubWatchFolder(folderPath, "");
        if (res && res.success) {
          if (watchFolderPathInput) watchFolderPathInput.value = "";
          closeHubImportDrawer();
        } else {
          showWatchFolderError((res && res.error) || "Could not add watch folder.");
        }
      } finally {
        btnSubmitWatchFolder.disabled = false;
        btnSubmitWatchFolder.textContent = origText;
      }
    });
  }
  const btnChangePath = document.getElementById("btn-change-model-path");
  if (btnChangePath) {
    btnChangePath.addEventListener("click", async () => {
      const origHtml = btnChangePath.innerHTML;
      btnChangePath.disabled = true;
      btnChangePath.textContent = "Browsing...";
      try {
        const modelStoragePathEl = document.getElementById("model-storage-path-display");
        const initPath = currentInstallTargetPath || (modelStoragePathEl ? modelStoragePathEl.textContent.trim() : "");
        const picked = await openNativeFolderDialog("Select Custom Model Storage Directory", initPath);
        if (picked && picked.path) {
          try {
            const res = await fetch(`${API_BASE}/api/models/storage`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: picked.path, confirm: true }),
            });
            const data = await res.json();
            if (data.success) {
              if (data.remediation && data.remediation.requires_manual_remediation) {
                showToast(
                  `${data.remediation.summary} Drop-in: ${data.remediation.dropin_path || "systemd override"}`,
                  "warning",
                  "Systemd Service Remediation Required"
                );
              } else {
                showToast(`Model storage path updated to: ${data.path}`, "success", "Storage Configured");
              }
              loadModelStoragePath();
              loadInstalledModels({ forceFit: true });
            } else {
              showToast(data.error || "Failed to update storage path", "error");
            }
          } catch (err) {
            showToast(`Error updating path: ${err.message}`, "error");
          }
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnChangePath.disabled = false;
        btnChangePath.innerHTML = origHtml;
      }
    });
  }

  const btnBrowsePull = document.getElementById("btn-browse-pull-path");
  if (btnBrowsePull) {
    btnBrowsePull.addEventListener("click", async () => {
      const origHtml = btnBrowsePull.innerHTML;
      btnBrowsePull.disabled = true;
      btnBrowsePull.textContent = "Browsing...";
      try {
        const targetInput = document.getElementById("pull-model-target-path");
        const initPath = targetInput ? targetInput.value.trim() : "";
        const picked = await openNativeFolderDialog("Select Custom Model Destination Folder", initPath, targetInput);
        if (picked && picked.path) {
          if (targetInput) targetInput.value = picked.path;
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnBrowsePull.disabled = false;
        btnBrowsePull.innerHTML = origHtml;
      }
    });
  }

  // Model Install Confirmation & Path Modal setup
  const modelInstallModal = document.getElementById("model-install-modal");
  const btnCloseInstallModal = document.getElementById("btn-close-install-modal");
  const btnCancelInstallModal = document.getElementById("btn-cancel-install-modal");
  const btnConfirmInstallModel = document.getElementById("btn-confirm-install-model");
  const btnBrowseInstallPath = document.getElementById("btn-browse-install-path");
  const btnResetInstallPath = document.getElementById("btn-reset-install-path");
  const installModalPathInput = document.getElementById("install-modal-path-input");
  const btnPauseInstallDownload = document.getElementById("btn-pause-install-download");
  const btnRunBgModal = document.getElementById("btn-run-bg-modal");
  const btnPagePauseDownload = document.getElementById("btn-page-pause-download");
  const btnExpandDownloadModal = document.getElementById("btn-expand-download-modal");
  const headerDownloadingPill = document.getElementById("header-downloading-pill");
  const btnFloatingOpen = document.getElementById("btn-floating-open");
  const btnFloatingPause = document.getElementById("btn-floating-pause");
  const btnModelsStripPause = document.getElementById("btn-models-strip-pause");
  const btnModelsStripExpand = document.getElementById("btn-models-strip-expand");

  // Model Delete Confirmation In-App Modal setup
  const btnCloseDeleteModal = document.getElementById("btn-close-delete-modal");
  const btnCancelDeleteModal = document.getElementById("btn-cancel-delete-modal");
  const btnConfirmDeleteModel = document.getElementById("btn-confirm-delete-model");

  if (btnCloseDeleteModal) btnCloseDeleteModal.addEventListener("click", closeDeleteModelModal);
  if (btnCancelDeleteModal) btnCancelDeleteModal.addEventListener("click", closeDeleteModelModal);

  if (btnConfirmDeleteModel) {
    btnConfirmDeleteModel.addEventListener("click", async () => {
      if (!pendingDeleteModel) return;
      const m = pendingDeleteModel;
      const delBtn = pendingDeleteBtn;
      const confirmLabel = document.getElementById("btn-confirm-delete-label");

      btnConfirmDeleteModel.disabled = true;
      if (confirmLabel) confirmLabel.textContent = "Uninstalling & Freeing Space...";
      if (delBtn) {
        delBtn.disabled = true;
        delBtn.textContent = "Removing...";
      }

      try {
        const res = await fetch(`${API_BASE}/api/models/delete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: m.name }),
        });
        const data = await res.json();
        closeDeleteModelModal();
        if (data.success) {
          showToast(data.message || `Model '${m.name}' uninstalled successfully.`, "success", "Model Removed");
          await loadInstalledModels({ forceFit: true });
          await loadRecommendedModels();
          await loadModelStoragePath();
        } else {
          showToast(`Failed to uninstall: ${data.error || data.message || "Unknown error"}`, "error");
          if (delBtn) {
            delBtn.disabled = false;
            delBtn.textContent = "Uninstall";
          }
        }
      } catch (err) {
        closeDeleteModelModal();
        showToast(`Error uninstalling model: ${err.message}`, "error");
        if (delBtn) {
          delBtn.disabled = false;
          delBtn.textContent = "Uninstall";
        }
      }
    });
  }

  function closeInstallModal() {
    if (modelInstallModal) {
      modelInstallModal.classList.add("hidden");
      modelInstallModal.style.display = "none";
    }
  }

  function reopenDownloadingModal() {
    if (currentInstallTargetModel) {
      openModelInstallModal(currentInstallTargetModel);
    } else if (activeDownloadingModelTag) {
      openModelInstallModal({ tag: activeDownloadingModelTag, name: activeDownloadingModelTag });
    }
  }

  if (btnCloseInstallModal) btnCloseInstallModal.addEventListener("click", closeInstallModal);
  if (btnCancelInstallModal) {
    btnCancelInstallModal.addEventListener("click", () => {
      if (isModelDownloading || isDownloadPaused) {
        cancelActiveDownload();
      }
      closeInstallModal();
    });
  }

  const btnCancelDownloadActive = document.getElementById("btn-cancel-download-active");
  if (btnCancelDownloadActive) {
    btnCancelDownloadActive.addEventListener("click", () => {
      cancelActiveDownload();
    });
  }
  if (btnRunBgModal) {
    btnRunBgModal.addEventListener("click", () => {
      closeInstallModal();
      showToast("Download running in background. Click the bottom widget or top badge to reopen.", "info", "Background Download");
    });
  }

  if (btnPauseInstallDownload) {
    btnPauseInstallDownload.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  if (btnPagePauseDownload) {
    btnPagePauseDownload.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  if (headerDownloadingPill) {
    headerDownloadingPill.addEventListener("click", reopenDownloadingModal);
  }

  if (btnExpandDownloadModal) {
    btnExpandDownloadModal.addEventListener("click", reopenDownloadingModal);
  }

  if (btnFloatingOpen) {
    btnFloatingOpen.addEventListener("click", (e) => {
      e.stopPropagation();
      reopenDownloadingModal();
    });
  }

  if (btnFloatingPause) {
    btnFloatingPause.addEventListener("click", (e) => {
      e.stopPropagation();
      pauseActiveDownload();
    });
  }

  if (btnModelsStripExpand) {
    btnModelsStripExpand.addEventListener("click", reopenDownloadingModal);
  }

  if (btnModelsStripPause) {
    btnModelsStripPause.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  const btnChangeStorage = document.getElementById("btn-change-model-storage");
  if (btnChangeStorage) {
    btnChangeStorage.addEventListener("click", async () => {
      const origHtml = btnChangeStorage.innerHTML;
      btnChangeStorage.disabled = true;
      btnChangeStorage.textContent = "Browsing...";
      try {
        const initPath = currentInstallTargetPath || "";
        const picked = await openNativeFolderDialog("Select Global Model Storage Directory", initPath);
        if (picked && picked.path) {
          __set_currentInstallTargetPath(picked.path);
          try {
            const res = await fetch(`${API_BASE}/api/models/storage`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: picked.path, confirm: true }),
            });
            const data = await res.json();
            if (data.success) {
              if (data.remediation && data.remediation.requires_manual_remediation) {
                showToast(
                  `${data.remediation.summary} Drop-in: ${data.remediation.dropin_path || "systemd override"}`,
                  "warning",
                  "Systemd Service Remediation Required"
                );
              } else {
                showToast(`Model storage path updated to: ${data.path}`, "success", "Storage Updated");
              }
              loadModelStoragePath();
              loadInstalledModels({ forceFit: true });
            } else {
              showToast(`Failed to update storage: ${data.error || "Unknown error"}`, "error");
            }
          } catch (e) {
            showToast(`Error updating storage: ${e.message}`, "error");
          }
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnChangeStorage.disabled = false;
        btnChangeStorage.innerHTML = origHtml;
      }
    });
  }

  if (btnBrowseInstallPath) {
    btnBrowseInstallPath.addEventListener("click", async () => {
      const origHtml = btnBrowseInstallPath.innerHTML;
      btnBrowseInstallPath.disabled = true;
      btnBrowseInstallPath.textContent = "Browsing...";
      try {
        const initPath = (installModalPathInput ? installModalPathInput.value.trim() : "") || currentInstallTargetPath || "";
        const picked = await openNativeFolderDialog("Select Custom Model Storage Directory", initPath, installModalPathInput);
        if (picked && picked.path) {
          if (installModalPathInput) {
            installModalPathInput.value = picked.path;
            checkInstallPathStorage(picked.path);
          }
          __set_currentInstallTargetPath(picked.path);
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnBrowseInstallPath.disabled = false;
        btnBrowseInstallPath.innerHTML = origHtml;
      }
    });
  }

  if (installModalPathInput) {
    installModalPathInput.addEventListener("input", () => {
      checkInstallPathStorage(installModalPathInput.value.trim());
    });
  }

  if (btnResetInstallPath) {
    btnResetInstallPath.addEventListener("click", async () => {
      try {
        const res = await fetch(`${API_BASE}/api/models/storage`);
        const data = await res.json();
        if (data.success && data.path && installModalPathInput) {
          installModalPathInput.value = data.path;
          checkInstallPathStorage(data.path);
        }
      } catch {
        const fallbackPath = hugurCapabilities?.default_model_storage_path || "";
        if (installModalPathInput && fallbackPath) {
          installModalPathInput.value = fallbackPath;
          checkInstallPathStorage(fallbackPath);
        } else {
          showToast("Could not fetch default model storage path. Enter the path manually.", "error", "Storage Path");
          if (installModalPathInput) installModalPathInput.focus();
        }
      }
    });
  }

  if (btnConfirmInstallModel) {
    btnConfirmInstallModel.addEventListener("click", () => {
      const confirmLabel = document.getElementById("btn-confirm-install-label");
      const labelText = confirmLabel ? (confirmLabel.textContent || "") : "";
      if (labelText.includes("Done") || labelText.includes("Close")) {
        closeInstallModal();
        return;
      }
      if (labelText.includes("Run in Background")) {
        closeInstallModal();
        showToast("Download running in background. Click floating widget to reopen popup.", "info", "Background Download");
        return;
      }
      if (isDownloadPaused) {
        const mTag = currentInstallTargetModel?.tag || currentInstallTargetModel?.name;
        if (isSameModelTag(mTag, activeDownloadingModelTag)) {
          resumeActiveDownload();
          return;
        } else {
          cancelActiveDownload();
        }
      }
      if (isModelDownloading) {
        return;
      }
      if (!currentInstallTargetModel) return;
      const targetPath = installModalPathInput ? installModalPathInput.value.trim() : "";
      startModelDownload(currentInstallTargetModel, targetPath);
    });
  }

  const pullValidationMsg = document.getElementById("pull-model-validation-msg");

  function validateCustomModelTag(rawTag) {
    const tag = (rawTag || "").trim();
    if (!tag) {
      return { valid: false, error: "Please enter a model tag (e.g. deepseek-r1:1.5b or hf.co/user/repo:Q4_K_M)." };
    }
    if (/\s/.test(tag)) {
      return { valid: false, error: "Model tag cannot contain spaces." };
    }
    if (tag.toLowerCase().startsWith("hf.co/")) {
      const hfOk = /^hf\.co\/[a-zA-Z0-9._-]+\/[a-zA-Z0-9._-]+(:[a-zA-Z0-9._-]+)?$/i.test(tag);
      if (!hfOk) {
        return {
          valid: false,
          error: "Invalid Hugging Face GGUF tag. Expected format: hf.co/<user>/<repo>:<quant> (e.g. hf.co/bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M).",
        };
      }
      return { valid: true, isHf: true };
    }
    if (!/^[a-zA-Z0-9._/-]+(:[a-zA-Z0-9._-]+)?$/.test(tag)) {
      return {
        valid: false,
        error: "Invalid model tag format. Use letters, numbers, '.', '_', '-', '/', and optional ':tag'.",
      };
    }
    return { valid: true, isHf: false };
  }

  if (pullModelNameInput) {
    pullModelNameInput.addEventListener("input", () => {
      if (pullValidationMsg) {
        pullValidationMsg.textContent = "";
        pullValidationMsg.classList.add("hidden");
      }
    });
  }

  if (btnPullModel) {
    btnPullModel.addEventListener("click", () => {
      const name = pullModelNameInput ? pullModelNameInput.value.trim() : "";
      const check = validateCustomModelTag(name);
      if (!check.valid) {
        if (pullValidationMsg) {
          pullValidationMsg.textContent = check.error;
          pullValidationMsg.classList.remove("hidden");
        }
        showToast(check.error, "warning");
        return;
      }
      if (pullValidationMsg) {
        pullValidationMsg.textContent = "";
        pullValidationMsg.classList.add("hidden");
      }
      const targetPath = document.getElementById("pull-model-target-path")?.value.trim() || "";
      openModelInstallModal({
        tag: name,
        name: name,
        size: "Variable (Depends on model weights)",
        desc: check.isHf
          ? "Hugging Face GGUF model pulled directly via Ollama hf.co registry."
          : "Custom open-weight model pulled from Ollama library or Hugging Face.",
        targetPath: targetPath,
      }, true);
    });
  }
}

export async function loadModelStoragePath() {
  const display = document.getElementById("model-storage-path-display");
  const freeDisplay = document.getElementById("storage-free-display");
  const res = await fetchBridgeJson("/api/models/storage");
  if (res.ok && res.data && res.data.success) {
    const data = res.data;
    BridgeConnectionStore.clearFailedPanel("model-storage");
    if (display) {
      display.classList.remove("is-error");
      display.textContent = data.path;
    }
    if (freeDisplay && data.storage) {
      freeDisplay.textContent = `${data.storage.free_gb} GB Free (${data.storage.drive})`;
    }
    const targetInput = document.getElementById("pull-model-target-path");
    if (targetInput && !targetInput.value) {
      targetInput.placeholder = data.path;
    }
    return;
  }
  console.error("Error loading model storage path:", res.message || res.status);
  BridgeConnectionStore.registerFailedPanel("model-storage", loadModelStoragePath);
  if (display) {
    display.classList.add("is-error");
    display.textContent = res.status === 403
      ? "Unable to read storage path (bridge access rejected)"
      : "Unable to read storage path (bridge offline)";
  }
  if (freeDisplay) {
    freeDisplay.textContent = "-- GB Free";
  }
}

// Cross-module state setters
export function __set_recommendedCategoryFilter(next) {
  recommendedCategoryFilter = next;
  return recommendedCategoryFilter;
}
export function __set_recommendedSearchQuery(next) {
  recommendedSearchQuery = next;
  return recommendedSearchQuery;
}
