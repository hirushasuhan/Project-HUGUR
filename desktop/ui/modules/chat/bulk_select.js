// HUGUR Studio ES Module: chat/bulk_select.js
import {
  activateFallbackChatSession,
  activeSessionId,
  buildAssistantVersionSnapshot,
  ensureMessageId,
  isErrorAssistantRecord,
  loadSessionMessages,
  syncRecordTopLevelFromVersion,
} from "./dag_branches.js";
import { activeChatJobs, streamChatJobUntilComplete } from "./dispatcher.js";
import {
  __set_editingSessionId,
  announceChatHistorySearchStatus,
  closeAllChatExportMenus,
  editingSessionId,
  getFolderById,
  lastRenderedVisibleSessionIds,
  patchSidebarSelectionState,
  renderChatHistorySidebar,
} from "./folders.js";
import { MAX_STORED_THUMBNAIL_CHARS, formatBytes, getActiveModelContextWindow, isSafeImageDataUrl } from "./followups.js";
import { setSendButtonState } from "./generation.js";
import {
  __set_chatSessions,
  chatFolders,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
  ensureSessionMessagesLoaded,
  ensureSessionsMessagesLoaded,
  getSessionSearchCache,
  invalidateSessionSearchCache,
} from "./history_db.js";
import {
  CHAT_TAGS_MAX_PER_SESSION,
  CHAT_TAG_MAX_LEN,
  CHAT_TAG_UNTAGGED_FILTER,
  activeChatTagFilters,
  btnChatHeaderTags,
  btnNewChat,
  chatHeaderTagsLabel,
  chatHistoryList,
  chatHistorySearchInput,
  chatHistorySidebar,
  chatSessionIndicator,
  chatTagFilterBar,
  currentChatTitle,
  toggleInternet,
} from "../client/bridge.js";
import { clearChatDraft, invokeTauri, showToast } from "../client/lifecycle.js";
import { getLoadedFeatureModule, invokeLazyFeature } from "../core/feature_loader.js";
import { API_BASE, configuredCloudModels } from "../state/store.js";
import { escapeHtml } from "./renderer.js";

export let activeTagPopover = null;
export let activeTagPopoverAnchor = null;
export let activeTagPopoverRow = null;
export let activeTagPopoverSessionId = null;
export let chatSelectionMode = false;
export let editingSessionReturnSelector = null;
export let selectionAnchorId = null;


// =========================================================================
// Sidebar Multi-Select Mode & Bulk Actions
// =========================================================================


export const selectedSessionIds = new Set();


let lastFailedVaultSessionIds = [];

export function getVisibleSidebarSessionIds() {
  if (Array.isArray(lastRenderedVisibleSessionIds) && lastRenderedVisibleSessionIds.length > 0) {
    return lastRenderedVisibleSessionIds.slice();
  }
  if (chatHistoryList && typeof chatHistoryList.querySelectorAll === "function") {
    return Array.from(chatHistoryList.querySelectorAll(".chat-history-item[data-session-id]"))
      .map((el) => el.dataset.sessionId)
      .filter(Boolean);
  }
  return [];
}

export function pruneSelectedSessionIds() {
  const validIds = new Set(
    (Array.isArray(chatSessions) ? chatSessions : [])
      .filter((s) => s && !s.ephemeral && s.id)
      .map((s) => s.id)
  );
  for (const id of Array.from(selectedSessionIds)) {
    if (!validIds.has(id)) {
      selectedSessionIds.delete(id);
    }
  }
  if (selectionAnchorId && !validIds.has(selectionAnchorId)) {
    selectionAnchorId = null;
  }
}

export function renderFailedBulkVaultBanner() {
  if (typeof document === "undefined") return;
  const banner = document.getElementById("chat-bulk-retry-banner");
  const textEl = document.getElementById("chat-bulk-retry-text");
  if (!banner || !textEl) return;
  if (!Array.isArray(lastFailedVaultSessionIds) || lastFailedVaultSessionIds.length === 0) {
    banner.classList.add("hidden");
    textEl.textContent = "";
    return;
  }
  const preview = lastFailedVaultSessionIds.slice(0, 3).join(", ");
  const extra = lastFailedVaultSessionIds.length > 3 ? ` +${lastFailedVaultSessionIds.length - 3} more` : "";
  textEl.textContent = `Vault cleanup failed for ${lastFailedVaultSessionIds.length} session${lastFailedVaultSessionIds.length === 1 ? "" : "s"} (${preview}${extra}).`;
  banner.classList.remove("hidden");
}

export function clearFailedBulkVaultBanner() {
  lastFailedVaultSessionIds = [];
  renderFailedBulkVaultBanner();
}

export function syncBulkSelectionUi() {
  pruneSelectedSessionIds();
  if (typeof document === "undefined") return;
  const sidebar =
    (typeof chatHistorySidebar !== "undefined" ? chatHistorySidebar : null) ||
    document.getElementById("chat-history-sidebar");
  const selectBtn = document.getElementById("btn-select-chat-history");
  const bar = document.getElementById("chat-bulk-action-bar");
  const countEl = document.getElementById("chat-bulk-count");
  const selectAllBtn = document.getElementById("btn-bulk-select-all");
  const moveBtn = document.getElementById("btn-bulk-move");
  const pinBtn = document.getElementById("btn-bulk-pin");
  const pinLabel = document.getElementById("btn-bulk-pin-label");
  const exportBtn = document.getElementById("btn-bulk-export");
  const deleteBtn = document.getElementById("btn-bulk-delete");

  const active = Boolean(chatSelectionMode);
  const count = selectedSessionIds.size;
  const visibleIds = getVisibleSidebarSessionIds();
  const allVisibleSelected =
    visibleIds.length > 0 && visibleIds.every((id) => selectedSessionIds.has(id));

  if (sidebar) {
    sidebar.classList.toggle("selection-mode", active);
  }
  if (selectBtn) {
    selectBtn.classList.toggle("is-active", active);
    selectBtn.setAttribute("aria-pressed", active ? "true" : "false");
  }
  if (bar) {
    bar.classList.toggle("hidden", !active);
  }
  if (countEl) {
    countEl.textContent = `${count} selected`;
  }
  if (selectAllBtn) {
    const labelSpan = selectAllBtn.querySelector("span");
    const nextLabel = allVisibleSelected ? "Deselect all" : "Select all";
    if (labelSpan) labelSpan.textContent = nextLabel;
    else selectAllBtn.textContent = nextLabel;
    selectAllBtn.setAttribute(
      "aria-label",
      allVisibleSelected ? "Deselect all visible conversations" : "Select all visible conversations"
    );
    selectAllBtn.disabled = visibleIds.length === 0;
  }

  const selectedSessions = (Array.isArray(chatSessions) ? chatSessions : []).filter(
    (s) => s && !s.ephemeral && selectedSessionIds.has(s.id)
  );
  const allPinned = selectedSessions.length > 0 && selectedSessions.every((s) => Boolean(s.pinned));
  if (pinLabel) {
    pinLabel.textContent = allPinned ? "Unpin" : "Pin";
  }
  if (pinBtn) {
    pinBtn.title = allPinned ? "Unpin selected conversations" : "Pin selected conversations";
    pinBtn.setAttribute(
      "aria-label",
      allPinned ? "Unpin selected conversations" : "Pin selected conversations"
    );
  }

  const disabled = count === 0;
  if (moveBtn) moveBtn.disabled = disabled;
  if (pinBtn) pinBtn.disabled = disabled;
  if (exportBtn) exportBtn.disabled = disabled;
  if (deleteBtn) deleteBtn.disabled = disabled;

  renderFailedBulkVaultBanner();
}

export function announceSelectionCount() {
  const count = selectedSessionIds.size;
  announceChatHistorySearchStatus(
    count === 1 ? "1 conversation selected" : `${count} conversations selected`
  );
}

export function enterChatSelectionMode(options = {}) {
  const { initialSessionId = null, announce = true, restoreFocusSelector = null } = options;
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof editingSessionId !== "undefined" && editingSessionId) {
    __set_editingSessionId(null);
  }
  const wasActive = chatSelectionMode;
  chatSelectionMode = true;
  if (initialSessionId) {
    selectedSessionIds.add(initialSessionId);
    selectionAnchorId = initialSessionId;
  }
  renderChatHistorySidebar();
  if (announce) {
    if (initialSessionId) {
      announceSelectionCount();
    } else if (!wasActive) {
      announceChatHistorySearchStatus("Selection mode enabled. 0 conversations selected");
    }
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export function exitChatSelectionMode(options = {}) {
  const { announce = true, restoreFocusToId = null, restoreFocusToSelectBtn = false } = options;
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  const wasActive = chatSelectionMode;
  chatSelectionMode = false;
  selectedSessionIds.clear();
  selectionAnchorId = null;
  renderChatHistorySidebar();
  if (announce && wasActive) {
    announceChatHistorySearchStatus("Selection mode cancelled");
  }
  if (restoreFocusToId && chatHistoryList) {
    const target = chatHistoryList.querySelector(
      `[data-tree-type="chat"][data-tree-id="${CSS.escape(restoreFocusToId)}"]`
    );
    target?.focus();
  } else if (restoreFocusToSelectBtn && typeof document !== "undefined") {
    document.getElementById("btn-select-chat-history")?.focus();
  }
}

export function toggleChatSelectionMode() {
  if (chatSelectionMode) {
    exitChatSelectionMode({ restoreFocusToSelectBtn: true });
  } else {
    enterChatSelectionMode();
  }
}

export function toggleSessionSelected(sessionId, options = {}) {
  const { announce = true, restoreFocusSelector = null } = options;
  if (!sessionId) return;
  const wasSelectionMode = Boolean(chatSelectionMode);
  if (!chatSelectionMode) {
    chatSelectionMode = true;
  }
  if (selectedSessionIds.has(sessionId)) {
    selectedSessionIds.delete(sessionId);
  } else {
    selectedSessionIds.add(sessionId);
  }
  selectionAnchorId = sessionId;
  if (wasSelectionMode && typeof patchSidebarSelectionState === "function") {
    patchSidebarSelectionState([sessionId]);
  } else {
    renderChatHistorySidebar();
  }
  if (announce) {
    announceSelectionCount();
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export function selectSessionRange(targetId, options = {}) {
  const { announce = true, restoreFocusSelector = null } = options;
  if (!targetId) return;
  const wasSelectionMode = Boolean(chatSelectionMode);
  if (!chatSelectionMode) {
    chatSelectionMode = true;
  }
  const visibleIds = getVisibleSidebarSessionIds();
  const anchorIdx = selectionAnchorId ? visibleIds.indexOf(selectionAnchorId) : -1;
  const targetIdx = visibleIds.indexOf(targetId);
  const changedIds = [];
  if (anchorIdx === -1 || targetIdx === -1) {
    if (!selectedSessionIds.has(targetId)) {
      selectedSessionIds.add(targetId);
      changedIds.push(targetId);
    }
    selectionAnchorId = targetId;
  } else {
    const start = Math.min(anchorIdx, targetIdx);
    const end = Math.max(anchorIdx, targetIdx);
    for (let i = start; i <= end; i += 1) {
      const id = visibleIds[i];
      if (!selectedSessionIds.has(id)) {
        selectedSessionIds.add(id);
        changedIds.push(id);
      }
    }
  }
  if (wasSelectionMode && typeof patchSidebarSelectionState === "function") {
    patchSidebarSelectionState(changedIds);
  } else {
    renderChatHistorySidebar();
  }
  if (announce) {
    announceSelectionCount();
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export function toggleSelectAllVisibleSessions(options = {}) {
  const { announce = true, restoreFocusSelector = null } = options;
  const visibleIds = getVisibleSidebarSessionIds();
  if (visibleIds.length === 0) return;
  const wasSelectionMode = Boolean(chatSelectionMode);
  const allVisibleSelected = visibleIds.every((id) => selectedSessionIds.has(id));
  const changedIds = [];
  if (allVisibleSelected) {
    for (const id of visibleIds) {
      if (selectedSessionIds.delete(id)) {
        changedIds.push(id);
      }
    }
    selectionAnchorId = null;
  } else {
    for (const id of visibleIds) {
      if (!selectedSessionIds.has(id)) {
        selectedSessionIds.add(id);
        changedIds.push(id);
      }
    }
    selectionAnchorId = visibleIds[0] || null;
  }
  if (wasSelectionMode && typeof patchSidebarSelectionState === "function") {
    patchSidebarSelectionState(changedIds);
  } else {
    renderChatHistorySidebar();
  }
  if (announce) {
    announceSelectionCount();
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export async function moveChatSessionsBatchToFolder(sessionIds, targetFolderId) {
  await ensureChatHistoryReady();
  const idSet = new Set(Array.isArray(sessionIds) ? sessionIds : []);
  if (idSet.size === 0) return false;
  const normalizedTarget =
    targetFolderId && String(targetFolderId).trim() ? String(targetFolderId).trim() : null;
  if (normalizedTarget && !getFolderById(normalizedTarget)) {
    if (typeof showToast === "function") showToast("Target folder not found.", "error");
    return false;
  }
  const nowIso = new Date().toISOString();
  const modified = [];
  for (const s of chatSessions) {
    if (!s || s.ephemeral || !idSet.has(s.id)) continue;
    if ((s.folderId || null) === normalizedTarget) continue;
    s.folderId = normalizedTarget;
    s.updatedAt = nowIso;
    modified.push(s);
  }
  if (modified.length > 0) {
    await chatHistoryStore.saveSessionsBatch(modified);
  }
  if (normalizedTarget) {
    const folder = getFolderById(normalizedTarget);
    if (folder && !folder.isExpanded) {
      folder.isExpanded = true;
      folder.updatedAt = nowIso;
      await chatHistoryStore.saveFolder(folder);
    }
  }
  const destName = normalizedTarget
    ? getFolderById(normalizedTarget)?.name || "folder"
    : "Saved Chats";
  const movedCount = modified.length;
  exitChatSelectionMode({ announce: false, restoreFocusToSelectBtn: true });
  const msg =
    movedCount === 0
      ? `Selected conversations are already in ${destName}`
      : `Moved ${movedCount} conversation${movedCount === 1 ? "" : "s"} to ${destName}`;
  announceChatHistorySearchStatus(msg);
  if (typeof showToast === "function") {
    showToast(msg, "info");
  }
  return true;
}

export async function togglePinSelectedChatSessions() {
  await ensureChatHistoryReady();
  const targets = (Array.isArray(chatSessions) ? chatSessions : []).filter(
    (s) => s && !s.ephemeral && selectedSessionIds.has(s.id)
  );
  if (targets.length === 0) return;
  const allPinned = targets.every((s) => Boolean(s.pinned));
  const nextPinned = !allPinned;
  const nowIso = new Date().toISOString();
  for (const s of targets) {
    s.pinned = nextPinned;
    s.updatedAt = nowIso;
  }
  await chatHistoryStore.saveSessionsBatch(targets);
  renderChatHistorySidebar();
  const msg = `${nextPinned ? "Pinned" : "Unpinned"} ${targets.length} conversation${targets.length === 1 ? "" : "s"}`;
  announceChatHistorySearchStatus(msg);
  if (typeof showToast === "function") {
    showToast(msg, "info");
  }
}

export function collectReferencedFoldersForExport(sessions, allFolders) {
  const foldersList = Array.isArray(allFolders) ? allFolders : [];
  const byId = new Map(foldersList.filter((f) => f && f.id).map((f) => [f.id, f]));
  const neededIds = new Set();
  for (const s of sessions) {
    let curId = s && typeof s.folderId === "string" ? s.folderId.trim() : "";
    const guard = new Set();
    while (curId && byId.has(curId) && !guard.has(curId)) {
      guard.add(curId);
      neededIds.add(curId);
      const folder = byId.get(curId);
      curId = folder && typeof folder.parentId === "string" ? folder.parentId.trim() : "";
    }
  }
  return foldersList.filter((f) => f && neededIds.has(f.id));
}

export async function exportSelectedChatSessions() {
  await ensureChatHistoryReady();
  const selected = (Array.isArray(chatSessions) ? chatSessions : []).filter(
    (s) => s && !s.ephemeral && selectedSessionIds.has(s.id)
  );
  if (selected.length === 0) {
    if (typeof showToast === "function") {
      showToast("No saved conversations selected to export.", "info");
    }
    return;
  }
  await ensureSessionsMessagesLoaded(selected, { skipSearchPrime: true });
  const foldersArg =
    typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : [];
  const referencedFolders = collectReferencedFoldersForExport(selected, foldersArg);
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename =
    sanitizeExportFilename(`hugur-chats-selected-${dateTag}`, "hugur-chats-selected") + ".json";
  const jsonText = formatAllSessionsAsJson(selected, referencedFolders);
  (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, filename, "application/json;charset=utf-8");
  const msg = `Exported ${selected.length} selected conversation${selected.length === 1 ? "" : "s"} as JSON`;
  announceChatHistorySearchStatus(msg);
  if (typeof showToast === "function") {
    showToast(msg, "success");
  }
}

export async function callBatchVaultAttachmentDelete(sessionIds) {
  const ids = Array.from(
    new Set((Array.isArray(sessionIds) ? sessionIds : []).filter((id) => typeof id === "string" && id.trim()))
  );
  if (ids.length === 0) {
    return { ok: true, removedSessions: 0, failedSessionIds: [] };
  }
  try {
    const resp = await fetch(`${API_BASE}/api/chat/attachments/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_ids: ids, confirm: true }),
    });
    let data = null;
    try {
      data = await resp.json();
    } catch {
      data = null;
    }
    if (!resp.ok || !data) {
      return {
        ok: false,
        removedSessions: 0,
        failedSessionIds: ids,
      };
    }
    const failed = Array.isArray(data.failed_session_ids)
      ? data.failed_session_ids.filter((id) => typeof id === "string" && id.trim())
      : data.success === false
        ? ids
        : [];
    return {
      ok: failed.length === 0 && data.success !== false,
      removedSessions: typeof data.removed_sessions === "number" ? data.removed_sessions : 0,
      failedSessionIds: failed,
    };
  } catch {
    return {
      ok: false,
      removedSessions: 0,
      failedSessionIds: ids,
    };
  }
}

export async function deleteSelectedChatSessions() {
  await ensureChatHistoryReady();
  const idsToDelete = (Array.isArray(chatSessions) ? chatSessions : [])
    .filter((s) => s && !s.ephemeral && selectedSessionIds.has(s.id))
    .map((s) => s.id);
  if (idsToDelete.length === 0) return;

  const count = idsToDelete.length;
  const confirmOpts = {
    title: `Delete ${count} Conversation${count === 1 ? "" : "s"}`,
    badge: "Destructive",
    badgeTone: "danger",
    message: `Are you sure you want to permanently delete ${count} selected conversation${count === 1 ? "" : "s"} and their saved attachment vaults?`,
    confirmText: `Delete ${count} Conversation${count === 1 ? "" : "s"}`,
    cancelText: "Cancel",
    danger: true,
  };
  // Fail closed on destructive bulk deletion: distinguish explicit cancellation
  // (false) from dialog load/unavailability failures (null) so failures always
  // surface an error toast instead of failing silently.
  let confirmed = null;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      if (typeof invokeLazyFeature === "function") {
        const result = await invokeLazyFeature("trust_drawer", "showPaiConfirm", confirmOpts);
        if (typeof result === "boolean") {
          confirmed = result;
          break;
        }
      } else if (typeof globalThis.showPaiConfirm === "function") {
        confirmed = Boolean(await globalThis.showPaiConfirm(confirmOpts));
        break;
      }
    } catch (err) {
      console.warn(
        `[bulk_select] Failed to open bulk-delete confirmation dialog (attempt ${attempt + 1}/2):`,
        err
      );
    }
  }
  if (confirmed === null) {
    console.warn("[bulk_select] Bulk-delete confirmation dialog is unavailable; aborting deletion.");
    if (typeof showToast === "function") {
      showToast(
        "Could not open delete confirmation dialog. No conversations were deleted. Click Retry to try again.",
        "error",
        "Delete Conversations",
        null,
        {
          actionLabel: "Retry",
          onAction: () => {
            void deleteSelectedChatSessions();
          },
        }
      );
    }
    return;
  }
  if (!confirmed) return;

  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  const idSet = new Set(idsToDelete);
  if (typeof editingSessionId !== "undefined" && idSet.has(editingSessionId)) {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      editingSessionReturnSelector = null;
    }
  }
  if (typeof clearChatDraft === "function") {
    for (const sid of idsToDelete) {
      clearChatDraft(sid);
    }
  }

  const activeWasDeleted = Boolean(activeSessionId && idSet.has(activeSessionId));
  __set_chatSessions(chatSessions.filter((s) => !s || !idSet.has(s.id)));
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  await chatHistoryStore.deleteSessions(idsToDelete);

  if (activeWasDeleted) {
    await activateFallbackChatSession();
  }

  const vaultResult = await callBatchVaultAttachmentDelete(idsToDelete);
  if (vaultResult.failedSessionIds.length > 0) {
    lastFailedVaultSessionIds = vaultResult.failedSessionIds.slice();
  } else {
    lastFailedVaultSessionIds = [];
  }

  exitChatSelectionMode({ announce: false, restoreFocusToSelectBtn: true });

  if (lastFailedVaultSessionIds.length > 0) {
    const warnMsg = `Deleted ${count} conversation${count === 1 ? "" : "s"}, but vault cleanup failed for ${lastFailedVaultSessionIds.length}.`;
    announceChatHistorySearchStatus(warnMsg);
    if (typeof showToast === "function") {
      showToast(warnMsg, "warning");
    }
  } else {
    const doneMsg = `Deleted ${count} conversation${count === 1 ? "" : "s"}`;
    announceChatHistorySearchStatus(doneMsg);
    if (typeof showToast === "function") {
      showToast(doneMsg, "info");
    }
  }
}

export async function retryFailedBulkVaultCleanup() {
  if (!Array.isArray(lastFailedVaultSessionIds) || lastFailedVaultSessionIds.length === 0) {
    clearFailedBulkVaultBanner();
    return;
  }
  const retryIds = lastFailedVaultSessionIds.slice();
  const retryBtn =
    typeof document !== "undefined" ? document.getElementById("btn-bulk-vault-retry") : null;
  if (retryBtn) retryBtn.disabled = true;
  try {
    const res = await callBatchVaultAttachmentDelete(retryIds);
    lastFailedVaultSessionIds = res.failedSessionIds.slice();
    renderFailedBulkVaultBanner();
    if (lastFailedVaultSessionIds.length === 0) {
      const okMsg = "Vault attachment cleanup completed";
      announceChatHistorySearchStatus(okMsg);
      if (typeof showToast === "function") showToast(okMsg, "success");
    } else {
      const failMsg = `Vault cleanup still failed for ${lastFailedVaultSessionIds.length} session${lastFailedVaultSessionIds.length === 1 ? "" : "s"}.`;
      announceChatHistorySearchStatus(failMsg);
      if (typeof showToast === "function") showToast(failMsg, "warning");
    }
  } finally {
    if (retryBtn) retryBtn.disabled = false;
  }
}

export function sanitizeAttachmentForStorage(att, includeThumbnail = true) {
  if (!att || typeof att !== "object") return att;
  const safeThumb = includeThumbnail && isSafeImageDataUrl(att.thumbnail_data_url) && att.thumbnail_data_url.length <= MAX_STORED_THUMBNAIL_CHARS
    ? att.thumbnail_data_url
    : "";
  const tokEst = typeof att.token_estimate === "number"
    ? att.token_estimate
    : (typeof att.estimated_tokens === "number" ? att.estimated_tokens : null);
  const totalSheets = typeof att.total_sheets === "number"
    ? att.total_sheets
    : (typeof att.sheet_count === "number" && att.sheet_count > 0 ? att.sheet_count : null);
  return {
    attachment_id: att.attachment_id || "",
    session_id: att.session_id || ((typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session"),
    name: att.name || att.filename || "attachment",
    type: att.type || "file",
    mime_type: att.mime_type || "",
    size: Number(att.size) || 0,
    size_str: att.size_str || formatBytes(att.size),
    char_count: Number(att.char_count) || 0,
    estimated_tokens: tokEst,
    token_estimate: tokEst,
    truncated: Boolean(att.truncated),
    truncation_reason: att.truncation_reason || "",
    total_sheets: totalSheets,
    parsed_sheets: typeof att.parsed_sheets === "number" ? att.parsed_sheets : null,
    sheet_count: typeof att.sheet_count === "number" ? att.sheet_count : (totalSheets || 0),
    page_count: typeof att.page_count === "number" ? att.page_count : 0,
    chunk_count: typeof att.chunk_count === "number" ? att.chunk_count : 0,
    fit_mode: att.fit_mode || att.recommended_fit_mode || "inline",
    recommended_fit_mode: att.recommended_fit_mode || att.fit_mode || "inline",
    exceeds_window: Boolean(att.exceeds_window),
    context_window: typeof att.context_window === "number" ? att.context_window : getActiveModelContextWindow(),
    thumbnail_url: att.thumbnail_url || "",
    preview_url: att.preview_url || "",
    vault_saved: Boolean(att.vault_saved || att.attachment_id),
    source: att.source || "picker",
    preview: String(att.preview || "").slice(0, 200),
    thumbnail_data_url: safeThumb,
  };
}

export function sanitizeSessionsForStorage(sessions, includeThumbnails = true) {
  if (!Array.isArray(sessions)) return [];
  return sessions.map((ses) => {
    if (!ses || typeof ses !== "object") return ses;
    const msgs = Array.isArray(ses.messages)
      ? ses.messages.map((msg) => {
          if (!msg || typeof msg !== "object" || !Array.isArray(msg.attachments) || msg.attachments.length === 0) {
            return msg;
          }
          return {
            ...msg,
            attachments: msg.attachments.map((att) => sanitizeAttachmentForStorage(att, includeThumbnails)),
          };
        })
      : [];
    return { ...ses, messages: msgs };
  });
}

export function saveChatSessions(sessionId = activeSessionId, options = {}) {
  const targetId = sessionId || activeSessionId;
  if (targetId && Array.isArray(chatSessions) && typeof invalidateSessionSearchCache === "function") {
    const targetSession = chatSessions.find((s) => s && s.id === targetId);
    if (targetSession) {
      invalidateSessionSearchCache(targetSession);
    }
  }
  return chatHistoryStore.markDirty(targetId, options);
}

export function showSystemNotification(title, body) {
  try {
    const notifyEnabled = localStorage.getItem("pai_notify_complete") !== "false";
    if (!notifyEnabled) return;
    if (!("Notification" in window)) return;

    if (Notification.permission === "granted") {
      const n = new Notification(title, {
        body: body,
        icon: "icons/icon.png"
      });
      n.onclick = () => {
        window.focus();
        if (typeof invokeTauri === "function") {
          invokeTauri("app_window_unminimize");
        }
      };
    } else if (Notification.permission !== "denied") {
      Notification.requestPermission().then(perm => {
        if (perm === "granted") {
          const n = new Notification(title, {
            body: body,
            icon: "icons/icon.png"
          });
          n.onclick = () => {
            window.focus();
            if (typeof invokeTauri === "function") {
              invokeTauri("app_window_unminimize");
            }
          };
        }
      });
    }
  } catch { /* ignore */ }
}

export function saveTurnToSessionById(sessionId, userRecord, assistantRecord, options = {}) {
  let session = chatSessions.find(s => s.id === sessionId);
  if (!session) {
    session = {
      id: sessionId || ("session_" + Date.now()),
      title: "New Conversation",
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      pinned: false,
      titleEdited: false,
      messages: [],
      _messagesLoaded: true,
    };
    chatSessions.unshift(session);
  }
  if (!Array.isArray(session.messages)) {
    session.messages = [];
  }
  session._messagesLoaded = true;

  ensureMessageId(assistantRecord);
  if (userRecord) ensureMessageId(userRecord);

  let storedRecord;
  if (options && options.isContinue) {
    let targetIdx = -1;
    if (options.targetMsgRef) {
      targetIdx = session.messages.indexOf(options.targetMsgRef);
    }
    if (targetIdx === -1 && options.targetMsgId) {
      targetIdx = session.messages.findIndex(m => m && m.id === options.targetMsgId);
    }
    if (targetIdx === -1 && assistantRecord.turn_id) {
      targetIdx = session.messages.findIndex(m => m && m.role === "assistant" && m.turn_id === assistantRecord.turn_id);
    }
    if (targetIdx !== -1) {
      const existing = session.messages[targetIdx];
      existing.text = assistantRecord.text;
      existing.timestamp = assistantRecord.timestamp;
      existing.finish_reason = assistantRecord.finish_reason || null;
      if (assistantRecord.inference_telemetry) {
        existing.inference_telemetry = assistantRecord.inference_telemetry;
      }
      if (assistantRecord.context_telemetry) {
        existing.context_telemetry = assistantRecord.context_telemetry;
      }
      if (assistantRecord.turn_id) {
        existing.turn_id = assistantRecord.turn_id;
      }
      if (assistantRecord.task_id) {
        existing.task_id = assistantRecord.task_id;
      }
      if (assistantRecord.thinking) {
        existing.thinking = assistantRecord.thinking;
      }
      if (assistantRecord.stopped) {
        existing.stopped = true;
        if (assistantRecord.aborted) {
          existing.aborted = true;
        }
      } else {
        delete existing.stopped;
        delete existing.aborted;
      }
      delete existing.status;
      delete existing.errorText;
      if (Array.isArray(existing.versions) && existing.versions.length > 0) {
        const vIdx = typeof existing.activeVersionIndex === "number"
          ? Math.max(0, Math.min(existing.activeVersionIndex, existing.versions.length - 1))
          : existing.versions.length - 1;
        existing.versions[vIdx] = {
          ...existing.versions[vIdx],
          text: existing.text,
          finish_reason: existing.finish_reason,
          inference_telemetry: existing.inference_telemetry || existing.versions[vIdx].inference_telemetry || null,
          timestamp: existing.timestamp,
        };
      }
      storedRecord = existing;
    } else {
      session.messages.push(assistantRecord);
      storedRecord = assistantRecord;
    }
  } else if (options && options.isRegenerate) {
    let targetIdx = -1;
    if (options.targetMsgRef) {
      targetIdx = session.messages.indexOf(options.targetMsgRef);
    }
    if (targetIdx === -1 && options.targetMsgId) {
      targetIdx = session.messages.findIndex(m => m && m.id === options.targetMsgId);
    }

    if (targetIdx !== -1) {
      const existing = session.messages[targetIdx];
      if (isErrorAssistantRecord(assistantRecord)) {
        // Preserve any prior valid versions if regenerating an already-versioned reply fails
        existing.status = "error";
        existing.errorText = assistantRecord.errorText || "Execution error";
        existing.text = "";
        existing.timestamp = assistantRecord.timestamp;
        existing.userPrompt = assistantRecord.userPrompt || existing.userPrompt || (userRecord ? userRecord.text : "");
        storedRecord = existing;
      } else {
        const newSnap = buildAssistantVersionSnapshot(assistantRecord, assistantRecord.timestamp);
        const hadValidContent = !isErrorAssistantRecord(existing) && (
          (Array.isArray(existing.versions) && existing.versions.length > 0) ||
          !!(existing.text || existing.is_image || existing.is_team)
        );
        if (hadValidContent) {
          if (!Array.isArray(existing.versions) || existing.versions.length === 0) {
            existing.versions = [buildAssistantVersionSnapshot(existing, existing.timestamp)];
          }
          existing.versions.push(newSnap);
          existing.activeVersionIndex = existing.versions.length - 1;
        } else if (Array.isArray(existing.versions) && existing.versions.length > 0) {
          existing.versions.push(newSnap);
          existing.activeVersionIndex = existing.versions.length - 1;
        } else {
          existing.versions = [newSnap];
          existing.activeVersionIndex = 0;
        }
        delete existing.status;
        delete existing.errorText;
        existing.userPrompt = assistantRecord.userPrompt || existing.userPrompt || (userRecord ? userRecord.text : "");
        syncRecordTopLevelFromVersion(existing, newSnap);
        storedRecord = existing;
      }
    } else {
      if (!isErrorAssistantRecord(assistantRecord)) {
        const snap = buildAssistantVersionSnapshot(assistantRecord, assistantRecord.timestamp);
        assistantRecord.versions = [snap];
        assistantRecord.activeVersionIndex = 0;
      }
      session.messages.push(assistantRecord);
      storedRecord = assistantRecord;
    }
  } else {
    const msgs = session.messages;
    const alreadyHasUser = userRecord && msgs && msgs.length > 0 && msgs.some(m => m === userRecord || (m.role === "user" && m.id && userRecord.id && m.id === userRecord.id) || (m.role === "user" && m.text === userRecord.text));
    if (userRecord && !alreadyHasUser) {
      session.messages.push(userRecord);
    }
    if (!isErrorAssistantRecord(assistantRecord) && (!Array.isArray(assistantRecord.versions) || assistantRecord.versions.length === 0)) {
      const snap = buildAssistantVersionSnapshot(assistantRecord, assistantRecord.timestamp);
      assistantRecord.versions = [snap];
      assistantRecord.activeVersionIndex = 0;
    }
    session.messages.push(assistantRecord);
    storedRecord = assistantRecord;
  }

  session.updatedAt = new Date().toISOString();

  if (userRecord && !session.titleEdited && (session.title === "New Conversation" || session.messages.filter(m => m.role === 'user').length <= 1)) {
    session.title = buildHeuristicChatTitle(userRecord.text || "", 60, "Conversation");
    if (currentChatTitle && session.id === activeSessionId) {
      currentChatTitle.textContent = session.title;
    }
  }

  if (!(options && options.skipSave)) {
    saveChatSessions(session.id);
  }
  renderChatHistorySidebar();

  // Trigger background LLM auto-titling once after the first completed user+assistant exchange
  const hasUserMsg = session.messages.some((m) => m && m.role === "user" && String(m.text || "").trim());
  const hasValidAssistantMsg = !isErrorAssistantRecord(assistantRecord) && Boolean(String(assistantRecord?.text || "").trim());
  if (
    !session.ephemeral &&
    !session.titleEdited &&
    !session._autoTitleRequested &&
    hasUserMsg &&
    hasValidAssistantMsg &&
    isAutoTitleEnabled()
  ) {
    Promise.resolve(requestSessionTitleGeneration(session.id, { force: false })).catch(() => {});
  }
  return storedRecord;
}

export function getActiveJobForSession(sessionId) {
  if (!sessionId) return undefined;
  return Array.from(activeChatJobs.values()).find(j => j.targetSessionId === sessionId);
}

export function isSessionGenerating(sessionId) {
  return Boolean(getActiveJobForSession(sessionId));
}

export function syncSendButtonForActiveSession() {
  setSendButtonState(isSessionGenerating(activeSessionId) ? "generating" : "idle");
}

export function _sessionHasTurnForJob(session, taskId, userText, assistantText) {
  if (!session || !Array.isArray(session.messages)) return false;
  if (taskId && session.messages.some(m => m && m.role === "assistant" && m.task_id === taskId)) {
    return true;
  }
  if (!assistantText) return false;
  return session.messages.some(
    m => m && m.role === "assistant" && m.text === assistantText && (!userText || !m.userPrompt || m.userPrompt === userText)
  );
}

export async function reconcileBackendChatJobs() {
  try {
    const res = await fetch(`${API_BASE}/api/chat/jobs`);
    if (!res.ok) return;
    const data = await res.json().catch(() => null);
    if (!data || !data.success || !Array.isArray(data.jobs) || data.jobs.length === 0) return;

    let sessionsChanged = false;
    const dirtyReconciledIds = new Set();
    const jobsOldestFirst = [...data.jobs].reverse();
    const reattachedTaskIds = [];

    for (const job of jobsOldestFirst) {
      if (!job || !job.task_id || !job.session_id) continue;
      if (job.ephemeral) continue;
      const taskId = job.task_id;
      const existingJob = typeof activeChatJobs !== "undefined" ? activeChatJobs.get(taskId) : null;
      if (job.compare_group_id || (existingJob && existingJob.isCompareChild)) continue;
      const sessionId = job.session_id;
      const promptText = String(job.prompt || (job.user_record && job.user_record.text) || "").trim();
      const userRecord = job.user_record || {
        role: "user",
        text: promptText,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };

      let session = chatSessions.find(s => s.id === sessionId);
      if (!session) {
        let cleanTitle = promptText.replace(/^[/#*\-\s]+/, "").trim();
        if (cleanTitle.length > 28) cleanTitle = cleanTitle.substring(0, 28) + "...";
        session = {
          id: sessionId,
          title: cleanTitle || "Conversation",
          createdAt: job.created_at ? new Date(job.created_at * 1000).toISOString() : new Date().toISOString(),
          updatedAt: job.updated_at ? new Date(job.updated_at * 1000).toISOString() : new Date().toISOString(),
          messages: [],
          _messagesLoaded: true,
        };
        chatSessions.unshift(session);
        sessionsChanged = true;
        dirtyReconciledIds.add(sessionId);
      } else {
        await ensureSessionMessagesLoaded(session);
      }

      if (job.status === "running") {
        if (activeChatJobs.has(taskId)) continue;
        const msgs = session.messages || [];
        const lastMsg = msgs[msgs.length - 1];
        if (promptText && (!lastMsg || lastMsg.role !== "user" || lastMsg.text !== promptText)) {
          session.messages.push(userRecord);
          session.updatedAt = new Date().toISOString();
          sessionsChanged = true;
          dirtyReconciledIds.add(sessionId);
        }
        const botMsgId = "msg-reattached-" + taskId;
        const hasEventCount = typeof job.event_count === "number" && job.event_count > 0;
        const jobInfo = {
          taskId,
          targetSessionId: sessionId,
          botMsgId,
          promptToSend: promptText,
          userMsgRecord: userRecord,
          isTeam: false,
          abortController: new AbortController(),
          lastPhase: job.phase || "Reasoning and generating in background...",
          streamText: hasEventCount ? String(job.partial_text || "") : "",
          streamThink: hasEventCount ? String(job.partial_thinking || "") : "",
          streamOffset: hasEventCount ? job.event_count : 0,
          startTime: job.created_at ? job.created_at * 1000 : Date.now(),
        };
        activeChatJobs.set(taskId, jobInfo);
        reattachedTaskIds.push(taskId);
      } else if (job.status === "completed" && job.result) {
        const resObj = job.result || {};
        const continueTurnId = String(job.continue_turn_id || resObj.continued_turn_id || "").trim();
        const assistantText = resObj.response || (resObj.is_image ? `[Generated Image: ${resObj.prompt}]` : `[Action Completed]`);
        if (!_sessionHasTurnForJob(session, taskId, promptText, assistantText)) {
          const existingMsg = continueTurnId
            ? ((session.messages || []).find((m) => m && m.role === "assistant" && m.turn_id === continueTurnId) || null)
            : null;
          const assistantMsgRecord = {
            role: "assistant",
            text: assistantText,
            factcheck: resObj.factcheck,
            grounding: resObj.grounding,
            is_image: !!resObj.is_image,
            image_url: resObj.image_url,
            model: resObj.model || job.model || (getLoadedFeatureModule("hardware_fit")?.activeModel || ""),
            filename: resObj.filename,
            is_team: !!resObj.is_team,
            teamData: resObj.is_team ? resObj : null,
            userPrompt: (existingMsg && existingMsg.userPrompt) || promptText,
            thinking: resObj.thinking || "",
            visual_data: resObj.visual_data || null,
            applied_skills: resObj.applied_skills || [],
            summoned_agents: resObj.summoned_agents || [],
            learned_skill: resObj.learned_skill || null,
            workflow_worthy: !!resObj.workflow_worthy,
            openui_profile: resObj.openui_profile || "off",
            openui_state: null,
            turn_id: continueTurnId || resObj.assistant_turn_id || undefined,
            task_id: taskId,
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          if (continueTurnId) {
            saveTurnToSessionById(sessionId, null, assistantMsgRecord, {
              isContinue: true,
              targetMsgRef: existingMsg,
              targetMsgId: (existingMsg && existingMsg.id) || "",
            });
          } else {
            saveTurnToSessionById(sessionId, userRecord, assistantMsgRecord);
          }
          sessionsChanged = true;
        }
      } else if (job.status === "aborted") {
        const continueTurnId = String(job.continue_turn_id || "").trim();
        const continuePrefix = typeof job.continue_prefix === "string" ? job.continue_prefix : "";
        const partialText = String(job.partial_text || "");
        const partialThink = String(job.partial_thinking || "");
        if (continueTurnId) {
          if (partialText.trim()) {
            const existingMsg = (session.messages || []).find(
              (m) => m && m.role === "assistant" && m.turn_id === continueTurnId
            ) || null;
            const basePrefix = continuePrefix || (existingMsg ? String(existingMsg.text || "") : "");
            const combinedText = basePrefix && partialText.startsWith(basePrefix)
              ? partialText
              : (basePrefix + partialText);
            if (!_sessionHasTurnForJob(session, taskId, promptText, combinedText)) {
              const partialRecord = {
                role: "assistant",
                text: combinedText,
                thinking: partialThink,
                stopped: true,
                aborted: true,
                turn_id: continueTurnId,
                task_id: taskId,
                userPrompt: (existingMsg && existingMsg.userPrompt) || promptText,
                model: job.model || (existingMsg && existingMsg.model) || (getLoadedFeatureModule("hardware_fit")?.activeModel || ""),
                timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
              };
              saveTurnToSessionById(sessionId, null, partialRecord, {
                isContinue: true,
                targetMsgRef: existingMsg,
                targetMsgId: (existingMsg && existingMsg.id) || "",
              });
              sessionsChanged = true;
            }
          }
        } else if ((partialText.trim() || partialThink.trim()) && !_sessionHasTurnForJob(session, taskId, promptText, partialText)) {
          const partialRecord = {
            role: "assistant",
            text: partialText,
            thinking: partialThink,
            stopped: true,
            aborted: true,
            task_id: taskId,
            userPrompt: promptText,
            model: job.model || (getLoadedFeatureModule("hardware_fit")?.activeModel || ""),
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          saveTurnToSessionById(sessionId, userRecord, partialRecord);
          sessionsChanged = true;
        }
      }
    }

    for (const sid of dirtyReconciledIds) {
      saveChatSessions(sid);
    }

    if (sessionsChanged || reattachedTaskIds.length > 0) {
      const curSession = chatSessions.find(s => s.id === activeSessionId);
      if (curSession) {
        loadSessionMessages(curSession);
      }
      renderChatHistorySidebar();
    }

    for (const tid of reattachedTaskIds) {
      streamChatJobUntilComplete(tid);
    }
  } catch (e) {
    console.debug("Could not reconcile backend chat jobs:", e);
  }
}

export function getSessionSortTimestamp(session) {
  const raw = (session && (session.updatedAt || session.createdAt)) || "";
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms : 0;
}

export function sortSessionsByUpdatedDesc(a, b) {
  return getSessionSortTimestamp(b) - getSessionSortTimestamp(a);
}

export function extractSnippetFromNormalizedText(sourceText, sourceLower, q, maxLen = 76) {
  if (!sourceText || !sourceLower || !q) return "";
  const idx = sourceLower.indexOf(q);
  if (idx === -1) return "";
  const limit = Number.isFinite(maxLen) && maxLen >= 16 ? Math.floor(maxLen) : 76;

  const contextBefore = Math.max(12, Math.floor((limit - q.length) / 3));
  let start = Math.max(0, idx - contextBefore);
  let end = Math.min(sourceText.length, start + limit);
  if (end - start < limit && start > 0) {
    start = Math.max(0, end - limit);
  }
  if (start > 0) {
    const nextSpace = sourceText.indexOf(" ", start);
    if (nextSpace !== -1 && nextSpace < idx && nextSpace - start <= 10) {
      start = nextSpace + 1;
    }
  }

  let excerpt = sourceText.slice(start, end).trim();
  if (start > 0) excerpt = `...${excerpt}`;
  if (end < sourceText.length) excerpt = `${excerpt}...`;
  return excerpt;
}

export function matchChatSearchWithSnippet(session, query, maxLen = 76, selectedTagFilters = null) {
  if (!session || typeof session !== "object") return { matched: false, snippet: "" };
  const parsed = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(query)
    : { tagTokens: [], untaggedOnly: false, textQuery: String(query || "").trim() };
  const hasTagFilters =
    (selectedTagFilters instanceof Set && selectedTagFilters.size > 0) ||
    (typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set && activeChatTagFilters.size > 0);
  if (hasTagFilters || parsed.untaggedOnly || parsed.tagTokens.length > 0) {
    if (!matchesChatSearch(session, query, selectedTagFilters)) {
      return { matched: false, snippet: "" };
    }
    const qText = parsed.textQuery.toLowerCase();
    if (!qText) return { matched: true, snippet: "" };
    const cache = typeof getSessionSearchCache === "function" ? getSessionSearchCache(session) : null;
    const snippet = cache && cache.bodyLower
      ? extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, qText, maxLen)
      : (typeof getChatSearchSnippet === "function" ? getChatSearchSnippet(session, parsed.textQuery, maxLen) : "");
    return { matched: true, snippet };
  }
  const q = parsed.textQuery.toLowerCase();
  if (!q) return { matched: true, snippet: "" };
  const cache = typeof getSessionSearchCache === "function" ? getSessionSearchCache(session) : null;
  if (cache) {
    const titleMatch = Boolean(cache.titleLower && cache.titleLower.includes(q));
    const snippet = cache.bodyLower
      ? extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, q, maxLen)
      : "";
    return {
      matched: titleMatch || snippet.length > 0,
      snippet,
    };
  }
  return {
    matched: matchesChatSearch(session, query, selectedTagFilters),
    snippet: typeof getChatSearchSnippet === "function" ? getChatSearchSnippet(session, parsed.textQuery, maxLen) : "",
  };
}

export function normalizeChatTag(raw) {
  if (typeof raw !== "string") return "";
  const maxLen = typeof CHAT_TAG_MAX_LEN === "number" ? CHAT_TAG_MAX_LEN : 32;
  let slug = raw
    .trim()
    .toLowerCase()
    .replace(/\s+/g, "-")
    .replace(/[^a-z0-9._-]/g, "")
    .replace(/-{2,}/g, "-")
    .replace(/^-+|-+$/g, "");
  if (slug.length > maxLen) {
    slug = slug.slice(0, maxLen).replace(/-+$/g, "");
  }
  return slug;
}

export function normalizeChatTags(rawTags) {
  if (!Array.isArray(rawTags)) return [];
  const maxTags = typeof CHAT_TAGS_MAX_PER_SESSION === "number" ? CHAT_TAGS_MAX_PER_SESSION : 20;
  const out = [];
  const seen = new Set();
  for (let i = 0; i < rawTags.length; i++) {
    const slug = normalizeChatTag(rawTags[i]);
    if (!slug || seen.has(slug)) continue;
    seen.add(slug);
    out.push(slug);
    if (out.length >= maxTags) break;
  }
  return out;
}

export function extractImportTags(entry, nestedChat) {
  const combined = [];
  if (entry && typeof entry === "object") {
    if (entry.meta && typeof entry.meta === "object" && Array.isArray(entry.meta.tags)) {
      combined.push(...entry.meta.tags);
    }
    if (Array.isArray(entry.tags)) {
      combined.push(...entry.tags);
    }
  }
  if (nestedChat && typeof nestedChat === "object" && nestedChat !== entry) {
    if (nestedChat.meta && typeof nestedChat.meta === "object" && Array.isArray(nestedChat.meta.tags)) {
      combined.push(...nestedChat.meta.tags);
    }
    if (Array.isArray(nestedChat.tags)) {
      combined.push(...nestedChat.tags);
    }
  }
  return normalizeChatTags(combined);
}

export function parseChatSearchQuery(query) {
  const raw = String(query || "").trim();
  if (!raw) {
    return { tagTokens: [], untaggedOnly: false, textQuery: "" };
  }
  const tokens = raw.split(/\s+/);
  const tagTokens = [];
  const textParts = [];
  let untaggedOnly = false;
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    if (/^tag:/i.test(tok)) {
      const value = tok.slice(4);
      if (value.trim().toLowerCase() === "untagged") {
        untaggedOnly = true;
      } else {
        const slug = normalizeChatTag(value);
        if (slug && !tagTokens.includes(slug)) {
          tagTokens.push(slug);
        }
      }
    } else if (tok) {
      textParts.push(tok);
    }
  }
  return {
    tagTokens,
    untaggedOnly,
    textQuery: textParts.join(" ").trim(),
  };
}

let _cachedSavedChatTags = null;
let _cachedSavedChatTagsSessionsRef = null;
let _cachedSavedChatTagsSessionsLen = -1;
let _lastTagFilterBarEl = null;
let _lastTagFilterStructSig = null;
let _lastTagFilterFullSig = null;

export function invalidateSavedChatTagsCache() {
  _cachedSavedChatTags = null;
  _cachedSavedChatTagsSessionsRef = null;
  _cachedSavedChatTagsSessionsLen = -1;
}

export function getAllSavedChatTags() {
  const sessionsList = Array.isArray(chatSessions) ? chatSessions : [];
  if (
    _cachedSavedChatTags !== null &&
    _cachedSavedChatTagsSessionsRef === sessionsList &&
    _cachedSavedChatTagsSessionsLen === sessionsList.length
  ) {
    return _cachedSavedChatTags.slice();
  }
  const counts = new Map();
  for (let i = 0; i < sessionsList.length; i++) {
    const s = sessionsList[i];
    if (!s || s.ephemeral) continue;
    const tags = normalizeChatTags(s.tags);
    for (let j = 0; j < tags.length; j++) {
      const t = tags[j];
      counts.set(t, (counts.get(t) || 0) + 1);
    }
  }
  const sorted = Array.from(counts.keys()).sort((a, b) => a.localeCompare(b));
  _cachedSavedChatTags = sorted;
  _cachedSavedChatTagsSessionsRef = sessionsList;
  _cachedSavedChatTagsSessionsLen = sessionsList.length;
  return sorted.slice();
}

export function syncChatHeaderTagsUi(session) {
  const btn = typeof btnChatHeaderTags !== "undefined" ? btnChatHeaderTags : document.getElementById("btn-chat-header-tags");
  const label = typeof chatHeaderTagsLabel !== "undefined" ? chatHeaderTagsLabel : document.getElementById("chat-header-tags-label");
  if (!btn || !label) return;
  const target =
    session ||
    (Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null);
  if (!target || target.ephemeral) {
    btn.classList.add("hidden");
    btn.setAttribute("aria-expanded", "false");
    return;
  }
  btn.classList.remove("hidden");
  const tags = normalizeChatTags(target.tags);
  const labelText = tags.length > 0 ? `Tags (${tags.length})` : "Tags";
  label.textContent = labelText;
  btn.setAttribute("aria-label", labelText);
  btn.classList.toggle("has-tags", tags.length > 0);
  const isOpen = Boolean(
    typeof activeTagPopover !== "undefined" &&
    activeTagPopover &&
    typeof activeTagPopoverSessionId !== "undefined" &&
    activeTagPopoverSessionId === target.id &&
    typeof activeTagPopoverAnchor !== "undefined" &&
    activeTagPopoverAnchor === btn
  );
  btn.classList.toggle("is-open", isOpen);
  btn.setAttribute("aria-expanded", isOpen ? "true" : "false");
}

export function addTagToChatSession(sessionId, rawTag) {
  const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return { added: false, reason: "invalid_session" };
  const slug = normalizeChatTag(rawTag);
  if (!slug) return { added: false, reason: "invalid_tag" };
  const current = normalizeChatTags(session.tags);
  if (current.includes(slug)) {
    return { added: false, reason: "duplicate", tag: slug };
  }
  const maxTags = typeof CHAT_TAGS_MAX_PER_SESSION === "number" ? CHAT_TAGS_MAX_PER_SESSION : 20;
  if (current.length >= maxTags) {
    if (typeof showToast === "function") {
      showToast(`Maximum ${maxTags} tags per conversation reached`, "info");
    }
    return { added: false, reason: "limit_reached", tag: slug };
  }
  session.tags = [...current, slug];
  invalidateSavedChatTagsCache();
  if (typeof saveChatSessions === "function") {
    saveChatSessions(session.id);
  }
  if (session.id === activeSessionId) {
    syncChatHeaderTagsUi(session);
  }
  if (typeof renderChatHistorySidebar === "function") {
    renderChatHistorySidebar({ preserveTagPopover: true });
  }
  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
    window.HugurA11y.announceStatus(`Added tag ${slug}`);
  }
  return { added: true, tag: slug };
}

export function removeTagFromChatSession(sessionId, tag) {
  const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return false;
  const slug = normalizeChatTag(tag);
  const current = normalizeChatTags(session.tags);
  const next = current.filter((t) => t !== slug);
  if (next.length === current.length) return false;
  session.tags = next;
  invalidateSavedChatTagsCache();
  if (typeof saveChatSessions === "function") {
    saveChatSessions(session.id);
  }
  if (session.id === activeSessionId) {
    syncChatHeaderTagsUi(session);
  }
  if (typeof renderChatHistorySidebar === "function") {
    renderChatHistorySidebar({ preserveTagPopover: true });
  }
  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
    window.HugurA11y.announceStatus(`Removed tag ${slug}`);
  }
  return true;
}

export function renderChatTagFilterBar() {
  const bar = typeof chatTagFilterBar !== "undefined" ? chatTagFilterBar : (typeof document !== "undefined" && typeof document.getElementById === "function" ? document.getElementById("chat-history-tag-filter-bar") : null);
  if (!bar) return;
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const wasFocusedInBar = Boolean(activeEl && typeof bar.contains === "function" && bar.contains(activeEl));
  const focusedFilterKey = wasFocusedInBar && activeEl.dataset ? (activeEl.dataset.tagFilter || null) : null;
  const filterSet = typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set ? activeChatTagFilters : new Set();
  const untaggedKey = typeof CHAT_TAG_UNTAGGED_FILTER === "string" ? CHAT_TAG_UNTAGGED_FILTER : "__untagged__";
  const rawSessions = Array.isArray(chatSessions) ? chatSessions : [];
  const savedTags =
    _cachedSavedChatTags !== null &&
    _cachedSavedChatTagsSessionsRef === rawSessions &&
    _cachedSavedChatTagsSessionsLen === rawSessions.length
      ? _cachedSavedChatTags
      : getAllSavedChatTags();
  const allTagsSet = new Set(savedTags);
  const activeKeys = [];
  for (const activeTag of filterSet) {
    activeKeys.push(activeTag);
    if (activeTag !== untaggedKey) {
      allTagsSet.add(activeTag);
    }
  }
  activeKeys.sort((a, b) => a.localeCompare(b));
  const sortedTags = Array.from(allTagsSet).sort((a, b) => a.localeCompare(b));
  const hasNonEphemeral = rawSessions.some((s) => s && !s.ephemeral);
  const isHidden = !hasNonEphemeral && sortedTags.length === 0 && activeKeys.length === 0;
  const structureSignature = JSON.stringify({ isHidden, tags: sortedTags });
  const fullSignature = JSON.stringify({ isHidden, tags: sortedTags, active: activeKeys });
  const chipCount =
    typeof bar.childElementCount === "number"
      ? bar.childElementCount
      : (Array.isArray(bar.children) ? bar.children.length : -1);
  const barHidden = Boolean(bar.classList && typeof bar.classList.contains === "function" && bar.classList.contains("hidden"));
  const domMatchesStructure = isHidden
    ? barHidden && chipCount <= 0
    : !barHidden && chipCount === sortedTags.length + 2;

  if (_lastTagFilterBarEl === bar && _lastTagFilterFullSig === fullSignature && domMatchesStructure) {
    return;
  }

  if (
    _lastTagFilterBarEl === bar &&
    _lastTagFilterStructSig === structureSignature &&
    !isHidden &&
    domMatchesStructure &&
    typeof bar.querySelectorAll === "function"
  ) {
    const chips = bar.querySelectorAll(".chat-tag-filter-chip");
    if (chips.length === sortedTags.length + 2) {
      for (let i = 0; i < chips.length; i++) {
        const chip = chips[i];
        const key = chip.dataset ? chip.dataset.tagFilter : chip.getAttribute("data-tag-filter");
        const isActive = key === "__all__" ? filterSet.size === 0 : filterSet.has(key);
        chip.classList.toggle("is-active", isActive);
        chip.setAttribute("aria-pressed", isActive ? "true" : "false");
      }
      _lastTagFilterFullSig = fullSignature;
      return;
    }
  }

  if (isHidden) {
    bar.textContent = "";
    bar.classList.add("hidden");
    _lastTagFilterBarEl = bar;
    _lastTagFilterStructSig = structureSignature;
    _lastTagFilterFullSig = fullSignature;
    return;
  }
  bar.classList.remove("hidden");
  bar.textContent = "";

  const makeChip = (label, filterKey, isActive) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `chat-tag-filter-chip${isActive ? " is-active" : ""}`;
    btn.dataset.tagFilter = filterKey;
    btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    btn.textContent = label;
    btn.addEventListener("click", () => {
      if (filterKey === "__all__") {
        filterSet.clear();
      } else if (filterSet.has(filterKey)) {
        filterSet.delete(filterKey);
      } else {
        filterSet.add(filterKey);
      }
      renderChatHistorySidebar({ announceSearch: true });
    });
    btn.addEventListener("keydown", (e) => {
      const chips = Array.from(bar.querySelectorAll(".chat-tag-filter-chip"));
      const idx = chips.indexOf(btn);
      if (e.key === "ArrowRight") {
        e.preventDefault();
        chips[(idx + 1) % chips.length]?.focus();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        chips[(idx - 1 + chips.length) % chips.length]?.focus();
      } else if (e.key === "Escape" && filterSet.size > 0) {
        e.preventDefault();
        filterSet.clear();
        renderChatHistorySidebar({ announceSearch: true });
        const allChip = typeof bar.querySelector === "function"
          ? bar.querySelector('.chat-tag-filter-chip[data-tag-filter="__all__"]')
          : null;
        if (allChip && typeof allChip.focus === "function") {
          allChip.focus();
        }
      }
    });
    return btn;
  };

  bar.appendChild(makeChip("All", "__all__", filterSet.size === 0));
  bar.appendChild(makeChip("Untagged", untaggedKey, filterSet.has(untaggedKey)));
  for (let i = 0; i < sortedTags.length; i++) {
    const tag = sortedTags[i];
    bar.appendChild(makeChip(tag, tag, filterSet.has(tag)));
  }
  _lastTagFilterBarEl = bar;
  _lastTagFilterStructSig = structureSignature;
  _lastTagFilterFullSig = fullSignature;

  if (wasFocusedInBar && typeof bar.querySelectorAll === "function") {
    const recreatedChips = Array.from(bar.querySelectorAll(".chat-tag-filter-chip"));
    const matchingChip = focusedFilterKey
      ? recreatedChips.find((el) => el && el.dataset && el.dataset.tagFilter === focusedFilterKey)
      : null;
    const fallbackChip = recreatedChips.find((el) => el && el.dataset && el.dataset.tagFilter === "__all__") || null;
    const targetChip = matchingChip || fallbackChip;
    if (targetChip && typeof targetChip.focus === "function") {
      targetChip.focus();
    }
  }
}

export function closeChatTagPopover(options) {
  if (typeof activeTagPopover === "undefined") return;
  const restoreFocus = Boolean(options && options.restoreFocus);
  const anchorToFocus = restoreFocus && typeof activeTagPopoverAnchor !== "undefined" ? activeTagPopoverAnchor : null;
  if (activeTagPopover) {
    activeTagPopover.remove();
    activeTagPopover = null;
  }
  if (typeof activeTagPopoverAnchor !== "undefined" && activeTagPopoverAnchor) {
    activeTagPopoverAnchor.setAttribute("aria-expanded", "false");
    activeTagPopoverAnchor.classList.remove("is-open");
    activeTagPopoverAnchor = null;
  }
  if (typeof activeTagPopoverRow !== "undefined" && activeTagPopoverRow) {
    activeTagPopoverRow.classList.remove("menu-open");
    activeTagPopoverRow = null;
  }
  if (typeof activeTagPopoverSessionId !== "undefined") {
    activeTagPopoverSessionId = null;
  }
  if (restoreFocus) {
    let targetToFocus =
      anchorToFocus && anchorToFocus.isConnected && typeof anchorToFocus.focus === "function"
        ? anchorToFocus
        : null;
    if (!targetToFocus && typeof document !== "undefined" && typeof document.getElementById === "function") {
      const headerTagsBtn = document.getElementById("btn-chat-header-tags");
      if (
        headerTagsBtn &&
        headerTagsBtn.isConnected &&
        (!headerTagsBtn.classList || !headerTagsBtn.classList.contains("hidden")) &&
        !headerTagsBtn.disabled &&
        typeof headerTagsBtn.focus === "function"
      ) {
        targetToFocus = headerTagsBtn;
      } else {
        const searchInput = document.getElementById("chat-history-search");
        if (
          searchInput &&
          searchInput.isConnected &&
          !searchInput.disabled &&
          typeof searchInput.focus === "function"
        ) {
          targetToFocus = searchInput;
        }
      }
    }
    if (targetToFocus) {
      try {
        targetToFocus.focus();
      } catch { /* ignore */ }
    }
  }
}

export function positionChatTagPopover(popoverEl, triggerEl) {
  if (!popoverEl || !triggerEl || typeof triggerEl.getBoundingClientRect !== "function") return;
  const rect = triggerEl.getBoundingClientRect();
  const popRect = popoverEl.getBoundingClientRect();
  const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
  const vh = typeof window !== "undefined" ? window.innerHeight : 720;
  let left = rect.left;
  let top = rect.bottom + 6;
  if (left + popRect.width > vw - 8) {
    left = Math.max(8, vw - popRect.width - 8);
  }
  if (top + popRect.height > vh - 8) {
    top = Math.max(8, rect.top - popRect.height - 6);
  }
  popoverEl.style.left = `${Math.round(left)}px`;
  popoverEl.style.top = `${Math.round(top)}px`;
}

export function openChatTagPopover(sessionId, triggerBtn, rowEl) {
  const wasSame = Boolean(
    activeTagPopover &&
    activeTagPopoverSessionId === sessionId &&
    activeTagPopoverAnchor === triggerBtn
  );
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  } else {
    closeChatTagPopover();
  }
  if (wasSame) return;

  const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return;

  const popover = document.createElement("div");
  popover.id = "chat-tag-editor-popover";
  popover.className = "chat-tag-popover";
  popover.setAttribute("role", "dialog");
  popover.setAttribute("aria-label", `Manage tags for ${session.title || "conversation"}`);

  const pillsWrap = document.createElement("div");
  pillsWrap.className = "chat-tag-popover-pills";

  const input = document.createElement("input");
  input.type = "text";
  input.className = "chat-tag-input";
  input.placeholder = "Add tag...";
  input.setAttribute("aria-label", "Add tag");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", "chat-tag-suggestions-listbox");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("autocomplete", "off");
  input.setAttribute("spellcheck", "false");
  input.maxLength = CHAT_TAG_MAX_LEN;

  const suggestionsWrap = document.createElement("div");
  suggestionsWrap.className = "chat-tag-suggestions";
  const suggestionsHeader = document.createElement("div");
  suggestionsHeader.className = "chat-tag-suggestions-header";
  suggestionsHeader.textContent = "Suggestions";
  const suggestionsList = document.createElement("div");
  suggestionsList.id = "chat-tag-suggestions-listbox";
  suggestionsList.className = "chat-tag-suggestions-list";
  suggestionsList.setAttribute("role", "listbox");
  suggestionsList.setAttribute("aria-label", "Tag suggestions");
  suggestionsWrap.appendChild(suggestionsHeader);
  suggestionsWrap.appendChild(suggestionsList);

  popover.appendChild(pillsWrap);
  popover.appendChild(input);
  popover.appendChild(suggestionsWrap);

  let highlightedIndex = -1;
  let currentSuggestions = [];

  const renderPopoverContents = () => {
    const liveSession = Array.isArray(chatSessions)
      ? chatSessions.find((s) => s && s.id === sessionId)
      : session;
    const sessionTags = normalizeChatTags(liveSession ? liveSession.tags : []);

    pillsWrap.textContent = "";
    if (sessionTags.length === 0) {
      const emptyEl = document.createElement("span");
      emptyEl.className = "chat-tag-popover-empty";
      emptyEl.textContent = "No tags yet";
      pillsWrap.appendChild(emptyEl);
    } else {
      for (let i = 0; i < sessionTags.length; i++) {
        const tag = sessionTags[i];
        const pill = document.createElement("span");
        pill.className = "chat-tag-pill";
        const textSpan = document.createElement("span");
        textSpan.className = "chat-tag-pill-text";
        textSpan.textContent = tag;
        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "chat-tag-pill-remove";
        removeBtn.setAttribute("aria-label", `Remove ${tag} tag`);
        removeBtn.textContent = "×";
        removeBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          removeTagFromChatSession(sessionId, tag);
          renderPopoverContents();
          input.focus();
        });
        pill.appendChild(textSpan);
        pill.appendChild(removeBtn);
        pillsWrap.appendChild(pill);
      }
    }

    const typedSlug = normalizeChatTag(input.value);
    const existingTags = getAllSavedChatTags().filter(
      (t) => !sessionTags.includes(t) && (!typedSlug || t.includes(typedSlug))
    );
    const options = existingTags.map((t) => ({ tag: t, isCreate: false }));
    if (typedSlug && !sessionTags.includes(typedSlug) && !existingTags.includes(typedSlug)) {
      options.unshift({ tag: typedSlug, isCreate: true });
    }
    currentSuggestions = options.slice(0, 8);
    if (highlightedIndex >= currentSuggestions.length) {
      highlightedIndex = currentSuggestions.length > 0 ? 0 : -1;
    }

    suggestionsList.textContent = "";
    if (currentSuggestions.length === 0) {
      suggestionsWrap.classList.add("hidden");
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    } else {
      suggestionsWrap.classList.remove("hidden");
      input.setAttribute("aria-expanded", "true");
      let activeOptionId = "";
      for (let i = 0; i < currentSuggestions.length; i++) {
        const opt = currentSuggestions[i];
        const btn = document.createElement("button");
        const optionId = `chat-tag-suggestion-option-${i}`;
        btn.id = optionId;
        btn.type = "button";
        btn.className = `chat-tag-suggestion-item${i === highlightedIndex ? " is-highlighted" : ""}`;
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", i === highlightedIndex ? "true" : "false");
        btn.dataset.tagValue = opt.tag;
        if (i === highlightedIndex) {
          activeOptionId = optionId;
        }
        const nameSpan = document.createElement("span");
        nameSpan.textContent = opt.isCreate ? `Create "${opt.tag}"` : opt.tag;
        const actionSpan = document.createElement("span");
        actionSpan.className = "chat-tag-suggestion-action";
        actionSpan.textContent = "+ add";
        btn.appendChild(nameSpan);
        btn.appendChild(actionSpan);
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          addTagToChatSession(sessionId, opt.tag);
          input.value = "";
          highlightedIndex = -1;
          renderPopoverContents();
          input.focus();
        });
        suggestionsList.appendChild(btn);
      }
      if (activeOptionId) {
        input.setAttribute("aria-activedescendant", activeOptionId);
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }
    const anchorEl =
      typeof activeTagPopoverAnchor !== "undefined" && activeTagPopoverAnchor && activeTagPopoverAnchor.isConnected
        ? activeTagPopoverAnchor
        : triggerBtn;
    positionChatTagPopover(popover, anchorEl);
  };

  popover.addEventListener("click", (e) => e.stopPropagation());
  popover.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeChatTagPopover({ restoreFocus: true });
    }
  });

  input.addEventListener("input", () => {
    highlightedIndex = -1;
    renderPopoverContents();
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        highlightedIndex = (highlightedIndex + 1) % currentSuggestions.length;
        renderPopoverContents();
      }
    } else if (e.key === "ArrowUp") {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        highlightedIndex = (highlightedIndex - 1 + currentSuggestions.length) % currentSuggestions.length;
        renderPopoverContents();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      const targetTag =
        highlightedIndex >= 0 && currentSuggestions[highlightedIndex]
          ? currentSuggestions[highlightedIndex].tag
          : input.value;
      const res = addTagToChatSession(sessionId, targetTag);
      if (res.added || res.reason === "duplicate") {
        input.value = "";
        highlightedIndex = -1;
        renderPopoverContents();
      }
    } else if (e.key === "Backspace" && !input.value) {
      const liveSession = Array.isArray(chatSessions)
        ? chatSessions.find((s) => s && s.id === sessionId)
        : session;
      const tags = normalizeChatTags(liveSession ? liveSession.tags : []);
      if (tags.length > 0) {
        removeTagFromChatSession(sessionId, tags[tags.length - 1]);
        renderPopoverContents();
      }
    }
  });

  document.body.appendChild(popover);
  activeTagPopover = popover;
  activeTagPopoverSessionId = sessionId;
  activeTagPopoverAnchor = triggerBtn || null;
  activeTagPopoverRow = rowEl || null;
  if (rowEl) {
    rowEl.classList.add("menu-open");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", "true");
    triggerBtn.classList.add("is-open");
  }
  renderPopoverContents();
  input.focus();
}

export function matchesChatSearch(session, query, selectedTagFilters) {
  if (!session || typeof session !== "object") return false;
  const _normTag = (raw) => {
    if (typeof raw !== "string") return "";
    let s = raw.trim().toLowerCase().replace(/\s+/g, "-").replace(/[^a-z0-9._-]/g, "").replace(/-{2,}/g, "-").replace(/^-+|-+$/g, "");
    if (s.length > 32) s = s.slice(0, 32).replace(/-+$/g, "");
    return s;
  };
  const sessionTags = typeof normalizeChatTags === "function"
    ? normalizeChatTags(session.tags)
    : (Array.isArray(session.tags) ? Array.from(new Set(session.tags.map(_normTag).filter(Boolean))).slice(0, 20) : []);

  const filterSet =
    selectedTagFilters instanceof Set
      ? selectedTagFilters
      : (typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set
          ? activeChatTagFilters
          : null);
  const untaggedKey = typeof CHAT_TAG_UNTAGGED_FILTER === "string" ? CHAT_TAG_UNTAGGED_FILTER : "__untagged__";

  if (filterSet && filterSet.size > 0) {
    const wantsUntagged = filterSet.has(untaggedKey);
    const matchesUntagged = wantsUntagged && sessionTags.length === 0;
    let matchesSelectedTag = false;
    for (const fTag of filterSet) {
      if (fTag === untaggedKey) continue;
      if (sessionTags.includes(fTag)) {
        matchesSelectedTag = true;
        break;
      }
    }
    if (!matchesUntagged && !matchesSelectedTag) {
      return false;
    }
  }

  let parsed;
  if (typeof parseChatSearchQuery === "function") {
    parsed = parseChatSearchQuery(query);
  } else {
    const rawQ = String(query || "").trim();
    const tagTokens = [];
    const textParts = [];
    let untaggedOnly = false;
    if (rawQ) {
      for (const tok of rawQ.split(/\s+/)) {
        if (/^tag:/i.test(tok)) {
          const val = tok.slice(4);
          if (val.trim().toLowerCase() === "untagged") {
            untaggedOnly = true;
          } else {
            const slug = _normTag(val);
            if (slug && !tagTokens.includes(slug)) tagTokens.push(slug);
          }
        } else if (tok) {
          textParts.push(tok);
        }
      }
    }
    parsed = { tagTokens, untaggedOnly, textQuery: textParts.join(" ").trim() };
  }

  if (parsed.untaggedOnly && sessionTags.length > 0) {
    return false;
  }
  if (parsed.tagTokens.length > 0) {
    for (let i = 0; i < parsed.tagTokens.length; i++) {
      if (!sessionTags.includes(parsed.tagTokens[i])) {
        return false;
      }
    }
  }

  const q = parsed.textQuery.toLowerCase();
  if (!q) return true;
  if (typeof getSessionSearchCache === "function") {
    const cache = getSessionSearchCache(session);
    if (cache.titleLower && cache.titleLower.includes(q)) return true;
    return Boolean(cache.bodyLower && cache.bodyLower.includes(q));
  }
  if (typeof session.title === "string" && session.title.toLowerCase().includes(q)) {
    return true;
  }
  if (Array.isArray(session.messages)) {
    return session.messages.some((m) => m && typeof m.text === "string" && m.text.toLowerCase().includes(q));
  }
  if (typeof session.searchText === "string" && session.searchText.length > 0) {
    return session.searchText.toLowerCase().includes(q);
  }
  return false;
}

export function getChatSearchSnippet(session, query, maxLen = 76) {
  const textPart = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(query).textQuery
    : String(query || "").replace(/(?:^|\s)tag:\S+/gi, " ").trim();
  const q = textPart.toLowerCase();
  if (!q || !session || typeof session !== "object") return "";
  const limit = Number.isFinite(maxLen) && maxLen >= 16 ? Math.floor(maxLen) : 76;

  if (typeof getSessionSearchCache === "function" && typeof extractSnippetFromNormalizedText === "function") {
    const cache = getSessionSearchCache(session);
    return extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, q, limit);
  }

  let sourceText = "";
  if (Array.isArray(session.messages)) {
    for (let i = 0; i < session.messages.length; i++) {
      const m = session.messages[i];
      if (!m || typeof m.text !== "string") continue;
      const normalized = m.text
        .replace(/data:[a-zA-Z0-9.+/-]+;base64,[A-Za-z0-9+/=\s]+/gi, " ")
        .replace(/\s+/g, " ")
        .trim();
      if (normalized && normalized.toLowerCase().includes(q)) {
        sourceText = normalized;
        break;
      }
    }
  } else if (typeof session.searchText === "string" && session.searchText.length > 0) {
    const normalized = session.searchText.replace(/\s+/g, " ").trim();
    if (normalized.toLowerCase().includes(q)) {
      sourceText = normalized;
    }
  }

  if (!sourceText) return "";
  const idx = sourceText.toLowerCase().indexOf(q);
  if (idx === -1) return "";

  const contextBefore = Math.max(12, Math.floor((limit - q.length) / 3));
  let start = Math.max(0, idx - contextBefore);
  let end = Math.min(sourceText.length, start + limit);
  if (end - start < limit && start > 0) {
    start = Math.max(0, end - limit);
  }
  if (start > 0) {
    const nextSpace = sourceText.indexOf(" ", start);
    if (nextSpace !== -1 && nextSpace < idx && nextSpace - start <= 10) {
      start = nextSpace + 1;
    }
  }

  let excerpt = sourceText.slice(start, end).trim();
  if (start > 0) excerpt = `...${excerpt}`;
  if (end < sourceText.length) excerpt = `${excerpt}...`;
  return excerpt;
}

export function renderSearchSnippetHtml(snippet, query) {
  const text = String(snippet || "");
  if (!text) return "";
  const q = String(query || "").trim();
  if (!q) return escapeHtml(text);
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return escapeHtml(text);
  const before = escapeHtml(text.slice(0, idx));
  const match = escapeHtml(text.slice(idx, idx + q.length));
  const after = escapeHtml(text.slice(idx + q.length));
  return `${before}<strong class="chat-history-snippet-match">${match}</strong>${after}`;
}

export function togglePinChatSession(id, e) {
  e?.stopPropagation();
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  const session = chatSessions.find(s => s.id === id);
  if (!session) return;
  session.pinned = !session.pinned;
  saveChatSessions(session.id);
  renderChatHistorySidebar();
  showToast(session.pinned ? "Conversation pinned" : "Conversation unpinned", "info");
}

export const AUTO_TITLE_ENABLED_KEY = "hugur_auto_title_enabled";
export const TITLE_GENERATION_MODEL_KEY = "hugur_title_model";
export const _titleRegeneratingSessions = new Set();

export function isAutoTitleEnabled() {
  try {
    return localStorage.getItem(AUTO_TITLE_ENABLED_KEY) !== "false";
  } catch {
    return true;
  }
}

export function setAutoTitleEnabled(enabled) {
  const val = Boolean(enabled);
  try {
    localStorage.setItem(AUTO_TITLE_ENABLED_KEY, val ? "true" : "false");
  } catch { /* ignore */ }
  const chkSettings = document.getElementById("setting-auto-generate-titles");
  if (chkSettings && chkSettings.checked !== val) {
    chkSettings.checked = val;
  }
}

export function getTitleGenerationModel() {
  try {
    return String(localStorage.getItem(TITLE_GENERATION_MODEL_KEY) || "").trim();
  } catch {
    return "";
  }
}

export function setTitleGenerationModel(modelName) {
  const clean = String(modelName || "").trim();
  try {
    if (clean) {
      localStorage.setItem(TITLE_GENERATION_MODEL_KEY, clean);
    } else {
      localStorage.removeItem(TITLE_GENERATION_MODEL_KEY);
    }
  } catch { /* ignore */ }
  ["select-chat-title-model", "setting-title-generation-model"].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    if (clean && !Array.from(sel.options || []).some((opt) => opt.value === clean)) {
      const opt = document.createElement("option");
      opt.value = clean;
      opt.textContent = clean;
      sel.appendChild(opt);
    }
    sel.value = clean;
  });
}

export function populateTitleGenerationModelSelectors(models) {
  const savedModel = getTitleGenerationModel();
  const isOffline = Boolean(typeof toggleInternet !== "undefined" && toggleInternet && !toggleInternet.checked);
  const loadedAvailableModels = getLoadedFeatureModule("hardware_fit")?.availableModels;
  const localModels = Array.isArray(models) ? models : (Array.isArray(loadedAvailableModels) ? loadedAvailableModels : []);
  const cloudModels = !isOffline && Array.isArray(configuredCloudModels) ? configuredCloudModels : [];

  [
    { id: "select-chat-title-model", autoLabel: "Auto (Active Model)" },
    { id: "setting-title-generation-model", autoLabel: "Auto (Active / Loaded Model)" },
  ].forEach(({ id, autoLabel }) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    sel.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = autoLabel;
    sel.appendChild(autoOpt);

    const seen = new Set([""]);
    localModels.forEach((m) => {
      const name = String(m && typeof m === "object" ? (m.name || "") : (m || "")).trim();
      if (!name || seen.has(name)) return;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
    });

    cloudModels.forEach((cm) => {
      const name = String(cm && cm.model_name ? cm.model_name : "").trim();
      if (!name || seen.has(name)) return;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = `${name} (Cloud)`;
      sel.appendChild(opt);
    });

    if (savedModel && !seen.has(savedModel)) {
      const customOpt = document.createElement("option");
      customOpt.value = savedModel;
      customOpt.textContent = savedModel;
      sel.appendChild(customOpt);
    }
    sel.value = savedModel;
  });
}

export function buildHeuristicChatTitle(text, maxLen = 60, fallback = "Conversation") {
  const raw = String(text || "").trim();
  if (!raw) return fallback;
  const boilerplateRe = /^(?:traceback\s*\(most recent call last\):?|file\s+["']|at\s+\S+\s*\(|caused by:|during handling of the above exception|the above exception was the direct cause|[-=]{3,}\s*$)/i;
  const errorLineRe = /^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Failure|Fault)|Error|Fatal|Panic|AssertionError|TypeError|KeyError|ValueError|RuntimeError)\b/i;

  const prose = raw.replace(/```[\s\S]*?```/g, " ");
  const rawLines = raw.split(/\r?\n/).map((ln) => ln.trim()).filter((ln) => ln && !ln.startsWith("```"));
  const startsWithTrace = rawLines.length > 0 && boilerplateRe.test(rawLines[0]);
  const proseLines = prose.split(/\r?\n/).map((ln) => ln.trim()).filter((ln) => ln && !boilerplateRe.test(ln));

  let candidate;
  if (proseLines.length > 0 && !startsWithTrace) {
    candidate = proseLines[0];
    if (candidate.length < 8 && proseLines.length > 1) {
      candidate = `${candidate} ${proseLines[1]}`;
    }
  } else {
    const errLine = [...rawLines].reverse().find((ln) => errorLineRe.test(ln));
    if (errLine) {
      candidate = errLine;
    } else {
      const nonBp = rawLines.filter((ln) => !boilerplateRe.test(ln));
      candidate = nonBp[0] || rawLines[0] || "";
    }
  }

  candidate = Array.from(candidate, (ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || code === 0x7f ? " " : ch;
  })
    .join("")
    .replace(/\s+/g, " ")
    .replace(/^[/#*\->`\s"'\u201c\u201d]+/, "")
    .replace(/["'`\u201c\u201d]+$/, "")
    .replace(/\s+/g, " ")
    .trim();

  if (!candidate) return fallback;
  if (candidate.length <= maxLen) return candidate;
  const limit = Math.max(4, maxLen - 3);
  let cut = candidate.slice(0, limit).trimEnd();
  const lastSpace = cut.lastIndexOf(" ");
  if (lastSpace >= Math.max(8, Math.floor(limit / 2))) {
    cut = cut.slice(0, lastSpace).replace(/[ ,;:-]+$/, "");
  }
  return `${cut}...`;
}

export function setSessionTitleRegeneratingState(sessionId, isLoading, triggerEl = null) {
  if (isLoading) {
    _titleRegeneratingSessions.add(sessionId);
  } else {
    _titleRegeneratingSessions.delete(sessionId);
  }
  const headerBtn = document.getElementById("btn-regenerate-chat-title");
  if (headerBtn && sessionId === activeSessionId) {
    headerBtn.classList.toggle("is-loading", Boolean(isLoading));
    headerBtn.disabled = Boolean(isLoading);
    headerBtn.setAttribute("aria-busy", isLoading ? "true" : "false");
  }
  if (triggerEl && triggerEl !== headerBtn && triggerEl.classList) {
    triggerEl.classList.toggle("is-loading", Boolean(isLoading));
    triggerEl.disabled = Boolean(isLoading);
    triggerEl.setAttribute("aria-busy", isLoading ? "true" : "false");
  }
  if (typeof chatHistoryList !== "undefined" && chatHistoryList && typeof chatHistoryList.querySelectorAll === "function") {
    const rows = Array.from(chatHistoryList.querySelectorAll(".chat-history-item"));
    const matchingRow = rows.find((el) => el.dataset?.sessionId === sessionId);
    const rowBtn = matchingRow ? matchingRow.querySelector(".btn-regenerate-title-session") : null;
    if (rowBtn) {
      rowBtn.classList.toggle("is-loading", Boolean(isLoading));
      rowBtn.disabled = Boolean(isLoading);
      rowBtn.setAttribute("aria-busy", isLoading ? "true" : "false");
    }
  }
}

export async function requestSessionTitleGeneration(sessionId, options = {}) {
  const force = Boolean(options && options.force);
  const triggerEl = options && options.triggerEl ? options.triggerEl : null;
  const session = chatSessions.find((s) => s.id === sessionId);
  if (!session) return null;

  if (!force && (!isAutoTitleEnabled() || session.titleEdited || session.ephemeral)) {
    return null;
  }

  const rawMsgs = Array.isArray(session.messages) ? session.messages : [];
  const compactMessages = rawMsgs
    .filter((m) => m && (m.role === "user" || m.role === "assistant") && String(m.text || m.content || "").trim())
    .slice(0, 6)
    .map((m) => ({
      role: m.role,
      text: String(m.text || m.content || ""),
    }));

  if (!compactMessages.some((m) => m.role === "user")) {
    if (force && typeof showToast === "function") {
      showToast("Send a message first to generate a title.", "info", "Regenerate Title");
    }
    return null;
  }

  session._titleGenSeq = (session._titleGenSeq || 0) + 1;
  const reqSeq = session._titleGenSeq;
  if (!force) {
    session._autoTitleRequested = true;
  }

  if (force) {
    setSessionTitleRegeneratingState(session.id, true, triggerEl);
  }

  try {
    const res = await fetch(`${API_BASE}/api/chat/title`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: session.id,
        messages: compactMessages,
        model: getTitleGenerationModel(),
        active_model: String(getLoadedFeatureModule("hardware_fit")?.activeModel || ""),
        force,
        ephemeral: Boolean(session.ephemeral),
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }

    const latestSession = chatSessions.find((s) => s.id === sessionId);
    if (!latestSession) return null;
    if (latestSession._titleGenSeq !== reqSeq) {
      return null;
    }
    if (!force && (latestSession.titleEdited || data.skipped_edited)) {
      return null;
    }

    const nextTitle = String(data.title || "").trim();
    if (nextTitle) {
      latestSession.title = nextTitle;
      if (force) {
        latestSession.titleEdited = false;
      }
      latestSession.updatedAt = new Date().toISOString();
      if (typeof currentChatTitle !== "undefined" && currentChatTitle && latestSession.id === activeSessionId) {
        currentChatTitle.textContent = latestSession.title;
      }
      if (!latestSession.ephemeral) {
        saveChatSessions(latestSession.id);
      }
      renderChatHistorySidebar();
      if (force && typeof announceChatHistorySearchStatus === "function") {
        announceChatHistorySearchStatus(`Conversation title updated to ${latestSession.title}`);
      }
    }
    return data;
  } catch {
    const latestSession = chatSessions.find((s) => s.id === sessionId);
    if (latestSession && latestSession._titleGenSeq === reqSeq && (force || !latestSession.titleEdited)) {
      const firstUser = compactMessages.find((m) => m.role === "user");
      if (firstUser && (force || latestSession.title === "New Conversation" || latestSession.title === "Temporary Chat")) {
        const fallbackTitle = buildHeuristicChatTitle(firstUser.text, 60, "Conversation");
        latestSession.title = fallbackTitle;
        if (typeof currentChatTitle !== "undefined" && currentChatTitle && latestSession.id === activeSessionId) {
          currentChatTitle.textContent = fallbackTitle;
        }
        if (!latestSession.ephemeral) {
          saveChatSessions(latestSession.id);
        }
        renderChatHistorySidebar();
      }
    }
    return null;
  } finally {
    if (force) {
      setSessionTitleRegeneratingState(sessionId, false, triggerEl);
    }
  }
}

export function renameChatSession(id, rawTitle) {
  const session = chatSessions.find(s => s.id === id);
  if (!session) return false;
  const trimmed = (rawTitle || "").trim();
  if (!trimmed) return false;
  session.title = trimmed;
  session.titleEdited = true;
  session._titleGenSeq = (session._titleGenSeq || 0) + 1;
  if (typeof invalidateSessionSearchCache === "function") {
    invalidateSessionSearchCache(session);
  }
  if (currentChatTitle && session.id === activeSessionId) {
    currentChatTitle.textContent = session.title;
  }
  saveChatSessions(session.id);
  renderChatHistorySidebar();
  return true;
}


export function getSidebarRenameReturnSelector(sessionId) {
  const active = document.activeElement;
  if (active && typeof active.closest === "function") {
    const row = active.closest(".chat-history-item");
    if (row && row.dataset?.sessionId === sessionId) {
      if (active.matches(".btn-rename-session") || active.closest(".btn-rename-session")) {
        return ".btn-rename-session";
      }
      if (active.matches(".chat-history-select-btn") || active.closest(".chat-history-select-btn")) {
        return ".chat-history-select-btn";
      }
    }
  }
  return ".chat-history-select-btn";
}

export function restoreSidebarRenameFocus(sessionId, preferredSelector = null) {
  if (chatHistoryList && typeof chatHistoryList.querySelectorAll === "function") {
    const rows = Array.from(chatHistoryList.querySelectorAll(".chat-history-item"));
    const matchingRow = rows.find((el) => el.dataset?.sessionId === sessionId);
    if (matchingRow) {
      const target =
        (preferredSelector && matchingRow.querySelector(preferredSelector)) ||
        matchingRow.querySelector(".btn-rename-session") ||
        matchingRow.querySelector(".chat-history-select-btn");
      if (target && typeof target.focus === "function") {
        target.focus();
        return;
      }
    }
  }
  if (
    typeof chatHistorySearchInput !== "undefined" &&
    chatHistorySearchInput &&
    chatHistorySearchInput.isConnected &&
    !chatHistorySearchInput.disabled &&
    typeof chatHistorySearchInput.focus === "function"
  ) {
    chatHistorySearchInput.focus();
    return;
  }
  if (
    typeof btnNewChat !== "undefined" &&
    btnNewChat &&
    btnNewChat.isConnected &&
    !btnNewChat.disabled &&
    typeof btnNewChat.focus === "function"
  ) {
    btnNewChat.focus();
  }
}

export function startSidebarRename(sessionId, returnSelector = null) {
  closeAllChatExportMenus();
  const session = chatSessions.find(s => s.id === sessionId);
  if (!session) return;
  editingSessionReturnSelector = returnSelector || getSidebarRenameReturnSelector(sessionId);
  __set_editingSessionId(sessionId);
  renderChatHistorySidebar();
  const input = chatHistoryList?.querySelector(".chat-history-rename-input");
  if (input) {
    input.focus();
    input.select();
  }
}

export function startHeaderTitleRename() {
  if (!currentChatTitle || !chatSessionIndicator) return;
  if (chatSessionIndicator.querySelector(".current-chat-title-input")) return;
  const session = chatSessions.find(s => s.id === activeSessionId);
  if (!session) return;

  closeAllChatExportMenus();
  const originalTitle = session.title || "New Conversation";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "current-chat-title-input";
  input.value = originalTitle;
  input.setAttribute("aria-label", "Edit current conversation title");
  input.maxLength = 120;

  const btnRegenHeader = document.getElementById("btn-regenerate-chat-title");
  currentChatTitle.classList.add("hidden");
  if (btnRegenHeader) btnRegenHeader.classList.add("hidden");
  chatSessionIndicator.appendChild(input);
  input.focus();
  input.select();

  let finished = false;
  const cleanup = (restoreFocus = false) => {
    if (input.parentNode) input.remove();
    currentChatTitle.classList.remove("hidden");
    if (btnRegenHeader) btnRegenHeader.classList.remove("hidden");
    if (restoreFocus) currentChatTitle.focus();
  };
  const commit = (restoreFocus = false) => {
    if (finished) return;
    finished = true;
    const next = input.value.trim();
    cleanup(false);
    if (next && next !== originalTitle) {
      renameChatSession(session.id, next);
      showToast("Conversation renamed", "info");
    } else if (next) {
      session.titleEdited = true;
      saveChatSessions(session.id);
    }
    if (restoreFocus && currentChatTitle.isConnected) {
      currentChatTitle.focus();
    }
  };
  const cancel = () => {
    if (finished) return;
    finished = true;
    cleanup(true);
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      commit(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      cancel();
    }
  });
  input.addEventListener("blur", () => commit(false));
}

export function sanitizeExportFilename(rawName, fallback = "hugur-chat") {
  let cleaned = Array.from(String(rawName || ""), (ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || code === 0x7f ? "" : ch;
  })
    .join("")
    .replace(/[/\\<>:"|?*]+/g, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^[.\-\s]+|[.\-\s]+$/g, "");
  if (cleaned.length > 64) {
    cleaned = cleaned.substring(0, 64).replace(/[.-]+$/, "");
  }
  return cleaned || fallback;
}

export function stripBase64ImagesFromMarkdown(text) {
  if (typeof text !== "string") return "";
  return text
    .replace(/!\[([^\]]*)\]\(data:image\/[^)]+\)/gi, (_m, alt) => `[Image omitted${alt ? `: ${alt}` : ""}]`)
    .replace(/data:image\/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+/gi, "[image data omitted]");
}

export function formatSessionAsMarkdown(session) {
  const title = session.title || "New Conversation";
  const lines = [
    `# ${title}`,
    "",
    `- **Session ID:** ${session.id || ""}`,
    `- **Created:** ${session.createdAt || "Unknown"}`,
    `- **Updated:** ${session.updatedAt || "Unknown"}`,
    `- **Pinned:** ${session.pinned ? "Yes" : "No"}`,
    "",
    "---",
    ""
  ];

  const messages = Array.isArray(session.messages) ? session.messages : [];
  if (messages.length === 0) {
    lines.push("_No messages in this conversation._", "");
    return lines.join("\n");
  }

  messages.forEach(msg => {
    if (!msg || typeof msg !== "object") return;
    const roleLabel = msg.role === "user" ? "User" : (msg.role === "assistant" ? "Assistant" : String(msg.role || "Message"));
    const ts = msg.timestamp ? ` (${msg.timestamp})` : "";
    lines.push(`## ${roleLabel}${ts}`, "");

    if (msg.is_image) {
      const caption = stripBase64ImagesFromMarkdown(msg.text || "").trim();
      const fileLabel = msg.filename ? `: ${msg.filename}` : "";
      lines.push(`_[Generated image${fileLabel} — binary image data omitted]_`);
      if (caption) lines.push("", caption);
    } else {
      const body = stripBase64ImagesFromMarkdown(msg.text || "").trim();
      lines.push(body || "_(empty message)_");
    }

    if (Array.isArray(msg.attachments) && msg.attachments.length > 0) {
      const names = msg.attachments
        .map(att => (att && (att.name || att.filename)) || "attachment")
        .filter(Boolean);
      if (names.length > 0) {
        lines.push("", `_Attachments: ${names.join(", ")}_`);
      }
    }

    lines.push("");
  });

  return lines.join("\n");
}

export function formatSessionAsJson(session) {
  const payload = {
    id: session.id,
    title: session.title || "New Conversation",
    createdAt: session.createdAt || null,
    updatedAt: session.updatedAt || null,
    pinned: Boolean(session.pinned),
    titleEdited: Boolean(session.titleEdited),
    archived: Boolean(session.archived),
    archivedAt: session.archived ? (session.archivedAt || null) : null,
    folderId:
      session && typeof session.folderId === "string" && session.folderId.trim()
        ? session.folderId.trim()
        : null,
    tags: typeof normalizeChatTags === "function" ? normalizeChatTags(session.tags) : [],
    exportedAt: new Date().toISOString(),
    messages: Array.isArray(session.messages) ? session.messages : []
  };
  return JSON.stringify(payload, null, 2);
}

export function formatAllSessionsAsJson(sessions, folders) {
  const sessionList = Array.isArray(sessions)
    ? sessions.map((s) => {
        const clean = s && typeof s === "object" ? { ...s } : {};
        delete clean._searchCache;
        delete clean._messagesLoaded;
        clean.folderId =
          s && typeof s.folderId === "string" && s.folderId.trim()
            ? s.folderId.trim()
            : null;
        clean.tags = typeof normalizeChatTags === "function" ? normalizeChatTags(s && s.tags) : [];
        return clean;
      })
    : [];
  const folderList = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const payload = {
    version: 2,
    exportedAt: new Date().toISOString(),
    folderCount: folderList.length,
    sessionCount: sessionList.length,
    folders: folderList,
    sessions: sessionList
  };
  return JSON.stringify(payload, null, 2);
}

export function formatFolderAsJson(folder, allFolders, allSessions) {
  const folderList = Array.isArray(allFolders)
    ? allFolders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const sessionList = Array.isArray(allSessions)
    ? allSessions
    : (typeof chatSessions !== "undefined" && Array.isArray(chatSessions) ? chatSessions : []);
  const targetId = folder && folder.id ? folder.id : null;
  const subtreeIds = new Set();
  if (targetId) {
    subtreeIds.add(targetId);
    let added = true;
    while (added) {
      added = false;
      for (const f of folderList) {
        if (f && f.id && !subtreeIds.has(f.id) && f.parentId && subtreeIds.has(f.parentId)) {
          subtreeIds.add(f.id);
          added = true;
        }
      }
    }
  }
  const exportedFolders = folderList.filter((f) => f && subtreeIds.has(f.id));
  const exportedSessions = sessionList
    .filter((s) => s && s.folderId && subtreeIds.has(s.folderId))
    .map((s) => {
      const clean = s && typeof s === "object" ? { ...s } : {};
      delete clean._searchCache;
      delete clean._messagesLoaded;
      clean.folderId = s.folderId || null;
      clean.tags = typeof normalizeChatTags === "function" ? normalizeChatTags(s.tags) : [];
      return clean;
    });
  const payload = {
    version: 2,
    exportedAt: new Date().toISOString(),
    exportedFolderId: targetId,
    exportedFolderName: (folder && folder.name) || "Folder",
    folderCount: exportedFolders.length,
    sessionCount: exportedSessions.length,
    folders: exportedFolders,
    sessions: exportedSessions,
  };
  return JSON.stringify(payload, null, 2);
}

export function triggerBlobDownload(content, filename, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const a = document.createElement("a");
  const url = URL.createObjectURL(blob);
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

export async function exportChatSession(sessionId, format = "md") {
  await ensureChatHistoryReady();
  const session = chatSessions.find(s => s.id === sessionId);
  if (!session) {
    showToast("No conversation selected to export.", "info");
    return;
  }
  await ensureSessionMessagesLoaded(session);
  const baseName = sanitizeExportFilename(session.title, "hugur-chat");
  if (format === "json") {
    const jsonText = formatSessionAsJson(session);
    (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, `${baseName}.json`, "application/json;charset=utf-8");
    showToast(`Exported "${session.title || "Conversation"}" as JSON`, "success");
  } else {
    const mdText = formatSessionAsMarkdown(session);
    (globalThis.triggerBlobDownload || triggerBlobDownload)(mdText, `${baseName}.md`, "text/markdown;charset=utf-8");
    showToast(`Exported "${session.title || "Conversation"}" as Markdown`, "success");
  }
}

export async function exportAllChatSessions() {
  await ensureChatHistoryReady();
  const savedSessions = Array.isArray(chatSessions) ? chatSessions.filter((s) => s && !s.ephemeral) : [];
  if (savedSessions.length === 0) {
    showToast("No saved conversations to export.", "info");
    return;
  }
  await ensureSessionsMessagesLoaded(savedSessions, { skipSearchPrime: true });
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename = sanitizeExportFilename(`hugur-chats-backup-${dateTag}`, "hugur-chats-backup") + ".json";
  const foldersArg = typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : [];
  const jsonText = formatAllSessionsAsJson(savedSessions, foldersArg);
  (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, filename, "application/json;charset=utf-8");
  showToast(`Exported ${savedSessions.length} saved conversation${savedSessions.length === 1 ? "" : "s"} as JSON`, "success");
}

// Cross-module state setters
export function __set_activeTagPopover(next) {
  activeTagPopover = next;
  return activeTagPopover;
}
export function __set_activeTagPopoverAnchor(next) {
  activeTagPopoverAnchor = next;
  return activeTagPopoverAnchor;
}
export function __set_activeTagPopoverRow(next) {
  activeTagPopoverRow = next;
  return activeTagPopoverRow;
}
export function __set_activeTagPopoverSessionId(next) {
  activeTagPopoverSessionId = next;
  return activeTagPopoverSessionId;
}
export function __set_chatSelectionMode(next) {
  chatSelectionMode = next;
  return chatSelectionMode;
}
export function __set_editingSessionReturnSelector(next) {
  editingSessionReturnSelector = next;
  return editingSessionReturnSelector;
}
export function __set_selectionAnchorId(next) {
  selectionAnchorId = next;
  return selectionAnchorId;
}
