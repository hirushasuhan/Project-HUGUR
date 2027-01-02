"""Unit and accessibility contract tests for keyboard-accessible Move Folder menu.

Covers WCAG 2.2 SC 2.1.1 (Keyboard) and SC 2.5.7 (Dragging Movements) for chat folder
reparenting in `desktop/ui/app.js`:
1. `openFolderActionsMenu` exposes `Move Folder...` (`data-folder-action="move"`).
2. `openMoveFolderToParentMenu` renders `role="menu"` / `role="menuitemradio"` with
   `aria-checked`, excludes self, descendants, and depth-exceeding targets.
3. `Escape` closes the menu and restores focus to the trigger button.
4. Reparenting to another folder (including collapsed ancestors) and back to top level
   updates `parentId`, announces status via `window.HugurA11y.announceStatus`, and
   restores focus to `.chat-folder-select-btn[data-tree-id="..."]`.
5. Solo top-level folder edge case opens cleanly with only `Top Level (No Parent)`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "desktop" / "ui" / "app.js"

_NODE_MOVE_FOLDER_HARNESS = r"""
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
    chatFolders: [],
    chatSessions: [],
    activeFolderMenu: null,
    activeFolderMenuAnchor: null,
    activeFolderMenuRow: null,
    activeSessionId: null,
    chatHistory: [],
    __set_chatHistory(v) { sandbox.chatHistory = v; return v; },
    __set_chatSessions(v) { sandbox.chatSessions = v; return v; },
    __set_chatFolders(v) { sandbox.chatFolders = v; return v; },
    __set_activeSessionId(v) { sandbox.activeSessionId = v; return v; },
    __set_activeFolderMenu(v) { sandbox.activeFolderMenu = v; return v; },
    __set_activeFolderMenuAnchor(v) { sandbox.activeFolderMenuAnchor = v; return v; },
    __set_activeFolderMenuRow(v) { sandbox.activeFolderMenuRow = v; return v; },
    __set_editingSessionId(v) { sandbox.editingSessionId = v; return v; },
    __set_editingSessionReturnSelector(v) { sandbox.editingSessionReturnSelector = v; return v; },
  };
  sandbox.globalThis = sandbox;
  sandbox.uiState = sandbox;
  vm.createContext(sandbox);
  const combined = [
    inferenceBlock,
    storageAndInitBlock,
    createSessionBlock,
    switchDeleteSaveBlock,
    chatHistoryUiBlock,
    `globalThis.__api = {
      MAX_FOLDER_DEPTH,
      initChatHistory,
      createChatFolder,
      toggleFolderExpanded,
      moveFolderToParent,
      canMoveFolderToParent,
      openFolderActionsMenu,
      openMoveFolderToParentMenu,
      closeAllFolderMenus,
      getState: () => ({
        chatFolders,
        toasts,
        announcements,
        document: docRef,
        activeFolderMenu,
      }),
    };`,
  ].join("\n\n");
  vm.runInContext(combined, sandbox);
  return sandbox.__api;
}

(async () => {
  const idb = createVersionedMockIndexedDB();
  const api = buildSandbox(idb);
  await api.initChatHistory();

  const f1 = await api.createChatFolder({ name: "Backend API" });
  const f2 = await api.createChatFolder({ name: "Auth Refactor", parentId: f1.id });
  const f3 = await api.createChatFolder({ name: "Level 3", parentId: f2.id });
  const f4 = await api.createChatFolder({ name: "Level 4", parentId: f3.id });
  const f5 = await api.createChatFolder({ name: "Level 5", parentId: f4.id });
  const otherRoot = await api.createChatFolder({ name: "Other Root" });

  // 1. Folder actions menu includes Move Folder... action
  const triggerBtn = api.getState().document.createElement("button");
  const rowEl = api.getState().document.createElement("div");
  api.openFolderActionsMenu(otherRoot.id, triggerBtn, rowEl);
  const actionsMenu = api.getState().activeFolderMenu;
  assert.ok(
    actionsMenu && actionsMenu.innerHTML.includes('data-folder-action="move"'),
    "Folder actions menu must include Move Folder... action"
  );
  api.closeAllFolderMenus();

  // 2. Negative control: self, descendants, and depth-exceeding targets excluded
  api.openMoveFolderToParentMenu(f1.id, triggerBtn, rowEl);
  const f1MoveMenu = api.getState().activeFolderMenu;
  assert.ok(f1MoveMenu, "Move folder menu must open for f1");
  assert.strictEqual(f1MoveMenu.getAttribute("role"), "menu");
  const f1MoveItems = f1MoveMenu.querySelectorAll(".chat-folder-menu-item");
  const f1TargetIds = f1MoveItems.map((b) => b.dataset.targetParentId);
  assert.strictEqual(f1TargetIds[0], "", "First option must be Top Level (No Parent)");
  assert.strictEqual(f1MoveItems[0].getAttribute("role"), "menuitemradio");
  assert.strictEqual(f1MoveItems[0].getAttribute("aria-checked"), "true");
  assert.ok(!f1TargetIds.includes(f1.id), "Move menu must exclude self");
  assert.ok(!f1TargetIds.includes(f2.id) && !f1TargetIds.includes(f5.id), "Move menu must exclude descendants");
  assert.ok(!f1TargetIds.includes(otherRoot.id), "Move menu must exclude targets exceeding MAX_FOLDER_DEPTH");

  // 3. Escape closes menu and restores focus to triggerBtn
  await f1MoveMenu.dispatchEvent({ type: "keydown", key: "Escape" });
  assert.strictEqual(api.getState().activeFolderMenu, null, "Escape must close move folder menu");
  assert.strictEqual(api.getState().document.activeElement, triggerBtn, "Escape must restore focus to trigger button");

  // 4. Move otherRoot into collapsed f1 via menu, verify ancestor expands, status announces, focus restores
  await api.toggleFolderExpanded(f1.id, false);
  api.openMoveFolderToParentMenu(otherRoot.id, triggerBtn, rowEl);
  const otherMoveMenu = api.getState().activeFolderMenu;
  const otherItems = otherMoveMenu.querySelectorAll(".chat-folder-menu-item");
  const otherTargetIds = otherItems.map((b) => b.dataset.targetParentId);
  assert.ok(!otherTargetIds.includes(f5.id), "Depth-5 folder must be excluded as target for otherRoot");
  assert.ok(otherTargetIds.includes(f1.id), "Valid target f1 must be included");
  const f1Option = otherItems.find((b) => b.dataset.targetParentId === f1.id);
  await otherMoveMenu.dispatchEvent({ type: "click", target: f1Option });
  assert.strictEqual(api.getState().chatFolders.find((f) => f.id === otherRoot.id).parentId, f1.id);
  assert.strictEqual(api.getState().chatFolders.find((f) => f.id === f1.id).isExpanded, true);
  assert.strictEqual(api.getState().document.activeElement.getAttribute("data-tree-id"), otherRoot.id);
  assert.ok(
    api.getState().announcements.some((a) => a.msg.includes("Other Root") && a.msg.includes("Backend API")),
    "Moving folder must announce status via HugurA11y.announceStatus"
  );

  // 5. Move otherRoot back to top level via menu
  api.openMoveFolderToParentMenu(otherRoot.id, triggerBtn, rowEl);
  const backMenu = api.getState().activeFolderMenu;
  const backItems = backMenu.querySelectorAll(".chat-folder-menu-item");
  const f1CheckedOpt = backItems.find((b) => b.dataset.targetParentId === f1.id);
  assert.strictEqual(f1CheckedOpt.getAttribute("aria-checked"), "true", "Current parent must have aria-checked=true");
  await backMenu.dispatchEvent({ type: "click", target: backItems[0] });
  assert.strictEqual(api.getState().chatFolders.find((f) => f.id === otherRoot.id).parentId, null);
  assert.strictEqual(api.getState().document.activeElement.getAttribute("data-tree-id"), otherRoot.id);
  assert.ok(
    api.getState().announcements.some((a) => a.msg.includes("Other Root") && a.msg.toLowerCase().includes("top level")),
    "Moving folder to top level must announce status"
  );

  // 6. Edge case: single top-level folder with no other valid parents opens cleanly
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

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


class TestChatFolderMoveMenu(unittest.TestCase):
    """Unit and static accessibility contract tests for the Move Folder menu."""

    def test_move_folder_menu_exclusions_reparenting_escape_focus_and_solo_edge_case(
        self,
    ) -> None:
        from tests._ui_modules import read_all_ui_modules_source

        node = shutil.which("node")
        self.assertIsNotNone(node, "node must be available to run JS harness tests")
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".cjs", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(_NODE_MOVE_FOLDER_HARNESS)
            tmp_path = Path(tmp.name)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tmp_ui:
            tmp_ui.write(read_all_ui_modules_source())
            tmp_ui_path = Path(tmp_ui.name)
        try:
            proc = subprocess.run(
                [str(node), str(tmp_path), str(tmp_ui_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Node Move Folder menu suite failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
            )
            self.assertTrue(json.loads(proc.stdout)["ok"])
        finally:
            tmp_path.unlink(missing_ok=True)
            tmp_ui_path.unlink(missing_ok=True)

    def test_folder_actions_menu_exposes_keyboard_accessible_move_menu(self) -> None:
        """WCAG 2.2 SC 2.1.1 & SC 2.5.7: folder reparenting must have a keyboard/single-pointer menu."""
        from tests._ui_modules import read_all_ui_modules_source

        app_js = read_all_ui_modules_source()

        actions_match = re.search(
            r"function openFolderActionsMenu\(folderId, triggerBtn, rowEl\)\s*\{(.*?)\n\}",
            app_js,
            re.S,
        )
        self.assertIsNotNone(
            actions_match,
            "openFolderActionsMenu must be defined in desktop/ui/app.js",
        )
        actions_body = actions_match.group(1)
        self.assertIn('data-folder-action="move"', actions_body)
        self.assertIn("Move Folder...", actions_body)
        self.assertIn(
            "openMoveFolderToParentMenu(folderId, triggerBtn, rowEl)", actions_body
        )

        move_menu_match = re.search(
            r"function openMoveFolderToParentMenu\(folderId, triggerBtn, rowEl\)\s*\{(.*?)\n\}",
            app_js,
            re.S,
        )
        self.assertIsNotNone(
            move_menu_match,
            "openMoveFolderToParentMenu must be defined in desktop/ui/app.js",
        )
        move_menu_body = move_menu_match.group(1)
        for required_snippet in (
            'setAttribute("role", "menu")',
            'setAttribute("role", "menuitemradio")',
            "aria-checked",
            "Top Level (No Parent)",
            "buildFlattenedFolderOptions(chatFolders)",
            "canMoveFolderToParent(folderId, entry.folder.id)",
            "positionFloatingFolderMenu(menu, triggerBtn)",
            "bindFloatingFolderMenuKeys(menu, triggerBtn)",
            "moveFolderToParent(folderId, targetParentId, { restoreFocus: true })",
        ):
            self.assertIn(required_snippet, move_menu_body)

        move_fn_match = re.search(
            r"async function moveFolderToParent\(folderId, targetParentId,\s*options\s*=\s*\{\}\)\s*\{(.*?)\n\}",
            app_js,
            re.S,
        )
        self.assertIsNotNone(
            move_fn_match,
            "moveFolderToParent must accept options in desktop/ui/app.js",
        )
        move_fn_body = move_fn_match.group(1)
        self.assertIn('.chat-folder-select-btn[data-tree-id="', move_fn_body)
        self.assertIn("window.HugurA11y.announceStatus(", move_fn_body)


if __name__ == "__main__":
    unittest.main()
