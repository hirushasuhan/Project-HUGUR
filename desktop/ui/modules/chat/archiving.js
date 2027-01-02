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
import {
  BridgeConnectionStore,
  chatInput,
  fetchBridgeJson,
  formatPanelErrorMessage,
  renderPanelErrorState,
} from "../client/bridge.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import { callIfLoaded, invokeLazyFeature } from "../core/feature_loader.js";
import { API_BASE } from "../state/store.js";
import { closeCommandPalette } from "../ui/command_palette.js";
import { DisclosureOverlayController, _modalA11yController } from "../ui/drawers.js";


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
      const confirmed = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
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


// =========================================================================
// Personalization Memory Manager Modal, Cowork Context Hub & Global Toggle
// =========================================================================

const MEMORY_MANAGER_CATEGORIES = ["user", "feedback", "project", "reference"];
const TEAM_MEMORY_CATEGORIES = ["projects", "areas", "resources", "archives", "tacit", "daily"];
let memoryEnabledState = true;
let memoryManagerModalBound = false;
let coworkMemoryHubBound = false;
const memoryManagerState = {
  scope: "personal", // "personal" | "team"
  entries: [],
  personalEntries: [],
  teamEntries: [],
  searchQuery: "",
  category: "",
  addingNew: false,
  editingScope: null,
  editingCat: null,
  editingKey: null,
  editingRawLine: "",
  draftKey: "",
  draftCat: "user",
  draftContent: "",
  formError: "",
  pendingCollision: null,
  activeSurface: "modal", // "modal" | "cowork"
  busy: false,
};

function getCategoriesForScope(scope) {
  return scope === "team" ? TEAM_MEMORY_CATEGORIES : MEMORY_MANAGER_CATEGORIES;
}

function formatCategoryLabel(cat) {
  const s = String(cat || "").trim();
  if (!s) return "All";
  return s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();
}

function normalizeTeamKeySlug(raw) {
  return String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function normalizeKeyForScope(scope, rawKey) {
  if (scope === "team") {
    return normalizeTeamKeySlug(rawKey);
  }
  return String(rawKey || "").trim().toLowerCase();
}

function getEntriesForScope(scope) {
  return scope === "team" ? memoryManagerState.teamEntries : memoryManagerState.personalEntries;
}

function syncActiveEntriesPointer() {
  memoryManagerState.entries = getEntriesForScope(memoryManagerState.scope);
}

export function formatMemoryEntryCount(count) {
  const n = Number(count) || 0;
  return `${n} ${n === 1 ? "entry" : "entries"}`;
}

export function syncMemoryCountBadges(count) {
  const personalCount = memoryManagerState.personalEntries.length;
  const activeCount = count !== undefined ? count : getEntriesForScope(memoryManagerState.scope).length;
  const settingsEl = document.getElementById("settings-memory-count");
  if (settingsEl) {
    settingsEl.textContent = formatMemoryEntryCount(
      memoryManagerState.scope === "personal" ? activeCount : personalCount
    );
  }
  const activeLabel = formatMemoryEntryCount(activeCount);
  ["memory-manager-count", "cowork-memory-count"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.textContent = activeLabel;
  });
}

export function syncMemoryToggleUI(enabled) {
  const isOn = Boolean(enabled);
  memoryEnabledState = isOn;
  [
    "btn-settings-memory-toggle",
    "btn-modal-memory-toggle",
    "btn-cowork-memory-toggle",
  ].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) {
      btn.setAttribute("aria-checked", isOn ? "true" : "false");
    }
  });
  const coworkLabel = document.getElementById("cowork-memory-toggle-label");
  if (coworkLabel) {
    coworkLabel.textContent = isOn ? "Memory Active" : "Memory Paused";
  }
  const chkChat = document.getElementById("chk-chat-memory-enabled");
  if (chkChat && chkChat.checked !== isOn) {
    chkChat.checked = isOn;
  }
  ["memory-manager-paused-banner", "cowork-memory-paused-banner"].forEach((id) => {
    const banner = document.getElementById(id);
    if (banner) {
      banner.classList.toggle("hidden", isOn);
    }
  });
}

async function applyMemoryEnabledState(nextVal) {
  const desired = Boolean(nextVal);
  const prev = memoryEnabledState;
  syncMemoryToggleUI(desired);
  const res = await fetchBridgeJson("/api/settings/toggle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ feature: "memory", value: desired }),
  });
  if (!res.ok || !res.data || res.data.success === false) {
    syncMemoryToggleUI(prev);
    showToast(
      (res.data && res.data.error) || res.message || "Failed to update Memory preference.",
      "error",
      "Memory Toggle Failed"
    );
    return false;
  }
  const persisted =
    res.data.memory_enabled !== undefined ? Boolean(res.data.memory_enabled) : desired;
  syncMemoryToggleUI(persisted);
  showToast(
    persisted
      ? "Persistent memory enabled for Personal and Team prompts."
      : "Persistent memory paused. Saved entries remain intact on disk.",
    "info",
    persisted ? "Memory Enabled" : "Memory Paused"
  );
  return true;
}

function flattenMemoryResponse(memoryMap) {
  const flat = [];
  if (!memoryMap || typeof memoryMap !== "object") return flat;
  for (const [cat, items] of Object.entries(memoryMap)) {
    if (!Array.isArray(items)) continue;
    items.forEach((item) => {
      if (item && typeof item === "object") {
        flat.push({
          scope: "personal",
          cat: String(item.mem_type || cat || "user").toLowerCase(),
          key: String(item.key || ""),
          content: String(item.content || ""),
          source: String(item.source || "user"),
          updated_at: Number(item.updated_at || item.created_at || 0),
        });
      }
    });
  }
  flat.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0) || a.key.localeCompare(b.key));
  return flat;
}

function flattenTeamParaResponse(data) {
  if (!data || typeof data !== "object") return [];
  if (Array.isArray(data.entries)) {
    return data.entries
      .filter((item) => item && typeof item === "object")
      .map((item) => ({
        scope: "team",
        cat: String(item.category || item.cat || "projects").toLowerCase(),
        key: String(item.key || item.slug || item.name || ""),
        content: String(item.content || ""),
        raw_line: String(item.raw_line || ""),
        updated_at: Number(item.updated_at || 0),
      }));
  }
  const para = data.para_memory || data.para || data;
  const flat = [];
  if (!para || typeof para !== "object") return flat;
  ["projects", "areas", "resources", "archives"].forEach((layer) => {
    const items = para[layer];
    if (!Array.isArray(items)) return;
    items.forEach((it) => {
      if (it && typeof it === "object") {
        flat.push({
          scope: "team",
          cat: layer,
          key: String(it.slug || it.name || ""),
          content: String(it.summary || it.preview || "").trim(),
          raw_line: "",
          updated_at: 0,
        });
      }
    });
  });
  if (Array.isArray(para.tacit)) {
    para.tacit.forEach((line, idx) => {
      const txt = String(line || "").trim();
      if (!txt) return;
      flat.push({
        scope: "team",
        cat: "tacit",
        key: `rule-${idx + 1}`,
        content: txt,
        raw_line: `- ${txt}`,
        updated_at: 0,
      });
    });
  }
  if (Array.isArray(para.daily)) {
    para.daily.forEach((it) => {
      if (it && typeof it === "object") {
        flat.push({
          scope: "team",
          cat: "daily",
          key: String(it.date || it.name || ""),
          content: String(it.excerpt || it.preview || "").trim(),
          raw_line: "",
          updated_at: 0,
        });
      }
    });
  }
  return flat;
}

function syncMemoryScopeControlsUI() {
  const scope = memoryManagerState.scope;
  ["memory-manager-scope-tabs", "cowork-memory-scope-tabs"].forEach((id) => {
    const wrap = document.getElementById(id);
    if (!wrap) return;
    wrap.querySelectorAll(".memory-scope-btn").forEach((btn) => {
      const isAct = (btn.getAttribute("data-memory-scope") || "personal") === scope;
      btn.classList.toggle("is-active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });
  });

  const cats = getCategoriesForScope(scope);
  if (memoryManagerState.category && !cats.includes(memoryManagerState.category)) {
    memoryManagerState.category = "";
  }
  ["memory-manager-category-filters", "cowork-memory-category-filters"].forEach((id) => {
    const wrap = document.getElementById(id);
    if (!wrap) return;
    const expectedCount = cats.length + 1;
    const existingButtons = wrap.querySelectorAll(".memory-cat-filter-btn");
    if (wrap.dataset.renderedScope !== scope || existingButtons.length !== expectedCount) {
      wrap.textContent = "";
      wrap.dataset.renderedScope = scope;
      const allBtn = document.createElement("button");
      allBtn.type = "button";
      allBtn.className = "memory-cat-filter-btn";
      allBtn.setAttribute("data-memory-cat", "");
      allBtn.textContent = "All";
      allBtn.addEventListener("click", () => {
        memoryManagerState.category = "";
        syncMemoryScopeControlsUI();
        renderAllMemorySurfaces();
      });
      wrap.appendChild(allBtn);

      cats.forEach((catVal) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "memory-cat-filter-btn";
        btn.setAttribute("data-memory-cat", catVal);
        btn.textContent = formatCategoryLabel(catVal);
        btn.addEventListener("click", () => {
          memoryManagerState.category = catVal;
          syncMemoryScopeControlsUI();
          renderAllMemorySurfaces();
        });
        wrap.appendChild(btn);
      });
    }

    wrap.querySelectorAll(".memory-cat-filter-btn").forEach((btn) => {
      const catVal = btn.getAttribute("data-memory-cat") || "";
      const isAct = memoryManagerState.category === catVal;
      btn.classList.toggle("is-active", isAct);
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
    });
  });

  ["memory-manager-search", "cowork-memory-search"].forEach((id) => {
    const input = document.getElementById(id);
    if (input && input.value !== memoryManagerState.searchQuery) {
      input.value = memoryManagerState.searchQuery;
    }
  });
}

export function setMemoryManagerScope(nextScope) {
  const normalized = nextScope === "team" ? "team" : "personal";
  if (memoryManagerState.scope !== normalized) {
    memoryManagerState.scope = normalized;
    memoryManagerState.category = "";
    memoryManagerState.addingNew = false;
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
  }
  syncActiveEntriesPointer();
  syncMemoryScopeControlsUI();
  syncMemoryCountBadges(memoryManagerState.entries.length);
  renderAllMemorySurfaces();
}

async function fetchTeamMemoryEntries() {
  const res = await fetchBridgeJson("/api/team/para_memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "list" }),
  });
  if (!res.ok || !res.data || res.data.success === false) {
    return { ok: false, res };
  }
  memoryManagerState.teamEntries = flattenTeamParaResponse(res.data);
  if (res.data.memory_enabled !== undefined) {
    syncMemoryToggleUI(res.data.memory_enabled);
  }
  if (memoryManagerState.scope === "team") {
    syncActiveEntriesPointer();
  }
  return { ok: true, res };
}

export async function refreshMemorySummaryCount() {
  const res = await fetchBridgeJson("/api/cowork/memory");
  if (!res.ok || !res.data || res.data.success === false || !res.data.memory) {
    return;
  }
  const entries = flattenMemoryResponse(res.data.memory);
  memoryManagerState.personalEntries = entries;
  syncActiveEntriesPointer();
  syncMemoryCountBadges(memoryManagerState.entries.length);
  if (res.data.memory_enabled !== undefined) {
    syncMemoryToggleUI(res.data.memory_enabled);
  }
}

const MEMORY_MANAGER_FALLBACK_FOCUS_IDS = [
  "btn-memory-manager-add",
  "memory-manager-search",
  "btn-close-memory-manager-modal",
];

function syncMemoryManagerListSemantics(listEl, hasListItems) {
  if (!listEl) return;
  if (hasListItems) {
    listEl.setAttribute("role", "list");
    listEl.setAttribute("aria-label", "Saved memories");
  } else {
    listEl.removeAttribute("role");
    listEl.removeAttribute("aria-label");
  }
}

function appendMemoryInlineForm(listEl, formEl, asListItem) {
  if (!listEl || !formEl) return;
  if (!asListItem) {
    listEl.appendChild(formEl);
    return;
  }
  const item = document.createElement("div");
  item.className = "memory-manager-form-item";
  item.setAttribute("role", "listitem");
  item.appendChild(formEl);
  listEl.appendChild(item);
}

function isMemoryManagerTopModal() {
  const modal = document.getElementById("memory-manager-modal");
  if (!modal || modal.classList.contains("hidden")) return false;
  if (_modalA11yController && typeof _modalA11yController.getTopModal === "function") {
    const topModal = _modalA11yController.getTopModal();
    if (topModal && topModal !== modal) return false;
  }
  return true;
}

function focusMemoryManagerFallback(fallbackIds = MEMORY_MANAGER_FALLBACK_FOCUS_IDS) {
  if (!isMemoryManagerTopModal()) return null;
  const modal = document.getElementById("memory-manager-modal");
  if (Array.isArray(fallbackIds)) {
    for (let i = 0; i < fallbackIds.length; i += 1) {
      const fb = document.getElementById(fallbackIds[i]);
      if (fb && modal && modal.contains(fb) && !fb.disabled && typeof fb.focus === "function") {
        fb.focus();
        return fb;
      }
    }
  }
  return null;
}

function findMemoryManagerRow(cat, key) {
  const listEl = document.getElementById("memory-manager-list");
  if (!listEl) return null;
  const targetCat = String(cat || "").toLowerCase();
  const targetKey = String(key || "");
  const rows = listEl.querySelectorAll(".memory-manager-row");
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i];
    if (
      String(row.dataset.cat || "").toLowerCase() === targetCat &&
      String(row.dataset.key || "") === targetKey
    ) {
      return row;
    }
  }
  return null;
}

function focusMemoryManagerEntryControl(
  cat,
  key,
  buttonSelector = ".btn-memory-edit",
  fallbackIds = MEMORY_MANAGER_FALLBACK_FOCUS_IDS
) {
  if (!isMemoryManagerTopModal()) return null;
  const row = findMemoryManagerRow(cat, key);
  const btn = row ? row.querySelector(buttonSelector) : null;
  if (btn && !btn.disabled && typeof btn.focus === "function") {
    btn.focus();
    return btn;
  }
  return focusMemoryManagerFallback(fallbackIds);
}

function focusAdjacentMemoryManagerControl(
  preferredIdx,
  selector = ".btn-memory-delete",
  fallbackIds = MEMORY_MANAGER_FALLBACK_FOCUS_IDS
) {
  if (!isMemoryManagerTopModal()) return null;
  const listEl = document.getElementById("memory-manager-list");
  if (listEl && typeof listEl.querySelectorAll === "function") {
    const controls = Array.from(listEl.querySelectorAll(selector)).filter((el) => !el.disabled);
    if (controls.length > 0) {
      const idx = Math.max(0, Math.min(Number(preferredIdx) || 0, controls.length - 1));
      if (typeof controls[idx].focus === "function") {
        controls[idx].focus();
        return controls[idx];
      }
    }
  }
  return focusMemoryManagerFallback(fallbackIds);
}

function announceMemoryManagerStatus(message) {
  const a11y = typeof window !== "undefined" ? window.HugurA11y : null;
  if (a11y && typeof a11y.announceStatus === "function") {
    a11y.announceStatus(message);
  }
}

export async function fetchMemoryManagerEntries(options = {}) {
  const surface = options.surface || "modal";
  const listEl = document.getElementById(
    surface === "cowork" ? "cowork-memory-list" : "memory-manager-list"
  );
  const res = await fetchBridgeJson("/api/cowork/memory");
  if (!res.ok || !res.data || res.data.success === false || !res.data.memory) {
    if (listEl) {
      syncMemoryManagerListSemantics(listEl, false);
      renderPanelErrorState(listEl, {
        message: formatPanelErrorMessage(
          surface === "cowork" ? "persistent memory entries" : "saved memories",
          res
        ),
        onRetry: () => fetchMemoryManagerEntries({ surface }),
        panelKey: surface === "cowork" ? "cowork-memory" : "memory-manager",
      });
    }
    if (surface === "cowork") {
      const mc = document.getElementById("cowork-memory-count");
      if (mc) mc.textContent = "Unavailable";
    }
    return false;
  }
  BridgeConnectionStore.clearFailedPanel("memory-manager");
  BridgeConnectionStore.clearFailedPanel("cowork-memory");
  memoryManagerState.personalEntries = flattenMemoryResponse(res.data.memory);
  if (res.data.memory_enabled !== undefined) {
    syncMemoryToggleUI(res.data.memory_enabled);
  }
  // Best-effort refresh of Team (PARA) entries in parallel without failing Personal memory
  await fetchTeamMemoryEntries().catch(() => {});
  syncActiveEntriesPointer();
  syncMemoryScopeControlsUI();
  syncMemoryCountBadges(memoryManagerState.entries.length);
  renderAllMemorySurfaces();
  return true;
}

function findDuplicateMemoryEntry({ scope, category, key, isEdit, oldScope, oldCat, oldKey }) {
  const normKey = normalizeKeyForScope(scope, key);
  const normCat = String(category || "").trim().toLowerCase();
  if (!normKey) return null;
  if (
    isEdit &&
    scope === oldScope &&
    normCat === String(oldCat || "").trim().toLowerCase() &&
    normKey === normalizeKeyForScope(oldScope || scope, oldKey)
  ) {
    return null;
  }
  const pool = getEntriesForScope(scope);
  return (
    pool.find(
      (entry) =>
        String(entry.cat || "").toLowerCase() === normCat &&
        normalizeKeyForScope(scope, entry.key) === normKey
    ) || null
  );
}

function buildMemoryCollisionBannerElement(collision, keyInputEl) {
  const bar = document.createElement("div");
  bar.className = "memory-collision-banner";
  bar.setAttribute("role", "alert");

  const msg = document.createElement("div");
  msg.className = "memory-collision-message";
  msg.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>`;
  const textSpan = document.createElement("span");
  textSpan.textContent = `Key '${collision.key}' already exists in ${formatCategoryLabel(collision.category)}.`;
  msg.appendChild(textSpan);

  const actions = document.createElement("div");
  actions.className = "memory-collision-actions";

  const overwriteBtn = document.createElement("button");
  overwriteBtn.type = "button";
  overwriteBtn.className = "btn-memory-overwrite";
  overwriteBtn.textContent = "Overwrite";
  overwriteBtn.disabled = memoryManagerState.busy;
  overwriteBtn.addEventListener("click", async () => {
    await submitMemoryManagerForm({
      scope: collision.scope,
      isEdit: collision.isEdit,
      oldScope: collision.oldScope,
      oldCat: collision.oldCat,
      oldKey: collision.oldKey,
      oldRawLine: collision.oldRawLine,
      newCat: collision.category,
      newKey: collision.key,
      newContent: collision.content,
      allowOverwrite: true,
    });
  });

  const renameBtn = document.createElement("button");
  renameBtn.type = "button";
  renameBtn.className = "btn-memory-rename";
  renameBtn.textContent = "Rename";
  renameBtn.disabled = memoryManagerState.busy;
  renameBtn.addEventListener("click", () => {
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    setTimeout(() => {
      const targetInput =
        (keyInputEl && keyInputEl.isConnected && keyInputEl) ||
        document.getElementById(
          collision.surface === "cowork"
            ? `cowork-memory-form-key-${collision.isEdit ? "edit" : "add"}`
            : `memory-form-key-${collision.isEdit ? "edit" : "add"}`
        );
      targetInput?.focus();
      targetInput?.select?.();
    }, 10);
  });

  actions.appendChild(overwriteBtn);
  actions.appendChild(renameBtn);
  bar.appendChild(msg);
  bar.appendChild(actions);
  return bar;
}

function buildMemoryInlineFormElement({
  mode,
  oldCat = "",
  oldKey = "",
  oldRawLine = "",
  surface = "modal",
}) {
  const scope = memoryManagerState.scope;
  const cats = getCategoriesForScope(scope);
  const idPrefix = surface === "cowork" ? "cowork-memory-form" : "memory-form";

  const form = document.createElement("form");
  form.className = "memory-manager-inline-form";
  form.dataset.formMode = mode;
  form.dataset.memoryScope = scope;

  const grid = document.createElement("div");
  grid.className = "memory-manager-form-grid";

  const keyField = document.createElement("div");
  keyField.className = "memory-manager-field";
  const keyId = `${idPrefix}-key-${mode}`;
  const keyLabel = document.createElement("label");
  keyLabel.className = "memory-manager-field-label";
  keyLabel.htmlFor = keyId;
  keyLabel.textContent = "Key";
  const keyInput = document.createElement("input");
  keyInput.type = "text";
  keyInput.id = keyId;
  keyInput.className = "memory-manager-input";
  keyInput.placeholder = scope === "team" ? "e.g. api_style" : "e.g. preferred_language";
  keyInput.value = memoryManagerState.draftKey;
  keyInput.autocomplete = "off";
  keyInput.spellcheck = false;
  keyInput.addEventListener("input", () => {
    memoryManagerState.draftKey = keyInput.value;
    if (memoryManagerState.pendingCollision) {
      memoryManagerState.pendingCollision = null;
      const colNode = form.querySelector(".memory-collision-banner");
      if (colNode) colNode.remove();
    }
    if (memoryManagerState.formError) {
      memoryManagerState.formError = "";
      const errNode = form.querySelector(".memory-manager-form-error");
      if (errNode) errNode.remove();
    }
  });
  keyField.appendChild(keyLabel);
  keyField.appendChild(keyInput);

  const catField = document.createElement("div");
  catField.className = "memory-manager-field";
  const catId = `${idPrefix}-cat-${mode}`;
  const catLabel = document.createElement("label");
  catLabel.className = "memory-manager-field-label";
  catLabel.htmlFor = catId;
  catLabel.textContent = "Category";
  const catSelect = document.createElement("select");
  catSelect.id = catId;
  catSelect.className = "memory-manager-select";
  const defaultCat = cats.includes(memoryManagerState.draftCat)
    ? memoryManagerState.draftCat
    : cats[0];
  cats.forEach((catVal) => {
    const opt = document.createElement("option");
    opt.value = catVal;
    opt.textContent = catVal.toUpperCase();
    if (catVal === defaultCat) {
      opt.selected = true;
    }
    catSelect.appendChild(opt);
  });
  catSelect.addEventListener("change", () => {
    memoryManagerState.draftCat = catSelect.value || cats[0];
    if (memoryManagerState.pendingCollision) {
      memoryManagerState.pendingCollision = null;
      const colNode = form.querySelector(".memory-collision-banner");
      if (colNode) colNode.remove();
    }
  });
  catField.appendChild(catLabel);
  catField.appendChild(catSelect);

  grid.appendChild(keyField);
  grid.appendChild(catField);
  form.appendChild(grid);

  const contentField = document.createElement("div");
  contentField.className = "memory-manager-field";
  const contentId = `${idPrefix}-content-${mode}`;
  const contentLabel = document.createElement("label");
  contentLabel.className = "memory-manager-field-label";
  contentLabel.htmlFor = contentId;
  contentLabel.textContent = "Content";
  const contentArea = document.createElement("textarea");
  contentArea.id = contentId;
  contentArea.className = "memory-manager-textarea";
  contentArea.rows = 2;
  contentArea.placeholder =
    scope === "team"
      ? "Describe the team convention, architecture decision, or shared project note..."
      : "Describe the preference, fact, or convention to remember...";
  contentArea.value = memoryManagerState.draftContent;
  contentArea.addEventListener("input", () => {
    memoryManagerState.draftContent = contentArea.value;
    if (memoryManagerState.formError) {
      memoryManagerState.formError = "";
      const errNode = form.querySelector(".memory-manager-form-error");
      if (errNode) errNode.remove();
    }
  });
  contentField.appendChild(contentLabel);
  contentField.appendChild(contentArea);
  form.appendChild(contentField);

  if (
    memoryManagerState.pendingCollision &&
    memoryManagerState.pendingCollision.scope === scope
  ) {
    form.appendChild(
      buildMemoryCollisionBannerElement(memoryManagerState.pendingCollision, keyInput)
    );
  }

  if (memoryManagerState.formError) {
    const errEl = document.createElement("div");
    errEl.className = "memory-manager-form-error";
    errEl.setAttribute("role", "alert");
    errEl.textContent = memoryManagerState.formError;
    form.appendChild(errEl);
  }

  const actions = document.createElement("div");
  actions.className = "memory-manager-form-actions";

  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "btn btn-secondary btn-sm";
  cancelBtn.textContent = "Cancel";
  cancelBtn.disabled = memoryManagerState.busy;
  cancelBtn.addEventListener("click", () => {
    const wasEdit = mode === "edit";
    memoryManagerState.addingNew = false;
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    if (wasEdit) {
      focusMemoryManagerEntryControl(oldCat, oldKey, ".btn-memory-edit");
    } else {
      focusMemoryManagerFallback();
    }
  });

  const saveBtn = document.createElement("button");
  saveBtn.type = "submit";
  saveBtn.className = "btn btn-primary btn-sm";
  saveBtn.textContent = memoryManagerState.busy ? "Saving..." : "Save";
  saveBtn.disabled = memoryManagerState.busy;

  actions.appendChild(cancelBtn);
  actions.appendChild(saveBtn);
  form.appendChild(actions);

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    await submitMemoryManagerForm({
      scope,
      surface,
      isEdit: mode === "edit",
      oldScope: scope,
      oldCat,
      oldKey,
      oldRawLine,
      newCat: catSelect.value || cats[0],
      newKey: keyInput.value,
      newContent: contentArea.value,
      allowOverwrite: false,
    });
  });

  return form;
}

async function submitMemoryManagerForm({
  scope = memoryManagerState.scope,
  surface = memoryManagerState.activeSurface,
  isEdit,
  oldScope = scope,
  oldCat,
  oldKey,
  oldRawLine = "",
  newCat,
  newKey,
  newContent,
  allowOverwrite = false,
}) {
  if (memoryManagerState.busy) return;
  const targetScope = scope === "team" ? "team" : "personal";
  const validCats = getCategoriesForScope(targetScope);
  const formMode = isEdit ? "edit" : "add";
  const trimmedKey = String(newKey || "").trim();
  const trimmedContent = String(newContent || "").trim();
  const targetCat = validCats.includes(String(newCat || "").toLowerCase())
    ? String(newCat).toLowerCase()
    : validCats[0];

  if (!trimmedKey) {
    memoryManagerState.formError = "Memory key cannot be empty.";
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    focusMemoryManagerFallback([
      `memory-form-key-${formMode}`,
      ...MEMORY_MANAGER_FALLBACK_FOCUS_IDS,
    ]);
    return;
  }
  if (!trimmedContent) {
    memoryManagerState.formError = "Memory content cannot be empty.";
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    focusMemoryManagerFallback([
      `memory-form-content-${formMode}`,
      ...MEMORY_MANAGER_FALLBACK_FOCUS_IDS,
    ]);
    return;
  }

  // Requirement 4: Detect duplicate (scope, category, key) before saving
  if (!allowOverwrite) {
    const duplicate = findDuplicateMemoryEntry({
      scope: targetScope,
      category: targetCat,
      key: trimmedKey,
      isEdit,
      oldScope,
      oldCat,
      oldKey,
    });
    if (duplicate) {
      memoryManagerState.pendingCollision = {
        scope: targetScope,
        category: targetCat,
        key: trimmedKey,
        content: trimmedContent,
        isEdit,
        oldScope,
        oldCat,
        oldKey,
        oldRawLine,
        surface,
        existingEntry: duplicate,
      };
      memoryManagerState.formError = "";
      renderAllMemorySurfaces();
      return;
    }
  }

  memoryManagerState.busy = true;
  memoryManagerState.formError = "";
  memoryManagerState.pendingCollision = null;
  renderAllMemorySurfaces();

  try {
    let savedKey = trimmedKey;
    let savedCat = targetCat;

    const focusInvalidMemoryField = () => {
      const primaryInvalidId = /\bkey\b/i.test(memoryManagerState.formError)
        ? `memory-form-key-${formMode}`
        : `memory-form-content-${formMode}`;
      const secondaryInvalidId =
        primaryInvalidId === `memory-form-key-${formMode}`
          ? `memory-form-content-${formMode}`
          : `memory-form-key-${formMode}`;
      focusMemoryManagerFallback([
        primaryInvalidId,
        secondaryInvalidId,
        ...MEMORY_MANAGER_FALLBACK_FOCUS_IDS,
      ]);
    };

    if (targetScope === "team") {
      const saveRes = await fetchBridgeJson("/api/team/para_memory", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: isEdit ? "update" : "save",
          category: targetCat,
          name: trimmedKey,
          content: trimmedContent,
          overwrite: Boolean(allowOverwrite || isEdit),
          old_category: oldCat || targetCat,
          old_name: oldKey || "",
          old_raw_line: oldRawLine || "",
          source: "user",
        }),
      });
      if (!saveRes.ok || !saveRes.data || saveRes.data.success === false) {
        memoryManagerState.formError =
          (saveRes.data && saveRes.data.error) ||
          saveRes.message ||
          "Could not save Team Memory entry.";
        memoryManagerState.busy = false;
        renderAllMemorySurfaces();
        focusInvalidMemoryField();
        return;
      }
      savedKey = String(saveRes.data.slug || trimmedKey);
      memoryManagerState.teamEntries = flattenTeamParaResponse(saveRes.data);
      Promise.resolve(callIfLoaded("trust_drawer", "fetchOfficeControlPlane")).catch((err) => {
        console.warn("[archiving] Failed to refresh office control plane after saving team memory:", err);
      });
    } else {
      const saveRes = await fetchBridgeJson("/api/cowork/memory/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mem_type: targetCat,
          key: trimmedKey,
          content: trimmedContent,
          source: "user",
        }),
      });
      if (!saveRes.ok || !saveRes.data || saveRes.data.success === false) {
        memoryManagerState.formError =
          (saveRes.data && saveRes.data.error) ||
          saveRes.message ||
          "Could not save memory entry.";
        memoryManagerState.busy = false;
        renderAllMemorySurfaces();
        focusInvalidMemoryField();
        return;
      }

      const savedEntry = saveRes.data.entry || {};
      savedKey = String(savedEntry.key || trimmedKey);
      savedCat = String(savedEntry.mem_type || targetCat).toLowerCase();

      if (isEdit && oldKey && oldCat && (savedKey !== oldKey || savedCat !== oldCat)) {
        const delRes = await fetchBridgeJson("/api/cowork/memory/delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mem_type: oldCat, key: oldKey }),
        });
        if (!delRes.ok || (delRes.data && delRes.data.success === false)) {
          showToast(
            (delRes.data && delRes.data.error) || "Saved updated entry, but failed to remove old entry.",
            "warning",
            "Partial Rename"
          );
        }
      }
    }

    memoryManagerState.addingNew = false;
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.draftKey = "";
    memoryManagerState.draftCat = validCats[0];
    memoryManagerState.draftContent = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
    memoryManagerState.busy = false;

    showToast(
      isEdit ? `Updated memory '${savedKey}'.` : `Saved memory '${savedKey}'.`,
      "success",
      isEdit ? "Memory Updated" : "Memory Saved"
    );
    await fetchMemoryManagerEntries({ surface });
    focusMemoryManagerEntryControl(savedCat, savedKey, ".btn-memory-edit");
  } catch (err) {
    memoryManagerState.formError = err?.message || "Unexpected error while saving memory.";
    memoryManagerState.busy = false;
    renderAllMemorySurfaces();
    focusMemoryManagerFallback([
      `memory-form-key-${formMode}`,
      `memory-form-content-${formMode}`,
      ...MEMORY_MANAGER_FALLBACK_FOCUS_IDS,
    ]);
  }
}

async function deleteMemoryManagerEntry(cat, key, options = {}) {
  const scope = options.scope || memoryManagerState.scope || "personal";
  const rawLine = options.rawLine || "";
  const listEl = document.getElementById("memory-manager-list");
  const rows = listEl ? Array.from(listEl.querySelectorAll(".memory-manager-row")) : [];
  const targetCat = String(cat || "").toLowerCase();
  const targetKey = String(key || "");
  const deletedIdx = rows.findIndex(
    (row) =>
      String(row.dataset.cat || "").toLowerCase() === targetCat &&
      String(row.dataset.key || "") === targetKey
  );
  const ok = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
    title: "Delete Memory Entry",
    badge: scope === "team" ? "Team Memory" : "Memory",
    message: `Delete memory entry '${key}' from ${String(cat).toUpperCase()}? This action cannot be undone.`,
    confirmText: "Delete",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;

  let res;
  if (scope === "team") {
    res = await fetchBridgeJson("/api/team/para_memory", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "delete", category: cat, name: key, raw_line: rawLine }),
    });
  } else {
    res = await fetchBridgeJson("/api/cowork/memory/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mem_type: cat, key }),
    });
  }
  if (!res.ok || !res.data || res.data.success === false) {
    showToast(
      (res.data && res.data.error) || res.message || "Could not delete memory entry.",
      "error",
      "Delete Failed"
    );
    return;
  }
  if (
    memoryManagerState.editingScope === scope &&
    memoryManagerState.editingCat === cat &&
    memoryManagerState.editingKey === key
  ) {
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
  }
  showToast(`Deleted memory entry '${key}'.`, "success", "Memory Deleted");
  await fetchMemoryManagerEntries();
  if (scope === "team") {
    Promise.resolve(callIfLoaded("trust_drawer", "fetchOfficeControlPlane")).catch((err) => {
      console.warn("[archiving] Failed to refresh office control plane after deleting team memory:", err);
    });
  }
  focusAdjacentMemoryManagerControl(deletedIdx >= 0 ? deletedIdx : 0, ".btn-memory-delete");
}

async function clearAllMemoryManagerEntries() {
  if (memoryManagerState.scope === "team") {
    showToast(
      "Delete individual Team Memory entries directly to avoid clearing shared team notes.",
      "info",
      "Team Memory"
    );
    return;
  }
  const total = memoryManagerState.personalEntries.length;
  if (total === 0) return;
  const ok = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
    title: "Clear All Memories",
    badge: "Destructive",
    badgeTone: "danger",
    message: `Permanently delete all ${formatMemoryEntryCount(total)} across all categories? This cannot be undone.`,
    confirmText: "Clear All",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;

  const res = await fetchBridgeJson("/api/cowork/memory/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  if (!res.ok || !res.data || res.data.success === false) {
    showToast(
      (res.data && res.data.error) || res.message || "Could not clear saved memories.",
      "error",
      "Clear Failed"
    );
    return;
  }
  memoryManagerState.addingNew = false;
  memoryManagerState.editingScope = null;
  memoryManagerState.editingCat = null;
  memoryManagerState.editingKey = null;
  memoryManagerState.editingRawLine = "";
  memoryManagerState.formError = "";
  memoryManagerState.pendingCollision = null;
  showToast("Cleared all saved memories.", "success", "Memories Cleared");
  await fetchMemoryManagerEntries();
  focusMemoryManagerFallback();
  announceMemoryManagerStatus("Cleared all saved memories. No saved memories remain.");
}

function renderMemoryListIntoContainer(listEl, { surface }) {
  if (!listEl) return;
  const scope = memoryManagerState.scope;
  const activeEntries = getEntriesForScope(scope);

  if (surface === "modal") {
    const clearBtn = document.getElementById("btn-memory-manager-clear-all");
    if (clearBtn) {
      clearBtn.disabled = scope === "team" || activeEntries.length === 0;
      clearBtn.classList.toggle("hidden", scope === "team");
    }
  }

  const query = String(memoryManagerState.searchQuery || "").trim().toLowerCase();
  const activeCat = String(memoryManagerState.category || "").trim().toLowerCase();

  const filtered = activeEntries.filter((entry) => {
    if (activeCat && entry.cat !== activeCat) return false;
    if (!query) return true;
    return (
      entry.key.toLowerCase().includes(query) ||
      entry.content.toLowerCase().includes(query) ||
      entry.cat.toLowerCase().includes(query)
    );
  });

  const hasListItems = filtered.length > 0;
  syncMemoryManagerListSemantics(listEl, hasListItems);
  listEl.textContent = "";

  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  const target = frag || listEl;

  if (memoryManagerState.addingNew && memoryManagerState.activeSurface === surface) {
    appendMemoryInlineForm(
      target,
      buildMemoryInlineFormElement({ mode: "add", surface }),
      hasListItems
    );
  }

  if (filtered.length === 0 && !(memoryManagerState.addingNew && memoryManagerState.activeSurface === surface)) {
    const empty = document.createElement("div");
    empty.className = surface === "cowork" ? "cowork-memory-empty" : "memory-manager-empty";
    empty.setAttribute("role", "status");
    empty.textContent =
      activeEntries.length === 0
        ? scope === "team"
          ? "No Team (PARA) memories yet. Click '+ Add Memory' to store shared project conventions."
          : "No saved memories yet. Click '+ Add Memory' or tell HUGUR \"Remember that...\" in chat."
        : "No memories match the current search or category filter.";
    if (empty.dataset) empty.dataset.a11yEnhanced = "true";
    listEl.appendChild(empty);
    return;
  }

  filtered.forEach((entry) => {
    if (
      memoryManagerState.activeSurface === surface &&
      memoryManagerState.editingScope === scope &&
      memoryManagerState.editingCat === entry.cat &&
      memoryManagerState.editingKey === entry.key
    ) {
      appendMemoryInlineForm(
        target,
        buildMemoryInlineFormElement({
          mode: "edit",
          oldCat: entry.cat,
          oldKey: entry.key,
          oldRawLine: entry.raw_line || "",
          surface,
        }),
        hasListItems
      );
      return;
    }

    const row = document.createElement("div");
    row.className = surface === "cowork" ? "cowork-memory-row" : "memory-manager-row";
    row.setAttribute("role", "listitem");
    if (row.dataset) {
      row.dataset.scope = scope;
      row.dataset.cat = entry.cat;
      row.dataset.key = entry.key;
      row.dataset.a11yEnhanced = "true";
    }

    const copy = document.createElement("div");
    copy.className = "memory-manager-row-copy";

    const meta = document.createElement("div");
    meta.className = "memory-manager-row-meta";

    const badge = document.createElement("span");
    badge.className = "memory-manager-cat-badge";
    badge.textContent = entry.cat.toUpperCase();

    const keyEl = document.createElement("span");
    keyEl.className = "memory-manager-key";
    keyEl.textContent = entry.key;

    meta.appendChild(badge);
    meta.appendChild(keyEl);

    const contentEl = document.createElement("p");
    contentEl.className = "memory-manager-content";
    contentEl.textContent = entry.content;

    copy.appendChild(meta);
    copy.appendChild(contentEl);

    const actions = document.createElement("div");
    actions.className = "memory-manager-row-actions";

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn-memory-icon btn-memory-edit";
    editBtn.title = "Edit memory";
    editBtn.setAttribute("aria-label", `Edit memory ${entry.key}`);
    editBtn.innerHTML = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>`;
    editBtn.addEventListener("click", () => {
      memoryManagerState.activeSurface = surface;
      memoryManagerState.addingNew = false;
      memoryManagerState.editingScope = scope;
      memoryManagerState.editingCat = entry.cat;
      memoryManagerState.editingKey = entry.key;
      memoryManagerState.editingRawLine = entry.raw_line || "";
      memoryManagerState.draftKey = entry.key;
      memoryManagerState.draftCat = entry.cat;
      memoryManagerState.draftContent = entry.content;
      memoryManagerState.formError = "";
      memoryManagerState.pendingCollision = null;
      renderAllMemorySurfaces();
      const focusId =
        surface === "cowork" ? "cowork-memory-form-key-edit" : "memory-form-key-edit";
      setTimeout(() => document.getElementById(focusId)?.focus(), 10);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className =
      surface === "cowork"
        ? "btn-memory-icon btn-memory-delete btn-del-mem"
        : "btn-memory-icon btn-memory-delete";
    delBtn.title = "Delete memory";
    delBtn.setAttribute("aria-label", `Delete memory ${entry.key}`);
    delBtn.setAttribute("data-cat", entry.cat);
    delBtn.setAttribute("data-key", entry.key);
    delBtn.setAttribute("data-scope", scope);
    delBtn.innerHTML = `<span class="memory-icon-wrap" aria-hidden="true"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></span>`;
    delBtn.addEventListener("click", async () => {
      await deleteMemoryManagerEntry(entry.cat, entry.key, {
        scope,
        rawLine: entry.raw_line || "",
      });
    });

    actions.appendChild(editBtn);
    actions.appendChild(delBtn);

    row.appendChild(copy);
    row.appendChild(actions);
    target.appendChild(row);
  });
  if (frag) listEl.appendChild(frag);
}

function renderMemoryManagerList() {
  const listEl = document.getElementById("memory-manager-list");
  if (!listEl) return;
  renderMemoryListIntoContainer(listEl, { surface: "modal" });
}

function renderCoworkContextHubMemory() {
  const listEl = document.getElementById("cowork-memory-list");
  if (!listEl) return;
  if (listEl.querySelector(".bridge-inline-error")) return;
  renderMemoryListIntoContainer(listEl, { surface: "cowork" });
}

function renderAllMemorySurfaces() {
  renderMemoryManagerList();
  renderCoworkContextHubMemory();
}

export async function openMemoryManagerModal(options = {}) {
  const modal = document.getElementById("memory-manager-modal");
  if (!modal) return;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-options-popover")) {
    DisclosureOverlayController.close("chat-options-popover", { restoreFocus: false });
  }
  if (typeof closeCommandPalette === "function") {
    closeCommandPalette({ skipRestoreFocus: true });
  }
  const searchInput = document.getElementById("memory-manager-search");
  if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput(searchInput);
  const requestedScope = options && options.scope === "team" ? "team" : "personal";
  memoryManagerState.activeSurface = "modal";
  memoryManagerState.scope = requestedScope;
  memoryManagerState.searchQuery = "";
  memoryManagerState.category = "";
  memoryManagerState.addingNew = false;
  memoryManagerState.editingScope = null;
  memoryManagerState.editingCat = null;
  memoryManagerState.editingKey = null;
  memoryManagerState.editingRawLine = "";
  memoryManagerState.formError = "";
  memoryManagerState.pendingCollision = null;
  if (searchInput) searchInput.value = "";
  syncMemoryScopeControlsUI();
  syncMemoryToggleUI(memoryEnabledState);
  modal.classList.remove("hidden");
  await fetchMemoryManagerEntries({ surface: "modal" });
  setTimeout(() => {
    searchInput?.focus();
  }, 15);
}

function closeMemoryManagerModal(options = {}) {
  if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput("memory-manager-search");
  const modal = document.getElementById("memory-manager-modal");
  if (!modal) return { closed: false, previousFocus: null };
  const opts = options && typeof options === "object" && !(options instanceof Event) ? options : {};
  if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
    return _modalA11yController.closeModal(modal, opts);
  }
  modal.classList.add("hidden");
  return { closed: true, previousFocus: null };
}

export function initCoworkMemoryHub() {
  if (coworkMemoryHubBound) return;
  coworkMemoryHubBound = true;

  const scopeTabs = document.getElementById("cowork-memory-scope-tabs");
  const searchInput = document.getElementById("cowork-memory-search");
  const addBtn = document.getElementById("btn-cowork-add-memory");
  const toggleBtn = document.getElementById("btn-cowork-memory-toggle");

  scopeTabs?.querySelectorAll(".memory-scope-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput(searchInput);
      memoryManagerState.activeSurface = "cowork";
      const nextScope = btn.getAttribute("data-memory-scope") || "personal";
      setMemoryManagerScope(nextScope);
    });
  });

  if (typeof bindDebouncedSearchInput === "function") {
    bindDebouncedSearchInput(
      searchInput,
      () => {
        renderAllMemorySurfaces();
      },
      {
        onInput: () => {
          memoryManagerState.searchQuery = searchInput.value || "";
        },
      }
    );
  } else {
    searchInput?.addEventListener("input", () => {
      memoryManagerState.searchQuery = searchInput.value || "";
      renderAllMemorySurfaces();
    });
  }

  addBtn?.addEventListener("click", () => {
    const cats = getCategoriesForScope(memoryManagerState.scope);
    memoryManagerState.activeSurface = "cowork";
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.addingNew = true;
    memoryManagerState.draftKey = "";
    memoryManagerState.draftCat = memoryManagerState.category || cats[0];
    memoryManagerState.draftContent = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    setTimeout(() => document.getElementById("cowork-memory-form-key-add")?.focus(), 10);
  });

  toggleBtn?.addEventListener("click", async () => {
    await applyMemoryEnabledState(!memoryEnabledState);
  });

  syncMemoryScopeControlsUI();
}

export function initMemoryManagerModal() {
  if (memoryManagerModalBound) return;
  memoryManagerModalBound = true;

  const modal = document.getElementById("memory-manager-modal");
  const closeBtn = document.getElementById("btn-close-memory-manager-modal");
  const searchInput = document.getElementById("memory-manager-search");
  const addBtn = document.getElementById("btn-memory-manager-add");
  const clearAllBtn = document.getElementById("btn-memory-manager-clear-all");
  const scopeTabs = document.getElementById("memory-manager-scope-tabs");

  [
    "btn-settings-manage-memories",
    "btn-chat-manage-memories",
    "btn-cowork-manage-memories",
  ].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", () => {
      openMemoryManagerModal();
    });
  });

  ["btn-settings-memory-toggle", "btn-modal-memory-toggle"].forEach((id) => {
    document.getElementById(id)?.addEventListener("click", async () => {
      await applyMemoryEnabledState(!memoryEnabledState);
    });
  });

  document.getElementById("chk-chat-memory-enabled")?.addEventListener("change", async (e) => {
    const nextVal = Boolean(e.target && e.target.checked);
    await applyMemoryEnabledState(nextVal);
  });

  closeBtn?.addEventListener("click", () => {
    closeMemoryManagerModal();
  });

  modal?.addEventListener("click", (e) => {
    if (e.target === modal) {
      closeMemoryManagerModal();
    }
  });

  scopeTabs?.querySelectorAll(".memory-scope-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (typeof cancelDebouncedSearchInput === "function") cancelDebouncedSearchInput(searchInput);
      memoryManagerState.activeSurface = "modal";
      const nextScope = btn.getAttribute("data-memory-scope") || "personal";
      setMemoryManagerScope(nextScope);
    });
  });

  if (typeof bindDebouncedSearchInput === "function") {
    bindDebouncedSearchInput(
      searchInput,
      () => {
        renderAllMemorySurfaces();
      },
      {
        onInput: () => {
          memoryManagerState.searchQuery = searchInput.value || "";
        },
      }
    );
  } else {
    searchInput?.addEventListener("input", () => {
      memoryManagerState.searchQuery = searchInput.value || "";
      renderAllMemorySurfaces();
    });
  }

  addBtn?.addEventListener("click", () => {
    const cats = getCategoriesForScope(memoryManagerState.scope);
    memoryManagerState.activeSurface = "modal";
    memoryManagerState.editingScope = null;
    memoryManagerState.editingCat = null;
    memoryManagerState.editingKey = null;
    memoryManagerState.editingRawLine = "";
    memoryManagerState.addingNew = true;
    memoryManagerState.draftKey = "";
    memoryManagerState.draftCat = memoryManagerState.category || cats[0];
    memoryManagerState.draftContent = "";
    memoryManagerState.formError = "";
    memoryManagerState.pendingCollision = null;
    renderAllMemorySurfaces();
    setTimeout(() => document.getElementById("memory-form-key-add")?.focus(), 10);
  });

  clearAllBtn?.addEventListener("click", async () => {
    await clearAllMemoryManagerEntries();
  });

  document.addEventListener("click", (e) => {
    const pill = e.target && typeof e.target.closest === "function"
      ? e.target.closest(".auto-memory-pill")
      : null;
    if (pill) {
      openMemoryManagerModal();
    }
  });

  initCoworkMemoryHub();
}
