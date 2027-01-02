// HUGUR Studio ES Module: chat/history_db.js
import { registerUiActionHandlers } from "../state/store.js";
import { archiveAllChatSessions, initArchivedChatsModal, initMemoryManagerModal, unarchiveChatSession } from "./archiving.js";
import {
  chatSelectionMode,
  clearFailedBulkVaultBanner,
  deleteSelectedChatSessions,
  exitChatSelectionMode,
  exportAllChatSessions,
  exportChatSession,
  exportSelectedChatSessions,
  invalidateSavedChatTagsCache,
  normalizeChatTags,
  openChatTagPopover,
  reconcileBackendChatJobs,
  requestSessionTitleGeneration,
  retryFailedBulkVaultCleanup,
  saveChatSessions,
  selectedSessionIds,
  startHeaderTitleRename,
  toggleChatSelectionMode,
  togglePinSelectedChatSessions,
  toggleSelectAllVisibleSessions,
} from "./bulk_select.js";
import {
  __set_activeSessionId,
  activeSessionId,
  clearAllChatSessions,
  clearChatHistorySearch,
  confirmLeaveTemporaryChatIfNeeded,
  createNewChatSession,
  createNewTemporaryChatSession,
  discardTemporarySession,
  initBranchesDrawer,
  isTemporaryChatDefaultEnabled,
  isTemporaryChatUrlParamEnabled,
  isTemporarySession,
  loadSessionMessages,
  promoteTemporaryChatSession,
  switchChatSession,
  syncSplitOriginUi,
} from "./dag_branches.js";
import {
  activeFolderMenu,
  activeRowExportMenu,
  bindChatHistoryTreeKeyboardNav,
  closeAllChatExportMenus,
  createChatFolder,
  editingFolderId,
  editingSessionId,
  handleExportMenuKeydown,
  hasOpenChatExportMenu,
  initFolderSettingsDrawer,
  openMoveToFolderMenu,
  renderChatHistorySidebar,
} from "./folders.js";
import { stripAttachmentForStorage } from "./followups.js";
import { normalizeChatInferenceParams } from "./inference_params.js";
import {
  btnChatHeaderTags,
  btnClearAllHistory,
  btnClearChatSearch,
  btnExportAllHistory,
  btnExportCurrentChat,
  btnNewChat,
  btnToggleChatHistory,
  chatHeaderExportMenu,
  chatHistorySearchInput,
  chatHistorySidebar,
  currentChatTitle,
  projectEditorState,
} from "../client/bridge.js";
import { flushChatDrafts, loadChatDrafts, restoreChatDraftForSession, showToast } from "../client/lifecycle.js";
import { callIfLoaded, invokeLazyFeature } from "../core/feature_loader.js";

import { RightDrawerCoordinator } from "../ui/drawers.js";
export let chatFolders = [];
export let chatHistorySearchQuery = "";
export let chatSessions = [];


// ==========================================================================
// Chat History & Saved Conversation Sessions Engine (IndexedDB: hugur_chat_db)
// ==========================================================================

export const CHAT_DB_NAME = "hugur_chat_db";
export const CHAT_DB_VERSION = 2;
export const CHAT_STORE_META = "session_meta";
export const CHAT_STORE_MESSAGES = "session_messages";
export const CHAT_STORE_FOLDERS = "folders";
export const MAX_FOLDER_DEPTH = 5;
export const LEGACY_CHAT_SESSIONS_KEY = "pai_chat_sessions";
export const LEGACY_TOMBSTONES_KEY = "pai_chat_legacy_tombstones";
export const ACTIVE_CHAT_SESSION_KEY = "pai_active_chat_session_id";
export const FALLBACK_ACTIVE_SESSION_KEY = "pai_active_chat_session_fallback";
export const CHAT_SAVE_DEBOUNCE_MS = 250;
export const CHAT_SEARCH_DEBOUNCE_MS = 135;
export const CHAT_SEARCH_DIGEST_MAX_CHARS = 16384;
export const CHAT_SEARCH_BACKFILL_BATCH_SIZE = 8;
export const CHAT_SEARCH_BACKFILL_NOTIFY_MS = 50;

export function buildSessionSearchText(messages, maxChars = CHAT_SEARCH_DIGEST_MAX_CHARS) {
  if (!Array.isArray(messages) || messages.length === 0) return "";
  const limit = Number.isFinite(maxChars) && maxChars > 0 ? Math.floor(maxChars) : CHAT_SEARCH_DIGEST_MAX_CHARS;
  const parts = [];
  let totalLen = 0;

  for (let i = 0; i < messages.length && totalLen < limit; i++) {
    const m = messages[i];
    if (!m || typeof m !== "object" || typeof m.text !== "string") continue;
    if (m.role && m.role !== "user" && m.role !== "assistant") continue;
    const cleaned = m.text
      .replace(/data:[a-zA-Z0-9.+/-]+;base64,[A-Za-z0-9+/=\s]+/gi, " ")
      .replace(/\s+/g, " ")
      .trim();
    if (!cleaned) continue;
    const sepLen = parts.length > 0 ? 1 : 0;
    const remaining = limit - totalLen - sepLen;
    if (remaining <= 0) break;
    if (cleaned.length <= remaining) {
      parts.push(cleaned);
      totalLen += sepLen + cleaned.length;
    } else {
      parts.push(cleaned.slice(0, remaining).trimEnd());
      break;
    }
  }

  return parts.join(" ");
}

function setSessionSearchCache(session, value) {
  Object.defineProperty(session, "_searchCache", {
    value,
    writable: true,
    configurable: true,
    enumerable: false,
  });
}

export function invalidateSessionSearchCache(session) {
  if (!session || typeof session !== "object") return;
  setSessionSearchCache(session, null);
}

export function getSessionSearchCache(session) {
  if (!session || typeof session !== "object") {
    return { title: "", titleLower: "", bodyText: "", bodyLower: "" };
  }
  const curTitle = typeof session.title === "string" ? session.title : "";
  const existing = session._searchCache;

  if (Array.isArray(session.messages)) {
    const msgs = session.messages;
    const msgLen = msgs.length;
    const lastMsg = msgLen > 0 ? msgs[msgLen - 1] : null;
    const lastMsgText = lastMsg && typeof lastMsg.text === "string" ? lastMsg.text : "";
    if (
      existing &&
      existing.isMessages === true &&
      existing.messagesRef === msgs &&
      existing.messagesLen === msgLen &&
      existing.lastMsgText === lastMsgText &&
      existing.title === curTitle
    ) {
      return existing;
    }
    const bodyText = buildSessionSearchText(msgs);
    session.searchText = bodyText;
    const entry = {
      isMessages: true,
      messagesRef: msgs,
      messagesLen: msgLen,
      lastMsgText,
      searchTextRef: bodyText,
      title: curTitle,
      titleLower: curTitle.toLowerCase(),
      bodyText,
      bodyLower: bodyText.toLowerCase(),
    };
    setSessionSearchCache(session, entry);
    return entry;
  }

  const rawSearchText = typeof session.searchText === "string" ? session.searchText : "";
  if (
    existing &&
    existing.isMessages === false &&
    existing.searchTextRef === rawSearchText &&
    existing.title === curTitle
  ) {
    return existing;
  }
  const bodyText = rawSearchText ? rawSearchText.replace(/\s+/g, " ").trim() : "";
  const entry = {
    isMessages: false,
    messagesRef: null,
    messagesLen: 0,
    lastMsgText: "",
    searchTextRef: rawSearchText,
    title: curTitle,
    titleLower: curTitle.toLowerCase(),
    bodyText,
    bodyLower: bodyText.toLowerCase(),
  };
  setSessionSearchCache(session, entry);
  return entry;
}

export function primeSessionSearchCache(session, bodyText) {
  if (!session || typeof session !== "object") return;
  const curTitle = typeof session.title === "string" ? session.title : "";
  const normalized = typeof bodyText === "string" ? bodyText : "";
  if (Array.isArray(session.messages)) {
    const msgs = session.messages;
    const msgLen = msgs.length;
    const lastMsg = msgLen > 0 ? msgs[msgLen - 1] : null;
    const lastMsgText = lastMsg && typeof lastMsg.text === "string" ? lastMsg.text : "";
    setSessionSearchCache(session, {
      isMessages: true,
      messagesRef: msgs,
      messagesLen: msgLen,
      lastMsgText,
      searchTextRef: normalized,
      title: curTitle,
      titleLower: curTitle.toLowerCase(),
      bodyText: normalized,
      bodyLower: normalized.toLowerCase(),
    });
  } else {
    const clean = normalized ? normalized.replace(/\s+/g, " ").trim() : "";
    setSessionSearchCache(session, {
      isMessages: false,
      messagesRef: null,
      messagesLen: 0,
      lastMsgText: "",
      searchTextRef: normalized,
      title: curTitle,
      titleLower: curTitle.toLowerCase(),
      bodyText: clean,
      bodyLower: clean.toLowerCase(),
    });
  }
}


let chatHistoryLifecycleBound = false;

export let chatHistoryReadyPromise = null;
export const chatHistoryStore = (() => {
  let dbPromise = null;
  let cachedDb = null;
  let fallbackMode = false;
  const memoryMeta = new Map();
  const memoryMessages = new Map();
  const memoryFolders = new Map();
  const dirtySessionIds = new Set();
  let debounceTimer = null;
  let pendingFlushPromise = Promise.resolve();
  let mutationSeq = 0;
  let lastClearSeq = 0;
  const deletedSessionSeq = new Map();
  let inFlightDestructiveOps = 0;
  let lastErrorToastAt = 0;
  let searchBackfillPromise = null;
  let searchBackfillState = { status: "idle", total: 0, indexed: 0, error: null };
  const searchBackfillListeners = new Set();
  let searchBackfillNotifyTimer = null;
  let searchBackfillNotifyRafId = null;

  function cancelScheduledSearchBackfillNotify() {
    if (searchBackfillNotifyTimer !== null) {
      clearTimeout(searchBackfillNotifyTimer);
      searchBackfillNotifyTimer = null;
    }
    if (searchBackfillNotifyRafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(searchBackfillNotifyRafId);
      searchBackfillNotifyRafId = null;
    }
  }

  function subscribeSearchBackfill(fn) {
    if (typeof fn !== "function") return () => {};
    searchBackfillListeners.add(fn);
    return () => {
      searchBackfillListeners.delete(fn);
    };
  }

  function unsubscribeSearchBackfill(fn) {
    if (typeof fn === "function") {
      searchBackfillListeners.delete(fn);
    }
  }

  function notifySearchBackfillListeners() {
    const snapshot = { ...searchBackfillState };
    searchBackfillListeners.forEach((fn) => {
      try {
        fn(snapshot);
      } catch { /* ignore */ }
    });
  }

  function scheduleSearchBackfillProgressNotify() {
    if (searchBackfillNotifyTimer !== null || searchBackfillNotifyRafId !== null) {
      return;
    }
    if (typeof requestAnimationFrame === "function") {
      searchBackfillNotifyRafId = requestAnimationFrame(() => {
        searchBackfillNotifyRafId = null;
        notifySearchBackfillListeners();
      });
    } else {
      searchBackfillNotifyTimer = setTimeout(() => {
        searchBackfillNotifyTimer = null;
        notifySearchBackfillListeners();
      }, CHAT_SEARCH_BACKFILL_NOTIFY_MS);
    }
  }

  function reportStorageError(action, err) {
    const detail = err && err.message ? err.message : String(err || "Unknown storage error");
    console.warn(`[ChatHistoryStore] ${action} failed:`, err);
    const now = Date.now();
    if (typeof showToast === "function" && now - lastErrorToastAt > 2000) {
      lastErrorToastAt = now;
      showToast(`Chat history ${action} failed: ${detail}`, "error");
    }
  }

  function hasLegacyRecoveryKey() {
    try {
      return localStorage.getItem(LEGACY_CHAT_SESSIONS_KEY) !== null;
    } catch {
      return false;
    }
  }

  function readLegacyTombstones() {
    try {
      const raw = localStorage.getItem(LEGACY_TOMBSTONES_KEY);
      if (!raw) return { clearedAll: false, deletedIds: new Set() };
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") {
        return { clearedAll: false, deletedIds: new Set() };
      }
      const deletedIds = new Set(
        Array.isArray(parsed.deletedIds)
          ? parsed.deletedIds.filter((id) => typeof id === "string" && id.length > 0)
          : []
      );
      return {
        clearedAll: parsed.clearedAll === true,
        deletedIds,
      };
    } catch {
      return { clearedAll: false, deletedIds: new Set() };
    }
  }

  function writeLegacyTombstones(tombstones) {
    try {
      localStorage.setItem(
        LEGACY_TOMBSTONES_KEY,
        JSON.stringify({
          clearedAll: Boolean(tombstones.clearedAll),
          deletedIds: tombstones.clearedAll ? [] : Array.from(tombstones.deletedIds),
        })
      );
    } catch (err) {
      reportStorageError("tombstone save", err);
    }
  }

  function recordLegacyDeletedSession(sessionId) {
    if (!sessionId || !hasLegacyRecoveryKey()) return;
    const tombstones = readLegacyTombstones();
    if (tombstones.clearedAll) return;
    tombstones.deletedIds.add(sessionId);
    writeLegacyTombstones(tombstones);
  }

  function recordLegacyClearedAll() {
    if (!hasLegacyRecoveryKey()) return;
    writeLegacyTombstones({ clearedAll: true, deletedIds: new Set() });
  }

  function clearLegacyTombstones() {
    try {
      localStorage.removeItem(LEGACY_TOMBSTONES_KEY);
    } catch { /* ignore */ }
  }

  function cleanupLegacyLocalStorageKeys() {
    try {
      localStorage.removeItem(LEGACY_CHAT_SESSIONS_KEY);
    } catch (err) {
      reportStorageError("legacy cleanup", err);
      return false;
    }
    if (hasLegacyRecoveryKey()) {
      return false;
    }
    clearLegacyTombstones();
    return true;
  }

  function filterLegacySessionsWithTombstones(validSessions, tombstones = readLegacyTombstones()) {
    if (tombstones.clearedAll) return [];
    if (tombstones.deletedIds.size === 0) return validSessions;
    return validSessions.filter((s) => !tombstones.deletedIds.has(s.id));
  }

  function hydrateFallbackActiveSession(tombstones = readLegacyTombstones()) {
    try {
      const rawFallback = localStorage.getItem(FALLBACK_ACTIVE_SESSION_KEY);
      if (!rawFallback) return;
      const parsed = JSON.parse(rawFallback);
      if (!parsed || typeof parsed !== "object" || typeof parsed.id !== "string" || !parsed.id) {
        return;
      }
      if (tombstones && tombstones.deletedIds.has(parsed.id)) {
        return;
      }
      memoryMeta.set(parsed.id, toMetaRecord(parsed));
      memoryMessages.set(parsed.id, Array.isArray(parsed.messages) ? parsed.messages : []);
    } catch { /* ignore */ }
  }

  function isWriteStillValid(sessionId, writeSeq) {
    if (!sessionId) return false;
    if (lastClearSeq > writeSeq) return false;
    const delSeq = deletedSessionSeq.get(sessionId) || 0;
    if (delSeq > writeSeq) return false;
    return chatSessions.some((s) => s && s.id === sessionId);
  }

  function toMetaRecord(session) {
    const hasLoadedMessages = Boolean(session && (session._messagesLoaded || Array.isArray(session.messages)));
    const searchText = hasLoadedMessages
      ? getSessionSearchCache(session).bodyText
      : (typeof session?.searchText === "string"
          ? session.searchText.slice(0, CHAT_SEARCH_DIGEST_MAX_CHARS)
          : "");
    const searchIndexed = hasLoadedMessages ? true : session?.searchIndexed === true;
    const folderId =
      session && typeof session.folderId === "string" && session.folderId.trim()
        ? session.folderId.trim()
        : null;
    const isArchived = Boolean(session && session.archived);
    const archivedAt =
      isArchived && session && typeof session.archivedAt === "string" && session.archivedAt.trim()
        ? session.archivedAt.trim()
        : null;
    const messageCount = Array.isArray(session?.messages)
      ? session.messages.length
      : (typeof session?.messageCount === "number" && Number.isFinite(session.messageCount)
          ? session.messageCount
          : null);
    const tags =
      typeof normalizeChatTags === "function"
        ? normalizeChatTags(session && session.tags)
        : [];
    const meta = {
      id: session.id,
      title: session.title || "New Conversation",
      createdAt: session.createdAt || new Date().toISOString(),
      updatedAt: session.updatedAt || session.createdAt || new Date().toISOString(),
      pinned: Boolean(session.pinned),
      titleEdited: Boolean(session.titleEdited),
      archived: isArchived,
      archivedAt,
      messageCount,
      searchText,
      searchIndexed,
      folderId,
      tags,
    };
    if (session && session.inferenceParams && typeof session.inferenceParams === "object") {
      meta.inferenceParams =
        typeof normalizeChatInferenceParams === "function"
          ? normalizeChatInferenceParams(session.inferenceParams)
          : { ...session.inferenceParams };
    }
    if (session && typeof session.presetId === "string" && session.presetId.trim()) {
      meta.presetId = session.presetId.trim();
    } else {
      meta.presetId = "";
    }
    if (session && session.splitOrigin && typeof session.splitOrigin === "object") {
      meta.splitOrigin = {
        sourceSessionId: String(session.splitOrigin.sourceSessionId || ""),
        sourceTitle: String(session.splitOrigin.sourceTitle || "Conversation"),
        messageCount: Number.isFinite(Number(session.splitOrigin.messageCount))
          ? Math.max(0, Math.floor(Number(session.splitOrigin.messageCount)))
          : 0,
        attachmentCount: Number.isFinite(Number(session.splitOrigin.attachmentCount))
          ? Math.max(0, Math.floor(Number(session.splitOrigin.attachmentCount)))
          : 0,
        historySource: session.splitOrigin.historySource === "synced" ? "synced" : "local",
        dismissed: Boolean(session.splitOrigin.dismissed),
      };
    }
    return meta;
  }

  function toFolderRecord(folder) {
    const nowIso = new Date().toISOString();
    const rawName = folder && typeof folder.name === "string" ? folder.name.trim().slice(0, 80) : "";
    const parentId =
      folder && typeof folder.parentId === "string" && folder.parentId.trim()
        ? folder.parentId.trim()
        : null;
    const rawOrder = folder && Number.isFinite(Number(folder.sortOrder)) ? Number(folder.sortOrder) : 0;
    const rawInf =
      folder && folder.defaultInferenceParams && typeof folder.defaultInferenceParams === "object"
        ? (typeof normalizeChatInferenceParams === "function"
            ? normalizeChatInferenceParams(folder.defaultInferenceParams)
            : { ...folder.defaultInferenceParams })
        : null;
    const rawRag = Array.isArray(folder && folder.defaultRagCollectionIds)
      ? Array.from(
          new Set(
            folder.defaultRagCollectionIds
              .filter((cid) => typeof cid === "string" && cid.trim().length > 0)
              .map((cid) => cid.trim())
          )
        )
      : [];
    return {
      id: folder.id,
      name: rawName || "New Folder",
      parentId,
      isExpanded: folder && typeof folder.isExpanded === "boolean" ? folder.isExpanded : true,
      sortOrder: rawOrder,
      createdAt: (folder && folder.createdAt) || nowIso,
      updatedAt: (folder && folder.updatedAt) || (folder && folder.createdAt) || nowIso,
      defaultInferenceParams: rawInf,
      defaultRagCollectionIds: rawRag,
    };
  }

  function sortFolders(folders) {
    return folders.sort((a, b) => {
      const oa = Number.isFinite(Number(a.sortOrder)) ? Number(a.sortOrder) : 0;
      const ob = Number.isFinite(Number(b.sortOrder)) ? Number(b.sortOrder) : 0;
      if (oa !== ob) return oa - ob;
      const ca = Date.parse(a.createdAt || 0) || 0;
      const cb = Date.parse(b.createdAt || 0) || 0;
      if (ca !== cb) return ca - cb;
      return String(a.name || "").localeCompare(String(b.name || ""));
    });
  }

  function sortSessionMetas(metas) {
    return metas.sort((a, b) => {
      const ta = Date.parse(a.updatedAt || a.createdAt || 0) || 0;
      const tb = Date.parse(b.updatedAt || b.createdAt || 0) || 0;
      return tb - ta;
    });
  }

  function sanitizeMessagesForStorage(messages) {
    if (!Array.isArray(messages)) return [];
    if (typeof stripAttachmentForStorage !== "function") return messages;
    return messages.map((m) => {
      if (!m || !Array.isArray(m.attachments) || m.attachments.length === 0) return m;
      return {
        ...m,
        attachments: m.attachments.map((att) => stripAttachmentForStorage(att)),
      };
    });
  }

  function saveActiveSessionFallback(session) {
    if (!session) return;
    try {
      const payload = {
        ...toMetaRecord(session),
        messages: sanitizeMessagesForStorage(session.messages),
      };
      localStorage.setItem(FALLBACK_ACTIVE_SESSION_KEY, JSON.stringify(payload));
    } catch (err) {
      reportStorageError("fallback save", err);
    }
  }

  function openDb() {
    if (fallbackMode) return Promise.resolve(null);
    if (cachedDb) return Promise.resolve(cachedDb);
    if (dbPromise) return dbPromise;

    if (typeof indexedDB === "undefined" || !indexedDB || typeof indexedDB.open !== "function") {
      fallbackMode = true;
      return Promise.resolve(null);
    }

    dbPromise = new Promise((resolve) => {
      try {
        const req = indexedDB.open(CHAT_DB_NAME, CHAT_DB_VERSION);
        req.onupgradeneeded = (event) => {
          const db = event.target.result;
          if (!db.objectStoreNames.contains(CHAT_STORE_META)) {
            db.createObjectStore(CHAT_STORE_META, { keyPath: "id" });
          }
          if (!db.objectStoreNames.contains(CHAT_STORE_MESSAGES)) {
            db.createObjectStore(CHAT_STORE_MESSAGES, { keyPath: "sessionId" });
          }
          if (!db.objectStoreNames.contains(CHAT_STORE_FOLDERS)) {
            db.createObjectStore(CHAT_STORE_FOLDERS, { keyPath: "id" });
          }
        };
        req.onsuccess = (event) => {
          const db = event.target.result;
          cachedDb = db;
          db.onversionchange = () => {
            try { db.close(); } catch { /* ignore */ }
            cachedDb = null;
            dbPromise = null;
          };
          resolve(db);
        };
        req.onerror = () => {
          fallbackMode = true;
          cachedDb = null;
          dbPromise = null;
          reportStorageError("database open", req.error || new Error("IndexedDB unavailable"));
          resolve(null);
        };
        req.onblocked = () => {
          fallbackMode = true;
          cachedDb = null;
          dbPromise = null;
          reportStorageError("database open", new Error("IndexedDB open blocked"));
          resolve(null);
        };
      } catch (err) {
        fallbackMode = true;
        cachedDb = null;
        dbPromise = null;
        reportStorageError("database open", err);
        resolve(null);
      }
    });

    return dbPromise;
  }

  async function migrateLegacyLocalStorage(db) {
    let raw;
    try {
      raw = localStorage.getItem(LEGACY_CHAT_SESSIONS_KEY);
    } catch {
      return { migrated: false };
    }
    if (!raw) return { migrated: false };

    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (err) {
      reportStorageError("legacy migration parse", err);
      return { migrated: false };
    }

    if (!Array.isArray(parsed)) {
      return { migrated: false };
    }

    const validSessions = parsed.filter(
      (s) => s && typeof s === "object" && typeof s.id === "string" && s.id.length > 0
    );
    const sessionsToMigrate = filterLegacySessionsWithTombstones(validSessions);

    if (!db) {
      // IndexedDB unavailable: hydrate in-memory fallback without deleting legacy localStorage key
      sessionsToMigrate.forEach((s) => {
        memoryMeta.set(s.id, toMetaRecord(s));
        memoryMessages.set(s.id, Array.isArray(s.messages) ? s.messages : []);
      });
      return { migrated: false };
    }

    if (validSessions.length === 0) {
      const legacyCleanedUp = cleanupLegacyLocalStorageKeys();
      return { migrated: true, legacyCleanedUp };
    }

    await new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
        const metaStore = tx.objectStore(CHAT_STORE_META);
        const msgStore = tx.objectStore(CHAT_STORE_MESSAGES);
        for (const s of sessionsToMigrate) {
          metaStore.put(toMetaRecord(s));
          msgStore.put({
            sessionId: s.id,
            messages: sanitizeMessagesForStorage(s.messages),
          });
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Migration transaction failed"));
        tx.onabort = () => reject(tx.error || new Error("Migration transaction aborted"));
      } catch (err) {
        reject(err);
      }
    });

    // Only remove legacy key after migration transaction succeeds, and only clear
    // tombstones if legacy-key removal actually succeeded.
    const legacyCleanedUp = cleanupLegacyLocalStorageKeys();
    return { migrated: true, legacyCleanedUp };
  }

  async function loadAllSessionMeta() {
    const db = await openDb();
    try {
      await migrateLegacyLocalStorage(db);
    } catch (err) {
      reportStorageError("legacy migration", err);
      // Preserve legacy key on failure and hydrate in-memory (respecting tombstones) so user does not lose history
      const tombstones = readLegacyTombstones();
      try {
        const raw = localStorage.getItem(LEGACY_CHAT_SESSIONS_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) {
            const validSessions = parsed.filter(
              (s) => s && typeof s === "object" && typeof s.id === "string" && s.id.length > 0
            );
            const surviving = filterLegacySessionsWithTombstones(validSessions, tombstones);
            surviving.forEach((s) => {
              memoryMeta.set(s.id, toMetaRecord(s));
              memoryMessages.set(s.id, Array.isArray(s.messages) ? s.messages : []);
            });
          }
        }
      } catch { /* ignore */ }
      hydrateFallbackActiveSession(tombstones);
      return sortSessionMetas(Array.from(memoryMeta.values())).map((m) => ({
        ...m,
        messages: memoryMessages.get(m.id) || [],
        _messagesLoaded: true,
      }));
    }

    if (!db) {
      hydrateFallbackActiveSession(readLegacyTombstones());
      return sortSessionMetas(Array.from(memoryMeta.values())).map((m) => ({
        ...m,
        messages: null,
        _messagesLoaded: false,
      }));
    }

    const metas = await new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_META], "readonly");
        const store = tx.objectStore(CHAT_STORE_META);
        const req = store.getAll();
        req.onsuccess = () => resolve(Array.isArray(req.result) ? req.result : []);
        req.onerror = () => reject(req.error || new Error("Failed to read session metadata"));
      } catch (err) {
        reject(err);
      }
    });

    return sortSessionMetas(metas).map((m) => ({
      ...toMetaRecord(m),
      messages: null,
      _messagesLoaded: false,
    }));
  }

  async function loadSessionMessagesById(sessionId) {
    if (!sessionId) return [];
    const db = await openDb();
    if (!db) {
      return Array.isArray(memoryMessages.get(sessionId)) ? memoryMessages.get(sessionId) : [];
    }
    return new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_MESSAGES], "readonly");
        const store = tx.objectStore(CHAT_STORE_MESSAGES);
        const req = store.get(sessionId);
        req.onsuccess = () => {
          const rec = req.result;
          resolve(rec && Array.isArray(rec.messages) ? rec.messages : []);
        };
        req.onerror = () => reject(req.error || new Error("Failed to read session messages"));
      } catch (err) {
        reject(err);
      }
    });
  }

  async function loadSessionMessagesBatch(sessionIds) {
    const results = new Map();
    if (!Array.isArray(sessionIds) || sessionIds.length === 0) return results;
    const uniqueIds = Array.from(new Set(sessionIds.filter((id) => Boolean(id))));
    if (uniqueIds.length === 0) return results;

    const db = await openDb();
    if (!db) {
      for (const id of uniqueIds) {
        const msgs = memoryMessages.get(id);
        results.set(id, Array.isArray(msgs) ? msgs : []);
      }
      return results;
    }

    await new Promise((resolve, reject) => {
      let settled = false;
      const fail = (err) => {
        if (settled) return;
        settled = true;
        reject(err || new Error("Failed to batch-read session messages"));
      };
      try {
        const tx = db.transaction([CHAT_STORE_MESSAGES], "readonly");
        const store = tx.objectStore(CHAT_STORE_MESSAGES);
        for (const id of uniqueIds) {
          const req = store.get(id);
          req.onsuccess = () => {
            const rec = req.result;
            results.set(id, rec && Array.isArray(rec.messages) ? rec.messages : []);
          };
          req.onerror = () => fail(req.error || new Error("Failed to read session messages"));
        }
        tx.oncomplete = () => {
          if (!settled) {
            settled = true;
            resolve();
          }
        };
        tx.onerror = () => fail(tx.error || new Error("Batch session message read transaction failed"));
        tx.onabort = () => fail(tx.error || new Error("Batch session message read transaction aborted"));
      } catch (err) {
        fail(err);
      }
    });
    return results;
  }

  function writeSessionsWithDb(db, sessionsToWrite, writeSeq) {
    if (!sessionsToWrite || sessionsToWrite.length === 0) return Promise.resolve();
    const validToWrite = sessionsToWrite.filter((s) => s && isWriteStillValid(s.id, writeSeq));
    if (validToWrite.length === 0) return Promise.resolve();

    if (!db) {
      for (const s of validToWrite) {
        const meta = toMetaRecord(s);
        s.searchText = meta.searchText;
        s.searchIndexed = meta.searchIndexed;
        memoryMeta.set(s.id, meta);
        if (s._messagesLoaded || Array.isArray(s.messages)) {
          memoryMessages.set(s.id, Array.isArray(s.messages) ? s.messages : []);
        }
        if (s.id === activeSessionId) {
          saveActiveSessionFallback(s);
        }
      }
      return Promise.resolve();
    }

    return new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
        const metaStore = tx.objectStore(CHAT_STORE_META);
        const msgStore = tx.objectStore(CHAT_STORE_MESSAGES);
        for (const s of validToWrite) {
          const meta = toMetaRecord(s);
          s.searchText = meta.searchText;
          s.searchIndexed = meta.searchIndexed;
          metaStore.put(meta);
          if (s._messagesLoaded || Array.isArray(s.messages)) {
            msgStore.put({
              sessionId: s.id,
              messages: sanitizeMessagesForStorage(s.messages),
            });
          }
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Failed to save session"));
        tx.onabort = () => reject(tx.error || new Error("Save transaction aborted"));
      } catch (err) {
        reject(err);
      }
    });
  }

  function markDirty(sessionId, options = {}) {
    const isEphemeralId = (sid) => {
      if (!sid) return false;
      if (typeof isTemporarySession === "function") {
        return isTemporarySession(sid);
      }
      if (Array.isArray(chatSessions)) {
        const found = chatSessions.find((s) => s && s.id === sid);
        return Boolean(found && found.ephemeral);
      }
      return false;
    };
    const targetId = sessionId || activeSessionId;
    if (isEphemeralId(targetId)) {
      return pendingFlushPromise;
    }
    if (activeSessionId && !isEphemeralId(activeSessionId)) {
      try {
        localStorage.setItem(ACTIVE_CHAT_SESSION_KEY, activeSessionId);
      } catch (err) {
        reportStorageError("active session save", err);
      }
    }
    if (targetId) {
      dirtySessionIds.add(targetId);
    }
    if (options.immediate) {
      return flushDirty();
    }
    if (debounceTimer) {
      clearTimeout(debounceTimer);
    }
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      flushDirty();
    }, CHAT_SAVE_DEBOUNCE_MS);
    return pendingFlushPromise;
  }

  function flushDirty() {
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    if (dirtySessionIds.size === 0) {
      return pendingFlushPromise;
    }
    const ids = Array.from(dirtySessionIds);
    dirtySessionIds.clear();

    const sessionsToWrite = [];
    for (const id of ids) {
      const ses = chatSessions.find((s) => s.id === id);
      if (ses && !ses.ephemeral) sessionsToWrite.push(ses);
    }
    if (sessionsToWrite.length === 0) {
      return pendingFlushPromise;
    }

    const writeSeq = ++mutationSeq;

    // Start IDB transaction synchronously if DB is already open and no delete/clear is in-flight
    // (critical for pagehide/beforeunload)
    if (cachedDb && inFlightDestructiveOps === 0) {
      const txPromise = writeSessionsWithDb(cachedDb, sessionsToWrite, writeSeq).catch((err) => {
        reportStorageError("save", err);
      });
      pendingFlushPromise = pendingFlushPromise.catch(() => {}).then(() => txPromise);
      return pendingFlushPromise;
    }

    pendingFlushPromise = pendingFlushPromise
      .catch(() => {})
      .then(() => openDb())
      .then((db) => writeSessionsWithDb(db, sessionsToWrite, writeSeq))
      .catch((err) => {
        reportStorageError("save", err);
      });
    return pendingFlushPromise;
  }

  async function deleteSession(sessionId) {
    if (!sessionId) return;
    const delSeq = ++mutationSeq;
    deletedSessionSeq.set(sessionId, delSeq);
    dirtySessionIds.delete(sessionId);
    memoryMeta.delete(sessionId);
    memoryMessages.delete(sessionId);
    recordLegacyDeletedSession(sessionId);

    const removeFallbackIfMatching = () => {
      try {
        const rawFallback = localStorage.getItem(FALLBACK_ACTIVE_SESSION_KEY);
        if (rawFallback) {
          const parsed = JSON.parse(rawFallback);
          if (parsed && parsed.id === sessionId) {
            localStorage.removeItem(FALLBACK_ACTIVE_SESSION_KEY);
          }
        }
      } catch { /* ignore */ }
    };
    removeFallbackIfMatching();

    inFlightDestructiveOps += 1;
    const prevOp = flushDirty().catch(() => {});
    const deleteOp = prevOp
      .then(async () => {
        memoryMeta.delete(sessionId);
        memoryMessages.delete(sessionId);
        removeFallbackIfMatching();

        const db = await openDb();
        if (!db) return;

        try {
          await new Promise((resolve, reject) => {
            const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
            tx.objectStore(CHAT_STORE_META).delete(sessionId);
            tx.objectStore(CHAT_STORE_MESSAGES).delete(sessionId);
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error || new Error("Failed to delete session"));
            tx.onabort = () => reject(tx.error || new Error("Delete transaction aborted"));
          });
        } catch (err) {
          reportStorageError("delete", err);
        }
      })
      .finally(() => {
        inFlightDestructiveOps = Math.max(0, inFlightDestructiveOps - 1);
      });

    pendingFlushPromise = deleteOp;
    return deleteOp;
  }

  async function deleteSessions(sessionIds) {
    const ids = Array.from(
      new Set(
        (Array.isArray(sessionIds) ? sessionIds : [])
          .filter((id) => typeof id === "string" && id.trim().length > 0)
          .map((id) => id.trim())
      )
    );
    if (ids.length === 0) return;
    const idSet = new Set(ids);
    const delSeq = ++mutationSeq;
    for (const sid of ids) {
      deletedSessionSeq.set(sid, delSeq);
      dirtySessionIds.delete(sid);
      memoryMeta.delete(sid);
      memoryMessages.delete(sid);
      recordLegacyDeletedSession(sid);
    }

    const removeFallbackIfMatching = () => {
      try {
        const rawFallback = localStorage.getItem(FALLBACK_ACTIVE_SESSION_KEY);
        if (rawFallback) {
          const parsed = JSON.parse(rawFallback);
          if (parsed && idSet.has(parsed.id)) {
            localStorage.removeItem(FALLBACK_ACTIVE_SESSION_KEY);
          }
        }
      } catch { /* ignore */ }
    };
    removeFallbackIfMatching();

    inFlightDestructiveOps += 1;
    const prevOp = flushDirty().catch(() => {});
    const deleteOp = prevOp
      .then(async () => {
        for (const sid of ids) {
          memoryMeta.delete(sid);
          memoryMessages.delete(sid);
        }
        removeFallbackIfMatching();

        const db = await openDb();
        if (!db) return;

        try {
          await new Promise((resolve, reject) => {
            const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
            const metaStore = tx.objectStore(CHAT_STORE_META);
            const msgStore = tx.objectStore(CHAT_STORE_MESSAGES);
            for (const sid of ids) {
              metaStore.delete(sid);
              msgStore.delete(sid);
            }
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error || new Error("Failed to delete sessions"));
            tx.onabort = () => reject(tx.error || new Error("Batch delete transaction aborted"));
          });
        } catch (err) {
          reportStorageError("batch delete", err);
        }
      })
      .finally(() => {
        inFlightDestructiveOps = Math.max(0, inFlightDestructiveOps - 1);
      });

    pendingFlushPromise = deleteOp;
    return deleteOp;
  }

  async function saveSessionsBatch(sessions) {
    const list = (Array.isArray(sessions) ? sessions : []).filter(
      (s) => s && typeof s === "object" && typeof s.id === "string" && s.id.trim().length > 0 && !s.ephemeral
    );
    if (list.length === 0) return pendingFlushPromise;

    for (const s of list) {
      dirtySessionIds.delete(s.id);
    }
    const writeSeq = ++mutationSeq;

    if (cachedDb && inFlightDestructiveOps === 0) {
      const txPromise = writeSessionsWithDb(cachedDb, list, writeSeq).catch((err) => {
        reportStorageError("batch save", err);
      });
      pendingFlushPromise = pendingFlushPromise.catch(() => {}).then(() => txPromise);
      return pendingFlushPromise;
    }

    pendingFlushPromise = pendingFlushPromise
      .catch(() => {})
      .then(() => openDb())
      .then((db) => writeSessionsWithDb(db, list, writeSeq))
      .catch((err) => {
        reportStorageError("batch save", err);
      });
    return pendingFlushPromise;
  }

  async function clearAll() {
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    const clearSeq = ++mutationSeq;
    lastClearSeq = clearSeq;
    dirtySessionIds.clear();
    memoryMeta.clear();
    memoryMessages.clear();
    searchBackfillState = { status: "idle", total: 0, indexed: 0, error: null };
    notifySearchBackfillListeners();
    recordLegacyClearedAll();
    try {
      localStorage.removeItem(FALLBACK_ACTIVE_SESSION_KEY);
    } catch { /* ignore */ }

    inFlightDestructiveOps += 1;
    const prevOp = pendingFlushPromise.catch(() => {});
    const clearOp = prevOp
      .then(async () => {
        if (mutationSeq === clearSeq) {
          memoryMeta.clear();
          memoryMessages.clear();
          try {
            localStorage.removeItem(FALLBACK_ACTIVE_SESSION_KEY);
          } catch { /* ignore */ }
        }

        const db = await openDb();
        if (!db) return;

        try {
          await new Promise((resolve, reject) => {
            const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
            tx.objectStore(CHAT_STORE_META).clear();
            tx.objectStore(CHAT_STORE_MESSAGES).clear();
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error || new Error("Failed to clear chat history"));
            tx.onabort = () => reject(tx.error || new Error("Clear transaction aborted"));
          });
        } catch (err) {
          reportStorageError("clear", err);
        }
      })
      .finally(() => {
        inFlightDestructiveOps = Math.max(0, inFlightDestructiveOps - 1);
      });

    pendingFlushPromise = clearOp;
    return clearOp;
  }

  function needsSearchBackfill(sessions = chatSessions) {
    if (!Array.isArray(sessions) || sessions.length === 0) return false;
    return sessions.some(
      (s) => s && s.id && s.searchIndexed !== true && s._messagesLoaded !== true && !Array.isArray(s.messages)
    );
  }

  function getSearchBackfillState() {
    return { ...searchBackfillState };
  }

  async function readMessageDigestsBatch(db, sessionIds) {
    const digests = new Map();
    if (!db) {
      for (const id of sessionIds) {
        const msgs = memoryMessages.get(id);
        digests.set(id, buildSessionSearchText(Array.isArray(msgs) ? msgs : []));
      }
      return digests;
    }

    await new Promise((resolve, reject) => {
      let settled = false;
      const fail = (err) => {
        if (settled) return;
        settled = true;
        reject(err || new Error("Failed to read session messages during search indexing"));
      };
      try {
        const tx = db.transaction([CHAT_STORE_MESSAGES], "readonly");
        const store = tx.objectStore(CHAT_STORE_MESSAGES);
        for (const id of sessionIds) {
          const req = store.get(id);
          req.onsuccess = () => {
            const rec = req.result;
            const digest = buildSessionSearchText(rec && Array.isArray(rec.messages) ? rec.messages : []);
            digests.set(id, digest);
          };
          req.onerror = () => fail(req.error || new Error("Failed to read session messages"));
        }
        tx.oncomplete = () => {
          if (!settled) {
            settled = true;
            resolve();
          }
        };
        tx.onerror = () => fail(tx.error || new Error("Search index read transaction failed"));
        tx.onabort = () => fail(tx.error || new Error("Search index read transaction aborted"));
      } catch (err) {
        fail(err);
      }
    });
    return digests;
  }

  async function writeMetaRecordsBatch(db, metaRecords) {
    if (!metaRecords || metaRecords.length === 0) return;
    if (!db) {
      for (const meta of metaRecords) {
        memoryMeta.set(meta.id, meta);
      }
      return;
    }
    await new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_META], "readwrite");
        const store = tx.objectStore(CHAT_STORE_META);
        for (const meta of metaRecords) {
          store.put(meta);
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Failed to save search index metadata"));
        tx.onabort = () => reject(tx.error || new Error("Search index metadata write aborted"));
      } catch (err) {
        reject(err);
      }
    });
  }

  function ensureSearchIndexBackfill(onUpdate, options = {}) {
    if (typeof onUpdate === "function") {
      searchBackfillListeners.add(onUpdate);
    }
    if (searchBackfillPromise) {
      return searchBackfillPromise;
    }
    if (searchBackfillState.status === "error" && !options.forceRetry) {
      return Promise.resolve(getSearchBackfillState());
    }

    const targets = (Array.isArray(chatSessions) ? chatSessions : []).filter(
      (s) => s && s.id && s.searchIndexed !== true && s._messagesLoaded !== true && !Array.isArray(s.messages)
    );
    if (targets.length === 0) {
      if (searchBackfillState.status === "error") {
        searchBackfillState = { status: "idle", total: 0, indexed: 0, error: null };
        notifySearchBackfillListeners();
      }
      return Promise.resolve(getSearchBackfillState());
    }

    searchBackfillState = {
      status: "running",
      total: targets.length,
      indexed: 0,
      error: null,
    };

    let releaseStart = null;
    const startGate = new Promise((resolve) => {
      releaseStart = resolve;
    });

    const runPromise = (async () => {
      await startGate;
      let lastError = null;
      try {
        const db = await openDb();
        for (let offset = 0; offset < targets.length; offset += CHAT_SEARCH_BACKFILL_BATCH_SIZE) {
          const batchSeq = ++mutationSeq;
          const batchCandidates = targets
            .slice(offset, offset + CHAT_SEARCH_BACKFILL_BATCH_SIZE)
            .filter(
              (s) =>
                s &&
                isWriteStillValid(s.id, batchSeq) &&
                s.searchIndexed !== true &&
                s._messagesLoaded !== true &&
                !Array.isArray(s.messages)
            );
          if (batchCandidates.length === 0) continue;

          const batchIds = batchCandidates.map((s) => s.id);
          let digests;
          try {
            digests = await readMessageDigestsBatch(db, batchIds);
          } catch (err) {
            lastError = err;
            reportStorageError("search indexing", err);
            break;
          }

          const metasToPersist = [];
          for (const s of batchCandidates) {
            if (!isWriteStillValid(s.id, batchSeq)) continue;
            const liveSession = chatSessions.find((cs) => cs && cs.id === s.id);
            if (!liveSession) continue;
            if (liveSession._messagesLoaded || Array.isArray(liveSession.messages)) {
              const digest = buildSessionSearchText(liveSession.messages);
              liveSession.searchText = digest;
              liveSession.searchIndexed = true;
              primeSessionSearchCache(liveSession, digest);
            } else {
              const digest = digests.has(s.id) ? digests.get(s.id) : "";
              liveSession.searchText = digest;
              liveSession.searchIndexed = true;
              primeSessionSearchCache(liveSession, digest);
            }
            metasToPersist.push(toMetaRecord(liveSession));
          }

          if (metasToPersist.length > 0) {
            try {
              await writeMetaRecordsBatch(db, metasToPersist);
            } catch (err) {
              lastError = err;
              reportStorageError("search index save", err);
              break;
            }
          }

          searchBackfillState = {
            ...searchBackfillState,
            indexed: Math.min(targets.length, searchBackfillState.indexed + batchCandidates.length),
          };
          scheduleSearchBackfillProgressNotify();

          if (offset + CHAT_SEARCH_BACKFILL_BATCH_SIZE < targets.length) {
            await new Promise((resolve) => setTimeout(resolve, 0));
          }
        }
      } catch (err) {
        lastError = err;
        reportStorageError("search indexing", err);
      }

      cancelScheduledSearchBackfillNotify();
      if (lastError) {
        searchBackfillState = {
          status: "error",
          total: targets.length,
          indexed: searchBackfillState.indexed,
          error: (lastError && lastError.message) || "Storage error while indexing saved chats",
        };
      } else {
        searchBackfillState = {
          status: "done",
          total: targets.length,
          indexed: targets.length,
          error: null,
        };
      }
      notifySearchBackfillListeners();
      return getSearchBackfillState();
    })().finally(() => {
      cancelScheduledSearchBackfillNotify();
      searchBackfillPromise = null;
    });

    searchBackfillPromise = runPromise;
    notifySearchBackfillListeners();
    releaseStart();
    return runPromise;
  }

  async function importSessions(sessionsToImport) {
    if (!Array.isArray(sessionsToImport) || sessionsToImport.length === 0) {
      return { importedCount: 0 };
    }
    const normalized = sessionsToImport
      .filter((s) => s && typeof s === "object" && typeof s.id === "string" && s.id.trim().length > 0)
      .map((s) => ({
        meta: toMetaRecord(s),
        messages: sanitizeMessagesForStorage(Array.isArray(s.messages) ? s.messages : []),
      }));
    if (normalized.length === 0) {
      return { importedCount: 0 };
    }

    const importSeq = ++mutationSeq;
    for (const entry of normalized) {
      deletedSessionSeq.delete(entry.meta.id);
      dirtySessionIds.delete(entry.meta.id);
    }

    const prevOp = pendingFlushPromise.catch(() => {});
    const importOp = prevOp.then(async () => {
      if (lastClearSeq > importSeq) {
        return { importedCount: 0 };
      }
      const db = await openDb();
      if (!db) {
        for (const entry of normalized) {
          memoryMeta.set(entry.meta.id, entry.meta);
          memoryMessages.set(entry.meta.id, entry.messages);
        }
        return { importedCount: normalized.length };
      }

      await new Promise((resolve, reject) => {
        try {
          const tx = db.transaction([CHAT_STORE_META, CHAT_STORE_MESSAGES], "readwrite");
          const metaStore = tx.objectStore(CHAT_STORE_META);
          const msgStore = tx.objectStore(CHAT_STORE_MESSAGES);
          for (const entry of normalized) {
            metaStore.put(entry.meta);
            msgStore.put({
              sessionId: entry.meta.id,
              messages: entry.messages,
            });
          }
          tx.oncomplete = () => resolve();
          tx.onerror = () => reject(tx.error || new Error("Batch import transaction failed"));
          tx.onabort = () => reject(tx.error || new Error("Batch import transaction aborted"));
        } catch (err) {
          reject(err);
        }
      });
      return { importedCount: normalized.length };
    });

    pendingFlushPromise = importOp.catch(() => {});
    return importOp;
  }

  async function loadAllFolders() {
    const db = await openDb();
    if (!db || !db.objectStoreNames.contains(CHAT_STORE_FOLDERS)) {
      return sortFolders(Array.from(memoryFolders.values()).map(toFolderRecord));
    }
    const rawFolders = await new Promise((resolve, reject) => {
      try {
        const tx = db.transaction([CHAT_STORE_FOLDERS], "readonly");
        const store = tx.objectStore(CHAT_STORE_FOLDERS);
        const req = store.getAll();
        req.onsuccess = () => resolve(Array.isArray(req.result) ? req.result : []);
        req.onerror = () => reject(req.error || new Error("Failed to read folders"));
      } catch (err) {
        reject(err);
      }
    });
    return sortFolders(rawFolders.filter((f) => f && typeof f.id === "string" && f.id).map(toFolderRecord));
  }

  async function saveFolder(folder) {
    if (!folder || typeof folder.id !== "string" || !folder.id) return;
    const rec = toFolderRecord(folder);
    memoryFolders.set(rec.id, rec);
    const db = await openDb();
    if (!db || !db.objectStoreNames.contains(CHAT_STORE_FOLDERS)) return;
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction([CHAT_STORE_FOLDERS], "readwrite");
        tx.objectStore(CHAT_STORE_FOLDERS).put(rec);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Failed to save folder"));
        tx.onabort = () => reject(tx.error || new Error("Folder save transaction aborted"));
      });
    } catch (err) {
      reportStorageError("folder save", err);
    }
  }

  async function saveFolders(foldersToSave) {
    if (!Array.isArray(foldersToSave) || foldersToSave.length === 0) return;
    const recs = foldersToSave
      .filter((f) => f && typeof f.id === "string" && f.id)
      .map(toFolderRecord);
    for (const rec of recs) {
      memoryFolders.set(rec.id, rec);
    }
    const db = await openDb();
    if (!db || !db.objectStoreNames.contains(CHAT_STORE_FOLDERS)) return;
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction([CHAT_STORE_FOLDERS], "readwrite");
        const store = tx.objectStore(CHAT_STORE_FOLDERS);
        for (const rec of recs) {
          store.put(rec);
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Failed to save folders"));
        tx.onabort = () => reject(tx.error || new Error("Folders save transaction aborted"));
      });
    } catch (err) {
      reportStorageError("folder save", err);
    }
  }

  async function deleteFolder(folderId) {
    if (!folderId) return;
    memoryFolders.delete(folderId);
    const db = await openDb();
    if (!db || !db.objectStoreNames.contains(CHAT_STORE_FOLDERS)) return;
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction([CHAT_STORE_FOLDERS], "readwrite");
        tx.objectStore(CHAT_STORE_FOLDERS).delete(folderId);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error("Failed to delete folder"));
        tx.onabort = () => reject(tx.error || new Error("Folder delete transaction aborted"));
      });
    } catch (err) {
      reportStorageError("folder delete", err);
    }
  }

  return {
    openDb,
    loadAllSessionMeta,
    loadSessionMessagesById,
    loadSessionMessagesBatch,
    loadAllFolders,
    saveFolder,
    saveFolders,
    deleteFolder,
    markDirty,
    flushDirty,
    saveSessionsBatch,
    deleteSession,
    deleteSessions,
    clearAll,
    needsSearchBackfill,
    getSearchBackfillState,
    ensureSearchIndexBackfill,
    subscribeSearchBackfill,
    unsubscribeSearchBackfill,
    getSearchBackfillListenerCount: () => searchBackfillListeners.size,
    importSessions,
    isFallbackMode: () => fallbackMode,
    getDirtyCount: () => dirtySessionIds.size,
  };
})();

export function ensureChatHistoryReady(options) {
  if (!chatHistoryReadyPromise) {
    return initChatHistory(options);
  }
  return chatHistoryReadyPromise;
}

export async function ensureSessionMessagesLoaded(session, options = {}) {
  if (!session) return [];
  if (session._messagesLoaded && Array.isArray(session.messages)) {
    return session.messages;
  }
  const skipSearchPrime = Boolean(options && options.skipSearchPrime);
  try {
    const msgs = await chatHistoryStore.loadSessionMessagesById(session.id);
    session.messages = Array.isArray(msgs) ? msgs : [];
    session._messagesLoaded = true;
    if (!skipSearchPrime) {
      const digest = buildSessionSearchText(session.messages);
      session.searchText = digest;
      session.searchIndexed = true;
      primeSessionSearchCache(session, digest);
    }
    return session.messages;
  } catch (err) {
    console.warn("Could not load messages for session:", session.id, err);
    if (typeof showToast === "function") {
      showToast(`Failed to load conversation messages: ${err?.message || "Storage error"}`, "error");
    }
    session.messages = Array.isArray(session.messages) ? session.messages : [];
    session._messagesLoaded = true;
    invalidateSessionSearchCache(session);
    return session.messages;
  }
}

export async function ensureSessionsMessagesLoaded(sessions, options = {}) {
  if (!Array.isArray(sessions) || sessions.length === 0) return [];
  const skipSearchPrime = Boolean(options && options.skipSearchPrime);
  const unloaded = [];
  for (const s of sessions) {
    if (!s || typeof s !== "object") continue;
    if (s._messagesLoaded && Array.isArray(s.messages)) continue;
    if (!s.id) {
      s.messages = Array.isArray(s.messages) ? s.messages : [];
      s._messagesLoaded = true;
      continue;
    }
    unloaded.push(s);
  }
  if (unloaded.length === 0) {
    return sessions;
  }

  try {
    const msgsById = await chatHistoryStore.loadSessionMessagesBatch(unloaded.map((s) => s.id));
    for (const session of unloaded) {
      const loaded = msgsById && typeof msgsById.get === "function" ? msgsById.get(session.id) : null;
      session.messages = Array.isArray(loaded) ? loaded : [];
      session._messagesLoaded = true;
      if (!skipSearchPrime) {
        const digest = buildSessionSearchText(session.messages);
        session.searchText = digest;
        session.searchIndexed = true;
        primeSessionSearchCache(session, digest);
      }
    }
  } catch (err) {
    console.warn("Could not batch-load messages for sessions:", err);
    if (typeof showToast === "function") {
      showToast(`Failed to load conversation messages: ${err?.message || "Storage error"}`, "error");
    }
    for (const session of unloaded) {
      session.messages = Array.isArray(session.messages) ? session.messages : [];
      session._messagesLoaded = true;
      invalidateSessionSearchCache(session);
    }
  }
  return sessions;
}

let chatHistorySearchDebounceTimer = null;
let _sidebarBackfillNotifiedSync = false;

export function cancelPendingChatHistorySearch() {
  if (chatHistorySearchDebounceTimer !== null) {
    clearTimeout(chatHistorySearchDebounceTimer);
    chatHistorySearchDebounceTimer = null;
  }
}

export function handleSidebarSearchBackfillUpdate() {
  _sidebarBackfillNotifiedSync = true;
  if (!(chatHistorySearchQuery || "").trim()) {
    if (typeof chatHistoryStore !== "undefined" && typeof chatHistoryStore.unsubscribeSearchBackfill === "function") {
      chatHistoryStore.unsubscribeSearchBackfill(handleSidebarSearchBackfillUpdate);
    }
    return;
  }
  if (typeof renderChatHistorySidebar === "function") {
    renderChatHistorySidebar({ announceSearch: true });
  }
}

export function setChatHistoryCollapsed(collapsed, options = {}) {
  if (!chatHistorySidebar) return;
  const { persist = false, restoreFocus = true } = options;
  const shouldCollapse = Boolean(collapsed);
  const focusWasInsideSidebar =
    shouldCollapse && chatHistorySidebar.contains(document.activeElement);

  chatHistorySidebar.classList.toggle("collapsed", shouldCollapse);
  chatHistorySidebar.inert = shouldCollapse;
  chatHistorySidebar.setAttribute("aria-hidden", shouldCollapse ? "true" : "false");

  if (btnToggleChatHistory) {
    btnToggleChatHistory.setAttribute("aria-expanded", shouldCollapse ? "false" : "true");
  }

  if (persist) {
    localStorage.setItem("pai_history_collapsed", String(shouldCollapse));
  }

  if (
    focusWasInsideSidebar &&
    restoreFocus &&
    btnToggleChatHistory &&
    typeof btnToggleChatHistory.focus === "function"
  ) {
    btnToggleChatHistory.focus();
  }
}

export function initChatHistory({ deferBackendReconcile = false } = {}) {
  if (chatHistoryReadyPromise) return chatHistoryReadyPromise;

  if (typeof loadChatDrafts === "function") {
    loadChatDrafts();
  }

  if (!chatHistoryLifecycleBound) {
    chatHistoryLifecycleBound = true;
    window.addEventListener("pagehide", () => {
      if (typeof flushChatDrafts === "function") flushChatDrafts();
      chatHistoryStore.flushDirty();
    });
    window.addEventListener("beforeunload", (event) => {
      if (typeof flushChatDrafts === "function") flushChatDrafts();
      chatHistoryStore.flushDirty();
      if (typeof projectEditorState !== "undefined" && projectEditorState && projectEditorState.isDirty) {
        if (event && typeof event.preventDefault === "function") {
          event.preventDefault();
        }
        if (event) {
          event.returnValue = "";
        }
      }
    });
  }

  if (typeof registerUiActionHandlers === "function") registerUiActionHandlers({ setChatHistoryCollapsed });

  const shouldAutoCollapseNarrow = window.innerWidth <= 900;
  const initialCollapsed =
    localStorage.getItem("pai_history_collapsed") === "true" || shouldAutoCollapseNarrow;
  setChatHistoryCollapsed(initialCollapsed, { restoreFocus: false });

  const btnCloseHistoryDrawer = document.getElementById("btn-close-history-drawer");
  btnCloseHistoryDrawer?.addEventListener("click", () => {
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.notifyHistoryManualToggle === "function") {
      RightDrawerCoordinator.notifyHistoryManualToggle();
    }
    setChatHistoryCollapsed(true, { persist: window.innerWidth > 900 });
  });

  // Live search input (debounced with immediate clear-button feedback)
  if (typeof chatHistorySearchInput !== "undefined" && chatHistorySearchInput) {
    chatHistorySearchInput.addEventListener("input", () => {
      chatHistorySearchQuery = chatHistorySearchInput.value || "";
      if (typeof btnClearChatSearch !== "undefined") {
        btnClearChatSearch?.classList.toggle("hidden", !chatHistorySearchQuery);
      }
      if (typeof closeAllChatExportMenus === "function") {
        closeAllChatExportMenus();
      }
      if (!chatHistorySearchQuery.trim()) {
        if (typeof chatHistoryStore !== "undefined" && typeof chatHistoryStore.unsubscribeSearchBackfill === "function") {
          chatHistoryStore.unsubscribeSearchBackfill(handleSidebarSearchBackfillUpdate);
        }
      }
      cancelPendingChatHistorySearch();
      chatHistorySearchDebounceTimer = setTimeout(() => {
        chatHistorySearchDebounceTimer = null;
        _sidebarBackfillNotifiedSync = false;
        if (chatHistorySearchQuery.trim() && chatHistoryStore.needsSearchBackfill(chatSessions)) {
          chatHistoryStore.ensureSearchIndexBackfill(handleSidebarSearchBackfillUpdate);
        }
        if (!_sidebarBackfillNotifiedSync) {
          renderChatHistorySidebar({ announceSearch: true });
        }
      }, CHAT_SEARCH_DEBOUNCE_MS);
    });
    chatHistorySearchInput.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && chatHistorySearchInput.value) {
        e.preventDefault();
        e.stopPropagation();
        if (typeof clearChatHistorySearch === "function") {
          clearChatHistorySearch();
        }
      }
    });
  }
  if (typeof btnClearChatSearch !== "undefined") {
    btnClearChatSearch?.addEventListener("click", () => {
      if (typeof clearChatHistorySearch === "function") {
        clearChatHistorySearch();
      }
      if (typeof chatHistorySearchInput !== "undefined") {
        chatHistorySearchInput?.focus();
      }
    });
  }

  // Guided Chat Import button, file input, and sidebar .json drag-and-drop
  if (typeof callIfLoaded === "function") {
    callIfLoaded("import_modal", "initChatImportUi");
  } else if (typeof globalThis.initChatImportUi === "function") {
    globalThis.initChatImportUi();
  }

  // Chat header tags button
  const headerTagsBtn = typeof btnChatHeaderTags !== "undefined" ? btnChatHeaderTags : document.getElementById("btn-chat-header-tags");
  headerTagsBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!activeSessionId) return;
    if (typeof openChatTagPopover === "function") {
      openChatTagPopover(activeSessionId, headerTagsBtn, null);
    }
  });

  // Bulk export all sessions as JSON
  if (typeof btnExportAllHistory !== "undefined") {
    btnExportAllHistory?.addEventListener("click", () => {
      if (typeof closeAllChatExportMenus === "function") {
        closeAllChatExportMenus();
      }
      if (typeof exportAllChatSessions === "function") {
        exportAllChatSessions();
      }
    });
  }

  // Inline rename from #current-chat-title in chat header
  if (typeof currentChatTitle !== "undefined" && currentChatTitle && typeof currentChatTitle.addEventListener === "function") {
    currentChatTitle.addEventListener("click", () => startHeaderTitleRename());
    currentChatTitle.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " " || e.key === "F2") {
        e.preventDefault();
        startHeaderTitleRename();
      }
    });
  }

  // Header Regenerate Title button
  const btnRegenChatTitleHeader = document.getElementById("btn-regenerate-chat-title");
  if (btnRegenChatTitleHeader && typeof btnRegenChatTitleHeader.addEventListener === "function") {
    btnRegenChatTitleHeader.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typeof requestSessionTitleGeneration === "function" && activeSessionId) {
        requestSessionTitleGeneration(activeSessionId, {
          force: true,
          triggerEl: btnRegenChatTitleHeader,
        });
      }
    });
  }

  // Header single-chat export dropdown
  if (typeof btnExportCurrentChat !== "undefined" && typeof chatHeaderExportMenu !== "undefined" && btnExportCurrentChat && chatHeaderExportMenu) {
    let headerExportMenuController = null;
    const openHeaderExportMenu = ({ focusMode } = {}) => {
      closeAllChatExportMenus();
      chatHeaderExportMenu.classList.remove("hidden");
      btnExportCurrentChat.setAttribute("aria-expanded", "true");
      if (headerExportMenuController) {
        headerExportMenuController.syncRovingTabindex();
        if (focusMode === "last") {
          headerExportMenuController.focusLastItem();
        } else if (focusMode === "first") {
          headerExportMenuController.focusFirstItem();
        }
      } else if (focusMode === "last") {
        const items = chatHeaderExportMenu.querySelectorAll(".chat-export-menu-item");
        items[items.length - 1]?.focus();
      } else if (focusMode === "first") {
        chatHeaderExportMenu.querySelector(".chat-export-menu-item")?.focus();
      }
    };
    const closeHeaderExportMenu = ({ restoreFocus = false } = {}) => {
      chatHeaderExportMenu.classList.add("hidden");
      btnExportCurrentChat.setAttribute("aria-expanded", "false");
      if (restoreFocus && typeof btnExportCurrentChat.focus === "function") {
        btnExportCurrentChat.focus();
      }
    };
    if (window.HugurKeyboardMenu && typeof window.HugurKeyboardMenu.createCompositeMenuController === "function") {
      headerExportMenuController = window.HugurKeyboardMenu.createCompositeMenuController({
        trigger: btnExportCurrentChat,
        menu: chatHeaderExportMenu,
        itemSelector: '.chat-export-menu-item, [role="menuitem"]',
        isOpen: () => !chatHeaderExportMenu.classList.contains("hidden"),
        closeOnTab: true,
        onOpenMenu: ({ focusMode } = {}) => {
          openHeaderExportMenu({ focusMode: focusMode || "first" });
        },
        onCloseMenu: ({ restoreFocus = false } = {}) => {
          closeHeaderExportMenu({ restoreFocus });
        },
        onActivateItem: (itemBtn) => {
          itemBtn.click();
        },
      });
      headerExportMenuController.syncRovingTabindex();
    } else {
      btnExportCurrentChat.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          e.stopPropagation();
          openHeaderExportMenu({ focusMode: e.key === "ArrowUp" ? "last" : "first" });
        } else if (e.key === "Escape" && !chatHeaderExportMenu.classList.contains("hidden")) {
          e.preventDefault();
          e.stopPropagation();
          closeHeaderExportMenu({ restoreFocus: true });
        }
      });
      chatHeaderExportMenu.addEventListener("keydown", (e) => {
        handleExportMenuKeydown(e, chatHeaderExportMenu, btnExportCurrentChat);
      });
    }
    btnExportCurrentChat.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = chatHeaderExportMenu.classList.contains("hidden");
      closeAllChatExportMenus();
      if (willOpen) {
        openHeaderExportMenu();
      }
    });
    chatHeaderExportMenu.addEventListener("click", (e) => {
      const itemBtn = e.target.closest(".chat-export-menu-item");
      if (!itemBtn) return;
      e.stopPropagation();
      const fmt = itemBtn.getAttribute("data-export-format") || "md";
      closeAllChatExportMenus();
      if (typeof callIfLoaded === "function") {
        callIfLoaded("hardware_fit", "closeChatToolsMenu", { restoreFocus: false });
      } else if (typeof globalThis.closeChatToolsMenu === "function") {
        globalThis.closeChatToolsMenu({ restoreFocus: false });
      }
      exportChatSession(activeSessionId, fmt);
    });
  }

  // Auto-collapse overlay drawer when snapping into compact viewport or clicking outside / Escape
  let lastNarrowMode = window.innerWidth <= 900;
  window.addEventListener("resize", () => {
    if (typeof closeAllChatExportMenus === "function") {
      closeAllChatExportMenus();
    }
    const isNarrow = window.innerWidth <= 900;
    if (isNarrow && !lastNarrowMode && chatHistorySidebar) {
      setChatHistoryCollapsed(true);
    }
    lastNarrowMode = isNarrow;
  });

  document.addEventListener("click", (e) => {
    if (typeof activeRowExportMenu !== "undefined" && activeRowExportMenu && !activeRowExportMenu.contains(e.target)) {
      closeAllChatExportMenus();
    } else if (typeof activeFolderMenu !== "undefined" && activeFolderMenu && !activeFolderMenu.contains(e.target)) {
      closeAllChatExportMenus();
    } else if (
      typeof chatHeaderExportMenu !== "undefined" &&
      chatHeaderExportMenu &&
      !chatHeaderExportMenu.classList.contains("hidden") &&
      !chatHeaderExportMenu.contains(e.target) &&
      !(typeof btnExportCurrentChat !== "undefined" && btnExportCurrentChat?.contains(e.target))
    ) {
      closeAllChatExportMenus();
    }
    if (window.innerWidth <= 900 && chatHistorySidebar && !chatHistorySidebar.classList.contains("collapsed")) {
      if (!chatHistorySidebar.contains(e.target) && !btnToggleChatHistory?.contains(e.target)) {
        setChatHistoryCollapsed(true);
      }
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (typeof hasOpenChatExportMenu === "function" && hasOpenChatExportMenu()) {
      e.preventDefault();
      closeAllChatExportMenus();
      return;
    }
    if ((typeof editingSessionId !== "undefined" && editingSessionId) || (typeof editingFolderId !== "undefined" && editingFolderId)) {
      return;
    }
    if (window.innerWidth > 900 || !chatHistorySidebar || chatHistorySidebar.classList.contains("collapsed")) return;
    const hasOpenModal = Boolean(
      document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)')
    );
    if (hasOpenModal) return;
    e.preventDefault();
    setChatHistoryCollapsed(true);
    if (btnToggleChatHistory && document.activeElement !== btnToggleChatHistory && typeof btnToggleChatHistory.focus === "function") {
      btnToggleChatHistory.focus();
    }
  });

  btnNewChat?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
    if (typeof clearChatHistorySearch === "function") {
      clearChatHistorySearch(false);
    }
    const prevTemp = chatSessions.find((s) => s.id === activeSessionId && s.ephemeral);
    if (prevTemp) discardTemporarySession(prevTemp.id);
    createNewChatSession();
    if (window.innerWidth <= 900) {
      setChatHistoryCollapsed(true);
    }
  });

  document.getElementById("btn-new-temp-chat")?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
    if (typeof clearChatHistorySearch === "function") {
      clearChatHistorySearch(false);
    }
    const prevTemp = chatSessions.find((s) => s.id === activeSessionId && s.ephemeral);
    if (prevTemp) discardTemporarySession(prevTemp.id);
    createNewTemporaryChatSession(true);
    if (window.innerWidth <= 900) {
      setChatHistoryCollapsed(true);
    }
  });

  document.getElementById("btn-save-temp-chat")?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    await promoteTemporaryChatSession();
  });

  document.getElementById("btn-restore-archived-chat")?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    if (activeSessionId) {
      await unarchiveChatSession(activeSessionId);
    }
  });

  document.getElementById("btn-split-origin-view-source")?.addEventListener("click", async (e) => {
    await ensureChatHistoryReady();
    const btn = e.currentTarget;
    const sourceId = btn && btn.dataset ? String(btn.dataset.sourceSessionId || "").trim() : "";
    if (sourceId && typeof switchChatSession === "function") {
      await switchChatSession(sourceId);
    }
  });

  document.getElementById("btn-split-origin-dismiss")?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    const activeSes = Array.isArray(chatSessions)
      ? chatSessions.find((s) => s && s.id === activeSessionId)
      : null;
    if (activeSes && activeSes.splitOrigin && typeof activeSes.splitOrigin === "object") {
      activeSes.splitOrigin.dismissed = true;
      if (typeof syncSplitOriginUi === "function") {
        syncSplitOriginUi(activeSes);
      }
      await saveChatSessions(activeSes.id);
    } else {
      document.getElementById("split-origin-banner")?.classList.add("hidden");
    }
  });
  const btnNewFolder = document.getElementById("btn-new-folder");
  btnNewFolder?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    if (typeof createChatFolder === "function") {
      await createChatFolder({ startRename: true });
    }
  });

  if (typeof initFolderSettingsDrawer === "function") {
    initFolderSettingsDrawer();
  }
  if (typeof bindChatHistoryTreeKeyboardNav === "function") {
    bindChatHistoryTreeKeyboardNav();
  }

  if (typeof initArchivedChatsModal === "function") {
    initArchivedChatsModal();
  }
  if (typeof initMemoryManagerModal === "function") {
    initMemoryManagerModal();
  }
  const _selectBtn = typeof document !== "undefined" ? document.getElementById("btn-select-chat-history") : null;
  const _bulkBar = typeof document !== "undefined" ? document.getElementById("chat-bulk-action-bar") : null;
  const _bulkCancelBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-cancel") : null;
  const _bulkSelectAllBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-select-all") : null;
  const _bulkMoveBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-move") : null;
  const _bulkPinBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-pin") : null;
  const _bulkExportBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-export") : null;
  const _bulkDeleteBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-delete") : null;
  const _bulkRetryBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-vault-retry") : null;
  const _bulkDismissBtn = typeof document !== "undefined" ? document.getElementById("btn-bulk-vault-dismiss") : null;

  _selectBtn?.addEventListener("click", () => {
    toggleChatSelectionMode();
  });
  _bulkCancelBtn?.addEventListener("click", () => {
    exitChatSelectionMode({ restoreFocusToSelectBtn: true });
  });
  _bulkSelectAllBtn?.addEventListener("click", () => {
    toggleSelectAllVisibleSessions();
  });
  _bulkMoveBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const ids = Array.from(selectedSessionIds);
    if (ids.length === 0) return;
    openMoveToFolderMenu(ids, _bulkMoveBtn, null);
  });
  _bulkPinBtn?.addEventListener("click", async () => {
    await togglePinSelectedChatSessions();
  });
  _bulkExportBtn?.addEventListener("click", async () => {
    await exportSelectedChatSessions();
  });
  _bulkDeleteBtn?.addEventListener("click", async () => {
    await deleteSelectedChatSessions();
  });
  _bulkRetryBtn?.addEventListener("click", async () => {
    await retryFailedBulkVaultCleanup();
  });
  _bulkDismissBtn?.addEventListener("click", () => {
    clearFailedBulkVaultBanner();
  });
  _bulkBar?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && chatSelectionMode) {
      e.preventDefault();
      e.stopPropagation();
      exitChatSelectionMode({ restoreFocusToSelectBtn: true });
    }
  });

  btnClearAllHistory?.addEventListener("click", async () => {
    await ensureChatHistoryReady();
    const choice = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
      title: "Clear Conversation History",
      badge: "Destructive",
      badgeTone: "danger",
      message: "Permanently delete all saved conversation history, or archive all active chats to keep messages and attachments locally.",
      confirmText: "Clear History",
      confirmResult: "clear",
      secondaryText: "Archive All",
      secondaryResult: "archive",
      cancelText: "Keep",
      cancelResult: false,
      danger: true,
    });
    if (choice === "archive") {
      await archiveAllChatSessions();
    } else if (choice === "clear" || choice === true) {
      await clearAllChatSessions();
    }
  });

  btnToggleChatHistory?.addEventListener("click", () => {
    closeAllChatExportMenus();
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.notifyHistoryManualToggle === "function") {
      RightDrawerCoordinator.notifyHistoryManualToggle();
    }
    if (chatHistorySidebar) {
      setChatHistoryCollapsed(!chatHistorySidebar.classList.contains("collapsed"), { persist: true });
    }
  });

  initBranchesDrawer();
  if (typeof callIfLoaded === "function") {
    callIfLoaded("documents_drawer", "initDocumentsDrawer");
  } else if (typeof globalThis.initDocumentsDrawer === "function") {
    globalThis.initDocumentsDrawer();
  }
  if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.init === "function") {
    window.HugurArtifactPreviewHost.init();
  }

  chatHistoryReadyPromise = (async () => {
    try {
      const [loadedSessions, loadedFolders] = await Promise.all([
        chatHistoryStore.loadAllSessionMeta(),
        typeof chatHistoryStore.loadAllFolders === "function"
          ? chatHistoryStore.loadAllFolders().catch(() => [])
          : Promise.resolve([]),
      ]);
      chatSessions = loadedSessions;
      chatFolders = Array.isArray(loadedFolders) ? loadedFolders : [];
      if (typeof invalidateSavedChatTagsCache === "function") {
        invalidateSavedChatTagsCache();
      }
    } catch (e) {
      console.warn("Could not read stored chat sessions:", e);
      if (typeof showToast === "function") {
        showToast("Could not load saved chat history", "error");
      }
      chatSessions = [];
      chatFolders = [];
      if (typeof invalidateSavedChatTagsCache === "function") {
        invalidateSavedChatTagsCache();
      }
    }

    const savedActiveId = localStorage.getItem(ACTIVE_CHAT_SESSION_KEY);
    const launchInTempMode = (
      (typeof isTemporaryChatUrlParamEnabled === "function" && isTemporaryChatUrlParamEnabled()) ||
      (typeof isTemporaryChatDefaultEnabled === "function" && isTemporaryChatDefaultEnabled())
    );
    if (launchInTempMode && typeof createNewTemporaryChatSession === "function") {
      createNewTemporaryChatSession(false);
    } else if (!chatSessions || chatSessions.length === 0) {
      createNewChatSession(false, { ephemeral: false });
    } else {
      const activePool = chatSessions.filter((s) => s && !s.ephemeral && !s.archived);
      const savedMatch = chatSessions.find((s) => s && s.id === savedActiveId && !s.archived);
      const targetSession = savedMatch || activePool[0] || null;
      if (!targetSession) {
        createNewChatSession(false, { ephemeral: false });
      } else {
        __set_activeSessionId(targetSession.id);
        try {
          localStorage.setItem(ACTIVE_CHAT_SESSION_KEY, activeSessionId);
        } catch { /* ignore */ }
        renderChatHistorySidebar();
        await ensureSessionMessagesLoaded(targetSession);
        if (activeSessionId === targetSession.id) {
          loadSessionMessages(targetSession);
          if (typeof restoreChatDraftForSession === "function") {
            restoreChatDraftForSession(activeSessionId);
          }
        }
      }
    }

    renderChatHistorySidebar();
  })();

  if (!deferBackendReconcile) {
    chatHistoryReadyPromise.then(() => {
      if (typeof reconcileBackendChatJobs === "function") {
        reconcileBackendChatJobs();
      }
    });
  }

  return chatHistoryReadyPromise;
}

// Cross-module state setters
export function __set_chatFolders(next) {
  chatFolders = next;
  return chatFolders;
}
export function __set_chatHistoryReadyPromise(next) {
  chatHistoryReadyPromise = next;
  return chatHistoryReadyPromise;
}
export function __set_chatHistorySearchQuery(next) {
  chatHistorySearchQuery = next;
  return chatHistorySearchQuery;
}
export function __set_chatSessions(next) {
  chatSessions = next;
  return chatSessions;
}
