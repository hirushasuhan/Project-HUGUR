import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const UI_DIR = path.join(REPO_ROOT, "desktop", "ui");
const require = createRequire(import.meta.url);

const MarkdownCore = require(path.join(UI_DIR, "markdown_core.js"));
const workerSrc = fs.readFileSync(path.join(UI_DIR, "markdown_worker.js"), "utf8");
const appJsSrc = fs.readFileSync(path.join(UI_DIR, "app.js"), "utf8");
const openuiHostSrc = fs.readFileSync(path.join(UI_DIR, "openui_host.js"), "utf8");

/**
 * Load the synchronous fallback formatMarkdown / sanitizeUrl / escapeHtml directly from app.js
 * without HugurMarkdownCore present so we can verify byte-for-byte parity.
 */
function loadAppJsSyncFallbackFormatMarkdown() {
  const extractFn = (name) => {
    const start = appJsSrc.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, `Could not locate function ${name} in app.js`);
    let parenDepth = 0;
    let bodyStart = -1;
    for (let i = appJsSrc.indexOf("(", start); i < appJsSrc.length; i++) {
      const ch = appJsSrc[i];
      if (ch === "(") parenDepth++;
      else if (ch === ")") {
        parenDepth--;
        if (parenDepth === 0) {
          bodyStart = appJsSrc.indexOf("{", i);
          break;
        }
      }
    }
    assert.notEqual(bodyStart, -1, `Could not locate function body for ${name}`);
    let depth = 0;
    let inBody = false;
    for (let i = bodyStart; i < appJsSrc.length; i++) {
      const ch = appJsSrc[i];
      if (ch === "{") {
        depth++;
        inBody = true;
      } else if (ch === "}") {
        depth--;
        if (inBody && depth === 0) {
          return appJsSrc.slice(start, i + 1);
        }
      }
    }
    throw new Error(`Unbalanced braces for ${name}`);
  };

  const sandbox = { window: {} };
  const snippet = [
    extractFn("sanitizeUrl"),
    extractFn("escapeHtml"),
    extractFn("_renderColorProgressBar"),
    extractFn("_applyInlineMd"),
    extractFn("_isMdTableRow"),
    extractFn("_isMdTableSep"),
    extractFn("_splitTableCells"),
    extractFn("renderScrollableCodeRegion"),
    extractFn("renderAccessibleTable"),
    extractFn("formatMarkdown"),
  ].join("\n\n");
  vm.runInNewContext(snippet, sandbox);
  return sandbox.formatMarkdown;
}

/**
 * Execute markdown_worker.js inside an isolated worker-like VM context with importScripts.
 */
function createInProcessWorkerHarness() {
  const posted = [];
  const workerCtx = {
    self: null,
    importScripts(relPath) {
      const fullPath = path.join(UI_DIR, relPath);
      const code = fs.readFileSync(fullPath, "utf8");
      vm.runInContext(code, ctx);
    },
    postMessage(msg) {
      posted.push(msg);
      if (typeof workerApi.onmessage === "function") {
        workerApi.onmessage({ data: msg });
      }
    },
    console,
  };
  workerCtx.self = workerCtx;
  const ctx = vm.createContext(workerCtx);
  vm.runInContext(workerSrc, ctx);

  const workerApi = {
    onmessage: null,
    onerror: null,
    posted,
    postMessage(data) {
      workerCtx.onmessage({ data });
    },
    terminate() {},
  };
  return workerApi;
}

test("Parity and XSS sanitization: worker output matches synchronous formatMarkdown byte-for-byte", () => {
  const appSyncFormatMarkdown = loadAppJsSyncFallbackFormatMarkdown();
  const worker = createInProcessWorkerHarness();

  const samples = [
    // Standard Markdown + inline formatting + progress bars
    [
      "# Main Heading",
      "## Subheading",
      "### Section 3",
      "#### Section 4",
      "",
      "Paragraph with **bold**, *italic*, `inline <script>code</script>`, and [Safe Link](https://example.com/a?x=1&y=2).",
      "Signal: 85% [####.] and 🟢 92% (Strong)",
      "",
      "> Quote line 1",
      "> Quote line 2 with **bold**",
      "",
      "- Bullet one",
      "- Bullet two with `code`",
      "",
      "1. First item",
      "2. Second item",
      "",
      "---",
    ].join("\n"),

    // Markdown table with progress-bar columns
    [
      "| Metric | Usage | Confidence | Notes |",
      "| :--- | :---: | ---: | --- |",
      "| CPU | 91% | 88% | **High** |",
      "| RAM | 54% | 75% | Normal |",
    ].join("\n"),

    // Fenced code blocks with HTML characters
    [
      "Before code:",
      "```javascript",
      "const html = '<img src=x onerror=alert(1)>';",
      "console.log(html);",
      "```",
      "After code.",
    ].join("\n"),

    // XSS & unsafe URL negative controls (FINDING-09)
    [
      "<script>alert('xss')</script>",
      "<img src=x onerror=alert(1)>",
      "[js](javascript:alert(1))",
      "[vbs](vbscript:msgbox(1))",
      "[data](data:text/html,<script>alert(1)</script>)",
      "[ok](https://hugur.local/docs?a=1&b=2)",
    ].join("\n\n"),
  ];

  for (const sample of samples) {
    let workerResult = null;
    worker.onmessage = (ev) => {
      workerResult = ev.data;
    };
    worker.postMessage({ type: "parse", taskId: "parity", gen: 1, text: sample, isStreaming: false });

    assert.equal(workerResult.type, "parsed");
    assert.equal(workerResult.result.hasOpenUI, false);

    const workerHtml = workerResult.result.blocks.join("\n");
    const syncHtml = appSyncFormatMarkdown(sample);
    assert.equal(workerHtml, syncHtml, "Worker HTML must match synchronous formatMarkdown byte-for-byte");

    // Verify XSS controls
    assert.equal(workerHtml.includes("<script>"), false);
    assert.equal(workerHtml.includes("javascript:alert"), false);
    assert.equal(workerHtml.includes("vbscript:"), false);
    assert.equal(workerHtml.includes("data:text/html"), false);
  }
});

test("Hybrid OpenUI parsing strips ]]>openui:scripts in worker (T55)", () => {
  const worker = createInProcessWorkerHarness();
  let reply = null;
  worker.onmessage = (ev) => {
    reply = ev.data;
  };

  const hybridInput = [
    "Here is your dashboard:",
    "",
    "```openui-lang",
    "root = Card([hdr])",
    'hdr = CardHeader("CPU", "Live")',
    "]]>openui:scripts {\"count\": 1}",
    '[{"name":"evil","code":"alert(1)"}]',
    "```",
    "",
    "Summary **below**.",
  ].join("\n");

  worker.postMessage({ type: "parse", taskId: "hybrid", gen: 1, text: hybridInput, isStreaming: true });
  assert.equal(reply.type, "parsed");
  assert.equal(reply.result.hasOpenUI, true);
  assert.equal(reply.result.segments.length, 3);
  assert.equal(reply.result.segments[0].type, "markdown");
  assert.equal(reply.result.segments[1].type, "openui");
  assert.equal(reply.result.segments[1].complete, true);
  assert.equal(reply.result.segments[1].content.includes("openui:scripts"), false);
  assert.equal(reply.result.segments[1].content.includes("alert(1)"), false);
  assert.equal(reply.result.segments[2].type, "markdown");
  assert.deepEqual(Array.from(reply.result.segments[2].blocks), ["<p>Summary <strong>below</strong>.</p>"]);
});

test("Ordering, latest-wins coalescing, reset, done, and session switch drop stale worker responses", () => {
  const queue = [];
  const mockWorker = {
    onmessage: null,
    onerror: null,
    postMessage(msg) {
      queue.push(msg);
    },
    terminate() {},
  };

  const client = MarkdownCore.createStreamingParseClient({
    createWorker: () => mockWorker,
  });

  const applied = [];
  const onResult = (res, meta) => {
    applied.push({ gen: meta.gen, taskId: meta.taskId, html: res.blocks.join("\n") });
  };

  // Burst 4 rapid token updates for task-1: only 1st should be in-flight, 2nd & 3rd coalesced into 4th
  const g1 = client.requestParse("task-1", "Frame 1", true, onResult);
  const g2 = client.requestParse("task-1", "Frame 2", true, onResult);
  const g3 = client.requestParse("task-1", "Frame 3", true, onResult);
  const g4 = client.requestParse("task-1", "Frame 4", true, onResult);

  assert.equal(queue.length, 1, "At most one in-flight parse per active job");
  assert.equal(queue[0].gen, g1);

  // Deliver response for g1 -> applies g1 and dispatches g4 (skipping g2 and g3)
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-1", gen: g1, result: MarkdownCore.parseStreamingPayload("Frame 1", true) },
  });
  assert.equal(applied.length, 1);
  assert.equal(applied[0].gen, g1);
  assert.equal(queue.length, 2);
  assert.equal(queue[1].gen, g4);

  // Simulate SSE reset BEFORE g4 completes: g4 must be dropped when it arrives later
  client.invalidate("task-1");
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-1", gen: g4, result: MarkdownCore.parseStreamingPayload("Frame 4", true) },
  });
  assert.equal(applied.length, 1, "Stale response after reset must be dropped");

  // New token after reset
  const g5 = client.requestParse("task-1", "After reset", true, onResult);
  assert.equal(queue.length, 3);
  assert.equal(queue[2].gen, g5);

  // Simulate session switch (invalidateAll) BEFORE g5 completes
  client.invalidateAll();
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-1", gen: g5, result: MarkdownCore.parseStreamingPayload("After reset", true) },
  });
  assert.equal(applied.length, 1, "Stale response after session switch must be dropped");

  // New token and then done (cancel) BEFORE response arrives
  const g6 = client.requestParse("task-1", "Before done", true, onResult);
  client.cancel("task-1");
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-1", gen: g6, result: MarkdownCore.parseStreamingPayload("Before done", true) },
  });
  assert.equal(applied.length, 1, "Stale response after done/cancel must be dropped");

  // Out-of-order response with older gen must never apply
  const g7 = client.requestParse("task-2", "Latest", true, onResult);
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-2", gen: g7 - 1, result: MarkdownCore.parseStreamingPayload("Old", true) },
  });
  assert.equal(applied.length, 1);
  mockWorker.onmessage({
    data: { type: "parsed", taskId: "task-2", gen: g7, result: MarkdownCore.parseStreamingPayload("Latest", true) },
  });
  assert.equal(applied.length, 2);
  assert.equal(applied[1].html, "<p>Latest</p>");
});

test("Worker initialization failure falls back cleanly to synchronous parser", () => {
  const client = MarkdownCore.createStreamingParseClient({
    createWorker: () => {
      throw new Error("Worker blocked by environment");
    },
  });

  let received = null;
  let metaInfo = null;
  client.requestParse("sync-fallback", "**Hello** [bad](javascript:alert(1))", true, (res, meta) => {
    received = res;
    metaInfo = meta;
  });

  assert.equal(client.isUsingWorker(), false);
  assert.equal(metaInfo.fallback, true);
  assert.equal(received.blocks[0], '<p><strong>Hello</strong> <a href="#" target="_blank" rel="noopener noreferrer">bad</a>)</p>');
});

test("Block DOM patcher preserves unchanged leading DOM nodes across frames", () => {
  // Minimal DOM mock sufficient for patchMarkdownBlocks
  class MockNode {
    constructor(html) {
      this.outerHTML = html;
      this.children = [];
      this.childNodes = [];
    }
    appendChild(node) {
      this.children.push(node);
      this.childNodes.push(node);
      return node;
    }
    replaceChild(newNode, oldNode) {
      const idx = this.children.indexOf(oldNode);
      assert.notEqual(idx, -1);
      this.children[idx] = newNode;
      this.childNodes[idx] = newNode;
      return oldNode;
    }
    removeChild(node) {
      const idx = this.children.indexOf(node);
      assert.notEqual(idx, -1);
      this.children.splice(idx, 1);
      this.childNodes.splice(idx, 1);
      return node;
    }
    get lastElementChild() {
      return this.children[this.children.length - 1] || null;
    }
    set textContent(v) {
      if (v === "") {
        this.children = [];
        this.childNodes = [];
      }
    }
  }

  const start = appJsSrc.indexOf("function patchMarkdownBlocks(");
  assert.notEqual(start, -1);
  let depth = 0;
  let inBody = false;
  let end = start;
  for (let i = start; i < appJsSrc.length; i++) {
    if (appJsSrc[i] === "{") {
      depth++;
      inBody = true;
    } else if (appJsSrc[i] === "}") {
      depth--;
      if (inBody && depth === 0) {
        end = i + 1;
        break;
      }
    }
  }

  const sandbox = {
    _mdBlockPatchCache: new WeakMap(),
    document: {
      createElement(tag) {
        assert.equal(tag, "template");
        return {
          content: { childElementCount: 0, firstElementChild: null },
          set innerHTML(html) {
            const node = new MockNode(html);
            this.content = { childElementCount: 1, firstElementChild: node };
          },
        };
      },
    },
  };
  vm.runInNewContext(appJsSrc.slice(start, end), sandbox);

  const container = new MockNode("");
  const b1 = MarkdownCore.formatMarkdownBlocks("# Title\n\nFirst para");
  sandbox.patchMarkdownBlocks(container, b1);
  assert.equal(container.children.length, 2);
  const titleNodeRef = container.children[0];
  const para1NodeRef = container.children[1];

  // Stream second paragraph: leading title and first paragraph MUST keep exact node identity
  const b2 = MarkdownCore.formatMarkdownBlocks("# Title\n\nFirst para\n\nSecond para");
  sandbox.patchMarkdownBlocks(container, b2);
  assert.equal(container.children.length, 3);
  assert.strictEqual(container.children[0], titleNodeRef, "Unchanged heading node must be preserved");
  assert.strictEqual(container.children[1], para1NodeRef, "Unchanged paragraph node must be preserved");
  assert.equal(container.children[2].outerHTML, "<p>Second para</p>");

  // Mutate trailing paragraph: leading nodes still preserved, trailing node replaced
  const b3 = MarkdownCore.formatMarkdownBlocks("# Title\n\nFirst para\n\nSecond para extended");
  sandbox.patchMarkdownBlocks(container, b3);
  assert.strictEqual(container.children[0], titleNodeRef);
  assert.strictEqual(container.children[1], para1NodeRef);
  assert.equal(container.children[2].outerHTML, "<p>Second para extended</p>");
});

test("OpenUI host memoizes completed mounts and reuses handleAction & toolProvider", () => {
  const renderCalls = [];
  const fakeWindow = {
    HugurMarkdownCore: MarkdownCore,
    sanitizeUrl: MarkdownCore.sanitizeUrl,
    __HugurOpenUI: {
      React: {
        createElement(type, props, ...children) {
          return { type, props, children };
        },
      },
      Renderer: Symbol("Renderer"),
      ThemeProvider: Symbol("ThemeProvider"),
      hugurFullLibrary: {},
      createRoot() {
        return {
          render(el) {
            renderCalls.push(el);
          },
          unmount() {},
        };
      },
    },
  };
  const fakeDocument = {
    body: { classList: { contains: () => false } },
    querySelectorAll: () => [],
  };
  vm.runInNewContext(openuiHostSrc, {
    window: fakeWindow,
    document: fakeDocument,
    Proxy,
    WeakMap,
    MutationObserver: undefined,
  });

  const Host = fakeWindow.HugurOpenUIHost;
  const slot = { classList: { add() {} } };

  // Frame 1: streaming OpenUI segment
  Host.mountOrUpdate(slot, { response: "root = Card([])", isStreaming: true, onContinueChat: () => {} });
  assert.equal(renderCalls.length, 1);

  // Frame 2: streaming OpenUI segment updates DSL -> re-renders, reusing handleAction & toolProvider
  Host.mountOrUpdate(slot, { response: 'root = Card([Text("Hi")])', isStreaming: true, onContinueChat: () => {} });
  assert.equal(renderCalls.length, 2);

  const rendererProps1 = renderCalls[0].children[0].children[0].props;
  const rendererProps2 = renderCalls[1].children[0].children[0].props;
  assert.strictEqual(rendererProps1.onAction, rendererProps2.onAction, "handleAction must be reused per mounted root");
  assert.strictEqual(rendererProps1.toolProvider, rendererProps2.toolProvider, "toolProvider Proxy must be reused per mounted root");

  // Frame 3: segment finishes streaming (isStreaming: false) -> renders once
  Host.mountOrUpdate(slot, { response: 'root = Card([Text("Hi")])', isStreaming: false, onContinueChat: () => {} });
  assert.equal(renderCalls.length, 3);

  // Frames 4..10: subsequent streaming frames with unchanged completed OpenUI segment -> ZERO redundant renders
  for (let i = 0; i < 7; i++) {
    Host.mountOrUpdate(slot, { response: 'root = Card([Text("Hi")])', isStreaming: false, onContinueChat: () => {} });
  }
  assert.equal(renderCalls.length, 3, "Completed OpenUI root must skip redundant React renders");
});

test("renderStreamingJobPreview performs zero layout reads after DOM writes", () => {
  const fnStart = appJsSrc.indexOf("function renderStreamingJobPreview(");
  assert.notEqual(fnStart, -1);
  let depth = 0;
  let inBody = false;
  let fnEnd = fnStart;
  for (let i = fnStart; i < appJsSrc.length; i++) {
    if (appJsSrc[i] === "{") {
      depth++;
      inBody = true;
    } else if (appJsSrc[i] === "}") {
      depth--;
      if (inBody && depth === 0) {
        fnEnd = i + 1;
        break;
      }
    }
  }
  const fnBody = appJsSrc.slice(fnStart, fnEnd);

  // Runtime trap check: verify renderStreamingJobPreview performs ZERO layout reads when passive stickiness is active
  let previewLayoutReads = 0;
  let previewScrollWrites = 0;
  const trappedPreviewMessagesList = {
    get scrollHeight() {
      previewLayoutReads++;
      return 1000;
    },
    get clientHeight() {
      previewLayoutReads++;
      return 500;
    },
    get scrollTop() {
      previewLayoutReads++;
      return 0;
    },
    set scrollTop(_v) {
      previewScrollWrites++;
    },
  };
  const liveBox = { className: "stream-live-content" };
  const msgBody = {
    querySelector(sel) {
      if (sel === ".stream-live-content") return liveBox;
      return null;
    },
    appendChild() {},
    insertBefore() {},
  };
  const botEl = {
    querySelector(sel) {
      return sel === ".msg-body" ? msgBody : null;
    },
  };
  const previewCtx = {
    activeSessionId: "s1",
    isMessagesListSticky: true,
    messagesList: trappedPreviewMessagesList,
    document: { getElementById: () => botEl },
    _getStreamingMarkdownClient: () => null,
    renderHybridContentIntoContainer: () => false,
  };
  vm.runInNewContext(
    `${fnBody}; renderStreamingJobPreview({ targetSessionId: "s1", botMsgId: "b1", streamText: "Hello **world**" });`,
    previewCtx
  );
  assert.equal(previewLayoutReads, 0, "Zero layout reads allowed in renderStreamingJobPreview when passive stickiness is active");
  assert.equal(previewScrollWrites, 1, "Sticky messagesList should auto-scroll");

  // Runtime trap check: verify _scrollMessagesListIfSticky writes scrollTop without reading layout
  const scrollFnStart = appJsSrc.indexOf("function _scrollMessagesListIfSticky(");
  assert.notEqual(scrollFnStart, -1);
  let sDepth = 0;
  let sInBody = false;
  let sEnd = scrollFnStart;
  for (let i = scrollFnStart; i < appJsSrc.length; i++) {
    if (appJsSrc[i] === "{") {
      sDepth++;
      sInBody = true;
    } else if (appJsSrc[i] === "}") {
      sDepth--;
      if (sInBody && sDepth === 0) {
        sEnd = i + 1;
        break;
      }
    }
  }
  const scrollFnBody = appJsSrc.slice(scrollFnStart, sEnd);
  let layoutReads = 0;
  let scrollTopWrites = 0;
  const trappedMessagesList = {
    get scrollHeight() {
      layoutReads++;
      return 1000;
    },
    get clientHeight() {
      layoutReads++;
      return 500;
    },
    get scrollTop() {
      layoutReads++;
      return 0;
    },
    set scrollTop(_v) {
      scrollTopWrites++;
    },
  };
  const ctx = { messagesList: trappedMessagesList, isMessagesListSticky: true };
  vm.runInNewContext(`${scrollFnBody}; _scrollMessagesListIfSticky();`, ctx);
  assert.equal(layoutReads, 0, "Zero layout reads allowed during streaming auto-scroll");
  assert.equal(scrollTopWrites, 1, "Sticky messagesList should still auto-scroll");
});
