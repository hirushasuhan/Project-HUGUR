// HUGUR Studio ES Module: chat/folders.js
import { escapeHtml } from "../state/store.js";
import {
  __set_chatSelectionMode,
  __set_selectionAnchorId,
  announceSelectionCount,
  chatSelectionMode,
  exitChatSelectionMode,
  getVisibleSidebarSessionIds,
  moveChatSessionsBatchToFolder,
  saveChatSessions,
  selectSessionRange,
  selectedSessionIds,
  selectionAnchorId,
  startSidebarRename,
  toggleSessionSelected,
} from "./bulk_select.js";
import { activeSessionId, createNewChatSession } from "./dag_branches.js";
import {
  __set_activeRagCollectionIds,
  activeRagCollectionIds,
  renderChatAttachmentsTray,
  saveActiveRagCollections,
} from "./followups.js";
import {
  MAX_FOLDER_DEPTH,
  __set_chatFolders,
  chatFolders,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
} from "./history_db.js";
import { exportChatFolder } from "./import_modal.js";
import {
  DEFAULT_CHAT_INFERENCE_PARAMS,
  hasActiveInferenceOverrides,
  normalizeChatInferenceParams,
  normalizeReasoningEffort,
  setParamsInspectorOpen,
  syncParamsInspectorFromSession,
} from "./inference_params.js";
import {
  closeAllChatExportMenus,
  __set_editingSessionId,
  hasOpenChatExportMenu,
  renderChatHistorySidebar,
} from "./sidebar_render.js";
import { chatHistoryList } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { fetchRagCollections, ragCollections, renderRagCollectionsList } from "../rag/documents_drawer.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";
import { showPaiConfirm } from "../ui/modals.js";

export let activeDragPayload = null;
export let activeFolderMenu = null;
export let activeFolderMenuAnchor = null;
export let activeFolderMenuRow = null;
export let activeFolderSettingsId = null;
export let editingFolderId = null;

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
    __set_editingSessionId(null);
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
  __set_editingSessionId(null);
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

  if (!options.skipConfirm && typeof showPaiConfirm === "function") {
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
    const ok = await showPaiConfirm({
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
  __set_chatFolders(chatFolders.filter((f) => f && f.id !== folderId));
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
        __set_activeRagCollectionIds([...defaults.defaultRagCollectionIds]);
        if (typeof saveActiveRagCollections === "function") saveActiveRagCollections();
        if (typeof renderRagCollectionsList === "function") renderRagCollectionsList();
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
      await exportChatFolder(folderId);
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
  const cols = typeof ragCollections !== "undefined" && Array.isArray(ragCollections) ? ragCollections : [];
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

  if (typeof fetchRagCollections === "function" && (!Array.isArray(ragCollections) || ragCollections.length === 0)) {
    fetchRagCollections().then(() => {
      if (activeFolderSettingsId === folder.id) {
        const current = getFolderById(folder.id);
        renderFolderSettingsRagList(current ? current.defaultRagCollectionIds : []);
      }
    }).catch(() => {});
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
          __set_chatSelectionMode(true);
        }
        if (nodeType === "chat" && !selectionAnchorId) {
          __set_selectionAnchorId(nodeId);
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
          __set_chatSelectionMode(true);
        }
        if (nodeType === "chat" && !selectionAnchorId) {
          __set_selectionAnchorId(nodeId);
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
        __set_selectionAnchorId(visibleIds[0]);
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
if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("folder-settings", {
    isOpen: () => {
      const el = document.getElementById("folder-settings-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof closeFolderSettingsDrawer === "function") {
        closeFolderSettingsDrawer({ restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}

// Cross-module state setters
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
export function __set_editingFolderId(next) {
  editingFolderId = next;
  return editingFolderId;
}
export let isChatInputComposing = false;
export function __set_isChatInputComposing(next) {
  isChatInputComposing = next;
  return isChatInputComposing;
}
// Thin domain facade re-exports for backward compatibility
export { activeRowExportMenu, activeRowExportRow, editingSessionId, lastRenderedVisibleSessionIds, lastSidebarClickAt, lastSidebarClickId, hasOpenChatExportMenu, closeAllChatExportMenus, handleExportMenuKeydown, openRowExportMenu, createChatHistoryItemElement, announceChatHistorySearchStatus, createChatFolderNodeElement, patchSidebarActiveSession, patchSidebarSelectionState, patchSidebarGeneratingState, renderChatHistorySidebar, __set_activeRowExportMenu, __set_activeRowExportRow, __set_editingSessionId, __set_lastRenderedVisibleSessionIds, __set_lastSidebarClickAt, __set_lastSidebarClickId } from "./sidebar_render.js";
export { registerVoiceDictationHooks, assertVoiceDictationHooksRegistered, AUDIO_SETTINGS_STORAGE_KEY, DEFAULT_AUDIO_SETTINGS, _activeReadAloud, _pendingDictationRecovery, getAudioSettings, saveAudioSettings, syncAudioSettingsControls, formatAudioSpeedLabel, stripMarkdownForSpeech, clearPendingDictationRecovery, openAudioSettings, _audioMimeToExtension, downloadPendingDictationAudio, _isComposerAudioNoticeButtonEnabled, showComposerAudioNotice, hideComposerAudioNotice, _announceComposerAudioStatus, _announceComposerAudioAlert, _isFocusInDictationOrLost, _restoreDictationFocus, _setReadAloudButtonIdle, stopActiveReadAloud, toggleReadAloudForMessage, maybeAutoReadAssistantMessage, _formatElapsedSeconds, _resetDictationUi, _cleanupDictationResources, cancelLocalDictation, _blobToBase64, _showDictationRecoveryNotice, _installOfflineDictation, _showDictationPreflightNotice, _submitPendingDictation, retryPendingDictation, confirmLocalDictation, startLocalDictation, initLocalVoiceDictation, _renderAudioRuntimeStatus, loadAudioRuntimeStatus, initAudioSettings, __set__activeReadAloud, __set__pendingDictationRecovery } from "./voice_dictation.js";
