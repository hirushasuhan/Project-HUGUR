"""Unit, negative-control, and Playwright E2E tests for nested IndexedDB chat folders.

Covers:
1. IndexedDB v1 -> v2 upgrade preserving all v1 sessions, pinned states, and messages with folderId: null.
2. Folder CRUD (create, rename, collapse/expand, nest up to 5 levels, delete) persisted across reloads.
3. Cycle prevention (self-parenting, moving into descendant) and 5-level depth cap negative controls.
4. Inherited folder defaults (system prompt, inference params, RAG collections) and per-session override precedence.
5. Safe non-destructive folder deletion (reparenting contained chats and subfolders to parent or Saved Chats).
6. Version 2 full JSON export and per-folder subtree JSON export.
7. XSS escaping of untrusted folder names in rendered sidebar DOM.
8. Real browser E2E verification (Playwright + bridge_server.py + real Chromium IndexedDB).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
APP_JS_PATH = REPO_ROOT / "desktop" / "ui" / "app.js"
BRIDGE_SCRIPT = REPO_ROOT / "desktop" / "bridge_server.py"
PLAYWRIGHT_SKIP_REASON = (
    "Playwright browser tests run in Desktop CI "
    "(set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed)"
)

_NODE_FOLDERS_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const appJsPath = process.argv[2];
const src = fs.readFileSync(appJsPath, "utf8");

function extractBlock(startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  if (startIdx === -1) throw new Error("Missing startMarker: " + startMarker);
  const endIdx = src.indexOf(endMarker, startIdx);
  if (endIdx === -1) throw new Error("Missing endMarker: " + endMarker);
  return src.slice(startIdx, endIdx);
}

const inferenceBlock = extractBlock(
  "const STRUCTURED_OUTPUT_TEMPLATES = Object.freeze({",
  "function syncParamsInspectorFromSession(session) {"
);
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
const chatHistoryUiBlock = extractBlock(
  "function getSessionSortTimestamp(session) {",
  "function setupChat() {"
);

function createVersionedMockIndexedDB() {
  const databases = new Map();
  const clone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));

  function makeDbObj(dbState) {
    return {
      name: dbState.name,
      version: dbState.version,
      objectStoreNames: {
        contains(s) {
          return dbState.stores.has(s);
        },
      },
      createObjectStore(storeName, opts) {
        if (!dbState.stores.has(storeName)) {
          dbState.stores.set(storeName, {
            keyPath: (opts && opts.keyPath) || "id",
            data: new Map(),
          });
        }
        return dbState.stores.get(storeName);
      },
      close() {},
      transaction(storeNames, mode) {
        const tx = {
          oncomplete: null,
          onerror: null,
          onabort: null,
          error: null,
          _ops: [],
          objectStore(storeName) {
            const st = dbState.stores.get(storeName);
            if (!st) throw new Error("Missing object store: " + storeName);
            return {
              put(record) {
                const req = { onsuccess: null, onerror: null, result: null };
                tx._ops.push(() => {
                  const key = record[st.keyPath];
                  st.data.set(key, clone(record));
                  req.result = key;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              get(key) {
                const req = { onsuccess: null, onerror: null, result: null };
                tx._ops.push(() => {
                  req.result = st.data.has(key) ? clone(st.data.get(key)) : undefined;
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              getAll() {
                const req = { onsuccess: null, onerror: null, result: null };
                tx._ops.push(() => {
                  req.result = Array.from(st.data.values()).map(clone);
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              delete(key) {
                const req = { onsuccess: null, onerror: null };
                tx._ops.push(() => {
                  st.data.delete(key);
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
              clear() {
                const req = { onsuccess: null, onerror: null };
                tx._ops.push(() => {
                  st.data.clear();
                  if (req.onsuccess) req.onsuccess({ target: req });
                });
                return req;
              },
            };
          },
        };
        queueMicrotask(() => {
          try {
            for (const op of tx._ops) op();
            if (tx.oncomplete) tx.oncomplete({ target: tx });
          } catch (err) {
            tx.error = err;
            if (tx.onerror) tx.onerror({ target: tx });
          }
        });
        return tx;
      },
    };
  }

  return {
    _databases: databases,
    seedV1(name, metas, messagesBySession) {
      const stores = new Map();
      const metaMap = new Map();
      for (const m of metas) metaMap.set(m.id, clone(m));
      const msgMap = new Map();
      for (const [sid, msgs] of Object.entries(messagesBySession)) {
        msgMap.set(sid, { sessionId: sid, messages: clone(msgs) });
      }
      stores.set("session_meta", { keyPath: "id", data: metaMap });
      stores.set("session_messages", { keyPath: "sessionId", data: msgMap });
      databases.set(name, { name, version: 1, stores });
    },
    open(name, version = 1) {
      const req = { onupgradeneeded: null, onsuccess: null, onerror: null, onblocked: null, result: null };
      queueMicrotask(() => {
        let dbState = databases.get(name);
        const oldVersion = dbState ? dbState.version : 0;
        if (!dbState) {
          dbState = { name, version, stores: new Map() };
          databases.set(name, dbState);
        }
        const dbObj = makeDbObj(dbState);
        req.result = dbObj;
        if (version > oldVersion && req.onupgradeneeded) {
          dbState.version = version;
          dbObj.version = version;
          req.onupgradeneeded({ target: req, oldVersion, newVersion: version });
        }
        if (req.onsuccess) req.onsuccess({ target: req });
      });
      return req;
    },
  };
}

function createMockElement(tag = "div", docRef = null) {
  const attrs = {};
  const classes = new Set();
  const children = [];
  const listeners = {};
  let _className = "";
  const el = {
    tagName: String(tag).toUpperCase(),
    get className() { return _className; },
    set className(v) {
      _className = String(v || "");
      classes.clear();
      for (const c of _className.split(/\s+/).filter(Boolean)) classes.add(c);
    },
    textContent: "",
    innerHTML: "",
    value: "",
    title: "",
    disabled: false,
    draggable: false,
    dataset: {},
    style: {},
    children,
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, f) { const n = f === undefined ? !classes.has(c) : Boolean(f); n ? classes.add(c) : classes.delete(c); return n; },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    async dispatchEvent(ev) {
      const e = ev && typeof ev === "object" ? ev : { type: String(ev) };
      if (!e.target) e.target = el;
      if (!e.preventDefault) e.preventDefault = () => {};
      if (!e.stopPropagation) e.stopPropagation = () => {};
      for (const fn of (listeners[e.type] || [])) {
        await fn(e);
      }
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (sel.startsWith(".") && cur.classList.contains(sel.slice(1))) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    appendChild(child) {
      child.parentElement = el;
      children.push(child);
      return child;
    },
    remove() {
      if (el.parentElement) {
        const idx = el.parentElement.children.indexOf(el);
        if (idx >= 0) el.parentElement.children.splice(idx, 1);
        el.parentElement = null;
      }
    },
    querySelector(sel) {
      return el.querySelectorAll(sel)[0] || null;
    },
    querySelectorAll(sel) {
      const results = [];
      const matches = (node) => {
        if (sel === ".chat-folder-menu-item") {
          return node.classList.contains("chat-folder-menu-item");
        }
        if (sel === ".chat-folder-menu-item:not([disabled])") {
          return node.classList.contains("chat-folder-menu-item") && !node.disabled;
        }
        if (sel === '.chat-folder-menu-item[aria-checked="true"]:not([disabled])') {
          return (
            node.classList.contains("chat-folder-menu-item") &&
            node.getAttribute("aria-checked") === "true" &&
            !node.disabled
          );
        }
        const treeMatch = sel.match(/^\.chat-folder-select-btn\[data-tree-id="([^"]+)"\]$/);
        if (treeMatch) {
          return (
            node.classList.contains("chat-folder-select-btn") &&
            node.getAttribute("data-tree-id") === treeMatch[1]
          );
        }
        return false;
      };
      const walk = (node) => {
        for (const ch of node.children) {
          if (matches(ch)) results.push(ch);
          walk(ch);
        }
      };
      walk(el);
      if (results.length === 0) {
        const treeMatch = sel.match(/^\.chat-folder-select-btn\[data-tree-id="([^"]+)"\]$/);
        if (treeMatch && String(el.innerHTML || "").includes(`data-tree-id="${treeMatch[1]}"`)) {
          const synth = createMockElement("button", docRef);
          synth.className = "chat-folder-select-btn";
          synth.setAttribute("data-tree-id", treeMatch[1]);
          results.push(synth);
        } else if (treeMatch) {
          const walkHtml = (node) => {
            for (const ch of node.children) {
              if (String(ch.innerHTML || "").includes(`data-tree-id="${treeMatch[1]}"`)) {
                const synth = createMockElement("button", docRef);
                synth.className = "chat-folder-select-btn";
                synth.setAttribute("data-tree-id", treeMatch[1]);
                results.push(synth);
                return;
              }
              walkHtml(ch);
            }
          };
          walkHtml(el);
        }
      }
      return results;
    },
    contains(other) {
      if (other === el) return true;
      return children.some((c) => c.contains(other));
    },
    getBoundingClientRect() {
      return { left: 10, top: 10, bottom: 34, right: 34, width: 24, height: 24 };
    },
    focus() {
      if (docRef) docRef.activeElement = el;
    },
    select() {},
    click() {},
  };
  Object.defineProperty(el, "parentElement", {
    value: null,
    writable: true,
    enumerable: false,
  });
  return el;
}

function buildSandbox(indexedDB) {
  const lsMap = new Map();
  const localStorage = {
    getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
    setItem: (k, v) => { lsMap.set(k, String(v)); },
    removeItem: (k) => { lsMap.delete(k); },
  };
  const toasts = [];
  const announcements = [];
  const docRef = {
    activeElement: null,
    body: null,
    addEventListener: () => {},
    createElement: null,
    getElementById: () => null,
    querySelector: (sel) => chatHistoryList.querySelector(sel),
  };
  docRef.createElement = (t) => createMockElement(t, docRef);
  docRef.body = createMockElement("body", docRef);
  const chatHistoryList = createMockElement("div", docRef);
  const messagesList = createMockElement("div", docRef);
  const sandbox = {
    console: { warn: () => {}, log: () => {}, error: () => {} },
    setTimeout,
    clearTimeout,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    Map,
    Set,
    Promise,
    Error,
    RegExp,
    parseInt,
    localStorage,
    indexedDB,
    API_BASE: "http://127.0.0.1:8765",
    fetch: () => Promise.resolve({ ok: true, json: async () => ({}) }),
    window: {
      innerWidth: 1280,
      innerHeight: 800,
      addEventListener: () => {},
      HugurA11y: {
        announceStatus: (msg, opts) => announcements.push({ msg, opts }),
      },
    },
    document: docRef,
    URL: { createObjectURL: () => "blob:mock", revokeObjectURL: () => {} },
    Blob: class { constructor(p) { this.content = p.join(""); } },
    chatSessions: [],
    activeSessionId: null,
    editingSessionId: null,
    chatHistory: [],
    chatHistorySearchQuery: "",
    CHAT_SEARCH_DIGEST_MAX_CHARS: 16384,
    DEFAULT_STRUCTURED_OUTPUT_STATE: Object.freeze({
      enabled: false,
      mode: "json_schema",
      name: "response_schema",
      template: "entity_extraction",
      schema_text: "{}",
    }),
    normalizeStructuredOutputState: (raw) =>
      raw && typeof raw === "object" ? { ...raw } : { enabled: false },
    buildSessionSearchText: (msgs) =>
      Array.isArray(msgs)
        ? msgs.map((m) => (m && typeof m.text === "string" ? m.text : "")).join(" ").trim()
        : "",
    activeRagCollectionIds: [],
    ragCollections: [],
    activeRowExportMenu: null,
    activeRowExportRow: null,
    lastSidebarClickId: null,
    lastSidebarClickAt: 0,
    chatHistorySidebar: createMockElement("aside"),
    chatHistoryList,
    chatHistorySearchInput: null,
    btnClearChatSearch: null,
    btnNewChat: null,
    btnClearAllHistory: null,
    btnToggleChatHistory: null,
    btnExportAllHistory: null,
    btnExportCurrentChat: null,
    chatHeaderExportMenu: null,
    currentChatTitle: createMockElement("span"),
    chatSessionIndicator: null,
    chatInput: null,
    messagesList,
    activeChatJobs: new Map(),
    initBranchesDrawer: () => {},
    initDocumentsDrawer: () => {},
    loadSessionMessages: () => {},
    setSendButtonState: () => {},
    syncSendButtonForActiveSession: () => {},
    resetActiveDagState: () => {},
    saveActiveRagCollections: () => {},
    renderRagCollectionsList: () => {},
    renderChatAttachmentsTray: () => {},
    isSessionGenerating: () => false,
    renderAccessibleIconButtonHtml: ({ label, title, className, iconHtml }) =>
      `<button type="button" class="${className}" title="${title}" aria-label="${label}">${iconHtml}</button>`,
    escapeHtml: (str) =>
      String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;"),
    showToast: (msg, type) => toasts.push({ msg, type }),
    toasts,
    announcements,
    docRef,
    showPaiConfirm: async () => true,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  const combined = [
    inferenceBlock,
    storageAndInitBlock,
    createSessionBlock,
    switchDeleteSaveBlock,
    chatHistoryUiBlock,
    `globalThis.__api = {
      CHAT_DB_VERSION,
      MAX_FOLDER_DEPTH,
      chatHistoryStore,
      initChatHistory,
      createChatFolder,
      renameChatFolder,
      toggleFolderExpanded,
      moveFolderToParent,
      moveChatSessionToFolder,
      deleteChatFolder,
      createNewChatSessionInFolder,
      canMoveFolderToParent,
      getFolderDepth,
      getEffectiveFolderDefaults,
      resolveSessionInferenceParams,
      formatAllSessionsAsJson,
      formatFolderAsJson,
      renderChatHistorySidebar,
      openFolderActionsMenu,
      openMoveFolderToParentMenu,
      closeAllFolderMenus,
      getState: () => ({
        chatSessions,
        chatFolders,
        activeSessionId,
        activeRagCollectionIds,
        chatHistoryList,
        toasts,
        announcements,
        document: docRef,
        activeFolderMenu,
      }),
      setSearchQuery: (q) => { chatHistorySearchQuery = q; },
    };`,
  ].join("\n\n");
  vm.runInContext(combined, sandbox);
  return sandbox.__api;
}

(async () => {
  // 1. V1 -> V2 upgrade preserves existing sessions, pinned state, and messages with folderId: null
  const idb = createVersionedMockIndexedDB();
  idb.seedV1(
    "hugur_chat_db",
    [
      { id: "s_v1_pin", title: "Release Checklist", pinned: true, titleEdited: true, createdAt: "2026-12-01T00:00:00Z", updatedAt: "2026-12-02T00:00:00Z" },
      { id: "s_v1_plain", title: "Legacy Chat", pinned: false, titleEdited: false, createdAt: "2026-12-01T00:00:00Z", updatedAt: "2026-12-01T01:00:00Z" },
    ],
    {
      s_v1_pin: [{ role: "user", text: "Verify release checklist" }],
      s_v1_plain: [{ role: "user", text: "Hello from v1" }],
    }
  );

  const api1 = buildSandbox(idb);
  assert.strictEqual(api1.CHAT_DB_VERSION, 2);
  await api1.initChatHistory();
  const st1 = api1.getState();
  assert.strictEqual(st1.chatSessions.length, 2);
  assert.strictEqual(st1.chatSessions[0].id, "s_v1_pin");
  assert.strictEqual(st1.chatSessions[0].pinned, true);
  assert.strictEqual(st1.chatSessions[0].folderId, null);
  assert.strictEqual(st1.chatSessions[1].folderId, null);
  assert.strictEqual(idb._databases.get("hugur_chat_db").version, 2);
  assert.strictEqual(idb._databases.get("hugur_chat_db").stores.has("folders"), true);
  const loadedMsgs = await api1.chatHistoryStore.loadSessionMessagesById("s_v1_plain");
  assert.strictEqual(loadedMsgs[0].text, "Hello from v1");

  // 2. Create nested folders up to depth 5 and verify depth 6 is blocked
  const f1 = await api1.createChatFolder({
    name: "Backend API",
    defaultInferenceParams: { custom_system_prompt: "You are a senior backend engineer.", temperature: 0.2, top_p: 0.85, max_tokens: 2048, num_ctx: 8192 },
    defaultRagCollectionIds: ["col_api_docs"],
  });
  const f2 = await api1.createChatFolder({
    name: "Auth Refactor",
    parentId: f1.id,
    defaultInferenceParams: { temperature: 0.1 },
    defaultRagCollectionIds: ["col_security"],
  });
  const f3 = await api1.createChatFolder({ name: "Level 3", parentId: f2.id });
  const f4 = await api1.createChatFolder({ name: "Level 4", parentId: f3.id });
  const f5 = await api1.createChatFolder({ name: "Level 5", parentId: f4.id });
  assert.strictEqual(api1.getFolderDepth(f5.id), 5);
  const f6 = await api1.createChatFolder({ name: "Level 6 Blocked", parentId: f5.id });
  assert.strictEqual(f6, null, "Depth 6 folder must be blocked");

  // 3. Cycle prevention negative controls
  assert.strictEqual(api1.canMoveFolderToParent(f1.id, f1.id).ok, false, "Self-parenting must be blocked");
  assert.strictEqual(api1.canMoveFolderToParent(f1.id, f2.id).ok, false, "Moving folder into child must be blocked");
  assert.strictEqual(api1.canMoveFolderToParent(f1.id, f5.id).ok, false, "Moving folder into deep descendant must be blocked");
  const movedCycle = await api1.moveFolderToParent(f1.id, f3.id);
  assert.strictEqual(movedCycle, false);

  // Depth cap on moveFolderToParent
  const otherRoot = await api1.createChatFolder({ name: "Other Root" });
  assert.strictEqual(api1.canMoveFolderToParent(otherRoot.id, f5.id).ok, false, "Moving folder under depth-5 node must be blocked");

  // 3b. Keyboard/menu folder move: exclusion of self/descendants/depth-exceeding targets, reparenting, Escape, and focus restoration
  const triggerBtn1 = api1.getState().document.createElement("button");
  const rowEl1 = api1.getState().document.createElement("div");
  api1.openFolderActionsMenu(otherRoot.id, triggerBtn1, rowEl1);
  const actionsMenu = api1.getState().activeFolderMenu;
  assert.ok(actionsMenu && actionsMenu.innerHTML.includes('data-folder-action="move"'), "Folder actions menu must include Move Folder... action");
  api1.closeAllFolderMenus();

  api1.openMoveFolderToParentMenu(f1.id, triggerBtn1, rowEl1);
  const f1MoveMenu = api1.getState().activeFolderMenu;
  assert.ok(f1MoveMenu, "Move folder menu must open for f1");
  assert.strictEqual(f1MoveMenu.getAttribute("role"), "menu");
  const f1MoveItems = f1MoveMenu.querySelectorAll(".chat-folder-menu-item");
  const f1TargetIds = f1MoveItems.map((b) => b.dataset.targetParentId);
  assert.strictEqual(f1TargetIds[0], "", "First option must be Top Level (No Parent)");
  assert.strictEqual(f1MoveItems[0].getAttribute("role"), "menuitemradio");
  assert.strictEqual(f1MoveItems[0].getAttribute("aria-checked"), "true");
  assert.ok(!f1TargetIds.includes(f1.id), "Move menu must exclude self");
  assert.ok(!f1TargetIds.includes(f2.id) && !f1TargetIds.includes(f5.id), "Move menu must exclude descendants");
  assert.ok(!f1TargetIds.includes(otherRoot.id), "Move menu must exclude targets where f1 subtree (height 5) would exceed MAX_FOLDER_DEPTH");

  // Escape in move menu closes it and restores focus to triggerBtn1
  await f1MoveMenu.dispatchEvent({ type: "keydown", key: "Escape" });
  assert.strictEqual(api1.getState().activeFolderMenu, null, "Escape must close move folder menu");
  assert.strictEqual(api1.getState().document.activeElement, triggerBtn1, "Escape must restore focus to trigger button");

  // Move otherRoot into f1 via menu, verify f5 (depth 5) is excluded, announceStatus is called, and focus restores
  api1.openMoveFolderToParentMenu(otherRoot.id, triggerBtn1, rowEl1);
  const otherMoveMenu = api1.getState().activeFolderMenu;
  const otherItems = otherMoveMenu.querySelectorAll(".chat-folder-menu-item");
  const otherTargetIds = otherItems.map((b) => b.dataset.targetParentId);
  assert.ok(!otherTargetIds.includes(f5.id), "Depth-5 folder must be excluded as target for otherRoot");
  assert.ok(otherTargetIds.includes(f1.id), "Valid target f1 must be included");
  const f1Option = otherItems.find((b) => b.dataset.targetParentId === f1.id);
  await otherMoveMenu.dispatchEvent({ type: "click", target: f1Option });
  assert.strictEqual(api1.getState().chatFolders.find((f) => f.id === otherRoot.id).parentId, f1.id);
  assert.strictEqual(api1.getState().document.activeElement.getAttribute("data-tree-id"), otherRoot.id, "Focus must restore to moved folder select button");
  assert.ok(
    api1.getState().announcements.some((a) => a.msg.includes("Other Root") && a.msg.includes("Backend API")),
    "Moving folder must announce status via HugurA11y.announceStatus"
  );

  // Move otherRoot back to top level via menu
  api1.openMoveFolderToParentMenu(otherRoot.id, triggerBtn1, rowEl1);
  const backMenu = api1.getState().activeFolderMenu;
  const backItems = backMenu.querySelectorAll(".chat-folder-menu-item");
  const f1CheckedOpt = backItems.find((b) => b.dataset.targetParentId === f1.id);
  assert.strictEqual(f1CheckedOpt.getAttribute("aria-checked"), "true", "Current parent must have aria-checked=true");
  await backMenu.dispatchEvent({ type: "click", target: backItems[0] });
  assert.strictEqual(api1.getState().chatFolders.find((f) => f.id === otherRoot.id).parentId, null);
  assert.strictEqual(api1.getState().document.activeElement.getAttribute("data-tree-id"), otherRoot.id);
  assert.ok(
    api1.getState().announcements.some((a) => a.msg.includes("Other Root") && a.msg.toLowerCase().includes("top level")),
    "Moving folder to top level must announce status"
  );

  // Edge case: single top-level folder with no other valid parents opens cleanly without focus errors
  const idbSolo = createVersionedMockIndexedDB();
  const apiSolo = buildSandbox(idbSolo);
  await apiSolo.initChatHistory();
  const soloFolder = await apiSolo.createChatFolder({ name: "Solo Folder" });
  const soloTrigger = apiSolo.getState().document.createElement("button");
  const soloRow = apiSolo.getState().document.createElement("div");
  apiSolo.openMoveFolderToParentMenu(soloFolder.id, soloTrigger, soloRow);
  const soloMenu = apiSolo.getState().activeFolderMenu;
  assert.ok(soloMenu, "Solo folder move menu must open cleanly");
  const soloItems = soloMenu.querySelectorAll(".chat-folder-menu-item");
  assert.strictEqual(soloItems.length, 1, "Solo folder move menu must contain only Top Level (No Parent)");
  assert.strictEqual(soloItems[0].getAttribute("aria-checked"), "true");
  assert.strictEqual(apiSolo.getState().document.activeElement, soloItems[0]);
  apiSolo.closeAllFolderMenus();

  // 4. Inherited defaults + per-session override precedence
  const effChild = api1.getEffectiveFolderDefaults(f2.id);
  assert.strictEqual(effChild.defaultInferenceParams.custom_system_prompt, "You are a senior backend engineer.");
  assert.strictEqual(effChild.defaultInferenceParams.temperature, 0.1);
  assert.deepStrictEqual(Array.from(effChild.defaultRagCollectionIds), ["col_api_docs", "col_security"]);

  const folderChat = api1.createNewChatSessionInFolder(f2.id);
  assert.strictEqual(folderChat.folderId, f2.id);
  assert.strictEqual(folderChat.inferenceParams.custom_system_prompt, "You are a senior backend engineer.");
  assert.strictEqual(folderChat.inferenceParams.temperature, 0.1);
  assert.deepStrictEqual(Array.from(api1.getState().activeRagCollectionIds), ["col_api_docs", "col_security"]);

  // Per-session override takes precedence over folder default
  folderChat.inferenceParams.temperature = 0.9;
  const resolved = api1.resolveSessionInferenceParams(folderChat);
  assert.strictEqual(resolved.temperature, 0.9);

  // 5. Collapse state persists across reload
  await api1.toggleFolderExpanded(otherRoot.id, false);
  await api1.renameChatFolder(otherRoot.id, "<img src=x onerror=alert(1)> Research");
  await api1.chatHistoryStore.flushDirty();

  const api2 = buildSandbox(idb);
  await api2.initChatHistory();
  const st2 = api2.getState();
  const reloadedOther = st2.chatFolders.find((f) => f.id === otherRoot.id);
  assert.strictEqual(reloadedOther.isExpanded, false, "Collapsed state must persist across reload");
  assert.strictEqual(reloadedOther.name, "<img src=x onerror=alert(1)> Research");

  // XSS escaping negative control in sidebar DOM
  api2.renderChatHistorySidebar();
  const renderedHtml = JSON.stringify(api2.getState().chatHistoryList.children);
  assert.ok(!renderedHtml.includes("<img src=x"), "Raw HTML tag must be escaped in folder rendering");
  assert.ok(renderedHtml.includes("&lt;img src=x"), "Escaped folder name must be present");

  // 6. Version 2 full JSON export & per-folder JSON export
  const fullExport = JSON.parse(api2.formatAllSessionsAsJson(st2.chatSessions, st2.chatFolders));
  assert.strictEqual(fullExport.version, 2);
  assert.strictEqual(fullExport.folderCount, st2.chatFolders.length);
  assert.strictEqual(fullExport.sessionCount, st2.chatSessions.length);
  assert.ok(fullExport.sessions.some((s) => s.id === folderChat.id && s.folderId === f2.id));

  const subExport = JSON.parse(api2.formatFolderAsJson(f1, st2.chatFolders, st2.chatSessions));
  assert.strictEqual(subExport.version, 2);
  assert.strictEqual(subExport.exportedFolderId, f1.id);
  assert.strictEqual(subExport.folderCount, 5);
  assert.strictEqual(subExport.sessionCount, 1);
  assert.strictEqual(subExport.sessions[0].id, folderChat.id);

  // 7. Safe non-destructive folder delete moves contained chats & subfolders to parent
  const deleted = await api2.deleteChatFolder(f2.id, { skipConfirm: true });
  assert.strictEqual(deleted, true);
  const stAfterDel = api2.getState();
  const survivingChat = stAfterDel.chatSessions.find((s) => s.id === folderChat.id);
  assert.ok(survivingChat, "Contained chat must NOT be destroyed when folder is deleted");
  assert.strictEqual(survivingChat.folderId, f1.id, "Contained chat must move to parent folder");
  const reparentedF3 = stAfterDel.chatFolders.find((f) => f.id === f3.id);
  assert.strictEqual(reparentedF3.parentId, f1.id, "Child subfolder must move to parent folder");

  // Deleting root folder moves chats to Saved Chats (folderId: null)
  await api2.deleteChatFolder(f1.id, { skipConfirm: true });
  const survivingAfterRootDel = api2.getState().chatSessions.find((s) => s.id === folderChat.id);
  assert.strictEqual(survivingAfterRootDel.folderId, null, "Deleting root folder must move chats to Saved Chats");

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_bridge(tmp_home: Path, token: str):
    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    env["PAI_CONFIG_DIR"] = str(tmp_home / ".pai")
    env["PAI_BRIDGE_TOKEN"] = token
    env["PAI_INTERNET_ENABLED"] = "0"
    proc = subprocess.Popen(
        [sys.executable, str(BRIDGE_SCRIPT), "--port", "0"],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    port = None
    deadline = time.time() + 15.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
            continue
        if "PAI_BRIDGE_READY" in line:
            payload = json.loads(line.split("PAI_BRIDGE_READY", 1)[1].strip())
            port = int(payload["port"])
            break
    if not port:
        stderr_out = proc.stderr.read() if proc.stderr else ""
        proc.terminate()
        raise RuntimeError(f"bridge_server did not emit PAI_BRIDGE_READY: {stderr_out}")

    # The bridge logs each browser request. Drain both pipes so a full pipe
    # cannot block its request threads during the persistence reload check.
    def drain_pipe(stream):
        for _ in stream:
            pass

    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            threading.Thread(
                target=drain_pipe,
                args=(stream,),
                daemon=True,
            ).start()
    return proc, port


class TestChatFoldersUnit(unittest.TestCase):
    def test_v1_to_v2_upgrade_crud_cycle_depth_defaults_delete_and_export(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".cjs", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(_NODE_FOLDERS_HARNESS)
            tmp_path = Path(tmp.name)
        try:
            proc = subprocess.run(
                [node, str(tmp_path), str(APP_JS_PATH)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Node chat folders suite failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
            )
            self.assertTrue(json.loads(proc.stdout)["ok"])
        finally:
            tmp_path.unlink(missing_ok=True)


class TestChatFoldersBrowserE2E(unittest.TestCase):
    def test_end_to_end_folders_dnd_settings_inheritance_search_and_reload(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            if os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS") == "1":
                self.fail("Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1")
            self.skipTest(PLAYWRIGHT_SKIP_REASON)

        chrome_path = "/usr/bin/google-chrome"
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        if Path(chrome_path).exists():
            launch_kwargs["executable_path"] = chrome_path

        token = "test_folders_token_12345"
        with tempfile.TemporaryDirectory() as tmpdir:
            proc, port = _start_bridge(Path(tmpdir), token)
            try:
                url = f"http://127.0.0.1:{port}/index.html#token={token}&port={port}"
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(**launch_kwargs)
                    context = browser.new_context(
                        viewport={"width": 1440, "height": 900},
                        bypass_csp=True,
                    )
                    page = context.new_page()
                    page_errors = []
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.route(
                        "**/api/rag/collections",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps(
                                {
                                    "collections": [
                                        {
                                            "id": "col_api_arch",
                                            "name": "API Architecture Docs",
                                            "file_count": 3,
                                            "documents": [],
                                        },
                                        {
                                            "id": "col_runbooks",
                                            "name": "Local Runbooks",
                                            "file_count": 2,
                                            "documents": [],
                                        },
                                    ]
                                }
                            ),
                        ),
                    )
                    page.goto(url, wait_until="load")
                    page.wait_for_function(
                        "() => typeof createChatFolder === 'function' && typeof chatHistoryStore === 'object'",
                        timeout=15000,
                    )
                    # Dismiss any first-run overlays so chat workspace is interactive
                    page.evaluate(
                        """() => {
                        for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                            const el = document.getElementById(id);
                            if (el) el.classList.add('hidden');
                        }
                        document.querySelectorAll('[inert]').forEach((el) => {
                            if (el.id !== 'folder-settings-drawer' && el.id !== 'branches-drawer' && el.id !== 'documents-drawer') {
                                el.removeAttribute('inert');
                            }
                        });
                        const sb = document.getElementById('chat-history-sidebar');
                        if (sb) {
                            sb.classList.remove('collapsed');
                            sb.removeAttribute('inert');
                            sb.setAttribute('aria-hidden', 'false');
                        }
                        }"""
                    )

                    # Seed RAG collections and an existing unfiled chat with real messages
                    # to verify folder operations never replace or wipe existing chat state.
                    existing_session_id = page.evaluate(
                        """async () => {
                        await ensureChatHistoryReady();
                        ragCollections = [
                            { id: 'col_api_arch', name: 'API Architecture Docs', file_count: 3, documents: [] },
                            { id: 'col_runbooks', name: 'Local Runbooks', file_count: 2, documents: [] }
                        ];
                        let existing = chatSessions.find(s => s.id === activeSessionId) || chatSessions[0];
                        if (!existing) {
                            createNewChatSession();
                            existing = chatSessions.find(s => s.id === activeSessionId) || chatSessions[0];
                        }
                        renameChatSession(existing.id, 'Existing Architecture Audit');
                        saveTurnToSessionById(
                            existing.id,
                            { role: 'user', text: 'Check existing GGUF memory bounds before adding folders' },
                            { role: 'assistant', text: 'Verified 8 MiB header scan cap and existing chat state.' }
                        );
                        await chatHistoryStore.flushDirty();
                        return existing.id;
                        }"""
                    )
                    self.assertTrue(existing_session_id)

                    # 1. Click New Folder button, name it "Backend API", and verify Enter focus restoration
                    page.click("#btn-new-folder")
                    rename_input = page.locator(".chat-folder-rename-input")
                    rename_input.wait_for(state="visible", timeout=5000)
                    rename_input.fill("Backend API")
                    rename_input.press("Enter")
                    page.wait_for_selector(
                        '.chat-folder-name:has-text("Backend API")', timeout=5000
                    )
                    enter_focus = page.evaluate(
                        """() => {
                        const ae = document.activeElement;
                        return {
                            isFolderBtn: Boolean(ae && ae.classList && ae.classList.contains('chat-folder-select-btn')),
                            name: ae && ae.querySelector('.chat-folder-name') ? ae.querySelector('.chat-folder-name').textContent : '',
                        };
                        }"""
                    )
                    self.assertTrue(enter_focus["isFolderBtn"])
                    self.assertEqual(enter_focus["name"], "Backend API")

                    # 2. Open Folder Settings drawer, verify focus + RightDrawerCoordinator mutual exclusion,
                    #    save defaults, and verify focus restoration on close.
                    backend_row = page.locator(
                        ".chat-folder-row", has_text="Backend API"
                    ).first
                    backend_row.hover()
                    backend_row.locator(".btn-folder-settings").click()
                    page.wait_for_selector(
                        "#folder-settings-drawer:not(.collapsed)", timeout=5000
                    )
                    self.assertEqual(
                        page.evaluate(
                            "() => document.activeElement && document.activeElement.id"
                        ),
                        "folder-settings-name",
                    )

                    # Mutual exclusion: opening Branches drawer automatically closes Folder Settings
                    page.evaluate("() => toggleBranchesDrawer(true)")
                    drawer_coord = page.evaluate(
                        """() => {
                        const fs = document.getElementById('folder-settings-drawer');
                        const br = document.getElementById('branches-drawer');
                        return {
                            folderCollapsed: Boolean(fs && fs.classList.contains('collapsed')),
                            folderAriaHidden: fs ? fs.getAttribute('aria-hidden') : null,
                            folderInert: Boolean(fs && fs.hasAttribute('inert')),
                            branchesOpen: Boolean(br && !br.classList.contains('collapsed')),
                        };
                        }"""
                    )
                    self.assertTrue(drawer_coord["folderCollapsed"])
                    self.assertEqual(drawer_coord["folderAriaHidden"], "true")
                    self.assertTrue(drawer_coord["folderInert"])
                    self.assertTrue(drawer_coord["branchesOpen"])

                    # Re-opening Folder Settings automatically closes Branches drawer
                    backend_row = page.locator(
                        ".chat-folder-row", has_text="Backend API"
                    ).first
                    backend_row.hover()
                    backend_row.locator(".btn-folder-settings").click()
                    page.wait_for_selector(
                        "#folder-settings-drawer:not(.collapsed)", timeout=5000
                    )
                    self.assertTrue(
                        page.evaluate(
                            "() => document.getElementById('branches-drawer').classList.contains('collapsed')"
                        )
                    )

                    page.fill(
                        "#folder-settings-system-prompt",
                        "You are a senior backend engineer reviewing Python services...",
                    )
                    page.evaluate(
                        """() => {
                        const t = document.getElementById('folder-settings-temperature');
                        t.value = '0.20';
                        t.dispatchEvent(new Event('input', { bubbles: true }));
                        }"""
                    )
                    page.locator(
                        '#folder-settings-rag-list input[value="col_api_arch"]'
                    ).check()
                    page.click("#btn-save-folder-settings")
                    page.wait_for_selector(
                        "#folder-settings-drawer.collapsed",
                        state="attached",
                        timeout=5000,
                    )
                    close_focus = page.evaluate(
                        """() => {
                        const ae = document.activeElement;
                        const row = ae ? ae.closest('.chat-folder-row') : null;
                        return {
                            isSettingsOrSelect: Boolean(
                                ae && ae.classList && (
                                    ae.classList.contains('btn-folder-settings') ||
                                    ae.classList.contains('chat-folder-select-btn')
                                )
                            ),
                            folderName: row && row.querySelector('.chat-folder-name')
                                ? row.querySelector('.chat-folder-name').textContent
                                : '',
                        };
                        }"""
                    )
                    self.assertTrue(close_focus["isSettingsOrSelect"])
                    self.assertEqual(close_focus["folderName"], "Backend API")

                    # 3. Create subfolder "Auth Refactor" inside "Backend API" via folder menu
                    backend_row = page.locator(
                        ".chat-folder-row", has_text="Backend API"
                    ).first
                    backend_row.hover()
                    backend_row.locator(".btn-folder-more").click()
                    page.locator(
                        '.chat-folder-menu-item[data-folder-action="new-subfolder"]'
                    ).click()
                    sub_input = page.locator(".chat-folder-rename-input")
                    sub_input.wait_for(state="visible", timeout=5000)
                    sub_input.fill("Auth Refactor")
                    sub_input.press("Enter")
                    page.wait_for_selector(
                        '.chat-folder-name:has-text("Auth Refactor")', timeout=5000
                    )

                    # Verify F2 starts inline folder rename and Escape cancels + restores focus
                    auth_select_btn = page.locator(
                        ".chat-folder-row", has_text="Auth Refactor"
                    ).first.locator(".chat-folder-select-btn")
                    auth_select_btn.focus()
                    auth_select_btn.press("F2")
                    esc_input = page.locator(".chat-folder-rename-input")
                    esc_input.wait_for(state="visible", timeout=5000)
                    esc_input.fill("Should Not Save")
                    esc_input.press("Escape")
                    esc_focus = page.evaluate(
                        """() => {
                        const ae = document.activeElement;
                        return {
                            isFolderBtn: Boolean(ae && ae.classList && ae.classList.contains('chat-folder-select-btn')),
                            name: ae && ae.querySelector('.chat-folder-name') ? ae.querySelector('.chat-folder-name').textContent : '',
                        };
                        }"""
                    )
                    self.assertTrue(esc_focus["isFolderBtn"])
                    self.assertEqual(esc_focus["name"], "Auth Refactor")

                    # 4. Start a new chat inside "Auth Refactor" and verify inherited defaults
                    auth_row = page.locator(
                        ".chat-folder-row", has_text="Auth Refactor"
                    ).first
                    auth_row.hover()
                    auth_row.locator(".btn-folder-new-chat").click()
                    inherited = page.evaluate(
                        """() => {
                        const s = chatSessions.find(x => x.id === activeSessionId);
                        return {
                            folderId: s ? s.folderId : null,
                            systemPrompt: s && s.inferenceParams ? s.inferenceParams.custom_system_prompt : '',
                            temperature: s && s.inferenceParams ? s.inferenceParams.temperature : null,
                            ragIds: activeRagCollectionIds,
                        };
                        }"""
                    )
                    self.assertIsNotNone(inherited["folderId"])
                    self.assertIn("senior backend engineer", inherited["systemPrompt"])
                    self.assertAlmostEqual(inherited["temperature"], 0.2, places=2)
                    self.assertIn("col_api_arch", inherited["ragIds"])

                    # 5. Rename that chat to "OAuth Token Rotation" and create additional realistic chats/folders
                    page.evaluate(
                        """async () => {
                        renameChatSession(activeSessionId, 'OAuth Token Rotation');
                        const backend = chatFolders.find(f => f.name === 'Backend API');
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');

                        const s2 = createNewChatSessionInFolder(auth.id);
                        renameChatSession(s2.id, 'Session Store Audit');
                        const s3 = createNewChatSessionInFolder(backend.id);
                        renameChatSession(s3.id, 'Rate Limit Tuning');

                        const research = await createChatFolder({ name: 'Research Notes' });
                        const s4 = createNewChatSessionInFolder(research.id);
                        renameChatSession(s4.id, 'GGUF KV Cache Notes');
                        await toggleFolderExpanded(research.id, false);

                        createNewChatSession();
                        const pinnedId = activeSessionId;
                        renameChatSession(pinnedId, 'Release Checklist');
                        togglePinChatSession(pinnedId);

                        createNewChatSession();
                        renameChatSession(activeSessionId, 'Quick Python Script');

                        const oauth = chatSessions.find(s => s.title === 'OAuth Token Rotation');
                        if (oauth) await switchChatSession(oauth.id);
                        await chatHistoryStore.flushDirty();
                        }"""
                    )

                    # 6. Verify HTML5 drag-and-drop: chat -> folder, cross-folder, unfile, and cycle rejection
                    dnd_result = page.evaluate(
                        """async () => {
                        const dispatchDnD = async (sourceEl, targetEl) => {
                            const dt = new DataTransfer();
                            sourceEl.dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: dt }));
                            targetEl.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
                            targetEl.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
                            sourceEl.dispatchEvent(new DragEvent('dragend', { bubbles: true, cancelable: true, dataTransfer: dt }));
                            await new Promise((r) => setTimeout(r, 40));
                        };

                        const backend = chatFolders.find(f => f.name === 'Backend API');
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const research = chatFolders.find(f => f.name === 'Research Notes');

                        // 6a. Drag "Quick Python Script" onto "Backend API"
                        let quickEl = Array.from(document.querySelectorAll('.chat-history-item'))
                            .find(el => el.textContent.includes('Quick Python Script'));
                        let backendEl = document.querySelector(`.chat-folder-row[data-folder-id="${backend.id}"]`);
                        await dispatchDnD(quickEl, backendEl);
                        const afterBackend = (chatSessions.find(s => s.title === 'Quick Python Script') || {}).folderId;

                        // 6b. Cross-folder drag "Quick Python Script" onto "Auth Refactor"
                        quickEl = Array.from(document.querySelectorAll('.chat-history-item'))
                            .find(el => el.textContent.includes('Quick Python Script'));
                        let authEl = document.querySelector(`.chat-folder-row[data-folder-id="${auth.id}"]`);
                        await dispatchDnD(quickEl, authEl);
                        const afterAuth = (chatSessions.find(s => s.title === 'Quick Python Script') || {}).folderId;

                        // 6c. Drag "Quick Python Script" back to Saved Chats header to unfile
                        quickEl = Array.from(document.querySelectorAll('.chat-history-item'))
                            .find(el => el.textContent.includes('Quick Python Script'));
                        const savedDrop = document.querySelector('.chat-history-group-header[data-group="saved"]');
                        await dispatchDnD(quickEl, savedDrop);
                        const afterUnfile = (chatSessions.find(s => s.title === 'Quick Python Script') || {}).folderId;

                        // 6d. Cross-folder drag "Rate Limit Tuning" from "Backend API" into "Research Notes" (persisted)
                        const rateEl = Array.from(document.querySelectorAll('.chat-history-item'))
                            .find(el => el.textContent.includes('Rate Limit Tuning'));
                        const researchEl = document.querySelector(`.chat-folder-row[data-folder-id="${research.id}"]`);
                        await dispatchDnD(rateEl, researchEl);
                        const rateMovedToResearch = (chatSessions.find(s => s.title === 'Rate Limit Tuning') || {}).folderId;
                        // Re-collapse Research Notes so step 8 verifies search expands collapsed folders
                        // without overwriting persisted isExpanded: false.
                        await toggleFolderExpanded(research.id, false);

                        // 6e. Negative control: dragging ancestor "Backend API" onto descendant "Auth Refactor" must be blocked
                        backendEl = document.querySelector(`.chat-folder-row[data-folder-id="${backend.id}"]`);
                        authEl = document.querySelector(`.chat-folder-row[data-folder-id="${auth.id}"]`);
                        await dispatchDnD(backendEl, authEl);
                        const backendParentAfterCycle = (chatFolders.find(f => f.id === backend.id) || {}).parentId;

                        await chatHistoryStore.flushDirty();
                        return {
                            backendId: backend.id,
                            authId: auth.id,
                            researchId: research.id,
                            afterBackend,
                            afterAuth,
                            afterUnfile,
                            rateMovedToResearch,
                            backendParentAfterCycle,
                        };
                        }"""
                    )
                    self.assertEqual(
                        dnd_result["afterBackend"], dnd_result["backendId"]
                    )
                    self.assertEqual(dnd_result["afterAuth"], dnd_result["authId"])
                    self.assertIsNone(dnd_result["afterUnfile"])
                    self.assertEqual(
                        dnd_result["rateMovedToResearch"], dnd_result["researchId"]
                    )
                    self.assertIsNone(dnd_result["backendParentAfterCycle"])

                    # 7. Verify Move to Folder menu moves "Quick Python Script" into "Backend API" and back
                    quick_row = page.locator(
                        ".chat-history-item", has_text="Quick Python Script"
                    )
                    quick_row.hover()
                    quick_row.locator(".btn-move-session").click()
                    page.locator(
                        ".chat-move-folder-menu .chat-folder-menu-item",
                        has_text="Backend API",
                    ).click()
                    moved_fid = page.evaluate(
                        "() => (chatSessions.find(s => s.title === 'Quick Python Script') || {}).folderId"
                    )
                    self.assertIsNotNone(moved_fid)
                    # Move back to Saved Chats
                    quick_row = page.locator(
                        ".chat-history-item", has_text="Quick Python Script"
                    )
                    quick_row.hover()
                    quick_row.locator(".btn-move-session").click()
                    page.locator(
                        ".chat-move-folder-menu .chat-folder-menu-item",
                        has_text="Saved Chats (Ungrouped)",
                    ).click()
                    unfiled_fid = page.evaluate(
                        "() => (chatSessions.find(s => s.title === 'Quick Python Script') || {}).folderId"
                    )
                    self.assertIsNone(unfiled_fid)

                    # 7b. Verify keyboard/single-pointer Move Folder menu on folders
                    backend_row = page.locator(
                        ".chat-folder-row", has_text="Backend API"
                    ).first
                    backend_row.hover()
                    backend_row.locator(".btn-folder-more").click()
                    move_action_btn = page.locator(
                        '.chat-folder-menu-item[data-folder-action="move"]'
                    )
                    move_action_btn.wait_for(state="visible", timeout=5000)
                    move_action_btn.click()
                    move_parent_menu = page.locator(".chat-move-folder-parent-menu")
                    move_parent_menu.wait_for(state="visible", timeout=5000)

                    backend_move_check = page.evaluate(
                        """() => {
                        const menu = document.querySelector('.chat-move-folder-parent-menu');
                        const items = Array.from(menu.querySelectorAll('.chat-folder-menu-item'));
                        return {
                            role: menu.getAttribute('role'),
                            labels: items.map(b => b.querySelector('.chat-folder-menu-label')?.textContent || ''),
                            roles: items.map(b => b.getAttribute('role')),
                            checkedLabels: items.filter(b => b.getAttribute('aria-checked') === 'true')
                                .map(b => b.querySelector('.chat-folder-menu-label')?.textContent || ''),
                        };
                        }"""
                    )
                    self.assertEqual(backend_move_check["role"], "menu")
                    self.assertTrue(
                        all(r == "menuitemradio" for r in backend_move_check["roles"])
                    )
                    self.assertEqual(
                        backend_move_check["checkedLabels"], ["Top Level (No Parent)"]
                    )
                    self.assertIn("Research Notes", backend_move_check["labels"])
                    self.assertNotIn("Backend API", backend_move_check["labels"])
                    self.assertNotIn("Auth Refactor", backend_move_check["labels"])

                    if os.environ.get("HUGUR_CAPTURE_FOLDER_SCREENSHOTS") == "1":
                        page.wait_for_timeout(150)
                        page.screenshot(path="/tmp/hugur-move-folder-menu-dark.png")

                    # Pressing Escape closes move menu and restores focus to .btn-folder-more
                    page.keyboard.press("Escape")
                    self.assertEqual(
                        page.locator(".chat-move-folder-parent-menu").count(), 0
                    )
                    esc_move_focus = page.evaluate(
                        """() => {
                        const ae = document.activeElement;
                        const row = ae ? ae.closest('.chat-folder-row') : null;
                        return {
                            isMoreBtn: Boolean(ae && ae.classList && ae.classList.contains('btn-folder-more')),
                            folderName: row && row.querySelector('.chat-folder-name') ? row.querySelector('.chat-folder-name').textContent : '',
                        };
                        }"""
                    )
                    self.assertTrue(esc_move_focus["isMoreBtn"])
                    self.assertEqual(esc_move_focus["folderName"], "Backend API")

                    # Move "Auth Refactor" to Top Level (No Parent), then to "Research Notes", then back to "Backend API"
                    auth_row = page.locator(
                        ".chat-folder-row", has_text="Auth Refactor"
                    ).first
                    auth_row.hover()
                    auth_row.locator(".btn-folder-more").click()
                    page.locator(
                        '.chat-folder-menu-item[data-folder-action="move"]'
                    ).click()
                    page.locator(
                        ".chat-move-folder-parent-menu .chat-folder-menu-item",
                        has_text="Top Level (No Parent)",
                    ).click()
                    page.wait_for_function(
                        """() => {
                        const ae = document.activeElement;
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        return Boolean(
                            auth &&
                            auth.parentId === null &&
                            ae &&
                            ae.classList &&
                            ae.classList.contains('chat-folder-select-btn') &&
                            ae.getAttribute('data-tree-id') === auth.id
                        );
                        }""",
                        timeout=5000,
                    )
                    auth_top_state = page.evaluate(
                        """() => {
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const ae = document.activeElement;
                        return {
                            parentId: auth ? auth.parentId : 'MISSING',
                            focusedTreeId: ae ? ae.getAttribute('data-tree-id') : null,
                            isFolderSelectBtn: Boolean(ae && ae.classList && ae.classList.contains('chat-folder-select-btn')),
                            authId: auth ? auth.id : null,
                        };
                        }"""
                    )
                    self.assertIsNone(auth_top_state["parentId"])
                    self.assertTrue(auth_top_state["isFolderSelectBtn"])
                    self.assertEqual(
                        auth_top_state["focusedTreeId"], auth_top_state["authId"]
                    )

                    # Move "Auth Refactor" into "Research Notes" via menu
                    auth_row = page.locator(
                        ".chat-folder-row", has_text="Auth Refactor"
                    ).first
                    auth_row.hover()
                    auth_row.locator(".btn-folder-more").click()
                    page.locator(
                        '.chat-folder-menu-item[data-folder-action="move"]'
                    ).click()
                    page.locator(
                        ".chat-move-folder-parent-menu .chat-folder-menu-item",
                        has_text="Research Notes",
                    ).click()
                    page.wait_for_function(
                        """() => {
                        const ae = document.activeElement;
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const research = chatFolders.find(f => f.name === 'Research Notes');
                        return Boolean(
                            auth &&
                            research &&
                            auth.parentId === research.id &&
                            ae &&
                            ae.classList &&
                            ae.classList.contains('chat-folder-select-btn') &&
                            ae.getAttribute('data-tree-id') === auth.id
                        );
                        }""",
                        timeout=5000,
                    )
                    auth_in_research = page.evaluate(
                        """() => {
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const research = chatFolders.find(f => f.name === 'Research Notes');
                        const ae = document.activeElement;
                        return {
                            parentId: auth ? auth.parentId : null,
                            researchId: research ? research.id : null,
                            focusedTreeId: ae ? ae.getAttribute('data-tree-id') : null,
                            authId: auth ? auth.id : null,
                        };
                        }"""
                    )
                    self.assertEqual(
                        auth_in_research["parentId"], auth_in_research["researchId"]
                    )
                    self.assertEqual(
                        auth_in_research["focusedTreeId"], auth_in_research["authId"]
                    )

                    # Move "Auth Refactor" back into "Backend API" via menu and re-collapse "Research Notes"
                    auth_row = page.locator(
                        ".chat-folder-row", has_text="Auth Refactor"
                    ).first
                    auth_row.hover()
                    auth_row.locator(".btn-folder-more").click()
                    page.locator(
                        '.chat-folder-menu-item[data-folder-action="move"]'
                    ).click()
                    page.locator(
                        ".chat-move-folder-parent-menu .chat-folder-menu-item",
                        has_text="Backend API",
                    ).click()
                    page.wait_for_function(
                        """() => {
                        const ae = document.activeElement;
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const backend = chatFolders.find(f => f.name === 'Backend API');
                        return Boolean(
                            auth &&
                            backend &&
                            auth.parentId === backend.id &&
                            ae &&
                            ae.classList &&
                            ae.classList.contains('chat-folder-select-btn') &&
                            ae.getAttribute('data-tree-id') === auth.id
                        );
                        }""",
                        timeout=5000,
                    )
                    auth_restored = page.evaluate(
                        """async () => {
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        const backend = chatFolders.find(f => f.name === 'Backend API');
                        const research = chatFolders.find(f => f.name === 'Research Notes');
                        const ae = document.activeElement;
                        const focusedTreeId = ae ? ae.getAttribute('data-tree-id') : null;
                        if (research) await toggleFolderExpanded(research.id, false);
                        await chatHistoryStore.flushDirty();
                        return {
                            parentId: auth ? auth.parentId : null,
                            backendId: backend ? backend.id : null,
                            focusedTreeId,
                            authId: auth ? auth.id : null,
                        };
                        }"""
                    )
                    self.assertEqual(
                        auth_restored["parentId"], auth_restored["backendId"]
                    )
                    self.assertEqual(
                        auth_restored["focusedTreeId"], auth_restored["authId"]
                    )

                    # 8. Search expands collapsed "Research Notes" folder and shows "GGUF KV Cache Notes"
                    page.fill("#chat-history-search", "GGUF KV")
                    page.wait_for_selector(
                        '.chat-history-item-title:has-text("GGUF KV Cache Notes")',
                        timeout=5000,
                    )
                    page.fill("#chat-history-search", "")

                    # 9. Capture dark & light theme screenshots with Folder Settings drawer open
                    if os.environ.get("HUGUR_CAPTURE_FOLDER_SCREENSHOTS") == "1":
                        page.evaluate(
                            "() => { const tc = document.getElementById('toast-container'); if (tc) tc.innerHTML = ''; }"
                        )
                        backend_row = page.locator(
                            ".chat-folder-row", has_text="Backend API"
                        ).first
                        backend_row.hover()
                        backend_row.locator(".btn-folder-settings").click()
                        page.wait_for_selector(
                            "#folder-settings-drawer:not(.collapsed)", timeout=5000
                        )
                        page.wait_for_timeout(250)
                        page.screenshot(path="/tmp/hugur-folders-dark.png")
                        page.evaluate(
                            "() => document.documentElement.setAttribute('data-theme', 'light')"
                        )
                        page.wait_for_timeout(200)
                        page.screenshot(path="/tmp/hugur-folders-light.png")
                        page.evaluate(
                            "() => document.documentElement.setAttribute('data-theme', 'dark')"
                        )
                        page.click("#btn-close-folder-settings")

                    # 10. Reload page and verify real IndexedDB v2 cross-folder persistence
                    #     WITHOUT replacing or losing pre-existing chat state.
                    page.reload(wait_until="load")
                    page.wait_for_function(
                        "() => Array.isArray(chatFolders) && chatFolders.length >= 3",
                        timeout=15000,
                    )
                    reloaded = page.evaluate(
                        """async (existingId) => {
                        const existing = chatSessions.find(s => s.id === existingId);
                        const existingMsgs = existing ? await chatHistoryStore.loadSessionMessagesById(existing.id) : [];
                        const research = chatFolders.find(f => f.name === 'Research Notes');
                        const auth = chatFolders.find(f => f.name === 'Auth Refactor');
                        return {
                            folderNames: chatFolders.map(f => f.name),
                            researchId: research ? research.id : null,
                            authId: auth ? auth.id : null,
                            researchExpanded: research ? research.isExpanded : null,
                            oauthFolderId: (chatSessions.find(s => s.title === 'OAuth Token Rotation') || {}).folderId,
                            rateFolderId: (chatSessions.find(s => s.title === 'Rate Limit Tuning') || {}).folderId,
                            pinnedVisible: Boolean(chatSessions.find(s => s.title === 'Release Checklist' && s.pinned)),
                            existingTitle: existing ? existing.title : null,
                            existingFolderId: existing ? existing.folderId : 'MISSING',
                            existingSearchText: existing ? existing.searchText : '',
                            existingMsgCount: existingMsgs.length,
                            existingMsgTexts: existingMsgs.map(m => m.text),
                        };
                        }""",
                        existing_session_id,
                    )
                    self.assertIn("Backend API", reloaded["folderNames"])
                    self.assertIn("Auth Refactor", reloaded["folderNames"])
                    self.assertFalse(reloaded["researchExpanded"])
                    self.assertEqual(reloaded["oauthFolderId"], reloaded["authId"])
                    self.assertEqual(reloaded["rateFolderId"], reloaded["researchId"])
                    self.assertTrue(reloaded["pinnedVisible"])
                    self.assertEqual(
                        reloaded["existingTitle"], "Existing Architecture Audit"
                    )
                    self.assertIsNone(reloaded["existingFolderId"])
                    self.assertIn("GGUF memory bounds", reloaded["existingSearchText"])
                    self.assertEqual(reloaded["existingMsgCount"], 2)
                    self.assertIn(
                        "Verified 8 MiB header scan cap and existing chat state.",
                        reloaded["existingMsgTexts"],
                    )
                    self.assertEqual(
                        page_errors,
                        [],
                        f"Unexpected browser page errors: {page_errors}",
                    )

                    browser.close()
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()


if __name__ == "__main__":
    unittest.main()
