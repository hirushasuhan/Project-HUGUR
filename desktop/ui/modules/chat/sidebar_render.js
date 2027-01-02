// HUGUR Studio ES Module: chat/sidebar_render.js
import { archiveChatSession, updateArchivedChatsCountBadge } from "./archiving.js";
import {
  __set_activeTagPopoverAnchor,
  __set_activeTagPopoverRow,
  __set_editingSessionReturnSelector,
  _titleRegeneratingSessions,
  activeTagPopover,
  activeTagPopoverAnchor,
  activeTagPopoverRow,
  activeTagPopoverSessionId,
  chatSelectionMode,
  closeChatTagPopover,
  editingSessionReturnSelector,
  enterChatSelectionMode,
  exportChatSession,
  getChatSearchSnippet,
  isSessionGenerating,
  matchChatSearchWithSnippet,
  matchesChatSearch,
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
  activeSessionId,
  cloneOrSplitChatSession,
  deleteChatSession,
  isTemporarySession,
  switchChatSession,
} from "./dag_branches.js";
import {
  __set_activeDragPayload,
  activeFolderMenu,
  activeFolderSettingsId,
  attachDropTargetHandlers,
  closeAllFolderMenus,
  createNewChatSessionInFolder,
  __set_editingFolderId,
  editingFolderId,
  hasFolderConfiguredDefaults,
  openFolderActionsMenu,
  openFolderSettingsDrawer,
  openMoveToFolderMenu,
  renameChatFolder,
  startFolderInlineRename,
  toggleFolderExpanded,
} from "./folders.js";
import {
  cancelPendingChatHistorySearch,
  chatFolders,
  chatHistorySearchQuery,
  chatHistoryStore,
  chatSessions,
  handleSidebarSearchBackfillUpdate,
} from "./history_db.js";
import {
  activeChatTagFilters,
  btnExportCurrentChat,
  chatHeaderExportMenu,
  chatHistoryList,
} from "../client/bridge.js";
import { renderAccessibleIconButtonHtml, showToast } from "../client/lifecycle.js";
import { escapeHtml } from "../settings/updater_controller.js";

export let activeRowExportMenu = null;
export let activeRowExportRow = null;
export let editingSessionId = null;
export let lastRenderedVisibleSessionIds = [];
export let lastSidebarClickAt = 0;
export let lastSidebarClickId = null;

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
      __set_editingSessionReturnSelector(null);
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
      __set_editingSessionReturnSelector(null);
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
    __set_activeDragPayload(payload);
    item.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-hugur-tree-item", JSON.stringify(payload));
      e.dataTransfer.setData("text/plain", JSON.stringify(payload));
    } catch { /* ignore */ }
  });
  item.addEventListener("dragend", () => {
    __set_activeDragPayload(null);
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
      __set_editingFolderId(null);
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
      __set_editingFolderId(null);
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
    __set_activeDragPayload(payload);
    row.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-hugur-tree-item", JSON.stringify(payload));
      e.dataTransfer.setData("text/plain", JSON.stringify(payload));
    } catch { /* ignore */ }
  });
  row.addEventListener("dragend", () => {
    __set_activeDragPayload(null);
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
      __set_activeTagPopoverRow(newRow);
      __set_activeTagPopoverAnchor(newAnchor);
      newRow.classList.add("menu-open");
      newAnchor.classList.add("is-open");
      newAnchor.setAttribute("aria-expanded", "true");
      if (typeof positionChatTagPopover === "function") {
        positionChatTagPopover(activeTagPopover, newAnchor);
      }
    } else {
      if (typeof activeTagPopoverRow !== "undefined") __set_activeTagPopoverRow(null);
      if (typeof activeTagPopoverAnchor !== "undefined") __set_activeTagPopoverAnchor(null);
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

// Cross-module state setters
export function __set_activeRowExportMenu(next) {
  activeRowExportMenu = next;
  return activeRowExportMenu;
}
export function __set_activeRowExportRow(next) {
  activeRowExportRow = next;
  return activeRowExportRow;
}
export function __set_editingSessionId(next) {
  editingSessionId = next;
  return editingSessionId;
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
