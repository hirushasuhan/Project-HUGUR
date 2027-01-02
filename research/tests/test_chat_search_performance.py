"""Regression tests and repeatable benchmark for debounced chat search,
cached normalized digests, bounded backfill listeners, and batched sidebar DOM inserts.

Executes real `desktop/ui/app.js` logic inside Node.js `vm` to verify:
1. Repeatable 200-session benchmark (20 messages x 4KB base64 each) runs
   search + snippet generation in under 5ms per keystroke.
2. Typing 10 keystrokes during a 160-session backfill keeps
   `searchBackfillListeners` bounded (<= 2) and eliminates multiplicative rebuilds.
3. Closing the command palette unsubscribes its backfill listener and cancels
   any pending debounced palette render.
4. Clearing sidebar search or pressing Escape cancels pending debounced renders
   and restores the unfiltered sidebar immediately, while clear-button visibility
   updates synchronously on input.
5. `getChatSearchSnippet` and `matchChatSearchWithSnippet` do not re-run the
   base64 regex on cached sessions, and cache invalidates on new message,
   message edit, and title rename.
6. `renderChatHistorySidebar` batches rows into a `DocumentFragment` before
   mounting and marks pre-accessible rows so `_a11yObserver` skips redundant queries.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

try:
    from research.tests._desktop_sources import get_combined_ui_js_path
except ImportError:
    try:
        from tests._desktop_sources import get_combined_ui_js_path
    except ImportError:
        from _desktop_sources import get_combined_ui_js_path
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_JS_PATH = get_combined_ui_js_path()

_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const { performance } = require("perf_hooks");

const appJsPath = process.argv[1];
const src = fs.readFileSync(appJsPath, "utf8");

function extractBlock(startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  if (startIdx === -1) throw new Error("Missing startMarker: " + startMarker);
  const endIdx = src.indexOf(endMarker, startIdx);
  if (endIdx === -1) throw new Error("Missing endMarker: " + endMarker);
  return src.slice(startIdx, endIdx);
}

function extractFunction(name) {
  const re = new RegExp(`^function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

const storageAndInitBlock = extractBlock(
  "// Chat History & Saved Conversation Sessions Engine (IndexedDB: hugur_chat_db)",
  "// ConversationDAG: Branch Drawer, Version Switcher & Non-Destructive Actions"
);
const clearSearchFn = extractFunction("clearChatHistorySearch");
const switchDeleteSaveBlock = extractBlock(
  "async function switchChatSession(id) {",
  "function showSystemNotification(title, body) {"
);
const chatHistoryUiBlock = extractBlock(
  "function getSessionSortTimestamp(session) {",
  "function setupChat() {"
);
const createRowFn = extractFunction("createChatHistoryItemElement");
const renderSidebarFn = extractFunction("renderChatHistorySidebar");
const paletteBlock = extractBlock(
  "let commandPaletteDebounceTimer = null;",
  "function renderShortcutsHelpModal()"
);
const setupPaletteFn = extractFunction("setupCommandPaletteAndShortcuts");

function createMockElement(tag = "div") {
  const listeners = new Map();
  const attrs = new Map();
  const classes = new Set();
  const el = {
    nodeType: 1,
    tagName: String(tag).toUpperCase(),
    id: "",
    value: "",
    textContent: "",
    innerHTML: "",
    children: [],
    dataset: {},
    style: {},
    className: "",
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) { classes.delete(name); return false; }
          classes.add(name); return true;
        }
        if (force) classes.add(name); else classes.delete(name);
        return Boolean(force);
      },
      contains(name) { return classes.has(name); },
    },
    appendChild(child) {
      if (child && child._isFragment) {
        for (const c of child.children) {
          el.children.push(c);
        }
        child.children = [];
        return child;
      }
      el.children.push(child);
      return child;
    },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    removeAttribute(k) { attrs.delete(k); },
    hasAttribute(k) { return attrs.has(k); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, eventObj = {}) {
      const fns = listeners.get(type) || [];
      for (const fn of fns) fn(eventObj);
    },
    focus() {},
    contains() { return false; },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return el._innerHTML || ""; },
    set(v) { el._innerHTML = String(v); if (v === "") el.children = []; },
  });
  return el;
}

function createMockIndexedDB(seedSessions = []) {
  const metaStore = new Map();
  const msgStore = new Map();
  for (const s of seedSessions) {
    metaStore.set(s.id, {
      id: s.id,
      title: s.title,
      createdAt: s.createdAt,
      updatedAt: s.updatedAt,
      pinned: false,
      titleEdited: false,
      searchText: s.searchText || "",
      searchIndexed: Boolean(s.searchIndexed),
      folderId: null,
    });
    msgStore.set(s.id, { sessionId: s.id, messages: s._rawMessages || [] });
  }
  const db = {
    objectStoreNames: { contains: (n) => n === "session_meta" || n === "session_messages" || n === "chat_folders" },
    createObjectStore: () => ({}),
    close() {},
    transaction(_names, _mode) {
      const tx = { oncomplete: null, onerror: null, onabort: null, error: null, _ops: [] };
      tx.objectStore = (name) => ({
        get(key) {
          const req = { onsuccess: null, onerror: null, result: undefined };
          tx._ops.push(() => {
            const store = name === "session_messages" ? msgStore : metaStore;
            req.result = store.get(key);
            if (req.onsuccess) req.onsuccess({ target: req });
          });
          return req;
        },
        put(rec) {
          const req = { onsuccess: null, onerror: null, result: null };
          tx._ops.push(() => {
            if (name === "session_messages") msgStore.set(rec.sessionId, rec);
            else metaStore.set(rec.id, rec);
            if (req.onsuccess) req.onsuccess({ target: req });
          });
          return req;
        },
        getAll() {
          const req = { onsuccess: null, onerror: null, result: [] };
          tx._ops.push(() => {
            const store = name === "session_messages" ? msgStore : metaStore;
            req.result = Array.from(store.values());
            if (req.onsuccess) req.onsuccess({ target: req });
          });
          return req;
        },
        delete() { return {}; },
        clear() { return {}; },
      });
      queueMicrotask(() => {
        for (const op of tx._ops) op();
        if (tx.oncomplete) tx.oncomplete({ target: tx });
      });
      return tx;
    },
  };
  return {
    open() {
      const req = { onsuccess: null, onerror: null, onupgradeneeded: null, result: db };
      queueMicrotask(() => {
        if (req.onsuccess) req.onsuccess({ target: req });
      });
      return req;
    },
  };
}

function createFakeClock({ minZeroDelayMs = 0 } = {}) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();

  async function flushMicrotasks() {
    for (let i = 0; i < 16; i++) {
      await Promise.resolve();
    }
  }

  function fakeSetTimeout(fn, ms = 0, ...args) {
    const id = nextId++;
    const rawDelay = Math.max(0, Number(ms) || 0);
    const delay = rawDelay === 0 ? minZeroDelayMs : rawDelay;
    timers.set(id, { id, due: now + delay, fn, args });
    return id;
  }

  function fakeClearTimeout(id) {
    timers.delete(id);
  }

  async function advance(ms) {
    const target = now + Math.max(0, Number(ms) || 0);
    await flushMicrotasks();
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.due <= target) {
          if (!earliest || t.due < earliest.due || (t.due === earliest.due && t.id < earliest.id)) {
            earliest = t;
          }
        }
      }
      if (!earliest) break;
      timers.delete(earliest.id);
      now = earliest.due;
      earliest.fn(...earliest.args);
      await flushMicrotasks();
    }
    now = target;
    await flushMicrotasks();
  }

  return {
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    advance,
    now: () => now,
  };
}

function buildHarnessEnv(seedSessions = [], options = {}) {
  const clock = options.clock || null;
  const byId = new Map();
  const chatHistoryList = createMockElement("div");
  const chatHistorySearchInput = createMockElement("input");
  const btnClearChatSearch = createMockElement("button");
  btnClearChatSearch.classList.add("hidden");
  const paletteModal = createMockElement("div");
  paletteModal.classList.add("hidden");
  const paletteInput = createMockElement("input");
  const paletteList = createMockElement("div");

  byId.set("chat-history-list", chatHistoryList);
  byId.set("chat-history-search", chatHistorySearchInput);
  byId.set("btn-clear-chat-search", btnClearChatSearch);
  byId.set("command-palette-modal", paletteModal);
  byId.set("command-palette-input", paletteInput);
  byId.set("command-palette-list", paletteList);

  let fragmentCreateCount = 0;
  let sidebarAppendCount = 0;
  const origAppend = chatHistoryList.appendChild.bind(chatHistoryList);
  chatHistoryList.appendChild = (child) => {
    sidebarAppendCount += 1;
    return origAppend(child);
  };

  const escapeHtml = (s) => String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

  const storageMap = new Map();
  const sandbox = {
    console,
    Date,
    Math,
    Number,
    String,
    Array,
    Boolean,
    Object,
    Map,
    Set,
    JSON,
    RegExp,
    Promise,
    Error,
    Event: class Event {},
    setTimeout: clock ? clock.setTimeout : setTimeout,
    clearTimeout: clock ? clock.clearTimeout : clearTimeout,
    queueMicrotask,
    performance,
    indexedDB: createMockIndexedDB(seedSessions),
    localStorage: {
      getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
      setItem: (k, v) => storageMap.set(k, String(v)),
      removeItem: (k) => storageMap.delete(k),
    },
    window: {
      innerWidth: 1280,
      addEventListener() {},
      HugurA11y: { announceStatus() {} },
    },
    document: {
      createElement: (tag) => createMockElement(tag),
      createDocumentFragment() {
        fragmentCreateCount += 1;
        return { nodeType: 11, _isFragment: true, children: [], appendChild(c) { this.children.push(c); return c; } };
      },
      getElementById: (id) => byId.get(id) || null,
      addEventListener() {},
      activeElement: null,
    },
    escapeHtml,
    renderAccessibleIconButtonHtml: ({ label, title, className, iconHtml }) =>
      `<button type="button" class="${className}" aria-label="${escapeHtml(label)}" title="${escapeHtml(title)}">${iconHtml}</button>`,
    chatSessions: [],
    chatFolders: [],
    activeSessionId: null,
    chatHistorySidebar: createMockElement("aside"),
    chatHistoryList,
    chatHistorySearchInput,
    btnClearChatSearch,
    btnToggleChatHistory: createMockElement("button"),
    btnNewChat: null,
    btnClearHistory: null,
    btnClearAllHistory: null,
    btnNewFolder: null,
    chatHistorySearchQuery: "",
    editingSessionId: null,
    activeRowExportMenu: null,
    activeRowExportRow: null,
    chatHeaderExportMenu: null,
    btnExportCurrentChat: null,
    lastSidebarClickId: null,
    lastSidebarClickAt: 0,
    currentChatTitle: null,
    chatInput: null,
    _paletteFlatItems: [],
    _paletteActiveIndex: 0,
    _paletteLastAnnouncedCount: null,
    _modalA11yController: null,
    _getActiveSessionId: () => sandbox.activeSessionId,
    _getChatSessions: () => sandbox.chatSessions,
    _getChatHistoryStore: () => sandbox.chatHistoryStore || null,
    _getModalA11yController: () => sandbox._modalA11yController,
    _paletteHooks: {
      getActiveSessionId: () => sandbox.activeSessionId,
      getChatSessions: () => sandbox.chatSessions,
      getChatHistoryStore: () => sandbox.chatHistoryStore || null,
      getModalA11yController: () => sandbox._modalA11yController,
      closeShortcutsHelpModal: () => sandbox.closeShortcutsHelpModal(),
      closeAllChatExportMenus: () => sandbox.closeAllChatExportMenus(),
      isSessionGenerating: () => sandbox.isSessionGenerating(),
      getChatDraft: () => sandbox.getChatDraft(),
      hasChatDraft: () => sandbox.hasChatDraft(),
    },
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
    closeShortcutsHelpModal() {},
    closeAllChatExportMenus() {},
    initBranchesDrawer() {},
    initDocumentsDrawer() {},
    loadSessionMessages() {},
    createNewChatSession() {},
    isSessionGenerating: () => false,
    announceChatHistorySearchStatus() {},
    showToast() {},
    setChatDraft() {},
    getChatDraft: () => "",
    hasChatDraft: () => false,
    buildCommandPaletteGroups(rawQuery) {
      const q = String(rawQuery || "").trim();
      const items = [];
      for (const s of sandbox.chatSessions) {
        if (!s || s.ephemeral) continue;
        const res = sandbox.matchChatSearchWithSnippet(s, q, 84);
        if (!q || res.matched) {
          items.push({ id: `chat:${s.id}`, label: s.title, sub: res.snippet, run() {} });
          if (items.length >= (q ? 12 : 5)) break;
        }
      }
      return items.length ? [{ title: "Saved Chats", items }] : [];
    },
  };

  const ctx = vm.createContext(sandbox);
  vm.runInContext(
    [
      storageAndInitBlock,
      clearSearchFn,
      switchDeleteSaveBlock,
      chatHistoryUiBlock,
      createRowFn,
      renderSidebarFn,
      paletteBlock,
      setupPaletteFn,
      "this.chatHistoryStore = chatHistoryStore;",
    ].join("\n\n"),
    ctx
  );

  return {
    ctx,
    els: { chatHistoryList, chatHistorySearchInput, btnClearChatSearch, paletteModal, paletteInput, paletteList },
    stats: () => ({ fragmentCreateCount, sidebarAppendCount }),
  };
}

async function runTests() {
  const report = {};

  // -------------------------------------------------------------------------
  // 1. Repeatable 200-session benchmark (20 messages x 4KB base64 each)
  // -------------------------------------------------------------------------
  {
    const env = buildHarnessEnv();
    const b64 = "A".repeat(4096);
    const sessions = [];
    for (let i = 0; i < 200; i++) {
      const messages = [];
      for (let j = 0; j < 20; j++) {
        messages.push({
          role: j % 2 === 0 ? "user" : "assistant",
          text: `Session ${i} message ${j} ![img](data:image/png;base64,${b64}) ` +
            (i % 25 === 0 && j === 15 ? "needle-benchmark-token-xyz context around match" : "ordinary conversation body text"),
        });
      }
      sessions.push({
        id: `bench_${i}`,
        title: `Conversation #${i}`,
        createdAt: "2026-01-01T00:00:00Z",
        updatedAt: "2026-01-01T00:00:00Z",
        pinned: false,
        messages,
        _messagesLoaded: true,
      });
    }
    env.ctx.chatSessions = sessions;

    // Warm caches once (as happens on load/save)
    for (const s of sessions) {
      env.ctx.getSessionSearchCache(s);
    }

    // Spy on base64 regex execution during repeated keystroke searches
    let base64RegexExecutions = 0;
    const origReplace = String.prototype.replace;
    String.prototype.replace = function (pattern, replacement) {
      if (pattern instanceof RegExp && pattern.source.includes("base64")) {
        base64RegexExecutions += 1;
      }
      return origReplace.call(this, pattern, replacement);
    };

    const queries = ["n", "ne", "nee", "need", "needl", "needle", "needle-", "needle-b", "needle-be", "needle-benchmark-token-xyz"];
    let totalMatches = 0;
    let lastSnippet = "";
    const t0 = performance.now();
    for (const q of queries) {
      let m = 0;
      for (const s of sessions) {
        const res = env.ctx.matchChatSearchWithSnippet(s, q, 76);
        if (res.matched) {
          m += 1;
          if (res.snippet) lastSnippet = res.snippet;
        }
      }
      // Also verify direct getChatSearchSnippet hits cache without running regex
      env.ctx.getChatSearchSnippet(sessions[0], q, 76);
      totalMatches = m;
    }
    const elapsedMs = performance.now() - t0;
    String.prototype.replace = origReplace;

    const avgMsPerKeystroke = elapsedMs / queries.length;
    report.benchmark200 = {
      sessions: 200,
      messagesPerSession: 20,
      queries: queries.length,
      totalMs: Number(elapsedMs.toFixed(3)),
      avgMsPerKeystroke: Number(avgMsPerKeystroke.toFixed(3)),
      base64RegexExecutions,
      totalMatches,
      sampleSnippet: lastSnippet,
    };

    if (base64RegexExecutions !== 0) {
      throw new Error(`Expected 0 base64 regex executions on cached sessions, got ${base64RegexExecutions}`);
    }
    if (avgMsPerKeystroke >= 5.0) {
      throw new Error(`200-session search+snippet took ${avgMsPerKeystroke.toFixed(2)}ms/keystroke (limit: < 5ms)`);
    }
    if (totalMatches !== 8 || !lastSnippet.includes("needle-benchmark-token-xyz")) {
      throw new Error(`Unexpected benchmark match count (${totalMatches}) or snippet (${lastSnippet})`);
    }

    // Verify cache invalidation on new message, message edit, and title rename
    const s0 = sessions[0];
    s0.messages.push({ role: "user", text: "brand-new-invalidation-token" });
    env.ctx.saveChatSessions(s0.id);
    if (!env.ctx.matchesChatSearch(s0, "brand-new-invalidation-token")) {
      throw new Error("Cache failed to invalidate after new message + saveChatSessions");
    }
    s0.messages[s0.messages.length - 1].text = "edited-message-token-999";
    env.ctx.saveChatSessions(s0.id);
    if (!env.ctx.matchesChatSearch(s0, "edited-message-token-999")) {
      throw new Error("Cache failed to invalidate after message edit + saveChatSessions");
    }
    env.ctx.renameChatSession(s0.id, "Renamed Quantum Audit");
    if (!env.ctx.matchesChatSearch(s0, "quantum audit")) {
      throw new Error("Cache failed to invalidate after renameChatSession");
    }
  }

  // -------------------------------------------------------------------------
  // 2. 10 keystrokes during 160-session backfill: bounded listeners & rebuilds
  // -------------------------------------------------------------------------
  {
    const seed = [];
    for (let i = 0; i < 160; i++) {
      seed.push({
        id: `bf_${i}`,
        title: `Legacy Chat ${i}`,
        createdAt: "2026-01-01T00:00:00Z",
        updatedAt: "2026-01-01T00:00:00Z",
        searchText: "",
        searchIndexed: false,
        _rawMessages: [{ role: "user", text: i === 155 ? "target-backfill-phrase found here" : `Legacy body ${i}` }],
      });
    }
    const clock = createFakeClock({ minZeroDelayMs: 0 });
    const env = buildHarnessEnv(seed, { clock });
    await env.ctx.initChatHistory();
    env.ctx.setupCommandPaletteAndShortcuts();

    // Ensure all 160 sessions start unindexed for backfill verification
    env.ctx.chatSessions = seed.map((s) => ({
      id: s.id,
      title: s.title,
      createdAt: s.createdAt,
      updatedAt: s.updatedAt,
      pinned: false,
      messages: null,
      _messagesLoaded: false,
      searchText: "",
      searchIndexed: false,
    }));

    let sidebarRebuildCount = 0;
    const origRenderSidebar = env.ctx.renderChatHistorySidebar;
    env.ctx.renderChatHistorySidebar = function (opts) {
      sidebarRebuildCount += 1;
      return origRenderSidebar.call(this, opts);
    };

    let paletteRenderCount = 0;
    const origRenderPalette = env.ctx.renderCommandPalette;
    env.ctx.renderCommandPalette = function (q, opts) {
      paletteRenderCount += 1;
      return origRenderPalette.call(this, q, opts);
    };

    // Simulate 10 rapid keystrokes in sidebar search (spaced 20ms apart < 135ms debounce)
    const typed = "target-bac";
    let maxListenersDuringSidebar = 0;
    for (let i = 1; i <= typed.length; i++) {
      env.els.chatHistorySearchInput.value = typed.slice(0, i);
      env.els.chatHistorySearchInput.dispatch("input");
      // Clear button must become visible immediately on first keystroke
      if (env.els.btnClearChatSearch.classList.contains("hidden")) {
        throw new Error("Clear button did not become visible immediately on input");
      }
      maxListenersDuringSidebar = Math.max(
        maxListenersDuringSidebar,
        env.ctx.chatHistoryStore.getSearchBackfillListenerCount()
      );
      if (i < typed.length) {
        await clock.advance(20);
      }
    }
    const rebuildsDuringTyping = sidebarRebuildCount;
    if (rebuildsDuringTyping !== 0) {
      throw new Error(`Expected 0 sidebar rebuilds during 10 rapid keystrokes before debounce, got ${rebuildsDuringTyping}`);
    }

    // Advance past 135ms debounce + complete 160-session backfill
    await clock.advance(500);
    maxListenersDuringSidebar = Math.max(
      maxListenersDuringSidebar,
      env.ctx.chatHistoryStore.getSearchBackfillListenerCount()
    );
    const rebuildsAfterFirstBackfill = sidebarRebuildCount;
    if (rebuildsAfterFirstBackfill !== 2) {
      throw new Error(`Expected exactly 2 sidebar rebuilds for start+done (no duplicate sync start render), got ${rebuildsAfterFirstBackfill}`);
    }

    // Also open command palette and type 10 keystrokes during a fresh backfill
    for (const s of env.ctx.chatSessions) {
      s.searchIndexed = false;
      s.searchText = "";
    }
    env.ctx.openCommandPalette();
    paletteRenderCount = 0;
    let maxListenersWithPalette = 0;
    for (let i = 1; i <= typed.length; i++) {
      env.els.paletteInput.value = typed.slice(0, i);
      env.els.paletteInput.dispatch("input");
      maxListenersWithPalette = Math.max(
        maxListenersWithPalette,
        env.ctx.chatHistoryStore.getSearchBackfillListenerCount()
      );
      if (i < typed.length) {
        await clock.advance(15);
      }
    }
    if (paletteRenderCount !== 0) {
      throw new Error(`Expected 0 command palette renders during rapid typing before debounce, got ${paletteRenderCount}`);
    }
    await clock.advance(500);
    maxListenersWithPalette = Math.max(
      maxListenersWithPalette,
      env.ctx.chatHistoryStore.getSearchBackfillListenerCount()
    );
    if (paletteRenderCount !== 2) {
      throw new Error(`Expected exactly 2 command palette renders for start+done (no re-entrant double render), got ${paletteRenderCount}`);
    }

    const listenersBeforeClose = env.ctx.chatHistoryStore.getSearchBackfillListenerCount();
    env.ctx.closeCommandPalette();
    const listenersAfterPaletteClose = env.ctx.chatHistoryStore.getSearchBackfillListenerCount();
    env.ctx.clearChatHistorySearch();
    const listenersAfterSidebarClear = env.ctx.chatHistoryStore.getSearchBackfillListenerCount();

    // Verify backspacing sidebar search input to empty also unsubscribes listener
    for (const s of env.ctx.chatSessions) {
      s.searchIndexed = false;
      s.searchText = "";
    }
    env.els.chatHistorySearchInput.value = "target";
    env.els.chatHistorySearchInput.dispatch("input");
    await clock.advance(200);
    if (env.ctx.chatHistoryStore.getSearchBackfillListenerCount() !== 1) {
      throw new Error("Expected 1 sidebar backfill listener after search backfill");
    }
    env.els.chatHistorySearchInput.value = "";
    env.els.chatHistorySearchInput.dispatch("input");
    const listenersAfterBackspaceEmpty = env.ctx.chatHistoryStore.getSearchBackfillListenerCount();
    if (listenersAfterBackspaceEmpty !== 0) {
      throw new Error(`Expected 0 listeners after backspacing search to empty, got ${listenersAfterBackspaceEmpty}`);
    }

    // Verify progress coalescing under simulated Windows 15ms timer granularity (20 batches x 15ms = 300ms)
    const winClock = createFakeClock({ minZeroDelayMs: 15 });
    const winEnv = buildHarnessEnv(seed, { clock: winClock });
    await winEnv.ctx.initChatHistory();
    winEnv.ctx.chatSessions = seed.map((s) => ({
      id: s.id,
      title: s.title,
      createdAt: s.createdAt,
      updatedAt: s.updatedAt,
      pinned: false,
      messages: null,
      _messagesLoaded: false,
      searchText: "",
      searchIndexed: false,
    }));
    let slowIoSidebarRebuilds = 0;
    const origWinRender = winEnv.ctx.renderChatHistorySidebar;
    winEnv.ctx.renderChatHistorySidebar = function (opts) {
      slowIoSidebarRebuilds += 1;
      return origWinRender.call(this, opts);
    };
    for (let i = 1; i <= typed.length; i++) {
      winEnv.els.chatHistorySearchInput.value = typed.slice(0, i);
      winEnv.els.chatHistorySearchInput.dispatch("input");
      if (i < typed.length) {
        await winClock.advance(20);
      }
    }
    await winClock.advance(600);
    if (slowIoSidebarRebuilds > 8) {
      throw new Error(`Coalesced slow-IO (15ms/batch) 160-session backfill exceeded bound 8: ${slowIoSidebarRebuilds}`);
    }

    report.backfill = {
      maxListenersDuringSidebar,
      maxListenersWithPalette,
      listenersBeforeClose,
      listenersAfterPaletteClose,
      listenersAfterSidebarClear,
      listenersAfterBackspaceEmpty,
      rebuildsDuringTyping,
      rebuildsAfterFirstBackfill,
      paletteRenderCount,
      sidebarRebuildCount,
      slowIoSidebarRebuilds,
    };

    if (maxListenersDuringSidebar > 1) {
      throw new Error(`Sidebar backfill listeners leaked: ${maxListenersDuringSidebar}`);
    }
    if (maxListenersWithPalette > 2) {
      throw new Error(`Combined backfill listeners exceeded bound 2: ${maxListenersWithPalette}`);
    }
    if (listenersAfterPaletteClose >= listenersBeforeClose && listenersBeforeClose > 0) {
      throw new Error(`Closing command palette did not unsubscribe its listener (before=${listenersBeforeClose}, after=${listenersAfterPaletteClose})`);
    }
    if (listenersAfterSidebarClear !== 0) {
      throw new Error(`Expected 0 listeners after closing palette and clearing sidebar search, got ${listenersAfterSidebarClear}`);
    }
    if (sidebarRebuildCount > 10) {
      throw new Error(`Too many sidebar rebuilds during 10-keystroke 160-session backfill: ${sidebarRebuildCount}`);
    }
  }

  // -------------------------------------------------------------------------
  // 3. Clear / Escape cancels pending debounce & restores immediately + DocumentFragment
  // -------------------------------------------------------------------------
  {
    const clock = createFakeClock({ minZeroDelayMs: 0 });
    const env = buildHarnessEnv([], { clock });
    await env.ctx.initChatHistory();
    env.ctx.chatSessions = [
      { id: "c1", title: "Alpha Chat", createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", messages: [{ role: "user", text: "hello alpha" }], _messagesLoaded: true },
      { id: "c2", title: "Beta Chat", createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", messages: [{ role: "user", text: "hello beta" }], _messagesLoaded: true },
    ];

    let renderCalls = 0;
    const origRender = env.ctx.renderChatHistorySidebar;
    env.ctx.renderChatHistorySidebar = function (opts) {
      renderCalls += 1;
      return origRender.call(this, opts);
    };

    // Type query (schedules debounce) then immediately press Escape before debounce fires
    env.els.chatHistorySearchInput.value = "Alpha";
    env.els.chatHistorySearchInput.dispatch("input");
    if (renderCalls !== 0) {
      throw new Error(`Expected 0 synchronous renders before debounce, got ${renderCalls}`);
    }
    env.els.chatHistorySearchInput.dispatch("keydown", {
      key: "Escape",
      preventDefault() {},
      stopPropagation() {},
    });
    if (renderCalls !== 1) {
      throw new Error(`Expected 1 immediate render on Escape clear, got ${renderCalls}`);
    }
    if (env.els.chatHistorySearchInput.value !== "" || env.els.chatHistoryList.children.length !== 2) {
      throw new Error("Escape did not immediately restore unfiltered sidebar");
    }

    // Verify rows are marked a11yEnhanced and mounted via DocumentFragment
    const stats = env.stats();
    const allEnhanced = env.els.chatHistoryList.children.every(
      (child) => child && child.dataset && child.dataset.a11yEnhanced === "true"
    );
    if (!allEnhanced) {
      throw new Error("Sidebar rows were not marked dataset.a11yEnhanced = 'true'");
    }
    if (stats.fragmentCreateCount < 1 || stats.sidebarAppendCount !== 1) {
      throw new Error(`Expected batched DocumentFragment mount (fragments=${stats.fragmentCreateCount}, appends=${stats.sidebarAppendCount})`);
    }

    // Advance past debounce window to ensure cancelled timer never fires
    await clock.advance(250);
    if (renderCalls !== 1) {
      throw new Error(`Cancelled debounce timer still fired! renderCalls=${renderCalls}`);
    }
    report.cancelAndFragment = { renderCalls, ...stats, allEnhanced };
  }

  process.stdout.write(JSON.stringify(report, null, 2));
}

runTests().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class TestChatSearchPerformance(unittest.TestCase):
    def test_debounced_search_cached_digests_and_bounded_listeners(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in this environment")
        proc = subprocess.run(
            [node, "-e", _NODE_HARNESS, str(APP_JS_PATH)],
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(
                f"Node search performance harness failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        report = json.loads(proc.stdout)
        bench = report["benchmark200"]
        self.assertEqual(bench["base64RegexExecutions"], 0)
        self.assertLess(bench["avgMsPerKeystroke"], 5.0)
        self.assertEqual(bench["totalMatches"], 8)

        bf = report["backfill"]
        self.assertLessEqual(bf["maxListenersDuringSidebar"], 1)
        self.assertLessEqual(bf["maxListenersWithPalette"], 2)
        self.assertEqual(bf["listenersAfterSidebarClear"], 0)
        self.assertEqual(bf["listenersAfterBackspaceEmpty"], 0)
        self.assertEqual(bf["rebuildsDuringTyping"], 0)
        self.assertEqual(bf["rebuildsAfterFirstBackfill"], 2)
        self.assertEqual(bf["paletteRenderCount"], 2)
        self.assertLessEqual(bf["sidebarRebuildCount"], 10)
        self.assertLessEqual(bf["slowIoSidebarRebuilds"], 8)

        cf = report["cancelAndFragment"]
        self.assertEqual(cf["renderCalls"], 1)
        self.assertTrue(cf["allEnhanced"])
        self.assertGreaterEqual(cf["fragmentCreateCount"], 1)


if __name__ == "__main__":
    unittest.main()
