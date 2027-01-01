// HUGUR Studio ES Module: chat/folders.js
import { archiveChatSession, unarchiveChatSession, updateArchivedChatsCountBadge } from "./archiving.js";
import {
  __set_activeTagPopoverAnchor,
  __set_activeTagPopoverRow,
  __set_chatSelectionMode,
  __set_editingSessionReturnSelector,
  __set_selectionAnchorId,
  _titleRegeneratingSessions,
  activeTagPopover,
  activeTagPopoverAnchor,
  activeTagPopoverRow,
  activeTagPopoverSessionId,
  announceSelectionCount,
  buildHeuristicChatTitle,
  chatSelectionMode,
  closeChatTagPopover,
  editingSessionReturnSelector,
  enterChatSelectionMode,
  exitChatSelectionMode,
  exportChatSession,
  getChatSearchSnippet,
  getVisibleSidebarSessionIds,
  isSessionGenerating,
  matchChatSearchWithSnippet,
  matchesChatSearch,
  moveChatSessionsBatchToFolder,
  normalizeChatTags,
  openChatTagPopover,
  parseChatSearchQuery,
  positionChatTagPopover,
  renameChatSession,
  renderChatTagFilterBar,
  renderSearchSnippetHtml,
  requestSessionTitleGeneration,
  restoreSidebarRenameFocus,
  saveChatSessions,
  selectSessionRange,
  selectedSessionIds,
  selectionAnchorId,
  sortSessionsByUpdatedDesc,
  startSidebarRename,
  syncBulkSelectionUi,
  togglePinChatSession,
  toggleSessionSelected,
} from "./bulk_select.js";
import {
  __set_lastSentPrompt,
  activeSessionId,
  cloneOrSplitChatSession,
  confirmLeaveTemporaryChatIfNeeded,
  createNewChatSession,
  createNewTemporaryChatSession,
  deleteChatSession,
  ensureMessageId,
  discardTemporarySession,
  isTemporarySession,
  switchChatSession,
} from "./dag_branches.js";
import { dispatchChatRequest } from "./dispatcher.js";
import {
  __set_activeRagCollectionIds,
  __set_currentChatAttachments,
  abortPendingFollowupRequest,
  activeFollowupGhostText,
  activeRagCollectionIds,
  chatAutocompleteController,
  clearFollowupGhostText,
  clearRenderedFollowupChips,
  currentChatAttachments,
  getFollowUpPrefs,
  getPendingAttachmentWaitLabel,
  hasPendingAttachmentParses,
  parseAndAddAttachment,
  renderChatAttachmentsTray,
  saveActiveRagCollections,
  savePinnedChatAttachments,
  setupContextAutocomplete,
  setupMentionAutocomplete,
  setupPcControlBar,
  setupSlashCommands,
  syncAttachmentSendGuardState,
  syncComposerFollowupGhost,
} from "./followups.js";
import { stopCurrentChatGeneration } from "./generation.js";
import {
  MAX_FOLDER_DEPTH,
  __set_chatFolders,
  cancelPendingChatHistorySearch,
  chatFolders,
  chatHistorySearchQuery,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
  handleSidebarSearchBackfillUpdate,
  initChatHistory,
} from "./history_db.js";
import {
  DEFAULT_CHAT_INFERENCE_PARAMS,
  hasActiveInferenceOverrides,
  initChatParamsInspector,
  normalizeChatInferenceParams,
  normalizeReasoningEffort,
  setParamsInspectorOpen,
  syncParamsInspectorFromSession,
} from "./inference_params.js";
import {
  __set_chatHistory,
  activeProjectPath,
  appendAssistantPlaceholder,
  appendUserMessage,
  chatHistory,
  enterUserMessageEditMode,
  escapeHtml,
  updateAssistantMessage,
} from "./renderer.js";
import {
  activeChatTagFilters,
  btnAttachFile,
  btnClearChatProj,
  btnExportCurrentChat,
  btnSend,
  chatDropOverlay,
  chatFileInput,
  chatForm,
  chatHeaderExportMenu,
  chatHistoryList,
  chatInput,
  contextMentionsPopup,
  currentChatTitle,
  mentionAgentsPopup,
  messagesList,
  slashCommandsPopup,
  teamTaskInput,
  toggleFactcheck,
  toggleInternet,
} from "../client/bridge.js";
import {
  KEYBOARD_SHORTCUTS,
  clearChatDraft,
  isVisionModelName,
  renderAccessibleIconButtonHtml,
  resizeChatInput,
  setChatDraft,
  showToast,
  switchTab,
  updateAttachmentCapabilities,
  updateChatPlaceholderForActiveModel,
} from "../client/lifecycle.js";
import { callIfLoaded, ensureFeature, getLoadedFeatureModule, invokeLazyFeature, isFeatureLoaded } from "../core/feature_loader.js";
import { API_BASE } from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";

export let activeDragPayload = null;
export let activeFolderMenu = null;
export let activeFolderMenuAnchor = null;
export let activeFolderMenuRow = null;
export let activeFolderSettingsId = null;
export let activeRowExportMenu = null;
export let activeRowExportRow = null;
export let editingFolderId = null;
export let editingSessionId = null;
export let isChatInputComposing = false;
export let lastRenderedVisibleSessionIds = [];
export let lastSidebarClickAt = 0;
export let lastSidebarClickId = null;


// ==========================================================================
// Nested Chat Folders Engine (Tree Helpers, CRUD, Inheritance, Menus & Drawer)
// ==========================================================================

export function getFolderById(folderId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  if (!folderId) return null;
  return list.find((f) => f && f.id === folderId) || null;
}

export function getFolderDepth(folderId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const byId = new Map(list.filter((f) => f && f.id).map((f) => [f.id, f]));
  let depth = 0;
  let cur = byId.get(folderId);
  const visited = new Set();
  while (cur && !visited.has(cur.id)) {
    visited.add(cur.id);
    depth += 1;
    cur = cur.parentId ? byId.get(cur.parentId) : null;
  }
  return depth;
}

export function collectDescendantFolderIds(folderId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const descendants = new Set();
  if (!folderId) return descendants;
  let added = true;
  while (added) {
    added = false;
    for (const f of list) {
      if (!f || !f.id || f.id === folderId || descendants.has(f.id)) continue;
      if (f.parentId === folderId || (f.parentId && descendants.has(f.parentId))) {
        descendants.add(f.id);
        added = true;
      }
    }
  }
  return descendants;
}

export function getFolderSubtreeHeight(folderId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const childrenByParent = new Map();
  for (const f of list) {
    if (!f || !f.id) continue;
    const pid = f.parentId || null;
    if (!childrenByParent.has(pid)) childrenByParent.set(pid, []);
    childrenByParent.get(pid).push(f.id);
  }
  const visited = new Set();
  function walk(id) {
    if (!id || visited.has(id)) return 0;
    visited.add(id);
    const kids = childrenByParent.get(id) || [];
    let maxChild = 0;
    for (const kid of kids) {
      const h = walk(kid);
      if (h > maxChild) maxChild = h;
    }
    return 1 + maxChild;
  }
  return walk(folderId);
}

export function canMoveFolderToParent(folderId, targetParentId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const maxDepth = typeof MAX_FOLDER_DEPTH === "number" ? MAX_FOLDER_DEPTH : 5;
  if (!folderId) return { ok: false, reason: "Missing folder ID" };
  const folder = getFolderById(folderId, list);
  if (!folder) return { ok: false, reason: "Folder not found" };
  const normalizedTarget = targetParentId && String(targetParentId).trim() ? String(targetParentId).trim() : null;
  if (normalizedTarget === folderId) {
    return { ok: false, reason: "Cannot move a folder into itself" };
  }
  if (normalizedTarget) {
    if (!getFolderById(normalizedTarget, list)) {
      return { ok: false, reason: "Target folder not found" };
    }
    const descendants = collectDescendantFolderIds(folderId, list);
    if (descendants.has(normalizedTarget)) {
      return { ok: false, reason: "Cannot move a folder into its own subfolder" };
    }
  }
  const targetDepth = normalizedTarget ? getFolderDepth(normalizedTarget, list) : 0;
  const subtreeHeight = getFolderSubtreeHeight(folderId, list);
  if (targetDepth + subtreeHeight > maxDepth) {
    return { ok: false, reason: `Maximum folder nesting depth is ${maxDepth} levels` };
  }
  return { ok: true, reason: "" };
}

export function hasFolderConfiguredDefaults(folder) {
  if (!folder || typeof folder !== "object") return false;
  const hasRag = Array.isArray(folder.defaultRagCollectionIds) && folder.defaultRagCollectionIds.length > 0;
  if (hasRag) return true;
  if (folder.defaultInferenceParams && typeof folder.defaultInferenceParams === "object") {
    if (typeof hasActiveInferenceOverrides === "function") {
      return hasActiveInferenceOverrides(folder.defaultInferenceParams);
    }
    return Boolean(folder.defaultInferenceParams.custom_system_prompt);
  }
  return false;
}

export function getEffectiveFolderDefaults(folderId, folders) {
  const list = Array.isArray(folders)
    ? folders
    : (typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : []);
  const baseDefaults =
    typeof DEFAULT_CHAT_INFERENCE_PARAMS === "object"
      ? { ...DEFAULT_CHAT_INFERENCE_PARAMS }
      : { temperature: 0.3, top_p: 0.9, max_tokens: null, num_ctx: null, reasoning_effort: "auto", custom_system_prompt: "" };
  const byId = new Map(list.filter((f) => f && f.id).map((f) => [f.id, f]));
  const chain = [];
  const visited = new Set();
  let cur = folderId ? byId.get(folderId) : null;
  while (cur && !visited.has(cur.id)) {
    visited.add(cur.id);
    chain.unshift(cur);
    cur = cur.parentId ? byId.get(cur.parentId) : null;
  }
  let mergedParams = { ...baseDefaults };
  let mergedRag = [];
  for (const f of chain) {
    if (f.defaultInferenceParams && typeof f.defaultInferenceParams === "object") {
      const norm =
        typeof normalizeChatInferenceParams === "function"
          ? normalizeChatInferenceParams(f.defaultInferenceParams)
          : { ...baseDefaults, ...f.defaultInferenceParams };
      if (Math.abs(norm.temperature - baseDefaults.temperature) > 1e-6) {
        mergedParams.temperature = norm.temperature;
      }
      if (Math.abs(norm.top_p - baseDefaults.top_p) > 1e-6) {
        mergedParams.top_p = norm.top_p;
      }
      if (norm.max_tokens !== null) {
        mergedParams.max_tokens = norm.max_tokens;
      }
      if (norm.num_ctx !== null) {
        mergedParams.num_ctx = norm.num_ctx;
      }
      if (typeof norm.reasoning_effort === "string" && norm.reasoning_effort !== "auto") {
        mergedParams.reasoning_effort = norm.reasoning_effort;
      }
      if (typeof norm.custom_system_prompt === "string" && norm.custom_system_prompt.trim().length > 0) {
        mergedParams.custom_system_prompt = norm.custom_system_prompt;
      }
    }
    if (Array.isArray(f.defaultRagCollectionIds) && f.defaultRagCollectionIds.length > 0) {
      mergedRag = Array.from(new Set([...mergedRag, ...f.defaultRagCollectionIds]));
    }
  }
  return {
    defaultInferenceParams:
      typeof normalizeChatInferenceParams === "function"
        ? normalizeChatInferenceParams(mergedParams)
        : mergedParams,
    defaultRagCollectionIds: mergedRag,
  };
}

export function resolveSessionInferenceParams(session, folders) {
  const baseDefaults =
    typeof DEFAULT_CHAT_INFERENCE_PARAMS === "object"
      ? DEFAULT_CHAT_INFERENCE_PARAMS
      : { temperature: 0.3, top_p: 0.9, max_tokens: null, num_ctx: null, reasoning_effort: "auto", custom_system_prompt: "" };
  const normalize =
    typeof normalizeChatInferenceParams === "function"
      ? normalizeChatInferenceParams
      : (raw) => ({ ...baseDefaults, ...(raw || {}) });
  if (!session) return normalize(null);
  if (session.inferenceParams && typeof session.inferenceParams === "object") {
    return normalize(session.inferenceParams);
  }
  if (session.folderId) {
    const eff = getEffectiveFolderDefaults(session.folderId, folders);
    return normalize(eff.defaultInferenceParams);
  }
  return normalize(null);
}

export async function createChatFolder(options = {}) {
  await ensureChatHistoryReady();
  const parentId = options && options.parentId ? String(options.parentId).trim() : null;
  const maxDepth = typeof MAX_FOLDER_DEPTH === "number" ? MAX_FOLDER_DEPTH : 5;
  if (parentId) {
    const parent = getFolderById(parentId);
    if (!parent) {
      if (typeof showToast === "function") showToast("Parent folder not found.", "error");
      return null;
    }
    const parentDepth = getFolderDepth(parentId);
    if (parentDepth >= maxDepth) {
      if (typeof showToast === "function") {
        showToast(`Maximum folder nesting depth is ${maxDepth} levels.`, "warning");
      }
      return null;
    }
    if (!parent.isExpanded) {
      parent.isExpanded = true;
      parent.updatedAt = new Date().toISOString();
      await chatHistoryStore.saveFolder(parent);
    }
  }

  const nowIso = new Date().toISOString();
  const siblings = chatFolders.filter((f) => (f.parentId || null) === (parentId || null));
  const nextSortOrder = siblings.reduce((max, f) => Math.max(max, Number(f.sortOrder) || 0), -1) + 1;
  const rawName = options && typeof options.name === "string" ? options.name.trim().slice(0, 80) : "";
  const folder = {
    id: "folder_" + Date.now() + "_" + Math.random().toString(36).substring(2, 6),
    name: rawName || "New Folder",
    parentId,
    isExpanded: true,
    sortOrder: nextSortOrder,
    createdAt: nowIso,
    updatedAt: nowIso,
    defaultInferenceParams:
      options && options.defaultInferenceParams && typeof options.defaultInferenceParams === "object"
        ? (typeof normalizeChatInferenceParams === "function"
            ? normalizeChatInferenceParams(options.defaultInferenceParams)
            : { ...options.defaultInferenceParams })
        : null,
    defaultRagCollectionIds: Array.isArray(options && options.defaultRagCollectionIds)
      ? Array.from(new Set(options.defaultRagCollectionIds.filter((x) => typeof x === "string" && x.trim())))
      : [],
  };

  chatFolders.push(folder);
  await chatHistoryStore.saveFolder(folder);
  if (options && options.startRename) {
    editingFolderId = folder.id;
    editingSessionId = null;
  }
  renderChatHistorySidebar();
  if (options && options.startRename) {
    const input = chatHistoryList?.querySelector(".chat-folder-rename-input");
    if (input) {
      input.focus();
      input.select();
    }
  }
  return folder;
}

export async function renameChatFolder(folderId, rawName) {
  const folder = getFolderById(folderId);
  if (!folder) return false;
  const trimmed = String(rawName || "").trim().slice(0, 80);
  if (!trimmed) return false;
  folder.name = trimmed;
  folder.updatedAt = new Date().toISOString();
  await chatHistoryStore.saveFolder(folder);
  if (activeFolderSettingsId === folderId) {
    const titleEl = document.getElementById("folder-settings-title");
    const nameInput = document.getElementById("folder-settings-name");
    if (titleEl) titleEl.textContent = `Folder Settings: ${folder.name}`;
    if (nameInput && document.activeElement !== nameInput) nameInput.value = folder.name;
  }
  renderChatHistorySidebar();
  return true;
}

export function startFolderInlineRename(folderId) {
  closeAllChatExportMenus();
  const folder = getFolderById(folderId);
  if (!folder) return;
  editingSessionId = null;
  editingFolderId = folderId;
  renderChatHistorySidebar();
  const input = chatHistoryList?.querySelector(".chat-folder-rename-input");
  if (input) {
    input.focus();
    input.select();
  }
}

export async function toggleFolderExpanded(folderId, forceState) {
  const folder = getFolderById(folderId);
  if (!folder) return;
  folder.isExpanded = typeof forceState === "boolean" ? forceState : !folder.isExpanded;
  folder.updatedAt = new Date().toISOString();
  await chatHistoryStore.saveFolder(folder);
  renderChatHistorySidebar();
}

export async function moveFolderToParent(folderId, targetParentId, options = {}) {
  const restoreFocus = Boolean(options && options.restoreFocus);
  const focusMovedFolder = () => {
    if (!restoreFocus) return;
    const safeSelectorId = typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(folderId)
      : String(folderId).replace(/"/g, '\\"');
    const target =
      chatHistoryList?.querySelector(`.chat-folder-select-btn[data-tree-id="${safeSelectorId}"]`) ||
      document.querySelector(`.chat-folder-select-btn[data-tree-id="${safeSelectorId}"]`) ||
      document.getElementById("btn-new-folder");
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch { /* ignore */ }
    }
  };
  const check = canMoveFolderToParent(folderId, targetParentId);
  if (!check.ok) {
    if (typeof showToast === "function") showToast(check.reason, "warning");
    return false;
  }
  const folder = getFolderById(folderId);
  const normalizedTarget = targetParentId && String(targetParentId).trim() ? String(targetParentId).trim() : null;
  if ((folder.parentId || null) === normalizedTarget) {
    focusMovedFolder();
    return true;
  }
  folder.parentId = normalizedTarget;
  folder.updatedAt = new Date().toISOString();
  const toSave = [folder];
  if (normalizedTarget) {
    let cur = getFolderById(normalizedTarget);
    const visited = new Set();
    while (cur && !visited.has(cur.id)) {
      visited.add(cur.id);
      if (!cur.isExpanded) {
        cur.isExpanded = true;
        cur.updatedAt = folder.updatedAt;
        toSave.push(cur);
      }
      cur = cur.parentId ? getFolderById(cur.parentId) : null;
    }
  }
  await chatHistoryStore.saveFolders(toSave);
  renderChatHistorySidebar();
  const targetLabel = normalizedTarget ? (getFolderById(normalizedTarget)?.name || "folder") : "top level";
  if (typeof showToast === "function") {
    showToast(`Moved "${folder.name}" to ${targetLabel}`, "info");
  }
  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
    window.HugurA11y.announceStatus(`Moved folder "${folder.name}" to ${targetLabel}`, { force: true });
  }
  focusMovedFolder();
  return true;
}

export async function moveChatSessionToFolder(sessionId, targetFolderId) {
  await ensureChatHistoryReady();
  const session = chatSessions.find((s) => s && s.id === sessionId);
  if (!session) return false;
  const normalizedTarget = targetFolderId && String(targetFolderId).trim() ? String(targetFolderId).trim() : null;
  if (normalizedTarget && !getFolderById(normalizedTarget)) {
    if (typeof showToast === "function") showToast("Target folder not found.", "error");
    return false;
  }
  if ((session.folderId || null) === normalizedTarget) return true;
  session.folderId = normalizedTarget;
  session.updatedAt = new Date().toISOString();
  saveChatSessions(session.id, { immediate: true });
  if (normalizedTarget) {
    const folder = getFolderById(normalizedTarget);
    if (folder && !folder.isExpanded) {
      folder.isExpanded = true;
      folder.updatedAt = session.updatedAt;
      await chatHistoryStore.saveFolder(folder);
    }
  }
  renderChatHistorySidebar();
  if (typeof showToast === "function") {
    const destName = normalizedTarget ? (getFolderById(normalizedTarget)?.name || "folder") : "Saved Chats";
    showToast(`Moved "${session.title || "Conversation"}" to ${destName}`, "info");
  }
  return true;
}

export async function deleteChatFolder(folderId, options = {}) {
  await ensureChatHistoryReady();
  const folder = getFolderById(folderId);
  if (!folder) return false;
  closeAllChatExportMenus();

  const directSessions = chatSessions.filter((s) => s && s.folderId === folderId);
  const directSubfolders = chatFolders.filter((f) => f && f.parentId === folderId);
  const targetParentId = folder.parentId && getFolderById(folder.parentId) ? folder.parentId : null;
  const destLabel = targetParentId ? `parent folder "${getFolderById(targetParentId)?.name}"` : "Saved Chats";

  if (!options.skipConfirm) {
    const parts = [];
    if (directSessions.length > 0) {
      parts.push(`${directSessions.length} chat${directSessions.length === 1 ? "" : "s"}`);
    }
    if (directSubfolders.length > 0) {
      parts.push(`${directSubfolders.length} subfolder${directSubfolders.length === 1 ? "" : "s"}`);
    }
    const detail =
      parts.length > 0
        ? `This folder contains ${parts.join(" and ")}. They will be safely moved to ${destLabel}.`
        : "This empty folder will be removed.";
    const ok = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
      title: `Delete Folder "${folder.name}"`,
      badge: "Folder",
      badgeTone: "neutral",
      message: detail,
      confirmText: parts.length > 0 ? `Move to ${targetParentId ? "Parent" : "Saved Chats"} & Delete` : "Delete Folder",
      cancelText: "Cancel",
      danger: true,
    });
    if (!ok) return false;
  }

  const nowIso = new Date().toISOString();
  for (const s of directSessions) {
    s.folderId = targetParentId;
    s.updatedAt = nowIso;
    saveChatSessions(s.id, { immediate: true });
  }
  const reparentedFolders = [];
  for (const sub of directSubfolders) {
    sub.parentId = targetParentId;
    sub.updatedAt = nowIso;
    reparentedFolders.push(sub);
  }
  if (reparentedFolders.length > 0) {
    await chatHistoryStore.saveFolders(reparentedFolders);
  }
  (typeof __set_chatFolders === "function" ? __set_chatFolders(chatFolders.filter((f) => f && f.id !== folderId)) : (globalThis.chatFolders = (chatFolders.filter((f) => f && f.id !== folderId))));
  await chatHistoryStore.deleteFolder(folderId);
  if (editingFolderId === folderId) {
    editingFolderId = null;
  }
  if (activeFolderSettingsId === folderId && typeof closeFolderSettingsDrawer === "function") {
    closeFolderSettingsDrawer();
  }
  renderChatHistorySidebar();
  if (typeof showToast === "function") {
    const movedMsg = directSessions.length > 0 ? ` (${directSessions.length} chat${directSessions.length === 1 ? "" : "s"} moved to ${destLabel})` : "";
    showToast(`Deleted folder "${folder.name}"${movedMsg}`, "info");
  }
  return true;
}

export function createNewChatSessionInFolder(folderId, render = true) {
  const folder = getFolderById(folderId);
  createNewChatSession(false, { ephemeral: false });
  const newSession = chatSessions.find((s) => s.id === activeSessionId) || chatSessions[0] || null;
  if (!newSession) return null;
  if (folder) {
    newSession.folderId = folder.id;
    const defaults = getEffectiveFolderDefaults(folder.id);
    if (defaults && defaults.defaultInferenceParams) {
      newSession.inferenceParams =
        typeof normalizeChatInferenceParams === "function"
          ? normalizeChatInferenceParams(defaults.defaultInferenceParams)
          : { ...defaults.defaultInferenceParams };
    }
    if (defaults && Array.isArray(defaults.defaultRagCollectionIds) && defaults.defaultRagCollectionIds.length > 0) {
      if (typeof activeRagCollectionIds !== "undefined" && Array.isArray(activeRagCollectionIds)) {
        (typeof __set_activeRagCollectionIds === "function" ? __set_activeRagCollectionIds([...defaults.defaultRagCollectionIds]) : (globalThis.activeRagCollectionIds = ([...defaults.defaultRagCollectionIds])));
        if (typeof saveActiveRagCollections === "function") saveActiveRagCollections();
        if (typeof callIfLoaded === "function") {
          callIfLoaded("documents_drawer", "renderRagCollectionsList");
        } else if (typeof globalThis.renderRagCollectionsList === "function") {
          globalThis.renderRagCollectionsList();
        }
        if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
      }
    }
    if (!folder.isExpanded) {
      folder.isExpanded = true;
      folder.updatedAt = new Date().toISOString();
      chatHistoryStore.saveFolder(folder);
    }
    saveChatSessions(newSession.id, { immediate: true });
    if (typeof syncParamsInspectorFromSession === "function") {
      syncParamsInspectorFromSession(newSession);
    }
  }
  if (render) {
    renderChatHistorySidebar();
  }
  return newSession;
}

export function closeAllFolderMenus() {
  if (activeFolderMenu) {
    activeFolderMenu.remove();
    activeFolderMenu = null;
  }
  if (activeFolderMenuAnchor) {
    activeFolderMenuAnchor.setAttribute("aria-expanded", "false");
    activeFolderMenuAnchor = null;
  }
  if (activeFolderMenuRow) {
    activeFolderMenuRow.classList.remove("menu-open");
    activeFolderMenuRow = null;
  }
}

export function positionFloatingFolderMenu(menu, triggerBtn) {
  const rect = triggerBtn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  let left = rect.left;
  let top = rect.bottom + 4;
  if (left + menuRect.width > window.innerWidth - 8) {
    left = Math.max(8, window.innerWidth - menuRect.width - 8);
  }
  if (top + menuRect.height > window.innerHeight - 8) {
    top = Math.max(8, rect.top - menuRect.height - 4);
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
}

export function bindFloatingFolderMenuKeys(menu, triggerBtn) {
  menu.addEventListener("keydown", (e) => {
    const items = Array.from(menu.querySelectorAll(".chat-folder-menu-item:not([disabled])"));
    if (!items.length) return;
    const idx = items.indexOf(document.activeElement);
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeAllFolderMenus();
      triggerBtn?.focus();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(idx + 1) % items.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(idx - 1 + items.length) % items.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    }
  });
}

export function buildFlattenedFolderOptions(folders) {
  const list = Array.isArray(folders) ? folders : [];
  const validIds = new Set(list.filter((f) => f && f.id).map((f) => f.id));
  const out = [];
  const visited = new Set();
  function walk(parentId, level) {
    const kids = list.filter((f) => {
      if (!f || !f.id || visited.has(f.id)) return false;
      const pid = f.parentId && validIds.has(f.parentId) ? f.parentId : null;
      return pid === parentId;
    });
    for (const f of kids) {
      visited.add(f.id);
      out.push({ folder: f, level });
      walk(f.id, level + 1);
    }
  }
  walk(null, 0);
  return out;
}

export function openMoveToFolderMenu(sessionIdOrIds, triggerBtn, rowEl) {
  const wasSame = activeFolderMenuAnchor === triggerBtn && activeFolderMenu;
  closeAllChatExportMenus();
  if (wasSame) return;

  const isBatch = Array.isArray(sessionIdOrIds);
  const targetIds = isBatch
    ? sessionIdOrIds.filter((id) => typeof id === "string" && id.trim())
    : [sessionIdOrIds];
  const targetSessions = targetIds
    .map((id) => chatSessions.find((s) => s && s.id === id))
    .filter(Boolean);
  if (targetSessions.length === 0) return;

  const menu = document.createElement("div");
  menu.className = "chat-folder-menu chat-move-folder-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute(
    "aria-label",
    isBatch ? "Move selected conversations to folder" : "Move conversation to folder"
  );

  const uniqueFolderIds = new Set(targetSessions.map((s) => s.folderId || null));
  const currentFolderId = uniqueFolderIds.size === 1 ? Array.from(uniqueFolderIds)[0] : undefined;
  const flattened = buildFlattenedFolderOptions(chatFolders);

  const rootBtn = document.createElement("button");
  rootBtn.type = "button";
  rootBtn.className = "chat-folder-menu-item";
  rootBtn.setAttribute("role", "menuitemradio");
  rootBtn.setAttribute("aria-checked", currentFolderId === null ? "true" : "false");
  rootBtn.dataset.targetFolderId = "";
  rootBtn.innerHTML = `<span class="chat-folder-menu-label">Saved Chats (Ungrouped)</span>${currentFolderId === null ? `<span class="chat-folder-menu-check" aria-hidden="true">&#10003;</span>` : ""}`;
  menu.appendChild(rootBtn);

  if (flattened.length > 0) {
    const div = document.createElement("div");
    div.className = "chat-folder-menu-divider";
    menu.appendChild(div);

    for (const entry of flattened) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chat-folder-menu-item";
      btn.setAttribute("role", "menuitemradio");
      const isSelected = currentFolderId === entry.folder.id;
      btn.setAttribute("aria-checked", isSelected ? "true" : "false");
      btn.dataset.targetFolderId = entry.folder.id;
      const pad = entry.level * 12;
      btn.style.paddingLeft = `${8 + pad}px`;
      btn.innerHTML = `<span class="chat-folder-menu-label">${escapeHtml(entry.folder.name)}</span>${isSelected ? `<span class="chat-folder-menu-check" aria-hidden="true">&#10003;</span>` : ""}`;
      menu.appendChild(btn);
    }
  }

  const div2 = document.createElement("div");
  div2.className = "chat-folder-menu-divider";
  menu.appendChild(div2);

  const createBtn = document.createElement("button");
  createBtn.type = "button";
  createBtn.className = "chat-folder-menu-item";
  createBtn.setAttribute("role", "menuitem");
  createBtn.dataset.action = "create-and-move";
  createBtn.innerHTML = `<span class="chat-folder-menu-label">+ New Folder &amp; Move Here</span>`;
  menu.appendChild(createBtn);

  document.body.appendChild(menu);
  positionFloatingFolderMenu(menu, triggerBtn);

  activeFolderMenu = menu;
  activeFolderMenuAnchor = triggerBtn;
  activeFolderMenuRow = rowEl || null;
  rowEl?.classList.add("menu-open");
  triggerBtn?.setAttribute("aria-expanded", "true");

  menu.addEventListener("click", async (e) => {
    const itemBtn = e.target.closest(".chat-folder-menu-item");
    if (!itemBtn) return;
    e.stopPropagation();
    const action = itemBtn.dataset.action || "";
    const targetId = itemBtn.dataset.targetFolderId || "";
    closeAllFolderMenus();
    if (action === "create-and-move") {
      const created = await createChatFolder({ startRename: false });
      if (created) {
        if (isBatch) {
          await moveChatSessionsBatchToFolder(targetIds, created.id);
        } else {
          await moveChatSessionToFolder(targetIds[0], created.id);
        }
        startFolderInlineRename(created.id);
      }
      return;
    }
    if (isBatch) {
      await moveChatSessionsBatchToFolder(targetIds, targetId || null);
    } else {
      await moveChatSessionToFolder(targetIds[0], targetId || null);
    }
  });
  bindFloatingFolderMenuKeys(menu, triggerBtn);
  menu.querySelector(".chat-folder-menu-item")?.focus();
}

export function openMoveFolderToParentMenu(folderId, triggerBtn, rowEl) {
  const wasSame =
    activeFolderMenuAnchor === triggerBtn &&
    activeFolderMenu &&
    activeFolderMenu.classList.contains("chat-move-folder-parent-menu");
  closeAllChatExportMenus();
  if (wasSame) return;

  const folder = getFolderById(folderId);
  if (!folder) return;

  const menu = document.createElement("div");
  menu.className = "chat-folder-menu chat-move-folder-parent-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", `Move folder ${folder.name} to parent`);

  const currentParentId = folder.parentId || null;
  const flattened = buildFlattenedFolderOptions(chatFolders);
  const validEntries = flattened.filter((entry) => canMoveFolderToParent(folderId, entry.folder.id).ok);

  const rootBtn = document.createElement("button");
  rootBtn.type = "button";
  rootBtn.className = "chat-folder-menu-item";
  rootBtn.setAttribute("role", "menuitemradio");
  rootBtn.setAttribute("aria-checked", currentParentId === null ? "true" : "false");
  rootBtn.dataset.targetParentId = "";
  rootBtn.innerHTML = `<span class="chat-folder-menu-label">Top Level (No Parent)</span>${currentParentId === null ? `<span class="chat-folder-menu-check" aria-hidden="true">&#10003;</span>` : ""}`;
  menu.appendChild(rootBtn);

  if (validEntries.length > 0) {
    const div = document.createElement("div");
    div.className = "chat-folder-menu-divider";
    menu.appendChild(div);

    for (const entry of validEntries) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chat-folder-menu-item";
      btn.setAttribute("role", "menuitemradio");
      const isSelected = currentParentId === entry.folder.id;
      btn.setAttribute("aria-checked", isSelected ? "true" : "false");
      btn.dataset.targetParentId = entry.folder.id;
      const pad = entry.level * 12;
      btn.style.paddingLeft = `${8 + pad}px`;
      btn.innerHTML = `<span class="chat-folder-menu-label">${escapeHtml(entry.folder.name)}</span>${isSelected ? `<span class="chat-folder-menu-check" aria-hidden="true">&#10003;</span>` : ""}`;
      menu.appendChild(btn);
    }
  }

  document.body.appendChild(menu);
  if (triggerBtn && typeof triggerBtn.getBoundingClientRect === "function") {
    positionFloatingFolderMenu(menu, triggerBtn);
  }

  activeFolderMenu = menu;
  activeFolderMenuAnchor = triggerBtn || null;
  activeFolderMenuRow = rowEl || null;
  rowEl?.classList.add("menu-open");
  triggerBtn?.setAttribute("aria-expanded", "true");

  menu.addEventListener("click", async (e) => {
    const itemBtn = e.target.closest(".chat-folder-menu-item");
    if (!itemBtn || itemBtn.disabled) return;
    e.stopPropagation();
    const targetParentId = itemBtn.dataset.targetParentId || null;
    closeAllFolderMenus();
    await moveFolderToParent(folderId, targetParentId, { restoreFocus: true });
  });
  bindFloatingFolderMenuKeys(menu, triggerBtn);
  const initialFocusItem =
    menu.querySelector('.chat-folder-menu-item[aria-checked="true"]:not([disabled])') ||
    menu.querySelector(".chat-folder-menu-item:not([disabled])");
  initialFocusItem?.focus();
}

export function openFolderActionsMenu(folderId, triggerBtn, rowEl) {
  const wasSame = activeFolderMenuAnchor === triggerBtn && activeFolderMenu;
  closeAllChatExportMenus();
  if (wasSame) return;

  const folder = getFolderById(folderId);
  if (!folder) return;
  const depth = getFolderDepth(folderId);
  const maxDepth = typeof MAX_FOLDER_DEPTH === "number" ? MAX_FOLDER_DEPTH : 5;
  const canNest = depth < maxDepth;

  const menu = document.createElement("div");
  menu.className = "chat-folder-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", `Actions for folder ${folder.name}`);
  menu.innerHTML = `
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="new-chat">
      <span class="chat-folder-menu-label">New Chat in Folder</span>
    </button>
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="new-subfolder"${canNest ? "" : " disabled"}>
      <span class="chat-folder-menu-label">${canNest ? "New Subfolder" : `Max Depth (${maxDepth} Levels)`}</span>
    </button>
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="settings">
      <span class="chat-folder-menu-label">Folder Settings...</span>
    </button>
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="rename">
      <span class="chat-folder-menu-label">Rename Folder</span>
    </button>
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="move">
      <span class="chat-folder-menu-label">Move Folder...</span>
    </button>
    <button type="button" class="chat-folder-menu-item" role="menuitem" data-folder-action="export">
      <span class="chat-folder-menu-label">Export Folder (.json)</span>
    </button>
    <div class="chat-folder-menu-divider"></div>
    <button type="button" class="chat-folder-menu-item danger" role="menuitem" data-folder-action="delete">
      <span class="chat-folder-menu-label">Delete Folder...</span>
    </button>
  `;

  document.body.appendChild(menu);
  positionFloatingFolderMenu(menu, triggerBtn);

  activeFolderMenu = menu;
  activeFolderMenuAnchor = triggerBtn;
  activeFolderMenuRow = rowEl;
  rowEl.classList.add("menu-open");
  triggerBtn.setAttribute("aria-expanded", "true");

  menu.addEventListener("click", async (e) => {
    const itemBtn = e.target.closest(".chat-folder-menu-item");
    if (!itemBtn || itemBtn.disabled) return;
    e.stopPropagation();
    const act = itemBtn.dataset.folderAction;
    closeAllFolderMenus();
    if (act === "new-chat") {
      createNewChatSessionInFolder(folderId);
    } else if (act === "new-subfolder") {
      await createChatFolder({ parentId: folderId, startRename: true });
    } else if (act === "settings") {
      openFolderSettingsDrawer(folderId);
    } else if (act === "rename") {
      startFolderInlineRename(folderId);
    } else if (act === "move") {
      openMoveFolderToParentMenu(folderId, triggerBtn, rowEl);
    } else if (act === "export") {
      await invokeLazyFeature("import_modal", "exportChatFolder", folderId);
    } else if (act === "delete") {
      await deleteChatFolder(folderId);
    }
  });
  bindFloatingFolderMenuKeys(menu, triggerBtn);
  menu.querySelector(".chat-folder-menu-item:not([disabled])")?.focus();
}

// ==========================================================================
// Folder Settings Slide-Over Drawer
// ==========================================================================

let folderSettingsDrawerBound = false;

export function renderFolderSettingsRagList(selectedIds) {
  const listEl = document.getElementById("folder-settings-rag-list");
  if (!listEl) return;
  const selectedSet = new Set(Array.isArray(selectedIds) ? selectedIds : []);
  const _ragModCols = typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("documents_drawer")?.ragCollections : null;
  const _ragCols = Array.isArray(_ragModCols) && _ragModCols.length > 0 ? _ragModCols : globalThis.ragCollections;
  const cols = Array.isArray(_ragCols) ? _ragCols : [];
  listEl.innerHTML = "";
  if (cols.length === 0) {
    const empty = document.createElement("div");
    empty.className = "folder-settings-rag-empty";
    empty.textContent = "No saved RAG collections available (offline or none created yet).";
    listEl.appendChild(empty);
    return;
  }
  for (const col of cols) {
    if (!col || !col.id) continue;
    const label = document.createElement("label");
    label.className = "folder-settings-rag-item";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = col.id;
    cb.checked = selectedSet.has(col.id);
    const span = document.createElement("span");
    span.textContent = col.name || col.id;
    label.appendChild(cb);
    label.appendChild(span);
    listEl.appendChild(label);
  }
}

export function syncFolderSettingsFormFromParams(params) {
  const p =
    typeof normalizeChatInferenceParams === "function"
      ? normalizeChatInferenceParams(params)
      : { temperature: 0.3, top_p: 0.9, max_tokens: null, num_ctx: null, reasoning_effort: "auto", custom_system_prompt: "" };
  const sysEl = document.getElementById("folder-settings-system-prompt");
  const tempEl = document.getElementById("folder-settings-temperature");
  const tempValEl = document.getElementById("folder-settings-temperature-val");
  const topPEl = document.getElementById("folder-settings-top-p");
  const topPValEl = document.getElementById("folder-settings-top-p-val");
  const maxTokEl = document.getElementById("folder-settings-max-tokens");
  const maxTokAutoBtn = document.getElementById("btn-folder-settings-max-tokens-auto");
  const ctxEl = document.getElementById("folder-settings-num-ctx");
  const reasoningGroup = document.getElementById("folder-settings-reasoning-effort");

  if (sysEl) sysEl.value = p.custom_system_prompt || "";
  if (tempEl) tempEl.value = p.temperature.toFixed(2);
  if (tempValEl) tempValEl.textContent = p.temperature.toFixed(2);
  if (topPEl) topPEl.value = p.top_p.toFixed(2);
  if (topPValEl) topPValEl.textContent = p.top_p.toFixed(2);
  if (maxTokEl) maxTokEl.value = p.max_tokens !== null ? String(p.max_tokens) : "";
  if (maxTokAutoBtn) maxTokAutoBtn.classList.toggle("active", p.max_tokens === null);
  if (ctxEl) ctxEl.value = p.num_ctx !== null ? String(p.num_ctx) : "";
  if (reasoningGroup) {
    const level = typeof normalizeReasoningEffort === "function"
      ? normalizeReasoningEffort(p.reasoning_effort)
      : (p.reasoning_effort || "auto");
    const btns = Array.from(reasoningGroup.querySelectorAll("[data-reasoning-effort]"));
    for (const btn of btns) {
      const isActive = btn.dataset.reasoningEffort === level;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    }
  }
}

let folderSettingsReturnFolderId = null;

export function openFolderSettingsDrawer(folderId) {
  const folder = getFolderById(folderId);
  const drawer = document.getElementById("folder-settings-drawer");
  if (!folder || !drawer) return;

  // Close competing right-side drawers cleanly via the shared coordinator
  if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("folder-settings");
  }
  const paramsDrawer = document.getElementById("chat-params-inspector");
  if (paramsDrawer && !paramsDrawer.classList.contains("collapsed")) {
    if (typeof setParamsInspectorOpen === "function") {
      setParamsInspectorOpen(false);
    } else {
      paramsDrawer.classList.add("collapsed");
      paramsDrawer.setAttribute("aria-hidden", "true");
    }
  }

  activeFolderSettingsId = folder.id;
  folderSettingsReturnFolderId = folder.id;
  const titleEl = document.getElementById("folder-settings-title");
  const nameEl = document.getElementById("folder-settings-name");
  if (titleEl) titleEl.textContent = `Folder Settings: ${folder.name}`;
  if (nameEl) nameEl.value = folder.name || "";

  syncFolderSettingsFormFromParams(folder.defaultInferenceParams || null);
  renderFolderSettingsRagList(folder.defaultRagCollectionIds || []);

  const _ragMod = typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule("documents_drawer") : null;
  const _existingRagCols =
    Array.isArray(_ragMod?.ragCollections) && _ragMod.ragCollections.length > 0
      ? _ragMod.ragCollections
      : Array.isArray(globalThis.ragCollections) && globalThis.ragCollections.length > 0
        ? globalThis.ragCollections
        : null;
  if (!_existingRagCols) {
    const loadRagAndRender = (ragMod) => {
      if (!ragMod) return;
      const done = () => {
        if (activeFolderSettingsId === folder.id) {
          const current = getFolderById(folder.id);
          renderFolderSettingsRagList(current ? current.defaultRagCollectionIds : []);
        }
      };
      if (typeof ragMod.fetchRagCollections === "function" && (!Array.isArray(ragMod.ragCollections) || ragMod.ragCollections.length === 0)) {
        Promise.resolve(ragMod.fetchRagCollections()).then(done).catch(() => {});
      } else {
        done();
      }
    };
    if (_ragMod) {
      loadRagAndRender(_ragMod);
    } else if (typeof ensureFeature === "function") {
      ensureFeature("documents_drawer").then(loadRagAndRender).catch(() => {});
    }
  }

  drawer.classList.remove("collapsed");
  drawer.removeAttribute("inert");
  drawer.setAttribute("aria-hidden", "false");
  renderChatHistorySidebar();
  nameEl?.focus();
}

export function closeFolderSettingsDrawer(options = {}) {
  const drawer = document.getElementById("folder-settings-drawer");
  const returnFolderId = activeFolderSettingsId || folderSettingsReturnFolderId;
  activeFolderSettingsId = null;
  folderSettingsReturnFolderId = null;
  if (drawer) {
    drawer.classList.add("collapsed");
    drawer.setAttribute("aria-hidden", "true");
    drawer.setAttribute("inert", "");
  }
  renderChatHistorySidebar();
  if (options.restoreFocus !== false && typeof document !== "undefined") {
    let target = null;
    if (returnFolderId && chatHistoryList) {
      const safeSelectorId = typeof CSS !== "undefined" && typeof CSS.escape === "function"
        ? CSS.escape(returnFolderId)
        : String(returnFolderId).replace(/"/g, '\\"');
      target =
        chatHistoryList.querySelector(`.chat-folder-row[data-folder-id="${safeSelectorId}"] .btn-folder-settings`) ||
        chatHistoryList.querySelector(`.chat-folder-row[data-folder-id="${safeSelectorId}"] .chat-folder-select-btn`);
    }
    if (!target) {
      target = document.getElementById("btn-new-folder") || document.getElementById("btn-new-chat");
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch { /* ignore */ }
    }
  }
}

export async function saveFolderSettingsFromDrawer() {
  if (!activeFolderSettingsId) return false;
  const folder = getFolderById(activeFolderSettingsId);
  if (!folder) {
    closeFolderSettingsDrawer();
    return false;
  }

  const nameEl = document.getElementById("folder-settings-name");
  const sysEl = document.getElementById("folder-settings-system-prompt");
  const tempEl = document.getElementById("folder-settings-temperature");
  const topPEl = document.getElementById("folder-settings-top-p");
  const maxTokEl = document.getElementById("folder-settings-max-tokens");
  const ctxEl = document.getElementById("folder-settings-num-ctx");
  const reasoningGroup = document.getElementById("folder-settings-reasoning-effort");
  const activeReasoningBtn = reasoningGroup ? reasoningGroup.querySelector("[data-reasoning-effort].active") : null;
  const ragListEl = document.getElementById("folder-settings-rag-list");

  const nextName = (nameEl?.value || "").trim().slice(0, 80);
  if (nextName) {
    folder.name = nextName;
  }

  const rawParams = {
    custom_system_prompt: sysEl ? sysEl.value : "",
    temperature: tempEl ? Number(tempEl.value) : 0.3,
    top_p: topPEl ? Number(topPEl.value) : 0.9,
    max_tokens: maxTokEl && maxTokEl.value.trim() ? parseInt(maxTokEl.value, 10) : null,
    num_ctx: ctxEl && ctxEl.value ? parseInt(ctxEl.value, 10) : null,
    reasoning_effort: activeReasoningBtn ? activeReasoningBtn.dataset.reasoningEffort : "auto",
  };
  const normalized =
    typeof normalizeChatInferenceParams === "function"
      ? normalizeChatInferenceParams(rawParams)
      : rawParams;
  const hasInf =
    typeof hasActiveInferenceOverrides === "function"
      ? hasActiveInferenceOverrides(normalized)
      : Boolean(normalized.custom_system_prompt);
  folder.defaultInferenceParams = hasInf ? normalized : null;

  if (ragListEl) {
    const checked = Array.from(ragListEl.querySelectorAll('input[type="checkbox"]:checked'))
      .map((cb) => cb.value)
      .filter((v) => typeof v === "string" && v.trim().length > 0);
    folder.defaultRagCollectionIds = Array.from(new Set(checked));
  }

  folder.updatedAt = new Date().toISOString();
  await chatHistoryStore.saveFolder(folder);
  closeFolderSettingsDrawer();
  if (typeof showToast === "function") {
    showToast(`Saved defaults for "${folder.name}"`, "success");
  }
  return true;
}

export function initFolderSettingsDrawer() {
  if (folderSettingsDrawerBound) return;
  const drawer = document.getElementById("folder-settings-drawer");
  if (!drawer) return;
  folderSettingsDrawerBound = true;

  const btnClose = document.getElementById("btn-close-folder-settings");
  const btnCancel = document.getElementById("btn-cancel-folder-settings");
  const btnSave = document.getElementById("btn-save-folder-settings");
  const btnReset = document.getElementById("btn-reset-folder-defaults");
  const tempEl = document.getElementById("folder-settings-temperature");
  const tempValEl = document.getElementById("folder-settings-temperature-val");
  const topPEl = document.getElementById("folder-settings-top-p");
  const topPValEl = document.getElementById("folder-settings-top-p-val");
  const maxTokEl = document.getElementById("folder-settings-max-tokens");
  const maxTokAutoBtn = document.getElementById("btn-folder-settings-max-tokens-auto");

  btnClose?.addEventListener("click", () => closeFolderSettingsDrawer());
  btnCancel?.addEventListener("click", () => closeFolderSettingsDrawer());
  btnSave?.addEventListener("click", () => saveFolderSettingsFromDrawer());
  btnReset?.addEventListener("click", () => {
    syncFolderSettingsFormFromParams(null);
  });

  tempEl?.addEventListener("input", () => {
    if (tempValEl) tempValEl.textContent = Number(tempEl.value).toFixed(2);
  });
  topPEl?.addEventListener("input", () => {
    if (topPValEl) topPValEl.textContent = Number(topPEl.value).toFixed(2);
  });
  maxTokEl?.addEventListener("input", () => {
    if (maxTokAutoBtn) maxTokAutoBtn.classList.toggle("active", !maxTokEl.value.trim());
  });
  maxTokAutoBtn?.addEventListener("click", () => {
    if (maxTokEl) maxTokEl.value = "";
    maxTokAutoBtn.classList.add("active");
  });

  const folderReasoningGroup = document.getElementById("folder-settings-reasoning-effort");
  if (folderReasoningGroup) {
    const folderReasoningBtns = Array.from(folderReasoningGroup.querySelectorAll("[data-reasoning-effort]"));
    for (const btn of folderReasoningBtns) {
      btn.addEventListener("click", () => {
        const chosen = typeof normalizeReasoningEffort === "function"
          ? normalizeReasoningEffort(btn.dataset.reasoningEffort)
          : (btn.dataset.reasoningEffort || "auto");
        for (const el of folderReasoningBtns) {
          const isActive = el.dataset.reasoningEffort === chosen;
          el.classList.toggle("active", isActive);
          el.setAttribute("aria-pressed", isActive ? "true" : "false");
        }
      });
    }
  }

  drawer.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeFolderSettingsDrawer();
    }
  });
}

// ==========================================================================
// Drag-and-Drop & Tree Keyboard Navigation Helpers
// ==========================================================================

export function readDragPayloadFromEvent(e) {
  if (activeDragPayload && activeDragPayload.type && activeDragPayload.id) {
    return activeDragPayload;
  }
  try {
    const raw = e?.dataTransfer?.getData("application/x-hugur-tree-item") || e?.dataTransfer?.getData("text/plain") || "";
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && (parsed.type === "chat" || parsed.type === "folder") && typeof parsed.id === "string") {
        return parsed;
      }
    }
  } catch { /* ignore */ }
  return null;
}

export function attachDropTargetHandlers(el, targetFolderId) {
  if (!el) return;
  el.addEventListener("dragover", (e) => {
    const payload = readDragPayloadFromEvent(e);
    if (!payload) return;
    if (payload.type === "folder") {
      const check = canMoveFolderToParent(payload.id, targetFolderId);
      if (!check.ok) {
        el.classList.remove("drag-over");
        el.classList.add("drag-invalid");
        return;
      }
    }
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
    el.classList.remove("drag-invalid");
    el.classList.add("drag-over");
  });
  el.addEventListener("dragleave", (e) => {
    if (!el.contains(e.relatedTarget)) {
      el.classList.remove("drag-over", "drag-invalid");
    }
  });
  el.addEventListener("drop", async (e) => {
    el.classList.remove("drag-over", "drag-invalid");
    const payload = readDragPayloadFromEvent(e);
    if (!payload) return;
    e.preventDefault();
    e.stopPropagation();
    activeDragPayload = null;
    if (payload.type === "chat") {
      await moveChatSessionToFolder(payload.id, targetFolderId);
    } else if (payload.type === "folder") {
      await moveFolderToParent(payload.id, targetFolderId);
    }
  });
}

let chatHistoryTreeKeyNavBound = false;

export function bindChatHistoryTreeKeyboardNav() {
  if (chatHistoryTreeKeyNavBound || !chatHistoryList) return;
  chatHistoryTreeKeyNavBound = true;

  chatHistoryList.addEventListener("keydown", (e) => {
    const target = e.target;
    if (!target || target.tagName === "INPUT" || target.tagName === "TEXTAREA") return;
    const focusableBtn = target.closest('[data-tree-focusable="true"]');
    if (!focusableBtn) return;

    const allFocusable = Array.from(chatHistoryList.querySelectorAll('[data-tree-focusable="true"]'));
    const idx = allFocusable.indexOf(focusableBtn);
    if (idx === -1) return;

    const nodeType = focusableBtn.dataset.treeType || "";
    const nodeId = focusableBtn.dataset.treeId || "";
    const parentFolderId = focusableBtn.dataset.parentFolderId || "";

    if (e.key === "ArrowDown") {
      e.preventDefault();
      const next = allFocusable[Math.min(allFocusable.length - 1, idx + 1)];
      if (e.shiftKey && next) {
        if (!chatSelectionMode) {
          (typeof __set_chatSelectionMode === "function" ? __set_chatSelectionMode(true) : (globalThis.chatSelectionMode = (true)));
        }
        if (nodeType === "chat" && !selectionAnchorId) {
          (typeof __set_selectionAnchorId === "function" ? __set_selectionAnchorId(nodeId) : (globalThis.selectionAnchorId = (nodeId)));
          selectedSessionIds.add(nodeId);
        }
        const nextType = next.dataset.treeType || "";
        const nextId = next.dataset.treeId || "";
        if (nextType === "chat" && nextId) {
          selectSessionRange(nextId, {
            restoreFocusSelector: `[data-tree-type="chat"][data-tree-id="${CSS.escape(nextId)}"]`,
          });
        } else {
          renderChatHistorySidebar();
          if (nextType && nextId) {
            chatHistoryList
              .querySelector(`[data-tree-type="${nextType}"][data-tree-id="${CSS.escape(nextId)}"]`)
              ?.focus();
          }
        }
      } else {
        next?.focus();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const prev = allFocusable[Math.max(0, idx - 1)];
      if (e.shiftKey && prev) {
        if (!chatSelectionMode) {
          (typeof __set_chatSelectionMode === "function" ? __set_chatSelectionMode(true) : (globalThis.chatSelectionMode = (true)));
        }
        if (nodeType === "chat" && !selectionAnchorId) {
          (typeof __set_selectionAnchorId === "function" ? __set_selectionAnchorId(nodeId) : (globalThis.selectionAnchorId = (nodeId)));
          selectedSessionIds.add(nodeId);
        }
        const prevType = prev.dataset.treeType || "";
        const prevId = prev.dataset.treeId || "";
        if (prevType === "chat" && prevId) {
          selectSessionRange(prevId, {
            restoreFocusSelector: `[data-tree-type="chat"][data-tree-id="${CSS.escape(prevId)}"]`,
          });
        } else {
          renderChatHistorySidebar();
          if (prevType && prevId) {
            chatHistoryList
              .querySelector(`[data-tree-type="${prevType}"][data-tree-id="${CSS.escape(prevId)}"]`)
              ?.focus();
          }
        }
      } else {
        prev?.focus();
      }
    } else if ((e.key === " " || e.code === "Space") && chatSelectionMode && nodeType === "chat" && nodeId) {
      e.preventDefault();
      toggleSessionSelected(nodeId, {
        restoreFocusSelector: `[data-tree-type="chat"][data-tree-id="${CSS.escape(nodeId)}"]`,
      });
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && chatSelectionMode) {
      e.preventDefault();
      const visibleIds = getVisibleSidebarSessionIds();
      for (const sid of visibleIds) {
        selectedSessionIds.add(sid);
      }
      if (!selectionAnchorId && visibleIds.length > 0) {
        (typeof __set_selectionAnchorId === "function" ? __set_selectionAnchorId(visibleIds[0]) : (globalThis.selectionAnchorId = (visibleIds[0])));
      }
      renderChatHistorySidebar();
      announceSelectionCount();
      if (nodeType && nodeId) {
        chatHistoryList
          .querySelector(`[data-tree-type="${nodeType}"][data-tree-id="${CSS.escape(nodeId)}"]`)
          ?.focus();
      }
    } else if (e.key === "ArrowRight" && nodeType === "folder") {
      e.preventDefault();
      const folder = getFolderById(nodeId);
      if (folder && !folder.isExpanded) {
        toggleFolderExpanded(nodeId, true).then(() => {
          const refreshed = chatHistoryList.querySelector(`[data-tree-type="folder"][data-tree-id="${CSS.escape(nodeId)}"]`);
          refreshed?.focus();
        });
      } else {
        const next = allFocusable[idx + 1];
        if (next && next.dataset.parentFolderId === nodeId) {
          next.focus();
        }
      }
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      if (nodeType === "folder") {
        const folder = getFolderById(nodeId);
        if (folder && folder.isExpanded) {
          toggleFolderExpanded(nodeId, false).then(() => {
            const refreshed = chatHistoryList.querySelector(`[data-tree-type="folder"][data-tree-id="${CSS.escape(nodeId)}"]`);
            refreshed?.focus();
          });
          return;
        }
      }
      if (parentFolderId) {
        const parentBtn = chatHistoryList.querySelector(`[data-tree-type="folder"][data-tree-id="${CSS.escape(parentFolderId)}"]`);
        parentBtn?.focus();
      }
    } else if (e.key === "F2") {
      if (chatSelectionMode) return;
      e.preventDefault();
      if (nodeType === "folder") {
        startFolderInlineRename(nodeId);
      } else if (nodeType === "chat") {
        startSidebarRename(nodeId);
      }
    } else if (e.key === "Escape") {
      if (hasOpenChatExportMenu()) {
        closeAllChatExportMenus();
      } else if (chatSelectionMode) {
        e.preventDefault();
        exitChatSelectionMode({
          restoreFocusToId: nodeType === "chat" ? nodeId : null,
          restoreFocusToSelectBtn: nodeType !== "chat",
        });
      }
    }
  });
}

export function hasOpenChatExportMenu() {
  return Boolean(
    activeRowExportMenu ||
    activeFolderMenu ||
    (typeof activeTagPopover !== "undefined" && activeTagPopover) ||
    (chatHeaderExportMenu && !chatHeaderExportMenu.classList.contains("hidden"))
  );
}

export function closeAllChatExportMenus(options) {
  const preserveTagPopover = Boolean(options && options.preserveTagPopover);
  if (chatHeaderExportMenu && !chatHeaderExportMenu.classList.contains("hidden")) {
    chatHeaderExportMenu.classList.add("hidden");
    btnExportCurrentChat?.setAttribute("aria-expanded", "false");
  }
  if (activeRowExportMenu) {
    activeRowExportMenu.remove();
    activeRowExportMenu = null;
  }
  if (activeRowExportRow) {
    activeRowExportRow.classList.remove("menu-open");
    const trigger = activeRowExportRow.querySelector(".btn-export-session");
    trigger?.setAttribute("aria-expanded", "false");
    activeRowExportRow = null;
  }
  closeAllFolderMenus();
  if (!preserveTagPopover && typeof closeChatTagPopover === "function") {
    closeChatTagPopover();
  }
}

export function handleExportMenuKeydown(e, menuEl, triggerEl) {
  const items = Array.from(menuEl.querySelectorAll(".chat-export-menu-item"));
  if (!items.length) return;
  const idx = items.indexOf(document.activeElement);
  if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    closeAllChatExportMenus();
    triggerEl?.focus();
  } else if (e.key === "ArrowDown") {
    e.preventDefault();
    e.stopPropagation();
    items[(idx + 1) % items.length].focus();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    e.stopPropagation();
    items[(idx - 1 + items.length) % items.length].focus();
  } else if (e.key === "Home") {
    e.preventDefault();
    e.stopPropagation();
    items[0].focus();
  } else if (e.key === "End") {
    e.preventDefault();
    e.stopPropagation();
    items[items.length - 1].focus();
  }
}

export function openRowExportMenu(sessionId, triggerBtn, rowEl) {
  const wasSame = activeRowExportRow === rowEl && activeRowExportMenu;
  closeAllChatExportMenus();
  if (wasSame) return;

  const menu = document.createElement("div");
  menu.className = "chat-export-menu floating";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", "Export conversation format");
  menu.innerHTML = `
    <button type="button" class="chat-export-menu-item" data-export-format="md" role="menuitem">
      <span>Export as Markdown (.md)</span>
    </button>
    <button type="button" class="chat-export-menu-item" data-export-format="json" role="menuitem">
      <span>Export as JSON (.json)</span>
    </button>
  `;

  document.body.appendChild(menu);
  const rect = triggerBtn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  let left = rect.left;
  let top = rect.bottom + 4;
  if (left + menuRect.width > window.innerWidth - 8) {
    left = Math.max(8, window.innerWidth - menuRect.width - 8);
  }
  if (top + menuRect.height > window.innerHeight - 8) {
    top = Math.max(8, rect.top - menuRect.height - 4);
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  activeRowExportMenu = menu;
  activeRowExportRow = rowEl;
  rowEl.classList.add("menu-open");
  triggerBtn.setAttribute("aria-expanded", "true");

  menu.addEventListener("click", (e) => {
    const itemBtn = e.target.closest(".chat-export-menu-item");
    if (!itemBtn) return;
    e.stopPropagation();
    const fmt = itemBtn.getAttribute("data-export-format") || "md";
    closeAllChatExportMenus();
    exportChatSession(sessionId, fmt);
  });
  menu.addEventListener("keydown", (e) => {
    handleExportMenuKeydown(e, menu, triggerBtn);
  });
}

export function createChatHistoryItemElement(session, searchQuery = "", precomputedSnippet = null) {
  const isActive = session.id === activeSessionId;
  const isRunning = isSessionGenerating(session.id);
  const isPinned = Boolean(session.pinned);
  const isSelectionMode = typeof chatSelectionMode === "boolean" && chatSelectionMode;
  const isSelected =
    isSelectionMode && typeof selectedSessionIds !== "undefined" && selectedSessionIds.has(session.id);
  const isEditing = !isSelectionMode && editingSessionId === session.id;
  const trimmedQuery = String(searchQuery || "").trim();
  const parsedQuery = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(trimmedQuery)
    : { textQuery: trimmedQuery };
  const snippetText = !isEditing && parsedQuery.textQuery
    ? (typeof precomputedSnippet === "string"
        ? precomputedSnippet
        : (typeof getChatSearchSnippet === "function" ? getChatSearchSnippet(session, parsedQuery.textQuery, 76) : ""))
    : "";
  const sessionTags = !isEditing && typeof normalizeChatTags === "function"
    ? normalizeChatTags(session.tags)
    : [];
  const hasTags = sessionTags.length > 0;
  const item = document.createElement("div");
  item.className = `chat-history-item${isActive ? " active" : ""}${isPinned ? " pinned" : ""}${isEditing ? " editing" : ""}${snippetText ? " has-snippet" : ""}${hasTags ? " has-tags" : ""}${isSelected ? " is-selected" : ""}`;
  item.dataset.sessionId = session.id;
  item.dataset.folderId = session.folderId || "";
  item.dataset.a11yEnhanced = "true";
  item.title = session.title || "Conversation";

  if (isEditing) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "chat-history-rename-input";
    input.value = session.title || "New Conversation";
    input.setAttribute("aria-label", "Rename conversation");
    input.maxLength = 120;

    let finished = false;
    const commit = (restoreFocus = false) => {
      if (finished) return;
      finished = true;
      const next = input.value.trim();
      const prev = session.title || "New Conversation";
      const returnSelector = editingSessionReturnSelector;
      editingSessionId = null;
      (typeof __set_editingSessionReturnSelector === "function" ? __set_editingSessionReturnSelector(null) : (globalThis.editingSessionReturnSelector = (null)));
      if (next && next !== prev) {
        renameChatSession(session.id, next);
        showToast("Conversation renamed", "info");
      } else {
        if (next) {
          session.titleEdited = true;
          saveChatSessions(session.id);
        }
        renderChatHistorySidebar();
      }
      if (restoreFocus) {
        restoreSidebarRenameFocus(session.id, returnSelector);
      }
    };
    const cancel = (restoreFocus = true) => {
      if (finished) return;
      finished = true;
      const returnSelector = editingSessionReturnSelector;
      editingSessionId = null;
      (typeof __set_editingSessionReturnSelector === "function" ? __set_editingSessionReturnSelector(null) : (globalThis.editingSessionReturnSelector = (null)));
      renderChatHistorySidebar();
      if (restoreFocus) {
        restoreSidebarRenameFocus(session.id, returnSelector);
      }
    };

    input.addEventListener("click", (e) => e.stopPropagation());
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        commit(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        cancel(true);
      }
    });
    input.addEventListener("blur", () => commit(false));
    item.appendChild(input);
    return item;
  }

  item.draggable = !isSelectionMode;
  item.addEventListener("dragstart", (e) => {
    if (chatSelectionMode) {
      e.preventDefault();
      return;
    }
    const payload = { type: "chat", id: session.id };
    activeDragPayload = payload;
    item.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-hugur-tree-item", JSON.stringify(payload));
      e.dataTransfer.setData("text/plain", JSON.stringify(payload));
    } catch { /* ignore */ }
  });
  item.addEventListener("dragend", () => {
    activeDragPayload = null;
    item.classList.remove("dragging");
  });

  const sessionTitle = session.title || "New Conversation";
  const leadingIcon = isPinned
    ? `<svg class="chat-history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 17v5"></path><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"></path></svg>`
    : `<svg class="chat-history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>`;

  const safeTitle = escapeHtml(session.title || "New Conversation");
  const snippetHtml = snippetText
    ? `<span class="chat-history-item-snippet">${renderSearchSnippetHtml(snippetText, parsedQuery.textQuery)}</span>`
    : "";
  const visibleRowTags = sessionTags.slice(0, 2);
  const overflowTagCount = Math.max(0, sessionTags.length - visibleRowTags.length);
  const tagsHtml = hasTags
    ? `<span class="chat-history-item-tags">${visibleRowTags
        .map((t) => `<span class="chat-history-item-tag">${escapeHtml(t)}</span>`)
        .join("")}${overflowTagCount > 0 ? `<span class="chat-history-item-tag chat-history-item-tag-overflow">+${overflowTagCount}</span>` : ""}</span>`
    : "";
  const safeParentAttr = escapeHtml(session.folderId || "");
  const checkboxHtml = isSelectionMode
    ? `<button type="button" class="chat-history-select-checkbox" role="checkbox" aria-checked="${isSelected ? "true" : "false"}" aria-label="${escapeHtml((isSelected ? "Deselect" : "Select") + " conversation: " + sessionTitle)}"><span class="chat-history-checkbox-box" aria-hidden="true">${isSelected ? `<svg viewBox="0 0 24 24" width="10" height="10" fill="none" stroke="currentColor" stroke-width="3" aria-hidden="true"><polyline points="20 6 9 17 4 12"></polyline></svg>` : ""}</span></button>`
    : "";
  item.innerHTML = `
    ${checkboxHtml}
    <button type="button" class="chat-history-item-content chat-history-select-btn" data-tree-focusable="true" data-tree-type="chat" data-tree-id="${escapeHtml(session.id)}" data-parent-folder-id="${safeParentAttr}" title="${safeTitle}" aria-current="${isActive ? "true" : "false"}">
      ${leadingIcon}
      <span class="chat-history-item-text">
        <span class="chat-history-item-title">${safeTitle}</span>
        ${snippetHtml}
        ${tagsHtml}
      </span>
    </button>
    <div class="chat-history-item-actions">
      ${isRunning ? `<span class="chat-generating-spinner" title="AI thinking & generating in background..." aria-label="Generating response"></span>` : ""}
      <div class="chat-history-row-buttons">
        <button type="button" class="btn-session-action btn-tag-session" title="Manage tags" aria-label="Manage conversation tags" aria-haspopup="dialog" aria-expanded="false">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"></path>
            <line x1="7" y1="7" x2="7.01" y2="7"></line>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-pin-session${isPinned ? " is-pinned" : ""}" title="${isPinned ? "Unpin conversation" : "Pin conversation"}" aria-label="${isPinned ? "Unpin conversation" : "Pin conversation"}" aria-pressed="${isPinned ? "true" : "false"}">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="${isPinned ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M12 17v5"></path>
            <path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"></path>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-move-session" title="Move to Folder" aria-label="Move conversation to folder" aria-haspopup="menu" aria-expanded="false">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
            <polyline points="12 11 15 14 12 17"></polyline>
            <line x1="9" y1="14" x2="15" y2="14"></line>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-regenerate-title-session${_titleRegeneratingSessions.has(session.id) ? " is-loading" : ""}" title="Regenerate Title" aria-label="Regenerate conversation title" aria-busy="${_titleRegeneratingSessions.has(session.id) ? "true" : "false"}"${_titleRegeneratingSessions.has(session.id) ? " disabled" : ""}>
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"></path>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-rename-session" title="Rename conversation" aria-label="Rename conversation">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M12 20h9"></path>
            <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-clone-session" title="Clone conversation" aria-label="Clone conversation: ${safeTitle}">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-export-session" title="Export conversation" aria-label="Export conversation" aria-haspopup="menu" aria-expanded="false">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
            <polyline points="7 10 12 15 17 10"></polyline>
            <line x1="12" y1="15" x2="12" y2="3"></line>
          </svg>
        </button>
        <button type="button" class="btn-session-action btn-archive-session" title="Archive conversation" aria-label="Archive conversation: ${safeTitle}">
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <polyline points="21 8 21 21 3 21 3 8"></polyline>
            <rect x="1" y="3" width="22" height="5" rx="1"></rect>
            <line x1="10" y1="12" x2="14" y2="12"></line>
          </svg>
        </button>
        ${renderAccessibleIconButtonHtml({
          label: `Delete conversation: ${sessionTitle}`,
          title: "Delete conversation",
          className: "btn-delete-session",
          iconHtml: `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
        })}
      </div>
    </div>
  `;

  const btnCheckbox = item.querySelector(".chat-history-select-checkbox");
  btnCheckbox?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const restoreFocusSelector = `[data-session-id="${CSS.escape(session.id)}"] .chat-history-select-checkbox`;
    if (e.shiftKey && selectionAnchorId) {
      selectSessionRange(session.id, { restoreFocusSelector });
    } else {
      toggleSessionSelected(session.id, { restoreFocusSelector });
    }
  });

  const btnSelect = item.querySelector(".chat-history-item-content") || item.querySelector(".chat-history-select-btn");
  btnSelect?.addEventListener("click", (e) => {
    const restoreFocusSelector = `[data-tree-type="chat"][data-tree-id="${CSS.escape(session.id)}"]`;
    if (e && e.shiftKey) {
      e.preventDefault();
      e.stopPropagation();
      if (!chatSelectionMode) {
        enterChatSelectionMode({ initialSessionId: session.id, restoreFocusSelector });
      } else if (selectionAnchorId) {
        selectSessionRange(session.id, { restoreFocusSelector });
      } else {
        toggleSessionSelected(session.id, { restoreFocusSelector });
      }
      return;
    }
    if (chatSelectionMode) {
      e?.preventDefault();
      e?.stopPropagation();
      toggleSessionSelected(session.id, { restoreFocusSelector });
      return;
    }
    const now = Date.now();
    if (lastSidebarClickId === session.id && (now - lastSidebarClickAt) < 380) {
      lastSidebarClickId = null;
      lastSidebarClickAt = 0;
      startSidebarRename(session.id, ".chat-history-select-btn");
      return;
    }
    lastSidebarClickId = session.id;
    lastSidebarClickAt = now;
    switchChatSession(session.id);
  });

  btnSelect?.addEventListener("dblclick", (e) => {
    if (chatSelectionMode) return;
    e.stopPropagation();
    startSidebarRename(session.id, ".chat-history-select-btn");
  });

  item.addEventListener("keydown", (e) => {
    if (e.key === "F2" && !chatSelectionMode) {
      e.preventDefault();
      startSidebarRename(session.id);
    }
  });

  const btnTag = item.querySelector(".btn-tag-session");
  btnTag?.addEventListener("click", (e) => {
    e.stopPropagation();
    openChatTagPopover(session.id, btnTag, item);
  });

  const btnPin = item.querySelector(".btn-pin-session");
  btnPin?.addEventListener("click", (e) => togglePinChatSession(session.id, e));

  const btnMove = item.querySelector(".btn-move-session");
  btnMove?.addEventListener("click", (e) => {
    e.stopPropagation();
    openMoveToFolderMenu(session.id, btnMove, item);
  });

  const btnRegenTitle = item.querySelector(".btn-regenerate-title-session");
  btnRegenTitle?.addEventListener("click", (e) => {
    e.stopPropagation();
    requestSessionTitleGeneration(session.id, { force: true, triggerEl: btnRegenTitle });
  });

  const btnRename = item.querySelector(".btn-rename-session");
  btnRename?.addEventListener("click", (e) => {
    e.stopPropagation();
    startSidebarRename(session.id, ".btn-rename-session");
  });

  const btnClone = item.querySelector(".btn-clone-session");
  btnClone?.addEventListener("click", (e) => {
    e.stopPropagation();
    cloneOrSplitChatSession(session.id);
  });

  const btnExport = item.querySelector(".btn-export-session");
  btnExport?.addEventListener("click", (e) => {
    e.stopPropagation();
    openRowExportMenu(session.id, btnExport, item);
  });

  const btnArchive = item.querySelector(".btn-archive-session");
  btnArchive?.addEventListener("click", (e) => archiveChatSession(session.id, e));

  const btnDel = item.querySelector(".btn-delete-session");
  btnDel?.addEventListener("click", (e) => deleteChatSession(session.id, e));

  return item;
}

export function announceChatHistorySearchStatus(message) {
  if (
    typeof window !== "undefined" &&
    window.HugurA11y &&
    typeof window.HugurA11y.announceStatus === "function"
  ) {
    window.HugurA11y.announceStatus(message);
  }
}

export function createChatFolderNodeElement(folder, depth, ctx) {
  const {
    childrenByParent,
    sessionsByFolder,
    countByFolder,
    isSearching,
    expandedSearchIds,
    renderRow,
  } = ctx;

  const node = document.createElement("div");
  node.className = "chat-folder-node";
  node.dataset.folderId = folder.id;
  node.dataset.depth = String(depth);
  node.dataset.a11yEnhanced = "true";

  const isEditing = typeof editingFolderId !== "undefined" && editingFolderId === folder.id;
  const isExpanded = isSearching ? expandedSearchIds.has(folder.id) : Boolean(folder.isExpanded);
  const isSettingsOpen = typeof activeFolderSettingsId !== "undefined" && activeFolderSettingsId === folder.id;
  const chatCount = countByFolder.get(folder.id) || 0;
  const hasDefaults = hasFolderConfiguredDefaults(folder);

  const row = document.createElement("div");
  row.className = `chat-folder-row${isExpanded ? " expanded" : ""}${isEditing ? " editing" : ""}${isSettingsOpen ? " settings-open" : ""}`;
  row.dataset.folderId = folder.id;

  if (isEditing) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "chat-history-rename-input chat-folder-rename-input";
    input.value = folder.name || "New Folder";
    input.setAttribute("aria-label", "Rename folder");
    input.maxLength = 80;

    let finished = false;
    const restoreFolderFocus = () => {
      if (!chatHistoryList) return;
      const safeSelectorId = typeof CSS !== "undefined" && typeof CSS.escape === "function"
        ? CSS.escape(folder.id)
        : String(folder.id).replace(/"/g, '\\"');
      const target =
        chatHistoryList.querySelector(`.chat-folder-row[data-folder-id="${safeSelectorId}"] .chat-folder-select-btn`) ||
        document.getElementById("btn-new-folder");
      if (target && typeof target.focus === "function") {
        try { target.focus(); } catch { /* ignore */ }
      }
    };
    const commit = (restoreFocus = false) => {
      if (finished) return;
      finished = true;
      const next = input.value.trim();
      const prev = folder.name || "New Folder";
      editingFolderId = null;
      if (next && next !== prev) {
        Promise.resolve(renameChatFolder(folder.id, next)).finally(() => {
          if (restoreFocus) restoreFolderFocus();
        });
      } else {
        renderChatHistorySidebar();
        if (restoreFocus) restoreFolderFocus();
      }
    };
    const cancel = (restoreFocus = false) => {
      if (finished) return;
      finished = true;
      editingFolderId = null;
      renderChatHistorySidebar();
      if (restoreFocus) restoreFolderFocus();
    };
    input.addEventListener("click", (e) => e.stopPropagation());
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        commit(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        cancel(true);
      }
    });
    input.addEventListener("blur", () => commit(false));
    row.appendChild(input);
    node.appendChild(row);
    return node;
  }

  row.draggable = true;
  row.addEventListener("dragstart", (e) => {
    const payload = { type: "folder", id: folder.id };
    activeDragPayload = payload;
    row.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-hugur-tree-item", JSON.stringify(payload));
      e.dataTransfer.setData("text/plain", JSON.stringify(payload));
    } catch { /* ignore */ }
  });
  row.addEventListener("dragend", () => {
    activeDragPayload = null;
    row.classList.remove("dragging");
  });
  attachDropTargetHandlers(row, folder.id);

  const safeName = escapeHtml(folder.name || "New Folder");
  const safeId = escapeHtml(folder.id);
  const safeParent = escapeHtml(folder.parentId || "");
  row.innerHTML = `
    <button type="button" class="chat-folder-select-btn" data-tree-focusable="true" data-tree-type="folder" data-tree-id="${safeId}" data-parent-folder-id="${safeParent}" aria-expanded="${isExpanded ? "true" : "false"}" title="${safeName}">
      <svg class="chat-folder-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <polyline points="9 18 15 12 9 6"></polyline>
      </svg>
      <svg class="chat-folder-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
      </svg>
      <span class="chat-folder-name">${safeName}</span>
      ${hasDefaults ? `<span class="chat-folder-defaults-dot" title="Folder has custom prompt or RAG defaults" aria-hidden="true"></span>` : ""}
      <span class="chat-folder-count" aria-label="${chatCount} chats">${chatCount}</span>
    </button>
    <div class="chat-folder-actions">
      <button type="button" class="btn-folder-action btn-folder-new-chat" title="New Chat in ${safeName}" aria-label="New Chat in ${safeName}">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <line x1="12" y1="5" x2="12" y2="19"></line>
          <line x1="5" y1="12" x2="19" y2="12"></line>
        </svg>
      </button>
      <button type="button" class="btn-folder-action btn-folder-settings" title="Folder Settings: ${safeName}" aria-label="Folder Settings: ${safeName}">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <line x1="4" y1="21" x2="4" y2="14"></line>
          <line x1="4" y1="10" x2="4" y2="3"></line>
          <line x1="12" y1="21" x2="12" y2="12"></line>
          <line x1="12" y1="8" x2="12" y2="3"></line>
          <line x1="20" y1="21" x2="20" y2="16"></line>
          <line x1="20" y1="12" x2="20" y2="3"></line>
          <line x1="1" y1="14" x2="7" y2="14"></line>
          <line x1="9" y1="8" x2="15" y2="8"></line>
          <line x1="17" y1="16" x2="23" y2="16"></line>
        </svg>
      </button>
      <button type="button" class="btn-folder-action btn-folder-more" title="More folder actions" aria-label="More actions for ${safeName}" aria-haspopup="menu" aria-expanded="false">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="12" cy="12" r="1"></circle>
          <circle cx="19" cy="12" r="1"></circle>
          <circle cx="5" cy="12" r="1"></circle>
        </svg>
      </button>
    </div>
  `;

  const selectBtn = row.querySelector(".chat-folder-select-btn");
  selectBtn?.addEventListener("click", () => {
    toggleFolderExpanded(folder.id);
  });
  selectBtn?.addEventListener("dblclick", (e) => {
    e.stopPropagation();
    startFolderInlineRename(folder.id);
  });

  const btnNewChatInFolder = row.querySelector(".btn-folder-new-chat");
  btnNewChatInFolder?.addEventListener("click", (e) => {
    e.stopPropagation();
    createNewChatSessionInFolder(folder.id);
  });

  const btnSettings = row.querySelector(".btn-folder-settings");
  btnSettings?.addEventListener("click", (e) => {
    e.stopPropagation();
    openFolderSettingsDrawer(folder.id);
  });

  const btnMore = row.querySelector(".btn-folder-more");
  btnMore?.addEventListener("click", (e) => {
    e.stopPropagation();
    openFolderActionsMenu(folder.id, btnMore, row);
  });

  node.appendChild(row);

  if (isExpanded) {
    const childFolders = childrenByParent.get(folder.id) || [];
    const folderSessions = sessionsByFolder.get(folder.id) || [];
    const childrenContainer = document.createElement("div");
    childrenContainer.className = "chat-folder-children";
    childrenContainer.setAttribute("role", "group");

    for (const sub of childFolders) {
      childrenContainer.appendChild(createChatFolderNodeElement(sub, depth + 1, ctx));
    }
    for (const sess of folderSessions) {
      childrenContainer.appendChild(renderRow(sess));
    }
    if (childFolders.length === 0 && folderSessions.length === 0) {
      const emptyEl = document.createElement("div");
      emptyEl.className = "chat-folder-empty";
      emptyEl.textContent = "Empty folder";
      childrenContainer.appendChild(emptyEl);
    }
    node.appendChild(childrenContainer);
  }

  return node;
}

function findSidebarRowBySessionId(sessionId) {
  if (!chatHistoryList || !sessionId || typeof chatHistoryList.querySelector !== "function") {
    return null;
  }
  const escaped =
    typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(String(sessionId))
      : String(sessionId).replace(/["\\]/g, "\\$&");
  return (
    chatHistoryList.querySelector(`.chat-history-item[data-session-id="${escaped}"]`) ||
    chatHistoryList.querySelector(`.chat-history-item[data-id="${escaped}"]`)
  );
}

export function patchSidebarActiveSession(prevId, nextId) {
  if (!chatHistoryList || typeof chatHistoryList.querySelector !== "function") {
    renderChatHistorySidebar();
    return false;
  }
  const nextIsEphemeral = Boolean(
    nextId && typeof isTemporarySession === "function" && isTemporarySession(nextId)
  );
  const nextRow = nextId && !nextIsEphemeral ? findSidebarRowBySessionId(nextId) : null;
  if (nextId && !nextIsEphemeral && !nextRow) {
    renderChatHistorySidebar();
    return false;
  }

  let clearedPrev = false;
  if (prevId && prevId !== nextId) {
    const prevRow = findSidebarRowBySessionId(prevId);
    if (prevRow) {
      prevRow.classList.remove("active");
      const prevBtn = prevRow.querySelector(".chat-history-select-btn");
      if (prevBtn) prevBtn.setAttribute("aria-current", "false");
      clearedPrev = true;
    }
  }
  if (!clearedPrev && typeof chatHistoryList.querySelectorAll === "function") {
    const activeRows = chatHistoryList.querySelectorAll(".chat-history-item.active");
    for (let i = 0; i < activeRows.length; i++) {
      const row = activeRows[i];
      const rowId = row.dataset?.sessionId || row.dataset?.id || "";
      if (rowId !== nextId) {
        row.classList.remove("active");
        const btn = row.querySelector(".chat-history-select-btn");
        if (btn) btn.setAttribute("aria-current", "false");
      }
    }
  }

  if (nextRow) {
    nextRow.classList.add("active");
    const nextBtn = nextRow.querySelector(".chat-history-select-btn");
    if (nextBtn) nextBtn.setAttribute("aria-current", "true");
  }
  return true;
}

export function patchSidebarSelectionState(changedIds) {
  if (!chatHistoryList || !chatSelectionMode || typeof chatHistoryList.querySelector !== "function") {
    renderChatHistorySidebar();
    return false;
  }
  const ids = Array.from(new Set(Array.isArray(changedIds) ? changedIds.filter(Boolean) : []));
  const targets = [];
  for (let i = 0; i < ids.length; i++) {
    const id = ids[i];
    const row = findSidebarRowBySessionId(id);
    if (!row) {
      renderChatHistorySidebar();
      return false;
    }
    const checkbox = row.querySelector(".chat-history-select-checkbox");
    const checkboxBox = checkbox ? checkbox.querySelector(".chat-history-checkbox-box") : null;
    if (!checkbox || !checkboxBox) {
      renderChatHistorySidebar();
      return false;
    }
    targets.push({ id, row, checkbox, checkboxBox });
  }

  for (let i = 0; i < targets.length; i++) {
    const { id, row, checkbox, checkboxBox } = targets[i];
    const isSelected = typeof selectedSessionIds !== "undefined" && selectedSessionIds.has(id);
    row.classList.toggle("is-selected", isSelected);
    checkbox.setAttribute("aria-checked", isSelected ? "true" : "false");
    const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === id) : null;
    const sessionTitle = (session && session.title) || "New Conversation";
    checkbox.setAttribute("aria-label", `${isSelected ? "Deselect" : "Select"} conversation: ${sessionTitle}`);
    if (isSelected) {
      if (!checkboxBox.querySelector("svg")) {
        checkboxBox.innerHTML = `<svg viewBox="0 0 24 24" width="10" height="10" fill="none" stroke="currentColor" stroke-width="3" aria-hidden="true"><polyline points="20 6 9 17 4 12"></polyline></svg>`;
      }
    } else if (checkboxBox.firstChild) {
      checkboxBox.textContent = "";
    }
  }

  if (typeof syncBulkSelectionUi === "function") {
    syncBulkSelectionUi();
  }
  return true;
}

export function patchSidebarGeneratingState(sessionId, isRunning) {
  if (sessionId && typeof isTemporarySession === "function" && isTemporarySession(sessionId)) {
    return true;
  }
  if (!chatHistoryList || !sessionId || typeof chatHistoryList.querySelector !== "function") {
    renderChatHistorySidebar();
    return false;
  }
  const row = findSidebarRowBySessionId(sessionId);
  if (!row) {
    renderChatHistorySidebar();
    return false;
  }
  const actionsEl = row.querySelector(".chat-history-item-actions");
  if (!actionsEl) {
    renderChatHistorySidebar();
    return false;
  }
  const existingSpinner = actionsEl.querySelector(".chat-generating-spinner");
  const running = Boolean(isRunning);
  if (running && !existingSpinner) {
    const spinner = document.createElement("span");
    spinner.className = "chat-generating-spinner";
    spinner.title = "AI thinking & generating in background...";
    spinner.setAttribute("aria-label", "Generating response");
    actionsEl.insertBefore(spinner, actionsEl.firstChild);
  } else if (!running && existingSpinner) {
    existingSpinner.remove();
  }
  return true;
}

export function renderChatHistorySidebar(options = {}) {
  if (typeof uiState === "undefined") {
    globalThis.uiState = globalThis;
  }
  if (!chatHistoryList) return;
  if (typeof cancelPendingChatHistorySearch === "function") {
    cancelPendingChatHistorySearch();
  }
  const announceSearch = Boolean(options && options.announceSearch);
  const preserveTagPopover = Boolean(options && options.preserveTagPopover);
  const rebindPreservedTagPopover = () => {
    if (
      !preserveTagPopover ||
      typeof activeTagPopover === "undefined" ||
      !activeTagPopover ||
      typeof activeTagPopoverSessionId === "undefined" ||
      !activeTagPopoverSessionId
    ) {
      return;
    }
    const hadRowAnchor = Boolean(typeof activeTagPopoverRow !== "undefined" && activeTagPopoverRow);
    const hasDisconnectedAnchor = Boolean(
      typeof activeTagPopoverAnchor !== "undefined" &&
      activeTagPopoverAnchor &&
      !activeTagPopoverAnchor.isConnected
    );
    if (!hadRowAnchor && !hasDisconnectedAnchor) {
      return;
    }
    const rows =
      typeof chatHistoryList.querySelectorAll === "function"
        ? Array.from(chatHistoryList.querySelectorAll(".chat-history-item"))
        : [];
    const newRow =
      rows.find((el) => el && el.dataset && el.dataset.sessionId === activeTagPopoverSessionId) || null;
    const newAnchor =
      newRow && typeof newRow.querySelector === "function"
        ? newRow.querySelector(".btn-tag-session")
        : null;
    if (newRow && newAnchor) {
      (typeof __set_activeTagPopoverRow === "function" ? __set_activeTagPopoverRow(newRow) : (globalThis.activeTagPopoverRow = (newRow)));
      (typeof __set_activeTagPopoverAnchor === "function" ? __set_activeTagPopoverAnchor(newAnchor) : (globalThis.activeTagPopoverAnchor = (newAnchor)));
      newRow.classList.add("menu-open");
      newAnchor.classList.add("is-open");
      newAnchor.setAttribute("aria-expanded", "true");
      if (typeof positionChatTagPopover === "function") {
        positionChatTagPopover(activeTagPopover, newAnchor);
      }
    } else {
      if (typeof activeTagPopoverRow !== "undefined") (typeof __set_activeTagPopoverRow === "function" ? __set_activeTagPopoverRow(null) : (globalThis.activeTagPopoverRow = (null)));
      if (typeof activeTagPopoverAnchor !== "undefined") (typeof __set_activeTagPopoverAnchor === "function" ? __set_activeTagPopoverAnchor(null) : (globalThis.activeTagPopoverAnchor = (null)));
    }
  };
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus({ preserveTagPopover });
  }
  if (typeof renderChatTagFilterBar === "function") renderChatTagFilterBar();
  chatHistoryList.innerHTML = "";
  lastRenderedVisibleSessionIds = [];

  const foldersList =
    typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : [];
  const sessionsList = Array.isArray(chatSessions)
    ? chatSessions.filter((s) => s && !s.ephemeral && !s.archived)
    : [];
  if (typeof updateArchivedChatsCountBadge === "function") {
    updateArchivedChatsCountBadge();
  }

  if (sessionsList.length === 0 && foldersList.length === 0) {
    chatHistoryList.innerHTML = `<div class="chat-history-empty" style="padding: 16px 10px; font-size: 11.5px; color: var(--text-dim); text-align: center;">No saved conversations</div>`;
    rebindPreservedTagPopover();
    if (typeof syncBulkSelectionUi === "function") syncBulkSelectionUi();
    if (announceSearch) announceChatHistorySearchStatus("Search cleared. Showing 0 saved conversations");
    return;
  }

  const query = typeof chatHistorySearchQuery === "string" ? chatHistorySearchQuery.trim() : "";
  const hasTagFilters = typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set && activeChatTagFilters.size > 0;
  const isSearching = query.length > 0 || hasTagFilters;
  const parsedQuery = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(query)
    : { textQuery: query };
  const queryLower = parsedQuery.textQuery.toLowerCase();
  const trimmedQuery = query;
  const backfillState =
    typeof chatHistoryStore !== "undefined" && typeof chatHistoryStore.getSearchBackfillState === "function"
      ? chatHistoryStore.getSearchBackfillState()
      : { status: "idle", total: 0, indexed: 0, error: null };

  const triggerBackfillRetry = () => {
    if (typeof chatHistoryStore !== "undefined" && typeof chatHistoryStore.ensureSearchIndexBackfill === "function") {
      chatHistoryStore.ensureSearchIndexBackfill(
        handleSidebarSearchBackfillUpdate,
        { forceRetry: true }
      );
    }
  };

  const candidateFragment =
    typeof document !== "undefined" && typeof document.createDocumentFragment === "function"
      ? document.createDocumentFragment()
      : null;
  const useFragment = Boolean(
    candidateFragment &&
    typeof candidateFragment.appendChild === "function" &&
    (candidateFragment.nodeType === 11 || chatHistoryList.nodeType === 1)
  );
  const targetContainer = useFragment ? candidateFragment : chatHistoryList;

  if (trimmedQuery && backfillState.status === "running") {
    const statusEl = document.createElement("div");
    statusEl.className = "chat-history-search-status";
    statusEl.setAttribute("role", "status");
    statusEl.setAttribute("aria-live", "polite");
    if (statusEl.dataset) statusEl.dataset.a11yEnhanced = "true";
    statusEl.textContent = "Indexing saved chats...";
    targetContainer.appendChild(statusEl);
  } else if (trimmedQuery && backfillState.status === "error") {
    const errorEl = document.createElement("div");
    errorEl.className = "chat-history-search-error";
    errorEl.setAttribute("role", "alert");
    if (errorEl.dataset) errorEl.dataset.a11yEnhanced = "true";
    const msgSpan = document.createElement("span");
    msgSpan.textContent = "Could not index all older chats for search.";
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "chat-history-search-retry-btn";
    retryBtn.textContent = "Retry";
    retryBtn.setAttribute("aria-label", "Retry indexing saved chats");
    retryBtn.addEventListener("click", triggerBackfillRetry);
    errorEl.appendChild(msgSpan);
    errorEl.appendChild(retryBtn);
    targetContainer.appendChild(errorEl);
  }

  const snippetBySessionId = new Map();
  let filtered;
  if (isSearching && typeof matchChatSearchWithSnippet === "function") {
    filtered = [];
    for (let i = 0; i < sessionsList.length; i++) {
      const s = sessionsList[i];
      const matchResult = matchChatSearchWithSnippet(s, query, 76);
      if (matchResult.matched) {
        filtered.push(s);
        snippetBySessionId.set(s.id, matchResult.snippet);
      }
    }
  } else if (typeof matchesChatSearch === "function") {
    filtered = sessionsList.filter((s) => matchesChatSearch(s, query));
  } else {
    filtered = sessionsList.slice();
  }

  const validFolderIds = new Set(foldersList.filter((f) => f && f.id).map((f) => f.id));
  const folderById = new Map(foldersList.filter((f) => f && f.id).map((f) => [f.id, f]));

  const visibleFolderIds = new Set();
  const expandedSearchIds = new Set();

  if (isSearching) {
    for (const s of filtered) {
      if (s && s.folderId && validFolderIds.has(s.folderId)) {
        let cur = folderById.get(s.folderId);
        const seen = new Set();
        while (cur && !seen.has(cur.id)) {
          seen.add(cur.id);
          visibleFolderIds.add(cur.id);
          expandedSearchIds.add(cur.id);
          cur = cur.parentId && validFolderIds.has(cur.parentId) ? folderById.get(cur.parentId) : null;
        }
      }
    }
    if (queryLower) {
      for (const f of foldersList) {
        if (f && typeof f.name === "string" && f.name.toLowerCase().includes(queryLower)) {
          let cur = f;
          const seen = new Set();
          while (cur && !seen.has(cur.id)) {
            seen.add(cur.id);
            visibleFolderIds.add(cur.id);
            if (cur.id !== f.id) expandedSearchIds.add(cur.id);
            cur = cur.parentId && validFolderIds.has(cur.parentId) ? folderById.get(cur.parentId) : null;
          }
        }
      }
    }
  } else {
    for (const id of validFolderIds) visibleFolderIds.add(id);
  }

  if (filtered.length === 0 && visibleFolderIds.size === 0) {
    if (trimmedQuery && (backfillState.status === "running" || backfillState.status === "error")) {
      if (useFragment) {
        chatHistoryList.appendChild(targetContainer);
      }
      rebindPreservedTagPopover();
      if (typeof syncBulkSelectionUi === "function") syncBulkSelectionUi();
      return;
    }
    chatHistoryList.innerHTML = `<div class="chat-history-empty" style="padding: 16px 10px; font-size: 11.5px; color: var(--text-dim); text-align: center;">No matching conversations</div>`;
    rebindPreservedTagPopover();
    if (typeof syncBulkSelectionUi === "function") syncBulkSelectionUi();
    if (announceSearch) announceChatHistorySearchStatus("No matching conversations");
    return;
  }

  const sortFn = typeof sortSessionsByUpdatedDesc === "function" ? sortSessionsByUpdatedDesc : () => 0;
  const baseRenderRow = typeof createChatHistoryItemElement === "function"
    ? (session) =>
        createChatHistoryItemElement(
          session,
          trimmedQuery,
          isSearching && snippetBySessionId.has(session.id) ? snippetBySessionId.get(session.id) : null
        )
    : (session) => {
        const isActive = session.id === activeSessionId;
        const isRunning = typeof isSessionGenerating === "function" && isSessionGenerating(session.id);
        const sessionTitle = session.title || "New Conversation";
        const item = document.createElement("div");
        item.className = "chat-history-item" + (isActive ? " active" : "");
        item.dataset.id = session.id;
        if (item.dataset) item.dataset.a11yEnhanced = "true";
        item.innerHTML = `
          <button type="button" class="chat-history-item-content chat-history-select-btn" title="${escapeHtml(sessionTitle)}" aria-current="${isActive ? "true" : "false"}">
            <svg class="chat-history-item-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path>
            </svg>
            <span class="chat-history-item-title">${escapeHtml(sessionTitle)}</span>
          </button>
          <div class="chat-history-item-actions">
            ${isRunning ? `<span class="chat-generating-spinner" title="AI thinking & generating in background..." aria-label="Generating response"></span>` : ""}
            ${renderAccessibleIconButtonHtml({
              label: `Delete conversation: ${sessionTitle}`,
              title: "Delete conversation",
              className: "btn-delete-session",
              iconHtml: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
            })}
          </div>
        `;
        const btnSelect = item.querySelector(".chat-history-item-content") || item.querySelector(".chat-history-select-btn");
        btnSelect?.addEventListener("click", () => switchChatSession(session.id));
        const btnDel = item.querySelector(".btn-delete-session");
        btnDel?.addEventListener("click", (e) => deleteChatSession(session.id, e));
        return item;
      };
  const renderRow = (session) => {
    if (session && session.id) {
      lastRenderedVisibleSessionIds.push(session.id);
    }
    return baseRenderRow(session);
  };

  // 1. PINNED section (always visible at top regardless of assigned folderId)
  const pinnedSessions = filtered.filter((s) => Boolean(s.pinned)).sort(sortFn);
  const unpinnedSessions = filtered.filter((s) => !s.pinned).sort(sortFn);

  if (pinnedSessions.length > 0) {
    const pinnedHeader = document.createElement("div");
    pinnedHeader.className = "chat-history-group-header";
    pinnedHeader.dataset.group = "pinned";
    if (pinnedHeader.dataset) pinnedHeader.dataset.a11yEnhanced = "true";
    pinnedHeader.textContent = "Pinned";
    targetContainer.appendChild(pinnedHeader);

    pinnedSessions.forEach((session) => {
      targetContainer.appendChild(renderRow(session));
    });
  }

  // 2. FOLDERS tree section
  const visibleFolders = foldersList.filter((f) => f && visibleFolderIds.has(f.id));
  if (visibleFolders.length > 0) {
    const childrenByParent = new Map();
    for (const f of visibleFolders) {
      const pid = f.parentId && visibleFolderIds.has(f.parentId) ? f.parentId : null;
      if (!childrenByParent.has(pid)) childrenByParent.set(pid, []);
      childrenByParent.get(pid).push(f);
    }

    const sessionsByFolder = new Map();
    for (const s of unpinnedSessions) {
      if (s.folderId && visibleFolderIds.has(s.folderId)) {
        if (!sessionsByFolder.has(s.folderId)) sessionsByFolder.set(s.folderId, []);
        sessionsByFolder.get(s.folderId).push(s);
      }
    }

    // Count all matching sessions (including pinned) assigned to each folder subtree
    const directAllByFolder = new Map();
    for (const s of filtered) {
      if (s.folderId && validFolderIds.has(s.folderId)) {
        directAllByFolder.set(s.folderId, (directAllByFolder.get(s.folderId) || 0) + 1);
      }
    }
    const countByFolder = new Map();
    function computeSubtreeCount(fid, visited = new Set()) {
      if (countByFolder.has(fid)) return countByFolder.get(fid);
      if (visited.has(fid)) return 0;
      visited.add(fid);
      let total = directAllByFolder.get(fid) || 0;
      const kids = childrenByParent.get(fid) || [];
      for (const kid of kids) {
        total += computeSubtreeCount(kid.id, visited);
      }
      countByFolder.set(fid, total);
      return total;
    }
    for (const f of visibleFolders) computeSubtreeCount(f.id);

    const foldersHeader = document.createElement("div");
    foldersHeader.className = "chat-history-group-header chat-history-drop-zone";
    foldersHeader.dataset.group = "folders";
    if (foldersHeader.dataset) foldersHeader.dataset.a11yEnhanced = "true";
    foldersHeader.textContent = "Folders";
    if (typeof attachDropTargetHandlers === "function") {
      attachDropTargetHandlers(foldersHeader, null);
    }
    targetContainer.appendChild(foldersHeader);

    const rootFolders = childrenByParent.get(null) || [];
    const ctx = {
      childrenByParent,
      sessionsByFolder,
      countByFolder,
      isSearching,
      expandedSearchIds,
      renderRow,
    };
    if (typeof createChatFolderNodeElement === "function") {
      for (const rootFolder of rootFolders) {
        targetContainer.appendChild(createChatFolderNodeElement(rootFolder, 1, ctx));
      }
    }
  }

  // 3. SAVED CHATS section (ungrouped unpinned sessions + drop zone to unfile)
  const ungroupedSessions = unpinnedSessions.filter(
    (s) => !s.folderId || !validFolderIds.has(s.folderId)
  );

  if (ungroupedSessions.length > 0 || visibleFolders.length > 0) {
    if (pinnedSessions.length > 0 || visibleFolders.length > 0) {
      const savedHeader = document.createElement("div");
      savedHeader.className = "chat-history-group-header chat-history-drop-zone";
      savedHeader.dataset.group = "saved";
      if (savedHeader.dataset) savedHeader.dataset.a11yEnhanced = "true";
      savedHeader.textContent = "Saved Chats";
      if (typeof attachDropTargetHandlers === "function") {
        attachDropTargetHandlers(savedHeader, null);
      }
      targetContainer.appendChild(savedHeader);
    }

    if (visibleFolders.length > 0 && typeof document.createElement === "function") {
      const savedDropWrap = document.createElement("div");
      if (typeof savedDropWrap.appendChild === "function") {
        savedDropWrap.className = "chat-history-drop-zone";
        savedDropWrap.dataset.dropZone = "saved";
        if (savedDropWrap.dataset) savedDropWrap.dataset.a11yEnhanced = "true";
        if (typeof attachDropTargetHandlers === "function") {
          attachDropTargetHandlers(savedDropWrap, null);
        }
        ungroupedSessions.forEach((session) => {
          savedDropWrap.appendChild(renderRow(session));
        });
        if (ungroupedSessions.length === 0 && !isSearching) {
          const hint = document.createElement("div");
          hint.className = "chat-folder-empty";
          hint.textContent = "Drop chats here to unfile";
          savedDropWrap.appendChild(hint);
        }
        targetContainer.appendChild(savedDropWrap);
      } else {
        ungroupedSessions.forEach((session) => {
          targetContainer.appendChild(renderRow(session));
        });
      }
    } else {
      ungroupedSessions.forEach((session) => {
        targetContainer.appendChild(renderRow(session));
      });
    }
  }
  if (isSearching) {
    const footerEl = document.createElement("div");
    footerEl.className = "chat-history-search-footer";
    footerEl.setAttribute("aria-live", "polite");
    if (footerEl.dataset) footerEl.dataset.a11yEnhanced = "true";
    footerEl.textContent = `${filtered.length} ${filtered.length === 1 ? "match" : "matches"} across ${sessionsList.length} saved ${sessionsList.length === 1 ? "chat" : "chats"}`;
    targetContainer.appendChild(footerEl);
  }
  if (useFragment) {
    chatHistoryList.appendChild(targetContainer);
  }
  rebindPreservedTagPopover();
  if (typeof syncBulkSelectionUi === "function") {
    syncBulkSelectionUi();
  }
  if (announceSearch) {
    if (isSearching) {
      announceChatHistorySearchStatus(
        filtered.length === 1
          ? "1 matching conversation"
          : `${filtered.length} matching conversations`
      );
    } else {
      const total = filtered.length;
      announceChatHistorySearchStatus(
        total === 1
          ? "Search cleared. Showing 1 saved conversation"
          : `Search cleared. Showing ${total} saved conversations`
      );
    }
  }
}

export const AUDIO_SETTINGS_STORAGE_KEY = "pai_audio_settings";
export const DEFAULT_AUDIO_SETTINGS = Object.freeze({
  sttModel: "base",
  ttsVoice: "system:default",
  ttsSpeed: 1.0,
  autoRead: false,
});
const VALID_TTS_SPEEDS = Object.freeze([0.75, 1, 1.25, 1.5, 2]);

function _normalizeReadAloudSpeed(rawSpeed) {
  const parsedSpeed = Number(rawSpeed);
  return Number.isFinite(parsedSpeed) && VALID_TTS_SPEEDS.includes(parsedSpeed)
    ? parsedSpeed
    : DEFAULT_AUDIO_SETTINGS.ttsSpeed;
}

let _audioCapabilitiesCache = null;
 // { msgEl, btnEl, speedSelectEl, audio, objectUrl, abortController, text }
export let _activeReadAloud = null;
export let _pendingDictationRecovery = null;
let _dictationState = null;  // { stream, recorder, chunks, audioCtx, analyser, rafId, timerId, startMs, cancelled }
 // { blob, mimeType, durationSec, objectUrls, retrying }

export function getAudioSettings() {
  try {
    const raw = localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_AUDIO_SETTINGS };
    const parsed = JSON.parse(raw);
    const validModels = ["tiny", "base", "small", "medium"];
    const sttModel = validModels.includes(parsed.sttModel) ? parsed.sttModel : DEFAULT_AUDIO_SETTINGS.sttModel;
    const ttsVoice = typeof parsed.ttsVoice === "string" && parsed.ttsVoice.trim()
      ? parsed.ttsVoice.trim()
      : DEFAULT_AUDIO_SETTINGS.ttsVoice;
    const ttsSpeed = _normalizeReadAloudSpeed(parsed.ttsSpeed);
    const autoRead = Boolean(parsed.autoRead);
    return { sttModel, ttsVoice, ttsSpeed, autoRead };
  } catch {
    return { ...DEFAULT_AUDIO_SETTINGS };
  }
}

export function saveAudioSettings(nextPartial) {
  const merged = { ...getAudioSettings(), ...(nextPartial || {}) };
  try {
    localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify(merged));
  } catch { /* ignore */ }
  syncAudioSettingsControls(merged);
  return merged;
}

export function syncAudioSettingsControls(cfg) {
  const settings = cfg || getAudioSettings();
  const sttEl = document.getElementById("setting-audio-stt-model");
  const voiceEl = document.getElementById("setting-audio-tts-voice");
  const speedEl = document.getElementById("setting-audio-tts-speed");
  const autoEl = document.getElementById("setting-audio-auto-read");
  if (sttEl && sttEl.value !== settings.sttModel) sttEl.value = settings.sttModel;
  if (voiceEl) {
    const hasOption = Array.from(voiceEl.options).some((opt) => opt.value === settings.ttsVoice);
    if (hasOption) voiceEl.value = settings.ttsVoice;
  }
  if (speedEl) speedEl.value = String(settings.ttsSpeed);
  if (autoEl) autoEl.checked = Boolean(settings.autoRead);
}

export function formatAudioSpeedLabel(speed) {
  const num = Number(speed);
  if (!Number.isFinite(num)) return "1.0x";
  return Number.isInteger(num) ? `${num.toFixed(1)}x` : `${num}x`;
}

export function stripMarkdownForSpeech(text) {
  if (!text) return "";
  let cleaned = String(text);
  cleaned = cleaned.replace(/<think>[\s\S]*?<\/think>/gi, " ");
  cleaned = cleaned.replace(/```[\s\S]*?```/g, " code block omitted. ");
  cleaned = cleaned.replace(/~~~[\s\S]*?~~~/g, " code block omitted. ");
  cleaned = cleaned.replace(/<[^>]+>/g, " ");
  cleaned = cleaned.replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1");
  cleaned = cleaned.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1");
  cleaned = cleaned.replace(/https?:\/\/\S+/g, "");
  cleaned = cleaned.replace(/`([^`]+)`/g, "$1");
  cleaned = cleaned.replace(/^\s*\|?[\s:-]+\|[\s|:-]*$/gm, " ");
  cleaned = cleaned.replace(/\|/g, ", ");
  cleaned = cleaned.replace(/^\s{0,3}#{1,6}\s+/gm, "");
  cleaned = cleaned.replace(/^\s*>\s?/gm, "");
  cleaned = cleaned.replace(/^\s*([-*_]){3,}\s*$/gm, " ");
  cleaned = cleaned.replace(/^\s*[-*+]\s+/gm, "");
  cleaned = cleaned.replace(/^\s*\d+\.\s+/gm, "");
  cleaned = cleaned.replace(/(\*\*|__|~~)/g, "");
  cleaned = cleaned.replace(/(^|[^\w])[_*]+|[_*]+(?=$|[^\w])/g, "$1");
  cleaned = cleaned.replace(/\*/g, "");
  cleaned = cleaned.replace(/\s+/g, " ").trim();
  return cleaned;
}

export function clearPendingDictationRecovery() {
  if (!_pendingDictationRecovery) return;
  const urls = Array.isArray(_pendingDictationRecovery.objectUrls)
    ? _pendingDictationRecovery.objectUrls
    : [];
  urls.forEach((url) => {
    try {
      URL.revokeObjectURL(url);
    } catch { /* ignore */ }
  });
  _pendingDictationRecovery = null;
}

let _audioNoticeRefreshInFlight = false;
let _audioInstallInFlight = false;

export function openAudioSettings() {
  try {
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.setItem("pai_settings_active_tab", "voice");
    }
  } catch { /* ignore */ }
  if (typeof switchTab === "function") {
    switchTab("settings");
  }
  if (typeof isFeatureLoaded === "function" && isFeatureLoaded("preflight_runtime")) {
    callIfLoaded("preflight_runtime", "switchSettingsCategoryTab", "voice");
  } else {
    // Synchronously reveal the voice panel so scrollIntoView/focus below succeed immediately;
    // pai_settings_active_tab is already persisted to "voice" above so preflight_runtime
    // initializes on the same canonical tab when loaded.
    if (typeof document !== "undefined" && typeof document.querySelectorAll === "function") {
      document.querySelectorAll(".settings-category-tab").forEach((btn) => {
        const isSelected = btn.getAttribute("data-settings-tab") === "voice";
        btn.classList.toggle("active", isSelected);
        btn.setAttribute("aria-selected", isSelected ? "true" : "false");
        btn.setAttribute("tabindex", isSelected ? "0" : "-1");
      });
      document.querySelectorAll(".settings-tab-panel").forEach((panel) => {
        const isSelected = panel.getAttribute("data-settings-panel") === "voice";
        panel.classList.toggle("hidden", !isSelected);
      });
    }
    if (typeof invokeLazyFeature === "function") {
      Promise.resolve(invokeLazyFeature("preflight_runtime", "switchSettingsCategoryTab", "voice")).catch((err) => {
        console.warn("[folders] Failed to load preflight_runtime for audio settings:", err);
      });
    }
  }
  loadAudioRuntimeStatus();
  const card = document.getElementById("audio-voice-settings-card");
  if (card && typeof card.scrollIntoView === "function") {
    card.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  const heading =
    card && typeof card.querySelector === "function" ? card.querySelector("h3") : null;
  const refreshBtn = document.getElementById("btn-refresh-audio-status");
  const canFocusHeading = Boolean(
    heading &&
      typeof heading.focus === "function" &&
      (typeof heading.hasAttribute !== "function" || heading.hasAttribute("tabindex"))
  );
  const focusTarget =
    (canFocusHeading && heading) ||
    (refreshBtn && !refreshBtn.disabled && typeof refreshBtn.focus === "function" && refreshBtn) ||
    null;
  if (focusTarget) {
    try {
      focusTarget.focus({ preventScroll: true });
    } catch {
      focusTarget.focus();
    }
  }
}

export function _audioMimeToExtension(mimeType) {
  const base = String(mimeType || "").split(";")[0].trim().toLowerCase();
  if (base === "audio/ogg") return ".ogg";
  if (base === "audio/mp4" || base === "audio/x-m4a" || base === "audio/m4a") return ".mp4";
  if (base === "audio/wav" || base === "audio/wave" || base === "audio/x-wav") return ".wav";
  return ".webm";
}

export function downloadPendingDictationAudio() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob) return;
  const ext = _audioMimeToExtension(recovery.mimeType || recovery.blob.type);
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const filename = `hugur-dictation-${stamp}${ext}`;
  const url = URL.createObjectURL(recovery.blob);
  if (!Array.isArray(recovery.objectUrls)) recovery.objectUrls = [];
  recovery.objectUrls.push(url);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => {
    try {
      URL.revokeObjectURL(url);
    } catch { /* ignore */ }
    if (recovery.objectUrls) {
      recovery.objectUrls = recovery.objectUrls.filter((item) => item !== url);
    }
  }, 1000);
}

export function _isComposerAudioNoticeButtonEnabled(el) {
  if (!el || el.disabled || typeof el.focus !== "function") return false;
  if (typeof el.getAttribute === "function" && el.getAttribute("aria-disabled") === "true") {
    return false;
  }
  if (el.classList && typeof el.classList.contains === "function" && el.classList.contains("hidden")) {
    return false;
  }
  return true;
}

export function showComposerAudioNotice(message, tone = "warn", options = {}) {
  const box = document.getElementById("composer-audio-notice");
  const textEl = document.getElementById("composer-audio-notice-text");
  const actionsEl = document.getElementById("composer-audio-notice-actions");
  if (!box || !textEl) return;

  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInside = Boolean(
    activeEl && typeof box.contains === "function" && box.contains(activeEl)
  );
  const activeId = hadFocusInside && activeEl.id ? String(activeEl.id) : "";

  const text = String(message || "");
  textEl.textContent = text;
  box.classList.toggle("is-info", tone === "info");

  if (actionsEl) {
    actionsEl.innerHTML = "";
    const actions = Array.isArray(options?.actions) ? options.actions : [];
    if (actions.length > 0) {
      actions.forEach((action) => {
        if (!action || !action.label) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `composer-audio-notice-btn ${action.variant === "primary" ? "is-primary" : "is-secondary"}`;
        if (action.id) btn.id = action.id;
        btn.textContent = String(action.label);
        if (action.disabled) btn.disabled = true;
        if (action.ariaDisabled) btn.setAttribute("aria-disabled", "true");
        if (typeof action.onClick === "function") {
          btn.addEventListener("click", () => {
            if (
              btn.disabled ||
              (typeof btn.getAttribute === "function" && btn.getAttribute("aria-disabled") === "true")
            ) {
              return;
            }
            action.onClick(btn);
          });
        }
        actionsEl.appendChild(btn);
      });
      actionsEl.classList.remove("hidden");
    } else {
      actionsEl.classList.add("hidden");
    }
  }

  box.classList.remove("hidden");

  if (text) {
    if (tone === "info") {
      _announceComposerAudioStatus(text, { force: true });
    } else {
      _announceComposerAudioAlert(text, { force: true });
    }
  }

  if (hadFocusInside) {
    let nextFocus = null;
    if (activeId) {
      const sameTarget = document.getElementById(activeId);
      if (
        sameTarget &&
        typeof box.contains === "function" &&
        box.contains(sameTarget) &&
        _isComposerAudioNoticeButtonEnabled(sameTarget)
      ) {
        nextFocus = sameTarget;
      }
    }
    if (
      !nextFocus &&
      actionsEl &&
      (!actionsEl.classList || !actionsEl.classList.contains("hidden")) &&
      typeof actionsEl.querySelectorAll === "function"
    ) {
      nextFocus =
        Array.from(actionsEl.querySelectorAll("button")).find(
          _isComposerAudioNoticeButtonEnabled
        ) || null;
    }
    if (!nextFocus) {
      const dismissBtn = document.getElementById("btn-dismiss-audio-notice");
      if (
        dismissBtn &&
        typeof box.contains === "function" &&
        box.contains(dismissBtn) &&
        _isComposerAudioNoticeButtonEnabled(dismissBtn)
      ) {
        nextFocus = dismissBtn;
      }
    }
    if (nextFocus) {
      nextFocus.focus();
    } else {
      _restoreDictationFocus();
    }
  }
}

export function hideComposerAudioNotice(options = {}) {
  const box = document.getElementById("composer-audio-notice");
  const actionsEl = document.getElementById("composer-audio-notice-actions");
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInside = Boolean(
    box && activeEl && typeof box.contains === "function" && box.contains(activeEl)
  );
  if (actionsEl) {
    actionsEl.innerHTML = "";
    actionsEl.classList.add("hidden");
  }
  if (box) box.classList.add("hidden");
  if (options && options.clearRecovery) {
    clearPendingDictationRecovery();
  }
  if (hadFocusInside) {
    _restoreDictationFocus();
  }
}

export function _announceComposerAudioStatus(message, opts) {
  if (
    typeof window !== "undefined" &&
    window.HugurA11y &&
    typeof window.HugurA11y.announceStatus === "function"
  ) {
    window.HugurA11y.announceStatus(message, opts);
  }
}

export function _announceComposerAudioAlert(message, opts) {
  if (
    typeof window !== "undefined" &&
    window.HugurA11y &&
    typeof window.HugurA11y.announceAlert === "function"
  ) {
    window.HugurA11y.announceAlert(message, opts);
  }
}

export function _isFocusInDictationOrLost() {
  const active = typeof document !== "undefined" ? document.activeElement : null;
  if (!active || active === document.body || active === document.documentElement) {
    return true;
  }
  const recBar = document.getElementById("composer-recording-bar");
  if (recBar && typeof recBar.contains === "function" && recBar.contains(active)) {
    return true;
  }
  return false;
}

export function _restoreDictationFocus() {
  const targetInput =
    (typeof chatInput !== "undefined" && chatInput) ||
    document.getElementById("chat-input");
  if (targetInput && !targetInput.disabled && typeof targetInput.focus === "function") {
    targetInput.focus();
    return;
  }
  const btnDictate = document.getElementById("btn-dictate");
  if (btnDictate && !btnDictate.disabled && typeof btnDictate.focus === "function") {
    btnDictate.focus();
  }
}

export function _setReadAloudButtonIdle(btnEl, speedSelectEl) {
  if (btnEl) {
    btnEl.classList.remove("is-playing", "is-loading");
    btnEl.setAttribute("aria-pressed", "false");
    btnEl.setAttribute("title", "Read this assistant reply aloud locally");
    const labelSpan = btnEl.querySelector(".read-aloud-label");
    if (labelSpan) labelSpan.textContent = "Read Aloud";
  }
  if (speedSelectEl) {
    speedSelectEl.classList.add("hidden");
  }
}

export function stopActiveReadAloud(options = {}) {
  if (!_activeReadAloud) return;
  const cur = _activeReadAloud;
  _activeReadAloud = null;
  try {
    if (cur.abortController) cur.abortController.abort();
  } catch { /* ignore */ }
  try {
    if (cur.audio) {
      cur.audio.pause();
      cur.audio.src = "";
    }
  } catch { /* ignore */ }
  try {
    if (cur.objectUrl) URL.revokeObjectURL(cur.objectUrl);
  } catch { /* ignore */ }
  _setReadAloudButtonIdle(cur.btnEl, cur.speedSelectEl);

  const reason = options && typeof options === "object" ? options.reason : undefined;
  if (reason === "ended") {
    _announceComposerAudioStatus("Read Aloud playback finished.");
  } else if (reason === "stopped" || reason === undefined) {
    _announceComposerAudioStatus("Read Aloud stopped.");
  }
}

export async function toggleReadAloudForMessage(msgEl, rawText, btnEl, speedSelectEl) {
  if (!btnEl) return;
  if (_activeReadAloud && _activeReadAloud.btnEl === btnEl) {
    stopActiveReadAloud({ reason: "stopped" });
    return;
  }

  stopActiveReadAloud({ reason: "switch" });

  const spokenText = stripMarkdownForSpeech(rawText);
  if (!spokenText) {
    showComposerAudioNotice("This reply has no speakable text after removing code blocks.", "info");
    return;
  }

  const settings = getAudioSettings();
  const initialSettingsSpeed = settings.ttsSpeed;
  const abortController = new AbortController();
  const state = {
    msgEl,
    btnEl,
    speedSelectEl,
    audio: null,
    objectUrl: null,
    abortController,
    text: spokenText,
  };
  _activeReadAloud = state;

  btnEl.classList.add("is-loading");
  btnEl.setAttribute("aria-pressed", "true");
  const labelSpan = btnEl.querySelector(".read-aloud-label");
  if (labelSpan) labelSpan.textContent = "Synthesizing...";
  _announceComposerAudioStatus("Synthesizing Read Aloud audio...");

  try {
    const res = await fetch(`${API_BASE}/api/audio/speech`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abortController.signal,
      body: JSON.stringify({
        text: spokenText,
        voice: settings.ttsVoice,
        speed: 1.0,
      }),
    });

    if (_activeReadAloud !== state) return;

    if (!res.ok) {
      let errMsg = `Local Read Aloud failed (HTTP ${res.status}).`;
      try {
        const errData = await res.json();
        errMsg = errData.error || errMsg;
      } catch { /* ignore */ }
      stopActiveReadAloud({ reason: "error" });
      showComposerAudioNotice(errMsg, "warn", {
        actions: [
          {
            id: "btn-audio-notice-settings",
            label: "Open Audio Settings",
            variant: "secondary",
            onClick: () => openAudioSettings(),
          },
        ],
      });
      return;
    }

    const wavBlob = await res.blob();
    if (_activeReadAloud !== state) return;

    const latestSettings = getAudioSettings();
    const rawPlaybackSpeed =
      latestSettings.ttsSpeed !== initialSettingsSpeed
        ? latestSettings.ttsSpeed
        : (speedSelectEl && speedSelectEl.value !== "" ? speedSelectEl.value : latestSettings.ttsSpeed);
    const playbackSpeed = _normalizeReadAloudSpeed(rawPlaybackSpeed);

    const objectUrl = URL.createObjectURL(wavBlob);
    const audio = new Audio(objectUrl);
    if ("preservesPitch" in audio) {
      audio.preservesPitch = true;
    } else if ("webkitPreservesPitch" in audio) {
      audio.webkitPreservesPitch = true;
    } else if ("mozPreservesPitch" in audio) {
      audio.mozPreservesPitch = true;
    }
    audio.playbackRate = playbackSpeed;
    state.audio = audio;
    state.objectUrl = objectUrl;

    btnEl.classList.remove("is-loading");
    btnEl.classList.add("is-playing");
    btnEl.setAttribute("aria-pressed", "true");
    btnEl.setAttribute("title", "Stop Read Aloud playback");
    if (labelSpan) labelSpan.textContent = `Stop (${formatAudioSpeedLabel(audio.playbackRate)})`;
    if (speedSelectEl) {
      speedSelectEl.value = String(audio.playbackRate);
      speedSelectEl.classList.remove("hidden");
    }
    hideComposerAudioNotice();

    audio.addEventListener("ended", () => {
      if (_activeReadAloud === state) stopActiveReadAloud({ reason: "ended" });
    });
    audio.addEventListener("error", () => {
      if (_activeReadAloud === state) {
        stopActiveReadAloud({ reason: "error" });
        showComposerAudioNotice("Audio playback failed in the local WebView.", "warn");
      }
    });

    await audio.play();
    if (_activeReadAloud === state) {
      _announceComposerAudioStatus("Read Aloud playback started.");
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (_activeReadAloud === state) {
      stopActiveReadAloud({ reason: "error" });
      const msg = `Local Read Aloud error: ${err && err.message ? err.message : String(err)}`;
      showComposerAudioNotice(msg, "warn");
    }
  }
}

export function maybeAutoReadAssistantMessage(botMsgId, rawText) {
  const settings = getAudioSettings();
  if (!settings.autoRead || !rawText) return;
  const msgEl = document.getElementById(botMsgId);
  if (!msgEl) return;
  const btnRead = msgEl.querySelector(".btn-read-aloud-msg");
  const speedSelect = msgEl.querySelector(".read-aloud-speed-select");
  if (btnRead) {
    toggleReadAloudForMessage(msgEl, rawText, btnRead, speedSelect);
  }
}

export function _formatElapsedSeconds(totalSeconds) {
  const mins = Math.floor(totalSeconds / 60);
  const secs = Math.floor(totalSeconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function _resetDictationUi() {
  const form = document.getElementById("chat-form");
  const recBar = document.getElementById("composer-recording-bar");
  const btnDictate = document.getElementById("btn-dictate");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnSendEl = document.getElementById("btn-send");
  const statusEl = document.getElementById("recording-status-text");
  const meterEl = document.getElementById("recording-level-meter");

  if (form) form.classList.remove("is-recording");
  syncComposerFollowupGhost();
  if (recBar) recBar.classList.add("hidden");
  if (btnDictate) btnDictate.setAttribute("aria-pressed", "false");
  if (btnConfirm) {
    btnConfirm.disabled = false;
    const span = btnConfirm.querySelector("span");
    if (span) span.textContent = "Transcribe";
  }
  if (btnSendEl) btnSendEl.disabled = false;
  if (statusEl) statusEl.textContent = "Recording locally · 0:00";
  if (meterEl) {
    meterEl.setAttribute("aria-valuenow", "0");
    meterEl.querySelectorAll(".recording-level-bar").forEach((bar) => {
      bar.style.height = "6px";
      bar.classList.remove("is-active");
    });
  }
}

export function _cleanupDictationResources(state) {
  if (!state) return;
  if (state.rafId) cancelAnimationFrame(state.rafId);
  if (state.timerId) {
    clearTimeout(state.timerId);
    state.timerId = null;
  }
  try {
    if (state.stream) {
      state.stream.getTracks().forEach((track) => track.stop());
    }
  } catch { /* ignore */ }
  try {
    if (state.audioCtx && state.audioCtx.state !== "closed") {
      state.audioCtx.close();
    }
  } catch { /* ignore */ }
}

export function cancelLocalDictation() {
  const state = _dictationState;
  const hadActiveDictation = Boolean(state);
  _dictationState = null;
  if (state) {
    state.cancelled = true;
    try {
      if (state.recorder && state.recorder.state !== "inactive") {
        state.recorder.stop();
      }
    } catch { /* ignore */ }
    _cleanupDictationResources(state);
  }
  _resetDictationUi();
  _restoreDictationFocus();
  if (hadActiveDictation) {
    _announceComposerAudioStatus("Recording canceled.");
  }
}

export function _blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error || new Error("Failed to read recorded audio."));
    reader.readAsDataURL(blob);
  });
}

export function _showDictationRecoveryNotice(reasonText, recovery) {
  const durationLabel = _formatElapsedSeconds(recovery?.durationSec || 0);
  const baseReason = String(reasonText || "Local transcription failed.").trim().replace(/\.?$/, ".");
  const fullMessage = `${baseReason} Your ${durationLabel} recording is saved in memory.`;
  showComposerAudioNotice(fullMessage, "warn", {
    actions: [
      {
        id: "btn-audio-notice-retry",
        label: recovery?.retrying ? "Retrying..." : "Retry",
        variant: "primary",
        ariaDisabled: Boolean(recovery?.retrying),
        onClick: () => retryPendingDictation(),
      },
      {
        id: "btn-audio-notice-download",
        label: "Download Audio",
        variant: "secondary",
        onClick: () => downloadPendingDictationAudio(),
      },
      {
        id: "btn-audio-notice-settings",
        label: "Open Audio Settings",
        variant: "secondary",
        onClick: () => openAudioSettings(),
      },
    ],
  });
}

export async function _installOfflineDictation() {
  if (_audioInstallInFlight) return;
  _audioInstallInFlight = true;
  _showDictationPreflightNotice("Installing offline dictation runtime...");
  try {
    const response = await fetch(`${API_BASE}/api/audio/install_stt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok || result.success !== true) {
      throw new Error(result.error || `Install failed (HTTP ${response.status}).`);
    }
    for (let attempt = 0; attempt < 400; attempt++) {
      const status = await loadAudioRuntimeStatus();
      const install = status?.stt?.install;
      if (install?.status === "ready") {
        showComposerAudioNotice(install.message || "Offline dictation runtime installed.", "info");
        return;
      }
      if (install?.status === "failed") {
        throw new Error(install.message || "Offline dictation installation failed.");
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
    throw new Error("Dictation installation timed out. Refresh status to check the result.");
  } catch (err) {
    _audioInstallInFlight = false;
    _showDictationPreflightNotice(`Offline dictation install failed: ${err?.message || "Unknown error"}`);
  } finally {
    _audioInstallInFlight = false;
  }
}

export function _showDictationPreflightNotice(reasonText) {
  const message = String(
    reasonText ||
      "Local voice dictation is unavailable because no offline speech-to-text runtime was detected."
  );
  showComposerAudioNotice(message, "warn", {
    actions: [
      {
        id: "btn-audio-notice-install-stt",
        label: _audioInstallInFlight ? "Installing..." : "Install Offline Dictation",
        variant: "primary",
        disabled: _audioInstallInFlight,
        onClick: () => _installOfflineDictation(),
      },
      {
        id: "btn-audio-notice-settings",
        label: "Open Audio Settings",
        variant: "secondary",
        onClick: () => openAudioSettings(),
      },
      {
        id: "btn-audio-notice-refresh",
        label: "Refresh Status",
        variant: "secondary",
        onClick: async (btn) => {
          if (_audioNoticeRefreshInFlight) return;
          _audioNoticeRefreshInFlight = true;
          if (btn) {
            btn.setAttribute("aria-disabled", "true");
            btn.textContent = "Checking...";
          }
          try {
            const updated = await loadAudioRuntimeStatus();
            if (updated && updated.stt && updated.stt.available) {
              showComposerAudioNotice(
                "Local speech-to-text is ready. Click the microphone button to start dictating.",
                "info"
              );
            } else {
              _showDictationPreflightNotice(
                updated
                  ? "Local voice dictation is still unavailable. Install an offline speech-to-text runtime in Audio Settings."
                  : "Could not reach the local audio service. Reconnect the bridge and refresh status."
              );
            }
          } finally {
            _audioNoticeRefreshInFlight = false;
          }
        },
      },
    ],
  });
}

export async function _submitPendingDictation(recovery) {
  if (!recovery || !recovery.blob) return;
  const settings = getAudioSettings();
  try {
    const base64Audio = await _blobToBase64(recovery.blob);
    const res = await fetch(`${API_BASE}/api/audio/transcriptions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        audio_base64: base64Audio,
        mime_type: recovery.mimeType || recovery.blob.type || "audio/webm",
        model: settings.sttModel,
      }),
    });

    const data = await res.json().catch(() => ({}));
    recovery.retrying = false;

    if (!res.ok || !data.success) {
      const errMsg = data.error || `Local transcription failed (HTTP ${res.status}).`;
      _pendingDictationRecovery = recovery;
      _showDictationRecoveryNotice(errMsg, recovery);
      return;
    }

    clearPendingDictationRecovery();
    const transcript = String(data.text || "").trim();
    if (!transcript) {
      showComposerAudioNotice(
        "No speech was detected in the recording. Try speaking closer to the microphone.",
        "info"
      );
      return;
    }

    hideComposerAudioNotice();
    if (chatInput) {
      const existing = chatInput.value || "";
      const separator = existing && !/\s$/.test(existing) ? " " : "";
      chatInput.value = `${existing}${separator}${transcript}`;
      chatInput.dispatchEvent(new Event("input", { bubbles: true }));
      chatInput.focus();
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    }
    _announceComposerAudioStatus("Dictation inserted into message input.");
  } catch (err) {
    recovery.retrying = false;
    _pendingDictationRecovery = recovery;
    const msg = err && err.message
      ? `Local transcription could not complete (${err.message}).`
      : "Local transcription could not complete.";
    _showDictationRecoveryNotice(msg, recovery);
  }
}

export async function retryPendingDictation() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob || recovery.retrying) return;
  recovery.retrying = true;
  const retryBtn = document.getElementById("btn-audio-notice-retry");
  if (retryBtn) {
    retryBtn.setAttribute("aria-disabled", "true");
    retryBtn.textContent = "Retrying...";
  }
  await _submitPendingDictation(recovery);
}

export async function confirmLocalDictation() {
  const state = _dictationState;
  if (!state || state.confirming) return;
  state.confirming = true;

  const btnConfirm = document.getElementById("btn-recording-confirm");
  const statusEl = document.getElementById("recording-status-text");
  if (btnConfirm) {
    btnConfirm.disabled = true;
    const span = btnConfirm.querySelector("span");
    if (span) span.textContent = "Transcribing...";
  }
  if (statusEl) statusEl.textContent = "Transcribing locally...";
  _announceComposerAudioStatus("Transcribing local recording...");

  const durationSec = Math.max(0, Math.round((Date.now() - state.startMs) / 1000));

  try {
    const audioBlob = await new Promise((resolve) => {
      if (!state.recorder || state.recorder.state === "inactive") {
        resolve(new Blob(state.chunks, { type: state.mimeType || "audio/webm" }));
        return;
      }
      state.recorder.addEventListener(
        "stop",
        () => {
          resolve(new Blob(state.chunks, { type: state.recorder.mimeType || state.mimeType || "audio/webm" }));
        },
        { once: true }
      );
      state.recorder.stop();
    });

    _cleanupDictationResources(state);
    _dictationState = null;

    if (state.cancelled) {
      const shouldRestoreFocus = _isFocusInDictationOrLost();
      _resetDictationUi();
      if (shouldRestoreFocus) _restoreDictationFocus();
      return;
    }

    const recovery = {
      blob: audioBlob,
      mimeType: audioBlob.type || state.mimeType || "audio/webm",
      durationSec,
      objectUrls: [],
      retrying: false,
    };
    clearPendingDictationRecovery();
    _pendingDictationRecovery = recovery;

    const shouldRestoreFocus = _isFocusInDictationOrLost();
    _resetDictationUi();
    await _submitPendingDictation(recovery);
    if (shouldRestoreFocus && _isFocusInDictationOrLost()) _restoreDictationFocus();
  } catch (err) {
    const shouldRestoreFocus = _isFocusInDictationOrLost();
    _cleanupDictationResources(state);
    _dictationState = null;
    _resetDictationUi();
    if (shouldRestoreFocus) _restoreDictationFocus();
    showComposerAudioNotice(`Local dictation failed: ${err && err.message ? err.message : String(err)}`, "warn");
  }
}

export async function startLocalDictation() {
  if (_dictationState) {
    cancelLocalDictation();
    return;
  }

  let caps = _audioCapabilitiesCache;
  if (!caps) {
    caps = await loadAudioRuntimeStatus();
  }
  if (!caps || !caps.stt || !caps.stt.available) {
    _showDictationPreflightNotice(
      caps
        ? "Local voice dictation is unavailable because no offline speech-to-text runtime is installed."
        : "Local voice dictation is unavailable because the local audio service could not be reached."
    );
    return;
  }

  clearPendingDictationRecovery();
  hideComposerAudioNotice();

  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    showComposerAudioNotice(
      "Microphone capture is unavailable in this environment. Ensure microphone permissions are enabled in OS Privacy Settings.",
      "warn"
    );
    return;
  }
  if (typeof MediaRecorder === "undefined") {
    showComposerAudioNotice(
      "MediaRecorder is not supported in this WebView runtime.",
      "warn"
    );
    return;
  }

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    const name = err && err.name ? err.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      showComposerAudioNotice(
        "Microphone permission was denied. Allow microphone access for HUGUR Studio in your OS Privacy Settings and try again.",
        "warn"
      );
    } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      showComposerAudioNotice(
        "No microphone input device was found. Connect a microphone and try again.",
        "warn"
      );
    } else {
      showComposerAudioNotice(
        `Could not start microphone capture: ${err && err.message ? err.message : String(err)}`,
        "warn"
      );
    }
    return;
  }

  const candidateMimes = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/mp4",
  ];
  let chosenMime = "";
  if (typeof MediaRecorder.isTypeSupported === "function") {
    chosenMime = candidateMimes.find((m) => MediaRecorder.isTypeSupported(m)) || "";
  }

  let recorder;
  try {
    recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    showComposerAudioNotice(`Could not initialize local audio recorder: ${err.message}`, "warn");
    return;
  }

  const state = {
    stream,
    recorder,
    mimeType: chosenMime || recorder.mimeType || "audio/webm",
    chunks: [],
    audioCtx: null,
    analyser: null,
    rafId: null,
    timerId: null,
    startMs: Date.now(),
    cancelled: false,
    confirming: false,
  };
  _dictationState = state;

  recorder.addEventListener("dataavailable", (evt) => {
    if (evt.data && evt.data.size > 0) {
      state.chunks.push(evt.data);
    }
  });

  // Setup live Web Audio RMS/frequency meter
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 64;
      source.connect(analyser);
      state.audioCtx = audioCtx;
      state.analyser = analyser;

      const meterEl = document.getElementById("recording-level-meter");
      const bars = meterEl ? Array.from(meterEl.querySelectorAll(".recording-level-bar")) : [];
      const freqData = new Uint8Array(analyser.frequencyBinCount);

      const updateMeter = () => {
        if (_dictationState !== state || state.cancelled || state.confirming) return;
        analyser.getByteFrequencyData(freqData);
        let sum = 0;
        for (let i = 0; i < freqData.length; i++) sum += freqData[i];
        const avgPct = Math.min(100, Math.round((sum / Math.max(1, freqData.length) / 255) * 140));
        if (meterEl) meterEl.setAttribute("aria-valuenow", String(avgPct));
        for (let i = 0; i < bars.length; i++) {
          const binIdx = Math.min(freqData.length - 1, Math.floor((i / Math.max(1, bars.length)) * freqData.length));
          const val = freqData[binIdx] || 0;
          const heightPx = Math.max(4, Math.min(24, Math.round(4 + (val / 255) * 20)));
          bars[i].style.height = `${heightPx}px`;
          bars[i].classList.toggle("is-active", val > 40);
        }
        state.rafId = requestAnimationFrame(updateMeter);
      };
      state.rafId = requestAnimationFrame(updateMeter);
    }
  } catch {
    // Web Audio meter is optional; recording continues cleanly without it
  }

  // Elapsed timer (uses chained setTimeout rather than raw setInterval per lifecycle policy)
  const statusEl = document.getElementById("recording-status-text");
  const scheduleElapsedTick = () => {
    if (_dictationState !== state || state.cancelled || state.confirming) {
      state.timerId = null;
      return;
    }
    state.timerId = setTimeout(() => {
      state.timerId = null;
      if (_dictationState !== state || state.cancelled || state.confirming) return;
      const elapsedSec = Math.floor((Date.now() - state.startMs) / 1000);
      if (statusEl) statusEl.textContent = `Recording locally · ${_formatElapsedSeconds(elapsedSec)}`;
      scheduleElapsedTick();
    }, 500);
  };
  scheduleElapsedTick();

  // Switch composer into inline recording mode
  const form = document.getElementById("chat-form");
  const recBar = document.getElementById("composer-recording-bar");
  const btnDictate = document.getElementById("btn-dictate");
  const btnSendEl = document.getElementById("btn-send");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnCancel = document.getElementById("btn-recording-cancel");
  if (form) form.classList.add("is-recording");
  syncComposerFollowupGhost();
  if (recBar) recBar.classList.remove("hidden");
  if (btnDictate) btnDictate.setAttribute("aria-pressed", "true");
  if (btnSendEl) btnSendEl.disabled = true;
  if (statusEl) statusEl.textContent = "Recording locally · 0:00";

  if (btnConfirm && !btnConfirm.disabled && typeof btnConfirm.focus === "function") {
    btnConfirm.focus();
  } else if (btnCancel && !btnCancel.disabled && typeof btnCancel.focus === "function") {
    btnCancel.focus();
  }
  _announceComposerAudioStatus("Local voice recording started.");

  recorder.start(250);
}

export function initLocalVoiceDictation() {
  const btnDictate = document.getElementById("btn-dictate");
  const btnCancel = document.getElementById("btn-recording-cancel");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnDismissNotice = document.getElementById("btn-dismiss-audio-notice");

  if (btnDictate && !btnDictate.dataset.boundAudio) {
    btnDictate.dataset.boundAudio = "1";
    btnDictate.addEventListener("click", () => startLocalDictation());
  }
  if (btnCancel && !btnCancel.dataset.boundAudio) {
    btnCancel.dataset.boundAudio = "1";
    btnCancel.addEventListener("click", () => cancelLocalDictation());
  }
  if (btnConfirm && !btnConfirm.dataset.boundAudio) {
    btnConfirm.dataset.boundAudio = "1";
    btnConfirm.addEventListener("click", () => confirmLocalDictation());
  }
  if (btnDismissNotice && !btnDismissNotice.dataset.boundAudio) {
    btnDismissNotice.dataset.boundAudio = "1";
    btnDismissNotice.addEventListener("click", () => hideComposerAudioNotice({ clearRecovery: true }));
  }
}

export function _renderAudioRuntimeStatus(statusEl, data) {
  if (!statusEl) return;
  statusEl.innerHTML = "";
  if (!data) {
    const fallback = document.createElement("span");
    fallback.textContent = "Local-Only Audio · Bridge status unavailable (will retry when connected).";
    statusEl.appendChild(fallback);
    return;
  }

  const rows = document.createElement("div");
  rows.className = "audio-runtime-status-rows";

  const makeRow = (label, ready, detail) => {
    const row = document.createElement("div");
    row.className = "audio-runtime-status-row";
    const badge = document.createElement("span");
    badge.className = `audio-runtime-badge ${ready ? "is-ready" : "is-missing"}`;
    badge.textContent = `${label}: ${ready ? "Ready" : "Unavailable"}`;
    const desc = document.createElement("span");
    desc.className = "audio-runtime-detail";
    desc.textContent = detail;
    row.appendChild(badge);
    row.appendChild(desc);
    return row;
  };

  const sttReady = Boolean(data.stt && data.stt.available);
  const sttDetail = sttReady
    ? `Offline engine: ${data.stt.engine}`
    : (data.stt?.setup_instructions || "Install faster-whisper or whisper-cli locally.");
  rows.appendChild(makeRow("STT", sttReady, sttDetail));

  const ttsReady = Boolean(data.tts && data.tts.available);
  const ttsDetail = ttsReady
    ? `Offline engine: ${data.tts.engine}`
    : (data.tts?.setup_instructions || "Install Piper with a local model or espeak-ng.");
  rows.appendChild(makeRow("TTS", ttsReady, ttsDetail));

  if (data.tts && data.tts.piper_note) {
    const note = document.createElement("div");
    note.className = "audio-runtime-note";
    note.textContent = String(data.tts.piper_note);
    rows.appendChild(note);
  }

  statusEl.appendChild(rows);
}

export async function loadAudioRuntimeStatus() {
  const statusEl = document.getElementById("audio-runtime-status");
  const voiceSelect = document.getElementById("setting-audio-tts-voice");
  try {
    const res = await fetch(`${API_BASE}/api/audio/status`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    _audioCapabilitiesCache = data;

    if (voiceSelect && data.tts && Array.isArray(data.tts.voices) && data.tts.voices.length > 0) {
      const currentSettings = getAudioSettings();
      voiceSelect.innerHTML = "";
      data.tts.voices.forEach((v) => {
        const opt = document.createElement("option");
        opt.value = String(v.id || "system:default");
        opt.textContent = String(v.label || v.id || "System Default");
        voiceSelect.appendChild(opt);
      });
      const validIds = data.tts.voices.map((v) => v.id);
      const fallbackVoice = data.tts.default_voice || validIds[0] || DEFAULT_AUDIO_SETTINGS.ttsVoice;
      if (validIds.includes(currentSettings.ttsVoice)) {
        voiceSelect.value = currentSettings.ttsVoice;
      } else {
        voiceSelect.value = fallbackVoice;
        saveAudioSettings({ ttsVoice: fallbackVoice });
      }
    }

    _renderAudioRuntimeStatus(statusEl, data);
    return data;
  } catch {
    _renderAudioRuntimeStatus(statusEl, null);
    return null;
  }
}

export function initAudioSettings() {
  syncAudioSettingsControls(getAudioSettings());

  const sttEl = document.getElementById("setting-audio-stt-model");
  const voiceEl = document.getElementById("setting-audio-tts-voice");
  const speedEl = document.getElementById("setting-audio-tts-speed");
  const autoEl = document.getElementById("setting-audio-auto-read");
  const btnRefresh = document.getElementById("btn-refresh-audio-status");

  if (sttEl && !sttEl.dataset.boundAudio) {
    sttEl.dataset.boundAudio = "1";
    sttEl.addEventListener("change", () => saveAudioSettings({ sttModel: sttEl.value }));
  }
  if (voiceEl && !voiceEl.dataset.boundAudio) {
    voiceEl.dataset.boundAudio = "1";
    voiceEl.addEventListener("change", () => saveAudioSettings({ ttsVoice: voiceEl.value }));
  }
  if (speedEl && !speedEl.dataset.boundAudio) {
    speedEl.dataset.boundAudio = "1";
    speedEl.addEventListener("change", () => {
      const nextSpeed = Number(speedEl.value || 1);
      saveAudioSettings({ ttsSpeed: nextSpeed });
      if (_activeReadAloud && _activeReadAloud.audio) {
        _activeReadAloud.audio.playbackRate = nextSpeed;
        const lbl = _activeReadAloud.btnEl?.querySelector(".read-aloud-label");
        if (lbl) lbl.textContent = `Stop (${formatAudioSpeedLabel(nextSpeed)})`;
        if (_activeReadAloud.speedSelectEl) _activeReadAloud.speedSelectEl.value = String(nextSpeed);
      }
    });
  }
  if (autoEl && !autoEl.dataset.boundAudio) {
    autoEl.dataset.boundAudio = "1";
    autoEl.addEventListener("change", () => saveAudioSettings({ autoRead: autoEl.checked }));
  }
  if (btnRefresh && !btnRefresh.dataset.boundAudio) {
    btnRefresh.dataset.boundAudio = "1";
    btnRefresh.addEventListener("click", () => {
      loadAudioRuntimeStatus();
      showToast("Refreshed local STT & TTS runtime status.", "info");
    });
  }

  loadAudioRuntimeStatus();
}

export function setupChat() {
  initChatHistory();
  initChatParamsInspector();
  initLocalVoiceDictation();
  initAudioSettings();
  setupSlashCommands();
  callIfLoaded("compare", "setupPromptsDrawer");
  setupMentionAutocomplete();
  setupContextAutocomplete();
  setupPcControlBar();
  callIfLoaded("virtual_office", "initSkillDistillModal");
  updateChatPlaceholderForActiveModel();
  updateAttachmentCapabilities();

  const btnDistillSession = document.getElementById("btn-distill-chat-session");
  if (btnDistillSession) {
    btnDistillSession.addEventListener("click", () => {
      if (!Array.isArray(chatHistory) || chatHistory.length < 2) {
        showToast("Have at least one completed workflow turn in this chat before distilling a session skill.", "info", "Nothing to Distill");
        return;
      }
      invokeLazyFeature("virtual_office", "openSkillDistillModal", {
        history: chatHistory,
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
      });
    });
  }

  // Attach File Button & File Input
  if (btnAttachFile && chatFileInput) {
    btnAttachFile.addEventListener("click", () => {
      updateAttachmentCapabilities();
      chatFileInput.click();
    });
    chatFileInput.addEventListener("change", async (e) => {
      if (e.target.files && e.target.files.length > 0) {
        for (const file of e.target.files) {
          await parseAndAddAttachment(file);
        }
        chatFileInput.value = "";
      }
    });
  }

  // Drag and Drop Overlay on Chat Container
  const chatContainer = document.querySelector(".chat-container");
  if (chatContainer && chatDropOverlay) {
    let dragCounter = 0;
    chatContainer.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragCounter++;
      chatDropOverlay.classList.remove("hidden");
    });
    chatContainer.addEventListener("dragover", (e) => {
      e.preventDefault();
    });
    chatContainer.addEventListener("dragleave", (e) => {
      e.preventDefault();
      dragCounter--;
      if (dragCounter <= 0) {
        dragCounter = 0;
        chatDropOverlay.classList.add("hidden");
      }
    });
    chatContainer.addEventListener("drop", async (e) => {
      e.preventDefault();
      dragCounter = 0;
      chatDropOverlay.classList.add("hidden");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        for (const file of e.dataTransfer.files) {
          await parseAndAddAttachment(file, "dropped");
        }
      }
    });
  }

  // Clipboard Paste Handler (Screenshots & Files via Ctrl+V)
  const handleChatPaste = async (e) => {
    if (!e || e.__hugurPasteHandled) return;
    const cd = e.clipboardData || window.clipboardData;
    if (!cd) return;

    const pastedFiles = [];
    if (cd.items && cd.items.length > 0) {
      for (const item of Array.from(cd.items)) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) pastedFiles.push(f);
        }
      }
    } else if (cd.files && cd.files.length > 0) {
      for (const f of Array.from(cd.files)) {
        if (f) pastedFiles.push(f);
      }
    }

    if (pastedFiles.length === 0) return;
    e.__hugurPasteHandled = true;
    e.preventDefault();

    const now = new Date();
    const stamp = [
      String(now.getHours()).padStart(2, "0"),
      String(now.getMinutes()).padStart(2, "0"),
      String(now.getSeconds()).padStart(2, "0"),
    ].join("");

    for (let i = 0; i < pastedFiles.length; i++) {
      const rawFile = pastedFiles[i];
      const mime = String(rawFile.type || "").toLowerCase();
      const origName = (rawFile.name || "").trim();
      const isGenericName = !origName || /^image\.(png|jpe?g|webp|gif|bmp)$/i.test(origName) || origName === "blob";
      let finalFile = rawFile;
      if (mime.startsWith("image/") && isGenericName) {
        const ext = mime.includes("jpeg") ? "jpg" : (mime.split("/")[1] || "png").replace(/[^a-z0-9]/g, "");
        const suffix = pastedFiles.length > 1 ? `-${i + 1}` : "";
        const friendlyName = `pasted-screenshot-${stamp}${suffix}.${ext || "png"}`;
        try {
          finalFile = new File([rawFile], friendlyName, { type: rawFile.type || "image/png" });
        } catch {
          // Fallback if File constructor is unavailable in older WebViews
          finalFile = rawFile;
        }
      }
      await parseAndAddAttachment(finalFile, { source: "paste" });
    }
  };

  if (chatInput) {
    chatInput.addEventListener("paste", handleChatPaste);
  }
  if (chatContainer) {
    chatContainer.addEventListener("paste", handleChatPaste);
  }

  // Direct click interceptor on Send/Stop button for instant per-session cancellation
  btnSend.addEventListener("click", (e) => {
    if (isSessionGenerating(activeSessionId)) {
      e.preventDefault();
      e.stopPropagation();
      stopCurrentChatGeneration();
    }
  });

  chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await ensureChatHistoryReady();
    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }
    if (typeof hasPendingAttachmentParses === "function" && hasPendingAttachmentParses()) {
      const waitLabel = getPendingAttachmentWaitLabel();
      syncAttachmentSendGuardState({ announce: true, force: true });
      if (typeof showToast === "function" && waitLabel) {
        showToast(waitLabel, "info");
      }
      return;
    }
    if (chatAutocompleteController.isAnyOpen()) {
      chatAutocompleteController.closeAll();
    }
    const prompt = chatInput.value.trim();
    if (!prompt && currentChatAttachments.length === 0 && activeRagCollectionIds.length === 0) return;

    // Intercept client-side interactive slash commands
    const lowerPrompt = prompt.toLowerCase();
    if (lowerPrompt === "/clear") {
      (typeof __set_chatHistory === "function" ? __set_chatHistory([]) : (globalThis.chatHistory = ([])));
      const actSession = chatSessions.find(s => s.id === activeSessionId);
      if (actSession) {
        actSession.messages = [];
        actSession._messagesLoaded = true;
        actSession.updatedAt = new Date().toISOString();
        saveChatSessions(activeSessionId);
      }
      if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
        window.HugurOpenUIHost.unmountContainer(messagesList);
      }
      messagesList.innerHTML = `
        <div class="message assistant welcome">
          <div class="msg-header">
            <span class="avatar-badge">HUGUR</span>
            <span class="msg-author">HUGUR Studio Assistant</span>
            <span class="msg-time">Just now</span>
          </div>
          <div class="msg-body">
            <p>Conversation cleared. Ready for your next instruction!</p>
          </div>
        </div>
        ${callIfLoaded("workspace_providers", "buildStarterCardsHtml") || ""}
      `;
      chatInput.value = "";
      showToast("Conversation cleared", "info");
      return;
    }
    if (lowerPrompt === "/temporary" || lowerPrompt === "/temp") {
      chatInput.value = "";
      if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
      const prevTemp = chatSessions.find((s) => s.id === activeSessionId && s.ephemeral);
      if (prevTemp) discardTemporarySession(prevTemp.id);
      createNewTemporaryChatSession(true);
      showToast("Started Temporary Chat (not saved to history or memory)", "info", "Temporary Chat");
      return;
    }
    if (lowerPrompt === "/team") {
      chatInput.value = "";
      switchTab("cowork");
      window.switchCoworkSubnav?.("sessions");
      if (typeof window.setCoworkRunMode === "function") window.setCoworkRunMode("team");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/antigravity" || lowerPrompt === "/supervisor") {
      chatInput.value = "";
      switchTab("antigravity");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/internet" || lowerPrompt === "/internet on" || lowerPrompt === "/internet off") {
      const val = lowerPrompt === "/internet" ? !toggleInternet.checked : lowerPrompt.endsWith("on");
      toggleInternet.checked = val;
      toggleInternet.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/factcheck" || lowerPrompt === "/factcheck on" || lowerPrompt === "/factcheck off") {
      const val = lowerPrompt === "/factcheck" ? !toggleFactcheck.checked : lowerPrompt.endsWith("on");
      toggleFactcheck.checked = val;
      toggleFactcheck.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/deep" || lowerPrompt === "/deep on" || lowerPrompt === "/deep off") {
      const chkDeep = document.getElementById("chk-deep-think-mode");
      if (chkDeep) {
        const val = lowerPrompt === "/deep" ? !chkDeep.checked : lowerPrompt.endsWith("on");
        chkDeep.checked = val;
        chkDeep.dispatchEvent(new Event("change"));
        showToast(`Deep Think mode ${chkDeep.checked ? "enabled" : "disabled"}`, "info");
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/council" || lowerPrompt === "/council on" || lowerPrompt === "/council off") {
      const chkCouncil = document.getElementById("chk-chat-council-mode");
      if (chkCouncil) {
        const val = lowerPrompt === "/council" ? !chkCouncil.checked : lowerPrompt.endsWith("on");
        chkCouncil.checked = val;
        chkCouncil.dispatchEvent(new Event("change"));
        showToast(`Model Council mode ${chkCouncil.checked ? "enabled" : "disabled"}`, "info");
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/desktop" || lowerPrompt === "/desktop on" || lowerPrompt === "/desktop off") {
      const chkPc = document.getElementById("chk-pc-control-mode");
      if (chkPc) {
        const val = lowerPrompt === "/desktop" ? !chkPc.checked : lowerPrompt.endsWith("on");
        chkPc.checked = val;
        chkPc.dispatchEvent(new Event("change"));
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/mcp" || lowerPrompt === "/plugins" || lowerPrompt === "/skills") {
      switchTab("skills");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/models") {
      switchTab("models");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/settings") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/search" || lowerPrompt === "/web") {
      chatInput.value = "/web ";
      chatInput.focus();
      showToast("Type a query after /web (e.g. /web Python 3.14 features) and press Enter.", "info", "Web Grounding");
      return;
    }
    if (lowerPrompt === "/tools") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/humanize" || lowerPrompt === "/humanizer" || lowerPrompt === "/detector") {
      switchTab("humanizer");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/projects") {
      switchTab("projects");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/image" || lowerPrompt === "/img") {
      chatInput.value = "";
      appendUserMessage(prompt);
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const _activeModel = getLoadedFeatureModule("hardware_fit")?.activeModel || "";
      const isVision = isVisionModelName(_activeModel);
      const modelNote = isVision
        ? `Currently active model **\`${_activeModel}\`** is a **Vision Understanding model** (it inspects and analyzes uploaded images, but cannot synthesize new images).\n\n`
        : `Currently active model **\`${_activeModel}\`** is a **Local Language model**.\n\n`;
      const imgHelpText = `### How to Generate AI Images with \`/image\`\n\n` +
        modelNote +
        `To generate photorealistic images:\n` +
        `1. Provide a descriptive prompt with the command:\n` +
        `   \`\`\`text\n` +
        `   /image a majestic tree in a misty forest at dawn, cinematic lighting\n` +
        `   \`\`\`\n` +
        `2. Enable an Image Generator:\n` +
        `   - **Local Models:** Install **\`sd-turbo\`** or **\`stable-diffusion-v1-5\`** from the Local AI Models tab.\n` +
        `   - **Cloud AI:** Connect **Google Imagen 3** (via Gemini key) or **OpenAI DALL-E 3** in Settings & 3rd-Party Cloud AI.\n\n` +
        `*Tip:* To inspect or ask questions about an existing image using **${_activeModel}**, attach the image file using the attach button and type your question!`;
      updateAssistantMessage(botId, imgHelpText, null, []);
      return;
    }
    if (lowerPrompt === "/help") {
      chatInput.value = "";
      resizeChatInput();
      clearChatDraft(activeSessionId);
      appendUserMessage("/help");
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const shortcutsMd = KEYBOARD_SHORTCUTS.map((s) => `- \`${s.keys}\` : ${s.desc}`).join("\n");
      const helpText = `### Available Slash Commands\n\n` +
        `- \`/mail <to/topic>\` : Draft email & open Gmail/Outlook compose with Subject and Body\n` +
        `- \`/youtube <query>\` or \`/yt\` : Search or play video/music on YouTube in browser\n` +
        `- \`/open <app/site/folder>\` : Safely launch apps, shortcuts, or folders\n` +
        `- \`/whatsapp\` / \`/telegram\` : Draft and stage messages safely with approval\n` +
        `- \`/internet [on|off]\` : Toggle real-time web grounding and RAG\n` +
        `- \`/factcheck [on|off]\` : Toggle automated claim verification and audit engine\n` +
        `- \`/team\` / \`/swarm <goal>\` : Open AI Team Cowork Run Composer or dispatch autonomous swarm\n` +
        `- \`/deep <prompt>\` / \`/tot <goal>\` : Run deep reasoning or Tree-of-Thoughts exploration\n` +
        `- \`/ps <cmd>\` / \`/cmd <cmd>\` : Run PowerShell or CMD terminal commands safely\n` +
        `- \`/wifi\` / \`/doctor\` / \`/disk\` / \`/time\` : Live PC telemetry & hardware diagnostics\n` +
        `- \`/image <prompt>\` : Synthesize image with Local FLUX/SD or Cloud Imagen/DALL-E\n` +
        `- \`/weather [city]\` : Fetch live real-time Open-Meteo weather forecast\n` +
        `- \`/web <query>\` : Search Wikipedia & DuckDuckGo with live web citations\n` +
        `- \`/mcp\`, \`/models\`, \`/projects\`, \`/clear\` : Navigate tools or clear chat\n\n` +
        `### Keyboard Shortcuts\n\n` +
        `${shortcutsMd}\n\n` +
        `*Tip:* Type \`/\` to pick a command with \`Tab\`/\`Enter\`, or press \`Ctrl+K\` to open the Command Palette!`;
      updateAssistantMessage(botId, helpText, null, []);
      return;
    }

    const isTeam = false;

    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }

    const _compareMod = getLoadedFeatureModule("compare");
    const preSendCheck =
      typeof _compareMod?.validateBeforeChatSubmit === "function"
        ? _compareMod.validateBeforeChatSubmit({ isTeam })
        : { ok: true };
    if (!preSendCheck.ok) {
      return;
    }

    const promptToSend = prompt || "Please analyze and summarize the attached document(s).";
    const sentAttachments = [...currentChatAttachments];
    // Keep pinned document attachments active across turns; clear one-shot images only
    (typeof __set_currentChatAttachments === "function" ? __set_currentChatAttachments(currentChatAttachments.filter(att => att && !att.image_base64)) : (globalThis.currentChatAttachments = (currentChatAttachments.filter(att => att && !att.image_base64))));
    savePinnedChatAttachments();
    renderChatAttachmentsTray();

    abortPendingFollowupRequest();
    clearFollowupGhostText();
    clearRenderedFollowupChips();

    (typeof __set_lastSentPrompt === "function" ? __set_lastSentPrompt(promptToSend) : (globalThis.lastSentPrompt = (promptToSend)));
    chatInput.value = "";
    resizeChatInput();
    clearChatDraft(activeSessionId);

    const activeArchivedSession = Array.isArray(chatSessions)
      ? chatSessions.find((s) => s && s.id === activeSessionId && !s.ephemeral && s.archived)
      : null;
    if (activeArchivedSession && typeof unarchiveChatSession === "function") {
      await unarchiveChatSession(activeArchivedSession.id, null, { silentToast: true });
      if (typeof showToast === "function") {
        showToast(`Restored "${activeArchivedSession.title || "Conversation"}" to Saved Chats`, "info");
      }
    }

    const userMsgEl = appendUserMessage(promptToSend, sentAttachments);

    const userMsgRecord = {
      role: "user",
      text: promptToSend,
      attachments: sentAttachments,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    };
    if (typeof ensureMessageId === "function") {
      ensureMessageId(userMsgRecord);
    }
    if (userMsgEl && userMsgRecord.id) {
      userMsgEl.dataset.sessionMsgId = userMsgRecord.id;
    }

    // Save user message immediately to session so switching chats retains it
    let currentSession = chatSessions.find(s => s.id === activeSessionId);
    if (!currentSession) {
      currentSession = {
        id: activeSessionId || ("session_" + Date.now()),
        title: buildHeuristicChatTitle(promptToSend, 60, "New Conversation"),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        pinned: false,
        titleEdited: false,
        messages: [],
        _messagesLoaded: true,
      };
      chatSessions.unshift(currentSession);
    }
    if (!Array.isArray(currentSession.messages)) {
      currentSession.messages = [];
    }
    currentSession._messagesLoaded = true;
    currentSession.messages.push(userMsgRecord);
    currentSession.updatedAt = new Date().toISOString();
    if (!currentSession.titleEdited && (currentSession.title === "New Conversation" || currentSession.messages.filter(m => m.role === 'user').length <= 1)) {
      currentSession.title = buildHeuristicChatTitle(promptToSend, 60, "Conversation");
      if (currentChatTitle) currentChatTitle.textContent = currentSession.title;
    }
    saveChatSessions(currentSession.id);
    renderChatHistorySidebar();

    if (_compareMod?.compareMode && !isTeam) {
      await _compareMod.dispatchCompareChatRequest(promptToSend, sentAttachments, userMsgRecord);
      return;
    }

    const botMsgId = "msg-" + Date.now();
    appendAssistantPlaceholder(botMsgId, isTeam);

    const _dispatchChatReq =
      typeof navigator !== "undefined" &&
      navigator.webdriver === true &&
      typeof globalThis.dispatchChatRequest === "function"
        ? globalThis.dispatchChatRequest
        : dispatchChatRequest;
    await _dispatchChatReq(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam);
  });

  chatInput.addEventListener("compositionstart", () => {
    isChatInputComposing = true;
    syncComposerFollowupGhost();
  });
  chatInput.addEventListener("compositionend", () => {
    isChatInputComposing = false;
    syncComposerFollowupGhost();
  });

  chatInput.addEventListener("keydown", (e) => {
    const slashOpen = slashCommandsPopup && !slashCommandsPopup.classList.contains("hidden");
    const mentionOpen = mentionAgentsPopup && !mentionAgentsPopup.classList.contains("hidden");
    const contextOpen = contextMentionsPopup && !contextMentionsPopup.classList.contains("hidden");
    if (slashOpen || mentionOpen || contextOpen) return;
    const isRecording = Boolean(chatForm && chatForm.classList.contains("is-recording"));
    const isGenerating = typeof isSessionGenerating === "function" && isSessionGenerating(activeSessionId);
    const canActOnFollowupGhost = Boolean(
      !e.shiftKey &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      !e.isComposing &&
      !isChatInputComposing &&
      chatInput.value === "" &&
      activeFollowupGhostText &&
      getFollowUpPrefs().autoGenerate &&
      !isRecording &&
      !isGenerating
    );
    if (e.key === "ArrowRight" && canActOnFollowupGhost) {
      e.preventDefault();
      const acceptedGhostText = activeFollowupGhostText;
      clearFollowupGhostText();
      chatInput.value = acceptedGhostText;
      resizeChatInput();
      setChatDraft(activeSessionId, chatInput.value);
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
      if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
        window.HugurA11y.announceStatus("Follow-up suggestion inserted into composer.");
      }
      return;
    }
    if (e.key === "Escape" && canActOnFollowupGhost) {
      e.preventDefault();
      e.stopPropagation();
      clearFollowupGhostText();
      if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
        window.HugurA11y.announceStatus("Follow-up suggestion dismissed.");
      }
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      chatForm.dispatchEvent(new Event("submit"));
    } else if (e.key === "ArrowUp" && chatInput.value === "") {
      const userMsgs = messagesList.querySelectorAll(".message.user");
      if (userMsgs.length > 0) {
        const lastUserMsg = userMsgs[userMsgs.length - 1];
        e.preventDefault();
        enterUserMessageEditMode(lastUserMsg);
      }
    }
  });

  if (btnClearChatProj) {
    btnClearChatProj.addEventListener("click", () => {
      invokeLazyFeature("workspace_providers", "activateProject", "");
    });
  }
}

// Cross-module state setters
export function __set__activeReadAloud(next) {
  _activeReadAloud = next;
  return _activeReadAloud;
}
export function __set__pendingDictationRecovery(next) {
  _pendingDictationRecovery = next;
  return _pendingDictationRecovery;
}
export function __set_activeDragPayload(next) {
  activeDragPayload = next;
  return activeDragPayload;
}
export function __set_activeFolderMenu(next) {
  activeFolderMenu = next;
  return activeFolderMenu;
}
export function __set_activeFolderMenuAnchor(next) {
  activeFolderMenuAnchor = next;
  return activeFolderMenuAnchor;
}
export function __set_activeFolderMenuRow(next) {
  activeFolderMenuRow = next;
  return activeFolderMenuRow;
}
export function __set_activeFolderSettingsId(next) {
  activeFolderSettingsId = next;
  return activeFolderSettingsId;
}
export function __set_activeRowExportMenu(next) {
  activeRowExportMenu = next;
  return activeRowExportMenu;
}
export function __set_activeRowExportRow(next) {
  activeRowExportRow = next;
  return activeRowExportRow;
}
export function __set_editingFolderId(next) {
  editingFolderId = next;
  return editingFolderId;
}
export function __set_editingSessionId(next) {
  editingSessionId = next;
  return editingSessionId;
}
export function __set_isChatInputComposing(next) {
  isChatInputComposing = next;
  return isChatInputComposing;
}
export function __set_lastRenderedVisibleSessionIds(next) {
  lastRenderedVisibleSessionIds = next;
  return lastRenderedVisibleSessionIds;
}
export function __set_lastSidebarClickAt(next) {
  lastSidebarClickAt = next;
  return lastSidebarClickAt;
}
export function __set_lastSidebarClickId(next) {
  lastSidebarClickId = next;
  return lastSidebarClickId;
}
