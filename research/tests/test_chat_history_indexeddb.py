"""Regression tests and benchmarks for IndexedDB chat history persistence (desktop/ui/app.js).

Verifies:
1. Static regression guard: saveChatSessions must not revert to full-array
   localStorage.setItem("pai_chat_sessions", ...).
2. One-time idempotent migration from legacy pai_chat_sessions into hugur_chat_db
   (session_meta + session_messages), preserving pai_active_chat_session_id and
   deleting pai_chat_sessions only after transaction completion.
3. Startup hydration at 50 and 100 sessions reads only session_meta + 1 active
   session from session_messages.
4. Lazy-loading and in-memory caching on switchChatSession.
5. 250 ms debounce coalescing for rapid OpenUI onStateUpdate and multi-write turns.
6. Immediate flush on pagehide, beforeunload, deleteChatSession, and clearAllChatSessions.
7. Deletion of both session_meta and session_messages records and clearing both stores.
8. Preservation of all message fields (thinking, factcheck, grounding, teamData,
   visual_data, pending_confirmation, openui_state, DAG turn metadata).
9. Error surfacing via showToast and graceful fallback when IndexedDB is unavailable.
10. Before-and-after main-thread persistence benchmark at 5, 20, 50, and 100 sessions.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
APP_JS_PATH = get_combined_ui_js_path()


def _find_node() -> str | None:
    return shutil.which("node")


_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const { performance } = require("perf_hooks");

const appJsPath = process.argv[2];
const src = fs.readFileSync(appJsPath, "utf8");

function extractBlock(startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  if (startIdx === -1) throw new Error("Missing startMarker: " + startMarker);
  const endIdx = src.indexOf(endMarker, startIdx);
  if (endIdx === -1) throw new Error("Missing endMarker: " + endMarker);
  return src.slice(startIdx, endIdx);
}

const storageAndInitBlock = extractBlock(
  "// Chat History & Saved Conversation Sessions Engine (IndexedDB: hugur_chat_db)",
  "// ConversationDAG: Branch Drawer, Version Switcher & Non-Destructive Actions"
);

const createSessionBlock = extractBlock(
  "function createNewChatSession(render = true) {",
  "function loadSessionMessages(session) {"
);

const switchDeleteSaveBlock = extractBlock(
  "async function switchChatSession(id) {",
  "function showSystemNotification(title, body) {"
);

const saveTurnBlock = extractBlock(
  "function saveTurnToSessionById(sessionId, userRecord, assistantRecord, options = {}) {",
  "function isSessionGenerating(sessionId) {"
);

const chatHistoryUiBlock = extractBlock(
  "function getSessionSortTimestamp(session) {",
  "function setupChat() {"
);

function createMockLocalStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  const ops = { setItem: [], removeItem: [], getItem: [] };
  const cfg = { throwOnRemoveKeys: new Set() };
  return {
    _map: map,
    _ops: ops,
    _cfg: cfg,
    getItem(k) {
      ops.getItem.push(k);
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      ops.setItem.push({ key: k, value: String(v) });
      map.set(k, String(v));
    },
    removeItem(k) {
      ops.removeItem.push(k);
      if (cfg.throwOnRemoveKeys.has(k)) {
        throw new Error(`Simulated localStorage.removeItem failure for ${k}`);
      }
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
}

function createMockIndexedDB(options = {}) {
  const databases = new Map();
  const stats = {
    openCount: 0,
    metaGetAllCount: 0,
    msgGetCount: 0,
    metaPutCount: 0,
    msgPutCount: 0,
    metaDeleteCount: 0,
    msgDeleteCount: 0,
    clearCount: 0,
    writeTxCount: 0,
  };
  const cfg = {
    failOpen: !!options.failOpen,
    failNextWriteTx: false,
    failWriteError: new Error("QuotaExceededError: simulated IDB write failure"),
    failNextReadTx: false,
    failReadError: new Error("UnknownError: simulated IDB read failure"),
    holdNextWriteTx: false,
    holdNextOpen: false,
  };
  const heldWriteTxs = [];
  const heldOpens = [];

  function cloneValue(val) {
    return val === undefined ? undefined : JSON.parse(JSON.stringify(val));
  }

  function makeDb(name) {
    if (!databases.has(name)) {
      databases.set(name, {
        stores: new Map(),
      });
    }
    const dbState = databases.get(name);
    const dbObj = {
      name,
      objectStoreNames: {
        contains(storeName) {
          return dbState.stores.has(storeName);
        },
      },
      createObjectStore(storeName, opts) {
        if (!dbState.stores.has(storeName)) {
          dbState.stores.set(storeName, {
            keyPath: opts && opts.keyPath ? opts.keyPath : "id",
            data: new Map(),
          });
        }
        return dbState.stores.get(storeName);
      },
      close() {},
      transaction(storeNames, mode) {
        const isWrite = mode === "readwrite";
        const isRead = mode === "readonly";
        if (isWrite) stats.writeTxCount += 1;
        const shouldFailWrite = isWrite && cfg.failNextWriteTx;
        if (shouldFailWrite) cfg.failNextWriteTx = false;
        const shouldFailRead = isRead && cfg.failNextReadTx;
        if (shouldFailRead) cfg.failNextReadTx = false;
        const shouldFail = shouldFailWrite || shouldFailRead;
        const failErr = shouldFailWrite ? cfg.failWriteError : cfg.failReadError;

        const tx = {
          oncomplete: null,
          onerror: null,
          onabort: null,
          error: null,
          _pendingOps: [],
          objectStore(storeName) {
            const st = dbState.stores.get(storeName);
            if (!st) throw new Error("Missing object store: " + storeName);
            return {
              put(record) {
                const req = { onsuccess: null, onerror: null, result: null, error: null };
                tx._pendingOps.push(() => {
                  const key = record[st.keyPath];
                  st.data.set(key, cloneValue(record));
                  if (storeName === "session_meta") stats.metaPutCount += 1;
                  if (storeName === "session_messages") stats.msgPutCount += 1;
                  req.result = key;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              get(key) {
                const req = { onsuccess: null, onerror: null, result: null, error: null };
                tx._pendingOps.push(() => {
                  if (storeName === "session_messages") stats.msgGetCount += 1;
                  req.result = st.data.has(key) ? cloneValue(st.data.get(key)) : undefined;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              getAll() {
                const req = { onsuccess: null, onerror: null, result: null, error: null };
                tx._pendingOps.push(() => {
                  if (storeName === "session_meta") stats.metaGetAllCount += 1;
                  req.result = Array.from(st.data.values()).map(cloneValue);
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              delete(key) {
                const req = { onsuccess: null, onerror: null, result: null, error: null };
                tx._pendingOps.push(() => {
                  st.data.delete(key);
                  if (storeName === "session_meta") stats.metaDeleteCount += 1;
                  if (storeName === "session_messages") stats.msgDeleteCount += 1;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              clear() {
                const req = { onsuccess: null, onerror: null, result: null, error: null };
                tx._pendingOps.push(() => {
                  st.data.clear();
                  stats.clearCount += 1;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
            };
          },
        };

        const shouldHold = isWrite && cfg.holdNextWriteTx;
        if (shouldHold) cfg.holdNextWriteTx = false;

        const runTx = () => {
          if (shouldFail) {
            tx.error = failErr;
            if (tx.onerror) tx.onerror({ target: tx });
            return;
          }
          try {
            for (const op of tx._pendingOps) op();
            if (tx.oncomplete) tx.oncomplete({ target: tx });
          } catch (err) {
            tx.error = err;
            if (tx.onerror) tx.onerror({ target: tx });
          }
        };

        if (shouldHold) {
          heldWriteTxs.push(runTx);
        } else {
          queueMicrotask(runTx);
        }

        return tx;
      },
    };
    return dbObj;
  }

  return {
    _databases: databases,
    _stats: stats,
    _cfg: cfg,
    _releaseHeldWriteTxs() {
      while (heldWriteTxs.length > 0) {
        const fn = heldWriteTxs.shift();
        queueMicrotask(fn);
      }
    },
    _releaseHeldOpens() {
      while (heldOpens.length > 0) {
        const fn = heldOpens.shift();
        queueMicrotask(fn);
      }
    },
    open(name) {
      stats.openCount += 1;
      const req = {
        onupgradeneeded: null,
        onsuccess: null,
        onerror: null,
        onblocked: null,
        result: null,
        error: null,
      };
      const finishOpen = () => {
        if (cfg.failOpen) {
          req.error = new Error("Simulated IndexedDB open failure");
          if (req.onerror) req.onerror({ target: req });
          return;
        }
        const existed = databases.has(name);
        const dbObj = makeDb(name);
        req.result = dbObj;
        if (!existed && req.onupgradeneeded) {
          req.onupgradeneeded({ target: req });
        }
        if (req.onsuccess) req.onsuccess({ target: req });
      };
      if (cfg.holdNextOpen) {
        cfg.holdNextOpen = false;
        heldOpens.push(finishOpen);
      } else {
        queueMicrotask(finishOpen);
      }
      return req;
    },
  };
}

function createMockElement(tagName = "div") {
  const listeners = {};
  const attrs = {};
  const classes = new Set();
  const children = [];
  let _innerHTML = "";
  const el = {
    tagName: String(tagName || "div").toUpperCase(),
    type: "",
    className: "",
    value: "",
    textContent: "",
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      _innerHTML = String(v ?? "");
      if (_innerHTML === "") children.length = 0;
    },
    title: "",
    href: "",
    download: "",
    maxLength: 0,
    dataset: {},
    style: {},
    parentNode: null,
    children,
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, force) {
        const next = force === undefined ? !classes.has(c) : Boolean(force);
        if (next) classes.add(c); else classes.delete(c);
        return next;
      },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : null; },
    addEventListener(evt, fn) {
      listeners[evt] = listeners[evt] || [];
      listeners[evt].push(fn);
    },
    dispatchEvent(evt, eventObj = {}) {
      const e = {
        preventDefault() {},
        stopPropagation() {},
        ...eventObj,
      };
      for (const fn of (listeners[evt] || [])) fn(e);
    },
    appendChild(child) {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    remove() {
      el.parentNode = null;
    },
    querySelector(sel) {
      if (sel === ".chat-history-rename-input") {
        return children.find((c) => c.className === "chat-history-rename-input") || null;
      }
      return null;
    },
    querySelectorAll() { return []; },
    focus() {},
    select() {},
    click() {},
  };
  return el;
}

function buildSandbox({ localStorage, indexedDB }) {
  const listeners = {};
  const toasts = [];
  const loadedSessions = [];
  const downloads = [];
  const blobStore = new Map();
  let blobSeq = 0;

  class MockBlob {
    constructor(parts, opts = {}) {
      this.content = (parts || []).join("");
      this.type = opts.type || "";
    }
  }

  const sandbox = {
    console: { warn: () => {}, log: () => {}, error: () => {} },
    setTimeout,
    clearTimeout,
    Date,
    Math,
    Number,
    String,
    Boolean,
    JSON,
    Promise,
    Set,
    Map,
    Array,
    Object,
    Error,
    Blob: MockBlob,
    URL: {
      createObjectURL(blob) {
        const url = `blob:mock-${++blobSeq}`;
        blobStore.set(url, blob);
        return url;
      },
      revokeObjectURL(url) {
        blobStore.delete(url);
      },
    },
    API_BASE: "http://127.0.0.1:0",
    fetch: () => Promise.resolve({ ok: true }),
    localStorage,
    indexedDB,
    window: {
      innerWidth: 1280,
      addEventListener(evt, fn) {
        listeners[evt] = listeners[evt] || [];
        listeners[evt].push(fn);
      },
      HugurOpenUIHost: null,
    },
    document: {
      body: {
        appendChild(el) {
          el.parentNode = this;
          el.click = () => {
            const blob = blobStore.get(el.href);
            downloads.push({
              filename: el.download,
              content: blob ? blob.content : "",
              type: blob ? blob.type : "",
            });
          };
          return el;
        },
      },
      createElement(tag) {
        return createMockElement(tag);
      },
      getElementById: () => null,
      addEventListener: () => {},
    },
    chatHistorySidebar: null,
    chatHistoryList: null,
    chatHistorySearchQuery: "",
    editingSessionId: null,
    activeRowExportMenu: null,
    activeRowExportRow: null,
    lastSidebarClickId: null,
    lastSidebarClickAt: 0,
    chatHeaderExportMenu: null,
    btnExportCurrentChat: null,
    chatSessionIndicator: null,
    btnToggleChatHistory: null,
    btnNewChat: null,
    btnClearAllHistory: null,
    currentChatTitle: { textContent: "" },
    chatInput: { focus: () => {} },
    messagesList: { innerHTML: "", setAttribute: () => {} },
    chatSessions: [],
    activeSessionId: null,
    chatHistory: [],
    __set_editingSessionId(v) { sandbox.editingSessionId = v; return v; },
    __set_editingSessionReturnSelector(v) { sandbox.editingSessionReturnSelector = v; return v; },
    __set_activeSessionId(v) { sandbox.activeSessionId = v; return v; },
    __set_chatSessions(v) { sandbox.chatSessions = v; return v; },
    __set_chatHistory(v) { sandbox.chatHistory = v; return v; },
    __set_chatHistorySearchQuery(v) { sandbox.chatHistorySearchQuery = v; return v; },
    __set_activeRowExportMenu(v) { sandbox.activeRowExportMenu = v; return v; },
    __set_activeRowExportRow(v) { sandbox.activeRowExportRow = v; return v; },
    __set_lastSidebarClickId(v) { sandbox.lastSidebarClickId = v; return v; },
    __set_lastSidebarClickAt(v) { sandbox.lastSidebarClickAt = v; return v; },
    showToast(msg, type) {
      toasts.push({ msg, type });
    },
    showPaiConfirm: async () => true,
    initBranchesDrawer: () => {},
    initDocumentsDrawer: () => {},
    resetActiveDagState: () => {},
    syncSendButtonForActiveSession: () => {},
    isSessionGenerating: () => false,
    escapeHtml: (s) => String(s || ""),
    renderAccessibleIconButtonHtml: () => "",
    loadChatDrafts: () => {},
    setChatDraft: () => {},
    restoreChatDraftForSession: () => {},
    clearChatDraft: () => {},
    clearAllChatDrafts: () => {},
    loadSessionMessages(session) {
      loadedSessions.push({
        id: session.id,
        count: Array.isArray(session.messages) ? session.messages.length : -1,
      });
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(
    storageAndInitBlock + "\n" + createSessionBlock + "\n" + switchDeleteSaveBlock + "\n" + saveTurnBlock + "\n" + chatHistoryUiBlock + "\n" +
    "globalThis.__exports = { chatHistoryStore, buildSessionSearchText, matchesChatSearch, getChatSearchSnippet, renderChatHistorySidebar, initChatHistory, ensureChatHistoryReady, ensureSessionMessagesLoaded, createNewChatSession, switchChatSession, deleteChatSession, clearAllChatSessions, saveChatSessions, saveTurnToSessionById, togglePinChatSession, renameChatSession, createChatHistoryItemElement, exportChatSession, exportAllChatSessions, setActiveSessionId: (id) => { activeSessionId = id; }, setEditingSessionId: (id) => { editingSessionId = id; }, getEditingSessionId: () => editingSessionId, setSearchQuery: (q) => { chatHistorySearchQuery = q; }, setChatHistoryList: (el) => { chatHistoryList = el; }, getState: () => ({ chatSessions, activeSessionId }) };",
    sandbox
  );
  return {
    api: sandbox.__exports,
    listeners,
    toasts,
    loadedSessions,
    downloads,
    dispatchWindowEvent(name) {
      for (const fn of (listeners[name] || [])) fn();
    },
  };
}

function makeRichSession(idx, turns = 20) {
  const msgs = [];
  const baseTs = Date.UTC(2026, 11, 1, 0, idx, 0);
  for (let t = 0; t < turns; t++) {
    const isTeam = (t % 5 === 0);
    msgs.push({
      role: "user",
      text: `Session ${idx} Turn ${t}: Analyze architecture and synthesize benchmarks.`,
      turn_id: `u_${idx}_${t}`,
      parent_turn_id: t > 0 ? `a_${idx}_${t - 1}` : null,
      topic_id: `topic_${idx}`,
      sibling_index: 0,
      sibling_count: 1,
      sibling_ids: [`u_${idx}_${t}`],
      edited: false,
      timestamp: "10:00",
    });
    msgs.push({
      role: "assistant",
      text: `Detailed answer for session ${idx} turn ${t}. ` + "x".repeat(350),
      thinking: `Reasoning trace for ${idx}:${t} ` + "r".repeat(200),
      factcheck: { status: "verified", score: 0.96 },
      grounding: [{ title: "Ref", url: "https://example.org" }],
      is_team: isTeam,
      teamData: isTeam ? { response: "Team deliverable " + "d".repeat(6000), roles: ["architect", "security", "qa"] } : null,
      visual_data: { chart: "bar", values: [1, 2, 3] },
      pending_confirmation: t === turns - 1 ? { action_id: `act_${idx}`, resolved: true, resolution_status: "approved" } : null,
      openui_state: { "0": { selectedTab: "metrics", filter: `s${idx}` } },
      turn_id: `a_${idx}_${t}`,
      parent_turn_id: `u_${idx}_${t}`,
      topic_id: `topic_${idx}`,
      sibling_index: 0,
      sibling_count: 1,
      sibling_ids: [`a_${idx}_${t}`],
      edited: false,
      timestamp: "10:01",
    });
  }
  return {
    id: `session_${idx}`,
    title: `Conversation ${idx}`,
    createdAt: new Date(baseTs).toISOString(),
    updatedAt: new Date(baseTs + 1000).toISOString(),
    messages: msgs,
  };
}

function assert(cond, msg) {
  if (!cond) throw new Error("ASSERTION FAILED: " + msg);
}

async function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function runAll() {
  const results = {};

  // 1. Legacy migration + idempotency + rich field preservation
  {
    const legacySessions = [0, 1, 2, 3, 4].map((i) => makeRichSession(i, 2));
    const ls = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify(legacySessions),
      pai_active_chat_session_id: "session_3",
    });
    const idb = createMockIndexedDB();
    const env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();

    assert(ls.getItem("pai_chat_sessions") === null, "Legacy pai_chat_sessions should be removed after migration");
    assert(ls.getItem("pai_active_chat_session_id") === "session_3", "Active session ID must be preserved");
    const st = env.api.getState();
    assert(st.activeSessionId === "session_3", "Active session should be session_3");
    assert(st.chatSessions.length === 5, "All 5 sessions should be migrated");
    assert(idb._stats.msgGetCount === 1, "Only active session messages should be read at startup");

    const activeSes = st.chatSessions.find((s) => s.id === "session_3");
    assert(activeSes._messagesLoaded === true, "Active session messages must be loaded");
    const asst = activeSes.messages[1];
    assert(asst.thinking.includes("Reasoning trace"), "thinking field preserved");
    assert(asst.factcheck.status === "verified", "factcheck field preserved");
    assert(asst.grounding.length === 1, "grounding field preserved");
    assert(asst.teamData && asst.teamData.roles.length === 3, "teamData field preserved");
    assert(asst.visual_data.chart === "bar", "visual_data field preserved");
    assert(asst.openui_state["0"].filter === "s3", "openui_state field preserved");
    assert(asst.turn_id === "a_3_0", "DAG turn metadata preserved");

    // Non-active sessions must NOT have messages loaded yet
    const otherSes = st.chatSessions.find((s) => s.id === "session_0");
    assert(otherSes._messagesLoaded === false && otherSes.messages === null, "Non-active session must remain unloaded");
    results.legacy_migration = "ok";
  }

  // 2. Failed migration preserves legacy key and reports error via showToast
  {
    const legacySessions = [makeRichSession(0, 1)];
    const ls = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify(legacySessions),
      pai_active_chat_session_id: "session_0",
    });
    const idb = createMockIndexedDB();
    idb._cfg.failNextWriteTx = true;
    const env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();

    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy key must NOT be deleted when migration fails");
    assert(env.toasts.some((t) => t.type === "error"), "Failure must be surfaced via showToast");
    results.failed_migration_preserves_legacy = "ok";
  }

  // 3. Startup hydration at 50 and 100 sessions reads only session_meta + 1 active session
  for (const count of [50, 100]) {
    const idb = createMockIndexedDB();
    const ls = createMockLocalStorage({ pai_active_chat_session_id: "session_10" });
    // Pre-populate IDB directly
    const db = await new Promise((resolve) => {
      const req = idb.open("hugur_chat_db", 1);
      req.onupgradeneeded = (e) => {
        e.target.result.createObjectStore("session_meta", { keyPath: "id" });
        e.target.result.createObjectStore("session_messages", { keyPath: "sessionId" });
      };
      req.onsuccess = (e) => resolve(e.target.result);
    });
    await new Promise((resolve) => {
      const tx = db.transaction(["session_meta", "session_messages"], "readwrite");
      for (let i = 0; i < count; i++) {
        const s = makeRichSession(i, 4);
        tx.objectStore("session_meta").put({ id: s.id, title: s.title, createdAt: s.createdAt, updatedAt: s.updatedAt });
        tx.objectStore("session_messages").put({ sessionId: s.id, messages: s.messages });
      }
      tx.oncomplete = resolve;
    });
    idb._stats.metaGetAllCount = 0;
    idb._stats.msgGetCount = 0;

    const env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();

    assert(idb._stats.metaGetAllCount === 1, `Expected 1 meta getAll for ${count} sessions`);
    assert(idb._stats.msgGetCount === 1, `Expected 1 msg get for ${count} sessions, got ${idb._stats.msgGetCount}`);
    const st = env.api.getState();
    assert(st.chatSessions.length === count, `Expected ${count} session metadata items`);

    // 4. Lazy-load + memory cache on switchChatSession
    await env.api.switchChatSession("session_25");
    assert(idb._stats.msgGetCount === 2, "Switching to unloaded session should perform 1 IDB get");
    await env.api.switchChatSession("session_10");
    await env.api.switchChatSession("session_25");
    assert(idb._stats.msgGetCount === 2, "Switching back to cached sessions should perform 0 IDB gets");

    if (count === 50) {
      // 5. Debouncing: 10 rapid OpenUI state updates coalesce to 1 IDB write for 1 dirty session
      idb._stats.writeTxCount = 0;
      idb._stats.msgPutCount = 0;
      const ses25 = st.chatSessions.find((s) => s.id === "session_25");
      for (let k = 0; k < 10; k++) {
        ses25.messages[1].openui_state["0"].step = k;
        env.api.saveChatSessions("session_25");
      }
      assert(idb._stats.writeTxCount === 0, "Writes should be debounced before 250 ms");
      await sleep(320);
      assert(idb._stats.writeTxCount === 1, `Expected 1 coalesced write tx, got ${idb._stats.writeTxCount}`);
      assert(idb._stats.msgPutCount === 1, `Expected 1 dirty session written, got ${idb._stats.msgPutCount}`);

      // 6. Immediate flush on pagehide and beforeunload
      idb._stats.writeTxCount = 0;
      ses25.messages[1].openui_state["0"].step = 99;
      env.api.saveChatSessions("session_25");
      assert(idb._stats.writeTxCount === 0, "Pending before pagehide");
      env.dispatchWindowEvent("pagehide");
      await sleep(20);
      assert(idb._stats.writeTxCount === 1, "pagehide must flush immediately");

      idb._stats.writeTxCount = 0;
      ses25.messages[1].openui_state["0"].step = 100;
      env.api.saveChatSessions("session_25");
      env.dispatchWindowEvent("beforeunload");
      await sleep(20);
      assert(idb._stats.writeTxCount === 1, "beforeunload must flush immediately");

      // 7. deleteChatSession cancels pending dirty write and removes both stores
      env.api.saveChatSessions("session_25");
      await env.api.deleteChatSession("session_25");
      await sleep(300);
      const dbStores = idb._databases.get("hugur_chat_db").stores;
      assert(!dbStores.get("session_meta").data.has("session_25"), "session_meta record must be deleted");
      assert(!dbStores.get("session_messages").data.has("session_25"), "session_messages record must be deleted");
      assert(ls.getItem("pai_chat_legacy_tombstones") === null, "Normal IDB delete must not write legacy tombstones");

      // 8. Storage write failure surfaces via showToast
      idb._cfg.failNextWriteTx = true;
      env.api.saveChatSessions(env.api.getState().activeSessionId, { immediate: true });
      await sleep(30);
      assert(env.toasts.some((t) => t.type === "error"), "Write failure must surface via showToast");

      // 9. clearAllChatSessions clears both stores
      await env.api.clearAllChatSessions();
      await sleep(300);
      assert(dbStores.get("session_meta").data.size === 1, "Only newly created empty session should remain after clearAll");
      assert(dbStores.get("session_messages").data.size === 1, "Only newly created empty session messages should remain after clearAll");
      assert(ls.getItem("pai_chat_legacy_tombstones") === null, "Normal IDB clearAll must not write legacy tombstones");
    }
  }
  results.hydration_lazy_debounce_lifecycle = "ok";

  // 10. Fallback when IndexedDB is unavailable
  {
    const ls = createMockLocalStorage();
    const env = buildSandbox({ localStorage: ls, indexedDB: undefined });
    await env.api.initChatHistory();
    assert(env.api.chatHistoryStore.isFallbackMode() === true, "Should enter fallback mode without indexedDB");
    const activeId = env.api.getState().activeSessionId;
    env.api.saveTurnToSessionById(
      activeId,
      { role: "user", text: "offline fallback test" },
      { role: "assistant", text: "persisted in active fallback" }
    );
    await env.api.chatHistoryStore.flushDirty();
    assert(ls.getItem("pai_chat_sessions") === null, "Fallback must not write full-array pai_chat_sessions");
    const fb = JSON.parse(ls.getItem("pai_active_chat_session_fallback") || "null");
    assert(fb && fb.id === activeId && fb.messages.length === 2, "Active session persisted in fallback key");
    results.indexeddb_unavailable_fallback = "ok";
  }

  // 10b. Fallback mode reload after delete & Clear All does not resurrect legacy sessions
  //      while preserving pai_chat_sessions recovery copy and honoring tombstones on IDB recovery
  {
    const legacySessions = [makeRichSession(0, 1), makeRichSession(1, 1)];
    const ls = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify(legacySessions),
      pai_active_chat_session_id: "session_1",
    });

    // Delete session_0 in IDB-unavailable mode
    const env1 = buildSandbox({ localStorage: ls, indexedDB: undefined });
    await env1.api.initChatHistory();
    assert(env1.api.getState().chatSessions.length === 2, "Fallback load should hydrate 2 legacy sessions");
    await env1.api.deleteChatSession("session_0");
    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy recovery copy must remain intact after fallback delete");

    // Reload in IDB-unavailable mode: session_0 must NOT resurrect
    const env2 = buildSandbox({ localStorage: ls, indexedDB: undefined });
    await env2.api.initChatHistory();
    const idsAfterDeleteReload = env2.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterDeleteReload.includes("session_0"), "Deleted legacy session must not resurrect on reload in fallback mode");
    assert(idsAfterDeleteReload.includes("session_1"), "Non-deleted legacy session must survive reload in fallback mode");

    // When IDB later becomes available, migration must honor tombstones and clean up both legacy keys
    const recoveredIdb = createMockIndexedDB();
    const env3 = buildSandbox({ localStorage: ls, indexedDB: recoveredIdb });
    await env3.api.initChatHistory();
    const idsAfterRecovery = env3.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterRecovery.includes("session_0"), "Deleted legacy session must not resurrect when IDB recovers");
    assert(idsAfterRecovery.includes("session_1"), "Remaining legacy session must migrate when IDB recovers");
    assert(ls.getItem("pai_chat_sessions") === null, "Legacy key must be removed once IDB migration succeeds");
    assert(ls.getItem("pai_chat_legacy_tombstones") === null, "Legacy tombstones must be cleaned up after IDB migration succeeds");

    // Clear All in IDB-unavailable mode
    const lsClear = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([makeRichSession(0, 1), makeRichSession(1, 1)]),
      pai_active_chat_session_id: "session_1",
    });
    const envClear1 = buildSandbox({ localStorage: lsClear, indexedDB: undefined });
    await envClear1.api.initChatHistory();
    await envClear1.api.clearAllChatSessions();
    await envClear1.api.chatHistoryStore.flushDirty();
    assert(lsClear.getItem("pai_chat_sessions") !== null, "Legacy recovery copy must remain intact after fallback clearAll");

    // Reload in IDB-unavailable mode: neither legacy session may resurrect
    const envClear2 = buildSandbox({ localStorage: lsClear, indexedDB: undefined });
    await envClear2.api.initChatHistory();
    const idsAfterClearReload = envClear2.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterClearReload.includes("session_0") && !idsAfterClearReload.includes("session_1"), "Cleared legacy sessions must not resurrect on reload in fallback mode");

    // When IDB later recovers after Clear All, cleared legacy sessions must not resurrect
    const recoveredIdb2 = createMockIndexedDB();
    const envClear3 = buildSandbox({ localStorage: lsClear, indexedDB: recoveredIdb2 });
    await envClear3.api.initChatHistory();
    const idsAfterClearRecovery = envClear3.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterClearRecovery.includes("session_0") && !idsAfterClearRecovery.includes("session_1"), "Cleared legacy sessions must not resurrect when IDB recovers");
    assert(lsClear.getItem("pai_chat_sessions") === null, "Legacy key removed once IDB recovers after clearAll");
    assert(lsClear.getItem("pai_chat_legacy_tombstones") === null, "Legacy tombstones cleaned up once IDB recovers after clearAll");

    results.fallback_delete_clear_reload = "ok";
  }

  // 10c. Failed-migration mode reload after delete & Clear All does not resurrect legacy sessions
  {
    const legacySessions = [makeRichSession(0, 1), makeRichSession(1, 1)];
    const ls = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify(legacySessions),
      pai_active_chat_session_id: "session_1",
    });
    const idb = createMockIndexedDB();
    idb._cfg.failNextWriteTx = true;
    const env1 = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env1.api.initChatHistory();
    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy key preserved on failed migration");
    await env1.api.deleteChatSession("session_0");
    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy recovery copy preserved after delete in failed-migration mode");

    // Reload with migration failing again: session_0 must not resurrect
    idb._cfg.failNextWriteTx = true;
    const env2 = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env2.api.initChatHistory();
    const idsAfterDelete = env2.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterDelete.includes("session_0"), "Deleted legacy session must not resurrect on reload in failed-migration mode");
    assert(idsAfterDelete.includes("session_1"), "Remaining legacy session must stay visible in failed-migration mode");

    // Clear All in failed-migration mode
    await env2.api.clearAllChatSessions();
    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy recovery copy preserved after clearAll in failed-migration mode");

    // Reload with migration failing again: neither legacy session may resurrect
    idb._cfg.failNextWriteTx = true;
    const env3 = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env3.api.initChatHistory();
    const idsAfterClear = env3.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterClear.includes("session_0") && !idsAfterClear.includes("session_1"), "Cleared legacy sessions must not resurrect on reload in failed-migration mode");
    assert(ls.getItem("pai_chat_sessions") !== null, "Legacy recovery copy stays preserved while migration continues to fail");

    results.failed_migration_delete_clear_reload = "ok";
  }

  // 10d. In-flight writes cannot recreate deleted or cleared records (IDB and fallback modes)
  {
    // IDB mode: in-flight put transaction vs deleteChatSession
    const idb = createMockIndexedDB();
    const ls = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([makeRichSession(0, 1), makeRichSession(1, 1)]),
      pai_active_chat_session_id: "session_0",
    });
    const env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const dbStores = idb._databases.get("hugur_chat_db").stores;

    idb._cfg.holdNextWriteTx = true;
    const inflightWrite = env.api.saveChatSessions("session_0", { immediate: true });
    const deletePromise = env.api.deleteChatSession("session_0");
    idb._releaseHeldWriteTxs();
    await Promise.all([inflightWrite, deletePromise]);
    await env.api.chatHistoryStore.flushDirty();
    assert(!dbStores.get("session_meta").data.has("session_0"), "In-flight write must not recreate deleted session_meta in IDB");
    assert(!dbStores.get("session_messages").data.has("session_0"), "In-flight write must not recreate deleted session_messages in IDB");

    // IDB mode: in-flight put transaction vs clearAllChatSessions
    idb._cfg.holdNextWriteTx = true;
    const inflightWrite2 = env.api.saveChatSessions("session_1", { immediate: true });
    const clearPromise = env.api.clearAllChatSessions();
    idb._releaseHeldWriteTxs();
    await Promise.all([inflightWrite2, clearPromise]);
    await env.api.chatHistoryStore.flushDirty();
    assert(!dbStores.get("session_meta").data.has("session_1"), "In-flight write must not recreate cleared session_meta in IDB");
    assert(!dbStores.get("session_messages").data.has("session_1"), "In-flight write must not recreate cleared session_messages in IDB");

    // Fallback mode: queued write waiting on slow failing openDb vs delete & clearAll
    const idbSlowFail = createMockIndexedDB({ failOpen: true });
    const lsFb = createMockLocalStorage();
    const envFb = buildSandbox({ localStorage: lsFb, indexedDB: idbSlowFail });
    const stFb = envFb.api.getState();
    stFb.chatSessions.push(makeRichSession(0, 1));
    envFb.api.setActiveSessionId("session_0");
    envFb.api.saveChatSessions("session_0");
    idbSlowFail._cfg.holdNextOpen = true;
    const queuedFlush = envFb.api.chatHistoryStore.flushDirty();
    await sleep(10); // let pendingFlushPromise enter openDb() so open is genuinely in-flight
    const fbDelete = envFb.api.chatHistoryStore.deleteSession("session_0");
    idbSlowFail._releaseHeldOpens();
    await Promise.all([queuedFlush, fbDelete]);
    const msgsAfterFbDelete = await envFb.api.chatHistoryStore.loadSessionMessagesById("session_0");
    assert(msgsAfterFbDelete.length === 0, "Queued fallback write must not recreate deleted session in memory");
    const fbStored = JSON.parse(lsFb.getItem("pai_active_chat_session_fallback") || "null");
    assert(!fbStored || fbStored.id !== "session_0", "Queued fallback write must not recreate deleted session in active fallback");

    // Fallback mode: queued write waiting on slow failing openDb vs clearAll
    const idbSlowFail2 = createMockIndexedDB({ failOpen: true });
    const lsFb2 = createMockLocalStorage();
    const envFb2 = buildSandbox({ localStorage: lsFb2, indexedDB: idbSlowFail2 });
    const stFb2 = envFb2.api.getState();
    stFb2.chatSessions.push(makeRichSession(1, 1));
    envFb2.api.setActiveSessionId("session_1");
    envFb2.api.saveChatSessions("session_1");
    idbSlowFail2._cfg.holdNextOpen = true;
    const queuedFlush2 = envFb2.api.chatHistoryStore.flushDirty();
    await sleep(10); // let pendingFlushPromise enter openDb() so open is genuinely in-flight
    const fbClear = envFb2.api.chatHistoryStore.clearAll();
    idbSlowFail2._releaseHeldOpens();
    await Promise.all([queuedFlush2, fbClear]);
    const msgsAfterFbClear = await envFb2.api.chatHistoryStore.loadSessionMessagesById("session_1");
    assert(msgsAfterFbClear.length === 0, "Queued fallback write must not recreate cleared session in memory");
    assert(lsFb2.getItem("pai_active_chat_session_fallback") === null, "Queued fallback write must not recreate cleared active fallback");

    results.inflight_write_delete_clear_guard = "ok";
  }

  // 10e. Negative control: localStorage.removeItem(LEGACY_CHAT_SESSIONS_KEY) throwing
  //      must retain legacy tombstones in both post-transaction and empty-valid-sessions
  //      cleanup paths so later reloads/migrations cannot resurrect deleted/cleared chats
  {
    // Path 1: Post-transaction cleanup after Delete when removeItem throws
    const lsDel = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([makeRichSession(0, 1), makeRichSession(1, 1)]),
      pai_active_chat_session_id: "session_1",
    });
    const envDelFb = buildSandbox({ localStorage: lsDel, indexedDB: undefined });
    await envDelFb.api.initChatHistory();
    await envDelFb.api.deleteChatSession("session_0");
    assert(lsDel.getItem("pai_chat_legacy_tombstones") !== null, "Tombstones written after fallback delete");

    lsDel._cfg.throwOnRemoveKeys.add("pai_chat_sessions");
    const idbDel = createMockIndexedDB();
    const envDelMig1 = buildSandbox({ localStorage: lsDel, indexedDB: idbDel });
    await envDelMig1.api.initChatHistory();
    assert(lsDel.getItem("pai_chat_sessions") !== null, "Legacy key survives when removeItem throws");
    assert(
      lsDel.getItem("pai_chat_legacy_tombstones") !== null,
      "Legacy tombstones must be retained when removeItem(pai_chat_sessions) throws after transaction"
    );
    assert(
      envDelMig1.toasts.some((t) => t.type === "error" && t.msg.includes("legacy cleanup")),
      "Legacy cleanup removeItem failure must surface toast"
    );

    // Subsequent reload after removeItem recovers must NOT resurrect session_0 and must clean up both keys
    lsDel._cfg.throwOnRemoveKeys.clear();
    const envDelMig2 = buildSandbox({ localStorage: lsDel, indexedDB: idbDel });
    await envDelMig2.api.initChatHistory();
    const idsAfterDelRetry = envDelMig2.api.getState().chatSessions.map((s) => s.id);
    assert(!idsAfterDelRetry.includes("session_0"), "Deleted legacy session must not resurrect on reload after removeItem failure");
    assert(idsAfterDelRetry.includes("session_1"), "Surviving legacy session must remain present after removeItem retry");
    assert(lsDel.getItem("pai_chat_sessions") === null, "Legacy key removed once removeItem succeeds");
    assert(lsDel.getItem("pai_chat_legacy_tombstones") === null, "Tombstones cleaned up once removeItem succeeds");

    // Path 2: Post-transaction cleanup after Clear All when removeItem throws
    const lsClear = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([makeRichSession(0, 1), makeRichSession(1, 1)]),
      pai_active_chat_session_id: "session_1",
    });
    const envClearFb = buildSandbox({ localStorage: lsClear, indexedDB: undefined });
    await envClearFb.api.initChatHistory();
    await envClearFb.api.clearAllChatSessions();
    assert(lsClear.getItem("pai_chat_legacy_tombstones") !== null, "Tombstones written after fallback clearAll");

    lsClear._cfg.throwOnRemoveKeys.add("pai_chat_sessions");
    const idbClear = createMockIndexedDB();
    const envClearMig1 = buildSandbox({ localStorage: lsClear, indexedDB: idbClear });
    await envClearMig1.api.initChatHistory();
    assert(lsClear.getItem("pai_chat_sessions") !== null, "Legacy key survives after clearAll when removeItem throws");
    assert(
      lsClear.getItem("pai_chat_legacy_tombstones") !== null,
      "Clear-all tombstones must be retained when removeItem(pai_chat_sessions) throws"
    );

    lsClear._cfg.throwOnRemoveKeys.clear();
    const envClearMig2 = buildSandbox({ localStorage: lsClear, indexedDB: idbClear });
    await envClearMig2.api.initChatHistory();
    const idsAfterClearRetry = envClearMig2.api.getState().chatSessions.map((s) => s.id);
    assert(
      !idsAfterClearRetry.includes("session_0") && !idsAfterClearRetry.includes("session_1"),
      "Cleared legacy sessions must not resurrect on reload after removeItem failure"
    );
    assert(lsClear.getItem("pai_chat_sessions") === null, "Legacy key removed after clearAll once removeItem succeeds");
    assert(lsClear.getItem("pai_chat_legacy_tombstones") === null, "Clear-all tombstones cleaned up once removeItem succeeds");

    // Path 3: Empty-valid-sessions cleanup path when removeItem throws
    const lsEmpty = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([null, { title: "invalid-no-id" }]),
      pai_chat_legacy_tombstones: JSON.stringify({ clearedAll: true, deletedIds: [] }),
    });
    lsEmpty._cfg.throwOnRemoveKeys.add("pai_chat_sessions");
    const idbEmpty = createMockIndexedDB();
    const envEmpty1 = buildSandbox({ localStorage: lsEmpty, indexedDB: idbEmpty });
    await envEmpty1.api.initChatHistory();
    assert(lsEmpty.getItem("pai_chat_sessions") !== null, "Empty legacy key survives when removeItem throws");
    assert(
      lsEmpty.getItem("pai_chat_legacy_tombstones") !== null,
      "Legacy tombstones must be retained when removeItem(pai_chat_sessions) throws on empty-valid-sessions path"
    );

    lsEmpty._cfg.throwOnRemoveKeys.clear();
    const envEmpty2 = buildSandbox({ localStorage: lsEmpty, indexedDB: idbEmpty });
    await envEmpty2.api.initChatHistory();
    assert(lsEmpty.getItem("pai_chat_sessions") === null, "Empty legacy key removed once removeItem succeeds");
    assert(lsEmpty.getItem("pai_chat_legacy_tombstones") === null, "Tombstones cleaned up on empty-valid-sessions retry");

    results.legacy_cleanup_remove_failure_retains_tombstones = "ok";
  }

  // 11. Before-and-after benchmark at 5, 20, 50, and 100 sessions (20 turns, 20% AI Team)
  const benchmarks = {};
  for (const n of [5, 20, 50, 100]) {
    const sessions = [];
    for (let i = 0; i < n; i++) sessions.push(makeRichSession(i, 20));
    const lsOld = createMockLocalStorage();

    // Legacy: 3 synchronous full-array localStorage writes per turn (submit + completion + DAG sync)
    const t0Old = performance.now();
    for (let w = 0; w < 3; w++) {
      lsOld.setItem("pai_chat_sessions", JSON.stringify(sessions));
    }
    const oldMs = performance.now() - t0Old;
    const payloadBytesUtf16 = JSON.stringify(sessions).length * 2;

    // New: 3 calls to saveChatSessions(activeSessionId) per turn (debounced dirty tracking)
    const idbBench = createMockIndexedDB();
    const lsNew = createMockLocalStorage({ pai_active_chat_session_id: "session_0" });
    const envNew = buildSandbox({ localStorage: lsNew, indexedDB: idbBench });
    await envNew.api.initChatHistory();
    // Seed in-memory session list with metadata + active session loaded
    const state = envNew.api.getState();
    state.chatSessions.length = 0;
    for (let i = 0; i < n; i++) {
      state.chatSessions.push({
        id: sessions[i].id,
        title: sessions[i].title,
        createdAt: sessions[i].createdAt,
        updatedAt: sessions[i].updatedAt,
        messages: i === 0 ? sessions[i].messages : null,
        _messagesLoaded: i === 0,
      });
    }
    const t0New = performance.now();
    for (let w = 0; w < 3; w++) {
      envNew.api.saveChatSessions("session_0");
    }
    const newMainThreadMs = performance.now() - t0New;
    await envNew.api.chatHistoryStore.flushDirty();

    benchmarks[String(n)] = {
      legacy_3x_turn_ms: Number(oldMs.toFixed(3)),
      legacy_utf16_mb: Number((payloadBytesUtf16 / (1024 * 1024)).toFixed(2)),
      new_3x_turn_main_thread_ms: Number(newMainThreadMs.toFixed(3)),
    };
    assert(newMainThreadMs < 2.0, `New main-thread persistence at ${n} sessions took ${newMainThreadMs} ms (>= 2.0 ms)`);
  }
  results.benchmarks = benchmarks;

  // 12. Inactive-session pin/unpin, rename, inline cancel/unchanged/changed commit, reload persistence & lazy-loaded export
  {
    const idb = createMockIndexedDB();
    const ls = createMockLocalStorage({ pai_active_chat_session_id: "session_2" });
    const db = await new Promise((resolve) => {
      const req = idb.open("hugur_chat_db", 1);
      req.onupgradeneeded = (e) => {
        e.target.result.createObjectStore("session_meta", { keyPath: "id" });
        e.target.result.createObjectStore("session_messages", { keyPath: "sessionId" });
      };
      req.onsuccess = (e) => resolve(e.target.result);
    });
    await new Promise((resolve) => {
      const tx = db.transaction(["session_meta", "session_messages"], "readwrite");
      for (let i = 0; i < 3; i++) {
        const s = makeRichSession(i, 2);
        tx.objectStore("session_meta").put({
          id: s.id,
          title: s.title,
          createdAt: s.createdAt,
          updatedAt: s.updatedAt,
          pinned: false,
          titleEdited: false,
        });
        tx.objectStore("session_messages").put({ sessionId: s.id, messages: s.messages });
      }
      tx.oncomplete = resolve;
    });

    // 12a. Pin inactive session_0 while session_2 is active -> flush -> reload
    let env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    assert(env.api.getState().activeSessionId === "session_2", "Active session must be session_2");
    const s0Before = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    assert(s0Before._messagesLoaded === false && s0Before.messages === null, "Inactive session_0 starts unloaded");

    idb._stats.metaPutCount = 0;
    idb._stats.msgPutCount = 0;
    env.api.togglePinChatSession("session_0");
    await env.api.chatHistoryStore.flushDirty();
    assert(idb._stats.metaPutCount === 1, "Pinning inactive session_0 should write exactly 1 session_meta record");
    assert(idb._stats.msgPutCount === 0, "Pinning unloaded inactive session_0 must not clobber session_messages");
    assert(ls.getItem("pai_chat_sessions") === null, "Pinning must not write pai_chat_sessions to localStorage");

    // Simulate reload
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const s0AfterPin = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    const s2AfterPin = env.api.getState().chatSessions.find((s) => s.id === "session_2");
    assert(s0AfterPin.pinned === true, "Inactive session_0 pinned state must persist across reload");
    assert(s2AfterPin.pinned === false, "Active session_2 must remain unpinned");

    // Verify unloaded messages for session_0 are still intact after metadata-only persist
    await env.api.switchChatSession("session_0");
    assert(Array.isArray(s0AfterPin.messages) && s0AfterPin.messages.length === 4, "Inactive session_0 messages must remain intact after pin + reload");

    // Switch back to session_2, unpin inactive session_0 -> flush -> reload
    await env.api.switchChatSession("session_2");
    env.api.togglePinChatSession("session_0");
    await env.api.chatHistoryStore.flushDirty();
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    assert(env.api.getState().chatSessions.find((s) => s.id === "session_0").pinned === false, "Unpinning inactive session_0 must persist across reload");

    // 12b. Rename inactive session_1 -> flush -> reload -> verify titleEdited survives & blocks auto-title
    env.api.renameChatSession("session_1", "Renamed Inactive Audit");
    await env.api.chatHistoryStore.flushDirty();
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const s1AfterRename = env.api.getState().chatSessions.find((s) => s.id === "session_1");
    assert(s1AfterRename.title === "Renamed Inactive Audit", "Inactive session_1 rename must persist across reload");
    assert(s1AfterRename.titleEdited === true, "Inactive session_1 titleEdited must persist across reload");
    assert(env.api.getState().chatSessions.find((s) => s.id === "session_2").title === "Conversation 2", "Active session_2 title must remain unchanged");
    env.api.saveTurnToSessionById("session_1", { role: "user", text: "New prompt should not overwrite custom title" }, { role: "assistant", text: "Ack" });
    assert(s1AfterRename.title === "Renamed Inactive Audit", "Persisted titleEdited must guard against auto-title overwrite");

    // 12c. Inline sidebar rename CANCEL (Escape) on inactive session_0 -> flush -> reload
    const s0ForInline = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    env.api.setEditingSessionId("session_0");
    let rowEl = env.api.createChatHistoryItemElement(s0ForInline);
    let inputEl = rowEl.querySelector(".chat-history-rename-input");
    assert(inputEl !== null, "Inline rename input should render for editingSessionId");
    inputEl.value = "Should Be Cancelled";
    inputEl.dispatchEvent("keydown", { key: "Escape" });
    assert(env.api.getEditingSessionId() === null, "Escape must exit editing mode");
    await env.api.chatHistoryStore.flushDirty();
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const s0AfterCancel = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    assert(s0AfterCancel.title === "Conversation 0", "Cancelled inline rename must not alter inactive session title");
    assert(s0AfterCancel.titleEdited === false, "Cancelled inline rename must not mark titleEdited");

    // 12d. Inline sidebar rename UNCHANGED commit (Enter) on inactive session_0 -> flush -> reload
    env.api.setEditingSessionId("session_0");
    rowEl = env.api.createChatHistoryItemElement(s0AfterCancel);
    inputEl = rowEl.querySelector(".chat-history-rename-input");
    inputEl.value = "Conversation 0";
    inputEl.dispatchEvent("keydown", { key: "Enter" });
    await env.api.chatHistoryStore.flushDirty();
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const s0AfterUnchanged = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    assert(s0AfterUnchanged.titleEdited === true, "Unchanged inline commit on inactive session_0 must persist titleEdited across reload");
    assert(env.api.getState().chatSessions.find((s) => s.id === "session_2").titleEdited === false, "Active session_2 must not be marked titleEdited by inactive session commit");

    // 12e. Inline sidebar rename CHANGED commit (Enter) on inactive session_0 -> flush -> reload
    env.api.setEditingSessionId("session_0");
    rowEl = env.api.createChatHistoryItemElement(s0AfterUnchanged);
    inputEl = rowEl.querySelector(".chat-history-rename-input");
    inputEl.value = "Inline Sidebar Renamed";
    inputEl.dispatchEvent("keydown", { key: "Enter" });
    await env.api.chatHistoryStore.flushDirty();
    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    assert(env.api.getState().chatSessions.find((s) => s.id === "session_0").title === "Inline Sidebar Renamed", "Inline changed rename on inactive session_0 must persist across reload");

    // 12f. Lazy-loaded export of unloaded inactive session_0 & bulk export
    const s0Unloaded = env.api.getState().chatSessions.find((s) => s.id === "session_0");
    assert(s0Unloaded._messagesLoaded === false && s0Unloaded.messages === null, "session_0 should be unloaded before export");
    await env.api.exportChatSession("session_0", "json");
    assert(env.downloads.length === 1, "Single export should trigger 1 download");
    const exportedSingle = JSON.parse(env.downloads[0].content);
    assert(exportedSingle.id === "session_0" && exportedSingle.messages.length === 4, "Single export of unloaded inactive session must hydrate messages from IDB");

    await env.api.exportAllChatSessions();
    assert(env.downloads.length === 2, "Bulk export should trigger 2nd download");
    const exportedBulk = JSON.parse(env.downloads[1].content);
    const bulkS0 = exportedBulk.sessions.find((s) => s.id === "session_0");
    assert(bulkS0 && Array.isArray(bulkS0.messages) && bulkS0.messages.length === 4, "Bulk export must hydrate unloaded sessions from IDB");

    // 12g. Legacy migration preserves pinned and titleEdited flags
    const legPinned = { ...makeRichSession(10, 1), pinned: true, titleEdited: true };
    const legDefault = makeRichSession(11, 1);
    const lsMig = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify([legPinned, legDefault]),
      pai_active_chat_session_id: "session_11",
    });
    const idbMig = createMockIndexedDB();
    const envMig = buildSandbox({ localStorage: lsMig, indexedDB: idbMig });
    await envMig.api.initChatHistory();
    assert(lsMig.getItem("pai_chat_sessions") === null, "Legacy key removed after migration");
    const m10 = envMig.api.getState().chatSessions.find((s) => s.id === "session_10");
    const m11 = envMig.api.getState().chatSessions.find((s) => s.id === "session_11");
    assert(m10.pinned === true && m10.titleEdited === true, "Migrated session must preserve pinned and titleEdited");
    assert(m11.pinned === false && m11.titleEdited === false, "Legacy session without flags defaults to false");

    results.inactive_session_pin_rename_cancel_reload = "ok";
  }

  // 13. Search digest persistence, unloaded body search, metadata-only preservation,
  //     one-time lazy backfill, backfill error recovery, and fallback parity
  {
    // 13a. Unloaded body search across 50 saved sessions immediately after restart
    //      with only 1 session_messages read at startup
    const idb = createMockIndexedDB();
    const ls = createMockLocalStorage({ pai_active_chat_session_id: "session_0" });
    const db = await new Promise((resolve) => {
      const req = idb.open("hugur_chat_db", 1);
      req.onupgradeneeded = (e) => {
        e.target.result.createObjectStore("session_meta", { keyPath: "id" });
        e.target.result.createObjectStore("session_messages", { keyPath: "sessionId" });
      };
      req.onsuccess = (e) => resolve(e.target.result);
    });
    await new Promise((resolve) => {
      const tx = db.transaction(["session_meta", "session_messages"], "readwrite");
      for (let i = 0; i < 50; i++) {
        const s = makeRichSession(i, 2);
        if (i === 42) {
          s.messages[1].text = "Special GGUF admission guardrail verified for session forty-two.";
        }
        tx.objectStore("session_meta").put({
          id: s.id,
          title: s.title,
          createdAt: s.createdAt,
          updatedAt: s.updatedAt,
          pinned: false,
          titleEdited: false,
          searchText: s.messages.map((m) => m.text).join(" "),
          searchIndexed: true,
        });
        tx.objectStore("session_messages").put({ sessionId: s.id, messages: s.messages });
      }
      tx.oncomplete = resolve;
    });
    idb._stats.msgGetCount = 0;

    let env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    assert(idb._stats.msgGetCount === 1, "Indexed 50-session startup must still read only 1 active session");
    assert(env.api.chatHistoryStore.needsSearchBackfill() === false, "Already-indexed DB must not need backfill");

    const s42 = env.api.getState().chatSessions.find((s) => s.id === "session_42");
    assert(s42._messagesLoaded === false && s42.messages === null, "session_42 must remain unloaded");
    assert(env.api.matchesChatSearch(s42, "GGUF admission guardrail"), "Unloaded session_42 must match body query immediately");
    assert(env.api.getChatSearchSnippet(s42, "GGUF admission guardrail").includes("GGUF admission guardrail"), "Snippet must extract matching excerpt from searchText");
    assert(idb._stats.msgGetCount === 1, "Unloaded body search must perform 0 additional IDB reads");

    // 13b. Pinning and renaming unloaded session_42 preserves searchText and searchIndexed
    env.api.togglePinChatSession("session_42");
    env.api.renameChatSession("session_42", "Pinned Unloaded Audit");
    await env.api.chatHistoryStore.flushDirty();

    env = buildSandbox({ localStorage: ls, indexedDB: idb });
    await env.api.initChatHistory();
    const s42AfterMetaSave = env.api.getState().chatSessions.find((s) => s.id === "session_42");
    assert(s42AfterMetaSave.pinned === true && s42AfterMetaSave.title === "Pinned Unloaded Audit", "Pin and rename persisted");
    assert(s42AfterMetaSave._messagesLoaded === false && s42AfterMetaSave.messages === null, "session_42 stays unloaded after restart");
    assert(s42AfterMetaSave.searchIndexed === true, "searchIndexed preserved after metadata-only save");
    assert(env.api.matchesChatSearch(s42AfterMetaSave, "GGUF admission guardrail"), "searchText preserved after pin and rename on unloaded session");

    // 13c. One-time lazy backfill on legacy IndexedDB records lacking searchText/searchIndexed
    const legacyIdb = createMockIndexedDB();
    const legacyLs = createMockLocalStorage({ pai_active_chat_session_id: "session_0" });
    const legacyDb = await new Promise((resolve) => {
      const req = legacyIdb.open("hugur_chat_db", 1);
      req.onupgradeneeded = (e) => {
        e.target.result.createObjectStore("session_meta", { keyPath: "id" });
        e.target.result.createObjectStore("session_messages", { keyPath: "sessionId" });
      };
      req.onsuccess = (e) => resolve(e.target.result);
    });
    await new Promise((resolve) => {
      const tx = legacyDb.transaction(["session_meta", "session_messages"], "readwrite");
      for (let i = 0; i < 15; i++) {
        const s = makeRichSession(i, 2);
        if (i === 12) {
          s.messages[1].text = "Legacy unique-backfill-token-12 found in older conversation.";
        }
        // Intentionally omit searchText and searchIndexed to simulate pre-upgrade DB
        tx.objectStore("session_meta").put({
          id: s.id,
          title: s.title,
          createdAt: s.createdAt,
          updatedAt: s.updatedAt,
          pinned: false,
          titleEdited: false,
        });
        tx.objectStore("session_messages").put({ sessionId: s.id, messages: s.messages });
      }
      tx.oncomplete = resolve;
    });
    legacyIdb._stats.msgGetCount = 0;

    let legEnv = buildSandbox({ localStorage: legacyLs, indexedDB: legacyIdb });
    await legEnv.api.initChatHistory();
    assert(legacyIdb._stats.msgGetCount === 1, "Legacy DB startup must still read only 1 active session");
    assert(legEnv.api.chatHistoryStore.needsSearchBackfill() === true, "Legacy DB without searchIndexed must require backfill");

    const listEl = createMockElement("div");
    legEnv.api.setChatHistoryList(listEl);
    legEnv.api.setSearchQuery("unique-backfill-token-12");

    let sawIndexingIndicator = false;
    const backfillPromise = legEnv.api.chatHistoryStore.ensureSearchIndexBackfill(() => {
      legEnv.api.renderChatHistorySidebar();
      if (listEl.children.some((c) => c.className === "chat-history-search-status" && c.textContent === "Indexing saved chats...")) {
        sawIndexingIndicator = true;
      }
    });
    // Also render immediately while running
    legEnv.api.renderChatHistorySidebar();
    if (listEl.children.some((c) => c.className === "chat-history-search-status" && c.textContent === "Indexing saved chats...")) {
      sawIndexingIndicator = true;
    }
    await backfillPromise;

    assert(sawIndexingIndicator, "Backfill must display 'Indexing saved chats...' while running");
    const legS12 = legEnv.api.getState().chatSessions.find((s) => s.id === "session_12");
    assert(legS12._messagesLoaded === false && legS12.messages === null, "Backfill must NOT hold full session.messages arrays in memory");
    assert(legS12.searchIndexed === true, "Backfilled session must be marked searchIndexed=true");
    assert(legEnv.api.matchesChatSearch(legS12, "unique-backfill-token-12"), "Backfilled session_12 must match body search");

    // Subsequent restart must NEVER re-scan session_messages
    legacyIdb._stats.msgGetCount = 0;
    legEnv = buildSandbox({ localStorage: legacyLs, indexedDB: legacyIdb });
    await legEnv.api.initChatHistory();
    assert(legacyIdb._stats.msgGetCount === 1, "Restart after backfill must read only 1 active session");
    assert(legEnv.api.chatHistoryStore.needsSearchBackfill() === false, "Restart after backfill must not require another scan");
    const legS12Restarted = legEnv.api.getState().chatSessions.find((s) => s.id === "session_12");
    assert(legEnv.api.matchesChatSearch(legS12Restarted, "unique-backfill-token-12"), "Persisted searchText works immediately after restart");
    assert(legacyIdb._stats.msgGetCount === 1, "Zero additional session_messages reads on subsequent searches");

    // 13d. Storage read error during backfill surfaces inline error notice instead of 'No matching conversations'
    const errIdb = createMockIndexedDB();
    const errLs = createMockLocalStorage({ pai_active_chat_session_id: "session_0" });
    const errDb = await new Promise((resolve) => {
      const req = errIdb.open("hugur_chat_db", 1);
      req.onupgradeneeded = (e) => {
        e.target.result.createObjectStore("session_meta", { keyPath: "id" });
        e.target.result.createObjectStore("session_messages", { keyPath: "sessionId" });
      };
      req.onsuccess = (e) => resolve(e.target.result);
    });
    await new Promise((resolve) => {
      const tx = errDb.transaction(["session_meta", "session_messages"], "readwrite");
      for (let i = 0; i < 3; i++) {
        const s = makeRichSession(i, 1);
        if (i === 2) s.messages[1].text = "Recovered-after-retry-token";
        tx.objectStore("session_meta").put({ id: s.id, title: s.title, createdAt: s.createdAt, updatedAt: s.updatedAt });
        tx.objectStore("session_messages").put({ sessionId: s.id, messages: s.messages });
      }
      tx.oncomplete = resolve;
    });
    const errEnv = buildSandbox({ localStorage: errLs, indexedDB: errIdb });
    await errEnv.api.initChatHistory();
    const errListEl = createMockElement("div");
    errEnv.api.setChatHistoryList(errListEl);
    errEnv.api.setSearchQuery("Recovered-after-retry-token");

    errIdb._cfg.failNextReadTx = true;
    await errEnv.api.chatHistoryStore.ensureSearchIndexBackfill(() => errEnv.api.renderChatHistorySidebar());
    errEnv.api.renderChatHistorySidebar();
    assert(errEnv.api.chatHistoryStore.getSearchBackfillState().status === "error", "Read failure must put backfill into error state");
    const errBanner = errListEl.children.find((c) => c.className === "chat-history-search-error");
    assert(errBanner && errBanner.getAttribute("role") === "alert", "Backfill error must render accessible role=alert notice");
    assert(!errListEl.children.some((c) => c.className === "chat-history-empty"), "Backfill error must not silently show 'No matching conversations'");

    // Retry succeeds
    await errEnv.api.chatHistoryStore.ensureSearchIndexBackfill(() => errEnv.api.renderChatHistorySidebar(), { forceRetry: true });
    assert(errEnv.api.chatHistoryStore.getSearchBackfillState().status === "done", "Force retry must complete indexing");
    const errS2 = errEnv.api.getState().chatSessions.find((s) => s.id === "session_2");
    assert(errEnv.api.matchesChatSearch(errS2, "Recovered-after-retry-token"), "Retry must make older session searchable");

    // 13e. Fallback mode (no IndexedDB) supports unloaded body search identically
    const fbSessions = [makeRichSession(0, 1), makeRichSession(1, 1)];
    fbSessions[1].messages[1].text = "Fallback-mode-digest-token";
    const fbLs = createMockLocalStorage({
      pai_chat_sessions: JSON.stringify(fbSessions),
      pai_active_chat_session_id: "session_0",
    });
    const fbEnv = buildSandbox({ localStorage: fbLs, indexedDB: undefined });
    await fbEnv.api.initChatHistory();
    const fbS1 = fbEnv.api.getState().chatSessions.find((s) => s.id === "session_1");
    assert(fbS1._messagesLoaded === false && fbS1.messages === null, "Fallback inactive session starts unloaded");
    assert(fbEnv.api.matchesChatSearch(fbS1, "Fallback-mode-digest-token"), "Fallback unloaded session matches body query via searchText");

    results.search_digest_and_lazy_backfill = "ok";
  }

  console.log(JSON.stringify(results, null, 2));
}

runAll().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class TestChatHistoryIndexedDB(unittest.TestCase):
    """Regression guards and functional tests for IndexedDB chat history storage."""

    def test_no_monolithic_localstorage_serialization_regression(self):
        """Regression test: fail if saveChatSessions reverts to full-array localStorage serialization."""
        app_js = read_desktop_ui_js()
        # Must never write pai_chat_sessions back to localStorage
        self.assertIsNone(
            re.search(r'localStorage\.setItem\(\s*["\']pai_chat_sessions["\']', app_js),
            "Regression detected: localStorage.setItem('pai_chat_sessions', ...) found in desktop/ui/app.js",
        )
        self.assertIsNone(
            re.search(r"localStorage\.setItem\(\s*LEGACY_CHAT_SESSIONS_KEY", app_js),
            "Regression detected: localStorage.setItem(LEGACY_CHAT_SESSIONS_KEY, ...) found in desktop/ui/app.js",
        )

        # Verify IndexedDB schema and lifecycle hooks are present
        self.assertIn('const CHAT_DB_NAME = "hugur_chat_db"', app_js)
        self.assertIn('const CHAT_STORE_META = "session_meta"', app_js)
        self.assertIn('const CHAT_STORE_MESSAGES = "session_messages"', app_js)
        self.assertIn("const CHAT_SAVE_DEBOUNCE_MS = 250", app_js)
        self.assertIn('window.addEventListener("pagehide"', app_js)
        self.assertIn('window.addEventListener("beforeunload"', app_js)
        self.assertIn("showToast(`Chat history ${action} failed:", app_js)

        # Ensure saveChatSessions delegates to dirty-session store and no bare calls exist
        m = re.search(r"function saveChatSessions\([^)]*\)\s*\{([\s\S]*?)\n\}", app_js)
        self.assertIsNotNone(m, "saveChatSessions function not found")
        body = m.group(1)
        self.assertIn("chatHistoryStore.markDirty", body)
        self.assertNotIn("JSON.stringify(chatSessions)", body)
        self.assertIsNone(
            re.search(r"\bsaveChatSessions\(\s*\)", app_js),
            "Regression detected: bare saveChatSessions() call without explicit sessionId found in desktop/ui/app.js",
        )
        self.assertIn("pinned: Boolean(session.pinned)", app_js)
        self.assertIn("titleEdited: Boolean(session.titleEdited)", app_js)

    def test_no_new_static_js_files_in_desktop_ui(self):
        """Constraint: keep all new storage logic inside desktop/ui/app.js without adding static JS files."""
        ui_dir = REPO_ROOT / "desktop" / "ui"
        js_files = sorted(p.name for p in ui_dir.glob("*.js"))
        self.assertIn("app.js", js_files)
        self.assertNotIn("chat_db.js", js_files)
        self.assertNotIn("chat_storage.js", js_files)
        self.assertNotIn("indexeddb.js", js_files)

    def test_indexeddb_storage_lifecycle_and_benchmarks(self):
        """Run full behavioral suite and before/after benchmarks in Node against extracted app.js logic."""
        node_bin = _find_node()
        if not node_bin:
            self.skipTest("node binary not available in PATH")

        with tempfile.TemporaryDirectory(prefix="hugur_idb_test_") as tmpdir:
            harness_path = Path(tmpdir) / "chat_history_indexeddb_harness.cjs"
            harness_path.write_text(_NODE_HARNESS, encoding="utf-8")
            cmd = [node_bin, str(harness_path), str(APP_JS_PATH)]
            self.assertLess(
                len(subprocess.list2cmdline(cmd)),
                32767,
                "Node command line must stay under Windows CreateProcessW 32,767-char limit",
            )
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node IndexedDB harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["legacy_migration"], "ok")
        self.assertEqual(data["failed_migration_preserves_legacy"], "ok")
        self.assertEqual(data["hydration_lazy_debounce_lifecycle"], "ok")
        self.assertEqual(data["indexeddb_unavailable_fallback"], "ok")
        self.assertEqual(data["inactive_session_pin_rename_cancel_reload"], "ok")
        self.assertEqual(data["fallback_delete_clear_reload"], "ok")
        self.assertEqual(data["failed_migration_delete_clear_reload"], "ok")
        self.assertEqual(data["inflight_write_delete_clear_guard"], "ok")
        self.assertEqual(data["legacy_cleanup_remove_failure_retains_tombstones"], "ok")
        self.assertEqual(data["search_digest_and_lazy_backfill"], "ok")

        # Verify benchmark assertions at 50 and 100 sessions
        b50 = data["benchmarks"]["50"]
        b100 = data["benchmarks"]["100"]
        self.assertLess(b50["new_3x_turn_main_thread_ms"], 2.0)
        self.assertLess(b100["new_3x_turn_main_thread_ms"], 2.0)
        self.assertGreater(b50["legacy_3x_turn_ms"], b50["new_3x_turn_main_thread_ms"])
        self.assertGreater(
            b100["legacy_3x_turn_ms"], b100["new_3x_turn_main_thread_ms"]
        )


if __name__ == "__main__":
    unittest.main()
