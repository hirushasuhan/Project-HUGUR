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
export let ragSettings = {
  chunk_size: 1200,
  chunk_overlap: 200,
  top_k: 6,
  search_mode: "hybrid",
};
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


const RAG_IGNORED_DIRS = new Set([
  ".git",
  "node_modules",
  "__pycache__",
  ".venv",
  "venv",
  "dist",
  "build",
  ".next",
  ".cache",
  "target",
]);

const RAG_IMAGE_EXTENSIONS = new Set([
  "png",
  "jpg",
  "jpeg",
  "webp",
  "gif",
  "bmp",
  "svg",
  "ico",
]);

const RAG_SUPPORTED_EXTENSIONS = new Set([
  "txt",
  "md",
  "markdown",
  "rst",
  "pdf",
  "doc",
  "docx",
  "xls",
  "xlsx",
  "csv",
  "tsv",
  "json",
  "jsonl",
  "py",
  "js",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "jsx",
  "rs",
  "go",
  "java",
  "c",
  "h",
  "cpp",
  "hpp",
  "cs",
  "rb",
  "php",
  "sh",
  "ps1",
  "sql",
  "html",
  "htm",
  "css",
  "scss",
  "xml",
  "yaml",
  "yml",
  "toml",
  "ini",
  "cfg",
  "conf",
  "log",
]);

const RAG_MAX_FILE_BYTES = 50 * 1024 * 1024;
const RAG_MAX_TRAVERSAL_DEPTH = 20;
const RAG_BATCH_UPLOAD_DEFAULT_CONCURRENCY = 3;
const RAG_BATCH_UPLOAD_MIN_CONCURRENCY = 1;
const RAG_BATCH_UPLOAD_MAX_CONCURRENCY = 4;
const RAG_BATCH_PROGRESS_FALLBACK_MS = 100;

let ragSettingsOpen = false;
let ragReindexing = false;
let ragBatchProgress = null;
let ragBatchProgressFrameId = null;
let ragBatchProgressTimerId = null;
let ragBatchProgressLastFlushMs = 0;

function _resolveRagBatchConcurrency(rawConcurrency) {
  if (rawConcurrency === undefined || rawConcurrency === null || rawConcurrency === "") {
    return RAG_BATCH_UPLOAD_DEFAULT_CONCURRENCY;
  }
  const parsed = Number(rawConcurrency);
  if (Number.isNaN(parsed)) {
    return RAG_BATCH_UPLOAD_DEFAULT_CONCURRENCY;
  }
  return Math.min(
    RAG_BATCH_UPLOAD_MAX_CONCURRENCY,
    Math.max(RAG_BATCH_UPLOAD_MIN_CONCURRENCY, Math.trunc(parsed))
  );
}

function _updateRagBatchProgressHint() {
  const targetHint = document.getElementById("rag-dropzone-target");
  if (!targetHint || !ragBatchProgress) return;
  const label = ragBatchProgress.total === 1 ? "file" : "files";
  targetHint.textContent = `Indexing ${ragBatchProgress.completed}/${ragBatchProgress.total} ${label}...`;
}

function _cancelScheduledRagBatchProgressUpdate() {
  if (ragBatchProgressFrameId !== null) {
    if (typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(ragBatchProgressFrameId);
    }
    ragBatchProgressFrameId = null;
  }
  if (ragBatchProgressTimerId !== null) {
    clearTimeout(ragBatchProgressTimerId);
    ragBatchProgressTimerId = null;
  }
  ragBatchProgressLastFlushMs = 0;
}

function _scheduleRagBatchProgressUpdate() {
  if (!ragBatchProgress) return;
  if (typeof requestAnimationFrame === "function") {
    if (ragBatchProgressFrameId !== null) return;
    ragBatchProgressFrameId = requestAnimationFrame(() => {
      ragBatchProgressFrameId = null;
      _updateRagBatchProgressHint();
    });
    return;
  }
  const now = Date.now();
  const elapsed = now - ragBatchProgressLastFlushMs;
  if (elapsed >= RAG_BATCH_PROGRESS_FALLBACK_MS) {
    ragBatchProgressLastFlushMs = now;
    _updateRagBatchProgressHint();
    return;
  }
  if (ragBatchProgressTimerId !== null) return;
  ragBatchProgressTimerId = setTimeout(() => {
    ragBatchProgressTimerId = null;
    ragBatchProgressLastFlushMs = Date.now();
    _updateRagBatchProgressHint();
  }, Math.max(1, RAG_BATCH_PROGRESS_FALLBACK_MS - elapsed));
}

function _getDefaultRagSettings() {
  return {
    chunk_size: 1200,
    chunk_overlap: 200,
    top_k: 6,
    search_mode: "hybrid",
  };
}

function _getCurrentRagSettings() {
  if (typeof ragSettings !== "undefined" && ragSettings && typeof ragSettings === "object") {
    return { ..._getDefaultRagSettings(), ...ragSettings };
  }
  return _getDefaultRagSettings();
}

export function validateRagSettingsClient(candidate) {
  const chunkSize = Number(candidate && candidate.chunk_size);
  const chunkOverlap = Number(candidate && candidate.chunk_overlap);
  const topK = Number(candidate && candidate.top_k);
  const searchMode = String((candidate && candidate.search_mode) || "hybrid").trim().toLowerCase();

  if (!Number.isInteger(chunkSize) || chunkSize < 200 || chunkSize > 8000) {
    return { valid: false, error: "Chunk Size must be a whole number between 200 and 8000." };
  }
  if (!Number.isInteger(chunkOverlap) || chunkOverlap < 0) {
    return { valid: false, error: "Chunk Overlap must be 0 or greater." };
  }
  if (chunkOverlap >= chunkSize) {
    return {
      valid: false,
      error: `Chunk Overlap (${chunkOverlap}) must be smaller than Chunk Size (${chunkSize}).`,
    };
  }
  const maxOverlap = Math.floor(chunkSize / 2);
  if (chunkOverlap > maxOverlap) {
    return {
      valid: false,
      error: `Chunk Overlap (${chunkOverlap}) cannot exceed half of Chunk Size (${maxOverlap}).`,
    };
  }
  if (!Number.isInteger(topK) || topK < 1 || topK > 12) {
    return { valid: false, error: "Top K must be a whole number between 1 and 12." };
  }
  if (searchMode !== "hybrid" && searchMode !== "keyword") {
    return { valid: false, error: "Search Mode must be Hybrid or Keyword." };
  }
  return {
    valid: true,
    error: "",
    settings: {
      chunk_size: chunkSize,
      chunk_overlap: chunkOverlap,
      top_k: topK,
      search_mode: searchMode,
    },
  };
}

function _setRagSettingsError(message) {
  const errEl = document.getElementById("rag-settings-error");
  if (!errEl) return;
  if (message) {
    errEl.textContent = message;
    errEl.classList.remove("hidden");
  } else {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
}

export function renderRagSettingsPanel() {
  const cfg = _getCurrentRagSettings();
  const panel = document.getElementById("rag-settings-panel");
  const toggleBtn = document.getElementById("btn-toggle-rag-settings");
  const chunkSizeEl = document.getElementById("rag-setting-chunk-size");
  const chunkOverlapEl = document.getElementById("rag-setting-chunk-overlap");
  const topKEl = document.getElementById("rag-setting-top-k");
  const hybridBtn = document.getElementById("btn-rag-mode-hybrid");
  const keywordBtn = document.getElementById("btn-rag-mode-keyword");
  const reindexBtn = document.getElementById("btn-rag-reindex-all");

  if (panel) {
    panel.classList.toggle("hidden", !ragSettingsOpen);
  }
  if (toggleBtn) {
    toggleBtn.classList.toggle("is-active", ragSettingsOpen);
    toggleBtn.setAttribute("aria-expanded", ragSettingsOpen ? "true" : "false");
  }
  if (chunkSizeEl && document.activeElement !== chunkSizeEl) {
    chunkSizeEl.value = String(cfg.chunk_size);
  }
  if (chunkOverlapEl) {
    chunkOverlapEl.max = String(Math.floor(cfg.chunk_size / 2));
    if (document.activeElement !== chunkOverlapEl) {
      chunkOverlapEl.value = String(cfg.chunk_overlap);
    }
  }
  if (topKEl && document.activeElement !== topKEl) {
    topKEl.value = String(cfg.top_k);
  }
  const isKeyword = cfg.search_mode === "keyword";
  if (hybridBtn) {
    hybridBtn.classList.toggle("is-active", !isKeyword);
    hybridBtn.setAttribute("aria-pressed", isKeyword ? "false" : "true");
  }
  if (keywordBtn) {
    keywordBtn.classList.toggle("is-active", isKeyword);
    keywordBtn.setAttribute("aria-pressed", isKeyword ? "true" : "false");
  }
  if (reindexBtn) {
    reindexBtn.disabled = ragReindexing;
    reindexBtn.textContent = ragReindexing ? "Re-indexing..." : "Re-index All";
  }
}

export async function fetchRagSettings() {
  try {
    const res = await fetch(`${API_BASE}/api/rag/settings`);
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.success && data.settings && typeof data.settings === "object") {
      ragSettings = { ..._getDefaultRagSettings(), ...data.settings };
      _setRagSettingsError("");
      renderRagSettingsPanel();
    }
  } catch {
    // Keep defaults silently if bridge is starting or mock server omits /api/rag/settings
  }
}

export async function persistRagSettings(candidate, { silentToast = false } = {}) {
  const check = validateRagSettingsClient(candidate);
  if (!check.valid) {
    _setRagSettingsError(check.error);
    return false;
  }
  _setRagSettingsError("");
  try {
    const res = await fetch(`${API_BASE}/api/rag/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(check.settings),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      const errMsg = (data && data.error) || `Could not save RAG settings (HTTP ${res.status}).`;
      _setRagSettingsError(errMsg);
      return false;
    }
    ragSettings = { ..._getDefaultRagSettings(), ...(data.settings || check.settings) };
    renderRagSettingsPanel();
    if (!silentToast && typeof showToast === "function") {
      showToast("Saved RAG settings", "success");
    }
    return true;
  } catch (err) {
    _setRagSettingsError(`Could not save RAG settings: ${err.message}`);
    return false;
  }
}

export async function applyRag8kPreset() {
  const current = _getCurrentRagSettings();
  const preset = {
    ...current,
    chunk_size: 1000,
    chunk_overlap: 100,
    top_k: 4,
  };
  const chunkSizeEl = document.getElementById("rag-setting-chunk-size");
  const chunkOverlapEl = document.getElementById("rag-setting-chunk-overlap");
  const topKEl = document.getElementById("rag-setting-top-k");
  if (chunkSizeEl) chunkSizeEl.value = "1000";
  if (chunkOverlapEl) chunkOverlapEl.value = "100";
  if (topKEl) topKEl.value = "4";
  const ok = await persistRagSettings(preset, { silentToast: true });
  if (ok && typeof showToast === "function") {
    showToast("Applied 8K Local Preset (1000 / 100 / Top K 4)", "success");
  }
  return ok;
}

export async function reindexAllRagDocuments() {
  if (ragReindexing) return false;
  ragReindexing = true;
  _setRagSettingsError("");
  renderRagSettingsPanel();
  try {
    const res = await fetch(`${API_BASE}/api/rag/reindex`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      const errMsg = (data && data.error) || `Re-index failed (HTTP ${res.status}).`;
      _setRagSettingsError(errMsg);
      if (typeof showToast === "function") {
        showToast(errMsg, "error");
      }
      return false;
    }
    if (data.embedding_status && typeof data.embedding_status === "object") {
      ragEmbeddingStatus = data.embedding_status;
      renderRagEmbeddingNotice();
    }
    await fetchRagCollections();
    const docsCount = Number(data.documents_processed) || 0;
    const chunksCount = Number(data.chunks_reembedded) || Number(data.total_chunks) || 0;
    if (typeof showToast === "function") {
      const modelSuffix = data.embedding_model ? ` with ${data.embedding_model}` : "";
      showToast(
        `Re-indexed ${docsCount} ${docsCount === 1 ? "document" : "documents"} (${chunksCount} chunks)${modelSuffix}`,
        "success"
      );
    }
    return true;
  } catch (err) {
    const errMsg = `Re-index error: ${err.message}`;
    _setRagSettingsError(errMsg);
    if (typeof showToast === "function") {
      showToast(errMsg, "error");
    }
    return false;
  } finally {
    ragReindexing = false;
    renderRagSettingsPanel();
  }
}

function _isIgnoredRagPath(relPath) {
  const normalized = String(relPath || "").replace(/\\/g, "/");
  const segments = normalized.split("/").filter(Boolean);
  for (let i = 0; i < segments.length - 1; i += 1) {
    if (RAG_IGNORED_DIRS.has(segments[i].toLowerCase()) || RAG_IGNORED_DIRS.has(segments[i])) {
      return true;
    }
  }
  return false;
}

function _classifyRagFile(file) {
  if (!file || !file.name) return { allowed: false, reason: "unsupported" };
  const relPath = file.webkitRelativePath || file.name;
  if (_isIgnoredRagPath(relPath)) {
    return { allowed: false, reason: "ignored_dir" };
  }
  const baseName = file.name || "";
  const dotIdx = baseName.lastIndexOf(".");
  const ext = dotIdx >= 0 ? baseName.slice(dotIdx + 1).toLowerCase() : "";
  if (RAG_IMAGE_EXTENSIONS.has(ext)) {
    return { allowed: false, reason: "image" };
  }
  if (!ext || !RAG_SUPPORTED_EXTENSIONS.has(ext)) {
    return { allowed: false, reason: "unsupported" };
  }
  if (Number(file.size) > RAG_MAX_FILE_BYTES) {
    return { allowed: false, reason: "too_large" };
  }
  return { allowed: true, reason: "" };
}

function _readAllDirectoryEntries(dirReader) {
  return new Promise((resolve) => {
    const collected = [];
    const readNext = () => {
      dirReader.readEntries(
        (entries) => {
          if (!entries || entries.length === 0) {
            resolve(collected);
            return;
          }
          collected.push(...entries);
          readNext();
        },
        () => resolve(collected)
      );
    };
    readNext();
  });
}

async function _traverseFileSystemEntry(entry, depth, outFiles, stats) {
  if (!entry || depth > RAG_MAX_TRAVERSAL_DEPTH) return;
  if (entry.isDirectory) {
    const dirName = String(entry.name || "");
    if (RAG_IGNORED_DIRS.has(dirName) || RAG_IGNORED_DIRS.has(dirName.toLowerCase())) {
      stats.skippedDirs += 1;
      return;
    }
    const reader = entry.createReader();
    const children = await _readAllDirectoryEntries(reader);
    for (const child of children) {
      await _traverseFileSystemEntry(child, depth + 1, outFiles, stats);
    }
    return;
  }
  if (entry.isFile) {
    const file = await new Promise((resolve) => {
      entry.file(
        (f) => resolve(f),
        () => resolve(null)
      );
    });
    if (file) {
      outFiles.push(file);
    }
  }
}

export async function collectDroppedRagFiles(dataTransfer) {
  const stats = { fromFolder: false, skippedDirs: 0 };
  const items = Array.from((dataTransfer && dataTransfer.items) || []);
  const entries = items
    .map((item) => (item && typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null))
    .filter(Boolean);

  if (entries.length > 0) {
    const files = [];
    for (const entry of entries) {
      if (entry.isDirectory) {
        stats.fromFolder = true;
      }
      await _traverseFileSystemEntry(entry, 0, files, stats);
    }
    return { files, ...stats };
  }
  return {
    files: Array.from((dataTransfer && dataTransfer.files) || []),
    ...stats,
  };
}

export async function uploadBatchToRagCollection(files, collectionId, options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const fileList = Array.from(files || []);
  if (fileList.length === 0) return { uploaded: 0, skipped: 0, failed: 0 };

  const isBatch = Boolean(opts.isBatch || fileList.length > 1);
  if (!isBatch) {
    const ok = await uploadFileToRagCollection(fileList[0], collectionId);
    return { uploaded: ok ? 1 : 0, skipped: 0, failed: ok ? 0 : 1 };
  }

  if (!collectionId) {
    if (typeof showToast === "function") {
      showToast("Select or create a collection before uploading a folder.", "warning");
    }
    return { uploaded: 0, skipped: fileList.length, failed: 0 };
  }

  const eligible = [];
  let skipped = 0;
  for (const f of fileList) {
    const check = _classifyRagFile(f);
    if (check.allowed) {
      eligible.push(f);
    } else {
      skipped += 1;
    }
  }

  if (eligible.length === 0) {
    if (typeof showToast === "function") {
      showToast(`No supported text or document files found (${skipped} skipped).`, "warning");
    }
    return { uploaded: 0, skipped, failed: 0 };
  }

  const col = ragCollections.find((c) => c.id === collectionId);
  const colLabel = col ? col.name : "collection";
  const concurrency = _resolveRagBatchConcurrency(opts.concurrency);
  const workerCount = Math.min(concurrency, eligible.length);
  let uploaded = 0;
  let failed = 0;
  let completed = 0;
  let nextIndex = 0;

  _cancelScheduledRagBatchProgressUpdate();
  ragBatchProgress = {
    collectionId,
    completed: 0,
    total: eligible.length,
  };
  renderRagCollectionsList();

  const runWorker = async () => {
    while (nextIndex < eligible.length) {
      const idx = nextIndex;
      nextIndex += 1;
      const f = eligible[idx];
      let ok;
      try {
        ok = await uploadFileToRagCollection(f, collectionId, {
          suppressToast: true,
          deferRefresh: true,
          deferRender: true,
        });
      } catch {
        ok = false;
      }
      if (ok) {
        uploaded += 1;
      } else {
        failed += 1;
      }
      completed += 1;
      if (ragBatchProgress) {
        ragBatchProgress.completed = completed;
        _scheduleRagBatchProgressUpdate();
      }
    }
  };

  try {
    const workers = [];
    for (let w = 0; w < workerCount; w += 1) {
      workers.push(runWorker());
    }
    await Promise.all(workers);
  } finally {
    _cancelScheduledRagBatchProgressUpdate();
    ragBatchProgress = null;
    await fetchRagCollections();
  }

  if (typeof showToast === "function") {
    const details = [];
    if (skipped > 0) details.push(`${skipped} skipped`);
    if (failed > 0) details.push(`${failed} failed`);
    const suffix = details.length > 0 ? ` (${details.join(", ")})` : "";
    const level = uploaded > 0 ? (failed > 0 ? "warning" : "success") : "error";
    showToast(
      `Indexed ${uploaded} ${uploaded === 1 ? "file" : "files"} into ${colLabel}${suffix}`,
      level
    );
  }
  return { uploaded, skipped, failed };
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
    fetchRagSettings();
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
      __set_activeRagCollectionIds(pruned);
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
  const isUploading = ragPendingUploads.length > 0 || Boolean(ragBatchProgress);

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
    if (ragBatchProgress && ragBatchProgress.total > 1) {
      targetHint.textContent = `Indexing ${ragBatchProgress.completed}/${ragBatchProgress.total} files...`;
    } else if (isUploading && ragPendingUploads.length > 0) {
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
          <div class="rag-collection-action-group">
            <button type="button" class="rag-col-action-btn" data-action="upload-to-rag-collection" data-col-id="${escapeHtml(col.id)}">+ Add File</button>
            <button type="button" class="rag-col-action-btn" data-action="upload-folder-to-rag-collection" data-col-id="${escapeHtml(col.id)}">+ Add Folder</button>
            <button type="button" class="rag-col-action-btn" data-action="rename-rag-collection" data-col-id="${escapeHtml(col.id)}" data-col-name="${escapeHtml(col.name)}">Rename</button>
          </div>
          <button type="button" class="rag-col-action-btn danger" data-action="delete-rag-collection" data-col-id="${escapeHtml(col.id)}" data-col-name="${escapeHtml(col.name)}">Delete</button>
        </div>
      </div>
    `;
  }).join("");
}

export async function uploadFileToRagCollection(file, collectionId, options = {}) {
  const suppressToast = Boolean(options && options.suppressToast);
  const deferRefresh = Boolean(options && options.deferRefresh);
  const deferRender = Boolean(options && options.deferRender);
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
    if (!suppressToast) {
      showToast("Images use multimodal chat attachments and are not indexed in document collections.", "warning");
    }
    return false;
  }
  if (file.size > RAG_MAX_FILE_BYTES) {
    if (!suppressToast) {
      showToast(`File ${file.name} is too large (> 50MB)`, "warning");
    }
    return false;
  }
  const uploadId = `rag-upload-${++ragPendingUploadSeq}`;
  ragPendingUploads.push({
    id: uploadId,
    collectionId,
    filename: file.name || "document",
  });
  if (!deferRender) {
    renderRagCollectionsList();
  }
  const clearPendingUpload = () => {
    ragPendingUploads = ragPendingUploads.filter(u => u.id !== uploadId);
    if (!deferRender) {
      renderRagCollectionsList();
    }
  };
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const resultStr = reader.result;
        const commaIdx = resultStr.indexOf(",");
        const base64Data = commaIdx >= 0 ? resultStr.substring(commaIdx + 1) : resultStr;
        const cfg = _getCurrentRagSettings();
        const res = await fetch(`${API_BASE}/api/rag/collections/upload`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            collection_id: collectionId,
            name: file.name,
            base64: base64Data,
            chunk_size: cfg.chunk_size,
            chunk_overlap: cfg.chunk_overlap,
          }),
        });
        const data = await res.json();
        if (res.ok && data && data.success) {
          const chunks = data.document ? data.document.chunk_count : 0;
          if (!suppressToast) {
            showToast(`Indexed ${file.name} (${chunks} chunks)`, "success");
          }
          ragPendingUploads = ragPendingUploads.filter(u => u.id !== uploadId);
          if (!deferRefresh) {
            await fetchRagCollections();
          } else if (!deferRender) {
            renderRagCollectionsList();
          }
          resolve(true);
          return;
        }
        if (!suppressToast) {
          showToast(`Failed to index ${file.name}: ${(data && data.error) || `HTTP ${res.status}`}`, "error");
        }
      } catch (err) {
        if (!suppressToast) {
          showToast(`Error indexing ${file.name}: ${err.message}`, "error");
        }
      }
      clearPendingUpload();
      resolve(false);
    };
    reader.onerror = () => {
      if (!suppressToast) {
        showToast(`Could not read ${file.name}`, "error");
      }
      clearPendingUpload();
      resolve(false);
    };
    try {
      reader.readAsDataURL(file);
    } catch (err) {
      if (!suppressToast) {
        showToast(`Could not read ${file.name}: ${err.message}`, "error");
      }
      clearPendingUpload();
      resolve(false);
    }
  });
}

export function initDocumentsDrawer() {
  loadPersistedRagState();
  renderChatAttachmentsTray();

  const btnToggle = document.getElementById("btn-toggle-documents-drawer");
  const btnClose = document.getElementById("btn-close-documents-drawer");
  const btnToggleRagSettings = document.getElementById("btn-toggle-rag-settings");
  const btnRagPreset8k = document.getElementById("btn-rag-preset-8k");
  const inputChunkSize = document.getElementById("rag-setting-chunk-size");
  const inputChunkOverlap = document.getElementById("rag-setting-chunk-overlap");
  const inputTopK = document.getElementById("rag-setting-top-k");
  const btnModeHybrid = document.getElementById("btn-rag-mode-hybrid");
  const btnModeKeyword = document.getElementById("btn-rag-mode-keyword");
  const btnReindexAll = document.getElementById("btn-rag-reindex-all");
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
  const folderInput = document.getElementById("rag-folder-input");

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
  if (btnToggleRagSettings) {
    btnToggleRagSettings.addEventListener("click", () => {
      ragSettingsOpen = !ragSettingsOpen;
      renderRagSettingsPanel();
      if (ragSettingsOpen) {
        fetchRagSettings();
      }
    });
  }
  const handleRagNumericSettingChange = async () => {
    const current = _getCurrentRagSettings();
    const candidate = {
      chunk_size: inputChunkSize ? Number(inputChunkSize.value) : current.chunk_size,
      chunk_overlap: inputChunkOverlap ? Number(inputChunkOverlap.value) : current.chunk_overlap,
      top_k: inputTopK ? Number(inputTopK.value) : current.top_k,
      search_mode: current.search_mode,
    };
    await persistRagSettings(candidate);
  };
  if (inputChunkSize) {
    inputChunkSize.addEventListener("change", handleRagNumericSettingChange);
  }
  if (inputChunkOverlap) {
    inputChunkOverlap.addEventListener("change", handleRagNumericSettingChange);
  }
  if (inputTopK) {
    inputTopK.addEventListener("change", handleRagNumericSettingChange);
  }
  if (btnModeHybrid) {
    btnModeHybrid.addEventListener("click", async () => {
      await persistRagSettings({ ..._getCurrentRagSettings(), search_mode: "hybrid" });
    });
  }
  if (btnModeKeyword) {
    btnModeKeyword.addEventListener("click", async () => {
      await persistRagSettings({ ..._getCurrentRagSettings(), search_mode: "keyword" });
    });
  }
  if (btnRagPreset8k) {
    btnRagPreset8k.addEventListener("click", () => {
      applyRag8kPreset();
    });
  }
  if (btnReindexAll) {
    btnReindexAll.addEventListener("click", () => {
      reindexAllRagDocuments();
    });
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
        __set_activeRagCollectionIds(activeRagCollectionIds.filter(id => id !== cid));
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

      const uploadFolderBtn = e.target.closest("[data-action='upload-folder-to-rag-collection']");
      if (uploadFolderBtn && folderInput) {
        ragTargetUploadCollectionId = uploadFolderBtn.dataset.colId || "";
        folderInput.value = "";
        folderInput.click();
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
            __set_activeRagCollectionIds(activeRagCollectionIds.filter(id => id !== cid));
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
      if (e.target === fileInput || e.target === folderInput) return;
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
      const target = resolveRagDropzoneTarget();
      const targetCol = target ? target.id : "";
      const collected = await collectDroppedRagFiles(e.dataTransfer);
      if (collected.fromFolder || collected.files.length > 1) {
        await uploadBatchToRagCollection(collected.files, targetCol, { isBatch: true });
        return;
      }
      for (const f of collected.files) {
        const ok = await uploadFileToRagCollection(f, targetCol);
        if (!targetCol && !ok) break;
      }
    });
    fileInput.addEventListener("change", async () => {
      const files = Array.from(fileInput.files || []);
      const resolved = resolveRagDropzoneTarget();
      const targetCol = ragTargetUploadCollectionId || (resolved ? resolved.id : "");
      ragTargetUploadCollectionId = "";
      if (files.length > 1) {
        await uploadBatchToRagCollection(files, targetCol, { isBatch: true });
        return;
      }
      for (const f of files) {
        const ok = await uploadFileToRagCollection(f, targetCol);
        if (!targetCol && !ok) break;
      }
    });
    if (folderInput) {
      folderInput.addEventListener("change", async () => {
        const files = Array.from(folderInput.files || []);
        const resolved = resolveRagDropzoneTarget();
        const targetCol = ragTargetUploadCollectionId || (resolved ? resolved.id : "");
        ragTargetUploadCollectionId = "";
        await uploadBatchToRagCollection(files, targetCol, { isBatch: true });
      });
    }
  }

  // Hydrate saved collections and settings asynchronously on startup
  renderRagSettingsPanel();
  fetchRagCollections();
  fetchRagSettings();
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
export function __set_ragSettings(next) {
  ragSettings = next;
  return ragSettings;
}
export function __set_ragTargetUploadCollectionId(next) {
  ragTargetUploadCollectionId = next;
  return ragTargetUploadCollectionId;
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("documents", {
    autoCollapseHistory: true,
    isOpen: () => {
      const el = document.getElementById("documents-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof setDocumentsDrawerOpen === "function") {
        setDocumentsDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
