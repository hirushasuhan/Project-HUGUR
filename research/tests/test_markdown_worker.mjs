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
const markdownCoreSrc = fs.readFileSync(path.join(UI_DIR, "markdown_core.js"), "utf8");
const workerSrc = fs.readFileSync(path.join(UI_DIR, "markdown_worker.js"), "utf8");
function readCombinedUiJs() {
  const parts = [fs.readFileSync(path.join(UI_DIR, "app.js"), "utf8")];
  const modulesDir = path.join(UI_DIR, "modules");
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.name.endsWith(".js")) parts.push(fs.readFileSync(full, "utf8"));
    }
  };
  if (fs.existsSync(modulesDir)) walk(modulesDir);
  return parts.join("\n").replace(/^\s*export\s+(?=(?:async\s+)?function\b|const\b|let\b|var\b|class\b)/gm, "");
}
const appJsSrc = readCombinedUiJs();
const openuiHostSrc = fs.readFileSync(path.join(UI_DIR, "openui_host.js"), "utf8");

/**
 * Load the main-thread formatMarkdown / sanitizeUrl / escapeHtml wrappers from app.js
 * with markdown_core.js preloaded on window.HugurMarkdownCore so we can verify
 * byte-for-byte parity between the Web Worker and main-thread execution.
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
  vm.createContext(sandbox);
  vm.runInContext(markdownCoreSrc, sandbox);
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
    extractFn("_buildCodeBlockHeaderInnerHtml"),
    extractFn("_buildCodeBlockHtml"),
    extractFn("_buildMdTableHeaderMeta"),
    extractFn("_renderMdTableRowCellsHtml"),
    extractFn("formatMarkdown"),
  ].join("\n\n");
  vm.runInContext(snippet, sandbox);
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

function loadMainThreadMarkdownCoreWithVendor() {
  const sandbox = { window: null, console };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  const ctx = vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "hljs.min.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "katex.min.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(UI_DIR, "markdown_core.js"), "utf8"), ctx);
  return sandbox.HugurMarkdownCore;
}

test("Parity and XSS sanitization: worker output matches synchronous formatMarkdown byte-for-byte", () => {
  const mainThreadCore = loadMainThreadMarkdownCoreWithVendor();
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

    // Unclosed trailing fenced code block (streaming fallback parity)
    [
      "Streaming snippet:",
      "```python",
      "def x(a, b):",
      "    return a * b  # **not bold** <script>alert(1)</script>",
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
    const mainThreadHtml = mainThreadCore.formatMarkdown(sample);
    assert.equal(workerHtml, mainThreadHtml, "Worker HTML must match main-thread markdown_core formatMarkdown byte-for-byte");

    // Verify synchronous fallback in app.js also sanitizes XSS cleanly
    const syncFallbackHtml = appSyncFormatMarkdown(sample);
    assert.equal(syncFallbackHtml.includes("<script>"), false);
    assert.equal(syncFallbackHtml.includes("javascript:alert"), false);

    // Verify XSS controls
    assert.equal(workerHtml.includes("<script>"), false);
    assert.equal(workerHtml.includes("javascript:alert"), false);
    assert.equal(workerHtml.includes("vbscript:"), false);
    assert.equal(workerHtml.includes("data:text/html"), false);
  }
});

test("Rich rendering: Highlight.js, KaTeX (with mhchem + currency guard), and Mermaid placeholders in worker", () => {
  const mainThreadCore = loadMainThreadMarkdownCoreWithVendor();
  const worker = createInProcessWorkerHarness();
  let reply = null;
  worker.onmessage = (ev) => {
    reply = ev.data;
  };

  const richInput = [
    "Inline math $E = mc^2$ and \\(d_k\\) plus chemistry $\\ce{H2O}$ and currency Costs $25 to $50 or $100 or $25-$50.",
    "",
    "$$",
    "\\text{Attention}(Q, K, V) = \\text{softmax}\\left(\\frac{QK^T}{\\sqrt{d_k}}\\right)V",
    "$$",
    "",
    "\\[",
    "\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}",
    "\\]",
    "",
    "```python",
    "def scaled_dot_product(q, k):",
    "    return q @ k  # <script>alert(1)</script>",
    "```",
    "",
    "```rust",
    "fn main() { let x: u32 = 42; println!(\"{}\", x); }",
    "```",
    "",
    "```typescript",
    "export const add = (a: number, b: number): number => a + b;",
    "```",
    "",
    "```json",
    "{\"status\": \"ok\", \"count\": 3}",
    "```",
    "",
    "```bash",
    "echo \"hello\" && exit 0",
    "```",
    "",
    "```mermaid",
    "graph LR",
    "  A[Input] --> B[<script>alert(1)</script>]",
    "```",
  ].join("\n");

  worker.postMessage({ type: "parse", taskId: "rich", gen: 1, text: richInput, isStreaming: false });
  assert.equal(reply.type, "parsed");
  const workerHtml = reply.result.blocks.join("\n");
  assert.equal(workerHtml, mainThreadCore.formatMarkdown(richInput));

  // Highlight.js tokens present for Python, Rust, TypeScript, JSON, Bash
  assert.ok(workerHtml.includes('class="language-python font-mono-target hljs"'));
  assert.ok(workerHtml.includes('class="language-rust font-mono-target hljs"'));
  assert.ok(workerHtml.includes('class="language-typescript font-mono-target hljs"'));
  assert.ok(workerHtml.includes('class="language-json font-mono-target hljs"'));
  assert.ok(workerHtml.includes('class="language-bash font-mono-target hljs"'));
  assert.ok(workerHtml.includes("hljs-keyword"));
  assert.ok(workerHtml.includes("hljs-string"));
  assert.ok(workerHtml.includes("hljs-number"));

  // KaTeX inline & display math rendered with click-to-copy metadata
  assert.ok(workerHtml.includes("hugur-math-inline"));
  assert.ok(workerHtml.includes("hugur-math-display"));
  assert.ok(workerHtml.includes('data-action="copy-latex"'));
  assert.ok(workerHtml.includes('class="katex"'));
  assert.ok(workerHtml.includes('class="katex-display"'));

  // Currency strings MUST remain plain text
  assert.ok(workerHtml.includes("Costs $25 to $50 or $100 or $25-$50."));

  // Mermaid structured placeholder emitted with preserved escaped source
  assert.ok(workerHtml.includes("mermaid-block-wrapper"));
  assert.ok(workerHtml.includes('data-mermaid-rendered="false"'));
  assert.ok(workerHtml.includes('data-action="mermaid-view-diagram"'));
  assert.ok(workerHtml.includes('data-action="mermaid-view-source"'));
  assert.ok(workerHtml.includes('data-action="mermaid-zoom-in"'));
  assert.ok(workerHtml.includes("graph LR"));

  // Negative controls: no raw <script> tags
  assert.equal(workerHtml.includes("<script>"), false);

  // Negative control: KaTeX trust:false blocks executable javascript: href anchor injection
  const hostileMath = "$\\href{javascript:alert(1)}{click}$";
  const hostileHtml = mainThreadCore.formatMarkdown(hostileMath);
  assert.equal(/<a\b/i.test(hostileHtml), false);
  assert.equal(/href\s*=\s*["']?\s*javascript:/i.test(hostileHtml), false);

  // Negative control: unclosed streaming mermaid block marked data-mermaid-streaming="true"
  const streamingMermaid = "```mermaid\ngraph TD\n  A --> B";
  const streamingHtml = mainThreadCore.formatMarkdown(streamingMermaid);
  assert.ok(streamingHtml.includes('data-mermaid-streaming="true"'));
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

test("parseHybridSegments incremental scanState matches stateless core and delegates from openui_host.js", () => {
  const fullHybrid = [
    "Intro paragraph with **markdown**.",
    "",
    "```openui-lang",
    "root = Card([hdr])",
    'hdr = CardHeader("Metrics", "Live")',
    "]]>openui:scripts {\"count\": 1}",
    '[{"name":"evil","code":"alert(1)"}]',
    "```",
    "",
    "Middle markdown section.",
    "",
    "```openui",
    'root = Stack([Text("Second card")])',
    "```",
    "",
    "Closing summary.",
  ].join("\n");

  const fakeWindow = {};
  const hostCtx = vm.createContext({
    window: fakeWindow,
    document: { documentElement: null, querySelectorAll: () => [] },
    Proxy,
    WeakMap,
    MutationObserver: undefined,
  });
  vm.runInContext(markdownCoreSrc, hostCtx);
  vm.runInContext(openuiHostSrc, hostCtx);

  const Host = fakeWindow.HugurOpenUIHost;
  const coreState = { committedOffset: 0, committedPrefix: "", committedSegments: [] };
  const hostState = { committedOffset: 0, committedPrefix: "", committedSegments: [] };

  for (let end = 1; end <= fullHybrid.length; end += 7) {
    const chunk = fullHybrid.slice(0, end);
    const isStreaming = end < fullHybrid.length;
    const stateless = MarkdownCore.parseHybridSegments(chunk, isStreaming);
    const coreInc = MarkdownCore.parseHybridSegments(chunk, isStreaming, coreState);
    const hostInc = JSON.parse(JSON.stringify(Host.parseHybridSegments(chunk, isStreaming, hostState)));
    assert.deepEqual(coreInc, stateless, `Incremental core mismatch at offset ${end}`);
    assert.deepEqual(hostInc, stateless, `Host delegated parse mismatch at offset ${end}`);
  }

  const finalStateless = MarkdownCore.parseHybridSegments(fullHybrid, false);
  const finalCore = MarkdownCore.parseHybridSegments(fullHybrid, false, coreState);
  const finalHost = JSON.parse(JSON.stringify(Host.parseHybridSegments(fullHybrid, false, hostState)));
  assert.deepEqual(finalCore, finalStateless);
  assert.deepEqual(finalHost, finalStateless);
  assert.ok(coreState.committedOffset > 0, "scanState.committedOffset must advance across closed fences");
  assert.equal(hostState.committedOffset, coreState.committedOffset);
  assert.equal(finalCore[1].content.includes("openui:scripts"), false);

  // Prefix mismatch resets scanState cleanly
  const resetSegs = MarkdownCore.parseHybridSegments("Different intro\n\n```openui-lang\nroot = Card([])\n```", false, coreState);
  assert.equal(resetSegs.length, 2);
  assert.equal(resetSegs[0].content, "Different intro");

  // Empty text resets scanState cleanly
  assert.deepEqual(MarkdownCore.parseHybridSegments("   ", false, coreState), []);
  assert.equal(coreState.committedOffset, 0);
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
  client.requestParse("task-1", "Frame 2", true, onResult);
  client.requestParse("task-1", "Frame 3", true, onResult);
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

test("Rapid 500-frame worker stream coalesces to <=1 in-flight parse and matches final parity", () => {
  const inProcessWorker = createInProcessWorkerHarness();
  const dispatched = [];
  let pendingWorkerMsgs = [];
  const asyncMockWorker = {
    onmessage: null,
    onerror: null,
    postMessage(msg) {
      dispatched.push(msg);
      pendingWorkerMsgs.push(msg);
    },
    terminate() {},
  };
  const flushOneWorkerMessage = () => {
    const next = pendingWorkerMsgs.shift();
    if (!next) return false;
    let reply = null;
    inProcessWorker.onmessage = (ev) => {
      reply = ev.data;
    };
    inProcessWorker.postMessage(next);
    if (reply && typeof asyncMockWorker.onmessage === "function") {
      asyncMockWorker.onmessage({ data: reply });
    }
    return true;
  };

  const client = MarkdownCore.createStreamingParseClient({
    createWorker: () => asyncMockWorker,
  });

  const block = [
    "## Frame Section",
    "",
    "Paragraph with **bold**, `code`, and [bad](javascript:alert(1)).",
    "",
    "| Metric | Usage |",
    "| --- | --- |",
    "| CPU | 72% |",
    "",
  ].join("\n");
  let fullDoc = "";
  while (fullDoc.length < 500 * 32 + 128) fullDoc += block;

  let lastApplied = null;
  let applyCount = 0;
  for (let f = 1; f <= 500; f++) {
    client.requestParse("burst-500", fullDoc.slice(0, f * 32), true, (res) => {
      lastApplied = res;
      applyCount++;
    });
    assert.ok(pendingWorkerMsgs.length <= 1, "Worker must never have more than 1 in-flight request per job");
    if (f % 50 === 0) {
      flushOneWorkerMessage();
    }
  }
  while (flushOneWorkerMessage()) {
    // Drain all remaining queued worker messages.
  }

  assert.ok(dispatched.length < 500, `Expected latest-wins coalescing (<500 dispatches), got ${dispatched.length}`);
  assert.ok(applyCount >= 2, "Expected multiple applied snapshots during 500-frame burst");
  const expectedHtml = MarkdownCore.formatMarkdown(fullDoc.slice(0, 500 * 32));
  assert.equal(lastApplied.blocks.join("\n"), expectedHtml);
  assert.equal(expectedHtml.includes("javascript:alert"), false);
});

test("Committed chunk worker parsing (parse_chunk) preserves order and drops stale chunks on invalidate/cancel/session-switch", () => {
  const inProcessWorker = createInProcessWorkerHarness();
  const pending = [];
  const mockWorker = {
    onmessage: null,
    onerror: null,
    postMessage(msg) {
      pending.push(msg);
    },
    terminate() {},
  };
  const deliver = (msg) => {
    let reply = null;
    inProcessWorker.onmessage = (ev) => {
      reply = ev.data;
    };
    inProcessWorker.postMessage(msg);
    mockWorker.onmessage({ data: reply });
  };

  const client = MarkdownCore.createStreamingParseClient({
    createWorker: () => mockWorker,
  });

  const received = [];
  client.requestChunkParse("job-1", "## Chunk 1\n\nBody 1 [bad](javascript:alert(1))\n\n", (html) => {
    received.push(html);
  });
  client.requestChunkParse("job-1", "## Chunk 2\n\nBody 2\n\n", (html) => {
    received.push(html);
  });
  assert.equal(pending.length, 1, "FIFO chunk queue keeps at most 1 chunk in-flight");
  assert.equal(pending[0].type, "parse_chunk");

  deliver(pending.shift());
  assert.equal(received.length, 1);
  assert.equal(received[0].includes("javascript:alert"), false);
  assert.equal(pending.length, 1, "Second chunk dispatched after first completes");

  // Invalidate before second chunk arrives (simulates SSE reset)
  client.invalidate("job-1");
  deliver(pending.shift());
  assert.equal(received.length, 1, "Stale chunk after invalidate must be dropped");

  // Session switch (invalidateAll) drops in-flight chunk
  client.requestChunkParse("job-1", "After reset", (html) => received.push(html));
  client.invalidateAll();
  deliver(pending.shift());
  assert.equal(received.length, 1, "Stale chunk after invalidateAll must be dropped");

  // Cancel drops in-flight chunk
  client.requestChunkParse("job-2", "Before cancel", (html) => received.push(html));
  client.cancel("job-2");
  deliver(pending.shift());
  assert.equal(received.length, 1, "Stale chunk after cancel must be dropped");
});

test("Unified streaming state machine has no duplicate patchers and blocks stale worker DOM mutations", () => {
  assert.equal(
    appJsSrc.includes("function patchMarkdownBlocks("),
    false,
    "Duplicate patchMarkdownBlocks patcher must not exist in app.js"
  );
  assert.equal(
    appJsSrc.includes("function applyParsedHybridContent("),
    false,
    "Duplicate applyParsedHybridContent patcher must not exist in app.js"
  );

  // Extract renderStreamingJobPreview and verify delayed worker callback after session switch / cancel is ignored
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

  let capturedCallback = null;
  let domRenderCalls = 0;
  const liveBox = { className: "stream-live-content" };
  const msgBody = {
    querySelector(sel) {
      return sel === ".stream-live-content" ? liveBox : null;
    },
    appendChild() {},
    insertBefore() {},
  };
  const botEl = {
    querySelector(sel) {
      return sel === ".msg-body" ? msgBody : null;
    },
  };
  const jobInfo = {
    taskId: "t-stale",
    targetSessionId: "sess-A",
    botMsgId: "bot-A",
    streamText: "```openui-lang\nroot = Card([])\n```",
  };
  const activeChatJobs = new Map([["t-stale", jobInfo]]);
  const ctx = {
    window: { HugurMarkdownCore: MarkdownCore },
    activeSessionId: "sess-A",
    activeChatJobs,
    isMessagesListSticky: true,
    messagesList: { scrollTop: 0 },
    document: { getElementById: () => botEl },
    _getStreamingMarkdownClient: () => ({
      canUseWorker: () => true,
      requestParse(_taskKey, _text, _isStreaming, cb) {
        capturedCallback = cb;
      },
    }),
    renderHybridContentIntoContainer() {
      domRenderCalls++;
      return true;
    },
  };
  vm.runInNewContext(`${fnBody}; renderStreamingJobPreview(jobInfo);`, Object.assign(ctx, { jobInfo }));
  assert.equal(typeof capturedCallback, "function");

  // Simulate session switch before worker replies -> callback must NOT render into DOM
  ctx.activeSessionId = "sess-B";
  capturedCallback(MarkdownCore.parseStreamingPayload(jobInfo.streamText, true));
  assert.equal(domRenderCalls, 0, "Stale worker response after session switch must not mutate DOM");

  // Switch back to sess-A, but cancel/remove job from activeChatJobs -> still must NOT render
  ctx.activeSessionId = "sess-A";
  activeChatJobs.delete("t-stale");
  capturedCallback(MarkdownCore.parseStreamingPayload(jobInfo.streamText, true));
  assert.equal(domRenderCalls, 0, "Stale worker response after job cancel must not mutate DOM");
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

test("index.html contains zero eager <link> or <script> tags for rich-Markdown vendor bundles", () => {
  const indexHtml = fs.readFileSync(path.join(UI_DIR, "index.html"), "utf8");
  const linkHrefs = [...indexHtml.matchAll(/<link\b[^>]*href=["']([^"']+)["']/gi)].map((m) => m[1]);
  const scriptSrcs = [...indexHtml.matchAll(/<script\b[^>]*src=["']([^"']+)["']/gi)].map((m) => m[1]);
  const allRefs = [...linkHrefs, ...scriptSrcs];

  for (const forbidden of [
    "assets/vendor/katex.min.css",
    "assets/vendor/hljs.min.js",
    "assets/vendor/katex.min.js",
    "assets/vendor/mermaid.min.js",
  ]) {
    assert.equal(
      allRefs.some((ref) => ref.includes(forbidden)),
      false,
      `desktop/ui/index.html must not eagerly load ${forbidden}`
    );
  }
});

test("markdown_worker.js lazy-loads hljs.min.js and katex.min.js only on first matching content", () => {
  const importedPaths = [];
  const posted = [];
  const workerCtx = {
    self: null,
    importScripts(relPath) {
      importedPaths.push(relPath);
      const fullPath = path.join(UI_DIR, relPath);
      const code = fs.readFileSync(fullPath, "utf8");
      vm.runInContext(code, ctx);
    },
    postMessage(msg) {
      posted.push(msg);
    },
    console,
  };
  workerCtx.self = workerCtx;
  const ctx = vm.createContext(workerCtx);
  vm.runInContext(workerSrc, ctx);

  // Startup only imports markdown_core.js
  assert.deepEqual(importedPaths, ["markdown_core.js"]);

  // Plain-text, currency-only, OpenUI-only, and Mermaid-only inputs must NOT import hljs or katex
  const nonVendorInputs = [
    "Hello **world**! Here is a [link](https://example.com) and `inline code`.",
    "Pricing is $25 to $50 or $100 or $25-$50 per seat.",
    "```openui-lang\nroot = Card([])\n```",
    "```mermaid\ngraph TD\n  A --> B\n```",
    "```\nplain fenced block without language\n```",
  ];
  for (let i = 0; i < nonVendorInputs.length; i++) {
    workerCtx.onmessage({
      data: { type: "parse", taskId: `plain-${i}`, gen: i + 1, text: nonVendorInputs[i], isStreaming: false },
    });
  }
  assert.deepEqual(
    importedPaths,
    ["markdown_core.js"],
    "Plain text, currency, OpenUI, and Mermaid inputs must not import hljs.min.js or katex.min.js"
  );

  // First language code block loads hljs.min.js once (and still not katex.min.js)
  workerCtx.onmessage({
    data: { type: "parse", taskId: "code-1", gen: 10, text: "```python\ndef f(x): return x + 1\n```", isStreaming: false },
  });
  assert.deepEqual(importedPaths, ["markdown_core.js", "assets/vendor/hljs.min.js"]);
  const codeHtml = posted[posted.length - 1].result.blocks.join("\n");
  assert.ok(codeHtml.includes("hljs-keyword"));

  // Second code block does not re-import hljs.min.js
  workerCtx.onmessage({
    data: { type: "parse_chunk", taskId: "code-2", gen: 11, text: "```javascript\nconst a = 1;\n```" },
  });
  assert.deepEqual(importedPaths, ["markdown_core.js", "assets/vendor/hljs.min.js"]);
  assert.ok(posted[posted.length - 1].html.includes("hljs-keyword"));

  // First math expression loads katex.min.js once
  workerCtx.onmessage({
    data: { type: "parse", taskId: "math-1", gen: 12, text: "Equation: $E = mc^2$", isStreaming: false },
  });
  assert.deepEqual(importedPaths, ["markdown_core.js", "assets/vendor/hljs.min.js", "assets/vendor/katex.min.js"]);
  const mathHtml = posted[posted.length - 1].result.blocks.join("\n");
  assert.ok(mathHtml.includes('class="katex"'));

  // Subsequent math expression does not re-import katex.min.js
  workerCtx.onmessage({
    data: { type: "parse", taskId: "math-2", gen: 13, text: "$$\n\\frac{1}{2}\n$$", isStreaming: false },
  });
  assert.deepEqual(importedPaths, ["markdown_core.js", "assets/vendor/hljs.min.js", "assets/vendor/katex.min.js"]);
});

test("markdown_core.js emits safe math placeholders when global.katex is absent and preserves currency guard", () => {
  const sandbox = { window: null, console };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  const ctx = vm.createContext(sandbox);
  vm.runInContext(markdownCoreSrc, ctx);
  const coreNoVendor = sandbox.HugurMarkdownCore;

  const input = [
    "Inline $E = mc^2$ and \\(a < b\\) and currency $25 to $50 or $100.",
    "",
    "$$",
    "\\frac{1}{2} + <script>alert(1)</script>",
    "$$",
  ].join("\n");

  const html = coreNoVendor.formatMarkdown(input);
  assert.ok(html.includes('data-math-pending="true"'));
  assert.ok(html.includes('data-math-display="false"'));
  assert.ok(html.includes('data-math-display="true"'));
  assert.ok(html.includes('data-action="copy-latex"'));
  assert.ok(html.includes('data-latex="E = mc^2"'));
  assert.ok(html.includes('data-latex="a &lt; b"'));
  assert.ok(html.includes("currency $25 to $50 or $100."));
  assert.equal(html.includes("<script>"), false, "Raw <script> must be escaped inside math placeholders");

  // Currency-only strings must report hasRenderableMath === false
  assert.equal(coreNoVendor.hasRenderableMath("Costs $25 to $50 or $100 or $25-$50."), false);
  assert.equal(coreNoVendor.hasRenderableMath("```js\nconst price = `$x$`;\n```"), false);
  assert.equal(coreNoVendor.hasRenderableMath("Inline $E = mc^2$"), true);
  assert.equal(coreNoVendor.hasRenderableMath("$$\n\\alpha + \\beta\n$$"), true);
});

test("rich_render.js lazy-loads hljs, katex, and mermaid on first use with single-flight dedupe and retry on failure", async () => {
  const richRenderSrc = fs.readFileSync(path.join(UI_DIR, "rich_render.js"), "utf8");
  const hljsSrc = fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "hljs.min.js"), "utf8");
  const katexSrc = fs.readFileSync(path.join(UI_DIR, "assets", "vendor", "katex.min.js"), "utf8");

  function createMiniDomEnv({ failOnceFor = new Set(), mermaidMock = null } = {}) {
    const createdAssets = [];
    const headChildren = [];
    const failedOnce = new Set();

    function makeClassList(initial = []) {
      const set = new Set(initial);
      return {
        add(...cls) {
          for (const c of cls) set.add(c);
        },
        remove(...cls) {
          for (const c of cls) set.delete(c);
        },
        toggle(c, force) {
          if (force === undefined) {
            if (set.has(c)) set.delete(c);
            else set.add(c);
          } else if (force) {
            set.add(c);
          } else {
            set.delete(c);
          }
        },
        contains(c) {
          return set.has(c);
        },
        toArray() {
          return Array.from(set);
        },
      };
    }

    function makeElement(tagName) {
      const listeners = new Map();
      const attrs = new Map();
      const el = {
        tagName: tagName.toUpperCase(),
        src: "",
        href: "",
        rel: "",
        async: false,
        parentNode: null,
        isConnected: true,
        sheet: null,
        classList: makeClassList(),
        setAttribute(k, v) {
          attrs.set(k, String(v));
        },
        getAttribute(k) {
          return attrs.has(k) ? attrs.get(k) : null;
        },
        removeAttribute(k) {
          attrs.delete(k);
        },
        addEventListener(evt, fn) {
          if (!listeners.has(evt)) listeners.set(evt, []);
          listeners.get(evt).push(fn);
        },
        dispatch(evt) {
          const fns = (listeners.get(evt) || []).slice();
          listeners.delete(evt);
          for (const fn of fns) fn();
        },
        remove() {
          const idx = headChildren.indexOf(el);
          if (idx !== -1) headChildren.splice(idx, 1);
          el.parentNode = null;
        },
      };
      return el;
    }

    const head = {
      appendChild(el) {
        el.parentNode = head;
        headChildren.push(el);
        scheduleAsset(el);
        return el;
      },
      insertBefore(el) {
        return head.appendChild(el);
      },
      querySelector(sel) {
        if (sel.includes("katex-css")) {
          return headChildren.find((c) => c.tagName === "LINK" && c.getAttribute("data-hugur-vendor") === "katex-css") || null;
        }
        return null;
      },
    };

    const document = {
      documentElement: { getAttribute: () => "dark" },
      head,
      body: { removeChild() {} },
      getElementById: () => null,
      querySelector(sel) {
        const m = sel.match(/script\[data-hugur-vendor="([^"]+)"\]/);
        if (m) {
          return headChildren.find((c) => c.tagName === "SCRIPT" && c.getAttribute("data-hugur-vendor") === m[1]) || null;
        }
        return null;
      },
      createElement: makeElement,
    };

    const sandbox = { window: null, document, console, Promise, WeakSet, Map, Set, setTimeout };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    const ctx = vm.createContext(sandbox);
    vm.runInContext(markdownCoreSrc, ctx);
    vm.runInContext(richRenderSrc, ctx);

    function scheduleAsset(el) {
      const vendorKey = el.getAttribute("data-hugur-vendor");
      createdAssets.push({ tag: el.tagName, vendorKey, src: el.src || el.href });
      setTimeout(() => {
        if (failOnceFor.has(vendorKey) && !failedOnce.has(vendorKey)) {
          failedOnce.add(vendorKey);
          el.dispatch("error");
          return;
        }
        if (vendorKey === "hljs") {
          vm.runInContext(hljsSrc, ctx);
        } else if (vendorKey === "katex-js") {
          vm.runInContext(katexSrc, ctx);
        } else if (vendorKey === "katex-css") {
          el.sheet = {};
        } else if (vendorKey === "mermaid") {
          sandbox.mermaid = mermaidMock;
        }
        el.dispatch("load");
      }, 5);
    }

    return {
      sandbox,
      RichRender: sandbox.HugurRichRender,
      Core: sandbox.HugurMarkdownCore,
      createdAssets,
      makeClassList,
    };
  }

  const mermaidInitCalls = [];
  const mermaidRenderCalls = [];
  const mockMermaid = {
    initialize(cfg) {
      mermaidInitCalls.push(cfg);
    },
    async render(id, src) {
      mermaidRenderCalls.push({ id, src });
      return { svg: `<svg data-id="${id}"><g>${src}</g></svg>` };
    },
  };

  const env = createMiniDomEnv({
    failOnceFor: new Set(["hljs", "mermaid"]),
    mermaidMock: mockMermaid,
  });

  // 1) Highlight.js: first load fails -> promise cleared -> retry succeeds once with deduplication
  await assert.rejects(() => env.RichRender._ensureHljsLoaded(), /Failed to load Highlight\.js/);
  const codeEl = {
    className: "language-python font-mono-target",
    textContent: "def add(a, b):\n    return a + b",
    innerHTML: "def add(a, b):\n    return a + b",
    isConnected: true,
    classList: env.makeClassList(["language-python", "font-mono-target"]),
    closest: () => null,
    getAttribute: () => null,
    setAttribute() {},
    removeAttribute() {},
  };
  const codeContainer = {
    matches: () => false,
    querySelectorAll(sel) {
      if (sel.includes('code[class*="language-"]')) return [codeEl];
      return [];
    },
  };
  // Concurrent hydrateContainer calls should only inject one hljs script on retry
  env.RichRender.hydrateContainer(codeContainer);
  env.RichRender.hydrateContainer(codeContainer);
  await env.RichRender._ensureHljsLoaded();
  await new Promise((r) => setTimeout(r, 15));

  assert.equal(codeEl.classList.contains("hljs"), true);
  assert.ok(codeEl.innerHTML.includes("hljs-keyword"));
  assert.equal(
    env.createdAssets.filter((a) => a.vendorKey === "hljs").length,
    2,
    "Expected 1 failed attempt + 1 deduplicated retry for hljs.min.js"
  );

  // 2) KaTeX: hydrates placeholder with trust:false and preserves click-to-copy metadata
  const mathAttrs = new Map([
    ["data-action", "copy-latex"],
    ["data-latex", "\\href{javascript:alert(1)}{E = mc^2}"],
    ["data-math-display", "false"],
    ["data-math-pending", "true"],
  ]);
  const mathNode = {
    innerHTML: "\\href{javascript:alert(1)}{E = mc^2}",
    isConnected: true,
    classList: env.makeClassList(["hugur-math", "hugur-math-inline", "hugur-math-pending"]),
    getAttribute: (k) => (mathAttrs.has(k) ? mathAttrs.get(k) : null),
    removeAttribute: (k) => mathAttrs.delete(k),
    closest(sel) {
      return sel === "[data-action='copy-latex']" ? mathNode : null;
    },
  };
  const mathContainer = {
    matches: () => false,
    querySelectorAll(sel) {
      if (sel === ".hugur-math" || sel.includes("data-math-pending")) return [mathNode];
      return [];
    },
  };
  env.RichRender.hydrateContainer(mathContainer);
  env.RichRender.hydrateContainer(mathContainer);
  await Promise.all([env.RichRender._ensureKatexCssLoaded(), env.RichRender._ensureKatexJsLoaded()]);
  await new Promise((r) => setTimeout(r, 15));

  assert.equal(mathNode.classList.contains("hugur-math-pending"), false);
  assert.equal(mathNode.getAttribute("data-math-pending"), null);
  assert.ok(mathNode.innerHTML.includes('class="katex"'));
  assert.equal(/<a\b/i.test(mathNode.innerHTML), false, "KaTeX trust:false must block executable anchor injection");
  assert.equal(env.createdAssets.filter((a) => a.vendorKey === "katex-css").length, 1);
  assert.equal(env.createdAssets.filter((a) => a.vendorKey === "katex-js").length, 1);

  let copiedLatex = null;
  assert.equal(env.RichRender.handleActionClick(mathNode, (val) => { copiedLatex = val; }), true);
  assert.equal(copiedLatex, "\\href{javascript:alert(1)}{E = mc^2}");

  // 3) Mermaid: first load fails cleanly (error banner + source view), retry succeeds with securityLevel: "strict"
  const mermaidAttrs = new Map([
    ["data-mermaid-rendered", "false"],
    ["data-mermaid-view", "diagram"],
    ["data-mermaid-zoom", "1"],
  ]);
  const targetEl = { innerHTML: "", querySelector: () => null };
  const errEl = { textContent: "", classList: env.makeClassList(["hidden"]) };
  const diagramView = { classList: env.makeClassList(["hidden"]) };
  const sourceView = { classList: env.makeClassList([]) };
  const wrapperEl = {
    isConnected: true,
    getAttribute: (k) => (mermaidAttrs.has(k) ? mermaidAttrs.get(k) : null),
    setAttribute: (k, v) => mermaidAttrs.set(k, String(v)),
    querySelector(sel) {
      if (sel === ".mermaid-source-code") return { textContent: "graph TD\n  A --> B" };
      if (sel === ".mermaid-render-target") return targetEl;
      if (sel === ".mermaid-error-banner") return errEl;
      if (sel === ".mermaid-diagram-view") return diagramView;
      if (sel === ".mermaid-source-view") return sourceView;
      return null;
    },
  };
  const mermaidContainer = {
    matches: () => false,
    querySelectorAll(sel) {
      if (sel === ".mermaid-block-wrapper") return [wrapperEl];
      return [];
    },
  };

  // First attempt fails (simulated offline) -> clean error banner + source view
  env.RichRender.hydrateContainer(mermaidContainer);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(wrapperEl.getAttribute("data-mermaid-rendered"), "error");
  assert.equal(wrapperEl.getAttribute("data-mermaid-view"), "source");
  assert.equal(errEl.classList.contains("hidden"), false);

  // Retry via theme re-hydration succeeds -> renders SVG with securityLevel: "strict"
  env.RichRender.rehydrateForTheme(mermaidContainer);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(wrapperEl.getAttribute("data-mermaid-rendered"), "true");
  assert.ok(targetEl.innerHTML.includes("<svg"));
  assert.equal(mermaidInitCalls.length, 1);
  assert.equal(mermaidInitCalls[0].securityLevel, "strict");
  assert.equal(mermaidInitCalls[0].startOnLoad, false);
  assert.equal(mermaidRenderCalls.length, 1);
  assert.equal(
    env.createdAssets.filter((a) => a.vendorKey === "mermaid").length,
    2,
    "Expected 1 failed attempt + 1 successful retry for mermaid.min.js"
  );
});

