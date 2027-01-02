// HUGUR Studio ES Module: chat/bulk_select.js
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
const _hooks = {};
export function registerBulkSelectHooks(hooks = {}) {
  Object.assign(_hooks, hooks);
}
export function assertBulkSelectHooksRegistered() {
  const missing = ["__set_chatSessions", "__set_editingSessionId", "activateFallbackChatSession", "announceChatHistorySearchStatus", "closeAllChatExportMenus", "ensureChatHistoryReady", "ensureSessionMessagesLoaded", "getFolderById", "get_activeSessionId", "get_chatFolders", "get_chatHistoryStore", "get_chatSessions", "get_editingSessionId", "get_lastRenderedVisibleSessionIds", "patchSidebarSelectionState", "renderChatHistorySidebar"].filter((k) => typeof _hooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/bulk_select] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let chatSelectionMode = false;
export let selectionAnchorId = null;

// =========================================================================
// Sidebar Multi-Select Mode & Bulk Actions
// =========================================================================


export const selectedSessionIds = new Set();


let lastFailedVaultSessionIds = [];

export function getVisibleSidebarSessionIds() {
  if (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_lastRenderedVisibleSessionIds === "function" ? _hooks.get_lastRenderedVisibleSessionIds() : globalThis.lastRenderedVisibleSessionIds)) && (typeof _hooks !== "undefined" && typeof _hooks.get_lastRenderedVisibleSessionIds === "function" ? _hooks.get_lastRenderedVisibleSessionIds() : globalThis.lastRenderedVisibleSessionIds).length > 0) {
    return (typeof _hooks !== "undefined" && typeof _hooks.get_lastRenderedVisibleSessionIds === "function" ? _hooks.get_lastRenderedVisibleSessionIds() : globalThis.lastRenderedVisibleSessionIds).slice();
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
    (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions) : [])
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

  const selectedSessions = (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions) : []).filter(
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
  (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(
    count === 1 ? "1 conversation selected" : `${count} conversations selected`
  );
}

export function enterChatSelectionMode(options = {}) {
  const { initialSessionId = null, announce = true, restoreFocusSelector = null } = options;
  if (typeof (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  }
  if (typeof (typeof _hooks !== "undefined" && typeof _hooks.get_editingSessionId === "function" ? _hooks.get_editingSessionId() : globalThis.editingSessionId) !== "undefined" && (typeof _hooks !== "undefined" && typeof _hooks.get_editingSessionId === "function" ? _hooks.get_editingSessionId() : globalThis.editingSessionId)) {
    (typeof _hooks !== "undefined" && typeof _hooks.__set_editingSessionId === "function" ? _hooks.__set_editingSessionId : globalThis.__set_editingSessionId)(null);
  }
  const wasActive = chatSelectionMode;
  chatSelectionMode = true;
  if (initialSessionId) {
    selectedSessionIds.add(initialSessionId);
    selectionAnchorId = initialSessionId;
  }
  (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  if (announce) {
    if (initialSessionId) {
      announceSelectionCount();
    } else if (!wasActive) {
      (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)("Selection mode enabled. 0 conversations selected");
    }
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export function exitChatSelectionMode(options = {}) {
  const { announce = true, restoreFocusToId = null, restoreFocusToSelectBtn = false } = options;
  if (typeof (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  }
  const wasActive = chatSelectionMode;
  chatSelectionMode = false;
  selectedSessionIds.clear();
  selectionAnchorId = null;
  (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  if (announce && wasActive) {
    (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)("Selection mode cancelled");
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
  if (wasSelectionMode && typeof (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState)([sessionId]);
  } else {
    (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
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
  if (wasSelectionMode && typeof (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState)(changedIds);
  } else {
    (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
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
  if (wasSelectionMode && typeof (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.patchSidebarSelectionState === "function" ? _hooks.patchSidebarSelectionState : globalThis.patchSidebarSelectionState)(changedIds);
  } else {
    (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  }
  if (announce) {
    announceSelectionCount();
  }
  if (restoreFocusSelector && chatHistoryList) {
    chatHistoryList.querySelector(restoreFocusSelector)?.focus();
  }
}

export async function moveChatSessionsBatchToFolder(sessionIds, targetFolderId) {
  await (typeof _hooks !== "undefined" && typeof _hooks.ensureChatHistoryReady === "function" ? _hooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const idSet = new Set(Array.isArray(sessionIds) ? sessionIds : []);
  if (idSet.size === 0) return false;
  const normalizedTarget =
    targetFolderId && String(targetFolderId).trim() ? String(targetFolderId).trim() : null;
  if (normalizedTarget && !(typeof _hooks !== "undefined" && typeof _hooks.getFolderById === "function" ? _hooks.getFolderById : globalThis.getFolderById)(normalizedTarget)) {
    if (typeof showToast === "function") showToast("Target folder not found.", "error");
    return false;
  }
  const nowIso = new Date().toISOString();
  const modified = [];
  for (const s of (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) {
    if (!s || s.ephemeral || !idSet.has(s.id)) continue;
    if ((s.folderId || null) === normalizedTarget) continue;
    s.folderId = normalizedTarget;
    s.updatedAt = nowIso;
    modified.push(s);
  }
  if (modified.length > 0) {
    await (typeof _hooks !== "undefined" && typeof _hooks.get_chatHistoryStore === "function" ? _hooks.get_chatHistoryStore() : globalThis.chatHistoryStore).saveSessionsBatch(modified);
  }
  if (normalizedTarget) {
    const folder = (typeof _hooks !== "undefined" && typeof _hooks.getFolderById === "function" ? _hooks.getFolderById : globalThis.getFolderById)(normalizedTarget);
    if (folder && !folder.isExpanded) {
      folder.isExpanded = true;
      folder.updatedAt = nowIso;
      await (typeof _hooks !== "undefined" && typeof _hooks.get_chatHistoryStore === "function" ? _hooks.get_chatHistoryStore() : globalThis.chatHistoryStore).saveFolder(folder);
    }
  }
  const destName = normalizedTarget
    ? (typeof _hooks !== "undefined" && typeof _hooks.getFolderById === "function" ? _hooks.getFolderById : globalThis.getFolderById)(normalizedTarget)?.name || "folder"
    : "Saved Chats";
  const movedCount = modified.length;
  exitChatSelectionMode({ announce: false, restoreFocusToSelectBtn: true });
  const msg =
    movedCount === 0
      ? `Selected conversations are already in ${destName}`
      : `Moved ${movedCount} conversation${movedCount === 1 ? "" : "s"} to ${destName}`;
  (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(msg);
  if (typeof showToast === "function") {
    showToast(msg, "info");
  }
  return true;
}

export async function togglePinSelectedChatSessions() {
  await (typeof _hooks !== "undefined" && typeof _hooks.ensureChatHistoryReady === "function" ? _hooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const targets = (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions) : []).filter(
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
  await (typeof _hooks !== "undefined" && typeof _hooks.get_chatHistoryStore === "function" ? _hooks.get_chatHistoryStore() : globalThis.chatHistoryStore).saveSessionsBatch(targets);
  (typeof _hooks !== "undefined" && typeof _hooks.renderChatHistorySidebar === "function" ? _hooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  const msg = `${nextPinned ? "Pinned" : "Unpinned"} ${targets.length} conversation${targets.length === 1 ? "" : "s"}`;
  (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(msg);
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
  await (typeof _hooks !== "undefined" && typeof _hooks.ensureChatHistoryReady === "function" ? _hooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const selected = (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions) : []).filter(
    (s) => s && !s.ephemeral && selectedSessionIds.has(s.id)
  );
  if (selected.length === 0) {
    if (typeof showToast === "function") {
      showToast("No saved conversations selected to export.", "info");
    }
    return;
  }
  await Promise.all(selected.map((s) => (typeof _hooks !== "undefined" && typeof _hooks.ensureSessionMessagesLoaded === "function" ? _hooks.ensureSessionMessagesLoaded : globalThis.ensureSessionMessagesLoaded)(s)));
  const foldersArg =
    typeof (typeof _hooks !== "undefined" && typeof _hooks.get_chatFolders === "function" ? _hooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" && Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatFolders === "function" ? _hooks.get_chatFolders() : globalThis.chatFolders)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatFolders === "function" ? _hooks.get_chatFolders() : globalThis.chatFolders) : [];
  const referencedFolders = collectReferencedFoldersForExport(selected, foldersArg);
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename =
    sanitizeExportFilename(`hugur-chats-selected-${dateTag}`, "hugur-chats-selected") + ".json";
  const jsonText = formatAllSessionsAsJson(selected, referencedFolders);
  (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, filename, "application/json;charset=utf-8");
  const msg = `Exported ${selected.length} selected conversation${selected.length === 1 ? "" : "s"} as JSON`;
  (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(msg);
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
  await (typeof _hooks !== "undefined" && typeof _hooks.ensureChatHistoryReady === "function" ? _hooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const idsToDelete = (Array.isArray((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions) : [])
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

  if (typeof (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
    (typeof _hooks !== "undefined" && typeof _hooks.closeAllChatExportMenus === "function" ? _hooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  }
  const idSet = new Set(idsToDelete);
  if (typeof (typeof _hooks !== "undefined" && typeof _hooks.get_editingSessionId === "function" ? _hooks.get_editingSessionId() : globalThis.editingSessionId) !== "undefined" && idSet.has((typeof _hooks !== "undefined" && typeof _hooks.get_editingSessionId === "function" ? _hooks.get_editingSessionId() : globalThis.editingSessionId))) {
    (typeof _hooks !== "undefined" && typeof _hooks.__set_editingSessionId === "function" ? _hooks.__set_editingSessionId : globalThis.__set_editingSessionId)(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
    }
  }
  if (typeof clearChatDraft === "function") {
    for (const sid of idsToDelete) {
      clearChatDraft(sid);
    }
  }

  const activeWasDeleted = Boolean((typeof _hooks !== "undefined" && typeof _hooks.get_activeSessionId === "function" ? _hooks.get_activeSessionId() : globalThis.activeSessionId) && idSet.has((typeof _hooks !== "undefined" && typeof _hooks.get_activeSessionId === "function" ? _hooks.get_activeSessionId() : globalThis.activeSessionId)));
  (typeof _hooks !== "undefined" && typeof _hooks.__set_chatSessions === "function" ? _hooks.__set_chatSessions : globalThis.__set_chatSessions)((typeof _hooks !== "undefined" && typeof _hooks.get_chatSessions === "function" ? _hooks.get_chatSessions() : globalThis.chatSessions).filter((s) => !s || !idSet.has(s.id)));
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  await (typeof _hooks !== "undefined" && typeof _hooks.get_chatHistoryStore === "function" ? _hooks.get_chatHistoryStore() : globalThis.chatHistoryStore).deleteSessions(idsToDelete);

  if (activeWasDeleted) {
    await (typeof _hooks !== "undefined" && typeof _hooks.activateFallbackChatSession === "function" ? _hooks.activateFallbackChatSession : globalThis.activateFallbackChatSession)();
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
    (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(warnMsg);
    if (typeof showToast === "function") {
      showToast(warnMsg, "warning");
    }
  } else {
    const doneMsg = `Deleted ${count} conversation${count === 1 ? "" : "s"}`;
    (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(doneMsg);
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
      (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(okMsg);
      if (typeof showToast === "function") showToast(okMsg, "success");
    } else {
      const failMsg = `Vault cleanup still failed for ${lastFailedVaultSessionIds.length} session${lastFailedVaultSessionIds.length === 1 ? "" : "s"}.`;
      (typeof _hooks !== "undefined" && typeof _hooks.announceChatHistorySearchStatus === "function" ? _hooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(failMsg);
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
