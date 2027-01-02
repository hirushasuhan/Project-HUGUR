import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { performance } from "node:perf_hooks";
import { MODULES_DIR, readAllUiModulesSource } from "./_ui_module_loader.mjs";

const ALL_MODULES_SOURCE = readAllUiModulesSource();

function extractFunctionSource(source, signaturePrefix) {
  const start = source.indexOf(signaturePrefix);
  assert.notEqual(start, -1, `Could not locate '${signaturePrefix}' in desktop/ui/modules/`);
  const braceStart = source.indexOf("{", start);
  assert.notEqual(braceStart, -1, `Could not locate opening brace for '${signaturePrefix}'`);

  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  let escaped = false;

  for (let i = braceStart; i < source.length; i++) {
    const ch = source[i];
    const next = source[i + 1];

    if (inLineComment) {
      if (ch === "\n") inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        i++;
      }
      continue;
    }
    if (inSingle) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }

    if (ch === "/" && next === "/") {
      inLineComment = true;
      i++;
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      i++;
      continue;
    }
    if (ch === "'") {
      inSingle = true;
      continue;
    }
    if (ch === '"') {
      inDouble = true;
      continue;
    }
    if (ch === "`") {
      inTemplate = true;
      continue;
    }
    if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  throw new Error(`Unterminated function body for '${signaturePrefix}'`);
}

function extractBlock(source, startMarker, endMarker) {
  const startIdx = source.indexOf(startMarker);
  assert.notEqual(startIdx, -1, `Missing startMarker: ${startMarker}`);
  const endIdx = source.indexOf(endMarker, startIdx);
  assert.notEqual(endIdx, -1, `Missing endMarker: ${endMarker}`);
  return source.slice(startIdx, endIdx);
}

const HISTORY_DB_SOURCE = fs
  .readFileSync(path.join(MODULES_DIR, "chat", "history_db.js"), "utf8")
  .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "");

const HISTORY_STORAGE_BLOCK = extractBlock(
  HISTORY_DB_SOURCE,
  "// Chat History & Saved Conversation Sessions Engine (IndexedDB: hugur_chat_db)",
  "let chatHistorySearchDebounceTimer = null;"
);

const EXPORT_FUNCTIONS_BLOCK = [
  "const CHAT_TAG_MAX_LEN = 32;",
  "const CHAT_TAGS_MAX_PER_SESSION = 10;",
  extractFunctionSource(ALL_MODULES_SOURCE, "function normalizeChatTag("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function normalizeChatTags("),
  extractBlock(
    ALL_MODULES_SOURCE,
    "function sanitizeExportFilename(",
    "\nfunction stripBase64ImagesFromMarkdown("
  ),
  extractFunctionSource(ALL_MODULES_SOURCE, "function collectReferencedFoldersForExport("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function collectDescendantFolderIds("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function stripInternalSessionExportFields("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function formatAllSessionsAsJson("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function formatFolderAsJson("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function getArchivedChatSessions("),
  extractFunctionSource(ALL_MODULES_SOURCE, "async function exportSelectedChatSessions("),
  extractFunctionSource(ALL_MODULES_SOURCE, "async function exportAllChatSessions("),
  extractFunctionSource(ALL_MODULES_SOURCE, "async function exportArchivedChatSessions("),
  extractFunctionSource(ALL_MODULES_SOURCE, "async function exportChatFolder("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function isUnsafeImportSessionId("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function sanitizeImportSessionId("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function normalizeImportIsoTimestamp("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function extractImportTags("),
  extractFunctionSource(ALL_MODULES_SOURCE, "function detectAndParseChatImportData("),
].join("\n\n");

function createMockIndexedDB({ failOnMessageRead = false } = {}) {
  const databases = new Map();
  const stats = {
    msgReadonlyTxCount: 0,
    msgGetCount: 0,
    txLog: [],
  };

  function makeDb(name) {
    if (!databases.has(name)) {
      databases.set(name, {
        name,
        version: 0,
        stores: new Map(),
      });
    }
    const dbState = databases.get(name);
    return {
      name,
      get version() {
        return dbState.version;
      },
      objectStoreNames: {
        contains(storeName) {
          return dbState.stores.has(storeName);
        },
      },
      createObjectStore(storeName, opts = {}) {
        const store = {
          name: storeName,
          keyPath: opts.keyPath || null,
          records: new Map(),
        };
        dbState.stores.set(storeName, store);
        return store;
      },
      transaction(storeNames, mode = "readonly") {
        const names = Array.isArray(storeNames) ? storeNames : [storeNames];
        stats.txLog.push({ storeNames: names.slice(), mode });
        if (mode === "readonly" && names.includes("session_messages")) {
          stats.msgReadonlyTxCount++;
        }

        const tx = {
          mode,
          error: null,
          oncomplete: null,
          onerror: null,
          onabort: null,
          _pending: 0,
          _failed: false,
          _scheduledComplete: false,
          _scheduleCheck() {
            if (tx._scheduledComplete) return;
            tx._scheduledComplete = true;
            queueMicrotask(() => {
              tx._scheduledComplete = false;
              if (tx._failed) return;
              if (tx._pending === 0 && typeof tx.oncomplete === "function") {
                tx.oncomplete({ target: tx });
              }
            });
          },
          objectStore(storeName) {
            const store = dbState.stores.get(storeName);
            if (!store) throw new Error(`Object store not found: ${storeName}`);
            return {
              get(key) {
                const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                if (storeName === "session_messages") stats.msgGetCount++;
                tx._pending++;
                queueMicrotask(() => {
                  tx._pending--;
                  if (tx._failed) return;
                  if (failOnMessageRead && storeName === "session_messages") {
                    tx._failed = true;
                    const err = new Error("Simulated IndexedDB read failure");
                    req.error = err;
                    tx.error = err;
                    if (typeof req.onerror === "function") req.onerror({ target: req });
                    if (typeof tx.onerror === "function") tx.onerror({ target: tx });
                    return;
                  }
                  const raw = store.records.get(key);
                  req.result = raw !== undefined ? structuredClone(raw) : undefined;
                  if (typeof req.onsuccess === "function") req.onsuccess({ target: req });
                  tx._scheduleCheck();
                });
                return req;
              },
              getAll() {
                const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                tx._pending++;
                queueMicrotask(() => {
                  tx._pending--;
                  req.result = Array.from(store.records.values()).map((v) => structuredClone(v));
                  if (typeof req.onsuccess === "function") req.onsuccess({ target: req });
                  tx._scheduleCheck();
                });
                return req;
              },
              put(val) {
                const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                tx._pending++;
                queueMicrotask(() => {
                  tx._pending--;
                  const key = store.keyPath ? val[store.keyPath] : undefined;
                  store.records.set(key, structuredClone(val));
                  req.result = key;
                  if (typeof req.onsuccess === "function") req.onsuccess({ target: req });
                  tx._scheduleCheck();
                });
                return req;
              },
              delete(key) {
                const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                tx._pending++;
                queueMicrotask(() => {
                  tx._pending--;
                  store.records.delete(key);
                  if (typeof req.onsuccess === "function") req.onsuccess({ target: req });
                  tx._scheduleCheck();
                });
                return req;
              },
              clear() {
                const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                tx._pending++;
                queueMicrotask(() => {
                  tx._pending--;
                  store.records.clear();
                  if (typeof req.onsuccess === "function") req.onsuccess({ target: req });
                  tx._scheduleCheck();
                });
                return req;
              },
            };
          },
        };
        return tx;
      },
    };
  }

  return {
    stats,
    open(name, version = 1) {
      const req = { result: null, error: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = makeDb(name);
        const dbState = databases.get(name);
        const needsUpgrade = dbState.version < version;
        if (needsUpgrade) {
          dbState.version = version;
          req.result = db;
          if (typeof req.onupgradeneeded === "function") {
            req.onupgradeneeded({ target: req });
          }
        }
        req.result = db;
        if (typeof req.onsuccess === "function") {
          req.onsuccess({ target: req });
        }
      });
      return req;
    },
    seedMessages(sessionId, messages) {
      const dbState = databases.get("hugur_chat_db");
      if (!dbState) {
        makeDb("hugur_chat_db");
      }
      const state = databases.get("hugur_chat_db");
      if (!state.stores.has("session_messages")) {
        state.stores.set("session_messages", {
          name: "session_messages",
          keyPath: "sessionId",
          records: new Map(),
        });
      }
      if (!state.stores.has("session_meta")) {
        state.stores.set("session_meta", {
          name: "session_meta",
          keyPath: "id",
          records: new Map(),
        });
      }
      if (!state.stores.has("folders")) {
        state.stores.set("folders", {
          name: "folders",
          keyPath: "id",
          records: new Map(),
        });
      }
      state.version = 2;
      state.stores.get("session_messages").records.set(sessionId, {
        sessionId,
        messages: structuredClone(messages),
      });
    },
  };
}

function makeMessages(sessionIdx, count = 5) {
  const msgs = [];
  for (let i = 0; i < count; i++) {
    msgs.push({
      role: i % 2 === 0 ? "user" : "assistant",
      text: `Session ${sessionIdx} message ${i}: ` + "conversation payload text ".repeat(24),
      timestamp: "10:00",
    });
  }
  return msgs;
}

function makeUnloadedSessions(count, { folderId = null, archived = false, messagesPerSession = 5 } = {}) {
  const sessions = [];
  const messagesById = new Map();
  for (let i = 0; i < count; i++) {
    const id = `sess_${i}`;
    const msgs = makeMessages(i, messagesPerSession);
    messagesById.set(id, msgs);
    sessions.push({
      id,
      title: `Conversation ${i}`,
      createdAt: "2026-01-01T00:00:00.000Z",
      updatedAt: "2026-01-02T00:00:00.000Z",
      pinned: false,
      titleEdited: false,
      archived,
      archivedAt: archived ? "2026-01-02T00:00:00.000Z" : null,
      folderId,
      tags: ["work"],
      searchText: "",
      searchIndexed: false,
      messages: null,
      _messagesLoaded: false,
    });
  }
  return { sessions, messagesById };
}

function buildTestEnv({ indexedDB = createMockIndexedDB(), sessions = [], folders = [], selectedIds = [] } = {}) {
  const downloads = [];
  const toasts = [];
  const warnings = [];
  const announcements = [];
  const spyCounts = {
    buildSessionSearchText: 0,
    primeSessionSearchCache: 0,
  };

  const localStorageMap = new Map();
  const sandbox = {
    console: {
      log: () => {},
      warn: (...args) => warnings.push(args),
      error: (...args) => warnings.push(args),
    },
    setTimeout,
    clearTimeout,
    queueMicrotask,
    structuredClone,
    performance,
    Date,
    Math,
    Map,
    Set,
    Array,
    Object,
    JSON,
    Promise,
    Error,
    Number,
    String,
    Boolean,
    RegExp,
    indexedDB,
    localStorage: {
      getItem: (k) => (localStorageMap.has(k) ? localStorageMap.get(k) : null),
      setItem: (k, v) => localStorageMap.set(k, String(v)),
      removeItem: (k) => localStorageMap.delete(k),
    },
    chatSessions: sessions,
    chatFolders: folders,
    selectedSessionIds: new Set(selectedIds),
    activeSessionId: null,
    stripAttachmentForStorage: (a) => a,
    normalizeChatInferenceParams: (p) => p,
    showToast: (msg, type) => toasts.push({ msg, type }),
    announceChatHistorySearchStatus: (msg) => announcements.push(msg),
    triggerBlobDownload: (content, filename, mimeType) => {
      downloads.push({ content, filename, mimeType });
    },
    initChatHistory: async () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(
    `${HISTORY_STORAGE_BLOCK}\n\n${EXPORT_FUNCTIONS_BLOCK}\n\n` +
      `const __origBuildSessionSearchText = buildSessionSearchText;\n` +
      `buildSessionSearchText = function(...args) {\n` +
      `  __spyCounts.buildSessionSearchText++;\n` +
      `  return __origBuildSessionSearchText.apply(this, args);\n` +
      `};\n` +
      `const __origPrimeSessionSearchCache = primeSessionSearchCache;\n` +
      `primeSessionSearchCache = function(...args) {\n` +
      `  __spyCounts.primeSessionSearchCache++;\n` +
      `  return __origPrimeSessionSearchCache.apply(this, args);\n` +
      `};\n` +
      `globalThis.__exports = {\n` +
      `  chatHistoryStore,\n` +
      `  buildSessionSearchText,\n` +
      `  invalidateSessionSearchCache,\n` +
      `  getSessionSearchCache,\n` +
      `  primeSessionSearchCache,\n` +
      `  ensureSessionMessagesLoaded,\n` +
      `  ensureSessionsMessagesLoaded,\n` +
      `  formatAllSessionsAsJson,\n` +
      `  formatFolderAsJson,\n` +
      `  exportSelectedChatSessions,\n` +
      `  exportAllChatSessions,\n` +
      `  exportArchivedChatSessions,\n` +
      `  exportChatFolder,\n` +
      `  detectAndParseChatImportData,\n` +
      `};\n`,
    Object.assign(sandbox, { __spyCounts: spyCounts })
  );

  return {
    api: sandbox.__exports,
    downloads,
    toasts,
    warnings,
    announcements,
    spyCounts,
    indexedDB,
    sandbox,
  };
}

describe("Bulk chat export IndexedDB batching and search cache isolation", () => {
  it("exports 50 and 500 unloaded sessions in exactly 1 readonly IndexedDB transaction with 0 search-digest calls", async () => {
    for (const count of [50, 500]) {
      const idb = createMockIndexedDB();
      const { sessions, messagesById } = makeUnloadedSessions(count, { messagesPerSession: 3 });
      for (const [id, msgs] of messagesById.entries()) {
        idb.seedMessages(id, msgs);
      }

      const env = buildTestEnv({ indexedDB: idb, sessions });
      await env.api.exportAllChatSessions();

      assert.equal(
        idb.stats.msgReadonlyTxCount,
        1,
        `exportAllChatSessions(${count}) must open exactly 1 readonly transaction on session_messages`
      );
      assert.equal(idb.stats.msgGetCount, count);
      assert.equal(env.spyCounts.buildSessionSearchText, 0);
      assert.equal(env.spyCounts.primeSessionSearchCache, 0);
      assert.equal(env.downloads.length, 1);

      const parsed = JSON.parse(env.downloads[0].content);
      assert.equal(parsed.version, 2);
      assert.equal(parsed.sessionCount, count);
      assert.equal(parsed.sessions.length, count);
      assert.equal(parsed.sessions[0].messages.length, 3);
      assert.equal(parsed.sessions[count - 1].messages.length, 3);

      // Re-import compatibility check
      const importResult = env.api.detectAndParseChatImportData(parsed, new Set());
      assert.equal(importResult.items.length, count);
    }
  });

  it("uses 1 readonly transaction and 0 search-digest calls across exportSelectedChatSessions, exportArchivedChatSessions, and exportChatFolder", async () => {
    // 1. exportSelectedChatSessions
    {
      const idb = createMockIndexedDB();
      const { sessions, messagesById } = makeUnloadedSessions(60, { messagesPerSession: 2 });
      for (const [id, msgs] of messagesById.entries()) idb.seedMessages(id, msgs);
      const selectedIds = sessions.slice(0, 40).map((s) => s.id);
      const env = buildTestEnv({ indexedDB: idb, sessions, selectedIds });

      await env.api.exportSelectedChatSessions();

      assert.equal(idb.stats.msgReadonlyTxCount, 1);
      assert.equal(idb.stats.msgGetCount, 40);
      assert.equal(env.spyCounts.buildSessionSearchText, 0);
      assert.equal(env.spyCounts.primeSessionSearchCache, 0);
      const parsed = JSON.parse(env.downloads[0].content);
      assert.equal(parsed.sessionCount, 40);
      assert.equal(env.api.detectAndParseChatImportData(parsed, new Set()).items.length, 40);
    }

    // 2. exportArchivedChatSessions
    {
      const idb = createMockIndexedDB();
      const { sessions, messagesById } = makeUnloadedSessions(50, { archived: true, messagesPerSession: 2 });
      for (const [id, msgs] of messagesById.entries()) idb.seedMessages(id, msgs);
      const env = buildTestEnv({ indexedDB: idb, sessions });

      await env.api.exportArchivedChatSessions();

      assert.equal(idb.stats.msgReadonlyTxCount, 1);
      assert.equal(idb.stats.msgGetCount, 50);
      assert.equal(env.spyCounts.buildSessionSearchText, 0);
      assert.equal(env.spyCounts.primeSessionSearchCache, 0);
      const parsed = JSON.parse(env.downloads[0].content);
      assert.equal(parsed.sessionCount, 50);
      assert.equal(env.api.detectAndParseChatImportData(parsed, new Set()).items.length, 50);
    }

    // 3. exportChatFolder (with nested subfolder)
    {
      const idb = createMockIndexedDB();
      const folders = [
        { id: "folder_root", name: "Projects", parentId: null },
        { id: "folder_child", name: "Subproject", parentId: "folder_root" },
      ];
      const rootSet = makeUnloadedSessions(25, { folderId: "folder_root", messagesPerSession: 2 });
      const childSet = makeUnloadedSessions(25, { folderId: "folder_child", messagesPerSession: 2 });
      for (const s of childSet.sessions) {
        s.id = `child_${s.id}`;
      }
      const allSessions = [...rootSet.sessions, ...childSet.sessions];
      for (const [id, msgs] of rootSet.messagesById.entries()) idb.seedMessages(id, msgs);
      for (const [id, msgs] of childSet.messagesById.entries()) idb.seedMessages(`child_${id}`, msgs);

      const env = buildTestEnv({ indexedDB: idb, sessions: allSessions, folders });
      await env.api.exportChatFolder("folder_root");

      assert.equal(idb.stats.msgReadonlyTxCount, 1);
      assert.equal(idb.stats.msgGetCount, 50);
      assert.equal(env.spyCounts.buildSessionSearchText, 0);
      assert.equal(env.spyCounts.primeSessionSearchCache, 0);
      const parsed = JSON.parse(env.downloads[0].content);
      assert.equal(parsed.version, 2);
      assert.equal(parsed.exportedFolderId, "folder_root");
      assert.equal(parsed.exportedFolderName, "Projects");
      assert.equal(parsed.folderCount, 2);
      assert.equal(parsed.sessionCount, 50);
      assert.equal(env.api.detectAndParseChatImportData(parsed, new Set()).items.length, 50);
    }
  });

  it("defines _searchCache as non-enumerable and strips _searchCache and _messagesLoaded from exported JSON", () => {
    const env = buildTestEnv();
    const session = {
      id: "sess_primed",
      title: "Primed Session",
      folderId: "f1",
      tags: ["alpha"],
      messages: makeMessages(1, 5),
      _messagesLoaded: true,
    };

    env.api.primeSessionSearchCache(session, "primed body text");
    const descPrimed = Object.getOwnPropertyDescriptor(session, "_searchCache");
    assert.equal(descPrimed.enumerable, false);
    assert.equal(descPrimed.writable, true);
    assert.equal(descPrimed.configurable, true);
    assert.equal(Object.keys(session).includes("_searchCache"), false);

    env.api.getSessionSearchCache(session);
    const descGot = Object.getOwnPropertyDescriptor(session, "_searchCache");
    assert.equal(descGot.enumerable, false);
    assert.equal(descGot.writable, true);
    assert.equal(descGot.configurable, true);

    env.api.invalidateSessionSearchCache(session);
    const descInvalidated = Object.getOwnPropertyDescriptor(session, "_searchCache");
    assert.equal(descInvalidated.enumerable, false);
    assert.equal(descInvalidated.value, null);

    // Defense in depth: even if an object arrives with enumerable _searchCache and _messagesLoaded
    const pollutedSession = {
      ...session,
      _searchCache: { bodyText: "huge duplicate text", bodyLower: "huge duplicate text" },
      _messagesLoaded: true,
    };
    const folders = [{ id: "f1", name: "Folder 1", parentId: null }];

    const allJson = env.api.formatAllSessionsAsJson([pollutedSession], folders);
    const folderJson = env.api.formatFolderAsJson(folders[0], folders, [pollutedSession]);

    assert.equal(allJson.includes('"_searchCache"'), false);
    assert.equal(allJson.includes('"_messagesLoaded"'), false);
    assert.equal(folderJson.includes('"_searchCache"'), false);
    assert.equal(folderJson.includes('"_messagesLoaded"'), false);
  });

  it("preserves lazy sidebar search after bulk export and default single-session search priming", async () => {
    const idb = createMockIndexedDB();
    const { sessions, messagesById } = makeUnloadedSessions(2, { messagesPerSession: 2 });
    messagesById.get("sess_0")[0].text = "Unique quantum token for post-export search";
    messagesById.get("sess_1")[0].text = "Single session default priming check";
    for (const [id, msgs] of messagesById.entries()) idb.seedMessages(id, msgs);

    const env = buildTestEnv({ indexedDB: idb, sessions });

    // Bulk export skips search priming
    await env.api.ensureSessionsMessagesLoaded([sessions[0]], { skipSearchPrime: true });
    assert.equal(env.spyCounts.buildSessionSearchText, 0);
    assert.equal(env.spyCounts.primeSessionSearchCache, 0);
    assert.equal(sessions[0]._messagesLoaded, true);
    assert.equal(sessions[0].messages.length, 2);

    // Sidebar search lazily computes and caches search text afterward
    const cache = env.api.getSessionSearchCache(sessions[0]);
    assert.equal(cache.isMessages, true);
    assert.equal(cache.bodyLower.includes("unique quantum token"), true);
    assert.equal(Object.getOwnPropertyDescriptor(sessions[0], "_searchCache").enumerable, false);

    // Default single-session loader still primes search cache when skipSearchPrime is omitted
    await env.api.ensureSessionMessagesLoaded(sessions[1]);
    assert.equal(env.spyCounts.buildSessionSearchText, 2); // 1 from lazy search above + 1 from single-session load
    assert.equal(env.spyCounts.primeSessionSearchCache, 1);
    assert.equal(sessions[1].searchIndexed, true);
    assert.equal(sessions[1].searchText.includes("Single session default priming check"), true);
    assert.equal(Object.getOwnPropertyDescriptor(sessions[1], "_searchCache").enumerable, false);
  });

  it("handles failed IndexedDB batch reads gracefully with one error toast and fallback empty arrays", async () => {
    const idb = createMockIndexedDB({ failOnMessageRead: true });
    const { sessions, messagesById } = makeUnloadedSessions(10, { messagesPerSession: 2 });
    for (const [id, msgs] of messagesById.entries()) idb.seedMessages(id, msgs);

    const env = buildTestEnv({ indexedDB: idb, sessions });
    await env.api.exportAllChatSessions();

    assert.equal(env.warnings.length >= 1, true, "Must log a warning on failed batch read");
    const errorToasts = env.toasts.filter((t) => t.type === "error");
    assert.equal(errorToasts.length, 1, "Must display exactly one error toast for failed batch read");
    assert.equal(env.downloads.length, 1, "Export must complete without crashing");
    for (const s of sessions) {
      assert.equal(Array.isArray(s.messages), true);
      assert.equal(s.messages.length, 0);
      assert.equal(s._messagesLoaded, true);
    }
  });

  it("falls back to memoryMessages in loadSessionMessagesBatch when IndexedDB is unavailable", async () => {
    const sampleSession = {
      id: "mem_1",
      title: "Memory Session",
      createdAt: "2026-01-01T00:00:00.000Z",
      updatedAt: "2026-01-01T00:00:00.000Z",
      messages: [{ role: "user", text: "Hello from memory fallback" }],
      _messagesLoaded: true,
    };
    const env = buildTestEnv({ indexedDB: null, sessions: [sampleSession] });
    await env.api.chatHistoryStore.saveSessionsBatch([sampleSession]);
    const batch = await env.api.chatHistoryStore.loadSessionMessagesBatch(["mem_1", "mem_missing", "mem_1"]);
    assert.equal(batch instanceof Map, true);
    assert.equal(batch.get("mem_1").length, 1);
    assert.equal(batch.get("mem_1")[0].text, "Hello from memory fallback");
    assert.equal(Array.isArray(batch.get("mem_missing")), true);
    assert.equal(batch.get("mem_missing").length, 0);
  });

  it("regression guard: bulk export flows must not revert to per-session Promise.all or enumerable _searchCache", () => {
    const historyDbSrc = fs.readFileSync(path.join(MODULES_DIR, "chat", "history_db.js"), "utf8");
    const bulkSelectSrc = fs.readFileSync(path.join(MODULES_DIR, "chat", "bulk_select.js"), "utf8");
    const archivingSrc = fs.readFileSync(path.join(MODULES_DIR, "chat", "archiving.js"), "utf8");
    const importModalSrc = fs.readFileSync(path.join(MODULES_DIR, "chat", "import_modal.js"), "utf8");

    assert.equal(
      /session\._searchCache\s*=/.test(historyDbSrc),
      false,
      "history_db.js must use Object.defineProperty (non-enumerable) instead of direct session._searchCache assignment"
    );

    const perSessionFanoutRe = /Promise\.all\([^)]*ensureSessionMessagesLoaded/;
    assert.equal(perSessionFanoutRe.test(bulkSelectSrc), false, "bulk_select.js must not fan out Promise.all over ensureSessionMessagesLoaded");
    assert.equal(perSessionFanoutRe.test(archivingSrc), false, "archiving.js must not fan out Promise.all over ensureSessionMessagesLoaded");
    assert.equal(perSessionFanoutRe.test(importModalSrc), false, "import_modal.js must not fan out Promise.all over ensureSessionMessagesLoaded");
  });

  it("benchmark: 500-session search-digest CPU drops to 0 ms and single-session JSON eliminates _searchCache bloat", async () => {
    const idb = createMockIndexedDB();
    const { sessions, messagesById } = makeUnloadedSessions(500, { messagesPerSession: 5 });
    for (const [id, msgs] of messagesById.entries()) idb.seedMessages(id, msgs);

    const env = buildTestEnv({ indexedDB: idb, sessions });

    // Baseline: synchronous search-digest work for 500 sessions
    const tBefore0 = performance.now();
    for (const s of sessions) {
      const msgs = messagesById.get(s.id);
      const digest = env.api.buildSessionSearchText(msgs);
      env.api.primeSessionSearchCache({ ...s, messages: msgs }, digest);
    }
    const baselineSearchCpuMs = performance.now() - tBefore0;

    // Reset spy counters and run optimized bulk export
    env.spyCounts.buildSessionSearchText = 0;
    env.spyCounts.primeSessionSearchCache = 0;
    await env.api.exportAllChatSessions();

    assert.equal(env.spyCounts.buildSessionSearchText, 0);
    assert.equal(env.spyCounts.primeSessionSearchCache, 0);
    assert.equal(idb.stats.msgReadonlyTxCount, 1);

    // Single-session JSON size comparison: enumerable _searchCache vs clean export
    const sample = sessions[0];
    const digest = env.api.buildSessionSearchText(sample.messages);
    const bloatedSession = {
      ...sample,
      _messagesLoaded: true,
      _searchCache: {
        isMessages: true,
        messagesRef: sample.messages,
        messagesLen: sample.messages.length,
        lastMsgText: sample.messages[sample.messages.length - 1].text,
        searchTextRef: digest,
        title: sample.title,
        titleLower: sample.title.toLowerCase(),
        bodyText: digest,
        bodyLower: digest.toLowerCase(),
      },
    };
    const bloatedBytes = Buffer.byteLength(
      JSON.stringify({ version: 2, exportedAt: "2026-01-02T00:00:00.000Z", folderCount: 0, sessionCount: 1, folders: [], sessions: [bloatedSession] }, null, 2),
      "utf8"
    );
    const cleanJson = env.api.formatAllSessionsAsJson([sample], []);
    const cleanBytes = Buffer.byteLength(cleanJson, "utf8");

    assert.equal(cleanBytes < bloatedBytes / 2, true, `Expected clean JSON (${cleanBytes} B) to be <50% of bloated JSON (${bloatedBytes} B)`);
    assert.equal(baselineSearchCpuMs > 0, true);
  });
});
