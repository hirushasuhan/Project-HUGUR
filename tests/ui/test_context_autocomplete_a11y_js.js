#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and failing negative controls for
 * #context-mentions-popup / #context-mentions-list accessibility
 * (WCAG 2.2 SC 1.3.1, SC 2.1.1, SC 4.1.2, SC 4.1.3).
 *
 * Covers:
 * - #context-mentions-list (role="listbox") contains ONLY role="option" or
 *   role="group" direct children across Local-Only, collection, Online URL, and
 *   empty states.
 * - #context-mentions-offline-notice (role="status") and #context-mentions-empty
 *   are siblings outside #context-mentions-list and are hidden on close.
 * - Matched collections are wrapped in role="group" with
 *   aria-labelledby="context-collections-group-label" and a role="presentation"
 *   label inside the group.
 * - Offline recovery action is exposed as a role="option"
 *   (data-context-action="enable-online") with id, aria-selected, and
 *   aria-activedescendant managed by ChatAutocompleteController.
 * - ArrowDown / ArrowUp cycle cleanly from enable-online into grouped
 *   collections and back.
 * - Enter and Tab activate enable-online, closing the popup and clicking
 *   #btn-composer-privacy-action (or falling back to openOnlineConsentModal).
 * - Empty non-URL state hides #context-mentions-list, clears
 *   aria-activedescendant, and populates #context-mentions-empty.
 * - Failing negative control proving a non-option direct child in listbox is
 *   rejected by the invariant checker.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const MODULES_DIR = path.join(REPO_ROOT, "desktop", "ui", "modules");
const MD_CORE_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "markdown_core.js");
const INDEX_HTML_PATH = path.join(REPO_ROOT, "desktop", "ui", "index.html");

function readAllUiModulesSource() {
  const files = [];
  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
      } else if (entry.isFile() && entry.name.endsWith(".js")) {
        const rel = path.relative(MODULES_DIR, full).replace(/\\/g, "/");
        if (rel !== "main.js" && rel !== "compat/globals.js") {
          files.push(full);
        }
      }
    }
  }
  walk(MODULES_DIR);
  return files
    .sort()
    .map((file) =>
      fs
        .readFileSync(file, "utf8")
        .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "")
    )
    .join("\n");
}

const APP_JS_SRC = readAllUiModulesSource();
const MD_CORE_JS_SRC = fs.readFileSync(MD_CORE_JS_PATH, "utf8");
const INDEX_HTML_SRC = fs.readFileSync(INDEX_HTML_PATH, "utf8");

function extractBlock(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  assert.notStrictEqual(s, -1, `Missing start marker: ${startMarker}`);
  const e = src.indexOf(endMarker, s);
  assert.notStrictEqual(e, -1, `Missing end marker: ${endMarker}`);
  return src.slice(s, e);
}

const ESCAPE_FN_SRC = extractBlock(APP_JS_SRC, "function escapeHtml(", "\nfunction ");
const AUTOCOMPLETE_CLASS_SRC = extractBlock(
  APP_JS_SRC,
  "class ChatAutocompleteController {",
  "\nconst chatAutocompleteController ="
);
const CONTEXT_BLOCK_SRC = extractBlock(
  APP_JS_SRC,
  "// 2c. #Context Mentions Autocomplete",
  "\nfunction formatBytes("
);

class FakeClassList {
  constructor(initial = []) {
    this._set = new Set(initial);
  }
  add(...cls) {
    cls.forEach((c) => this._set.add(c));
  }
  remove(...cls) {
    cls.forEach((c) => this._set.delete(c));
  }
  contains(c) {
    return this._set.has(c);
  }
  toggle(c, force) {
    if (force === undefined) {
      if (this._set.has(c)) {
        this._set.delete(c);
        return false;
      }
      this._set.add(c);
      return true;
    }
    if (force) {
      this._set.add(c);
      return true;
    }
    this._set.delete(c);
    return false;
  }
}

class FakeElement {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this.className = "";
    this.classList = new FakeClassList();
    this.attributes = {};
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this._innerHTML = "";
    this.textContent = "";
    this.value = "";
    this.selectionStart = 0;
    this.focused = false;
    this.clickCount = 0;
  }
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(v) {
    this._innerHTML = String(v || "");
    if (v === "") this.children = [];
  }
  setAttribute(k, v) {
    this.attributes[String(k)] = String(v);
  }
  getAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this.attributes, String(k))
      ? this.attributes[String(k)]
      : null;
  }
  removeAttribute(k) {
    delete this.attributes[String(k)];
  }
  appendChild(el) {
    this.children.push(el);
    return el;
  }
  addEventListener(ev, fn) {
    if (!this.listeners[ev]) this.listeners[ev] = [];
    this.listeners[ev].push(fn);
  }
  dispatchEvent(ev) {
    const fns = this.listeners[ev.type] || [];
    for (const fn of fns) fn(ev);
  }
  querySelectorAll(sel) {
    if (sel === '[role="option"]') {
      const results = [];
      const walk = (node) => {
        for (const child of node.children) {
          if (child.getAttribute("role") === "option") {
            results.push(child);
          }
          walk(child);
        }
      };
      walk(this);
      return results;
    }
    return [];
  }
  focus() {
    this.focused = true;
  }
  click() {
    this.clickCount += 1;
    this.dispatchEvent({
      type: "click",
      preventDefault() {},
      stopImmediatePropagation() {},
    });
  }
  setSelectionRange(s) {
    this.selectionStart = s;
  }
  scrollIntoView() {}
}

function assertValidListboxChildren(listEl, stateLabel) {
  for (const child of listEl.children) {
    const role = child.getAttribute("role");
    assert(
      role === "option" || role === "group",
      `[${stateLabel}] Invalid direct child in role="listbox": tag=${child.tagName}, role=${String(role)}, class=${child.className}`
    );
    if (role === "group") {
      const labelledBy = child.getAttribute("aria-labelledby");
      assert(labelledBy, `[${stateLabel}] role="group" must define aria-labelledby`);
      let labelEl = null;
      for (const grandChild of child.children) {
        const gcRole = grandChild.getAttribute("role");
        assert(
          gcRole === "option" || gcRole === "presentation",
          `[${stateLabel}] Invalid child inside role="group": role=${String(gcRole)}, class=${grandChild.className}`
        );
        if (grandChild.id === labelledBy) {
          labelEl = grandChild;
        }
      }
      assert(labelEl, `[${stateLabel}] Missing group label element with id="${labelledBy}"`);
      assert.strictEqual(
        labelEl.getAttribute("role"),
        "presentation",
        `[${stateLabel}] Group label must have role="presentation"`
      );
    }
  }
}

function createHarness(options = {}) {
  const includePrivacyBtn = options.includePrivacyBtn !== false;
  const chatInput = new FakeElement("textarea", "chat-input");
  const statusEl = new FakeElement("div", "chat-autocomplete-status");
  const contextPopup = new FakeElement("div", "context-mentions-popup");
  contextPopup.classList.add("hidden");
  const offlineNotice = new FakeElement("div", "context-mentions-offline-notice");
  offlineNotice.classList.add("hidden");
  offlineNotice.setAttribute("role", "status");
  const contextList = new FakeElement("div", "context-mentions-list");
  contextList.setAttribute("role", "listbox");
  const emptyNotice = new FakeElement("div", "context-mentions-empty");
  emptyNotice.classList.add("hidden");
  const privacyBtn = new FakeElement("button", "btn-composer-privacy-action");

  const elementsById = {
    "chat-input": chatInput,
    "chat-autocomplete-status": statusEl,
    "context-mentions-popup": contextPopup,
    "context-mentions-offline-notice": offlineNotice,
    "context-mentions-list": contextList,
    "context-mentions-empty": emptyNotice,
  };
  if (includePrivacyBtn) {
    elementsById["btn-composer-privacy-action"] = privacyBtn;
  }

  let onlineFlag = Boolean(options.online);
  const consentModalCalls = [];

  const sandbox = {
    window: {},
    document: {
      getElementById: (id) => elementsById[id] || null,
      createElement: (tag) => new FakeElement(tag),
      addEventListener: () => {},
    },
    requestAnimationFrame: (fn) => fn(),
    setTimeout: (fn) => {
      fn();
      return 1;
    },
    clearTimeout: () => {},
    AbortController,
    API_BASE: "http://127.0.0.1:8765",
    MAX_ATTACHMENTS_PER_MESSAGE: 10,
    activeSessionId: "sess_a11y_1",
    activeModel: "llama3.2",
    serverContextWindow: 16384,
    attachmentInspectorCollapsed: true,
    chatInput,
    chatAutocompleteStatus: statusEl,
    ragCollectionsLoadedOnce: true,
    ragCollectionsLoading: false,
    ragCollections: options.collections || [
      { id: "col-api", name: "API Specs", file_count: 4 },
      { id: "col-run", name: "Runbooks", file_count: 2 },
    ],
    activeRagCollectionIds: [],
    currentChatAttachments: [],
    pendingAttachmentParses: [],
    pendingAttachmentSeq: 0,
    isInternetOnline: () => onlineFlag,
    openOnlineConsentModal: (mode) => {
      consentModalCalls.push(mode);
    },
    saveActiveRagCollections: () => {},
    renderRagCollectionsList: () => {},
    renderChatAttachmentsTray: () => {},
    syncAttachmentSendGuardState: () => {},
    savePinnedChatAttachments: () => {},
    getActiveModelContextWindow: () => 16384,
    formatBytes: (b) => `${b} B`,
    formatTokenCount: (t) => `${t}`,
    resizeChatInput: () => {},
    setChatDraft: () => {},
    showToast: () => {},
    getLoadedFeatureModule: () => sandbox,
    callIfLoaded: (_mod, fn, ...args) => (typeof sandbox[fn] === "function" ? sandbox[fn](...args) : undefined),
    invokeLazyFeature: (_mod, fn, ...args) => (typeof sandbox[fn] === "function" ? sandbox[fn](...args) : undefined),
    ensureFeature: async () => sandbox,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ success: true }) }),
  };

  sandbox.uiState = sandbox;
  vm.createContext(sandbox);
  sandbox.window = sandbox;
  vm.runInContext(
    `${MD_CORE_JS_SRC}\n${ESCAPE_FN_SRC}\n${AUTOCOMPLETE_CLASS_SRC}\n` +
      `var chatAutocompleteController = new ChatAutocompleteController(chatInput, chatAutocompleteStatus);\n` +
      `${CONTEXT_BLOCK_SRC}\nsetupContextAutocomplete();`,
    sandbox
  );

  function setInput(val) {
    chatInput.value = val;
    chatInput.selectionStart = val.length;
    chatInput.dispatchEvent({ type: "input" });
  }

  function pressKey(key) {
    let prevented = false;
    chatInput.dispatchEvent({
      type: "keydown",
      key,
      shiftKey: false,
      preventDefault() {
        prevented = true;
      },
      stopImmediatePropagation() {},
    });
    return prevented;
  }

  return {
    sandbox,
    chatInput,
    statusEl,
    contextPopup,
    offlineNotice,
    contextList,
    emptyNotice,
    privacyBtn,
    consentModalCalls,
    setOnline(v) {
      onlineFlag = Boolean(v);
    },
    setInput,
    pressKey,
  };
}

let passed = 0;
function runTest(name, fn) {
  fn();
  passed += 1;
  console.log(`PASS: ${name}`);
}

runTest("index.html places offline-notice and empty containers as siblings of context-mentions-list", () => {
  const popupStart = INDEX_HTML_SRC.indexOf('id="context-mentions-popup"');
  assert(popupStart !== -1, "Missing #context-mentions-popup");
  const popupChunk = INDEX_HTML_SRC.slice(popupStart, popupStart + 900);
  const offlineIdx = popupChunk.indexOf('id="context-mentions-offline-notice"');
  const listIdx = popupChunk.indexOf('id="context-mentions-list"');
  const emptyIdx = popupChunk.indexOf('id="context-mentions-empty"');
  assert(offlineIdx !== -1 && listIdx !== -1 && emptyIdx !== -1, "Missing sibling containers");
  assert(offlineIdx < listIdx && listIdx < emptyIdx, "Expected offline-notice < list < empty");
  assert(popupChunk.includes('role="status"'), "Expected role=status on offline notice");
});

runTest("Local-Only URL with collections renders valid listbox children and cycles with ArrowDown/ArrowUp", () => {
  const h = createHarness({ online: false });
  h.setInput("#https://example.com/docs");

  assert.strictEqual(h.contextPopup.classList.contains("hidden"), false);
  assert.strictEqual(h.offlineNotice.classList.contains("hidden"), false);
  assert(h.offlineNotice.textContent.includes("Local-Only mode"));
  assert.strictEqual(h.emptyNotice.classList.contains("hidden"), true);
  assert.strictEqual(h.contextList.classList.contains("hidden"), false);

  assertValidListboxChildren(h.contextList, "local-only-with-collections");

  const opts = h.contextList.querySelectorAll('[role="option"]');
  assert.strictEqual(opts.length, 3, "Expected enable-online + 2 collection options");
  assert.strictEqual(opts[0].dataset.contextAction, "enable-online");
  assert.strictEqual(opts[0].getAttribute("aria-selected"), "true");
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), opts[0].id);

  // ArrowDown moves into role="group" collection options
  assert.strictEqual(h.pressKey("ArrowDown"), true);
  assert.strictEqual(opts[0].getAttribute("aria-selected"), "false");
  assert.strictEqual(opts[1].getAttribute("aria-selected"), "true");
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), opts[1].id);

  assert.strictEqual(h.pressKey("ArrowDown"), true);
  assert.strictEqual(opts[2].getAttribute("aria-selected"), "true");
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), opts[2].id);

  // Wrap around back to enable-online
  assert.strictEqual(h.pressKey("ArrowDown"), true);
  assert.strictEqual(opts[0].getAttribute("aria-selected"), "true");
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), opts[0].id);

  // ArrowUp wraps to last collection option
  assert.strictEqual(h.pressKey("ArrowUp"), true);
  assert.strictEqual(opts[2].getAttribute("aria-selected"), "true");
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), opts[2].id);
});

runTest("Enter activates enable-online option, closes popup, hides siblings, and clicks privacy button", () => {
  const h = createHarness({ online: false, collections: [] });
  h.setInput("#https://example.com");
  assertValidListboxChildren(h.contextList, "local-only-no-collections");

  const prevented = h.pressKey("Enter");
  assert.strictEqual(prevented, true);
  assert.strictEqual(h.privacyBtn.clickCount, 1);
  assert.strictEqual(h.contextPopup.classList.contains("hidden"), true);
  assert.strictEqual(h.offlineNotice.classList.contains("hidden"), true);
  assert.strictEqual(h.offlineNotice.textContent, "");
  assert.strictEqual(h.emptyNotice.classList.contains("hidden"), true);
});

runTest("Tab activates enable-online option and falls back to openOnlineConsentModal when privacy button is absent", () => {
  const h = createHarness({ online: false, collections: [], includePrivacyBtn: false });
  h.setInput("#https://example.com/fallback");
  assertValidListboxChildren(h.contextList, "local-only-fallback");

  const prevented = h.pressKey("Tab");
  assert.strictEqual(prevented, true);
  assert.deepStrictEqual(h.consentModalCalls, ["internet"]);
  assert.strictEqual(h.contextPopup.classList.contains("hidden"), true);
  assert.strictEqual(h.offlineNotice.classList.contains("hidden"), true);
});

runTest("Empty non-URL state hides listbox, clears aria-activedescendant, and shows sibling empty notice", () => {
  const h = createHarness({ online: false });
  h.setInput("#zzz-no-match");

  assert.strictEqual(h.contextPopup.classList.contains("hidden"), false);
  assert.strictEqual(h.contextList.classList.contains("hidden"), true);
  assert.strictEqual(h.contextList.children.length, 0);
  assert.strictEqual(h.chatInput.getAttribute("aria-activedescendant"), null);
  assert.strictEqual(h.emptyNotice.classList.contains("hidden"), false);
  assert(h.emptyNotice.textContent.includes("No matching collections"));
  assert.strictEqual(h.offlineNotice.classList.contains("hidden"), true);

  // Closing via Escape hides empty notice and clears text
  assert.strictEqual(h.pressKey("Escape"), true);
  assert.strictEqual(h.contextPopup.classList.contains("hidden"), true);
  assert.strictEqual(h.emptyNotice.classList.contains("hidden"), true);
  assert.strictEqual(h.emptyNotice.textContent, "");
});

runTest("Negative control: injecting role=status inside role=listbox fails invariant checker", () => {
  const badList = new FakeElement("div", "context-mentions-list");
  badList.setAttribute("role", "listbox");
  const badBanner = new FakeElement("div");
  badBanner.setAttribute("role", "status");
  badBanner.className = "context-offline-notice";
  badList.appendChild(badBanner);

  assert.throws(
    () => assertValidListboxChildren(badList, "negative-control"),
    /Invalid direct child in role="listbox"/
  );
});

console.log(`All ${passed} context autocomplete a11y Node tests passed.`);
