// HUGUR Studio ES Module: chat/archiving.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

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
    editingSessionId = null;
    if (typeof editingSessionReturnSelector !== "undefined") {
      editingSessionReturnSelector = null;
    }
  }
  if (typeof stopChatGenerationForSession === "function" && isSessionGenerating(id)) {
    stopChatGenerationForSession(id, { silentToast: true });
  }
  const nowIso = new Date().toISOString();
  session.archived = true;
  session.archivedAt = nowIso;
  await saveChatSessions(id, { immediate: true });

  fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ archived: true }),
  }).catch(() => {});

  if (activeSessionId === id) {
    const remainingActive = chatSessions.filter((s) => s && !s.ephemeral && !s.archived);
    if (remainingActive.length > 0) {
      const nextSession = remainingActive[0];
      activeSessionId = nextSession.id;
      try {
        localStorage.setItem(ACTIVE_CHAT_SESSION_KEY, activeSessionId);
      } catch (_) {}
      if (typeof syncPresetFromSession === "function") {
        syncPresetFromSession(nextSession);
      }
      if (typeof restoreChatDraftForSession === "function") {
        restoreChatDraftForSession(activeSessionId);
      }
      await ensureSessionMessagesLoaded(nextSession);
      if (activeSessionId === nextSession.id) {
        loadSessionMessages(nextSession);
      }
    } else {
      activeSessionId = null;
      createNewChatSession(false);
    }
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
  await saveChatSessions(id, { immediate: true });

  fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ archived: false }),
  }).catch(() => {});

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
    editingSessionId = null;
    if (typeof editingSessionReturnSelector !== "undefined") {
      editingSessionReturnSelector = null;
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

  fetch(`${API_BASE}/api/sessions/archive-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  }).catch(() => {});

  activeSessionId = null;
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
        fetch(`${API_BASE}/api/sessions/unarchive-all`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        }).catch(() => {});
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

  fetch(`${API_BASE}/api/sessions/unarchive-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  }).catch(() => {});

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
  await Promise.all(archivedSessions.map((s) => ensureSessionMessagesLoaded(s)));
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
  const listEl = document.getElementById("archived-chats-list");
  const subtitleEl = document.getElementById("archived-chats-subtitle");
  const btnExportAll = document.getElementById("btn-export-archived-chats");
  const btnUnarchiveAll = document.getElementById("btn-unarchive-all-chats");
  if (!listEl) return;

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
    listEl.appendChild(empty);
    return;
  }
  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "archived-chats-empty";
    empty.textContent = "No archived conversations match your search.";
    listEl.appendChild(empty);
    return;
  }

  filtered.forEach((session) => {
    const row = document.createElement("div");
    row.className = "archived-chat-row";
    row.setAttribute("role", "listitem");
    row.dataset.sessionId = session.id;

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
    listEl.appendChild(row);
  });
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
  searchInput?.addEventListener("input", () => {
    archivedChatsSearchQuery = searchInput.value || "";
    renderArchivedChatsModal();
  });
  sortSelect?.addEventListener("change", () => {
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



registerCompatGlobals({ getArchivedChatSessions, updateArchivedChatsCountBadge, formatRelativeArchiveTime, archiveChatSession, unarchiveChatSession, archiveAllChatSessions, unarchiveAllChatSessions, exportArchivedChatSessions, renderArchivedChatsModal, openArchivedChatsModal, closeArchivedChatsModal, initArchivedChatsModal }, "chat/archiving.js");
defineGlobalState("archivedChatsSearchQuery", () => archivedChatsSearchQuery, (__v) => { archivedChatsSearchQuery = __v; });
defineGlobalState("archivedChatsSortMode", () => archivedChatsSortMode, (__v) => { archivedChatsSortMode = __v; });
defineGlobalState("archivedChatsModalBound", () => archivedChatsModalBound, (__v) => { archivedChatsModalBound = __v; });
