/**
 * Hugur Chat Import UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurChatImport (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurChatImport = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  let _host = null;

  function bindHost(host) {
    _host = host || null;
  }

  function _ctx(hostOverride) {
    return hostOverride || _host || root || {};
  }

  function sanitizeImportSessionId(rawId) {
    const s = String(rawId || "").trim();
    if (!s) return `import_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    return s.replace(/[^a-zA-Z0-9_\-]/g, "_") || `import_${Date.now()}`;
  }

  function allocateClientUniqueSessionId(baseId, usedSet) {
    const clean = sanitizeImportSessionId(baseId);
    if (!usedSet.has(clean)) {
      usedSet.add(clean);
      return clean;
    }
    for (let i = 1; i < 1000; i++) {
      const cand = `${clean}_copy_${i}`;
      if (!usedSet.has(cand)) {
        usedSet.add(cand);
        return cand;
      }
    }
    const fallback = `${clean}_${Date.now()}`;
    usedSet.add(fallback);
    return fallback;
  }

  async function commitChatImport(hostOverride) {
    const h = _ctx(hostOverride);
    const chatImportState = typeof h.getChatImportState === "function" ? h.getChatImportState() : h.chatImportState;
    if (!chatImportState || chatImportState.isCommitting) return;

    const getChatSessions = () => (typeof h.getChatSessions === "function" ? h.getChatSessions() : h.chatSessions) || [];
    const getActiveSessionId = () => (typeof h.getActiveSessionId === "function" ? h.getActiveSessionId() : h.activeSessionId);
    const apiBase = typeof h.getApiBase === "function" ? h.getApiBase() : (h.API_BASE || "");
    const fetchFn = h.fetch || (root && root.fetch);
    const consoleObj = h.console || console;
    const showToast = h.showToast || function () {};
    const renderChatImportModal = h.renderChatImportModal || function () {};
    const ensureChatHistoryReady = h.ensureChatHistoryReady || async function () {};
    const chatHistoryStore = h.chatHistoryStore;
    const renderChatHistorySidebar = h.renderChatHistorySidebar || function () {};
    const closeChatImportModal = h.closeChatImportModal || function () {};
    const loadSessionMessages = h.loadSessionMessages || function () {};
    const switchChatSession = h.switchChatSession || async function () {};
    const fetchAndHydrateSessionDag = h.fetchAndHydrateSessionDag;
    const normalizeChatTags = h.normalizeChatTags;

    const conflictMode = chatImportState.conflictMode;
    const selectedItems = chatImportState.items.filter(
      (it) => it.selected && !(it.isDuplicate && conflictMode === "skip")
    );
    let skippedCount = chatImportState.items.length - selectedItems.length + chatImportState.skippedInvalidCount;

    if (selectedItems.length === 0) {
      showToast("No conversations selected to import.", "info");
      return;
    }

    chatImportState.isCommitting = true;
    renderChatImportModal();

    try {
      await ensureChatHistoryReady();
      const chatSessions = getChatSessions();
      const existingIds = new Set(chatSessions.map((s) => s.id));
      const prepared = [];

      for (const item of selectedItems) {
        let targetId = item.id;
        if (item.isDuplicate) {
          if (conflictMode === "skip") continue;
          if (conflictMode === "keep_both") {
            targetId = allocateClientUniqueSessionId(item.id, existingIds);
          }
        } else {
          existingIds.add(targetId);
        }

        const payload = {
          ...item.rawPayload,
          id: targetId,
        };
        prepared.push({
          item,
          targetId,
          payload,
        });
      }

      // 1. Sync to local bridge backend (POST /api/sessions/import)
      let backendSynced = false;
      const backendIdQueues = new Map();
      let backendErrors = [];
      try {
        const res = await fetchFn(`${apiBase}/api/sessions/import`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source_format: chatImportState.formatKey,
            conflict_mode: conflictMode,
            sessions: prepared.map((p) => p.payload),
          }),
        });
        const data = await res.json().catch(() => ({}));
        const hasStructuredBatchResult = Boolean(
          data &&
            (Array.isArray(data.imported) ||
              Array.isArray(data.skipped) ||
              Array.isArray(data.errors))
        );
        if (
          (res.ok && data && data.success) ||
          (res.status === 400 && hasStructuredBatchResult && !data.error)
        ) {
          backendSynced = true;
          if (Array.isArray(data.imported)) {
            for (const rec of data.imported) {
              if (!rec || !rec.id) continue;
              const origKey = rec.original_id || rec.id;
              let queue = backendIdQueues.get(origKey);
              if (!queue) {
                queue = [];
                backendIdQueues.set(origKey, queue);
              }
              queue.push(rec.id);
            }
          }
          if (Array.isArray(data.skipped) && data.skipped.length > 0) {
            skippedCount += data.skipped.length;
          }
          if (Array.isArray(data.errors) && data.errors.length > 0) {
            backendErrors = data.errors;
          }
        } else if (res.status >= 400 && res.status < 500 && data && data.error) {
          chatImportState.errorMessage = data.error;
          chatImportState.isCommitting = false;
          renderChatImportModal();
          return;
        }
      } catch (err) {
        if (consoleObj && typeof consoleObj.debug === "function") {
          consoleObj.debug("[ChatImport] Bridge sync unavailable; persisting to IndexedDB only:", err);
        }
      }

      // 2. Build normalized sessions and batch-write to IndexedDB in one transaction
      let sessionsToPersist;
      if (backendSynced) {
        sessionsToPersist = [];
        for (const entry of prepared) {
          const queue =
            backendIdQueues.get(entry.targetId) ||
            backendIdQueues.get(sanitizeImportSessionId(entry.targetId));
          if (!queue || queue.length === 0) continue;
          const finalId = queue.shift();
          sessionsToPersist.push({
            id: finalId,
            title: entry.item.title,
            createdAt: entry.item.createdAt,
            updatedAt: entry.item.updatedAt,
            pinned: entry.item.pinned,
            titleEdited: entry.item.titleEdited,
            messages: entry.item.messages,
            _messagesLoaded: true,
          });
        }
      } else {
        sessionsToPersist = prepared.map((entry) => ({
          id: entry.targetId,
          title: entry.item.title,
          createdAt: entry.item.createdAt,
          updatedAt: entry.item.updatedAt,
          pinned: entry.item.pinned,
          titleEdited: entry.item.titleEdited,
          tags: typeof normalizeChatTags === "function" ? normalizeChatTags(entry.item.tags) : [],
          messages: entry.item.messages,
          _messagesLoaded: true,
        }));
      }

      if (sessionsToPersist.length > 0) {
        await chatHistoryStore.importSessions(sessionsToPersist);

        // 3. Merge into in-memory chatSessions list
        for (const ses of sessionsToPersist) {
          const existingIdx = chatSessions.findIndex((s) => s.id === ses.id);
          if (existingIdx >= 0) {
            chatSessions[existingIdx] = ses;
          } else {
            chatSessions.unshift(ses);
          }
        }
        chatSessions.sort((a, b) => {
          const ta = Date.parse(a.updatedAt || a.createdAt || 0) || 0;
          const tb = Date.parse(b.updatedAt || b.createdAt || 0) || 0;
          return tb - ta;
        });

        renderChatHistorySidebar();
      }
      closeChatImportModal();

      // 4. Select the first newly imported conversation and hydrate its DAG
      if (sessionsToPersist.length > 0) {
        const firstId = sessionsToPersist[0].id;
        if (getActiveSessionId() === firstId) {
          const cur = chatSessions.find((s) => s.id === firstId);
          if (cur) loadSessionMessages(cur);
        } else {
          await switchChatSession(firstId);
        }
        if (backendSynced && typeof fetchAndHydrateSessionDag === "function") {
          await fetchAndHydrateSessionDag(firstId);
        }
      }

      const importedCount = sessionsToPersist.length;
      const skippedSuffix = skippedCount > 0 ? ` (${skippedCount} skipped)` : "";
      const syncSuffix = backendSynced ? "" : " (local IndexedDB only)";
      const errSuffix = backendErrors.length > 0 ? ` · ${backendErrors.length} backend warnings` : "";
      showToast(
        `Imported ${importedCount} ${importedCount === 1 ? "chat" : "chats"}${skippedSuffix}${syncSuffix}${errSuffix}`,
        "success"
      );
    } catch (err) {
      chatImportState.errorMessage = `Import failed: ${err.message || err}`;
      chatImportState.isCommitting = false;
      renderChatImportModal();
    }
  }

  return {
    bindHost,
    sanitizeImportSessionId,
    allocateClientUniqueSessionId,
    commitChatImport,
  };
});
