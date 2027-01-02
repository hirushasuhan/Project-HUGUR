"""Automated behavioral, benchmark, and negative-control tests for progressive tail-first
history rendering with off-thread Markdown parsing and lazy rich hydration.

Executes the real `desktop/ui/app.js`, `desktop/ui/markdown_core.js`,
`desktop/ui/markdown_worker.js`, and `desktop/ui/rich_render.js` code inside Node.js `vm`
to verify:
  1. Tail-first windowing: `loadSessionMessages` on 50, 200, and 500-message sessions only
     renders the newest tail window (<= 16 messages) synchronously, cutting synchronous
     switch duration by >= 75% compared to upfront full-session rendering.
  2. Lazy viewport hydration: zero off-screen messages call `hydrateContainer` before
     approaching the visible viewport; only intersecting targets hydrate once.
  3. Progressive prepend & scroll anchoring: older chunks prepend in ascending order,
     anchor `scrollTop` by exact `scrollHeight` delta when scrolled up, and produce a
     final DOM order 100% identical to `session.messages`.
  4. Off-thread worker parsing & fallback: historical assistant messages dispatch
     `parse_chunk` through `markdown_worker.js` (with lazy `hljs` + `katex` pre-rendering)
     when Workers are available, and fall back cleanly to synchronous `formatMarkdown`
     when Workers are unavailable.
  5. Stale session cancellation: rapid back-to-back `loadSessionMessages` calls cancel
     pending timers, disconnect active `IntersectionObserver` instances, invalidate worker
     jobs, and drop late worker responses so zero stale nodes leak across sessions.
  6. In-chat Ctrl+F flush: `applyChatFindHighlights` flushes unloaded older chunks and
     pending async Markdown slots before scanning `.msg-body`.
  7. XSS negative control: malicious HTML/script payloads stay safely escaped in both
     the immediate async placeholder and final worker-parsed HTML.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"
MARKDOWN_CORE_JS = REPO_ROOT / "desktop" / "ui" / "markdown_core.js"
MARKDOWN_WORKER_JS = REPO_ROOT / "desktop" / "ui" / "markdown_worker.js"
RICH_RENDER_JS = REPO_ROOT / "desktop" / "ui" / "rich_render.js"

NODE_SUITE = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { performance } = require("node:perf_hooks");

const REPO = process.env.REPO_ROOT;
const UI_DIR = path.join(REPO, "desktop", "ui");
const MODULES_DIR = path.join(UI_DIR, "modules");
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
const APP_SRC = readAllUiModulesSource();
const CORE_SRC = fs.readFileSync(path.join(UI_DIR, "markdown_core.js"), "utf8");
const WORKER_SRC = fs.readFileSync(path.join(UI_DIR, "markdown_worker.js"), "utf8");
const RICH_SRC = fs.readFileSync(path.join(UI_DIR, "rich_render.js"), "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`^function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

function extractSlice(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  if (s === -1) throw new Error(`Start marker not found: ${startMarker}`);
  const e = src.indexOf(endMarker, s + startMarker.length);
  if (e === -1) throw new Error(`End marker not found: ${endMarker}`);
  return src.slice(s, e);
}

function makeTechnicalSession(id, count) {
  const messages = [];
  for (let i = 0; i < count; i++) {
    if (i % 2 === 0) {
      messages.push({
        id: `${id}_u_${i}`,
        role: "user",
        text: `Turn ${i}: Discuss unique_marker_${id}_${i} and algorithm details.`,
        timestamp: "10:00",
      });
    } else {
      messages.push({
        id: `${id}_a_${i}`,
        role: "assistant",
        text: [
          `### Step ${i} (${id})`,
          `Formula $E = mc^2 + ${i}$ and unique_answer_${id}_${i}.`,
          "```python",
          `def step_${i}(x):`,
          `    return x + ${i}`,
          "```",
          "```mermaid",
          `graph LR`,
          `  A${i} --> B${i}`,
          "```",
        ].join("\n\n"),
        userPrompt: `Turn ${i - 1}`,
        timestamp: "10:01",
        follow_ups: i === count - 1 ? [`Follow-up for ${id}`] : [],
      });
    }
  }
  return { id, title: `Session ${id}`, messages };
}

class MiniTextNode {
  constructor(val) {
    this.nodeType = 3;
    this.nodeValue = String(val);
    this.parentNode = null;
  }
  get textContent() { return this.nodeValue; }
}

class MiniEl {
  constructor(tag) {
    this.tagName = String(tag || "DIV").toUpperCase();
    this.nodeType = tag === "#fragment" ? 11 : 1;
    this.children = [];
    this.childNodes = this.children;
    this.parentNode = null;
    this.dataset = {};
    this._attrs = {};
    this._innerHTML = "";
    this.id = "";
    this.className = "";
    this.scrollTop = 0;
    this.clientHeight = 800;
    this.offsetTop = 0;
    this._slotEl = null;
    this._bodyEl = null;
    this.classList = {
      _s: new Set(),
      add(...a) { a.forEach((x) => this._s.add(x)); },
      remove(...a) { a.forEach((x) => this._s.delete(x)); },
      contains(x) { return this._s.has(x); },
      toggle(x, f) {
        if (f === undefined) {
          if (this._s.has(x)) this._s.delete(x); else this._s.add(x);
        } else if (f) this._s.add(x); else this._s.delete(x);
      },
    };
  }
  get firstChild() { return this.children[0] || null; }
  get scrollHeight() { return this.children.length * 160; }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur._isRoot) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  get textContent() {
    if (this._innerHTML) return this._innerHTML.replace(/<[^>]+>/g, " ");
    return this.children.map((c) => c.textContent || "").join(" ");
  }
  set textContent(v) {
    this._innerHTML = String(v || "");
  }
  setAttribute(k, v) { this._attrs[String(k)] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[String(k)]; }
  appendChild(ch) {
    if (!ch) return ch;
    if (ch.nodeType === 11) {
      for (const c of ch.children.slice()) this.appendChild(c);
      ch.children.length = 0;
      return ch;
    }
    ch.parentNode = this;
    this.children.push(ch);
    return ch;
  }
  insertBefore(ch, ref) {
    if (!ref) return this.appendChild(ch);
    const idx = this.children.indexOf(ref);
    if (idx === -1) return this.appendChild(ch);
    if (ch.nodeType === 11) {
      const moved = ch.children.slice();
      ch.children.length = 0;
      for (let i = 0; i < moved.length; i++) {
        moved[i].parentNode = this;
        this.children.splice(idx + i, 0, moved[i]);
      }
      return ch;
    }
    ch.parentNode = this;
    this.children.splice(idx, 0, ch);
    return ch;
  }
  removeChild(ch) {
    const idx = this.children.indexOf(ch);
    if (idx >= 0) this.children.splice(idx, 1);
    ch.parentNode = null;
    return ch;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (sel === ".message" && String(cur.className).includes("message")) return cur;
      if (sel === ".msg-body" && String(cur.className).includes("msg-body")) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  set innerHTML(v) {
    this._innerHTML = String(v || "");
    if (this._innerHTML === "") {
      for (const ch of this.children) ch.parentNode = null;
      this.children.length = 0;
      this._slotEl = null;
    } else if (this._innerHTML.includes("msg-md-async-slot")) {
      const slot = new MiniEl("div");
      slot.className = "msg-md-async-slot";
      slot.setAttribute("data-md-pending", "true");
      slot.parentNode = this;
      slot._innerHTML = this._innerHTML;
      this._slotEl = slot;
    }
  }
  get innerHTML() { return this._innerHTML; }
  querySelector(sel) {
    if (sel === ".msg-body") return this._bodyEl || null;
    if (sel === ".msg-md-async-slot") return this._slotEl || null;
    if (sel.startsWith('.message.assistant[data-session-msg-id="')) {
      const target = sel.slice('.message.assistant[data-session-msg-id="'.length, -2);
      return this.children.find((c) => c.dataset && c.dataset.sessionMsgId === target) || null;
    }
    return null;
  }
  querySelectorAll(sel) {
    if (
      sel === ".msg-body" ||
      String(sel)
        .split(",")
        .some((part) => part.trim() === ".msg-body")
    ) {
      return this.children.map((c) => c._bodyEl).filter(Boolean);
    }
    if (sel === '.msg-md-async-slot[data-md-pending="true"]') {
      const out = [];
      for (const c of this.children) {
        if (c._bodyEl && c._bodyEl._slotEl && c._bodyEl._slotEl.getAttribute("data-md-pending") === "true") {
          out.push(c._bodyEl._slotEl);
        }
      }
      return out;
    }
    return [];
  }
  matches() { return false; }
  addEventListener() {}
}

function createRealWorkerShim() {
  const workerGlobal = {
    importScripts(...files) {
      for (const rel of files) {
        const full = path.join(UI_DIR, rel);
        const code = fs.readFileSync(full, "utf8");
        vm.runInContext(code, workerCtx, { filename: full });
      }
    },
    postMessage(data) {
      queuedResponses.push(data);
    },
    console,
    Math, Date, Array, Object, String, Number, Boolean, Map, Set, RegExp, Error, JSON,
  };
  workerGlobal.self = workerGlobal;
  workerGlobal.globalThis = workerGlobal;
  const workerCtx = vm.createContext(workerGlobal);
  vm.runInContext(WORKER_SRC, workerCtx, { filename: path.join(UI_DIR, "markdown_worker.js") });

  const incomingMessages = [];
  const queuedResponses = [];
  const postedMessages = [];
  let terminated = false;

  class RealWorkerMock {
    constructor() {
      this.onmessage = null;
      this.onerror = null;
      RealWorkerMock.instances.push(this);
    }
    postMessage(msg) {
      if (terminated) return;
      postedMessages.push(msg);
      incomingMessages.push(msg);
    }
    terminate() {
      terminated = true;
    }
    flushResponses() {
      let delivered = 0;
      while (incomingMessages.length > 0 || queuedResponses.length > 0) {
        if (incomingMessages.length > 0) {
          const nextIn = incomingMessages.shift();
          workerGlobal.onmessage({ data: nextIn });
        }
        while (queuedResponses.length > 0) {
          const resp = queuedResponses.shift();
          if (typeof this.onmessage === "function") {
            this.onmessage({ data: resp });
            delivered += 1;
          }
        }
      }
      return delivered;
    }
  }
  RealWorkerMock.instances = [];
  RealWorkerMock.postedMessages = postedMessages;
  RealWorkerMock.incomingMessages = incomingMessages;
  RealWorkerMock.queuedResponses = queuedResponses;
  return RealWorkerMock;
}

function createHarness(opts = {}) {
  const messagesList = new MiniEl("div");
  messagesList._isRoot = true;
  const timers = new Map();
  let nextTimerId = 1;
  const observers = [];
  const metrics = {
    hydrateCalls: 0,
    hydratedTargets: [],
    formatMarkdownCalls: 0,
    rebuildHistoryCalls: 0,
    syncContextBarCalls: 0,
    ghostFollowUp: null,
  };

  class MockIntersectionObserver {
    constructor(cb, ioOpts) {
      this.cb = cb;
      this.opts = ioOpts;
      this.observed = new Set();
      this.disconnected = false;
      observers.push(this);
    }
    observe(el) {
      if (!this.disconnected) this.observed.add(el);
    }
    unobserve(el) {
      this.observed.delete(el);
    }
    disconnect() {
      this.disconnected = true;
      this.observed.clear();
    }
    triggerIntersect(els) {
      if (this.disconnected) return;
      this.cb(els.map((el) => ({ target: el, isIntersecting: true })));
    }
  }

  const WorkerCtor = opts.useWorker ? createRealWorkerShim() : undefined;

  const sandbox = {
    console, Math, Date, Array, Object, String, Number, Boolean, Map, Set, WeakMap, WeakSet, RegExp, Error, Promise, JSON, parseFloat, encodeURIComponent,
    setTimeout(fn) {
      const id = nextTimerId++;
      timers.set(id, fn);
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    IntersectionObserver: opts.disableObserver ? undefined : MockIntersectionObserver,
    document: {
      documentElement: new MiniEl("html"),
      body: new MiniEl("body"),
      createElement: (t) => new MiniEl(t),
      createDocumentFragment: () => new MiniEl("#fragment"),
      createTextNode: (t) => new MiniTextNode(t),
      getElementById: (id) => messagesList.children.find((c) => c.id === id) || null,
      querySelectorAll: () => [],
    },
    messagesList,
    isMessagesListSticky: true,
    __set_isMessagesListSticky: (v) => { sandbox.isMessagesListSticky = v; return v; },
    __set__ignoreProgrammaticMessagesScroll: (v) => { sandbox._ignoreProgrammaticMessagesScroll = v; return v; },
    __set__programmaticMessagesScrollToken: (v) => { sandbox._programmaticMessagesScrollToken = v; return v; },
    __set__historyRenderGen: (v) => { sandbox._historyRenderGen = v; return v; },
    __set__historyRenderTimer: (v) => { sandbox._historyRenderTimer = v; return v; },
    __set__historyViewportHydrator: (v) => { sandbox._historyViewportHydrator = v; return v; },
    __set_chatHistory: (v) => { sandbox.chatHistory = v; return v; },
    __set_activeSessionId: (v) => { sandbox.activeSessionId = v; return v; },
    _ignoreProgrammaticMessagesScroll: false,
    _programmaticMessagesScrollToken: 0,
    _historyRenderGen: 0,
    _historyRenderTimer: null,
    _historyViewportHydrator: null,
    currentChatTitle: { textContent: "" },
    chatHistory: [],
    activeSessionId: "",
    activeDagState: { sessionId: "" },
    activeChatJobs: new Map(),
    abortPendingFollowupRequest: () => {},
    clearFollowupGhostText: () => { metrics.ghostFollowUp = null; },
    setComposerFollowupGhostText: (t) => { metrics.ghostFollowUp = t; },
    resetActiveDagState: (id) => { sandbox.activeDagState.sessionId = id; },
    setSendButtonState: () => {},
    updateComposerContextBar: () => {},
    fetchAndHydrateSessionDag: () => {},
    ensureMessageId: (m) => { if (!m.id) m.id = "m_" + Math.random(); return m.id; },
    normalizeAssistantVersions: () => {},
    getActiveAssistantVersion: (m) => m,
    isErrorAssistantRecord: () => false,
    appendUserMessage: (text, _att, _tm, aOpts) => {
      const el = new MiniEl("div");
      el.className = "message user";
      const body = new MiniEl("div");
      body.className = "msg-body";
      body.parentNode = el;
      body.innerHTML = `<p>${sandbox.escapeHtml(text)}</p>`;
      el._bodyEl = body;
      (aOpts?.container || messagesList).appendChild(el);
      return el;
    },
    appendAssistantPlaceholder: (id, _isTeam, aOpts) => {
      const el = new MiniEl("div");
      el.className = "message assistant";
      el.id = id;
      const body = new MiniEl("div");
      body.className = "msg-body";
      body.parentNode = el;
      el._bodyEl = body;
      (aOpts?.container || messagesList).appendChild(el);
      return el;
    },
    rebuildChatHistoryFromSession: () => { metrics.rebuildHistoryCalls += 1; },
    getFollowUpPrefs: () => ({ autoGenerate: true, keepInChat: false }),
    syncComposerContextBarFromMessages: () => { metrics.syncContextBarCalls += 1; },
    _scrollMessagesListToBottom: () => { messagesList.scrollTop = 1e9; },
    escapeHtml: (s) => String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
    buildFollowupChipsHtml: (fups) => `<div class="msg-followups-row">${fups.join(",")}</div>`,
    extractStructuredJsonFromReply: () => null,
    renderRichVisualCard: () => "",
    resetStreamingContainerState: () => {},
    buildTelemetryHtml: () => "",
    wireAssistantMessageActionButtons: () => {},
    renderVersionSwitcherHtml: () => "",
    renderDagVersionSwitcherHtml: () => "",
    buildReadAloudButtonHtml: () => "",
    isResponseWorkflowWorthy: () => false,
    formatAssistantTelemetryBar: () => "",
    formatInferenceTelemetry: () => null,
    wireDevServerStopButtons: () => {},
    bindVersionSwitcher: () => {},
    attachFollowupChipHandlers: () => {},
    updateAssistantError: () => {},
    updateAssistantMessageImage: () => {},
    updateAssistantTeamMessage: () => {},
    renderGenerationStopped: () => {},
    renderStreamingJobPreview: () => {},
    resetAssistantBubbleToLoading: () => {},
    clearChatFindHighlights: () => {},
    getChatFindElements: () => ({ list: messagesList }),
    updateChatFindUi: () => {},
    setActiveChatFindMatch: () => null,
    chatFindState: { query: "", matches: [], activeIndex: -1, isMutating: false, bodyOrder: [], matchesByBody: new Map() },
    CHAT_FIND_MAX_MATCHES: 500,
    collectChatFindTextNodes: (body) => {
      const txt = body._slotEl ? body._slotEl.textContent : body.textContent;
      const node = new MiniTextNode(txt);
      node.parentNode = body;
      body.children = [node];
      return [node];
    },
  };
  if (WorkerCtor) sandbox.Worker = WorkerCtor;
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.uiState = sandbox;

  vm.runInNewContext(CORE_SRC, sandbox);
  vm.runInNewContext(RICH_SRC, sandbox);

  const origFormat = sandbox.HugurMarkdownCore.formatMarkdown;
  sandbox.formatMarkdown = (text) => {
    metrics.formatMarkdownCalls += 1;
    return origFormat(text);
  };
  const origHydrate = sandbox.HugurRichRender.hydrateContainer;
  sandbox.HugurRichRender.hydrateContainer = (body, hOpts) => {
    const ran = origHydrate(body, hOpts);
    if (ran) {
      metrics.hydrateCalls += 1;
      metrics.hydratedTargets.push(body);
    }
    return ran;
  };
  // Ensure createViewportHydrator uses the wrapped hydrateContainer? Actually we track via onHydrate or wrap inside rich_render.
  // Let's also wrap createViewportHydrator to count hydrations triggered by IntersectionObserver:
  const origCreateVH = sandbox.HugurRichRender.createViewportHydrator;
  sandbox.HugurRichRender.createViewportHydrator = (root, vOpts) => {
    const userOnHydrate = vOpts && vOpts.onHydrate;
    return origCreateVH(root, Object.assign({}, vOpts, {
      onHydrate: (target) => {
        metrics.hydrateCalls += 1;
        metrics.hydratedTargets.push(target);
        if (typeof userOnHydrate === "function") userOnHydrate(target);
      },
    }));
  };

  const streamingSlice = extractSlice(APP_SRC, "let _streamingMarkdownClient = null;", "function resetStreamingContainerState(");
  const historySlice = extractSlice(APP_SRC, "function renderAssistantSessionRecord(", "async function switchChatSession(");
  const surfaceSelectorDecl = extractSlice(APP_SRC, "const CHAT_CONTENT_SURFACE_SELECTOR =", "const CHAT_FIND_MAX_MATCHES =");
  const surfaceContainersFn = extractFunction(APP_SRC, "getChatContentSurfaceContainers");
  const updateFn = extractFunction(APP_SRC, "updateAssistantMessage");
  const findHighlightFn = extractFunction(APP_SRC, "highlightChatFindBody");
  const findFn = extractFunction(APP_SRC, "applyChatFindHighlights");
  vm.runInContext(
    [streamingSlice, historySlice, surfaceSelectorDecl, surfaceContainersFn, updateFn, findHighlightFn, findFn].join("\n\n"),
    sandbox
  );

  return {
    sandbox,
    messagesList,
    timers,
    observers,
    metrics,
    WorkerCtor,
    runNextTimer() {
      const first = timers.entries().next();
      if (first.done) return false;
      const [id, fn] = first.value;
      timers.delete(id);
      fn();
      return true;
    },
    drainAllTimers() {
      let count = 0;
      while (timers.size > 0) {
        this.runNextTimer();
        count += 1;
        if (count > 500) throw new Error("Infinite timer loop detected");
      }
      return count;
    },
  };
}

// 1. Tail-first windowing + >=75% speedup + zero upfront off-screen hydration (50, 200, 500 messages)
{
  const hWorker = createHarness({ useWorker: true });
  const s200 = makeTechnicalSession("bench200", 200);

  // Measure upfront full-session baseline (parsing all 100 assistant messages synchronously)
  hWorker.sandbox.loadSessionMessages(makeTechnicalSession("warm", 10));
  const measureBaseline = () => {
    const started = performance.now();
    for (const m of s200.messages) {
      if (m.role === "assistant") {
        hWorker.sandbox.HugurMarkdownCore.formatMarkdown(m.text);
      }
    }
    return performance.now() - started;
  };
  measureBaseline();
  const baselineSamples = Array.from({ length: 5 }, measureBaseline).sort((a, b) => a - b);
  const baselineMs = baselineSamples[2];

  hWorker.metrics.hydrateCalls = 0;
  hWorker.metrics.formatMarkdownCalls = 0;
  hWorker.WorkerCtor.postedMessages.length = 0;

  const measureTail = () => {
    const started = performance.now();
    hWorker.sandbox.loadSessionMessages(s200);
    return performance.now() - started;
  };
  const tailSamples = Array.from({ length: 5 }, measureTail).sort((a, b) => a - b);
  const tailMs = tailSamples[2];

  assert.equal(hWorker.messagesList.children.length, 16, "Must render only the 16-message tail window synchronously");
  assert.equal(hWorker.metrics.hydrateCalls, 0, "Zero off-screen messages may hydrate before viewport intersection");
  assert.equal(hWorker.metrics.formatMarkdownCalls, 0, "Main-thread formatMarkdown must not run when Worker is available");
  assert.ok(hWorker.WorkerCtor.postedMessages.length >= 1, "Must dispatch parse_chunk to markdown_worker.js");
  assert.equal(hWorker.WorkerCtor.postedMessages[0].type, "parse_chunk");
  assert.equal(hWorker.metrics.rebuildHistoryCalls >= 1, true, "rebuildChatHistoryFromSession must be preserved");
  assert.equal(hWorker.metrics.syncContextBarCalls >= 1, true, "syncComposerContextBarFromMessages must be preserved");
  assert.equal(hWorker.metrics.ghostFollowUp, "Follow-up for bench200", "Follow-up ghost text on latest assistant must be preserved");

  const reductionPct = ((baselineMs - tailMs) / Math.max(baselineMs, 0.001)) * 100;
  assert.ok(
    reductionPct >= 75,
    `Expected >= 75% median synchronous blocking reduction on 200 messages, got ${reductionPct.toFixed(1)}% (baseline=${baselineMs.toFixed(2)}ms, tail=${tailMs.toFixed(2)}ms)`
  );

  // Also verify 50 and 500 messages render bounded tail window (16) within 1 frame budget (<16.6ms)
  for (const size of [50, 500]) {
    const s = makeTechnicalSession(`sz_${size}`, size);
    const ts = performance.now();
    hWorker.sandbox.loadSessionMessages(s);
    const dt = performance.now() - ts;
    assert.equal(hWorker.messagesList.children.length, 16, `Size ${size} must render 16 tail messages upfront`);
    assert.ok(dt < 16.6, `Size ${size} synchronous tail paint (${dt.toFixed(2)}ms) exceeded 16.6ms frame budget`);
  }
}

// 2. Progressive prepend scroll anchoring & exact DOM order 0..199
{
  const h = createHarness({ useWorker: false });
  const s200 = makeTechnicalSession("order200", 200);
  h.sandbox.loadSessionMessages(s200);
  assert.equal(h.messagesList.children.length, 16);

  // Simulate user scrolled up (not sticky)
  h.sandbox.isMessagesListSticky = false;
  h.messagesList.scrollTop = 420;
  const prevHeight = h.messagesList.scrollHeight;

  // Prepend one older chunk (16 messages)
  assert.equal(h.runNextTimer(), true);
  assert.equal(h.messagesList.children.length, 32);
  const delta = h.messagesList.scrollHeight - prevHeight;
  assert.equal(delta, 16 * 160);
  assert.equal(h.messagesList.scrollTop, 420 + delta, "scrollTop must anchor by exact scrollHeight delta");

  // Drain all remaining chunks and verify exact DOM order
  h.drainAllTimers();
  assert.equal(h.messagesList.children.length, 200);
  const renderedIds = h.messagesList.children.map((el) => el.dataset.sessionMsgId);
  const expectedIds = s200.messages.map((m) => m.id);
  assert.deepEqual(renderedIds, expectedIds, "Final DOM order must match session.messages[0..199] exactly");

  // Verify IntersectionObserver only hydrates targets that actually intersect
  assert.equal(h.metrics.hydrateCalls, 0, "Zero messages hydrate before viewport intersection");
  const io = h.observers[h.observers.length - 1];
  const visibleBodies = h.messagesList.children.slice(-4).map((el) => el._bodyEl).filter(Boolean);
  io.triggerIntersect(visibleBodies);
  assert.equal(h.metrics.hydrateCalls, visibleBodies.length, "Only intersecting tail bodies should hydrate");
  // Triggering again is idempotent
  io.triggerIntersect(visibleBodies);
  assert.equal(h.metrics.hydrateCalls, visibleBodies.length, "Hydration must remain idempotent");
}

// 3. Off-thread worker pre-renders hljs + katex and delivers parsed HTML; sync fallback works without Worker
{
  const hWorker = createHarness({ useWorker: true });
  const s = makeTechnicalSession("worker_rich", 4);
  hWorker.sandbox.loadSessionMessages(s);
  const workerInst = hWorker.WorkerCtor.instances[0];
  assert.ok(workerInst, "Worker instance must be created");

  // Flush worker responses (worker queues one chunk at a time, so flush until drained)
  let totalDelivered = 0;
  for (let i = 0; i < 10; i++) {
    const d = workerInst.flushResponses();
    totalDelivered += d;
    if (d === 0) break;
  }
  assert.equal(totalDelivered, 2, "2 assistant messages must be parsed via markdown_worker.js");
  const lastAssistant = hWorker.messagesList.children[3];
  const slotHtml = lastAssistant._bodyEl._slotEl.innerHTML;
  assert.ok(slotHtml.includes("hljs"), "Worker must pre-highlight code blocks via lazy hljs.min.js");
  assert.ok(slotHtml.includes("katex"), "Worker must pre-render math via lazy katex.min.js");
  assert.equal(lastAssistant._bodyEl._slotEl.getAttribute("data-md-pending"), null);

  // Fallback when Worker is unavailable
  const hNoWorker = createHarness({ useWorker: false });
  hNoWorker.sandbox.loadSessionMessages(makeTechnicalSession("no_worker", 4));
  const lastNoWorker = hNoWorker.messagesList.children[3];
  assert.ok(lastNoWorker._bodyEl.innerHTML.includes("unique_answer_no_worker_3"));
}

// 4. Rapid session switches drop stale worker responses, cancel timers, and disconnect previous observers
{
  const h = createHarness({ useWorker: true });
  const sesA = makeTechnicalSession("sessionA", 40);
  const sesB = makeTechnicalSession("sessionB", 4);

  h.sandbox.loadSessionMessages(sesA);
  const ioA = h.observers[h.observers.length - 1];
  const workerInst = h.WorkerCtor.instances[0];
  assert.ok(h.timers.size > 0, "Session A must have scheduled chunk timers");
  assert.ok(h.WorkerCtor.incomingMessages.length > 0, "Session A must have queued worker request");

  // Immediately switch to Session B BEFORE Session A's timers or worker responses flush
  h.sandbox.loadSessionMessages(sesB);
  assert.equal(ioA.disconnected, true, "Previous session IntersectionObserver must disconnect on switch");
  assert.equal(h.timers.size, 0, "Previous session chunk timers must be canceled on switch");

  // Flush ALL queued worker responses (including stale Session A responses!)
  for (let i = 0; i < 20; i++) {
    if (workerInst.flushResponses() === 0) break;
  }

  assert.equal(h.messagesList.children.length, 4, "Session B DOM must contain only Session B's 4 messages");
  for (const child of h.messagesList.children) {
    assert.ok(
      child.dataset.sessionMsgId.startsWith("sessionB_"),
      `Stale node leaked from previous session: ${child.dataset.sessionMsgId}`
    );
  }
}

// 5. applyChatFindHighlights flushes unloaded older chunks & pending async worker slots
{
  const h = createHarness({ useWorker: true });
  const ses = makeTechnicalSession("find200", 200);
  h.sandbox.loadSessionMessages(ses);
  assert.equal(h.messagesList.children.length, 16, "Only tail window loaded before Ctrl+F");

  // Search for a token that ONLY exists in message #0 (unloaded older chunk)
  const matchesOld = h.sandbox.applyChatFindHighlights("unique_marker_find200_0");
  assert.equal(h.messagesList.children.length, 200, "Ctrl+F must flush all unloaded older chunks");
  assert.equal(matchesOld, 1, "Ctrl+F must locate match in message #0 after flushing");

  // Also search for a token in the latest assistant message (was pending async worker slot)
  const matchesNew = h.sandbox.applyChatFindHighlights("unique_answer_find200_199");
  assert.equal(matchesNew, 1, "Ctrl+F must resolve pending async Markdown slots");
}

// 6. XSS negative control in placeholder & worker-rendered historical Markdown
{
  const h = createHarness({ useWorker: true });
  const xssSession = {
    id: "xss_ses",
    title: "XSS Test",
    messages: [
      { id: "u0", role: "user", text: "Hello", timestamp: "10:00" },
      {
        id: "a1",
        role: "assistant",
        text: 'Payload: <img src=x onerror=alert(1)> <script>evil()</script> [click](javascript:alert(2))',
        userPrompt: "Hello",
        timestamp: "10:01",
      },
    ],
  };
  h.sandbox.loadSessionMessages(xssSession);
  const body = h.messagesList.children[1]._bodyEl;
  // Check immediate async placeholder escaping
  assert.ok(!body.innerHTML.includes("<script>"), "Placeholder must escape <script>");
  assert.ok(!body.innerHTML.includes("<img src=x"), "Placeholder must escape raw <img>");

  // Flush worker response and check final HTML
  const workerInst = h.WorkerCtor.instances[0];
  workerInst.flushResponses();
  const finalHtml = body._slotEl.innerHTML;
  assert.ok(!finalHtml.includes("<script>"), "Worker HTML must escape <script>");
  assert.ok(!finalHtml.includes("javascript:alert"), "Worker HTML must sanitize javascript: URLs");
}

// 7. Regression: DAG reconciliation cancels pending chunk prepend & sticky mode avoids scrollHeight reads
{
  const h = createHarness({ useWorker: true });
  let scrollHeightReads = 0;
  const origDesc = Object.getOwnPropertyDescriptor(h.messagesList, "scrollHeight") ||
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(h.messagesList), "scrollHeight");
  Object.defineProperty(h.messagesList, "scrollHeight", {
    get() {
      scrollHeightReads += 1;
      return origDesc && typeof origDesc.get === "function"
        ? origDesc.get.call(this)
        : this.children.length * 160;
    },
    configurable: true,
  });

  const s60 = makeTechnicalSession("sticky60", 60);
  h.sandbox.loadSessionMessages(s60);
  assert.equal(h.messagesList.children.length, 16);
  assert.equal(h.sandbox.isMessagesListSticky, true);

  // Sticky chunk prepend and sticky async worker HTML completion must perform 0 scrollHeight reads
  scrollHeightReads = 0;
  assert.equal(h.runNextTimer(), true);
  assert.equal(h.messagesList.children.length, 32);
  const workerInst = h.WorkerCtor.instances[0];
  workerInst.flushResponses();
  assert.equal(
    scrollHeightReads,
    0,
    "Sticky chunk prepend and async worker completion must not read messagesList.scrollHeight"
  );

  // Stopping pending chunk prepend (as applyDagTreeToUi does) must prevent any further chunk timers from prepending
  const countBeforeStop = h.messagesList.children.length;
  h.sandbox._stopPendingHistoryChunkPrepend();
  h.drainAllTimers();
  assert.equal(
    h.messagesList.children.length,
    countBeforeStop,
    "_stopPendingHistoryChunkPrepend must stop all remaining chunk prepends"
  );

  // Verify applyDagTreeToUi invokes _stopPendingHistoryChunkPrepend and _cancelPendingHistoryRender
  const applyDagSrc = APP_SRC.slice(
    APP_SRC.indexOf("function applyDagTreeToUi("),
    APP_SRC.indexOf("async function fetchAndHydrateSessionDag(")
  );
  assert.ok(
    applyDagSrc.includes("_stopPendingHistoryChunkPrepend()"),
    "applyDagTreeToUi must stop pending history chunk prepends before reconciling activePath"
  );
  assert.ok(
    applyDagSrc.includes("_cancelPendingHistoryRender()"),
    "applyDagTreeToUi must cancel pending history renders on empty or cross-session DOM"
  );
}

console.log("PASS: all 7 tail-first history rendering & lazy rich hydration suites passed");
"""


class TestTailFirstHistoryRendering(unittest.TestCase):
    def test_tail_first_history_rendering_and_lazy_hydration(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(
            node, "Node.js is required for desktop UI behavioral tests"
        )
        env = os.environ.copy()
        env["REPO_ROOT"] = str(REPO_ROOT)
        proc = subprocess.run(
            [node, "-"],
            input=NODE_SUITE,
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Tail-first history rendering test failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("PASS:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
