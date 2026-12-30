// HUGUR Studio ES Module: rag/documents_drawer.js
import { setPromptsDrawerOpen } from "../chat/compare.js";
import { toggleBranchesDrawer } from "../chat/dag_branches.js";
import {
  DEFAULT_RAG_EMBEDDING_MODEL_META,
  __set_activeRagCollectionIds,
  activeRagCollectionIds,
  loadPersistedRagState,
  parseAndAddAttachment,
  renderChatAttachmentsTray,
  saveActiveRagCollections,
} from "../chat/followups.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import {
  closeChatToolsMenu,
  isSameModelTag,
  latestRecommendedModels,
  openModelInstallModal,
} from "../models/hardware_fit.js";
import { DisclosureOverlayController } from "../models/model_hub.js";
import { closePresetEditorDrawer, initAssistantPresets } from "../presets/presets_controller.js";
import { showPaiConfirm } from "../security/trust_drawer.js";
import { escapeHtml } from "../settings/updater_controller.js";
import { API_BASE } from "../state/store.js";
import { RightDrawerCoordinator, hasOpenModalForDrawerEscape } from "../ui/drawers.js";
export let ragCollections = [];
export let ragCollectionsError = "";
export let ragCollectionsLoadedOnce = false;
export let ragCollectionsLoading = false;
export let ragEmbeddingStatus = {
  available: false,
  model: "",
  mode: "fts5_bm25",
  recommended_model: "nomic-embed-text",
};
export let ragPendingUploadSeq = 0;
export let ragPendingUploads = [];
export let ragTargetUploadCollectionId = "";


// ==========================================================================
// Local SQLite RAG: Documents & Collections Drawer Controller
// ==========================================================================
let ragDropzoneTargetId = "";
let ragEditingCollectionId = "";
let ragRenameDraft = "";
let ragRenameError = "";
let ragRenameSubmitting = false;

export function validateRagCollectionName(rawName, options = {}) {
  const excludeId = options && options.excludeId ? String(options.excludeId) : "";
  const normalized = String(rawName || "").trim().replace(/\s+/g, " ");
  if (!normalized) {
    return { ok: false, name: "", error: "Collection name cannot be empty." };
  }
  if (normalized.length > 80) {
    return { ok: false, name: normalized, error: "Collection name must be 80 characters or fewer." };
  }
  const cols = Array.isArray(ragCollections) ? ragCollections : [];
  const lower = normalized.toLowerCase();
  const duplicate = cols.find(
    (c) => c && c.id !== excludeId && String(c.name || "").trim().toLowerCase() === lower
  );
  if (duplicate) {
    return {
      ok: false,
      name: normalized,
      error: `A collection named "${duplicate.name}" already exists.`,
    };
  }
  return { ok: true, name: normalized, error: "" };
}

export function resolveRagDropzoneTarget() {
  const cols = Array.isArray(ragCollections) ? ragCollections : [];
  if (cols.length === 0) {
    ragDropzoneTargetId = "";
    return null;
  }
  if (ragDropzoneTargetId) {
    const explicit = cols.find((c) => c && c.id === ragDropzoneTargetId);
    if (explicit) return explicit;
    ragDropzoneTargetId = "";
  }
  const activeIds = Array.isArray(activeRagCollectionIds) ? activeRagCollectionIds : [];
  const activeFirst = cols.find((c) => c && activeIds.includes(c.id));
  return activeFirst || null;
}

export function setDocumentsDrawerOpen(isOpen, options = {}) {
  const drawer = document.getElementById("documents-drawer");
  const btn = document.getElementById("btn-toggle-documents-drawer");
  if (!drawer) return;
  const open = !!isOpen;
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("documents-drawer");
  if (open) {
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
      RightDrawerCoordinator.beforeOpen("documents");
    } else if (typeof toggleBranchesDrawer === "function") {
      toggleBranchesDrawer(false, { restoreFocus: false });
    }
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
      window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
    }
    if (typeof setPromptsDrawerOpen === "function") {
      setPromptsDrawerOpen(false, { restoreFocus: false });
    }
    if (managedByDisclosure) {
      DisclosureOverlayController.open("documents-drawer", {
        trigger: options.trigger || btn,
        focus: options.focus !== false,
      });
    } else {
      drawer.classList.remove("collapsed");
      drawer.removeAttribute("inert");
      drawer.inert = false;
      drawer.setAttribute("aria-hidden", "false");
      if (btn) btn.setAttribute("aria-expanded", "true");
    }
    if (typeof closePresetEditorDrawer === "function") {
      closePresetEditorDrawer({ restoreFocus: false });
    }
    fetchRagCollections();
  } else {
    const hadFocusInside = drawer.contains(document.activeElement);
    const shouldRestore = options.restoreFocus !== false && (Boolean(options.restoreFocus) || hadFocusInside);
    if (managedByDisclosure) {
      DisclosureOverlayController.close("documents-drawer", {
        restoreFocus: shouldRestore,
        _fromDocumentsClose: true,
      });
    } else {
      drawer.classList.add("collapsed");
      drawer.setAttribute("inert", "");
      drawer.inert = true;
      drawer.setAttribute("aria-hidden", "true");
      if (btn) btn.setAttribute("aria-expanded", "false");
      if (shouldRestore && btn) {
        btn.focus();
      }
    }
  }
}

export async function fetchRagCollections() {
  ragCollectionsLoading = true;
  ragCollectionsError = "";
  if (!ragCollectionsLoadedOnce) {
    renderRagCollectionsList();
  }
  try {
    const res = await fetch(`${API_BASE}/api/rag/collections`);
    if (!res.ok) {
      ragCollectionsError = `Could not load collections (HTTP ${res.status}).`;
      ragCollectionsLoading = false;
      renderRagCollectionsList();
      return;
    }
    const data = await res.json();
    if (!data || !data.success) {
      ragCollectionsError = (data && data.error) || "Could not load document collections.";
      ragCollectionsLoading = false;
      renderRagCollectionsList();
      return;
    }
    ragCollections = Array.isArray(data.collections) ? data.collections : [];
    ragCollectionsLoadedOnce = true;
    ragCollectionsError = "";
    if (data.embedding_status && typeof data.embedding_status === "object") {
      ragEmbeddingStatus = data.embedding_status;
    }
    const validIds = new Set(ragCollections.map(c => c.id));
    const pruned = activeRagCollectionIds.filter(id => validIds.has(id));
    if (pruned.length !== activeRagCollectionIds.length) {
      (typeof __set_activeRagCollectionIds === "function" ? __set_activeRagCollectionIds(pruned) : (globalThis.activeRagCollectionIds = (pruned)));
      saveActiveRagCollections();
    }
    if (ragDropzoneTargetId && !validIds.has(ragDropzoneTargetId)) {
      ragDropzoneTargetId = "";
    }
    if (ragEditingCollectionId && !validIds.has(ragEditingCollectionId)) {
      ragEditingCollectionId = "";
      ragRenameDraft = "";
      ragRenameError = "";
      ragRenameSubmitting = false;
    }
    ragCollectionsLoading = false;
    renderRagEmbeddingNotice();
    renderRagCollectionsList();
    renderChatAttachmentsTray();
  } catch (err) {
    ragCollectionsError = err && err.message
      ? `Could not reach local bridge: ${err.message}`
      : "Could not load document collections.";
    ragCollectionsLoading = false;
    renderRagCollectionsList();
  }
}

export function renderRagEmbeddingNotice() {
  const noticeEl = document.getElementById("rag-embedding-notice");
  const textEl = document.getElementById("rag-embedding-notice-text");
  const actionBtn = document.getElementById("btn-rag-install-embed");
  const footerEl = document.getElementById("rag-footer-status");
  if (!noticeEl) return;
  if (ragEmbeddingStatus && ragEmbeddingStatus.available && ragEmbeddingStatus.model) {
    noticeEl.classList.add("hidden");
    if (footerEl) {
      footerEl.textContent = `Local Docs · ${ragEmbeddingStatus.model}`;
    }
  } else {
    noticeEl.classList.remove("hidden");
    const rec = (ragEmbeddingStatus && ragEmbeddingStatus.recommended_model) || "nomic-embed-text";
    if (textEl) {
      textEl.textContent = "";
      textEl.appendChild(document.createTextNode("Keyword search active. Install "));
      const codeEl = document.createElement("code");
      codeEl.className = "rag-notice-code";
      codeEl.textContent = rec;
      textEl.appendChild(codeEl);
      textEl.appendChild(document.createTextNode(" for semantic search."));
    }
    if (actionBtn) {
      actionBtn.textContent = `Install ${rec}`;
    }
    if (footerEl) {
      footerEl.textContent = "Local Docs · Keyword Search";
    }
  }
}

export function renderRagCollectionsList() {
  const listEl = document.getElementById("rag-collections-list");
  const dropzoneEl = document.getElementById("rag-dropzone");
  const targetHint = document.getElementById("rag-dropzone-target");
  const targetSelect = document.getElementById("rag-dropzone-target-select");
  if (!listEl) return;

  const cols = Array.isArray(ragCollections) ? ragCollections : [];
  const hasCollections = cols.length > 0;
  const resolvedTarget = resolveRagDropzoneTarget();
  const isUploading = ragPendingUploads.length > 0;

  if (dropzoneEl) {
    dropzoneEl.classList.toggle("is-busy", isUploading);
    dropzoneEl.classList.toggle("is-muted", !hasCollections);
    dropzoneEl.setAttribute("aria-busy", isUploading ? "true" : "false");
  }

  if (targetSelect) {
    targetSelect.innerHTML = "";
    if (!hasCollections) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Create a collection first";
      targetSelect.appendChild(opt);
      targetSelect.value = "";
      targetSelect.disabled = true;
    } else {
      if (!resolvedTarget) {
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = "Select a collection...";
        targetSelect.appendChild(placeholder);
      }
      for (const col of cols) {
        const opt = document.createElement("option");
        opt.value = col.id;
        opt.textContent = col.name;
        targetSelect.appendChild(opt);
      }
      targetSelect.value = resolvedTarget ? resolvedTarget.id : "";
      targetSelect.disabled = isUploading;
    }
  }

  if (targetHint) {
    if (isUploading) {
      const latestPending = ragPendingUploads[ragPendingUploads.length - 1];
      const pendingCol = cols.find(c => c.id === latestPending.collectionId);
      if (ragPendingUploads.length === 1 && pendingCol) {
        targetHint.textContent = `Indexing into ${pendingCol.name}...`;
      } else if (ragPendingUploads.length === 1) {
        targetHint.textContent = `Indexing ${latestPending.filename}...`;
      } else {
        targetHint.textContent = `Indexing ${ragPendingUploads.length} files...`;
      }
    } else if (resolvedTarget) {
      targetHint.textContent = `Uploads into ${resolvedTarget.name}`;
    } else if (hasCollections) {
      targetHint.textContent = "Select a collection above to index files";
    } else {
      targetHint.textContent = "Create a collection above to index files";
    }
  }

  if (ragCollectionsLoading && !ragCollectionsLoadedOnce) {
    listEl.innerHTML = `
      <div class="rag-collections-loading" role="status" aria-label="Loading collections">
        <div class="rag-skeleton-card">
          <div class="rag-skeleton-line is-title"></div>
          <div class="rag-skeleton-line is-meta"></div>
        </div>
        <div class="rag-skeleton-card">
          <div class="rag-skeleton-line is-title"></div>
          <div class="rag-skeleton-line is-meta"></div>
        </div>
      </div>
    `;
    return;
  }

  if (ragCollectionsError) {
    listEl.innerHTML = `
      <div class="rag-collections-error" role="alert">
        <div class="rag-error-text">${escapeHtml(ragCollectionsError)}</div>
        <button type="button" class="btn-rag-retry" data-action="retry-rag-collections">Retry</button>
      </div>
    `;
    return;
  }

  if (!hasCollections) {
    listEl.innerHTML = `<div class="rag-collections-empty">No saved collections yet. Create a collection above to index files locally.</div>`;
    return;
  }

  listEl.innerHTML = cols.map((col) => {
    const isActive = activeRagCollectionIds.includes(col.id);
    const isEditing = ragEditingCollectionId === col.id;
    const docs = Array.isArray(col.documents) ? col.documents : [];
    const pendingForCol = ragPendingUploads.filter(u => u.collectionId === col.id);
    const fileLabel = `${col.file_count || 0} ${(col.file_count || 0) === 1 ? "file" : "files"} · Indexed`;
    const docsItemsHtml = docs.map((d) => `
      <div class="rag-file-item" title="${escapeHtml(d.filename)} (${d.chunk_count || 0} chunks)">
        <span class="rag-file-name">${escapeHtml(d.filename)}</span>
        <button type="button" class="rag-file-delete" data-action="delete-rag-doc" data-doc-id="${escapeHtml(d.id)}" data-doc-name="${escapeHtml(d.filename)}" title="Delete ${escapeHtml(d.filename)}" aria-label="Delete ${escapeHtml(d.filename)}">&times;</button>
      </div>
    `).join("");
    const pendingItemsHtml = pendingForCol.map((u) => `
      <div class="rag-file-item is-indexing" role="status" aria-live="polite" title="Indexing ${escapeHtml(u.filename)}">
        <span class="rag-inline-spinner" aria-hidden="true"></span>
        <span class="rag-file-name">Indexing ${escapeHtml(u.filename)}...</span>
      </div>
    `).join("");
    const docsHtml = (docs.length > 0 || pendingForCol.length > 0)
      ? `<div class="rag-collection-files">${docsItemsHtml}${pendingItemsHtml}</div>`
      : "";
    const renameErrorId = `rag-rename-error-${escapeHtml(col.id)}`;
    const rowHeaderHtml = isEditing
      ? `
        <div class="rag-collection-row is-editing">
          <input type="checkbox" class="rag-collection-checkbox" data-action="toggle-rag-collection" data-col-id="${escapeHtml(col.id)}" ${isActive ? "checked" : ""} aria-label="Activate collection ${escapeHtml(col.name)}" />
          <div class="rag-collection-info">
            <div class="rag-collection-rename-row">
              <input type="text" class="form-input form-input-sm rag-collection-rename-input" data-col-id="${escapeHtml(col.id)}" value="${escapeHtml(ragRenameDraft)}" maxlength="80" autocomplete="off" aria-label="Rename collection ${escapeHtml(col.name)}" aria-invalid="${ragRenameError ? "true" : "false"}" ${ragRenameError ? `aria-describedby="${renameErrorId}"` : ""} ${ragRenameSubmitting ? "disabled" : ""} />
              <button type="button" class="btn btn-primary btn-xs rag-rename-save-btn" data-action="save-rag-collection-rename" data-col-id="${escapeHtml(col.id)}" ${ragRenameSubmitting ? "disabled" : ""}>Save</button>
              <button type="button" class="btn btn-xs rag-rename-cancel-btn" data-action="cancel-rag-collection-rename" data-col-id="${escapeHtml(col.id)}" ${ragRenameSubmitting ? "disabled" : ""}>Cancel</button>
            </div>
            ${ragRenameError ? `<div id="${renameErrorId}" class="rag-form-error" role="alert">${escapeHtml(ragRenameError)}</div>` : ""}
            <span class="rag-collection-meta">${escapeHtml(fileLabel)}</span>
          </div>
        </div>
      `
      : `
        <label class="rag-collection-row">
          <input type="checkbox" class="rag-collection-checkbox" data-action="toggle-rag-collection" data-col-id="${escapeHtml(col.id)}" ${isActive ? "checked" : ""} aria-label="Activate collection ${escapeHtml(col.name)}" />
          <div class="rag-collection-info">
            <div class="rag-collection-head">
              <span class="rag-collection-name">${escapeHtml(col.name)}</span>
              ${isActive ? `<span class="rag-status-dot" title="Active in chat"></span>` : ""}
            </div>
            <span class="rag-collection-meta">${escapeHtml(fileLabel)}</span>
          </div>
        </label>
      `;
    return `
      <div class="rag-collection-card ${isActive ? "is-active" : ""}${pendingForCol.length > 0 ? " is-indexing" : ""}" data-col-id="${escapeHtml(col.id)}">
        ${rowHeaderHtml}
        ${docsHtml}
        <div class="rag-collection-actions">
          <button type="button" class="rag-col-action-btn" data-action="upload-to-rag-collection" data-col-id="${escapeHtml(col.id)}">+ Add File</button>
          <button type="button" class="rag-col-action-btn" data-action="rename-rag-collection" data-col-id="${escapeHtml(col.id)}" data-col-name="${escapeHtml(col.name)}">Rename</button>
          <button type="button" class="rag-col-action-btn danger" data-action="delete-rag-collection" data-col-id="${escapeHtml(col.id)}" data-col-name="${escapeHtml(col.name)}">Delete</button>
        </div>
      </div>
    `;
  }).join("");
}

export async function uploadFileToRagCollection(file, collectionId) {
  if (!file) return false;
  if (!collectionId) {
    const confirmedAttach = typeof showPaiConfirm === "function"
      ? await showPaiConfirm({
          title: "No Active Collection Selected",
          message: `Select or create a collection in the Documents drawer to index "${file.name}" locally, or attach it as a one-off chat file.`,
          confirmText: "Attach to Chat",
          cancelText: "Cancel",
          safety: "Selecting a collection indexes the file for reusable local search across chats.",
        })
      : false;
    if (confirmedAttach) {
      await parseAndAddAttachment(file);
      return true;
    }
    return false;
  }
  const ext = (file.name || "").split(".").pop().toLowerCase();
  if (["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext)) {
    showToast("Images use multimodal chat attachments and are not indexed in document collections.", "warning");
    return false;
  }
  if (file.size > 50 * 1024 * 1024) {
    showToast(`File ${file.name} is too large (> 50MB)`, "warning");
    return false;
  }
  const uploadId = `rag-upload-${++ragPendingUploadSeq}`;
  ragPendingUploads.push({
    id: uploadId,
    collectionId,
    filename: file.name || "document",
  });
  renderRagCollectionsList();
  const clearPendingUpload = () => {
    ragPendingUploads = ragPendingUploads.filter(u => u.id !== uploadId);
    renderRagCollectionsList();
  };
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const resultStr = reader.result;
        const commaIdx = resultStr.indexOf(",");
        const base64Data = commaIdx >= 0 ? resultStr.substring(commaIdx + 1) : resultStr;
        const res = await fetch(`${API_BASE}/api/rag/collections/upload`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            collection_id: collectionId,
            name: file.name,
            base64: base64Data,
          }),
        });
        const data = await res.json();
        if (res.ok && data && data.success) {
          const chunks = data.document ? data.document.chunk_count : 0;
          showToast(`Indexed ${file.name} (${chunks} chunks)`, "success");
          ragPendingUploads = ragPendingUploads.filter(u => u.id !== uploadId);
          await fetchRagCollections();
          resolve(true);
          return;
        }
        showToast(`Failed to index ${file.name}: ${(data && data.error) || `HTTP ${res.status}`}`, "error");
      } catch (err) {
        showToast(`Error indexing ${file.name}: ${err.message}`, "error");
      }
      clearPendingUpload();
      resolve(false);
    };
    reader.onerror = () => {
      showToast(`Could not read ${file.name}`, "error");
      clearPendingUpload();
      resolve(false);
    };
    reader.readAsDataURL(file);
  });
}

export function initDocumentsDrawer() {
  loadPersistedRagState();
  renderChatAttachmentsTray();

  const btnToggle = document.getElementById("btn-toggle-documents-drawer");
  const btnClose = document.getElementById("btn-close-documents-drawer");
  const btnNew = document.getElementById("btn-new-rag-collection");
  const formNew = document.getElementById("rag-new-collection-form");
  const inputNew = document.getElementById("rag-new-collection-name");
  const errorNew = document.getElementById("rag-new-collection-error");
  const btnCancelNew = document.getElementById("btn-cancel-rag-collection");
  const btnInstallEmbed = document.getElementById("btn-rag-install-embed");
  const listEl = document.getElementById("rag-collections-list");
  const dropzone = document.getElementById("rag-dropzone");
  const targetSelect = document.getElementById("rag-dropzone-target-select");
  const fileInput = document.getElementById("rag-file-input");

  const setNewCollectionValidationError = (message) => {
    const msg = String(message || "").trim();
    if (errorNew) {
      errorNew.textContent = msg;
      errorNew.classList.toggle("hidden", !msg);
    }
    if (inputNew) {
      inputNew.setAttribute("aria-invalid", msg ? "true" : "false");
    }
  };

  const openNewCollectionForm = () => {
    if (!formNew || !inputNew) return;
    formNew.classList.remove("hidden");
    setNewCollectionValidationError("");
    inputNew.focus();
  };

  const focusRenameInput = (colId, selectAll = false) => {
    if (!listEl || !colId) return;
    const input = listEl.querySelector(`.rag-collection-rename-input[data-col-id="${CSS.escape(colId)}"]`);
    if (input) {
      input.focus();
      if (selectAll && typeof input.select === "function") {
        input.select();
      }
    }
  };

  const cancelCollectionRename = (colId) => {
    ragEditingCollectionId = "";
    ragRenameDraft = "";
    ragRenameError = "";
    ragRenameSubmitting = false;
    renderRagCollectionsList();
    if (listEl && colId) {
      const renameBtn = listEl.querySelector(`[data-action="rename-rag-collection"][data-col-id="${CSS.escape(colId)}"]`);
      if (renameBtn) renameBtn.focus();
    }
  };

  const submitCollectionRename = async (colId) => {
    if (!colId || ragRenameSubmitting) return;
    const input = listEl
      ? listEl.querySelector(`.rag-collection-rename-input[data-col-id="${CSS.escape(colId)}"]`)
      : null;
    const rawValue = input ? input.value : ragRenameDraft;
    ragRenameDraft = rawValue;
    const validation = validateRagCollectionName(rawValue, { excludeId: colId });
    if (!validation.ok) {
      ragRenameError = validation.error;
      renderRagCollectionsList();
      focusRenameInput(colId, false);
      return;
    }
    const existingCol = (Array.isArray(ragCollections) ? ragCollections : []).find(c => c && c.id === colId);
    if (existingCol && existingCol.name === validation.name) {
      cancelCollectionRename(colId);
      return;
    }
    ragRenameSubmitting = true;
    ragRenameError = "";
    renderRagCollectionsList();
    try {
      const res = await fetch(`${API_BASE}/api/rag/collections/rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ collection_id: colId, name: validation.name }),
      });
      const data = await res.json();
      if (res.ok && data && data.success && data.collection) {
        ragEditingCollectionId = "";
        ragRenameDraft = "";
        ragRenameError = "";
        ragRenameSubmitting = false;
        showToast(`Renamed collection to ${data.collection.name}`, "success");
        await fetchRagCollections();
        if (listEl) {
          const renameBtn = listEl.querySelector(`[data-action="rename-rag-collection"][data-col-id="${CSS.escape(colId)}"]`);
          if (renameBtn) renameBtn.focus();
        }
        return;
      }
      ragRenameSubmitting = false;
      ragRenameError = (data && data.error) || `Could not rename collection (HTTP ${res.status}).`;
      renderRagCollectionsList();
      focusRenameInput(colId, false);
    } catch (err) {
      ragRenameSubmitting = false;
      ragRenameError = err && err.message ? `Error renaming collection: ${err.message}` : "Could not rename collection.";
      renderRagCollectionsList();
      focusRenameInput(colId, false);
    }
  };

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("documents-drawer", {
      panel: "#documents-drawer",
      triggers: ["#btn-toggle-documents-drawer"],
      hiddenClass: "collapsed",
      initialFocus: "#btn-close-documents-drawer",
      restoreFocusFallback: "#btn-chat-tools",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.afterClose === "function") {
          RightDrawerCoordinator.afterClose("documents");
        }
      },
    });
  }
  if (btnToggle) {
    btnToggle.addEventListener("click", () => {
      if (typeof closeChatToolsMenu === "function") {
        closeChatToolsMenu({ restoreFocus: false });
      }
      const drawer = document.getElementById("documents-drawer");
      const currentlyCollapsed = !drawer || drawer.classList.contains("collapsed");
      setDocumentsDrawerOpen(currentlyCollapsed, { trigger: btnToggle });
    });
  }
  if (btnClose) {
    btnClose.addEventListener("click", () => setDocumentsDrawerOpen(false, { restoreFocus: true }));
  }
  if (
    typeof DisclosureOverlayController === "undefined" &&
    !document.documentElement.dataset.documentsDrawerEscBound
  ) {
    document.documentElement.dataset.documentsDrawerEscBound = "1";
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const drawer = document.getElementById("documents-drawer");
      if (!drawer || drawer.classList.contains("collapsed")) return;
      const hasOpenModal = typeof hasOpenModalForDrawerEscape === "function"
        ? hasOpenModalForDrawerEscape()
        : Boolean(document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'));
      if (hasOpenModal) return;
      e.preventDefault();
      setDocumentsDrawerOpen(false, { restoreFocus: true });
    });
  }

  if (btnNew && formNew && inputNew) {
    btnNew.addEventListener("click", () => {
      inputNew.value = "";
      openNewCollectionForm();
    });
  }
  if (btnCancelNew && formNew) {
    btnCancelNew.addEventListener("click", () => {
      setNewCollectionValidationError("");
      formNew.classList.add("hidden");
    });
  }
  if (inputNew) {
    inputNew.addEventListener("input", () => {
      if (inputNew.getAttribute("aria-invalid") === "true") {
        setNewCollectionValidationError("");
      }
    });
  }
  if (formNew && inputNew) {
    formNew.addEventListener("submit", async (e) => {
      e.preventDefault();
      const validation = validateRagCollectionName(inputNew.value);
      if (!validation.ok) {
        setNewCollectionValidationError(validation.error);
        inputNew.focus();
        return;
      }
      setNewCollectionValidationError("");
      try {
        const res = await fetch(`${API_BASE}/api/rag/collections`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: validation.name }),
        });
        const data = await res.json();
        if (res.ok && data && data.success && data.collection) {
          formNew.classList.add("hidden");
          inputNew.value = "";
          setNewCollectionValidationError("");
          if (!activeRagCollectionIds.includes(data.collection.id)) {
            activeRagCollectionIds.push(data.collection.id);
            saveActiveRagCollections();
          }
          showToast(`Created collection: ${data.collection.name}`, "success");
          await fetchRagCollections();
        } else {
          setNewCollectionValidationError((data && data.error) || "Could not create collection.");
          inputNew.focus();
        }
      } catch (err) {
        setNewCollectionValidationError(`Error creating collection: ${err.message}`);
        inputNew.focus();
      }
    });
  }

  if (btnInstallEmbed) {
    btnInstallEmbed.addEventListener("click", () => {
      const recTag = (ragEmbeddingStatus && ragEmbeddingStatus.recommended_model) || DEFAULT_RAG_EMBEDDING_MODEL_META.tag;
      const catalogMatch = Array.isArray(latestRecommendedModels)
        ? latestRecommendedModels.find(
            (m) => m && (isSameModelTag(m.tag, recTag) || isSameModelTag(m.name, recTag))
          )
        : null;
      const modelInfo = catalogMatch || {
        ...DEFAULT_RAG_EMBEDDING_MODEL_META,
        name: recTag,
        tag: recTag,
      };
      if (typeof openModelInstallModal === "function") {
        openModelInstallModal(modelInfo, false);
      } else if (typeof switchTab === "function") {
        switchTab("models");
      }
    });
  }

  if (listEl) {
    listEl.addEventListener("change", (e) => {
      const cb = e.target.closest("[data-action='toggle-rag-collection']");
      if (!cb) return;
      const cid = cb.dataset.colId || "";
      if (!cid) return;
      if (cb.checked) {
        if (!activeRagCollectionIds.includes(cid)) {
          activeRagCollectionIds.push(cid);
        }
      } else {
        (typeof __set_activeRagCollectionIds === "function" ? __set_activeRagCollectionIds(activeRagCollectionIds.filter(id => id !== cid)) : (globalThis.activeRagCollectionIds = (activeRagCollectionIds.filter(id => id !== cid))));
      }
      saveActiveRagCollections();
      renderRagCollectionsList();
      renderChatAttachmentsTray();
    });

    listEl.addEventListener("input", (e) => {
      const renameInput = e.target.closest(".rag-collection-rename-input");
      if (!renameInput) return;
      ragRenameDraft = renameInput.value;
      if (ragRenameError) {
        ragRenameError = "";
        renameInput.setAttribute("aria-invalid", "false");
        const colId = renameInput.dataset.colId || "";
        const errEl = colId ? document.getElementById(`rag-rename-error-${colId}`) : null;
        if (errEl) errEl.remove();
      }
    });

    listEl.addEventListener("keydown", async (e) => {
      const renameInput = e.target.closest(".rag-collection-rename-input");
      if (!renameInput) return;
      const colId = renameInput.dataset.colId || "";
      if (e.key === "Enter") {
        e.preventDefault();
        await submitCollectionRename(colId);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        cancelCollectionRename(colId);
      }
    });

    listEl.addEventListener("click", async (e) => {
      const retryBtn = e.target.closest("[data-action='retry-rag-collections']");
      if (retryBtn) {
        await fetchRagCollections();
        return;
      }

      const renameBtn = e.target.closest("[data-action='rename-rag-collection']");
      if (renameBtn) {
        const cid = renameBtn.dataset.colId || "";
        const col = (Array.isArray(ragCollections) ? ragCollections : []).find(c => c && c.id === cid);
        if (!col) return;
        ragEditingCollectionId = cid;
        ragRenameDraft = col.name || "";
        ragRenameError = "";
        ragRenameSubmitting = false;
        renderRagCollectionsList();
        focusRenameInput(cid, true);
        return;
      }

      const saveRenameBtn = e.target.closest("[data-action='save-rag-collection-rename']");
      if (saveRenameBtn) {
        const cid = saveRenameBtn.dataset.colId || "";
        await submitCollectionRename(cid);
        return;
      }

      const cancelRenameBtn = e.target.closest("[data-action='cancel-rag-collection-rename']");
      if (cancelRenameBtn) {
        const cid = cancelRenameBtn.dataset.colId || "";
        cancelCollectionRename(cid);
        return;
      }

      const uploadBtn = e.target.closest("[data-action='upload-to-rag-collection']");
      if (uploadBtn && fileInput) {
        ragTargetUploadCollectionId = uploadBtn.dataset.colId || "";
        fileInput.value = "";
        fileInput.click();
        return;
      }

      const delColBtn = e.target.closest("[data-action='delete-rag-collection']");
      if (delColBtn) {
        const cid = delColBtn.dataset.colId || "";
        const cname = delColBtn.dataset.colName || "this collection";
        const confirmed = typeof showPaiConfirm === "function"
          ? await showPaiConfirm({
              title: "Delete Collection",
              message: `Delete "${cname}" and all its indexed local chunks?`,
              confirmText: "Delete",
              danger: true,
              safety: "Original files on your disk are not deleted; only the local index entries are removed.",
            })
          : true;
        if (!confirmed) return;
        try {
          const res = await fetch(`${API_BASE}/api/rag/collections/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collection_id: cid }),
          });
          const data = await res.json();
          if (data.success) {
            (typeof __set_activeRagCollectionIds === "function" ? __set_activeRagCollectionIds(activeRagCollectionIds.filter(id => id !== cid)) : (globalThis.activeRagCollectionIds = (activeRagCollectionIds.filter(id => id !== cid))));
            if (ragDropzoneTargetId === cid) {
              ragDropzoneTargetId = "";
            }
            if (ragEditingCollectionId === cid) {
              ragEditingCollectionId = "";
              ragRenameDraft = "";
              ragRenameError = "";
              ragRenameSubmitting = false;
            }
            saveActiveRagCollections();
            showToast(`Deleted collection: ${cname}`, "info");
            await fetchRagCollections();
          } else {
            showToast(data.error || "Failed to delete collection", "error");
          }
        } catch (err) {
          showToast(`Error deleting collection: ${err.message}`, "error");
        }
        return;
      }

      const delDocBtn = e.target.closest("[data-action='delete-rag-doc']");
      if (delDocBtn) {
        const docId = delDocBtn.dataset.docId || "";
        if (!docId) return;
        const docName = delDocBtn.dataset.docName || "this document";
        const confirmed = typeof showPaiConfirm === "function"
          ? await showPaiConfirm({
              title: "Remove Indexed Document",
              message: `Remove "${docName}" from this collection?`,
              confirmText: "Remove",
              cancelText: "Cancel",
              danger: true,
              safety: "Original files on your disk are not deleted; only the local index entries are removed.",
            })
          : true;
        if (!confirmed) return;
        try {
          const res = await fetch(`${API_BASE}/api/rag/documents/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ doc_id: docId }),
          });
          const data = await res.json();
          if (data.success) {
            showToast(`Removed ${docName} from collection`, "info");
            await fetchRagCollections();
          } else {
            showToast(data.error || "Failed to delete document", "error");
          }
        } catch (err) {
          showToast(`Error deleting document: ${err.message}`, "error");
        }
      }
    });
  }

  if (targetSelect) {
    targetSelect.addEventListener("click", (e) => {
      e.stopPropagation();
    });
    targetSelect.addEventListener("keydown", (e) => {
      e.stopPropagation();
    });
    targetSelect.addEventListener("change", () => {
      ragDropzoneTargetId = targetSelect.value || "";
      renderRagCollectionsList();
    });
  }

  if (dropzone && fileInput) {
    const triggerDropzonePicker = () => {
      const cols = Array.isArray(ragCollections) ? ragCollections : [];
      if (cols.length === 0) {
        openNewCollectionForm();
        return;
      }
      const target = resolveRagDropzoneTarget();
      ragTargetUploadCollectionId = target ? target.id : "";
      fileInput.value = "";
      fileInput.click();
    };
    dropzone.addEventListener("click", (e) => {
      if (e.target === fileInput) return;
      if (e.target && typeof e.target.closest === "function" && e.target.closest("#rag-dropzone-target-row, select, label, button, input")) {
        return;
      }
      triggerDropzonePicker();
    });
    dropzone.addEventListener("keydown", (e) => {
      if (e.target && e.target !== dropzone) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        triggerDropzonePicker();
      }
    });
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("is-dragover");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("is-dragover");
    });
    dropzone.addEventListener("drop", async (e) => {
      e.preventDefault();
      dropzone.classList.remove("is-dragover");
      const files = Array.from(e.dataTransfer?.files || []);
      const target = resolveRagDropzoneTarget();
      const targetCol = target ? target.id : "";
      for (const f of files) {
        const ok = await uploadFileToRagCollection(f, targetCol);
        if (!targetCol && !ok) break;
      }
    });
    fileInput.addEventListener("change", async () => {
      const files = Array.from(fileInput.files || []);
      const resolved = resolveRagDropzoneTarget();
      const targetCol = ragTargetUploadCollectionId || (resolved ? resolved.id : "");
      ragTargetUploadCollectionId = "";
      for (const f of files) {
        const ok = await uploadFileToRagCollection(f, targetCol);
        if (!targetCol && !ok) break;
      }
    });
  }

  // Hydrate saved collections asynchronously on startup so active chips render immediately
  fetchRagCollections();
  if (typeof initAssistantPresets === "function") {
    initAssistantPresets();
  }
}

// Cross-module state setters
export function __set_ragCollections(next) {
  ragCollections = next;
  return ragCollections;
}
export function __set_ragCollectionsError(next) {
  ragCollectionsError = next;
  return ragCollectionsError;
}
export function __set_ragCollectionsLoadedOnce(next) {
  ragCollectionsLoadedOnce = next;
  return ragCollectionsLoadedOnce;
}
export function __set_ragCollectionsLoading(next) {
  ragCollectionsLoading = next;
  return ragCollectionsLoading;
}
export function __set_ragEmbeddingStatus(next) {
  ragEmbeddingStatus = next;
  return ragEmbeddingStatus;
}
export function __set_ragPendingUploadSeq(next) {
  ragPendingUploadSeq = next;
  return ragPendingUploadSeq;
}
export function __set_ragPendingUploads(next) {
  ragPendingUploads = next;
  return ragPendingUploads;
}
export function __set_ragTargetUploadCollectionId(next) {
  ragTargetUploadCollectionId = next;
  return ragTargetUploadCollectionId;
}
