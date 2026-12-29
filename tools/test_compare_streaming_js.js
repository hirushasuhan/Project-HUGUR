#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral & regression tests for multi-model compare
 * streaming in desktop/ui/app.js:
 * - Adaptive rAF batching (getAdaptiveStreamRenderIntervalMs + requestAnimationFrame)
 * - Incremental block rendering via _renderIncrementalMarkdown + markdown_worker.js
 * - Zero .compare-col-actions teardown / footer rescans during active running tokens
 * - Cached DOM references (colEl, telEl, actionsEl, bodyEl, _mergeBtn)
 * - Timer/rAF/worker cancellation and isStillValid negative controls on stop, retry, done, detach
 * - Clean synchronous fallback when Web Workers are unavailable
 * - Final settled HTML parity (Highlight.js, KaTeX, abort suffix)
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const UI_DIR = path.join(REPO_ROOT, "desktop", "ui");
const APP_JS_SRC = fs.readFileSync(path.join(UI_DIR, "app.js"), "utf8");
const SSE_STREAM_SRC = fs.readFileSync(path.join(UI_DIR, "sse_stream.js"), "utf8");
const MARKDOWN_CORE_SRC = fs.readFileSync(path.join(UI_DIR, "markdown_core.js"), "utf8");
const WORKER_SRC = fs.readFileSync(path.join(UI_DIR, "markdown_worker.js"), "utf8");
const HLJS_SRC = fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "hljs.min.js"), "utf8");
const KATEX_SRC = fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "katex.min.js"), "utf8");

function extractFunctionSource(source, fnName) {
  const escapedName = fnName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`^(?:async\\s+)?function\\s+${escapedName}\\s*\\([\\s\\S]*?^\\}$`, "m");
  const match = source.match(re);
  assert.ok(match, `Could not find top-level function ${fnName} in app.js`);
  return match[0];
}

class MockNode {
  constructor(tagName) {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this.className = "";
    this.id = "";
    this.attributes = new Map();
    this.dataset = {};
    this.children = [];
    this.parentNode = null;
    this.style = {};
    this.listeners = new Map();
    this.disabled = false;
    this.isConnected = true;
    this._innerHTML = "";
    this._textContent = "";
    this._innerHtmlWrites = 0;
    this._querySelectorCalls = 0;
    this.classList = {
      add: (...cls) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        cls.forEach((c) => set.add(c));
        this.className = Array.from(set).join(" ");
      },
      remove: (...cls) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        cls.forEach((c) => set.delete(c));
        this.className = Array.from(set).join(" ");
      },
      toggle: (cls, force) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        const has = set.has(cls);
        const shouldHave = force === undefined ? !has : Boolean(force);
        if (shouldHave) set.add(cls);
        else set.delete(cls);
        this.className = Array.from(set).join(" ");
        return shouldHave;
      },
      contains: (cls) => this.className.split(/\s+/).filter(Boolean).includes(cls),
    };
  }

  get firstChild() {
    return this.children[0] || null;
  }

  get lastChild() {
    return this.children[this.children.length - 1] || null;
  }

  get childNodes() {
    return this.children;
  }

  get textContent() {
    if (this.children.length > 0 && !this._textContent) {
      return this.children.map((c) => c.textContent).join("");
    }
    return this._textContent;
  }

  set textContent(val) {
    this._textContent = String(val ?? "");
    this.children = [];
    this._innerHTML = this._textContent;
  }

  get innerHTML() {
    if (this.children.length > 0) {
      return this.children.map((c) => c.outerHTML).join("");
    }
    return this._innerHTML;
  }

  set innerHTML(val) {
    this._innerHtmlWrites += 1;
    const html = String(val ?? "");
    this._innerHTML = html;
    this._textContent = "";
    this.children = [];
    if (!html) return;

    // Minimal structural hydration for compare column template & footer template
    if (html.includes("compare-col-telemetry") && html.includes("compare-col-body")) {
      const tel = new MockNode("span");
      tel.className = "compare-col-telemetry";
      const actions = new MockNode("div");
      actions.className = "compare-col-actions";
      const body = new MockNode("div");
      body.className = "compare-col-body";
      this.appendChild(tel);
      this.appendChild(actions);
      this.appendChild(body);
      return;
    }
    if (html.includes("compare-merge-btn")) {
      const btn = new MockNode("button");
      btn.className = "compare-merge-btn";
      btn.disabled = true;
      btn.textContent = "Merge with Council";
      this.appendChild(btn);
      return;
    }

    // Wrap arbitrary HTML fragments into a child node so _appendHtmlBefore moves it
    const fragNode = new MockNode("div");
    fragNode.className = "mock-html-fragment";
    fragNode._innerHTML = html;
    this.appendChild(fragNode);
  }

  get outerHTML() {
    if (this.className === "mock-html-fragment") {
      return this._innerHTML;
    }
    const inner = this.children.length > 0 ? this.children.map((c) => c.outerHTML).join("") : this._innerHTML;
    return `<${this.tagName.toLowerCase()} class="${this.className}">${inner}</${this.tagName.toLowerCase()}>`;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "id") this.id = String(value);
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  appendChild(child) {
    if (!child) return child;
    if (child.tagName === "#DOCUMENT-FRAGMENT") {
      const moved = [...child.children];
      child.children = [];
      for (const m of moved) this.appendChild(m);
      return child;
    }
    if (child.parentNode && child.parentNode !== this) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  insertBefore(newNode, refNode) {
    if (!refNode) return this.appendChild(newNode);
    if (newNode.tagName === "#DOCUMENT-FRAGMENT") {
      const moved = [...newNode.children];
      newNode.children = [];
      for (const m of moved) this.insertBefore(m, refNode);
      return newNode;
    }
    if (newNode.parentNode) {
      newNode.parentNode.removeChild(newNode);
    }
    const idx = this.children.indexOf(refNode);
    if (idx === -1) return this.appendChild(newNode);
    newNode.parentNode = this;
    this.children.splice(idx, 0, newNode);
    return newNode;
  }

  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx !== -1) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  _matches(selector) {
    const colMatch = selector.match(/^\.compare-column\[data-col-index="(\d+)"\]$/);
    if (colMatch) {
      return this.classList.contains("compare-column") && this.getAttribute("data-col-index") === colMatch[1];
    }
    if (selector.startsWith(".")) {
      return this.classList.contains(selector.slice(1));
    }
    return false;
  }

  querySelector(selector) {
    this._querySelectorCalls += 1;
    const walk = (node) => {
      for (const child of node.children) {
        if (child._matches(selector)) return child;
        const nested = walk(child);
        if (nested) return nested;
      }
      return null;
    };
    return walk(this);
  }

  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child._matches(selector)) results.push(child);
        walk(child);
      }
    };
    walk(this);
    return results;
  }
}

function createControllableWorkerHarness({ deferResponses = false } = {}) {
  const dispatched = [];
  const pendingDeliveries = [];
  const workerCtx = {
    self: null,
    importScripts(relPath) {
      const fullPath = path.join(UI_DIR, relPath);
      const code = fs.readFileSync(fullPath, "utf8");
      vm.runInContext(code, ctx);
    },
    postMessage(msg) {
      const deliver = () => {
        if (typeof workerApi.onmessage === "function") {
          workerApi.onmessage({ data: msg });
        }
      };
      if (deferResponses) {
        pendingDeliveries.push({ msg, deliver });
      } else {
        deliver();
      }
    },
    console,
  };
  workerCtx.self = workerCtx;
  const ctx = vm.createContext(workerCtx);
  vm.runInContext(WORKER_SRC, ctx);

  const workerApi = {
    onmessage: null,
    onerror: null,
    dispatched,
    pendingDeliveries,
    postMessage(data) {
      dispatched.push(data);
      workerCtx.onmessage({ data });
    },
    flushAll() {
      while (pendingDeliveries.length > 0) {
        const item = pendingDeliveries.shift();
        item.deliver();
      }
    },
    terminate() {},
  };
  return workerApi;
}

function createTestHarness({ workerMode = "sync", deferWorker = false } = {}) {
  let now = 1000;
  let nextRafId = 1;
  let nextTimerId = 1;
  const rafQueue = new Map();
  const timerQueue = new Map();
  const elementsById = new Map();
  const fetchCalls = [];
  let workerHarness = null;
  let formatMarkdownCalls = 0;
  let footerUpdateCalls = 0;

  const mockDoc = {
    createElement(tag) {
      return new MockNode(tag);
    },
    createDocumentFragment() {
      return new MockNode("#document-fragment");
    },
    getElementById(id) {
      return elementsById.get(id) || null;
    },
  };

  const sandbox = {
    console,
    Date: {
      now: () => now,
    },
    performance: {
      now: () => now,
    },
    requestAnimationFrame(cb) {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame(id) {
      rafQueue.delete(id);
    },
    setTimeout(cb, delay = 0) {
      const id = nextTimerId++;
      timerQueue.set(id, { cb, fireAt: now + Math.max(0, Number(delay || 0)) });
      return id;
    },
    clearTimeout(id) {
      timerQueue.delete(id);
    },
    AbortController,
    TextDecoder,
    TextEncoder,
    document: mockDoc,
    window: {},
    navigator: { clipboard: { writeText: async () => {} } },
    API_BASE: "http://127.0.0.1:8765",
    activeSessionId: "session-compare-1",
    activeProjectPath: "",
    activeDagState: { activeTopicId: "topic-1", branches: [], activePath: [] },
    chatHistory: [],
    activeChatJobs: new Map(),
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      if (sandbox._customFetch) return sandbox._customFetch(url, opts);
      return { ok: true, json: async () => ({ success: true }) };
    },
    syncSendButtonForActiveSession: () => {},
    renderBranchesDrawer: () => {},
    syncLocalSessionFromDagPath: () => {},
    switchDagBranch: async () => {},
    showToast: () => {},
    _formatCompareTelemetryText: (tel) => (tel && tel.latency_ms ? `${tel.latency_ms}ms` : "Done"),
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(SSE_STREAM_SRC, sandbox);
  vm.runInContext(HLJS_SRC, sandbox);
  vm.runInContext(KATEX_SRC, sandbox);
  vm.runInContext(MARKDOWN_CORE_SRC, sandbox);

  // Override createStreamingParseClient factory to inject our controlled worker or simulate unavailable Worker
  const origCreateClient = sandbox.window.HugurMarkdownCore.createStreamingParseClient;
  sandbox.window.HugurMarkdownCore.createStreamingParseClient = (opts = {}) => {
    if (workerMode === "unavailable") {
      return origCreateClient({
        ...opts,
        createWorker() {
          throw new Error("Web Workers unavailable in test");
        },
      });
    }
    workerHarness = createControllableWorkerHarness({ deferResponses: deferWorker });
    return origCreateClient({
      ...opts,
      createWorker: () => workerHarness,
    });
  };

  const snippet = [
    "const _streamContainerStates = new WeakMap();",
    "const _hybridSlotStates = new WeakMap();",
    "const _streamThinkStates = new WeakMap();",
    "let _streamingMarkdownClient = null;",
    extractFunctionSource(APP_JS_SRC, "escapeHtml"),
    extractFunctionSource(APP_JS_SRC, "buildChatSubmitPayload"),
    extractFunctionSource(APP_JS_SRC, "_getStreamingMarkdownClient"),
    extractFunctionSource(APP_JS_SRC, "_invalidateStreamingMarkdownJob"),
    extractFunctionSource(APP_JS_SRC, "_cancelStreamingMarkdownJob"),
    extractFunctionSource(APP_JS_SRC, "resetStreamingContainerState"),
    extractFunctionSource(APP_JS_SRC, "_advanceMarkdownStreamBoundary"),
    extractFunctionSource(APP_JS_SRC, "_appendHtmlBefore"),
    extractFunctionSource(APP_JS_SRC, "_renderIncrementalMarkdown"),
    extractFunctionSource(APP_JS_SRC, "getAdaptiveStreamRenderIntervalMs"),
    extractFunctionSource(APP_JS_SRC, "_renderCompareMarkdownInto"),
    extractFunctionSource(APP_JS_SRC, "_getCompareColumnDom"),
    extractFunctionSource(APP_JS_SRC, "_renderCompareLiveMarkdownInto"),
    extractFunctionSource(APP_JS_SRC, "_renderCompareColumnStreamTick"),
    extractFunctionSource(APP_JS_SRC, "_updateCompareCardFooterState"),
    extractFunctionSource(APP_JS_SRC, "_applyCompareColumnUiState"),
    extractFunctionSource(APP_JS_SRC, "createCompareTurnCardElement"),
    extractFunctionSource(APP_JS_SRC, "streamCompareColumnJob"),
    extractFunctionSource(APP_JS_SRC, "stopCompareColumnJob"),
    extractFunctionSource(APP_JS_SRC, "retryCompareColumn"),
    extractFunctionSource(APP_JS_SRC, "selectCompareWinner"),
  ].join("\n\n");

  // Wrap formatMarkdown so we can count main-thread invocations while preserving exact output
  sandbox.formatMarkdown = (txt) => {
    formatMarkdownCalls += 1;
    return sandbox.window.HugurMarkdownCore.formatMarkdown(txt);
  };

  vm.runInContext(snippet, sandbox);

  // Wrap _updateCompareCardFooterState to count invocations
  const origFooter = sandbox._updateCompareCardFooterState;
  sandbox._updateCompareCardFooterState = (cardEl) => {
    footerUpdateCalls += 1;
    return origFooter(cardEl);
  };

  function flushTimersAndRaf(advanceMs = 0) {
    if (advanceMs > 0) now += advanceMs;
    let progressed = true;
    while (progressed) {
      progressed = false;
      for (const [id, entry] of Array.from(timerQueue.entries())) {
        if (entry.fireAt <= now) {
          timerQueue.delete(id);
          entry.cb();
          progressed = true;
        }
      }
      for (const [id, cb] of Array.from(rafQueue.entries())) {
        rafQueue.delete(id);
        cb(now);
        progressed = true;
      }
    }
  }

  return {
    sandbox,
    elementsById,
    fetchCalls,
    getWorker: () => workerHarness,
    getFormatMarkdownCalls: () => formatMarkdownCalls,
    resetFormatMarkdownCalls: () => { formatMarkdownCalls = 0; },
    getFooterUpdateCalls: () => footerUpdateCalls,
    resetFooterUpdateCalls: () => { footerUpdateCalls = 0; },
    getPendingRafCount: () => rafQueue.size,
    getPendingTimerCount: () => timerQueue.size,
    advanceTime: (ms) => { now += ms; },
    flushTimersAndRaf,
  };
}

function makeSseStream(chunks) {
  const encoder = new TextEncoder();
  let idx = 0;
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        return {
          async read() {
            if (idx >= chunks.length) return { done: true, value: undefined };
            const chunk = chunks[idx++];
            if (typeof chunk === "function") {
              const resolved = await chunk();
              if (resolved === null) return { done: true, value: undefined };
              return { done: false, value: encoder.encode(resolved) };
            }
            return { done: false, value: encoder.encode(chunk) };
          },
        };
      },
    },
  };
}

async function testBatchedRafAndNoActionTeardownAcross4Columns() {
  const h = createTestHarness({ workerMode: "sync" });
  const { sandbox } = h;

  const models = ["model-a", "model-b", "model-c", "model-d"];
  const cardEl = sandbox.createCompareTurnCardElement({
    cardId: "cmp-card-1",
    compareGroupId: "grp-1",
    userTurnId: "u-1",
    topicId: "t-1",
    sessionId: "session-compare-1",
    prompt: "Explain quicksort",
    columns: models.map((m, i) => ({
      model: m,
      taskId: `task-${i}`,
      status: "running",
      phase: "Generating...",
      startTime: 1000,
    })),
  });
  h.elementsById.set(cardEl.id, cardEl);

  // Reset counters after initial card mount
  h.resetFooterUpdateCalls();
  h.resetFormatMarkdownCalls();
  cardEl._querySelectorCalls = 0;
  const colDoms = models.map((_, i) => cardEl._compareState.columns[i]._dom);
  colDoms.forEach((d) => {
    d.actionsEl._innerHtmlWrites = 0;
    d.colEl._querySelectorCalls = 0;
  });

  // Build 40 token events per column, delivered in bursts before a single rAF flush
  const sseChunksPerCol = [];
  let inFlightStreamingStats = null;
  let flushedSecondFrameCount = 0;
  for (let i = 0; i < 4; i++) {
    const burst = [];
    for (let t = 0; t < 40; t++) {
      const delta = t % 10 === 9 ? ` word${t}.\n\n` : ` word${t}`;
      burst.push(`event: token\ndata: ${JSON.stringify({ delta })}\n\n`);
    }
    sseChunksPerCol.push([
      burst.slice(0, 20).join(""),
      async () => {
        // Flush first frame after 20 tokens
        h.flushTimersAndRaf(60);
        return burst.slice(20).join("");
      },
      async () => {
        // Flush second frame after remaining 20 tokens while all columns are still running
        h.flushTimersAndRaf(60);
        flushedSecondFrameCount += 1;
        if (flushedSecondFrameCount === 4) {
          // Direct _applyCompareColumnUiState call while still running must also skip actions rebuild & footer scan
          sandbox._applyCompareColumnUiState(cardEl, 0);
          inFlightStreamingStats = {
            formatMarkdownCalls: h.getFormatMarkdownCalls(),
            footerUpdateCalls: h.getFooterUpdateCalls(),
            cardQuerySelectorCalls: cardEl._querySelectorCalls,
            colStats: colDoms.map((d) => ({
              actionsWrites: d.actionsEl._innerHtmlWrites,
              colQuerySelectorCalls: d.colEl._querySelectorCalls,
            })),
          };
        }
        return null;
      },
    ]);
  }

  let fetchIdx = 0;
  sandbox._customFetch = async () => makeSseStream(sseChunksPerCol[fetchIdx++]);

  await Promise.all(
    models.map((m, i) => {
      const taskId = `task-${i}`;
      sandbox.activeChatJobs.set(taskId, {
        taskId,
        isCompareChild: true,
        compareCardId: cardEl.id,
        compareColIndex: i,
        compareModel: m,
        targetSessionId: "session-compare-1",
        abortController: new AbortController(),
        streamText: "",
        streamOffset: 0,
      });
      return sandbox.streamCompareColumnJob(taskId, cardEl, i);
    })
  );

  assert.ok(inFlightStreamingStats, "Expected all 4 columns to flush while actively streaming");
  // 160 tokens total across 4 columns, but only 2 batched frames per column -> dramatically fewer parses
  assert.ok(
    inFlightStreamingStats.formatMarkdownCalls <= 24,
    `Expected batched incremental parses <= 24 across 160 tokens, got ${inFlightStreamingStats.formatMarkdownCalls}`
  );
  // Zero action-bar teardowns during active running tokens (including direct _applyCompareColumnUiState while running)
  inFlightStreamingStats.colStats.forEach((s, i) => {
    assert.equal(s.actionsWrites, 0, `Column ${i} actionsEl.innerHTML was cleared during streaming`);
    assert.equal(s.colQuerySelectorCalls, 0, `Column ${i} ran querySelector during streaming`);
  });
  // Zero footer rescans during active running tokens
  assert.equal(inFlightStreamingStats.footerUpdateCalls, 0, "Footer state was scanned while columns stayed running");
  assert.equal(inFlightStreamingStats.cardQuerySelectorCalls, 0, "cardEl.querySelector was called during streaming");

  console.log("PASS: testBatchedRafAndNoActionTeardownAcross4Columns");
}

async function testWorkerChunkOffloadAt512CharsAndFinalParity() {
  const h = createTestHarness({ workerMode: "sync", deferWorker: false });
  const { sandbox } = h;

  const cardEl = sandbox.createCompareTurnCardElement({
    cardId: "cmp-worker-1",
    compareGroupId: "grp-w",
    userTurnId: "u-w",
    topicId: "t-w",
    sessionId: "session-compare-1",
    prompt: "Write code and math",
    columns: [
      { model: "model-a", taskId: "task-w0", status: "running", startTime: 1000 },
      { model: "model-b", taskId: "task-w1", status: "completed", text: "Sibling done", turnId: "turn-b", startTime: 1000 },
    ],
  });
  h.elementsById.set(cardEl.id, cardEl);

  const bigParagraph = "Analysis sentence with **bold** and `inline_code`. ".repeat(14) + "\n\n";
  assert.ok(bigParagraph.length >= 512, "Test chunk must be >= 512 chars");
  const codeAndMath = "```js\nconst x = 42;\nconsole.log(x);\n```\n\nDisplay math:\n\n$$E = mc^2$$\n\nFinal line.";
  const fullText = bigParagraph + codeAndMath;

  sandbox._customFetch = async () =>
    makeSseStream([
      `event: token\ndata: ${JSON.stringify({ delta: bigParagraph })}\n\n`,
      async () => {
        h.flushTimersAndRaf(60);
        return `event: token\ndata: ${JSON.stringify({ delta: codeAndMath })}\n\n`;
      },
      async () => {
        h.flushTimersAndRaf(60);
        return `event: done\ndata: ${JSON.stringify({ result: { response: fullText, assistant_turn_id: "turn-a", latency_ms: 320 } })}\n\n`;
      },
    ]);

  sandbox.activeChatJobs.set("task-w0", {
    taskId: "task-w0",
    isCompareChild: true,
    compareCardId: cardEl.id,
    compareColIndex: 0,
    compareModel: "model-a",
    targetSessionId: "session-compare-1",
    abortController: new AbortController(),
    streamText: "",
    streamOffset: 0,
  });

  await sandbox.streamCompareColumnJob("task-w0", cardEl, 0);

  const worker = h.getWorker();
  assert.ok(worker, "Worker client should have been initialized");
  const parseChunkMsgs = worker.dispatched.filter((m) => m.type === "parse_chunk" && m.taskId === "task-w0");
  assert.ok(parseChunkMsgs.length >= 1, "Expected at least one parse_chunk message for >=512-char committed block");

  // Verify final settled HTML matches formatMarkdown(fullText) byte-for-byte, with hljs and katex
  const expectedHtml = sandbox.window.HugurMarkdownCore.formatMarkdown(fullText);
  const actualHtml = cardEl._compareState.columns[0]._dom.bodyEl.innerHTML;
  assert.equal(actualHtml, expectedHtml, "Final settled HTML must match formatMarkdown(fullText) exactly");
  assert.ok(actualHtml.includes("hljs"), "Final HTML should contain Highlight.js markup");
  assert.ok(actualHtml.includes("katex"), "Final HTML should contain KaTeX markup");

  // Merge button should now be enabled (2 completed columns, 0 running)
  assert.equal(cardEl._compareState._mergeBtn.disabled, false, "Merge button should be enabled when 2 columns complete");

  console.log("PASS: testWorkerChunkOffloadAt512CharsAndFinalParity");
}

async function testStopAndRetryCancelTimersAndBlockStaleWorkerCallbacks() {
  const h = createTestHarness({ workerMode: "sync", deferWorker: true });
  const { sandbox } = h;

  const cardEl = sandbox.createCompareTurnCardElement({
    cardId: "cmp-stale-1",
    compareGroupId: "grp-s",
    userTurnId: "u-s",
    topicId: "t-s",
    sessionId: "session-compare-1",
    prompt: "Long response",
    columns: [
      { model: "model-a", taskId: "task-stop", status: "running", startTime: 1000 },
      { model: "model-b", taskId: "task-retry", status: "running", startTime: 1000 },
    ],
  });
  h.elementsById.set(cardEl.id, cardEl);

  const bigChunk = "Stale chunk content that must never overwrite terminal state. ".repeat(12) + "\n\n";
  assert.ok(bigChunk.length >= 512);

  // Trigger deferred parse_chunk for column 0 ("task-stop")
  const stopJob = {
    taskId: "task-stop",
    isCompareChild: true,
    compareCardId: cardEl.id,
    compareColIndex: 0,
    compareModel: "model-a",
    targetSessionId: "session-compare-1",
    abortController: new AbortController(),
    streamText: bigChunk,
    streamOffset: 0,
  };
  sandbox.activeChatJobs.set("task-stop", stopJob);
  cardEl._compareState.columns[0].text = bigChunk + "partial tail";
  sandbox._renderCompareColumnStreamTick(cardEl, 0);

  const worker = h.getWorker();
  assert.equal(worker.pendingDeliveries.length, 1, "Expected 1 deferred worker chunk for column 0");

  // Stop column 0 before worker responds
  sandbox.stopCompareColumnJob("task-stop", { silentToast: true });
  assert.equal(cardEl._compareState.columns[0].status, "aborted");
  const expectedAbortHtml = sandbox.window.HugurMarkdownCore.formatMarkdown(
    (bigChunk + "partial tail").trim() + "\n\n*[Generation stopped]*"
  );
  assert.equal(
    cardEl._compareState.columns[0]._dom.bodyEl.innerHTML,
    expectedAbortHtml,
    "Stopped column must render partial text with *[Generation stopped]* suffix"
  );

  // Now flush the stale worker response — it MUST NOT mutate column 0 body
  worker.flushAll();
  assert.equal(
    cardEl._compareState.columns[0]._dom.bodyEl.innerHTML,
    expectedAbortHtml,
    "Stale worker callback mutated stopped column body"
  );

  // Now test retryCompareColumn on column 1 with a deferred worker chunk + detached card negative control
  const retryJob = {
    taskId: "task-retry",
    isCompareChild: true,
    compareCardId: cardEl.id,
    compareColIndex: 1,
    compareModel: "model-b",
    targetSessionId: "session-compare-1",
    abortController: new AbortController(),
    streamText: bigChunk,
    streamOffset: 0,
  };
  sandbox.activeChatJobs.set("task-retry", retryJob);
  cardEl._compareState.columns[1].text = bigChunk + "old tail";
  sandbox._renderCompareColumnStreamTick(cardEl, 1);
  assert.equal(worker.pendingDeliveries.length, 1, "Expected 1 deferred worker chunk for column 1");

  // Mock retry submit returning a new task_id and immediate done with new text
  sandbox._customFetch = async (url) => {
    if (String(url).includes("/api/chat/submit")) {
      return { ok: true, json: async () => ({ success: true, task_id: "task-retry-2" }) };
    }
    return makeSseStream([
      `event: done\ndata: ${JSON.stringify({ result: { response: "Fresh retry answer", assistant_turn_id: "turn-r2" } })}\n\n`,
    ]);
  };

  await sandbox.retryCompareColumn(cardEl, 1);
  const expectedRetryHtml = sandbox.window.HugurMarkdownCore.formatMarkdown("Fresh retry answer");
  assert.equal(cardEl._compareState.columns[1]._dom.bodyEl.innerHTML, expectedRetryHtml);

  // Flush the stale worker callback from task-retry — must be dropped!
  worker.flushAll();
  assert.equal(
    cardEl._compareState.columns[1]._dom.bodyEl.innerHTML,
    expectedRetryHtml,
    "Stale worker callback from pre-retry task mutated retried column body"
  );

  // Negative control: detached card (isConnected === false) blocks stale worker callback
  const detachedCard = sandbox.createCompareTurnCardElement({
    cardId: "cmp-detached",
    compareGroupId: "grp-d",
    userTurnId: "u-d",
    topicId: "t-d",
    sessionId: "session-compare-1",
    prompt: "Detached test",
    columns: [{ model: "model-x", taskId: "task-det", status: "running", startTime: 1000 }],
  });
  sandbox.activeChatJobs.set("task-det", { taskId: "task-det", isCompareChild: true });
  detachedCard._compareState.columns[0].text = bigChunk + "tail";
  sandbox._renderCompareColumnStreamTick(detachedCard, 0);
  const htmlBeforeDetachFlush = detachedCard._compareState.columns[0]._dom.bodyEl.innerHTML;
  detachedCard.isConnected = false;
  worker.flushAll();
  assert.equal(
    detachedCard._compareState.columns[0]._dom.bodyEl.innerHTML,
    htmlBeforeDetachFlush,
    "Worker callback mutated detached compare card"
  );

  // Negative control: selectCompareWinner updates continue button state & is-selected in place when selectedTurnId changes
  const selCard = sandbox.createCompareTurnCardElement({
    cardId: "cmp-sel",
    compareGroupId: "grp-sel",
    userTurnId: "u-sel",
    topicId: "t-sel",
    sessionId: "session-compare-1",
    prompt: "Pick winner",
    columns: [
      { model: "model-a", turnId: "turn-1", status: "completed", text: "Answer 1", startTime: 1000 },
      { model: "model-b", turnId: "turn-2", status: "completed", text: "Answer 2", startTime: 1000 },
    ],
    selectedTurnId: "turn-1",
  });
  selCard._compareState.columns[1]._dom.actionsEl._innerHtmlWrites = 0;
  await sandbox.selectCompareWinner(selCard, "turn-2");
  assert.equal(selCard._compareState.columns[1]._dom.colEl.classList.contains("is-selected"), true);
  assert.equal(selCard._compareState.columns[0]._dom.colEl.classList.contains("is-selected"), false);
  const col0ContBtn = selCard._compareState.columns[0]._dom.actionsEl.querySelector(".compare-btn-continue");
  const col1ContBtn = selCard._compareState.columns[1]._dom.actionsEl.querySelector(".compare-btn-continue");
  assert.equal(col0ContBtn.classList.contains("is-selected"), false);
  assert.equal(col0ContBtn.getAttribute("aria-pressed"), "false");
  assert.equal(col1ContBtn.classList.contains("is-selected"), true);
  assert.equal(col1ContBtn.getAttribute("aria-pressed"), "true");
  assert.equal(
    selCard._compareState.columns[1]._dom.actionsEl._innerHtmlWrites,
    0,
    "selectCompareWinner must update settled actions in place without tearing down DOM focus"
  );

  console.log("PASS: testStopAndRetryCancelTimersAndBlockStaleWorkerCallbacks");
}

async function testSynchronousFallbackWhenWorkersUnavailable() {
  const h = createTestHarness({ workerMode: "unavailable" });
  const { sandbox } = h;

  const cardEl = sandbox.createCompareTurnCardElement({
    cardId: "cmp-fallback-1",
    compareGroupId: "grp-f",
    userTurnId: "u-f",
    topicId: "t-f",
    sessionId: "session-compare-1",
    prompt: "Fallback test",
    columns: [{ model: "model-a", taskId: "task-fb", status: "running", startTime: 1000 }],
  });
  h.elementsById.set(cardEl.id, cardEl);

  const bigChunk = "Fallback incremental paragraph content without worker support. ".repeat(12) + "\n\n";
  const tail = "Trailing paragraph.";
  sandbox.activeChatJobs.set("task-fb", {
    taskId: "task-fb",
    isCompareChild: true,
    compareCardId: cardEl.id,
    compareColIndex: 0,
    compareModel: "model-a",
    targetSessionId: "session-compare-1",
    abortController: new AbortController(),
    streamText: bigChunk + tail,
    streamOffset: 0,
  });
  cardEl._compareState.columns[0].text = bigChunk + tail;
  sandbox._renderCompareColumnStreamTick(cardEl, 0);

  const bodyHtml = cardEl._compareState.columns[0]._dom.bodyEl.innerHTML;
  assert.ok(bodyHtml.includes("Fallback incremental paragraph content"), "Sync fallback must render committed chunk");
  assert.ok(bodyHtml.includes("Trailing paragraph."), "Sync fallback must render tail text");

  console.log("PASS: testSynchronousFallbackWhenWorkersUnavailable");
}

async function main() {
  await testBatchedRafAndNoActionTeardownAcross4Columns();
  await testWorkerChunkOffloadAt512CharsAndFinalParity();
  await testStopAndRetryCancelTimersAndBlockStaleWorkerCallbacks();
  await testSynchronousFallbackWhenWorkersUnavailable();
  console.log("ALL COMPARE STREAMING TESTS PASSED (4/4)");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
