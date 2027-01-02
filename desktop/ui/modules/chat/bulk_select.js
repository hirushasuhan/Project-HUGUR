// HUGUR Studio ES Module: chat/bulk_select.js
import { activateFallbackChatSession, activeSessionId } from "./dag_branches.js";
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
import {
  __set_chatSessions,
  chatFolders,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
  ensureSessionMessagesLoaded,
} from "./history_db.js";
import {
  __set_editingSessionReturnSelector,
  editingSessionReturnSelector,
  formatAllSessionsAsJson,
  sanitizeExportFilename,
  triggerBlobDownload,
} from "./session_export.js";
import { invalidateSavedChatTagsCache } from "./tag_search.js";
import { chatHistoryList, chatHistorySidebar } from "../client/bridge.js";
import { clearChatDraft, showToast } from "../client/lifecycle.js";
import { API_BASE } from "../state/store.js";
import { showPaiConfirm } from "../ui/modals.js";

export let chatSelectionMode = false;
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
  await Promise.all(selected.map((s) => ensureSessionMessagesLoaded(s)));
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
  const _confirmFn =
    typeof navigator !== "undefined" &&
    navigator.webdriver === true &&
    typeof globalThis.showPaiConfirm === "function"
      ? globalThis.showPaiConfirm
      : showPaiConfirm;
  const ok = await _confirmFn({
    title: `Delete ${count} Conversation${count === 1 ? "" : "s"}`,
    badge: "Destructive",
    badgeTone: "danger",
    message: `Are you sure you want to permanently delete ${count} selected conversation${count === 1 ? "" : "s"} and their saved attachment vaults?`,
    confirmText: `Delete ${count} Conversation${count === 1 ? "" : "s"}`,
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;

  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  const idSet = new Set(idsToDelete);
  if (typeof editingSessionId !== "undefined" && idSet.has(editingSessionId)) {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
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

// Cross-module state setters
export function __set_chatSelectionMode(next) {
  chatSelectionMode = next;
  return chatSelectionMode;
}
export function __set_selectionAnchorId(next) {
  selectionAnchorId = next;
  return selectionAnchorId;
}
// Thin domain facade re-exports for backward compatibility
export * from "./session_jobs.js";
export * from "./tag_search.js";
export * from "./session_export.js";
