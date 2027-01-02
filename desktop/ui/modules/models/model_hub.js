// HUGUR Studio ES Module: models/model_hub.js
import { closePromptVariablesModal } from "../chat/compare.js";
import { closeAttachmentPreviewModal } from "../chat/followups.js";
import { closeChatImportModal } from "../chat/import_modal.js";
import { hideChatInteractiveDock, openNativeFolderDialog } from "../chat/renderer.js";
import { ensureContainerAccessibilityEnhanced } from "../client/bridge.js";
import { createSingleFlightPoller, showToast, switchTab } from "../client/lifecycle.js";
import {
  closeApiKeyModal,
  closeDeleteModelModal,
  closeRemoveKeyModal,
  loadInstalledModels,
  openModelInstallModal,
  switchModel,
} from "./hardware_fit.js";
import { closeMemoryOptimizerModal } from "./header_memory.js";
import { closeModelLoadSettingsDrawer, openModelLoadSettingsDrawer } from "./load_settings_drawer.js";
import { closeMcpSecretModal } from "../office/virtual_office.js";
import { dismissPreflightModal } from "../projects/workspace_providers.js";
import { showPaiPrompt } from "../security/trust_drawer.js";
import { escapeHtml } from "../settings/updater_controller.js";
import { API_BASE, uiActionHandlers } from "../state/store.js";
import { closeCommandPalette, closeShortcutsHelpModal, isElementVisibleOverlay } from "../ui/command_palette.js";
export let _modalA11yController = null;
export let _modalA11yInitialized = false;


// ============================================================================
// Unified Multi-Registry Model Hub Controller
// ============================================================================

export const _hubState = {
  activeTab: "discover",
  query: "",
  registry: "all",
  capability: "all",
  fitsHardware: false,
  models: [],
  selectedModelId: null,
  selectedRegistry: null,
  selectedDetail: null,
  selectedQuantIdx: 0,
  includeMmproj: false,
  targetRuntime: "llama.cpp",
  watchFolders: [],
  detectedFolders: [],
  indexedModels: [],
  queueJobs: [],
  knownCompletedJobIds: new Set(),
  queueHydrated: false,
  enqueueInFlight: false,
  searchTimer: null,
  queuePoller: null,
  searchRequestSeq: 0,
  searchAbortController: null,
  detailRequestSeq: 0,
  detailAbortController: null,
};

export function _formatDownloads(n) {
  const num = Number(n || 0);
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
  return String(num);
}

export function _formatBytesShort(bytes) {
  const b = Number(bytes || 0);
  if (b >= 1024 ** 3) return `${(b / (1024 ** 3)).toFixed(2)} GB`;
  if (b >= 1024 ** 2) return `${(b / (1024 ** 2)).toFixed(1)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
  return `${b} B`;
}

export function switchHubTab(tabName, options = {}) {
  const moveFocus = Boolean(options && options.moveFocus);
  _hubState.activeTab = tabName;
  let activeBtn = null;
  document.querySelectorAll(".hub-tab-btn").forEach((btn) => {
    const active = btn.dataset.hubTab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.setAttribute("tabindex", active ? "0" : "-1");
    if (active) activeBtn = btn;
  });
  document.querySelectorAll(".hub-tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `hub-panel-${tabName}`);
  });
  if (moveFocus && activeBtn && typeof activeBtn.focus === "function") {
    activeBtn.focus();
  }
  if (tabName === "local") {
    loadHubWatchFolders();
    loadInstalledModels({ forceFit: false });
  } else if (tabName === "queue") {
    loadHubQueue();
  } else if (tabName === "discover" && _hubState.models.length === 0) {
    loadHubSearch();
  }
}

export function initModelHub() {
  const hubTabs = Array.from(document.querySelectorAll(".hub-tab-btn"));
  hubTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => switchHubTab(btn.dataset.hubTab));
    btn.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") {
        nextIdx = (idx + 1) % hubTabs.length;
      } else if (ev.key === "ArrowLeft") {
        nextIdx = (idx - 1 + hubTabs.length) % hubTabs.length;
      } else if (ev.key === "Home") {
        nextIdx = 0;
      } else if (ev.key === "End") {
        nextIdx = hubTabs.length - 1;
      }
      if (nextIdx !== -1 && hubTabs[nextIdx]) {
        ev.preventDefault();
        switchHubTab(hubTabs[nextIdx].dataset.hubTab, { moveFocus: true });
      }
    });
  });

  const searchInput = document.getElementById("hub-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      _hubState.query = searchInput.value.trim();
      if (_hubState.searchTimer) clearTimeout(_hubState.searchTimer);
      _hubState.searchTimer = setTimeout(() => loadHubSearch(), 260);
    });
  }

  document.querySelectorAll("#hub-registry-filter .hub-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#hub-registry-filter .hub-seg-btn").forEach((b) => {
        const isSelected = b === btn;
        b.classList.toggle("active", isSelected);
        b.setAttribute("aria-pressed", isSelected ? "true" : "false");
      });
      _hubState.registry = btn.dataset.registry || "all";
      loadHubSearch();
    });
  });

  const capSelect = document.getElementById("hub-capability-filter");
  if (capSelect) {
    capSelect.addEventListener("change", () => {
      _hubState.capability = capSelect.value || "all";
      loadHubSearch();
    });
  }

  const hwToggle = document.getElementById("hub-fits-hardware-toggle");
  if (hwToggle) {
    hwToggle.addEventListener("click", () => {
      _hubState.fitsHardware = !_hubState.fitsHardware;
      hwToggle.setAttribute("aria-checked", String(_hubState.fitsHardware));
      loadHubSearch();
    });
  }

  const btnCheckUpdates = document.getElementById("btn-hub-check-updates");
  if (btnCheckUpdates) {
    btnCheckUpdates.addEventListener("click", async () => {
      btnCheckUpdates.disabled = true;
      try {
        const data = await loadHubSearch({ forceRefresh: true });
        if (data && data.success) {
          showToast(
            data.offline
              ? "Offline mode active — showing cached & built-in catalog."
              : "Model catalog refreshed.",
            data.offline ? "info" : "success",
            "Catalog Synced"
          );
        }
      } finally {
        btnCheckUpdates.disabled = false;
      }
    });
  }

  const btnImportLocalModel = document.getElementById("btn-hub-import-local-model");
  if (btnImportLocalModel) {
    btnImportLocalModel.addEventListener("click", () => {
      if (typeof uiActionHandlers.openHubImportDrawer === "function") {
        uiActionHandlers.openHubImportDrawer("single", btnImportLocalModel);
      }
    });
  }

  const btnReindex = document.getElementById("btn-hub-reindex");
  if (btnReindex) {
    btnReindex.addEventListener("click", async () => {
      btnReindex.disabled = true;
      btnReindex.textContent = "Indexing...";
      try {
        const res = await fetch(`${API_BASE}/api/hub/reindex`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force: false }),
        });
        const data = await res.json();
        if (data.success) {
          showToast(
            `Indexed ${data.total_models} GGUF models (${data.parsed} parsed, ${data.skipped_unchanged} cached).`,
            "success",
            "GGUF Index Updated"
          );
          await loadHubWatchFolders();
          await loadInstalledModels({ forceFit: true });
        }
      } catch (err) {
        showToast(`Re-index failed: ${err.message}`, "error");
      } finally {
        btnReindex.disabled = false;
        btnReindex.textContent = "Re-index";
      }
    });
  }

  const btnRefreshQueue = document.getElementById("btn-hub-refresh-queue");
  if (btnRefreshQueue) {
    btnRefreshQueue.addEventListener("click", () => loadHubQueue());
  }

  const queueBadge = document.getElementById("hub-queue-count-badge");
  if (queueBadge && (queueBadge.textContent || "").trim() === "0") {
    queueBadge.classList.add("hub-tab-count-muted");
  }

  loadHubSearch();
  loadHubWatchFolders();
  loadHubQueue();
}

export async function promptAndAddWatchFolder() {
  let pickedPath = "";
  try {
    if (typeof openNativeFolderDialog === "function") {
      const picked = await openNativeFolderDialog("Select GGUF Model Watch Folder", "");
      if (picked && picked.path) pickedPath = picked.path;
    }
  } catch {
    // Fallback to prompt when running in browser preview
  }
  if (!pickedPath) {
    const manual = await showPaiPrompt({
      title: "Add GGUF Watch Folder",
      badge: "Local Library",
      message: "Enter the full path to a local folder containing GGUF model files (e.g. ~/.lmstudio/models):",
      placeholder: "~/.lmstudio/models",
      confirmText: "Add Folder",
    });
    if (!manual || !String(manual).trim()) return;
    pickedPath = String(manual).trim();
  }
  await addHubWatchFolder(pickedPath, "");
}

export async function addHubWatchFolder(folderPath, label = "") {
  try {
    const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "add", path: folderPath, label }),
    });
    const data = await res.json();
    if (data.success) {
      const cnt = data.scan ? data.scan.total_models : 0;
      showToast(`Connected watch folder (${cnt} GGUF models indexed).`, "success", "Folder Imported");
      switchHubTab("local");
      await loadHubWatchFolders();
      await loadInstalledModels({ forceFit: true });
      return data;
    } else {
      showToast(data.error || "Could not add watch folder.", "error");
      return data;
    }
  } catch (err) {
    showToast(`Failed to add watch folder: ${err.message}`, "error");
    return { success: false, error: err.message };
  }
}

export function _sanitizeHubErrorMessage(errOrMsg, fallback) {
  const raw =
    typeof errOrMsg === "string"
      ? errOrMsg
      : errOrMsg && typeof errOrMsg.message === "string"
        ? errOrMsg.message
        : "";
  const cleaned = raw.trim();
  if (
    !cleaned ||
    /<!doctype|<html|unexpected token|is not valid json|syntaxerror|failed to fetch|networkerror/i.test(
      cleaned,
    )
  ) {
    return fallback;
  }
  return cleaned;
}

export async function _parseJsonResponseSafe(res) {
  const contentType = (res && res.headers && res.headers.get("content-type")) || "";
  if (!contentType.toLowerCase().includes("application/json")) {
    return { isJson: false, data: null };
  }
  try {
    const data = await res.json();
    return { isJson: true, data };
  } catch {
    return { isJson: false, data: null };
  }
}

const _hubInlineRetryState = new WeakMap();

const HUB_INLINE_FOCUSABLE_SELECTOR = [
  "a[href]",
  "area[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[contenteditable]:not([contenteditable="false"])',
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

function _getHubA11y() {
  if (typeof globalThis !== "undefined" && globalThis.HugurA11y) {
    return globalThis.HugurA11y;
  }
  if (typeof window !== "undefined" && window.HugurA11y) {
    return window.HugurA11y;
  }
  return null;
}

function _isHubContainerVisible(containerEl) {
  if (!containerEl || containerEl.isConnected === false) return false;
  if (containerEl.hidden) return false;
  if (containerEl.classList && containerEl.classList.contains("hidden")) return false;
  if (typeof containerEl.closest === "function") {
    if (containerEl.closest("[inert]")) return false;
    const tabPanel = containerEl.closest(".hub-tab-panel");
    if (tabPanel && tabPanel.classList && !tabPanel.classList.contains("active")) {
      return false;
    }
    const viewSection = containerEl.closest(".view-section");
    if (viewSection && viewSection.classList && !viewSection.classList.contains("active")) {
      return false;
    }
  }
  return true;
}

function _findFirstHubFocusable(containerEl) {
  if (!containerEl || typeof containerEl.querySelectorAll !== "function") return null;
  const candidates = containerEl.querySelectorAll(HUB_INLINE_FOCUSABLE_SELECTOR);
  for (let i = 0; i < candidates.length; i += 1) {
    const el = candidates[i];
    if (!el || typeof el.focus !== "function") continue;
    if (el.hidden) continue;
    if (typeof el.getAttribute === "function" && el.getAttribute("aria-hidden") === "true") {
      continue;
    }
    if (typeof el.closest === "function" && el.closest("[hidden], .hidden, [inert]")) {
      continue;
    }
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      try {
        const style = window.getComputedStyle(el);
        if (style && (style.display === "none" || style.visibility === "hidden")) {
          continue;
        }
      } catch {
        // Ignore getComputedStyle errors in minimal DOM environments.
      }
    }
    return el;
  }
  return null;
}

function _announceHubStatus(message, opts) {
  const a11y = _getHubA11y();
  if (a11y && typeof a11y.announceStatus === "function") {
    a11y.announceStatus(message, opts);
  }
}

function _announceHubAlert(message, opts) {
  const a11y = _getHubA11y();
  if (a11y && typeof a11y.announceAlert === "function") {
    a11y.announceAlert(message, opts);
  } else if (a11y && typeof a11y.announceStatus === "function") {
    a11y.announceStatus(message, opts);
  }
}

function renderHubInlineErrorState(
  containerEl,
  {
    title = "Something went wrong",
    message = "The local HUGUR bridge could not complete this request.",
    retryButtonId = "",
    retryLabel = "Retry",
    onRetry = null,
    secondaryButtonId = "",
    secondaryLabel = "",
    onSecondary = null,
    sectionLabel = "",
    retryingMessage = "",
    recoveryMessage = "",
  } = {},
) {
  if (!containerEl) return;
  const retryIdAttr = retryButtonId ? ` id="${escapeHtml(retryButtonId)}"` : "";
  const secondaryIdAttr = secondaryButtonId ? ` id="${escapeHtml(secondaryButtonId)}"` : "";
  const secondaryBtnHtml = secondaryLabel
    ? `<button type="button" class="btn btn-secondary btn-sm"${secondaryIdAttr}>${escapeHtml(secondaryLabel)}</button>`
    : "";

  containerEl.innerHTML = `
    <div class="hub-empty-state hub-offline-recovery">
      <div class="hub-offline-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 9v3.75m-9.303 3.376c-.866 1.5.217 3.374 1.948 3.374h14.71c1.73 0 2.813-1.874 1.948-3.374L13.949 3.378c-.866-1.5-3.032-1.5-3.898 0L2.697 16.126zM12 15.75h.007v.008H12v-.008z"></path>
        </svg>
      </div>
      <h3 class="hub-offline-title">${escapeHtml(title)}</h3>
      <p class="hub-offline-copy">${escapeHtml(message)}</p>
      <div class="hub-offline-actions">
        <button type="button" class="btn btn-primary btn-sm hub-inline-retry-btn"${retryIdAttr}>${escapeHtml(retryLabel)}</button>
        ${secondaryBtnHtml}
      </div>
    </div>
  `;

  const activeRetry = _hubInlineRetryState.get(containerEl);
  const isRetryFailure = Boolean(activeRetry && activeRetry.inFlight);
  if (isRetryFailure) {
    activeRetry.renderedError = true;
  }

  const errorAnnouncement = message ? `${title}. ${message}` : title;
  if (_isHubContainerVisible(containerEl)) {
    if (isRetryFailure) {
      _announceHubAlert(errorAnnouncement, { force: true });
    } else {
      _announceHubStatus(errorAnnouncement);
    }
  }

  const retryBtn = retryButtonId
    ? containerEl.querySelector(`#${retryButtonId}`)
    : containerEl.querySelector(".hub-inline-retry-btn");
  if (retryBtn && typeof onRetry === "function") {
    let isRetrying = false;
    const startAnnouncement =
      retryingMessage || (sectionLabel ? `Retrying ${sectionLabel}...` : "Retrying...");
    const doneAnnouncement =
      recoveryMessage || (sectionLabel ? `${sectionLabel} loaded.` : "Content loaded.");

    retryBtn.addEventListener("click", async () => {
      if (isRetrying || retryBtn.getAttribute("aria-disabled") === "true") {
        return;
      }
      isRetrying = true;
      retryBtn.setAttribute("aria-disabled", "true");
      retryBtn.setAttribute("aria-busy", "true");
      retryBtn.textContent = "Retrying...";

      const activeBefore = typeof document !== "undefined" ? document.activeElement : null;
      const startedFromRetry =
        activeBefore === retryBtn ||
        activeBefore === null ||
        (typeof document !== "undefined" &&
          (activeBefore === document.body || activeBefore === document.documentElement));

      let userMovedFocusAway = false;
      const onFocusIn = (ev) => {
        const target = ev && ev.target;
        if (
          target &&
          target !== retryBtn &&
          typeof containerEl.contains === "function" &&
          !containerEl.contains(target)
        ) {
          userMovedFocusAway = true;
        }
      };
      if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        document.addEventListener("focusin", onFocusIn, true);
      }

      const retryState = { inFlight: true, renderedError: false };
      _hubInlineRetryState.set(containerEl, retryState);

      if (_isHubContainerVisible(containerEl)) {
        _announceHubStatus(startAnnouncement, { force: true });
      }

      try {
        await onRetry();

        const stillShowingError =
          retryState.renderedError ||
          Boolean(
            typeof containerEl.querySelector === "function" &&
              containerEl.querySelector(".hub-offline-recovery"),
          );

        if (!stillShowingError && !retryBtn.isConnected && _isHubContainerVisible(containerEl)) {
          _announceHubStatus(doneAnnouncement, { force: true });
        }

        const activeAfter = typeof document !== "undefined" ? document.activeElement : null;
        const focusStillOwned =
          startedFromRetry &&
          !userMovedFocusAway &&
          (activeAfter === retryBtn ||
            activeAfter === null ||
            (typeof document !== "undefined" &&
              (activeAfter === document.body || activeAfter === document.documentElement)));

        if (focusStillOwned && _isHubContainerVisible(containerEl)) {
          if (stillShowingError) {
            const refreshedRetryBtn =
              (retryButtonId && typeof containerEl.querySelector === "function"
                ? containerEl.querySelector(`#${retryButtonId}`)
                : null) ||
              (typeof containerEl.querySelector === "function"
                ? containerEl.querySelector(".hub-inline-retry-btn")
                : null);
            if (refreshedRetryBtn && typeof refreshedRetryBtn.focus === "function") {
              refreshedRetryBtn.focus();
            }
          } else {
            const firstFocusable = _findFirstHubFocusable(containerEl);
            if (firstFocusable) {
              firstFocusable.focus();
            } else if (typeof containerEl.focus === "function") {
              if (
                typeof containerEl.hasAttribute === "function" &&
                !containerEl.hasAttribute("tabindex")
              ) {
                containerEl.setAttribute("tabindex", "-1");
              }
              containerEl.focus();
            }
          }
        }
      } finally {
        if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
          document.removeEventListener("focusin", onFocusIn, true);
        }
        if (_hubInlineRetryState.get(containerEl) === retryState) {
          _hubInlineRetryState.delete(containerEl);
        }
        if (retryBtn.isConnected) {
          retryBtn.removeAttribute("aria-disabled");
          retryBtn.removeAttribute("aria-busy");
          retryBtn.textContent = retryLabel;
        }
        isRetrying = false;
      }
    });
  }

  if (secondaryLabel && typeof onSecondary === "function") {
    const secondaryBtn = secondaryButtonId
      ? containerEl.querySelector(`#${secondaryButtonId}`)
      : containerEl.querySelector(".hub-offline-actions .btn-secondary");
    if (secondaryBtn) {
      secondaryBtn.addEventListener("click", () => onSecondary());
    }
  }
}

function renderHubDiscoverOfflineState(
  listEl,
  {
    title = "Local bridge is unreachable",
    message = "Start or reconnect the local HUGUR bridge to search Hugging Face and Ollama catalogs.",
  } = {},
) {
  renderHubInlineErrorState(listEl, {
    title,
    message,
    retryButtonId: "btn-hub-discover-retry",
    retryLabel: "Retry",
    sectionLabel: "Model Hub catalog",
    onRetry: () => loadHubSearch({ forceRefresh: true }),
    secondaryButtonId: "btn-hub-open-local",
    secondaryLabel: "Open Local Libraries",
    onSecondary: () => {
      if (typeof switchHubTab === "function") {
        switchHubTab("local");
      }
    },
  });
}

export async function loadHubSearch({ forceRefresh = false } = {}) {
  const listEl = document.getElementById("hub-model-list");
  const offlineBanner = document.getElementById("hub-offline-banner");
  if (!listEl) return null;

  const reqSeq = ++_hubState.searchRequestSeq;
  if (_hubState.searchAbortController) {
    try {
      _hubState.searchAbortController.abort();
    } catch { /* ignore */ }
  }
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  _hubState.searchAbortController = controller;

  const qs = new URLSearchParams({
    q: _hubState.query,
    registry: _hubState.registry,
    capability: _hubState.capability,
    fits_hardware: _hubState.fitsHardware ? "1" : "0",
    limit: "30",
  });
  if (forceRefresh) {
    qs.set("refresh", "1");
  }

  try {
    const fetchOpts = controller ? { signal: controller.signal } : undefined;
    const res = await fetch(`${API_BASE}/api/hub/search?${qs.toString()}`, fetchOpts);
    if (reqSeq !== _hubState.searchRequestSeq) return null;

    if (!res.ok) {
      renderHubDiscoverOfflineState(listEl);
      return null;
    }
    const { isJson, data } = await _parseJsonResponseSafe(res);
    if (reqSeq !== _hubState.searchRequestSeq) return null;

    if (!isJson || !data) {
      renderHubDiscoverOfflineState(listEl);
      return null;
    }
    if (!data.success) {
      renderHubDiscoverOfflineState(listEl, {
        title: "Unable to load Model Hub catalog",
        message: _sanitizeHubErrorMessage(
          data.error,
          "The local HUGUR bridge could not complete the catalog search. Retry or check your local libraries.",
        ),
      });
      return data;
    }
    if (offlineBanner) {
      offlineBanner.classList.toggle("hidden", !data.offline);
    }
    _hubState.models = data.models || [];
    renderHubModelList(_hubState.models);
    if (_hubState.models.length > 0) {
      const stillPresent = _hubState.models.find((m) => m.id === _hubState.selectedModelId && m.registry === _hubState.selectedRegistry);
      const target = stillPresent || _hubState.models[0];
      selectHubModel(target);
    } else {
      _hubState.detailRequestSeq += 1;
      if (_hubState.detailAbortController) {
        try {
          _hubState.detailAbortController.abort();
        } catch { /* ignore */ }
        _hubState.detailAbortController = null;
      }
      const insp = document.getElementById("hub-model-inspector");
      if (insp) {
        insp.innerHTML = `<div class="hub-inspector-empty">No models matched your current search &amp; hardware filters.</div>`;
      }
    }
    return data;
  } catch (err) {
    if ((err && err.name === "AbortError") || reqSeq !== _hubState.searchRequestSeq) {
      return null;
    }
    renderHubDiscoverOfflineState(listEl);
    return null;
  } finally {
    if (_hubState.searchAbortController === controller) {
      _hubState.searchAbortController = null;
    }
  }
}

export function renderHubModelList(models) {
  const listEl = document.getElementById("hub-model-list");
  if (!listEl) return;
  listEl.innerHTML = "";
  if (!models || models.length === 0) {
    listEl.innerHTML = `<div class="hub-empty-state">No matching models found. Try broadening your query or disabling "Fits My Hardware".</div>`;
    return;
  }

  models.forEach((m) => {
    const card = document.createElement("button");
    card.type = "button";
    const isSel = m.id === _hubState.selectedModelId && m.registry === _hubState.selectedRegistry;
    card.className = `hub-model-card${isSel ? " selected" : ""}`;
    card.setAttribute("aria-pressed", isSel ? "true" : "false");
    card.dataset.modelId = m.id;
    card.dataset.registry = m.registry || "";

    const fit = m.fit || { fit_badge: "CPU OFFLOAD", fit_level: "muted" };
    const regLabel = m.registry === "huggingface" ? "Hugging Face" : "Ollama";
    const countWord = m.registry === "ollama" ? "pulls" : "downloads";

    card.innerHTML = `
      <span class="hub-model-card-top">
        <span class="hub-model-card-body">
          <span class="hub-model-title">${escapeHtml(m.name || m.id)}</span>
          <span class="hub-model-meta">
            <span class="hub-pill">${escapeHtml(regLabel)}</span>
            <span class="hub-pill mono">${escapeHtml(m.params || "—")}</span>
            <span class="text-muted font-mono">${escapeHtml(_formatDownloads(m.downloads))} ${countWord}</span>
          </span>
        </span>
        <span class="hub-fit-badge ${escapeHtml(fit.fit_level || "muted")}">${escapeHtml(fit.fit_badge || "CPU OFFLOAD")}</span>
      </span>
    `;
    card.addEventListener("click", () => selectHubModel(m));
    listEl.appendChild(card);
  });
}

export async function selectHubModel(modelSummary) {
  const reqSeq = ++_hubState.detailRequestSeq;
  if (_hubState.detailAbortController) {
    try {
      _hubState.detailAbortController.abort();
    } catch { /* ignore */ }
  }
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  _hubState.detailAbortController = controller;

  _hubState.selectedModelId = modelSummary.id;
  _hubState.selectedRegistry = modelSummary.registry;
  _hubState.selectedQuantIdx = 0;
  _hubState.includeMmproj = false;
  _hubState.targetRuntime = modelSummary.registry === "ollama" ? "ollama" : "llama.cpp";

  const targetRegistry = modelSummary.registry || "";
  document.querySelectorAll(".hub-model-card").forEach((c) => {
    const isMatch = c.dataset.modelId === modelSummary.id && (c.dataset.registry || "") === targetRegistry;
    c.classList.toggle("selected", isMatch);
    c.setAttribute("aria-pressed", isMatch ? "true" : "false");
  });

  const insp = document.getElementById("hub-model-inspector");
  if (!insp) return;
  insp.innerHTML = `<div class="hub-inspector-empty">Inspecting ${escapeHtml(modelSummary.name || modelSummary.id)}...</div>`;

  try {
    const qs = new URLSearchParams({ id: modelSummary.id, registry: modelSummary.registry });
    const fetchOpts = controller ? { signal: controller.signal } : undefined;
    const res = await fetch(`${API_BASE}/api/hub/model_detail?${qs.toString()}`, fetchOpts);
    if (reqSeq !== _hubState.detailRequestSeq) return;

    const { isJson, data } = await _parseJsonResponseSafe(res);
    if (reqSeq !== _hubState.detailRequestSeq) return;

    if (res.ok && isJson && data && data.success && data.model) {
      _hubState.selectedDetail = data.model;
      renderHubInspector(data.model);
    } else {
      _hubState.selectedDetail = modelSummary;
      renderHubInspector(modelSummary);
    }
  } catch (err) {
    if ((err && err.name === "AbortError") || reqSeq !== _hubState.detailRequestSeq) {
      return;
    }
    _hubState.selectedDetail = modelSummary;
    renderHubInspector(modelSummary);
  } finally {
    if (_hubState.detailAbortController === controller) {
      _hubState.detailAbortController = null;
    }
  }
}

export function updateHubInspectorQuantFit(detail, insp) {
  if (!detail || !insp) return;
  const quants = detail.quantizations || [];
  const activeQuant = quants[_hubState.selectedQuantIdx] || quants[0] || null;
  const fit = (activeQuant && activeQuant.fit) || detail.fit || {
    fit_badge: "CPU OFFLOAD",
    fit_level: "muted",
    gpu_layers: 0,
    total_layers: detail.num_layers || 32,
    estimated_vram_gb: 0,
  };
  const fitSummary = `${fit.fit_badge || "CPU OFFLOAD"} · ${fit.gpu_layers || 0}/${fit.total_layers || 32} GPU layers · ${fit.estimated_vram_gb || 0} GB VRAM`;
  const fitBox = (typeof insp.querySelector === "function" && insp.querySelector("#hub-inspector-fit-box"))
    || document.getElementById("hub-inspector-fit-box");
  if (fitBox) {
    fitBox.className = `hub-fit-readout ${fit.fit_level || "muted"}`;
    fitBox.textContent = fitSummary;
  }
  if (typeof insp.querySelectorAll === "function") {
    insp.querySelectorAll(".hub-quant-option").forEach((opt) => {
      const radio = typeof opt.querySelector === "function" ? opt.querySelector('input[name="hub-quant-radio"]') : null;
      const isSelected = radio ? (Number(radio.value) || 0) === _hubState.selectedQuantIdx : false;
      opt.classList.toggle("active", isSelected);
    });
  }
}

const ACTIVE_QUEUE_STATUSES = new Set(["queued", "downloading", "verifying"]);

function _getHubQueueJobKey(job) {
  if (!job || typeof job !== "object") return "";
  if (job.job_id !== undefined && job.job_id !== null && String(job.job_id).trim()) {
    return String(job.job_id).trim();
  }
  return `${String(job.model_id || "").trim()}|${String(job.quantization || "").trim()}|${String(job.runtime || "").trim()}`;
}

function _getInspectorCtaLabel(detail, runtime) {
  if (detail && detail.registry === "ollama") return "Pull with Ollama";
  return runtime === "ollama" ? "Queue Download (Ollama)" : "Queue Download (llama.cpp)";
}

export function hasActiveQueueJobForSelection(
  detail,
  quantIdx = _hubState.selectedQuantIdx,
  runtime = _hubState.targetRuntime,
) {
  if (!detail || detail.registry === "ollama") return false;
  const jobs = Array.isArray(_hubState.queueJobs) ? _hubState.queueJobs : [];
  if (jobs.length === 0) return false;

  const quants = detail.quantizations || [];
  const chosen = quants[quantIdx] || quants[0] || null;
  const targetModelId = String(detail.id || "").trim().toLowerCase();
  const targetQuant = String((chosen && chosen.quant) || "GGUF").trim().toLowerCase();
  const targetRuntime = (runtime === "ollama" ? "ollama" : "llama.cpp").toLowerCase();

  if (!targetModelId) return false;

  return jobs.some((job) => {
    if (!job || !ACTIVE_QUEUE_STATUSES.has(String(job.status || "").trim().toLowerCase())) {
      return false;
    }
    const jobModelId = String(job.model_id || "").trim().toLowerCase();
    const jobQuant = String(job.quantization || "GGUF").trim().toLowerCase();
    const jobRuntime = String(job.runtime || "").trim().toLowerCase();
    return (
      jobModelId === targetModelId &&
      jobQuant === targetQuant &&
      jobRuntime === targetRuntime
    );
  });
}

export function syncHubInspectorQueueButton(detailOverride = null) {
  const btnQueue = document.getElementById("btn-hub-queue-download");
  if (!btnQueue) return;

  const detail = detailOverride || _hubState.selectedDetail;
  if (_hubState.enqueueInFlight) {
    btnQueue.disabled = true;
    btnQueue.setAttribute("aria-busy", "true");
    btnQueue.textContent = "Queueing download...";
    btnQueue.dataset.queueState = "enqueueing";
    return;
  }

  btnQueue.removeAttribute("aria-busy");
  if (detail && hasActiveQueueJobForSelection(detail, _hubState.selectedQuantIdx, _hubState.targetRuntime)) {
    btnQueue.disabled = true;
    btnQueue.textContent = "Already in Queue";
    btnQueue.dataset.queueState = "already-queued";
    return;
  }

  btnQueue.disabled = false;
  btnQueue.textContent = _getInspectorCtaLabel(detail, _hubState.targetRuntime);
  delete btnQueue.dataset.queueState;
}

export function _resolveCompletedQueueModelName(job) {
  if (!job || typeof job !== "object") return "";
  const files = Array.isArray(job.files) ? job.files : [];
  const primaryFile = files.find((f) => f && !f.is_mmproj && f.filename) || files[0] || null;
  const primaryFilename = primaryFile && primaryFile.filename ? String(primaryFile.filename).trim() : "";
  const primaryFinalPath = primaryFile && primaryFile.final_path ? String(primaryFile.final_path).trim().toLowerCase() : "";
  const primaryStem = primaryFilename.replace(/\.gguf$/i, "").toLowerCase();

  const indexed = Array.isArray(_hubState.indexedModels) ? _hubState.indexedModels : [];
  if (indexed.length > 0 && (primaryFilename || primaryFinalPath)) {
    const matched = indexed.find((m) => {
      if (!m || !m.name) return false;
      const mPath = String(m.path || "").trim().toLowerCase();
      const mName = String(m.name || "").trim().toLowerCase();
      if (primaryFinalPath && mPath === primaryFinalPath) return true;
      if (primaryFilename) {
        const lowerFile = primaryFilename.toLowerCase();
        if (mPath.endsWith(`/${lowerFile}`) || mPath.endsWith(`\\${lowerFile}`)) return true;
        if (mName === lowerFile || mName === primaryStem) return true;
      }
      return false;
    });
    if (matched && matched.name) return matched.name;
  }

  return primaryFilename || String(job.model_id || "").trim();
}

export async function _useCompletedQueueJobInChat(job) {
  const modelName = _resolveCompletedQueueModelName(job);
  if (!modelName) return { ok: false, reason: "missing_model" };
  let switchResult = { ok: true };
  if (typeof switchModel === "function") {
    switchResult = await switchModel(modelName);
  }
  if (!switchResult || switchResult.ok !== false) {
    if (typeof switchTab === "function") {
      switchTab("chat");
    }
  }
  return switchResult;
}

export function renderHubInspector(detail) {
  const insp = document.getElementById("hub-model-inspector");
  if (!insp) return;

  const quants = detail.quantizations || [];
  const activeQuant = quants[_hubState.selectedQuantIdx] || quants[0] || null;
  const fit = (activeQuant && activeQuant.fit) || detail.fit || {
    fit_badge: "CPU OFFLOAD",
    fit_level: "muted",
    gpu_layers: 0,
    total_layers: detail.num_layers || 32,
    estimated_vram_gb: 0,
  };
  const mmprojs = detail.mmproj_files || [];
  const ctxK = detail.native_ctx ? `${Math.round(Number(detail.native_ctx) / 1024)}K ctx` : "8K ctx";
  const archLine = `${detail.arch || "llama"} · ${detail.num_layers || fit.total_layers || 32} layers · ${ctxK}`;
  const fitSummary = `${fit.fit_badge || "CPU OFFLOAD"} · ${fit.gpu_layers || 0}/${fit.total_layers || 32} GPU layers · ${fit.estimated_vram_gb || 0} GB VRAM`;

  let quantHtml;
  if (quants.length > 0) {
    quantHtml = quants.map((q, idx) => {
      const checked = idx === _hubState.selectedQuantIdx;
      const shardNote = q.shard_count && q.shard_count > 1 ? ` (${q.shard_count} shards)` : "";
      const sizeStr = q.size_gb ? `${q.size_gb} GB` : (q.size_bytes ? _formatBytesShort(q.size_bytes) : "—");
      return `
        <label class="hub-quant-option${checked ? " active" : ""}">
          <span class="hub-quant-left">
            <input type="radio" name="hub-quant-radio" value="${idx}" ${checked ? "checked" : ""} />
            <span>${escapeHtml(q.quant || "GGUF")}${escapeHtml(shardNote)}</span>
          </span>
          <span class="text-muted">${escapeHtml(sizeStr)}</span>
        </label>
      `;
    }).join("");
  } else {
    quantHtml = `<div class="text-xs text-muted">No GGUF quantization files listed.</div>`;
  }

  const mmprojHtml = mmprojs.length > 0
    ? `<label class="hub-mmproj-check">
         <input type="checkbox" id="hub-mmproj-checkbox" ${_hubState.includeMmproj ? "checked" : ""} />
         <span>Include mmproj vision projector (${escapeHtml(mmprojs[0].filename)}${mmprojs[0].size_gb ? ` · ${mmprojs[0].size_gb} GB` : ""})</span>
       </label>`
    : `<label class="hub-mmproj-check" style="opacity:0.55;">
         <input type="checkbox" id="hub-mmproj-checkbox" disabled />
         <span>Include mmproj vision projector (none in repo)</span>
       </label>`;

  const isOllamaRegistry = detail.registry === "ollama";
  if (isOllamaRegistry) {
    _hubState.targetRuntime = "ollama";
  } else if (_hubState.targetRuntime !== "ollama" && _hubState.targetRuntime !== "llama.cpp") {
    _hubState.targetRuntime = "llama.cpp";
  }

  const ctaLabel =
    typeof _getInspectorCtaLabel === "function"
      ? _getInspectorCtaLabel(detail, _hubState.targetRuntime)
      : isOllamaRegistry
        ? "Pull with Ollama"
        : _hubState.targetRuntime === "ollama"
          ? "Queue Download (Ollama)"
          : "Queue Download (llama.cpp)";

  const runtimeControlHtml = isOllamaRegistry
    ? `<div>
         <span class="hub-field-label">Target Runtime</span>
         <div id="hub-runtime-locked" class="hub-runtime-locked" role="status" aria-label="Target Runtime locked to Ollama">
           <span class="hub-runtime-locked-name">
             <svg class="hub-runtime-lock-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
               <path d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"></path>
             </svg>
             <span>Ollama</span>
           </span>
           <span class="hub-runtime-locked-badge">Native registry pull</span>
         </div>
         <p class="hub-runtime-helper">Ollama library tags pull directly through your local Ollama engine.</p>
       </div>`
    : `<div>
         <label class="hub-field-label" for="hub-runtime-select">Target Runtime</label>
         <select id="hub-runtime-select" class="hub-select" style="width:100%;">
           <option value="llama.cpp" ${_hubState.targetRuntime === "llama.cpp" ? "selected" : ""}>llama.cpp</option>
           <option value="ollama" ${_hubState.targetRuntime === "ollama" ? "selected" : ""}>Ollama</option>
         </select>
       </div>`;

  insp.innerHTML = `
    <div>
      <h3 class="hub-inspector-title">${escapeHtml(detail.name || detail.id)}</h3>
      <div class="hub-inspector-arch">${escapeHtml(archLine)}</div>
    </div>

    <div class="hub-fit-readout ${escapeHtml(fit.fit_level || "muted")}" id="hub-inspector-fit-box">
      ${escapeHtml(fitSummary)}
    </div>

    <div>
      <span class="hub-field-label">Quantization Variant</span>
      <div class="hub-quant-list" role="radiogroup" aria-label="Quantization Variants">
        ${quantHtml}
      </div>
    </div>

    ${mmprojHtml}

    ${runtimeControlHtml}

    <div class="hub-inspector-footer">
      <button type="button" id="btn-hub-queue-download" class="hub-primary-cta">${escapeHtml(ctaLabel)}</button>
    </div>
  `;

  insp.querySelectorAll('input[name="hub-quant-radio"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      _hubState.selectedQuantIdx = Number(radio.value) || 0;
      updateHubInspectorQuantFit(detail, insp);
      if (typeof syncHubInspectorQueueButton === "function") {
        syncHubInspectorQueueButton(detail);
      }
    });
  });

  const mmChk = document.getElementById("hub-mmproj-checkbox");
  if (mmChk && !mmChk.disabled) {
    mmChk.addEventListener("change", () => {
      _hubState.includeMmproj = Boolean(mmChk.checked);
    });
  }

  const btnQueue = document.getElementById("btn-hub-queue-download");
  const rtSel = document.getElementById("hub-runtime-select");
  if (rtSel) {
    rtSel.addEventListener("change", () => {
      _hubState.targetRuntime = rtSel.value === "ollama" ? "ollama" : "llama.cpp";
      if (typeof syncHubInspectorQueueButton === "function") {
        syncHubInspectorQueueButton(detail);
      } else if (btnQueue) {
        btnQueue.textContent =
          _hubState.targetRuntime === "ollama"
            ? "Queue Download (Ollama)"
            : "Queue Download (llama.cpp)";
      }
    });
  }

  if (btnQueue) {
    if (typeof syncHubInspectorQueueButton === "function") {
      syncHubInspectorQueueButton(detail);
    }
    btnQueue.addEventListener("click", () => handleHubQueueAction(detail));
  }
}

export async function handleHubQueueAction(detail) {
  const quants = detail.quantizations || [];
  const chosen = quants[_hubState.selectedQuantIdx] || quants[0] || null;

  if (detail.registry === "ollama") {
    const tag = (chosen && chosen.tag) || detail.id;
    openModelInstallModal({
      tag,
      name: tag,
      size: chosen && chosen.size_gb ? `${chosen.size_gb} GB` : `${detail.size_gb || 4.7} GB`,
      desc: detail.desc || "Ollama library model",
    }, true);
    return;
  }

  if (_hubState.enqueueInFlight) {
    return;
  }

  if (!chosen || !Array.isArray(chosen.shards) || chosen.shards.length === 0) {
    showToast("No downloadable GGUF shards found for this variant.", "warning");
    return;
  }

  const targetRuntime = _hubState.targetRuntime === "ollama" ? "ollama" : "llama.cpp";
  if (hasActiveQueueJobForSelection(detail, _hubState.selectedQuantIdx, targetRuntime)) {
    syncHubInspectorQueueButton(detail);
    return;
  }

  const files = chosen.shards.map((s) => ({
    filename: s.filename,
    url: s.url,
    size_bytes: s.size_bytes || 0,
    sha256: s.sha256 || "",
    is_mmproj: false,
  }));

  if (_hubState.includeMmproj && Array.isArray(detail.mmproj_files) && detail.mmproj_files.length > 0) {
    const mp = detail.mmproj_files[0];
    files.push({
      filename: mp.filename,
      url: mp.url,
      size_bytes: mp.size_bytes || 0,
      sha256: mp.sha256 || "",
      is_mmproj: true,
    });
  }

  _hubState.enqueueInFlight = true;
  syncHubInspectorQueueButton(detail);

  try {
    const res = await fetch(`${API_BASE}/api/hub/queue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "enqueue",
        model_id: detail.id,
        registry: detail.registry,
        quantization: chosen.quant || "GGUF",
        runtime: targetRuntime,
        files,
      }),
    });
    const { isJson, data } = await _parseJsonResponseSafe(res);
    if (res.ok && isJson && data && data.success) {
      showToast(`Queued ${detail.id} (${chosen.quant || "GGUF"}) for ${targetRuntime}.`, "success", "Download Queued");
      switchHubTab("queue");
      await loadHubQueue();
    } else {
      const errMsg = _sanitizeHubErrorMessage(
        data && data.error,
        "Could not queue download.",
      );
      showToast(errMsg, "error");
    }
  } catch (err) {
    const errMsg = _sanitizeHubErrorMessage(err, "Could not queue download.");
    showToast(errMsg, "error");
  } finally {
    _hubState.enqueueInFlight = false;
    syncHubInspectorQueueButton(detail);
  }
}

function renderHubWatchFoldersError(message) {
  const chipsEl = document.getElementById("hub-watch-folders-list");
  const detEl = document.getElementById("hub-detected-folders-bar");
  const grid = document.getElementById("hub-indexed-gguf-list");
  const summary = document.getElementById("hub-indexed-summary");

  if (detEl) {
    detEl.classList.add("hidden");
    detEl.innerHTML = "";
  }
  if (summary) {
    summary.textContent = "Unavailable";
  }
  if (chipsEl && grid) {
    chipsEl.innerHTML = `<span class="text-xs text-muted">Watch folders unavailable while the local library service is unreachable.</span>`;
  }
  const targetEl = grid || chipsEl;
  if (targetEl) {
    renderHubInlineErrorState(targetEl, {
      title: "Unable to load Local Libraries",
      message,
      retryButtonId: "btn-hub-local-retry",
      retryLabel: "Retry",
      sectionLabel: "Local Libraries",
      onRetry: () => loadHubWatchFolders(),
    });
  }
}

export async function loadHubWatchFolders() {
  const fallbackMsg = "The local HUGUR bridge could not load watch folders and indexed GGUF models. Retry once the bridge is available.";
  try {
    const res = await fetch(`${API_BASE}/api/hub/watch_folders`);
    if (!res.ok) {
      renderHubWatchFoldersError(fallbackMsg);
      return null;
    }
    const { isJson, data } = await _parseJsonResponseSafe(res);
    if (!isJson || !data) {
      renderHubWatchFoldersError(fallbackMsg);
      return null;
    }
    if (!data.success) {
      renderHubWatchFoldersError(_sanitizeHubErrorMessage(data.error, fallbackMsg));
      return data;
    }
    _hubState.watchFolders = data.watch_folders || [];
    _hubState.detectedFolders = data.detected_folders || [];
    _hubState.indexedModels = data.models || [];
    renderHubWatchFolders();
    renderHubIndexedModels();
    return data;
  } catch (err) {
    renderHubWatchFoldersError(_sanitizeHubErrorMessage(err, fallbackMsg));
    return null;
  }
}

export function renderHubWatchFolders() {
  const chipsEl = document.getElementById("hub-watch-folders-list");
  const detEl = document.getElementById("hub-detected-folders-bar");
  if (chipsEl) {
    chipsEl.innerHTML = "";
    if (_hubState.watchFolders.length === 0) {
      chipsEl.innerHTML = `<span class="text-xs text-muted">No watch folders connected yet. Click "Import Local Model" to link a folder or register a single GGUF file.</span>`;
    } else {
      _hubState.watchFolders.forEach((wf) => {
        const chip = document.createElement("div");
        chip.className = "hub-watch-chip";
        const count = Number(wf.model_count) || 0;
        const modelWord = count === 1 ? "model" : "models";
        const displayPath = wf.path || wf.label || "";
        chip.innerHTML = `
          <span class="font-mono">${escapeHtml(displayPath)} &middot; ${count} ${modelWord}</span>
          <button type="button" class="hub-watch-chip-unlink btn-unlink-wf" title="Unlink folder from index (never deletes disk files)" aria-label="Unlink ${escapeHtml(displayPath)}">
            <svg class="btn-icon-xs" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
          </button>
        `;
        const unlinkBtn = chip.querySelector(".btn-unlink-wf");
        if (unlinkBtn) {
          unlinkBtn.addEventListener("click", async () => {
            unlinkBtn.disabled = true;
            try {
              const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ action: "remove", path: wf.path }),
              });
              const { isJson, data } = await _parseJsonResponseSafe(res);
              if (!res.ok || !isJson || !data || !data.success) {
                const errMsg = _sanitizeHubErrorMessage(
                  data && data.error,
                  "Could not unlink watch folder.",
                );
                showToast(errMsg, "error", "Watch Folder Error");
                return;
              }
              showToast(`Unlinked watch folder (disk files untouched).`, "info", "Watch Folder Removed");
              await loadHubWatchFolders();
              await loadInstalledModels({ forceFit: true });
            } catch (err) {
              const errMsg = _sanitizeHubErrorMessage(err, "Could not unlink watch folder.");
              showToast(errMsg, "error", "Watch Folder Error");
            } finally {
              if (unlinkBtn.isConnected) {
                unlinkBtn.disabled = false;
              }
            }
          });
        }
        chipsEl.appendChild(chip);
      });
    }
  }

  if (detEl) {
    const connectedSet = new Set(_hubState.watchFolders.map((w) => String(w.path || "").toLowerCase()));
    const unconnected = _hubState.detectedFolders.filter((d) => !connectedSet.has(String(d.path || "").toLowerCase()));
    if (unconnected.length === 0) {
      detEl.classList.add("hidden");
      detEl.innerHTML = "";
    } else {
      detEl.classList.remove("hidden");
      detEl.innerHTML = "";
      const first = unconnected[0];
      const msg = document.createElement("span");
      msg.textContent = `Detected existing ${first.label} library: ${first.path}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-primary btn-xs";
      btn.textContent = `Import ${first.label} (1-Click)`;
      btn.addEventListener("click", () => addHubWatchFolder(first.path, first.label));
      detEl.appendChild(msg);
      detEl.appendChild(btn);
    }
  }
}

export function renderHubIndexedModels() {
  const grid = document.getElementById("hub-indexed-gguf-list");
  const summary = document.getElementById("hub-indexed-summary");
  if (summary) summary.textContent = `${_hubState.indexedModels.length} indexed`;
  if (!grid) return;
  grid.innerHTML = "";

  if (_hubState.indexedModels.length === 0) {
    grid.innerHTML = `<div class="hub-empty-state">No external GGUF models indexed yet. Add a watch folder above to discover local .gguf files.</div>`;
    return;
  }

  _hubState.indexedModels.forEach((m) => {
    const fit = m.fit || { fit_badge: "CPU OFFLOAD", fit_level: "muted" };
    const ctxK = m.native_ctx ? `${Math.round(Number(m.native_ctx) / 1024)}K ctx` : "8K ctx";
    const card = document.createElement("div");
    card.className = "hub-local-card";
    card.innerHTML = `
      <div class="hub-model-card-top">
        <div style="min-width:0;">
          <h4 class="hub-model-title">${escapeHtml(m.name)}</h4>
          <div class="hub-model-meta">
            <span class="hub-pill mono">${escapeHtml(m.quantization || "GGUF")}</span>
            <span class="hub-pill mono">${escapeHtml(String(m.size_gb || 0))} GB</span>
            <span class="hub-pill mono">${escapeHtml(ctxK)}</span>
            ${m.mmproj_path ? `<span class="hub-pill mono">mmproj</span>` : ""}
            ${m.shard_count > 1 ? `<span class="hub-pill mono">${m.shard_count} shards</span>` : ""}
          </div>
        </div>
        <span class="hub-fit-badge ${escapeHtml(fit.fit_level || "muted")}">${escapeHtml(fit.fit_badge || "CPU OFFLOAD")}</span>
      </div>
      <div class="text-xs text-muted font-mono" style="word-break:break-all;">${escapeHtml(m.path || "")}</div>
      <div class="hub-local-card-actions">
        <select class="hub-select hub-local-runtime-sel" aria-label="Runtime for ${escapeHtml(m.name)}">
          <option value="llama.cpp" ${(m.preferred_runtime || "llama.cpp") === "llama.cpp" ? "selected" : ""}>llama.cpp</option>
          <option value="ollama" ${m.preferred_runtime === "ollama" ? "selected" : ""}>Ollama</option>
        </select>
        <button type="button" class="btn btn-secondary btn-xs btn-load-settings-model" data-name="${escapeHtml(m.name)}">Load Settings</button>
        <button type="button" class="btn btn-primary btn-xs btn-use-indexed-model">Use in Chat</button>
      </div>
    `;

    card.querySelector(".btn-load-settings-model")?.addEventListener("click", async () => {
      if (typeof openModelLoadSettingsDrawer === "function") {
        await openModelLoadSettingsDrawer(m.name);
      }
    });

    const runtimeSel = card.querySelector(".hub-local-runtime-sel");
    if (runtimeSel) {
      let prevRuntime = runtimeSel.value;
      runtimeSel.addEventListener("change", async (e) => {
        const rt = e.target.value;
        runtimeSel.disabled = true;
        try {
          const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "set_runtime", model: m.name, runtime: rt }),
          });
          const { isJson, data } = await _parseJsonResponseSafe(res);
          if (!res.ok || !isJson || !data || !data.success) {
            runtimeSel.value = prevRuntime;
            const errMsg = _sanitizeHubErrorMessage(
              data && data.error,
              `Failed to update runtime for ${m.name}.`,
            );
            showToast(errMsg, "error", "Runtime Update Failed");
            return;
          }
          prevRuntime = rt;
          m.preferred_runtime = rt;
          showToast(`Runtime for ${m.name} set to ${rt}.`, "success", "Runtime Updated");
        } catch (err) {
          runtimeSel.value = prevRuntime;
          const errMsg = _sanitizeHubErrorMessage(err, `Failed to update runtime for ${m.name}.`);
          showToast(errMsg, "error", "Runtime Update Failed");
        } finally {
          runtimeSel.disabled = false;
        }
      });
    }

    const useIndexedBtn = card.querySelector(".btn-use-indexed-model");
    if (useIndexedBtn) {
      useIndexedBtn.addEventListener("click", async () => {
        useIndexedBtn.disabled = true;
        try {
          await switchModel(m.name);
        } finally {
          useIndexedBtn.disabled = false;
        }
      });
    }

    grid.appendChild(card);
  });
}

function renderHubQueueError(message) {
  if (_hubState.queuePoller) {
    _hubState.queuePoller.stop();
  }
  const listEl = document.getElementById("hub-queue-list");
  if (!listEl) return;
  renderHubInlineErrorState(listEl, {
    title: "Unable to load Download Queue",
    message,
    retryButtonId: "btn-hub-queue-retry",
    retryLabel: "Retry",
    sectionLabel: "Download Queue",
    onRetry: () => loadHubQueue(),
  });
}

export async function loadHubQueue() {
  const fallbackMsg = "The local HUGUR bridge could not load the download queue. Polling is paused until you retry.";
  try {
    const res = await fetch(`${API_BASE}/api/hub/queue`);
    if (!res.ok) {
      renderHubQueueError(fallbackMsg);
      return null;
    }
    const { isJson, data } = await _parseJsonResponseSafe(res);
    if (!isJson || !data) {
      renderHubQueueError(fallbackMsg);
      return null;
    }
    if (!data.success) {
      renderHubQueueError(_sanitizeHubErrorMessage(data.error, fallbackMsg));
      return data;
    }
    const jobs = Array.isArray(data.jobs) ? data.jobs : [];
    _hubState.queueJobs = jobs;

    if (!(_hubState.knownCompletedJobIds instanceof Set)) {
      _hubState.knownCompletedJobIds = new Set();
    }

    const newlyCompleted = [];
    if (!_hubState.queueHydrated) {
      jobs.forEach((job) => {
        if (job && job.status === "completed") {
          const key = _getHubQueueJobKey(job);
          if (key) _hubState.knownCompletedJobIds.add(key);
        }
      });
      _hubState.queueHydrated = true;
    } else {
      jobs.forEach((job) => {
        const key = _getHubQueueJobKey(job);
        if (!key) return;
        if (job.status === "completed") {
          if (!_hubState.knownCompletedJobIds.has(key)) {
            _hubState.knownCompletedJobIds.add(key);
            newlyCompleted.push(job);
          }
        } else if (_hubState.knownCompletedJobIds.has(key)) {
          _hubState.knownCompletedJobIds.delete(key);
        }
      });
    }

    renderHubQueue(_hubState.queueJobs);
    syncHubInspectorQueueButton();

    const activeCount = _hubState.queueJobs.filter((j) =>
      ACTIVE_QUEUE_STATUSES.has(String((j && j.status) || "").trim().toLowerCase()),
    ).length;
    const badge = document.getElementById("hub-queue-count-badge");
    if (badge) {
      badge.textContent = String(activeCount);
      badge.classList.toggle("hub-tab-count-muted", activeCount === 0);
    }

    if (newlyCompleted.length > 0) {
      const refreshTasks = [Promise.resolve().then(() => loadHubWatchFolders())];
      if (typeof loadInstalledModels === "function") {
        refreshTasks.push(Promise.resolve().then(() => loadInstalledModels()));
      }
      await Promise.allSettled(refreshTasks);

      if (typeof showToast === "function") {
        const primaryJob = newlyCompleted[0];
        const shortName = String(primaryJob.model_id || "").split("/").pop() || primaryJob.model_id || "Model";
        const toastMsg =
          newlyCompleted.length === 1
            ? `${shortName} is now available in Chat`
            : `${newlyCompleted.length} downloaded models are now available in Chat`;
        showToast(
          toastMsg,
          "success",
          newlyCompleted.length === 1 ? "Model Ready" : "Models Ready",
          null,
          {
            actionLabel: "Open Chat",
            onAction: () => {
              _useCompletedQueueJobInChat(primaryJob);
            },
          },
        );
      }
    }

    if (!_hubState.queuePoller) {
      _hubState.queuePoller = createSingleFlightPoller(() => loadHubQueue(), 1200);
    }
    if (activeCount > 0) {
      _hubState.queuePoller.start(false);
    } else {
      _hubState.queuePoller.stop();
    }
    return data;
  } catch (err) {
    renderHubQueueError(_sanitizeHubErrorMessage(err, fallbackMsg));
    return null;
  }
}

export function renderHubQueue(jobs) {
  const listEl = document.getElementById("hub-queue-list");
  if (!listEl) return;

  let restoreFocusTarget = null;
  if (typeof document !== "undefined") {
    const active = document.activeElement;
    if (active && listEl.contains(active) && typeof active.closest === "function") {
      const activeCard = active.closest(".hub-queue-card");
      const activeJobId = activeCard && activeCard.dataset ? activeCard.dataset.jobId || "" : "";
      if (activeJobId) {
        if (active.dataset && active.dataset.action) {
          restoreFocusTarget = { jobId: activeJobId, action: active.dataset.action, useChat: false };
        } else if (active.classList && active.classList.contains("btn-q-use-chat")) {
          restoreFocusTarget = { jobId: activeJobId, action: "", useChat: true };
        }
      }
    }
  }

  listEl.innerHTML = "";

  if (!jobs || jobs.length === 0) {
    listEl.innerHTML = `<div class="hub-empty-state">No downloads in queue. Select a model in Discover to queue a download.</div>`;
    return;
  }

  let matchedFocusEl = null;
  jobs.forEach((job) => {
    const card = document.createElement("div");
    const isCompleted = job.status === "completed";
    const jobKey = String(job.job_id || job.model_id || "");
    card.className = `hub-queue-card${isCompleted ? " hub-queue-card-completed" : ""}`;
    card.dataset.jobId = jobKey;
    const rawPct = Math.min(100, Math.max(0, Number(job.progress_pct || 0)));
    const pct = isCompleted ? 100 : Math.min(99.9, rawPct);
    const statusBadgeClass = isCompleted ? "good" : (job.status === "error" ? "bad" : (job.status === "paused" ? "warn" : "muted"));

    const filesHtml = (job.files || []).map((f) => {
      const shaHtml = f.sha256_verified
        ? ` · <span class="hub-queue-sha-ok">SHA-256 OK</span>`
        : (f.status === "verifying" ? " · Verifying SHA-256..." : "");
      return `<div>${escapeHtml(f.filename)} — ${escapeHtml(_formatBytesShort(f.downloaded_bytes))} / ${escapeHtml(_formatBytesShort(f.size_bytes))}${shaHtml}</div>`;
    }).join("");

    const actionButtons = [];
    if (job.status === "downloading" || job.status === "queued") {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs btn-q-action" data-action="pause">Pause</button>`);
    }
    if (job.status === "paused" || job.status === "error") {
      actionButtons.push(`<button type="button" class="btn btn-primary btn-xs btn-q-action" data-action="resume">Resume</button>`);
    }
    if (!isCompleted && job.status !== "cancelled") {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs text-danger btn-q-action" data-action="cancel">Cancel</button>`);
    }
    if (isCompleted) {
      actionButtons.push(`<button type="button" class="btn btn-primary btn-xs btn-q-use-chat">Use in Chat</button>`);
    }
    if (["completed", "cancelled", "error"].includes(job.status)) {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs btn-q-action" data-action="remove">Dismiss</button>`);
    }

    const completedFooterHtml = isCompleted
      ? `<div class="hub-queue-completed-footer">
          <div class="hub-queue-ready-note">
            <svg class="hub-queue-ready-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>
            <span>Added to Local Libraries and ready in Chat</span>
          </div>
          <div class="hub-queue-card-actions">
            ${actionButtons.join("")}
          </div>
        </div>`
      : "";

    card.innerHTML = `
      <div class="hub-queue-top">
        <div>
          <strong class="font-mono hub-queue-model-id">${escapeHtml(job.model_id)}</strong>
          <span class="hub-pill mono" style="margin-left:6px;">${escapeHtml(job.quantization || "GGUF")}</span>
          <span class="hub-fit-badge ${statusBadgeClass}" style="margin-left:6px;">${escapeHtml(job.status)}</span>
        </div>
        <div class="flex-center-gap">
          <span class="font-mono text-xs${isCompleted ? " hub-queue-pct-completed" : ""}">${pct.toFixed(1)}%</span>
          ${isCompleted ? "" : actionButtons.join("")}
        </div>
      </div>
      <div class="hub-queue-progress-track">
        <div class="hub-queue-progress-fill${isCompleted ? " completed" : ""}" style="width:${pct}%"></div>
      </div>
      <div class="hub-queue-files">${filesHtml}</div>
      ${completedFooterHtml}
      ${job.error ? `<div class="text-xs text-danger">${escapeHtml(job.error)}</div>` : ""}
    `;

    const useChatBtn = card.querySelector(".btn-q-use-chat");
    if (useChatBtn) {
      useChatBtn.addEventListener("click", async () => {
        useChatBtn.disabled = true;
        try {
          await _useCompletedQueueJobInChat(job);
        } finally {
          if (useChatBtn.isConnected) {
            useChatBtn.disabled = false;
          }
        }
      });
    }

    const cardActionButtons = Array.from(card.querySelectorAll(".btn-q-action"));
    cardActionButtons.forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.dataset.action;
        cardActionButtons.forEach((b) => {
          b.disabled = true;
        });
        try {
          const res = await fetch(`${API_BASE}/api/hub/queue`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action, job_id: job.job_id }),
          });
          const { isJson, data } = await _parseJsonResponseSafe(res);
          if (!res.ok || !isJson || !data || !data.success) {
            const errMsg = _sanitizeHubErrorMessage(
              data && data.error,
              `Failed to ${action || "update"} download job.`,
            );
            showToast(errMsg, "error", "Download Queue Error");
            return;
          }
          await loadHubQueue();
          if (action === "resume" || job.status === "completed") {
            loadHubWatchFolders();
            loadInstalledModels({ forceFit: true });
          }
        } catch (err) {
          const errMsg = _sanitizeHubErrorMessage(
            err,
            `Failed to ${action || "update"} download job.`,
          );
          showToast(errMsg, "error", "Download Queue Error");
        } finally {
          cardActionButtons.forEach((b) => {
            b.disabled = false;
          });
        }
      });
    });

    if (restoreFocusTarget && restoreFocusTarget.jobId === jobKey) {
      if (restoreFocusTarget.useChat && useChatBtn) {
        matchedFocusEl = useChatBtn;
      } else if (restoreFocusTarget.action) {
        matchedFocusEl =
          cardActionButtons.find((b) => b.dataset.action === restoreFocusTarget.action) || null;
      }
    }

    listEl.appendChild(card);
  });

  if (matchedFocusEl && typeof matchedFocusEl.focus === "function") {
    matchedFocusEl.focus();
  }
}

/**
 * Shared DisclosureOverlayController for non-modal drawers and popovers
 * (WCAG 2.2 SC 2.1.1, 2.4.3, 4.1.2).
 * Synchronizes inert + aria-hidden, multi-trigger aria-expanded/aria-controls,
 * initial focus movement, topmost Escape dismissal (yielding to active modals),
 * optional outside-click dismissal, and focus recovery across list re-renders.
 */
export const DisclosureOverlayController = (() => {
  const FOCUSABLE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button:not([disabled])",
    'input:not([disabled]):not([type="hidden"])',
    "select:not([disabled])",
    "textarea:not([disabled])",
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const registry = new Map(); // id -> entry
  const openStack = []; // [id, ...] (topmost at end)
  let globalListenersBound = false;

  function resolveEl(ref) {
    if (!ref) return null;
    if (typeof ref === "function") {
      try { return ref(); } catch { return null; }
    }
    if (typeof ref === "string") {
      if (typeof document === "undefined") return null;
      if (ref.startsWith("#") && !/[\s.[\]:>+~]/.test(ref.slice(1))) {
        return document.getElementById(ref.slice(1));
      }
      return document.querySelector(ref);
    }
    return ref;
  }

  function resolveTriggers(entry) {
    if (!entry || !Array.isArray(entry.triggers)) return [];
    const out = [];
    for (const ref of entry.triggers) {
      const el = resolveEl(ref);
      if (el && !out.includes(el)) out.push(el);
    }
    return out;
  }

  function isElementFocusable(el) {
    if (!el || !el.isConnected) return false;
    if (el.disabled) return false;
    if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
    if (el.closest && (el.closest(".hidden") || el.closest("[hidden]") || el.closest("[inert]"))) return false;
    if (el.getAttribute && el.getAttribute("aria-hidden") === "true") return false;
    if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      const cs = window.getComputedStyle(el);
      if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
    }
    return true;
  }

  function getFocusableIn(container) {
    if (!container || typeof container.querySelectorAll !== "function") return [];
    return Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR)).filter(isElementFocusable);
  }

  function resolveInertTargets(entry, panel) {
    if (!entry || !Array.isArray(entry.inertTargets) || entry.inertTargets.length === 0) {
      return [];
    }
    const out = [];
    for (const ref of entry.inertTargets) {
      const el = resolveEl(ref);
      if (!el || out.includes(el)) continue;
      if (panel && (el === panel || (typeof el.contains === "function" && el.contains(panel)))) {
        continue;
      }
      out.push(el);
    }
    return out;
  }

  function applyInertTargets(entry, panel, nextOpen) {
    if (!entry || !entry._inertedState) return;
    if (nextOpen) {
      const targets = resolveInertTargets(entry, panel);
      for (const el of targets) {
        if (entry._inertedState.has(el)) continue;
        const alreadyInert = Boolean(el.inert) || (typeof el.hasAttribute === "function" && el.hasAttribute("inert"));
        if (alreadyInert) continue;
        const prevAriaHidden = typeof el.getAttribute === "function" ? el.getAttribute("aria-hidden") : null;
        entry._inertedState.set(el, { prevAriaHidden });
        try { el.inert = true; } catch { /* ignore */ }
        if (typeof el.setAttribute === "function") {
          el.setAttribute("inert", "");
          el.setAttribute("aria-hidden", "true");
        }
      }
      return;
    }

    for (const [el, prev] of entry._inertedState.entries()) {
      if (!el) continue;
      try { el.inert = false; } catch { /* ignore */ }
      if (typeof el.removeAttribute === "function") {
        el.removeAttribute("inert");
        if (prev && prev.prevAriaHidden !== null) {
          el.setAttribute("aria-hidden", prev.prevAriaHidden);
        } else {
          el.removeAttribute("aria-hidden");
        }
      }
    }
    entry._inertedState.clear();
  }

  function hasHigherPriorityModal() {
    if (typeof document === "undefined") return false;
    const candidates = document.querySelectorAll(
      '.modal-backdrop, [role="dialog"][aria-modal="true"], #chat-interactive-dock, #hugur-mcp-app-drawer, #desktop-context-menu'
    );
    for (const el of candidates) {
      if (!el || !el.isConnected) continue;
      if (
        el.id === "security-verification-drawer" ||
        el.id === "branches-drawer" ||
        el.id === "documents-drawer" ||
        el.id === "prompts-drawer" ||
        (el.id === "artifact-preview-drawer" && !el.classList.contains("fullscreen")) ||
        el.id === "projects-workspaces-drawer"
      ) {
        continue;
      }
      if (el.classList.contains("hidden") || el.hasAttribute("hidden")) continue;
      if (el.style && el.style.display === "none") continue;
      if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) continue;
      }
      return true;
    }
    return false;
  }

  function applyPanelState(entry, nextOpen, opts = {}) {
    const panel = resolveEl(entry.panel);
    if (!panel) return null;
    const hiddenClass = entry.hiddenClass || "hidden";
    panel.classList.toggle(hiddenClass, !nextOpen);
    if (entry.useHiddenAttr) {
      if (nextOpen) {
        panel.removeAttribute("hidden");
      } else {
        panel.setAttribute("hidden", "");
      }
    }
    panel.setAttribute("aria-hidden", nextOpen ? "false" : "true");
    try { panel.inert = !nextOpen; } catch { /* ignore */ }
    if (nextOpen) {
      panel.removeAttribute("inert");
    } else {
      panel.setAttribute("inert", "");
    }
    applyInertTargets(entry, panel, nextOpen && opts.inertBackground !== false);

    const triggers = resolveTriggers(entry);
    for (const trig of triggers) {
      trig.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      if (panel.id && !trig.getAttribute("aria-controls")) {
        trig.setAttribute("aria-controls", panel.id);
      }
      if (entry.activeClassOnTrigger) {
        trig.classList.toggle(entry.activeClassOnTrigger, nextOpen);
      }
    }
    return panel;
  }

  function isPanelOpen(entry) {
    const panel = resolveEl(entry.panel);
    if (!panel) return false;
    const hiddenClass = entry.hiddenClass || "hidden";
    if (panel.classList.contains(hiddenClass)) return false;
    if (entry.useHiddenAttr && panel.hasAttribute("hidden")) return false;
    return true;
  }

  function focusPanel(entry, panel, opts) {
    if (!panel) return;
    let target = null;
    if (typeof entry.initialFocus === "function") {
      try { target = entry.initialFocus(panel, opts); } catch { target = null; }
    } else if (typeof entry.initialFocus === "string") {
      target = panel.querySelector(entry.initialFocus) || resolveEl(entry.initialFocus);
    } else if (entry.initialFocus) {
      target = entry.initialFocus;
    }
    if (!target || !isElementFocusable(target)) {
      const focusables = getFocusableIn(panel);
      target = focusables.length > 0 ? focusables[0] : null;
    }
    if (!target) {
      if (!panel.hasAttribute("tabindex")) {
        panel.setAttribute("tabindex", "-1");
      }
      target = panel;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch { /* ignore */ }
    }
  }

  function restoreTriggerFocus(entry) {
    const candidates = [
      entry.lastTrigger,
      resolveEl(entry.restoreFocusFallback),
      ...resolveTriggers(entry),
    ];
    for (const cand of candidates) {
      if (cand && isElementFocusable(cand) && typeof cand.focus === "function") {
        try {
          cand.focus();
          return cand;
        } catch { /* ignore */ }
      }
    }
    return null;
  }

  function removeFromStack(id) {
    const idx = openStack.indexOf(id);
    if (idx !== -1) openStack.splice(idx, 1);
  }

  function pushToStack(id) {
    removeFromStack(id);
    openStack.push(id);
  }

  function bindGlobalListeners() {
    if (globalListenersBound || typeof document === "undefined") return;
    globalListenersBound = true;

    document.addEventListener("keydown", (e) => {
      if ((e.key !== "Escape" && e.key !== "Tab") || e.defaultPrevented) return;
      if (hasHigherPriorityModal()) return;
      // Prune any overlays closed externally
      for (let i = openStack.length - 1; i >= 0; i--) {
        const entry = registry.get(openStack[i]);
        if (!entry || !isPanelOpen(entry)) {
          openStack.splice(i, 1);
        }
      }
      if (e.key === "Escape") {
        for (let i = openStack.length - 1; i >= 0; i--) {
          const id = openStack[i];
          const entry = registry.get(id);
          if (entry && entry.closeOnEscape !== false && isPanelOpen(entry)) {
            e.preventDefault();
            e.stopPropagation();
            if (typeof e.stopImmediatePropagation === "function") {
              e.stopImmediatePropagation();
            }
            close(id, { restoreFocus: true, reason: "escape" });
            return;
          }
        }
        return;
      }

      if (e.key === "Tab") {
        const active = typeof document !== "undefined" ? document.activeElement : null;
        for (let i = openStack.length - 1; i >= 0; i--) {
          const entry = registry.get(openStack[i]);
          if (!entry || !isPanelOpen(entry)) continue;
          const panel = resolveEl(entry.panel);
          if (!panel) continue;
          if (!entry.trapFocus) {
            if (active && typeof panel.contains === "function" && panel.contains(active)) {
              return;
            }
            continue;
          }
          const focusables = getFocusableIn(panel);
          if (focusables.length === 0) {
            e.preventDefault();
            if (!panel.hasAttribute("tabindex")) {
              panel.setAttribute("tabindex", "-1");
            }
            if (typeof panel.focus === "function") {
              try { panel.focus(); } catch { /* ignore */ }
            }
            return;
          }
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (!panel.contains(active)) {
            e.preventDefault();
            const target = e.shiftKey ? last : first;
            if (target && typeof target.focus === "function") {
              try { target.focus(); } catch { /* ignore */ }
            }
            return;
          }
          if (e.shiftKey) {
            if (active === first || active === panel) {
              e.preventDefault();
              if (typeof last.focus === "function") {
                try { last.focus(); } catch { /* ignore */ }
              }
            }
          } else if (active === last) {
            e.preventDefault();
            if (typeof first.focus === "function") {
              try { first.focus(); } catch { /* ignore */ }
            }
          }
          return;
        }
      }
    });

    document.addEventListener("click", (e) => {
      if (hasHigherPriorityModal()) return;
      const target = e.target;
      for (const id of Array.from(openStack)) {
        const entry = registry.get(id);
        if (!entry || !entry.closeOnOutsideClick) continue;
        if (!isPanelOpen(entry)) {
          removeFromStack(id);
          continue;
        }
        const panel = resolveEl(entry.panel);
        const triggers = resolveTriggers(entry);
        const container = resolveEl(entry.outsideClickContainer);
        if (panel && panel.contains(target)) continue;
        if (container && container.contains(target)) continue;
        if (triggers.some((t) => t === target || (t.contains && t.contains(target)))) continue;
        close(id, { restoreFocus: false, reason: "outside-click" });
      }
    });
  }

  function register(id, config = {}) {
    if (!id) return null;
    bindGlobalListeners();
    const existing = registry.get(id);
    if (existing && existing._inertedState && existing._inertedState.size > 0) {
      applyInertTargets(existing, resolveEl(existing.panel), false);
    }
    const entry = {
      id,
      panel: config.panel || `#${id}`,
      triggers: Array.isArray(config.triggers) ? config.triggers : [],
      hiddenClass: config.hiddenClass || "hidden",
      useHiddenAttr: Boolean(config.useHiddenAttr),
      activeClassOnTrigger: config.activeClassOnTrigger || "",
      initialFocus: config.initialFocus || null,
      restoreFocusFallback: config.restoreFocusFallback || null,
      closeOnOutsideClick: Boolean(config.closeOnOutsideClick),
      outsideClickContainer: config.outsideClickContainer || null,
      closeOnEscape: config.closeOnEscape !== false,
      trapFocus: Boolean(config.trapFocus),
      inertTargets: Array.isArray(config.inertTargets) ? config.inertTargets : [],
      onOpen: typeof config.onOpen === "function" ? config.onOpen : null,
      onClose: typeof config.onClose === "function" ? config.onClose : null,
      lastTrigger: null,
      _inertedState: new Map(),
    };
    registry.set(id, entry);
    // Synchronize initial DOM state without moving focus
    const currentlyOpen = isPanelOpen(entry);
    applyPanelState(entry, currentlyOpen, { inertBackground: false });
    if (currentlyOpen) {
      pushToStack(id);
    }
    return entry;
  }

  function has(id) {
    return registry.has(id);
  }

  function open(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    const panel = resolveEl(entry.panel);
    if (!panel) return false;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    const explicitTrigger = resolveEl(opts.trigger);
    if (explicitTrigger) {
      entry.lastTrigger = explicitTrigger;
    } else if (active && active !== document.body && !panel.contains(active)) {
      entry.lastTrigger = active;
    } else {
      const triggers = resolveTriggers(entry);
      if (triggers.length > 0) entry.lastTrigger = triggers[0];
    }

    applyPanelState(entry, true, opts);
    pushToStack(id);
    if (entry.onOpen) {
      try { entry.onOpen(panel, opts); } catch { /* ignore */ }
    }
    if (opts.focus !== false) {
      focusPanel(entry, panel, opts);
    }
    return true;
  }

  function close(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    const wasOpen = isPanelOpen(entry);
    const panel = applyPanelState(entry, false);
    removeFromStack(id);
    if (entry.onClose) {
      try { entry.onClose(panel, opts); } catch { /* ignore */ }
    }
    const shouldRestore = opts.restoreFocus !== false;
    if (wasOpen && shouldRestore) {
      restoreTriggerFocus(entry);
    }
    return wasOpen;
  }

  function toggle(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    if (isPanelOpen(entry)) {
      return close(id, opts);
    }
    return open(id, opts);
  }

  function isOpen(id) {
    const entry = registry.get(id);
    return entry ? isPanelOpen(entry) : false;
  }

  function hasOpenOverlay() {
    for (let i = openStack.length - 1; i >= 0; i--) {
      const entry = registry.get(openStack[i]);
      if (entry && isPanelOpen(entry)) return true;
    }
    return false;
  }

  function getOpenStack() {
    return openStack.filter((id) => {
      const entry = registry.get(id);
      return Boolean(entry && isPanelOpen(entry));
    });
  }

  function closeTopmost(opts = {}) {
    const active = getOpenStack();
    if (active.length === 0) return false;
    return close(active[active.length - 1], opts);
  }

  function recoverFocus(opts = {}) {
    if (typeof document === "undefined") return null;
    const active = document.activeElement;
    const needsRecovery = Boolean(opts.force) ||
      !active ||
      active === document.body ||
      active === document.documentElement ||
      !isElementFocusable(active);
    if (!needsRecovery) return active;

    const preferred = resolveEl(opts.preferred);
    if (preferred && isElementFocusable(preferred) && typeof preferred.focus === "function") {
      try {
        preferred.focus();
        return preferred;
      } catch { /* ignore */ }
    }

    const container = resolveEl(opts.container);
    if (container && opts.itemSelector && typeof container.querySelectorAll === "function") {
      const items = Array.from(container.querySelectorAll(opts.itemSelector)).filter(isElementFocusable);
      if (items.length > 0) {
        const rawIdx = typeof opts.previousIndex === "number" && opts.previousIndex >= 0 ? opts.previousIndex : 0;
        const target = items[Math.min(rawIdx, items.length - 1)];
        if (target && typeof target.focus === "function") {
          try {
            target.focus();
            return target;
          } catch { /* ignore */ }
        }
      }
    }

    const fallbacks = Array.isArray(opts.fallbacks) ? opts.fallbacks : [];
    for (const fb of fallbacks) {
      const el = resolveEl(fb);
      if (el && isElementFocusable(el) && typeof el.focus === "function") {
        try {
          el.focus();
          return el;
        } catch { /* ignore */ }
      }
    }
    return null;
  }

  const api = {
    register,
    has,
    open,
    close,
    toggle,
    isOpen,
    hasOpenOverlay,
    getOpenStack,
    closeTopmost,
    recoverFocus,
  };

  return api;
})();


export function setupModalAccessibilityController() {
  if (_modalA11yInitialized) return _modalA11yController;
  _modalA11yInitialized = true;

  const FOCUSABLE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button:not([disabled])",
    'input:not([disabled]):not([type="hidden"])',
    "select:not([disabled])",
    "textarea:not([disabled])",
    "iframe",
    "object",
    "embed",
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const MANAGED_DIALOG_SELECTOR = '.modal-backdrop, [role="dialog"][aria-modal="true"]:not(#artifact-preview-drawer):not(#projects-workspaces-drawer), #chat-interactive-dock, #cowork-handoff-modal';
  const DESTRUCTIVE_SELECTOR = ".btn-danger, .btn-danger-solid";
  const DESTRUCTIVE_MODAL_IDS = new Set([
    "model-delete-confirm-modal",
    "api-key-remove-modal",
  ]);
  const SKIP_INERT_TAGS = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT"]);
  const INERT_EXEMPT_ATTR =
    (typeof window !== "undefined" &&
      window.HugurA11y &&
      typeof window.HugurA11y.INERT_EXEMPT_ATTR === "string" &&
      window.HugurA11y.INERT_EXEMPT_ATTR) ||
    "data-a11y-inert-exempt";
  const INERT_EXEMPT_SELECTOR = `[${INERT_EXEMPT_ATTR}="true"]`;

  const openStack = []; // [{ modal, previousFocus }]
  const focusHistory = [];
  const inertedElements = new Set();

  function isInertExempt(el) {
    if (!el) return false;
    if (typeof el.getAttribute === "function" && el.getAttribute(INERT_EXEMPT_ATTR) === "true") {
      return true;
    }
    if (typeof el.matches === "function" && el.matches(INERT_EXEMPT_SELECTOR)) {
      return true;
    }
    if (typeof el.querySelector === "function" && el.querySelector(INERT_EXEMPT_SELECTOR)) {
      return true;
    }
    return false;
  }

  function recordFocus(el) {
    if (!el || el === document || el === window) return;
    if (focusHistory[focusHistory.length - 1] !== el) {
      focusHistory.push(el);
      if (focusHistory.length > 20) focusHistory.shift();
    }
  }

  function clearInert(el) {
    if (!el) return;
    try { el.inert = false; } catch { /* ignore */ }
    el.removeAttribute("inert");
  }

  function applyInert(el) {
    if (!el) return;
    try { el.inert = true; } catch { /* ignore */ }
    el.setAttribute("inert", "");
  }

  function syncInertState() {
    const desiredInert = new Set();

    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal)) {
        const toastContainer = document.getElementById("toast-container");
        const livePolite = document.getElementById("hugur-a11y-live-polite");
        const liveAssertive = document.getElementById("hugur-a11y-live-assertive");
        const ancestors = new Set();

        let cur = topModal;
        while (cur && cur !== document.body && cur !== document.documentElement) {
          ancestors.add(cur);
          cur = cur.parentElement;
        }

        for (const node of ancestors) {
          const parent = node.parentElement;
          if (!parent) continue;
          for (const sibling of parent.children) {
            if (ancestors.has(sibling)) continue;
            if (SKIP_INERT_TAGS.has(sibling.tagName)) continue;
            if (isInertExempt(sibling)) continue;
            if (toastContainer && (sibling === toastContainer || sibling.contains(toastContainer))) continue;
            if (livePolite && (sibling === livePolite || sibling.contains(livePolite))) continue;
            if (liveAssertive && (sibling === liveAssertive || sibling.contains(liveAssertive))) continue;
            desiredInert.add(sibling);
          }
        }
      }
    }

    for (const el of Array.from(inertedElements)) {
      if (!desiredInert.has(el)) {
        clearInert(el);
        inertedElements.delete(el);
      }
    }

    for (const el of desiredInert) {
      if (!inertedElements.has(el) && !el.inert && !el.hasAttribute("inert")) {
        applyInert(el);
        inertedElements.add(el);
      }
    }
  }

  function isDestructiveControl(el) {
    return Boolean(el && typeof el.matches === "function" && el.matches(DESTRUCTIVE_SELECTOR));
  }

  function isDestructiveModal(modal) {
    if (!modal) return false;
    if (DESTRUCTIVE_MODAL_IDS.has(modal.id)) return true;
    if (modal.getAttribute("role") === "alertdialog") return true;
    const focusables = getFocusableElements(modal);
    return focusables.some((el) => isDestructiveControl(el));
  }

  document.addEventListener("focusin", (e) => {
    const target = e.target;
    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal) && target && !topModal.contains(target)) {
        const toastContainer = document.getElementById("toast-container");
        if (!toastContainer || !toastContainer.contains(target)) {
          focusIntoModal(topModal);
          return;
        }
      }
    }
    recordFocus(target);
  }, true);

  function isModalVisible(modal) {
    if (!modal || !modal.isConnected) return false;
    if (modal.classList.contains("hidden")) return false;
    if (modal.style && modal.style.display === "none") return false;
    return true;
  }

  function getFocusableElements(container) {
    if (!container) return [];
    const nodes = Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR));
    const visible = nodes.filter((el) => {
      if (!el || !el.isConnected) return false;
      if (el.getAttribute("tabindex") === "-1" || el.tabIndex < 0) return false;
      if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
      if (el.closest(".hidden") || el.closest("[hidden]")) return false;
      if (el.closest("[inert]")) return false;
      if (el.getAttribute("aria-hidden") === "true") return false;
      if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
      if (typeof window.getComputedStyle === "function") {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
        if (el.offsetParent === null && (!cs || cs.position !== "fixed")) return false;
      }
      return true;
    });

    const checkedRadios = new Map();
    for (const el of visible) {
      if (el.tagName === "INPUT" && el.type === "radio" && el.name && el.checked) {
        checkedRadios.set(el.name, el);
      }
    }

    return visible.filter((el) => {
      if (el.tagName === "INPUT" && el.type === "radio" && el.name) {
        const checked = checkedRadios.get(el.name);
        if (checked && checked !== el) return false;
      }
      return true;
    });
  }

  function findPreviousFocusFor(modal) {
    const active = document.activeElement;
    if (active && active !== document.body && !modal.contains(active)) {
      return active;
    }
    for (let i = focusHistory.length - 1; i >= 0; i--) {
      const candidate = focusHistory[i];
      if (candidate && candidate.isConnected && !modal.contains(candidate)) {
        return candidate;
      }
    }
    return active && !modal.contains(active) ? active : null;
  }

  function focusIntoModal(modal) {
    if (!modal) return;
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const focusables = getFocusableElements(modal);
    let target;
    if (isDestructiveModal(modal)) {
      target =
        focusables.find(
          (el) =>
            !isDestructiveControl(el) &&
            (/cancel/i.test(el.id || "") || el.classList.contains("btn-secondary"))
        ) ||
        focusables.find((el) => !isDestructiveControl(el)) ||
        modal;
    } else {
      target = focusables.length > 0 ? focusables[0] : modal;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch { /* ignore */ }
    }
  }

  function restoreFocus(previousFocus) {
    if (openStack.length > 0) {
      const top = openStack[openStack.length - 1].modal;
      if (top && isModalVisible(top)) {
        if (
          previousFocus &&
          top.contains(previousFocus) &&
          previousFocus.isConnected &&
          !previousFocus.disabled &&
          typeof previousFocus.focus === "function"
        ) {
          try {
            previousFocus.focus();
            if (document.activeElement === previousFocus) return;
          } catch { /* ignore */ }
        }
        if (!top.contains(document.activeElement)) {
          focusIntoModal(top);
        }
        return;
      }
    }
    if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
      try {
        previousFocus.focus();
        return;
      } catch { /* ignore */ }
    }
    if (document.body && typeof document.body.focus === "function") {
      try { document.body.focus(); } catch { /* ignore */ }
    }
  }

  function onModalOpened(modal) {
    if (typeof ensureContainerAccessibilityEnhanced === "function") {
      ensureContainerAccessibilityEnhanced(modal);
    }
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const existingIdx = openStack.findIndex((entry) => entry.modal === modal);
    if (existingIdx !== -1) {
      syncInertState();
      return;
    }

    const previousFocus = findPreviousFocusFor(modal);
    openStack.push({ modal, previousFocus });
    syncInertState();

    if (
      !modal.contains(document.activeElement) ||
      (isDestructiveModal(modal) && isDestructiveControl(document.activeElement))
    ) {
      focusIntoModal(modal);
    }
  }

  function onModalClosed(modal, options = {}) {
    if (modal.classList.contains("hidden") && modal.style && modal.style.display) {
      modal.style.display = "";
    }
    const idx = openStack.findIndex((entry) => entry.modal === modal);
    if (idx === -1) {
      syncInertState();
      return null;
    }
    const [entry] = openStack.splice(idx, 1);
    syncInertState();
    if (!options.skipRestoreFocus) {
      restoreFocus(entry.previousFocus);
    }
    return entry.previousFocus || null;
  }

  function closeModalSync(modal, options = {}) {
    if (!modal) return null;
    return onModalClosed(modal, options);
  }

  _modalA11yController = {
    closeModalSync,
    restoreFocus,
    hasOpenModal: () =>
      openStack.length > 0 ||
      Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR)).some(isModalVisible),
  };

  function syncOpenModals() {
    const allModals = Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR));
    // Remove closed modals first
    let lastClosed = null;
    for (let i = openStack.length - 1; i >= 0; i--) {
      if (!isModalVisible(openStack[i].modal)) {
        const [entry] = openStack.splice(i, 1);
        lastClosed = entry;
      }
    }
    // Add newly visible modals
    for (const modal of allModals) {
      if (isModalVisible(modal) && !openStack.some((e) => e.modal === modal)) {
        onModalOpened(modal);
      }
    }
    syncInertState();
    if (lastClosed) {
      restoreFocus(lastClosed.previousFocus);
    }
  }

  const CONFIRMATION_MODAL_IDS = new Set([
    "online-consent-modal",
    "pai-dialog-modal",
    "model-delete-confirm-modal",
    "api-key-remove-modal",
    "settings-reset-confirm-modal",
  ]);

  function closeModalById(modal) {
    if (!modal) return;
    switch (modal.id) {
      case "preflight-modal":
        if (typeof dismissPreflightModal === "function") {
          dismissPreflightModal();
          return;
        }
        break;
      case "model-delete-confirm-modal":
        if (typeof closeDeleteModelModal === "function") {
          closeDeleteModelModal();
        }
        return;
      case "settings-reset-confirm-modal":
        if (typeof uiActionHandlers._closeSettingsResetModal === "function") {
          uiActionHandlers._closeSettingsResetModal();
        }
        return;
      case "model-install-modal": {
        const btn = document.getElementById("btn-close-install-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "writing-style-modal": {
        const btn = document.getElementById("btn-close-style-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "cowork-handoff-modal":
        if (typeof uiActionHandlers.closeCoworkHandoffModal === "function") {
          uiActionHandlers.closeCoworkHandoffModal();
          return;
        }
        break;
      case "api-key-modal":
        if (typeof closeApiKeyModal === "function") {
          closeApiKeyModal();
          return;
        }
        break;
      case "api-key-remove-modal":
        if (typeof closeRemoveKeyModal === "function") {
          closeRemoveKeyModal();
        }
        return;
      case "online-consent-modal": {
        const btn = document.getElementById("btn-close-online-consent-modal");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("btn-cancel-online-consent-modal");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "update-modal": {
        const btn = document.getElementById("btn-close-update-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "pai-dialog-modal": {
        const btn = document.getElementById("pai-dialog-close");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("pai-dialog-cancel");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "memory-optimizer-modal":
        if (typeof closeMemoryOptimizerModal === "function") {
          closeMemoryOptimizerModal();
          return;
        }
        break;
      case "chat-interactive-dock":
        if (typeof hideChatInteractiveDock === "function") {
          hideChatInteractiveDock();
          return;
        }
        break;
      case "mcp-secret-modal":
        if (typeof closeMcpSecretModal === "function") {
          closeMcpSecretModal();
          return;
        }
        break;
      case "skill-distill-modal": {
        const btn = document.getElementById("btn-close-skill-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "attachment-preview-modal":
        if (typeof closeAttachmentPreviewModal === "function") {
          closeAttachmentPreviewModal();
          return;
        }
        break;
      case "command-palette-modal":
        if (typeof closeCommandPalette === "function") {
          closeCommandPalette();
          return;
        }
        break;
      case "shortcuts-help-modal":
        if (typeof closeShortcutsHelpModal === "function") {
          closeShortcutsHelpModal();
          return;
        }
        break;
      case "chat-import-modal":
        if (typeof closeChatImportModal === "function") {
          closeChatImportModal();
          return;
        }
        break;
      case "hub-import-drawer":
        if (typeof uiActionHandlers.closeHubImportDrawer === "function") {
          uiActionHandlers.closeHubImportDrawer();
          return;
        }
        break;
      case "model-load-settings-drawer":
        if (typeof closeModelLoadSettingsDrawer === "function") {
          closeModelLoadSettingsDrawer();
          return;
        }
        break;
      case "prompt-variables-modal":
        if (typeof closePromptVariablesModal === "function") {
          closePromptVariablesModal({ cancelled: true });
          return;
        }
        break;
      case "hugur-mcp-app-drawer":
        if (window.HugurMcpAppHost && typeof window.HugurMcpAppHost.closePane === "function") {
          window.HugurMcpAppHost.closePane();
          return;
        }
        break;
      default:
        break;
    }

    if (CONFIRMATION_MODAL_IDS.has(modal.id)) {
      return;
    }

    const fallbackClose = modal.querySelector(".btn-close-modal");
    if (fallbackClose) {
      fallbackClose.click();
    }
    if (isModalVisible(modal)) {
      modal.classList.add("hidden");
      modal.style.display = "none";
    }
  }

  const modals = Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR));
  const observer = new MutationObserver((mutations) => {
    const seen = new Set();
    for (const m of mutations) {
      if (m.target && !seen.has(m.target)) {
        seen.add(m.target);
        if (isModalVisible(m.target)) {
          onModalOpened(m.target);
        } else {
          onModalClosed(m.target);
        }
      }
    }
  });

  for (const modal of modals) {
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    observer.observe(modal, { attributes: true, attributeFilter: ["class", "style"] });
    if (isModalVisible(modal)) {
      onModalOpened(modal);
    }
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" && e.key !== "Tab") return;

    syncOpenModals();
    if (openStack.length === 0) return;

    const topEntry = openStack[openStack.length - 1];
    const topModal = topEntry && topEntry.modal;
    if (!topModal || !isModalVisible(topModal)) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeModalById(topModal);
      syncOpenModals();
      if (
        isModalVisible(topModal) &&
        (!topModal.contains(document.activeElement) ||
          (document.activeElement && document.activeElement.disabled))
      ) {
        focusIntoModal(topModal);
      }
      return;
    }

    if (e.key === "Tab") {
      const focusables = getFocusableElements(topModal);
      if (focusables.length === 0) {
        e.preventDefault();
        focusIntoModal(topModal);
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (!topModal.contains(active)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }

      if (e.shiftKey) {
        if (active === first || active === topModal) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }, true);

  function getTopModal() {
    syncOpenModals();
    if (openStack.length === 0) return null;
    const topModal = openStack[openStack.length - 1].modal;
    return topModal && isModalVisible(topModal) ? topModal : null;
  }

  function hasOpenModal() {
    return getTopModal() !== null;
  }

  function closeModal(modal, options = {}) {
    if (!modal) return { closed: false, previousFocus: null };
    const skipRestoreFocus = Boolean(
      options && typeof options === "object" && !(options instanceof Event) && options.skipRestoreFocus
    );

    let idx = openStack.findIndex((entry) => entry.modal === modal);
    let wasOpen = idx !== -1;
    let previousFocus = null;

    if (!wasOpen && isModalVisible(modal)) {
      wasOpen = true;
      previousFocus = findPreviousFocusFor(modal);
    }

    modal.classList.add("hidden");
    if (modal.style && modal.style.display) {
      modal.style.display = "";
    }

    idx = openStack.findIndex((entry) => entry.modal === modal);
    if (idx !== -1) {
      const [entry] = openStack.splice(idx, 1);
      previousFocus = entry.previousFocus || previousFocus;
    }

    if (wasOpen) {
      syncInertState();
      if (!skipRestoreFocus) {
        restoreFocus(previousFocus);
      }
    }

    return { closed: wasOpen, previousFocus };
  }

  _modalA11yController = {
    hasOpenModal,
    getTopModal,
    closeModal,
    closeModalSync,
    restoreFocus,
  };
  return _modalA11yController;
}

export function shouldBlockGlobalShortcutForModal(e) {
  const topModal = _modalA11yController
    ? _modalA11yController.getTopModal()
    : Array.from(document.querySelectorAll('.modal-backdrop, [role="dialog"][aria-modal="true"], #chat-interactive-dock'))
        .filter(isElementVisibleOverlay)
        .pop() || null;
  if (!topModal) return false;

  const modKey = Boolean(e && (e.ctrlKey || e.metaKey));
  const key = String((e && e.key) || "");

  // Allow Ctrl+K / Cmd+K to close Command Palette when it is topmost
  if (
    topModal.id === "command-palette-modal" &&
    modKey &&
    !e.shiftKey &&
    !e.altKey &&
    (key === "k" || key === "K")
  ) {
    return false;
  }

  // Allow Ctrl+/ / Cmd+/ to close Keyboard Shortcuts Help modal when it is topmost
  if (
    topModal.id === "shortcuts-help-modal" &&
    modKey &&
    !e.shiftKey &&
    !e.altKey &&
    (key === "/" || (e && e.code === "Slash"))
  ) {
    return false;
  }

  return true;
}

// Cross-module state setters
export function __set__modalA11yController(next) {
  _modalA11yController = next;
  return _modalA11yController;
}
export function __set__modalA11yInitialized(next) {
  _modalA11yInitialized = next;
  return _modalA11yInitialized;
}
