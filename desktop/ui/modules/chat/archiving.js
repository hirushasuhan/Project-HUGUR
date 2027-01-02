// HUGUR Studio ES Module: chat/archiving.js
import { bindDebouncedSearchInput, cancelDebouncedSearchInput } from "../ui/input_debounce.js";
import {
  __set_editingSessionReturnSelector,
  editingSessionReturnSelector,
  exportChatSession,
  formatAllSessionsAsJson,
  getChatSearchSnippet,
  invalidateSavedChatTagsCache,
  isSessionGenerating,
  matchesChatSearch,
  sanitizeExportFilename,
  saveChatSessions,
  triggerBlobDownload,
} from "./bulk_select.js";
import {
  __set_activeSessionId,
  activateFallbackChatSession,
  activeSessionId,
  createNewChatSession,
  deleteChatSession,
  switchChatSession,
  syncArchivedChatUi,
} from "./dag_branches.js";
import {
  __set_editingSessionId,
  closeAllChatExportMenus,
  editingSessionId,
  renderChatHistorySidebar,
} from "./folders.js";
import { stopChatGenerationForSession } from "./generation.js";
import {
  chatFolders,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
  ensureSessionsMessagesLoaded,
} from "./history_db.js";
import { chatInput } from "../client/bridge.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import { _modalA11yController } from "../models/model_hub.js";
import { API_BASE } from "../state/store.js";
import { closeCommandPalette } from "../ui/command_palette.js";
import { showPaiConfirm } from "../ui/modals.js";

// =========================================================================
// Non-Destructive Chat Archiving & Archived Chats Modal
// =========================================================================
let archivedChatsSearchQuery = "";
let archivedChatsSortMode = "archivedAt_desc";
let archivedChatsModalBound = false;

export function getArchivedChatSessions() {
  if (!Array.isArray(chatSessions)) return [];
  return chatSessions.filter((s) => s && !s.ephemeral && Boolean(s.archived));
}

export function updateArchivedChatsCountBadge() {
  const countEl = document.getElementById("archived-chats-count");
  const archivedCount = getArchivedChatSessions().length;
  if (countEl) {
    countEl.textContent = String(archivedCount);
  }
  const btn = document.getElementById("btn-open-archived-chats");
  if (btn) {
    btn.setAttribute(
      "aria-label",
      `Manage Archived Chats (${archivedCount} archived)`
    );
  }
}

export function formatRelativeArchiveTime(isoString) {
  if (!isoString) return "Archived";
  const parsed = Date.parse(isoString);
  if (!Number.isFinite(parsed)) return "Archived";
  const diffSec = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
  if (diffSec < 60) return "Archived just now";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `Archived ${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `Archived ${diffHr}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  if (diffDays === 1) return "Archived 1 day ago";
  if (diffDays < 7) return `Archived ${diffDays} days ago`;
  const diffWeeks = Math.floor(diffDays / 7);
  if (diffWeeks === 1) return "Archived 1 week ago";
  if (diffWeeks < 5) return `Archived ${diffWeeks} weeks ago`;
  const diffMonths = Math.floor(diffDays / 30);
  if (diffMonths === 1) return "Archived 1 month ago";
  return `Archived ${diffMonths} months ago`;
}

export async function archiveChatSession(id, e) {
  e?.stopPropagation();
  await ensureChatHistoryReady();
  const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === id) : null;
  if (!session) return;
  if (session.ephemeral) {
    showToast("Temporary chats cannot be archived.", "info");
    return;
  }
  if (session.archived) {
    showToast("Conversation is already archived.", "info");
    return;
  }
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof editingSessionId !== "undefined" && editingSessionId === id) {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
    }
  }
  if (typeof stopChatGenerationForSession === "function" && isSessionGenerating(id)) {
    stopChatGenerationForSession(id, { silentToast: true });
  }
  const nowIso = new Date().toISOString();
  session.archived = true;
  session.archivedAt = nowIso;
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  await saveChatSessions(id, { immediate: true });

  fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ archived: true }),
  }).catch(() => {});

  if (activeSessionId === id) {
    await activateFallbackChatSession();
  }

  renderChatHistorySidebar();
  const archModal = document.getElementById("archived-chats-modal");
  if (archModal && !archModal.classList.contains("hidden")) {
    renderArchivedChatsModal();
  }

  const label = session.title || "Conversation";
  showToast(`Archived "${label}"`, "info", "Conversation Archived", 6000, {
    actionLabel: "Undo",
    onAction: () => {
      unarchiveChatSession(id, null, { silentToast: false });
    },
  });
}

export async function unarchiveChatSession(id, e, options = {}) {
  e?.stopPropagation();
  await ensureChatHistoryReady();
  const session = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === id) : null;
  if (!session || !session.archived) return;
  session.archived = false;
  session.archivedAt = null;
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  await saveChatSessions(id, { immediate: true });

  fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ archived: false }),
  }).catch(() => {});

  if (activeSessionId === id && typeof syncArchivedChatUi === "function") {
    syncArchivedChatUi(session);
  }
  renderChatHistorySidebar();
  const archModal = document.getElementById("archived-chats-modal");
  if (archModal && !archModal.classList.contains("hidden")) {
    renderArchivedChatsModal();
  }
  if (!options || !options.silentToast) {
    showToast(`Restored "${session.title || "Conversation"}"`, "success");
  }
}

export async function archiveAllChatSessions() {
  await ensureChatHistoryReady();
  const targets = Array.isArray(chatSessions)
    ? chatSessions.filter((s) => s && !s.ephemeral && !s.archived)
    : [];
  if (targets.length === 0) {
    showToast("No active conversations to archive.", "info");
    return;
  }
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof editingSessionId !== "undefined") {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
    }
  }
  const nowIso = new Date().toISOString();
  const archivedIds = [];
  for (const s of targets) {
    if (typeof stopChatGenerationForSession === "function" && isSessionGenerating(s.id)) {
      stopChatGenerationForSession(s.id, { silentToast: true });
    }
    s.archived = true;
    s.archivedAt = nowIso;
    archivedIds.push(s.id);
    chatHistoryStore.markDirty(s.id);
  }
  await chatHistoryStore.flushDirty();
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }

  fetch(`${API_BASE}/api/sessions/archive-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  }).catch(() => {});

  __set_activeSessionId(null);
  createNewChatSession(false);
  renderChatHistorySidebar();
  const archModal = document.getElementById("archived-chats-modal");
  if (archModal && !archModal.classList.contains("hidden")) {
    renderArchivedChatsModal();
  }
  showToast(
    `Archived ${archivedIds.length} conversation${archivedIds.length === 1 ? "" : "s"}`,
    "info",
    "Archived All Chats",
    6000,
    {
      actionLabel: "Undo",
      onAction: async () => {
        for (const sid of archivedIds) {
          const item = chatSessions.find((s) => s && s.id === sid);
          if (item && item.archived) {
            item.archived = false;
            item.archivedAt = null;
            chatHistoryStore.markDirty(sid);
          }
        }
        await chatHistoryStore.flushDirty();
        if (typeof invalidateSavedChatTagsCache === "function") {
          invalidateSavedChatTagsCache();
        }
        fetch(`${API_BASE}/api/sessions/unarchive-all`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        }).catch(() => {});
        if (typeof syncArchivedChatUi === "function") {
          syncArchivedChatUi();
        }
        renderChatHistorySidebar();
        const modalEl = document.getElementById("archived-chats-modal");
        if (modalEl && !modalEl.classList.contains("hidden")) {
          renderArchivedChatsModal();
        }
        showToast("Restored archived conversations", "success");
      },
    }
  );
}

export async function unarchiveAllChatSessions() {
  await ensureChatHistoryReady();
  const targets = getArchivedChatSessions();
  if (targets.length === 0) {
    showToast("No archived conversations to restore.", "info");
    return;
  }
  for (const s of targets) {
    s.archived = false;
    s.archivedAt = null;
    chatHistoryStore.markDirty(s.id);
  }
  await chatHistoryStore.flushDirty();
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }

  fetch(`${API_BASE}/api/sessions/unarchive-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  }).catch(() => {});

  if (typeof syncArchivedChatUi === "function") {
    syncArchivedChatUi();
  }
  renderChatHistorySidebar();
  const archModal = document.getElementById("archived-chats-modal");
  if (archModal && !archModal.classList.contains("hidden")) {
    renderArchivedChatsModal();
  }
  showToast(
    `Restored ${targets.length} archived conversation${targets.length === 1 ? "" : "s"}`,
    "success"
  );
}

export async function exportArchivedChatSessions() {
  await ensureChatHistoryReady();
  const archivedSessions = getArchivedChatSessions();
  if (archivedSessions.length === 0) {
    showToast("No archived conversations to export.", "info");
    return;
  }
  await ensureSessionsMessagesLoaded(archivedSessions, { skipSearchPrime: true });
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename = sanitizeExportFilename(`hugur-archived-chats-${dateTag}`, "hugur-archived-chats") + ".json";
  const foldersArg = typeof chatFolders !== "undefined" && Array.isArray(chatFolders) ? chatFolders : [];
  const jsonText = formatAllSessionsAsJson(archivedSessions, foldersArg);
  triggerBlobDownload(jsonText, filename, "application/json;charset=utf-8");
  showToast(
    `Exported ${archivedSessions.length} archived conversation${archivedSessions.length === 1 ? "" : "s"} as JSON`,
    "success"
  );
}

export function renderArchivedChatsModal() {
  const archModal = document.getElementById("archived-chats-modal");
  const listEl = document.getElementById("archived-chats-list");
  const subtitleEl = document.getElementById("archived-chats-subtitle");
  const btnExportAll = document.getElementById("btn-export-archived-chats");
  const btnUnarchiveAll = document.getElementById("btn-unarchive-all-chats");
  if (!listEl) return;

  const isModalVisible = Boolean(archModal && !archModal.classList.contains("hidden"));
  const activeEl = isModalVisible ? document.activeElement : null;
  let focusSnapshot = null;
  if (isModalVisible && activeEl) {
    if (listEl.contains(activeEl)) {
      const existingRows = Array.from(listEl.querySelectorAll(".archived-chat-row"));
      const activeRow =
        typeof activeEl.closest === "function" ? activeEl.closest(".archived-chat-row") : null;
      const previousIndex = activeRow ? existingRows.indexOf(activeRow) : -1;
      const sessionId = activeRow
        ? activeRow.dataset?.sessionId || activeRow.getAttribute?.("data-session-id") || null
        : null;
      const rowControlSelectors = [
        ".btn-archived-restore",
        ".btn-archived-export",
        ".btn-archived-delete",
        ".archived-chat-open-btn",
      ];
      let controlSelector = null;
      if (typeof activeEl.closest === "function") {
        for (const sel of rowControlSelectors) {
          if (activeEl.closest(sel)) {
            controlSelector = sel;
            break;
          }
        }
      }
      focusSnapshot = {
        kind: "row",
        sessionId,
        previousIndex,
        controlSelector,
      };
    } else if (activeEl === btnUnarchiveAll || activeEl === btnExportAll) {
      focusSnapshot = {
        kind: "toolbar",
        element: activeEl,
      };
    }
  }

  const restoreArchivedChatsFocus = () => {
    if (!focusSnapshot || !isModalVisible) return;
    const focusFallback = () => {
      const searchInput = document.getElementById("archived-chats-search");
      if (searchInput && !searchInput.disabled && typeof searchInput.focus === "function") {
        searchInput.focus();
        return;
      }
      const closeBtn = document.getElementById("btn-close-archived-chats-modal");
      if (closeBtn && !closeBtn.disabled && typeof closeBtn.focus === "function") {
        closeBtn.focus();
      }
    };

    if (focusSnapshot.kind === "toolbar") {
      if (focusSnapshot.element && focusSnapshot.element.disabled) {
        focusFallback();
      }
      return;
    }

    const rows = Array.from(listEl.querySelectorAll(".archived-chat-row"));
    if (rows.length === 0) {
      focusFallback();
      return;
    }

    let targetRow = focusSnapshot.sessionId
      ? rows.find((r) => (r.dataset?.sessionId || r.getAttribute?.("data-session-id")) === focusSnapshot.sessionId)
      : null;
    if (!targetRow) {
      const clampedIdx = Math.min(Math.max(focusSnapshot.previousIndex, 0), rows.length - 1);
      targetRow = rows[clampedIdx] || rows[0];
    }

    const targetControl =
      (focusSnapshot.controlSelector && targetRow.querySelector(focusSnapshot.controlSelector)) ||
      targetRow.querySelector(".btn-archived-restore") ||
      targetRow.querySelector(".archived-chat-open-btn");
    if (targetControl && !targetControl.disabled && typeof targetControl.focus === "function") {
      targetControl.focus();
      return;
    }
    focusFallback();
  };

  const archivedAll = getArchivedChatSessions();
  const totalCount = archivedAll.length;
  if (subtitleEl) {
    subtitleEl.textContent = `${totalCount} archived conversation${totalCount === 1 ? "" : "s"} \u00b7 Hidden from active sidebar`;
  }
  if (btnExportAll) btnExportAll.disabled = totalCount === 0;
  if (btnUnarchiveAll) btnUnarchiveAll.disabled = totalCount === 0;

  const query = String(archivedChatsSearchQuery || "").trim();
  if (
    query &&
    typeof chatHistoryStore !== "undefined" &&
    typeof chatHistoryStore.needsSearchBackfill === "function" &&
    chatHistoryStore.needsSearchBackfill(archivedAll)
  ) {
    chatHistoryStore.ensureSearchIndexBackfill(() => {
      const modalEl = document.getElementById("archived-chats-modal");
      if (modalEl && !modalEl.classList.contains("hidden")) {
        renderArchivedChatsModal();
      }
    });
  }

  let filtered = archivedAll.slice();
  if (query) {
    filtered = filtered.filter((s) =>
      typeof matchesChatSearch === "function"
        ? matchesChatSearch(s, query)
        : String(s.title || "").toLowerCase().includes(query.toLowerCase())
    );
  }

  if (archivedChatsSortMode === "title_asc") {
    filtered.sort((a, b) =>
      String(a.title || "New Conversation").localeCompare(
        String(b.title || "New Conversation"),
        undefined,
        { sensitivity: "base" }
      )
    );
  } else {
    filtered.sort((a, b) => {
      const ta = Date.parse(a.archivedAt || a.updatedAt || a.createdAt || "") || 0;
      const tb = Date.parse(b.archivedAt || b.updatedAt || b.createdAt || "") || 0;
      return tb - ta;
    });
  }

  listEl.innerHTML = "";
  if (totalCount === 0) {
    const empty = document.createElement("div");
    empty.className = "archived-chats-empty";
    empty.textContent = "No archived conversations yet.";
    if (empty.dataset) empty.dataset.a11yEnhanced = "true";
    listEl.appendChild(empty);
    restoreArchivedChatsFocus();
    return;
  }
  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "archived-chats-empty";
    empty.textContent = "No archived conversations match your search.";
    if (empty.dataset) empty.dataset.a11yEnhanced = "true";
    listEl.appendChild(empty);
    restoreArchivedChatsFocus();
    return;
  }

  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  const target = frag || listEl;
  filtered.forEach((session) => {
    const row = document.createElement("div");
    row.className = "archived-chat-row";
    row.setAttribute("role", "listitem");
    if (row.dataset) {
      row.dataset.sessionId = session.id;
      row.dataset.a11yEnhanced = "true";
    }

    const titleText = session.title || "New Conversation";
    const relTime = formatRelativeArchiveTime(session.archivedAt || session.updatedAt);
    const msgCount = Array.isArray(session.messages)
      ? session.messages.length
      : (typeof session.messageCount === "number" && Number.isFinite(session.messageCount)
          ? session.messageCount
          : null);
    const metaText = msgCount !== null
      ? `${relTime} \u00b7 ${msgCount} message${msgCount === 1 ? "" : "s"}`
      : relTime;
    const snippetText = query && typeof getChatSearchSnippet === "function"
      ? getChatSearchSnippet(session, query, 88)
      : "";

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "archived-chat-open-btn";
    openBtn.setAttribute("aria-label", `Open archived conversation: ${titleText}`);

    const titleSpan = document.createElement("span");
    titleSpan.className = "archived-chat-title";
    titleSpan.textContent = titleText;
    openBtn.appendChild(titleSpan);

    const metaSpan = document.createElement("span");
    metaSpan.className = "archived-chat-meta";
    metaSpan.textContent = metaText;
    openBtn.appendChild(metaSpan);

    if (snippetText) {
      const snipSpan = document.createElement("span");
      snipSpan.className = "archived-chat-snippet";
      snipSpan.textContent = snippetText;
      openBtn.appendChild(snipSpan);
    }

    openBtn.addEventListener("click", async () => {
      closeArchivedChatsModal({ skipRestoreFocus: true });
      switchTab("chat");
      await switchChatSession(session.id);
      chatInput?.focus();
    });

    const actions = document.createElement("div");
    actions.className = "archived-chat-actions";

    const restoreBtn = document.createElement("button");
    restoreBtn.type = "button";
    restoreBtn.className = "btn-archived-restore";
    restoreBtn.textContent = "Restore";
    restoreBtn.setAttribute("aria-label", `Restore conversation: ${titleText}`);
    restoreBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      unarchiveChatSession(session.id, ev);
    });

    const exportBtn = document.createElement("button");
    exportBtn.type = "button";
    exportBtn.className = "btn-archived-icon btn-archived-export";
    exportBtn.title = "Export as JSON";
    exportBtn.setAttribute("aria-label", `Export archived conversation as JSON: ${titleText}`);
    exportBtn.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>`;
    exportBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      exportChatSession(session.id, "json");
    });

    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "btn-archived-icon btn-archived-delete";
    deleteBtn.title = "Delete permanently";
    deleteBtn.setAttribute("aria-label", `Delete archived conversation permanently: ${titleText}`);
    deleteBtn.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`;
    deleteBtn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      const confirmed = await showPaiConfirm({
        title: "Delete Archived Conversation",
        badge: "Destructive",
        badgeTone: "danger",
        message: `Permanently delete "${titleText}" and its attachments? This cannot be undone.`,
        confirmText: "Delete",
        cancelText: "Cancel",
        danger: true,
      });
      if (confirmed) {
        await deleteChatSession(session.id);
      }
    });

    actions.appendChild(restoreBtn);
    actions.appendChild(exportBtn);
    actions.appendChild(deleteBtn);

    row.appendChild(openBtn);
    row.appendChild(actions);
    target.appendChild(row);
  });
  if (frag) listEl.appendChild(frag);

  restoreArchivedChatsFocus();
}

export async function openArchivedChatsModal() {
  await ensureChatHistoryReady();
  const modal = document.getElementById("archived-chats-modal");
  if (!modal) return;
  if (typeof closeCommandPalette === "function") {
    closeCommandPalette({ skipRestoreFocus: true });
  }
  const searchInput = document.getElementById("archived-chats-search");
  const sortSelect = document.getElementById("archived-chats-sort");
  if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput(searchInput);
  archivedChatsSearchQuery = "";
  if (searchInput) searchInput.value = "";
  if (sortSelect) sortSelect.value = archivedChatsSortMode;
  renderArchivedChatsModal();
  modal.classList.remove("hidden");
  setTimeout(() => {
    searchInput?.focus();
  }, 15);
}

export function closeArchivedChatsModal(options = {}) {
  if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput("archived-chats-search");
  const modal = document.getElementById("archived-chats-modal");
  if (!modal) return { closed: false, previousFocus: null };
  const opts = options && typeof options === "object" && !(options instanceof Event) ? options : {};
  if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
    return _modalA11yController.closeModal(modal, opts);
  }
  modal.classList.add("hidden");
  return { closed: true, previousFocus: null };
}

export function initArchivedChatsModal() {
  if (archivedChatsModalBound) return;
  archivedChatsModalBound = true;

  const openBtn = document.getElementById("btn-open-archived-chats");
  const modal = document.getElementById("archived-chats-modal");
  const closeBtn = document.getElementById("btn-close-archived-chats-modal");
  const doneBtn = document.getElementById("btn-done-archived-chats-modal");
  const searchInput = document.getElementById("archived-chats-search");
  const sortSelect = document.getElementById("archived-chats-sort");
  const exportBtn = document.getElementById("btn-export-archived-chats");
  const unarchiveAllBtn = document.getElementById("btn-unarchive-all-chats");

  openBtn?.addEventListener("click", () => {
    openArchivedChatsModal();
  });
  closeBtn?.addEventListener("click", () => {
    closeArchivedChatsModal();
  });
  doneBtn?.addEventListener("click", () => {
    closeArchivedChatsModal();
  });
  modal?.addEventListener("click", (e) => {
    if (e.target === modal) {
      closeArchivedChatsModal();
    }
  });
  if (typeof bindDebouncedSearchInput === "function") {
    bindDebouncedSearchInput(
      searchInput,
      () => {
        renderArchivedChatsModal();
      },
      {
        onInput: () => {
          archivedChatsSearchQuery = searchInput.value || "";
        },
      }
    );
  } else {
    searchInput?.addEventListener("input", () => {
      archivedChatsSearchQuery = searchInput.value || "";
      renderArchivedChatsModal();
    });
  }
  sortSelect?.addEventListener("change", () => {
    if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput(searchInput);
    archivedChatsSortMode = sortSelect.value || "archivedAt_desc";
    renderArchivedChatsModal();
  });
  exportBtn?.addEventListener("click", () => {
    exportArchivedChatSessions();
  });
  unarchiveAllBtn?.addEventListener("click", async () => {
    await unarchiveAllChatSessions();
  });
}
// Thin domain facade re-exports for backward compatibility
export { registerMemoryHubHooks, assertMemoryHubHooksRegistered, formatMemoryEntryCount, syncMemoryCountBadges, syncMemoryToggleUI, setMemoryManagerScope, refreshMemorySummaryCount, fetchMemoryManagerEntries, openMemoryManagerModal, initCoworkMemoryHub, initMemoryManagerModal } from "../cowork/memory_hub.js";
