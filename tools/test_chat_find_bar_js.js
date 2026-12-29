#!/usr/bin/env node
"use strict";

/**
 * Focused behavioral tests for the floating Ctrl+F in-chat find bar in desktop/ui/app.js.
 *
 * Exercises the real functions extracted from desktop/ui/app.js against a lightweight DOM harness:
 *  1. Ctrl+F / Cmd+F opens find bar on chat tab and does NOT hijack Ctrl+F on non-chat tabs (projects)
 *  2. Ctrl+Shift+F / Cmd+Shift+F expands collapsed sidebar and focuses #chat-history-search
 *  3. Case-insensitive text-node highlighting, X of Y counting, Enter / Shift+Enter, wrap-around, scrollIntoView
 *  4. Negative controls: skips buttons/script/style/OpenUI shadow roots, XSS-safe literal matching, regex metachar safety, max-match cap
 *  5. Escape closes find bar before stopping generation & hasOpenOverlayForEscape() registration
 *  6. Query clear, bar close, and session switch unwrap all <mark> nodes and call parent.normalize()
 *  7. Debounced re-indexing when streaming appends tokens while find bar is open
 *  8. Command Palette Saved Chat selection hands off active query to openChatFindBar()
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("./_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const APP_JS_SRC = readAllUiModulesSource();

function extractSlice(src, startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  assert.notEqual(startIdx, -1, `Could not find start marker: ${startMarker}`);
  const endIdx = endMarker ? src.indexOf(endMarker, startIdx + startMarker.length) : src.length;
  assert.notEqual(endIdx, -1, `Could not find end marker: ${endMarker}`);
  return src.slice(startIdx, endIdx);
}

class FakeClassList {
  constructor(el) {
    this._el = el;
    this._set = new Set();
  }
  _syncFromAttr(val) {
    this._set = new Set(String(val || "").split(/\s+/).filter(Boolean));
  }
  _syncToAttr() {
    this._el._attrs.class = Array.from(this._set).join(" ");
  }
  add(...names) {
    names.forEach((n) => {
      if (n) this._set.add(n);
    });
    this._syncToAttr();
  }
  remove(...names) {
    names.forEach((n) => this._set.delete(n));
    this._syncToAttr();
  }
  toggle(name, force) {
    if (force === undefined) {
      if (this._set.has(name)) {
        this._set.delete(name);
        this._syncToAttr();
        return false;
      }
      this._set.add(name);
      this._syncToAttr();
      return true;
    }
    if (force) this._set.add(name);
    else this._set.delete(name);
    this._syncToAttr();
    return Boolean(force);
  }
  contains(name) {
    return this._set.has(name);
  }
}

class FakeNode {
  constructor(nodeType, doc) {
    this.nodeType = nodeType;
    this._doc = doc;
    this.parentNode = null;
    this.childNodes = [];
  }
  get firstChild() {
    return this.childNodes.length ? this.childNodes[0] : null;
  }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur === this._doc.body) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  appendChild(child) {
    if (!child) return child;
    if (child.nodeType === 11) {
      const moved = child.childNodes.slice();
      for (const n of moved) {
        child.removeChild(n);
        this.appendChild(n);
      }
      return child;
    }
    if (child.parentNode) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.childNodes.push(child);
    return child;
  }
  insertBefore(newNode, refNode) {
    if (!refNode) return this.appendChild(newNode);
    const idx = this.childNodes.indexOf(refNode);
    if (idx === -1) return this.appendChild(newNode);
    if (newNode.nodeType === 11) {
      const moved = newNode.childNodes.slice();
      let offset = 0;
      for (const n of moved) {
        newNode.removeChild(n);
        if (n.parentNode) n.parentNode.removeChild(n);
        n.parentNode = this;
        this.childNodes.splice(idx + offset, 0, n);
        offset += 1;
      }
      return newNode;
    }
    if (newNode.parentNode) {
      newNode.parentNode.removeChild(newNode);
    }
    newNode.parentNode = this;
    const insertIdx = this.childNodes.indexOf(refNode);
    this.childNodes.splice(insertIdx, 0, newNode);
    return newNode;
  }
  removeChild(child) {
    const idx = this.childNodes.indexOf(child);
    if (idx !== -1) {
      this.childNodes.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }
  normalize() {
    this.normalizeCalls = (this.normalizeCalls || 0) + 1;
    let i = 0;
    while (i < this.childNodes.length) {
      const cur = this.childNodes[i];
      if (cur.nodeType === 3) {
        if (!cur.nodeValue) {
          this.removeChild(cur);
          continue;
        }
        while (i + 1 < this.childNodes.length && this.childNodes[i + 1].nodeType === 3) {
          cur.nodeValue += this.childNodes[i + 1].nodeValue;
          this.removeChild(this.childNodes[i + 1]);
        }
      } else if (cur.nodeType === 1) {
        cur.normalize();
      }
      i += 1;
    }
  }
}

class FakeTextNode extends FakeNode {
  constructor(value, doc) {
    super(3, doc);
    this.nodeValue = String(value);
  }
  get textContent() {
    return this.nodeValue;
  }
  set textContent(v) {
    this.nodeValue = String(v);
  }
}

class FakeDocumentFragment extends FakeNode {
  constructor(doc) {
    super(11, doc);
  }
}

class FakeElement extends FakeNode {
  constructor(tagName, doc) {
    super(1, doc);
    this.tagName = String(tagName || "DIV").toUpperCase();
    this._attrs = {};
    this.classList = new FakeClassList(this);
    this.style = {};
    this.dataset = {};
    this.disabled = false;
    this.inert = false;
    this.shadowRoot = null;
    this._value = "";
    this._listeners = {};
    this.scrollCalls = [];
    this.selectCount = 0;
  }
  get id() {
    return this._attrs.id || "";
  }
  set id(v) {
    this.setAttribute("id", v);
  }
  get className() {
    return this._attrs.class || "";
  }
  set className(v) {
    this.setAttribute("class", v);
  }
  get value() {
    return this._value;
  }
  set value(v) {
    this._value = String(v);
  }
  get textContent() {
    return this.childNodes.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.childNodes.forEach((c) => {
      c.parentNode = null;
    });
    this.childNodes = [];
    const s = String(v);
    if (s.length > 0) {
      this.appendChild(new FakeTextNode(s, this._doc));
    }
  }
  setAttribute(name, val) {
    const str = String(val);
    this._attrs[name] = str;
    if (name === "class") this.classList._syncFromAttr(str);
    if (name === "id") this._doc._byId.set(str, this);
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null;
  }
  hasAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this._attrs, name);
  }
  removeAttribute(name) {
    delete this._attrs[name];
  }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  focus() {
    this._doc.activeElement = this;
  }
  select() {
    this.selectCount += 1;
  }
  scrollIntoView(opts) {
    this.scrollCalls.push(opts || {});
  }
  addEventListener(type, fn) {
    if (!this._listeners[type]) this._listeners[type] = [];
    this._listeners[type].push(fn);
  }
  dispatchEvent(ev) {
    const event = Object.assign(
      {
        defaultPrevented: false,
        propagationStopped: false,
        target: this,
        preventDefault() {
          this.defaultPrevented = true;
        },
        stopPropagation() {
          this.propagationStopped = true;
        },
      },
      ev
    );
    const list = this._listeners[event.type] || [];
    for (const fn of list) {
      fn.call(this, event);
    }
    return event;
  }
  _matchesSimple(selector) {
    if (selector === ".msg-body") return this.classList.contains("msg-body");
    if (selector === "mark.chat-find-match") {
      return this.tagName === "MARK" && this.classList.contains("chat-find-match");
    }
    if (selector === ".modal-backdrop") return this.classList.contains("modal-backdrop");
    if (selector === ".edit-msg-textarea") return this.classList.contains("edit-msg-textarea");
    if (selector === "img") return this.tagName === "IMG";
    return false;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType === 1) {
          if (child._matchesSimple(selector)) out.push(child);
          walk(child);
        }
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    const all = this.querySelectorAll(selector);
    return all.length ? all[0] : null;
  }
}

function createFakeDocument() {
  const doc = {
    _byId: new Map(),
    activeElement: null,
    createElement(tag) {
      return new FakeElement(tag, doc);
    },
    createTextNode(text) {
      return new FakeTextNode(text, doc);
    },
    createDocumentFragment() {
      return new FakeDocumentFragment(doc);
    },
    getElementById(id) {
      return doc._byId.get(id) || null;
    },
    querySelectorAll(sel) {
      return doc.body.querySelectorAll(sel);
    },
    querySelector(sel) {
      return doc.body.querySelector(sel);
    },
  };
  doc.body = new FakeElement("BODY", doc);
  return doc;
}

function createHarness() {
  const document = createFakeDocument();

  const chatInput = document.createElement("textarea");
  chatInput.id = "chat-input";
  document.body.appendChild(chatInput);

  const sidebar = document.createElement("aside");
  sidebar.id = "chat-history-sidebar";
  sidebar.classList.add("collapsed");
  sidebar.inert = true;
  const sidebarSearch = document.createElement("input");
  sidebarSearch.id = "chat-history-search";
  sidebar.appendChild(sidebarSearch);
  document.body.appendChild(sidebar);

  const findBar = document.createElement("div");
  findBar.id = "chat-find-bar";
  findBar.classList.add("chat-find-bar", "hidden");
  findBar.setAttribute("aria-hidden", "true");
  findBar.inert = true;

  const findInput = document.createElement("input");
  findInput.id = "chat-find-input";
  const findCount = document.createElement("span");
  findCount.id = "chat-find-count";
  const prevBtn = document.createElement("button");
  prevBtn.id = "btn-chat-find-prev";
  prevBtn.disabled = true;
  const nextBtn = document.createElement("button");
  nextBtn.id = "btn-chat-find-next";
  nextBtn.disabled = true;
  const closeBtn = document.createElement("button");
  closeBtn.id = "btn-chat-find-close";

  findBar.appendChild(findInput);
  findBar.appendChild(findCount);
  findBar.appendChild(prevBtn);
  findBar.appendChild(nextBtn);
  findBar.appendChild(closeBtn);
  document.body.appendChild(findBar);

  const messagesList = document.createElement("div");
  messagesList.id = "messages-list";
  document.body.appendChild(messagesList);

  const pendingTimers = [];
  let timerIdSeq = 1;
  const observers = [];

  class FakeMutationObserver {
    constructor(cb) {
      this._cb = cb;
      this.connected = false;
      observers.push(this);
    }
    observe() {
      this.connected = true;
    }
    disconnect() {
      this.connected = false;
    }
    trigger() {
      if (this.connected) this._cb([]);
    }
  }

  let sidebarCollapsed = true;
  let activeTab = "chat";
  const switchedTabs = [];
  const switchedSessions = [];
  let stopGenCalls = 0;

  const context = {
    document,
    window: {
      innerWidth: 1440,
      addEventListener() {},
    },
    MutationObserver: FakeMutationObserver,
    Set,
    Array,
    Math,
    Number,
    String,
    Boolean,
    Object,
    setTimeout(fn, ms) {
      const id = timerIdSeq++;
      pendingTimers.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout(id) {
      const item = pendingTimers.find((t) => t.id === id);
      if (item) item.cleared = true;
    },
    get currentTab() {
      return activeTab;
    },
    set currentTab(v) {
      activeTab = v;
    },
    switchTab(tab) {
      activeTab = tab;
      switchedTabs.push(tab);
    },
    setChatHistoryCollapsed(val) {
      sidebarCollapsed = Boolean(val);
      sidebar.classList.toggle("collapsed", sidebarCollapsed);
      sidebar.inert = sidebarCollapsed;
      sidebar.setAttribute("aria-hidden", sidebarCollapsed ? "true" : "false");
    },
    slashCommandsPopup: null,
    mentionAgentsPopup: null,
    contextMentionsPopup: null,
    chatHistorySidebar: sidebar,
    chatInput,
    chatSessions: [],
    activeSessionId: "s1",
    isSessionGenerating: () => true,
    stopCurrentChatGeneration: () => {
      stopGenCalls += 1;
    },
    switchChatSession: async (id) => {
      switchedSessions.push(id);
      context.activeSessionId = id;
    },
    getChatDraft: () => "",
    hasChatDraft: () => false,
    matchesChatSearch: () => true,
    getChatSearchSnippet: () => "matched snippet",
    headerModelSelect: null,
    activeModel: "auto",
  };

  const findSlice = extractSlice(
    APP_JS_SRC,
    "// === IN-CHAT FIND BAR START ===",
    "// === IN-CHAT FIND BAR END ==="
  );
  const escapeSlice = extractSlice(
    APP_JS_SRC,
    "function isElementVisibleOverlay(el) {",
    "function closeTopmostGenericModal() {"
  );

  vm.createContext(context);
  vm.runInContext(findSlice + "\n" + escapeSlice, context);

  return {
    document,
    context,
    elements: {
      chatInput,
      sidebar,
      sidebarSearch,
      findBar,
      findInput,
      findCount,
      prevBtn,
      nextBtn,
      closeBtn,
      messagesList,
    },
    pendingTimers,
    observers,
    getSwitchedTabs: () => switchedTabs,
    getSwitchedSessions: () => switchedSessions,
    getStopGenCalls: () => stopGenCalls,
  };
}

function addMessage(document, messagesList, buildFn) {
  const msg = document.createElement("div");
  msg.classList.add("message");
  const body = document.createElement("div");
  body.classList.add("msg-body");
  buildFn(body);
  msg.appendChild(body);
  messagesList.appendChild(msg);
  return body;
}

// --- Test 1: Matching, X of Y, navigation, wrap-around, scrollIntoView, and 0 of 0 ---
{
  const h = createHarness();
  const { document, context, elements } = h;
  const p1 = addMessage(document, elements.messagesList, (body) => {
    const p = document.createElement("p");
    p.textContent = "Should we add a simple Retry loop?";
    body.appendChild(p);
  }).childNodes[0];
  addMessage(document, elements.messagesList, (body) => {
    const p = document.createElement("p");
    p.textContent = "Each retry spaces out under load, and a final RETRY catches flakes.";
    body.appendChild(p);
  });

  elements.chatInput.focus();
  assert.equal(context.openChatFindBar(), true);
  assert.equal(elements.findBar.classList.contains("hidden"), false);
  assert.equal(elements.findBar.inert, false);
  assert.equal(elements.findBar.getAttribute("aria-hidden"), "false");
  assert.equal(document.activeElement, elements.findInput);
  assert.equal(context.hasOpenOverlayForEscape(), true);

  elements.findInput.value = "retry";
  elements.findInput.dispatchEvent({ type: "input" });
  assert.equal(elements.findCount.textContent, "1 of 3");
  assert.equal(elements.prevBtn.disabled, false);
  assert.equal(elements.nextBtn.disabled, false);

  const marks = elements.messagesList.querySelectorAll("mark.chat-find-match");
  assert.equal(marks.length, 3);
  assert.equal(marks[0].classList.contains("is-active"), true);
  assert.equal(marks[0].textContent, "Retry");
  assert.equal(marks[0].scrollCalls.length, 1);
  assert.equal(marks[0].scrollCalls[0].block, "center");

  // Enter -> next match (2 of 3)
  elements.findInput.dispatchEvent({ type: "keydown", key: "Enter", shiftKey: false });
  assert.equal(elements.findCount.textContent, "2 of 3");
  assert.equal(marks[0].classList.contains("is-active"), false);
  assert.equal(marks[1].classList.contains("is-active"), true);

  // Next button -> 3 of 3, then wrap around -> 1 of 3
  elements.nextBtn.dispatchEvent({ type: "click" });
  assert.equal(elements.findCount.textContent, "3 of 3");
  assert.equal(marks[2].classList.contains("is-active"), true);

  elements.nextBtn.dispatchEvent({ type: "click" });
  assert.equal(elements.findCount.textContent, "1 of 3");
  assert.equal(marks[0].classList.contains("is-active"), true);

  // Shift+Enter -> wrap backward to 3 of 3
  elements.findInput.dispatchEvent({ type: "keydown", key: "Enter", shiftKey: true });
  assert.equal(elements.findCount.textContent, "3 of 3");
  assert.equal(marks[2].classList.contains("is-active"), true);

  // Non-matching query -> 0 of 0 and disabled buttons
  elements.findInput.value = "nonexistent-token-xyz";
  elements.findInput.dispatchEvent({ type: "input" });
  assert.equal(elements.findCount.textContent, "0 of 0");
  assert.equal(elements.findCount.classList.contains("is-empty-result"), true);
  assert.equal(elements.prevBtn.disabled, true);
  assert.equal(elements.nextBtn.disabled, true);
  assert.equal(elements.messagesList.querySelectorAll("mark.chat-find-match").length, 0);

  // Escape inside input closes bar, restores focus, and calls normalize()
  elements.findInput.value = "retry";
  elements.findInput.dispatchEvent({ type: "input" });
  assert.equal(elements.messagesList.querySelectorAll("mark.chat-find-match").length, 3);
  const normBefore = p1.normalizeCalls || 0;
  const escEv = elements.findInput.dispatchEvent({ type: "keydown", key: "Escape" });
  assert.equal(escEv.defaultPrevented, true);
  assert.equal(elements.findBar.classList.contains("hidden"), true);
  assert.equal(elements.findBar.inert, true);
  assert.equal(context.hasOpenOverlayForEscape(), false);
  assert.equal(elements.messagesList.querySelectorAll("mark.chat-find-match").length, 0);
  assert.ok((p1.normalizeCalls || 0) > normBefore, "Expected parent.normalize() on close");
  assert.equal(p1.childNodes.length, 1, "Expected merged single text node after normalize()");
  assert.equal(p1.textContent, "Should we add a simple Retry loop?");
  assert.equal(document.activeElement, elements.chatInput);
}

// --- Test 2: Negative controls (skipped tags/widgets, shadowRoot, XSS literal, regex chars, max-match cap) ---
{
  const h = createHarness();
  const { document, context, elements } = h;
  addMessage(document, elements.messagesList, (body) => {
    const p = document.createElement("p");
    p.textContent = "Visible retry [a-z]+( literal <img src=x onerror=alert(1)>";
    body.appendChild(p);

    const btn = document.createElement("button");
    btn.textContent = "retry button";
    body.appendChild(btn);

    const script = document.createElement("script");
    script.textContent = "const retry = 1;";
    body.appendChild(script);

    const style = document.createElement("style");
    style.textContent = ".retry { color: red; }";
    body.appendChild(style);

    const openUi = document.createElement("div");
    openUi.classList.add("openui-host");
    openUi.shadowRoot = {};
    openUi.textContent = "retry inside openui shadow host";
    body.appendChild(openUi);
  });

  context.openChatFindBar("retry");
  assert.equal(elements.messagesList.querySelectorAll("mark.chat-find-match").length, 1);
  assert.equal(elements.findCount.textContent, "1 of 1");

  // Regex metacharacters match literally without throwing
  assert.equal(context.applyChatFindHighlights("[a-z]+("), 1);
  assert.equal(elements.findCount.textContent, "1 of 1");

  // XSS payload treated strictly as plain text
  assert.equal(context.applyChatFindHighlights("<img src=x onerror=alert(1)>"), 1);
  assert.equal(elements.messagesList.querySelectorAll("img").length, 0);

  // Max-match cap prevents DOM DoS
  const spamBody = addMessage(document, elements.messagesList, (body) => {
    const p = document.createElement("p");
    p.textContent = "a".repeat(3500);
    body.appendChild(p);
  });
  const capped = context.applyChatFindHighlights("a");
  assert.equal(capped, 2000, "Expected CHAT_FIND_MAX_MATCHES cap of 2000");
  assert.equal(spamBody.querySelectorAll("mark.chat-find-match").length <= 2000, true);
}

// --- Test 3: Debounced re-indexing during streaming ---
{
  const h = createHarness();
  const { document, context, elements, pendingTimers, observers } = h;
  const body = addMessage(document, elements.messagesList, (b) => {
    const p = document.createElement("p");
    p.textContent = "first token";
    b.appendChild(p);
  });

  context.openChatFindBar("token");
  assert.equal(elements.findCount.textContent, "1 of 1");
  assert.equal(observers.length > 0, true);

  // Simulate streaming appending a second token
  const p2 = document.createElement("p");
  p2.textContent = "second token arrived";
  body.appendChild(p2);
  observers[observers.length - 1].trigger();
  assert.equal(pendingTimers.length, 1);
  assert.equal(pendingTimers[0].ms, 120);

  // Flush debounce timer -> count updates without yanking scroll
  pendingTimers[0].fn();
  assert.equal(elements.findCount.textContent, "1 of 2");
}

// --- Test 4: Ctrl+Shift+F expands collapsed sidebar and focuses #chat-history-search ---
{
  const h = createHarness();
  const { document, context, elements } = h;
  context.currentTab = "projects";
  assert.equal(elements.sidebar.classList.contains("collapsed"), true);
  assert.equal(context.focusSidebarChatSearch(), true);
  assert.equal(context.currentTab, "chat");
  assert.equal(elements.sidebar.classList.contains("collapsed"), false);
  assert.equal(elements.sidebar.inert, false);
  assert.equal(document.activeElement, elements.sidebarSearch);
  assert.equal(elements.sidebarSearch.selectCount, 1);
}

// --- Test 5: Source-level verification of Ctrl+F tab guard, Escape precedence, loadSessionMessages cleanup, and Command Palette handoff ---
{
  assert.ok(
    APP_JS_SRC.includes('if (currentTab === "chat" && typeof openChatFindBar === "function")'),
    "Ctrl+F must be scoped to currentTab === 'chat' so Projects editor is not hijacked"
  );
  assert.ok(
    APP_JS_SRC.includes('keys: "Ctrl+F"') && APP_JS_SRC.includes('keys: "Ctrl+Shift+F"'),
    "KEYBOARD_SHORTCUTS must document Ctrl+F and Ctrl+Shift+F"
  );
  const loadIdx = APP_JS_SRC.indexOf("function loadSessionMessages(session)");
  const loadBody = APP_JS_SRC.slice(loadIdx, loadIdx + 1200);
  assert.ok(
    loadBody.includes("clearChatFindHighlights()"),
    "loadSessionMessages must call clearChatFindHighlights() before clearing #messages-list"
  );
  const paletteIdx = APP_JS_SRC.indexOf("// 2. SAVED CHATS");
  const paletteEndIdx = APP_JS_SRC.indexOf("// 3. SWITCH MODEL", paletteIdx);
  const paletteSlice = APP_JS_SRC.slice(paletteIdx, paletteEndIdx > paletteIdx ? paletteEndIdx : paletteIdx + 2000);
  assert.ok(
    paletteSlice.includes("await switchChatSession(s.id)") &&
      paletteSlice.includes("if (q && bodySnippet && typeof openChatFindBar === \"function\")") &&
      paletteSlice.includes("openChatFindBar(String(rawQuery || \"\").trim())"),
    "Command Palette Saved Chat selection must hand off body-matched search queries to openChatFindBar while preserving #chat-input focus for title-only matches"
  );
}

console.log("PASS: test_chat_find_bar_js (all in-chat find bar behavioral tests passed)");
