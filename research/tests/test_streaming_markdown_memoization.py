"""Automated parity, memoization, reflow, and performance tests for incremental UI streaming.

Executes the real `desktop/ui/openui_host.js` and `desktop/ui/app.js` streaming/Markdown
functions inside Node.js with a lightweight DOM harness to verify:
  1. Exact HTML parity and XSS sanitization between incremental block streaming and `formatMarkdown`.
  2. Partial-block commit safety (unclosed fences, tables, lists, blockquotes).
  3. Hybrid slot & OpenUI mount memoization (zero redundant `formatMarkdown` / `reactRoot.render`
     calls on completed segments, and stable `toolProvider` / `handleAction` references).
  4. Zero read-after-write layout geometry accesses in `renderStreamingJobPreview` and 220 px
     auto-scroll threshold preservation.
  5. Linear scaling and < 25 ms cumulative parse time across 500 x 32-byte streaming frames.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"
OPENUI_HOST_JS = REPO_ROOT / "desktop" / "ui" / "openui_host.js"

NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const { performance } = require("perf_hooks");

const appSrc = fs.readFileSync(process.env.APP_JS, "utf8");
const hostSrc = fs.readFileSync(process.env.OPENUI_HOST_JS, "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`^function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

// Lightweight DOM implementation for testing streaming & layout read/write ordering
function createMockDom(onDomWrite) {
  class MockNode {
    constructor(tagName) {
      this.tagName = (tagName || "DIV").toUpperCase();
      this.children = [];
      this.parentNode = null;
      this.attributes = Object.create(null);
      this._className = "";
      this._innerHTML = "";
      this._textContent = "";
      this.classList = {
        _set: new Set(),
        add: (...cls) => {
          cls.forEach((c) => this.classList._set.add(c));
          this._className = Array.from(this.classList._set).join(" ");
        },
        remove: (...cls) => {
          cls.forEach((c) => this.classList._set.delete(c));
          this._className = Array.from(this.classList._set).join(" ");
        },
        contains: (c) => this.classList._set.has(c),
      };
    }
    get className() { return this._className; }
    set className(v) {
      this._className = String(v || "");
      this.classList._set = new Set(this._className.split(/\s+/).filter(Boolean));
    }
    get firstChild() { return this.children[0] || null; }
    get lastElementChild() { return this.children[this.children.length - 1] || null; }
    get innerHTML() {
      if (this.children.length > 0) {
        return this.children.map((c) => c._rawHtml !== undefined ? c._rawHtml : c.outerHTML).join("\n");
      }
      return this._innerHTML;
    }
    set innerHTML(val) {
      if (onDomWrite) onDomWrite("innerHTML", this);
      this._innerHTML = String(val || "");
      this.children = [];
      // If setting innerHTML on a temporary container used for _appendHtmlBefore,
      // expose a single child node carrying the exact HTML fragment.
      if (this._isTempFragmentHost && this._innerHTML) {
        const chunkNode = new MockNode("CHUNK");
        chunkNode._rawHtml = this._innerHTML;
        chunkNode.parentNode = this;
        this.children.push(chunkNode);
      }
    }
    get outerHTML() {
      if (this._rawHtml !== undefined) return this._rawHtml;
      return this._innerHTML;
    }
    get textContent() { return this._textContent; }
    set textContent(v) {
      if (onDomWrite) onDomWrite("textContent", this);
      this._textContent = String(v || "");
    }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
    appendChild(child) {
      if (onDomWrite) onDomWrite("appendChild", this);
      if (child.tagName === "#FRAGMENT") {
        const kids = child.children.slice();
        child.children = [];
        kids.forEach((k) => this.appendChild(k));
        return child;
      }
      if (child.parentNode) {
        const idx = child.parentNode.children.indexOf(child);
        if (idx !== -1) child.parentNode.children.splice(idx, 1);
      }
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(newNode, refNode) {
      if (onDomWrite) onDomWrite("insertBefore", this);
      if (newNode.tagName === "#FRAGMENT") {
        const kids = newNode.children.slice();
        newNode.children = [];
        kids.forEach((k) => this.insertBefore(k, refNode));
        return newNode;
      }
      if (newNode.parentNode) {
        const oldIdx = newNode.parentNode.children.indexOf(newNode);
        if (oldIdx !== -1) newNode.parentNode.children.splice(oldIdx, 1);
      }
      const idx = refNode ? this.children.indexOf(refNode) : -1;
      newNode.parentNode = this;
      if (idx === -1) this.children.push(newNode);
      else this.children.splice(idx, 0, newNode);
      return newNode;
    }
    replaceChild(newNode, oldNode) {
      if (onDomWrite) onDomWrite("replaceChild", this);
      const idx = this.children.indexOf(oldNode);
      if (idx !== -1) {
        oldNode.parentNode = null;
        newNode.parentNode = this;
        this.children[idx] = newNode;
      }
      return oldNode;
    }
    removeChild(child) {
      if (onDomWrite) onDomWrite("removeChild", this);
      const idx = this.children.indexOf(child);
      if (idx !== -1) {
        this.children.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }
    querySelector(sel) {
      const cls = sel.startsWith(".") ? sel.slice(1) : null;
      const walk = (node) => {
        for (const c of node.children) {
          if (cls && c.classList.contains(cls)) return c;
          if (!cls && c.tagName.toLowerCase() === sel.toLowerCase()) return c;
          const found = walk(c);
          if (found) return found;
        }
        return null;
      };
      return walk(this);
    }
    querySelectorAll(sel) {
      const cls = sel.startsWith(".") ? sel.slice(1) : null;
      const out = [];
      const walk = (node) => {
        for (const c of node.children) {
          if (cls && c.classList.contains(cls)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
  }

  const byId = Object.create(null);
  const documentElement = new MockNode("HTML");
  documentElement.setAttribute("data-theme", "dark");
  const body = new MockNode("BODY");
  const document = {
    documentElement,
    body,
    createElement(tag) {
      const el = new MockNode(tag);
      if (tag.toLowerCase() === "div") el._isTempFragmentHost = true;
      return el;
    },
    createDocumentFragment() {
      return new MockNode("#FRAGMENT");
    },
    getElementById(id) {
      return byId[id] || null;
    },
    querySelectorAll(sel) {
      return body.querySelectorAll(sel);
    },
    _registerId(id, el) {
      byId[id] = el;
    },
  };
  return { MockNode, document };
}

function buildRuntime({ onDomWrite, onFormatMarkdown } = {}) {
  const { MockNode, document } = createMockDom(onDomWrite);
  const windowObj = {
    document,
    open: () => {},
  };
  const fnNames = [
    "sanitizeUrl",
    "escapeHtml",
    "renderScrollableCodeRegion",
    "renderAccessibleTable",
    "_renderColorProgressBar",
    "_applyInlineMd",
    "_isMdTableRow",
    "_isMdTableSep",
    "_splitTableCells",
    "formatMarkdown",
    "resetStreamingContainerState",
    "_advanceMarkdownStreamBoundary",
    "_appendHtmlBefore",
    "_renderIncrementalMarkdown",
    "renderHybridContentIntoContainer",
    "renderStreamingJobPreview",
  ];
  const extracted = fnNames.map((n) => extractFunction(appSrc, n)).join("\n\n");

  const context = vm.createContext({
    window: windowObj,
    document,
    console,
    WeakMap,
    Set,
    Map,
    Array,
    Object,
    String,
    Number,
    Math,
    RegExp,
    JSON,
    Error,
    Proxy,
    Promise,
    activeSessionId: "sess-1",
    messagesList: null,
    chatInput: null,
    chatForm: null,
    isSessionGenerating: () => false,
    showPaiConfirm: async () => true,
  });

  vm.runInContext(hostSrc, context);
  vm.runInContext(`
    const _streamContainerStates = new WeakMap();
    const _hybridSlotStates = new WeakMap();
    ${extracted}
    const _origFormatMarkdown = formatMarkdown;
    formatMarkdown = function(text) {
      if (typeof __onFormatMarkdown === "function") __onFormatMarkdown(text);
      return _origFormatMarkdown(text);
    };
  `, context);

  context.__onFormatMarkdown = onFormatMarkdown || null;
  return { context, document, MockNode, window: windowObj };
}

// ---------------------------------------------------------------------------
// 1. Exact HTML Parity + XSS Sanitization + Partial-Block Safety
// ---------------------------------------------------------------------------
function testParityAndSecurity() {
  const { context, document } = buildRuntime();
  const fullDoc = [
    "# System Audit Report",
    "",
    "Intro paragraph with **bold**, *italic*, `inline_code()`, and a [safe link](https://example.com/docs?a=1&b=2).",
    "",
    "Security checks: [bad js](javascript:alert(1)), [bad data](data:text/html,<script>alert(1)</script>), [bad vb](vbscript:msgbox(1)), and raw <script>alert('xss')</script>.",
    "",
    "## Metrics Table",
    "",
    "| Metric | Usage | Confidence |",
    "| --- | --- | --- |",
    "| CPU | 82% | 91% |",
    "| Memory | 44% | 76% |",
    "",
    "### Key Findings",
    "",
    "- First unordered item with [#####]",
    "- Second unordered item with `sanitizeUrl`",
    "",
    "1. First ordered step",
    "2. Second ordered step",
    "",
    "> Multi-line blockquote line 1",
    "> Multi-line blockquote line 2",
    "",
    "```python",
    "def greet(name):",
    "    # blank line inside fenced code block must NOT split the fence",
    "",
    "    return f'<hello {name}>'",
    "```",
    "",
    "Final trailing paragraph without trailing newline.",
  ].join("\n");

  const container = document.createElement("div");
  container._isTempFragmentHost = false;

  // Stream in 32-byte chunks
  for (let i = 32; i < fullDoc.length; i += 32) {
    context.renderHybridContentIntoContainer(container, fullDoc.slice(0, i), { isStreaming: true });
  }
  context.renderHybridContentIntoContainer(container, fullDoc, { isStreaming: true });

  // Collect committed chunks + tail HTML
  const parts = [];
  for (const child of container.children) {
    const html = child._rawHtml !== undefined ? child._rawHtml : child._innerHTML;
    if (html && html.trim()) parts.push(html);
  }
  const streamedHtml = parts.join("\n");
  const referenceHtml = context.formatMarkdown(fullDoc);

  if (streamedHtml !== referenceHtml) {
    throw new Error(`HTML parity mismatch!\n--- STREAMED ---\n${streamedHtml}\n--- REFERENCE ---\n${referenceHtml}`);
  }
  if (/<script/i.test(streamedHtml) || /javascript:/i.test(streamedHtml) || /data:text\/html/i.test(streamedHtml) || /vbscript:/i.test(streamedHtml)) {
    throw new Error(`XSS payload leaked into streamed HTML: ${streamedHtml}`);
  }
  if (!streamedHtml.includes("chat-meter-wrap") || !streamedHtml.includes("code-block-wrapper") || !streamedHtml.includes("md-table-wrap")) {
    throw new Error("Expected Markdown classes missing from streamed HTML");
  }

  // Partial-block safety: unclosed fence, active table, contiguous list, multi-line blockquote
  const partialCases = [
    "```js\nconst a = 1;\n\nconst b = 2;\n",
    "| A | B |\n| --- | --- |\n| 1 | 2 |\n",
    "- item 1\n- item 2\n",
    "> quote 1\n> quote 2\n",
  ];
  for (const partial of partialCases) {
    const st = { committedEnd: 0, scanPos: 0, inFence: false, lastText: "" };
    const boundary = context._advanceMarkdownStreamBoundary(partial, st);
    if (boundary !== 0) {
      throw new Error(`Premature block commit (${boundary}) for partial block: ${JSON.stringify(partial)}`);
    }
  }

  return { parityOk: true, htmlLen: streamedHtml.length };
}

// ---------------------------------------------------------------------------
// 2. Hybrid Slot Memoization & OpenUI Referential Stability
// ---------------------------------------------------------------------------
function testHybridMemoization() {
  const mdCalls = [];
  const { context, document, window } = buildRuntime({
    onFormatMarkdown: (txt) => mdCalls.push(txt),
  });

  const roots = new Map();
  window.__HugurOpenUI = {
    React: {
      createElement(type, props, ...children) {
        return { type, props: props || {}, children };
      },
    },
    Renderer: "MockRenderer",
    ThemeProvider: "MockThemeProvider",
    hugurFullLibrary: { name: "mockLib" },
    sanitizeHref: (u) => u,
    createRoot(el) {
      const rec = {
        renders: [],
        unmounted: false,
        render(tree) {
          this.renders.push(tree);
        },
        unmount() {
          this.unmounted = true;
        },
      };
      roots.set(el, rec);
      return rec;
    },
  };

  const container = document.createElement("div");
  container._isTempFragmentHost = false;

  const seg0 = "# Intro\n\nFirst explanation paragraph.";
  const seg1 = "root = Card([hdr])\nhdr = CardHeader(\"CPU\", \"Live\")";
  const seg2 = "Middle commentary paragraph.";
  const seg3Base = "root = Card([m1])\nm1 = Metric(\"RAM\", \"42%\")";

  const prefixComplete =
    `${seg0}\n\`\`\`openui-lang\n${seg1}\n]]\>openui:scripts {"x":1}\n\`\`\`\n${seg2}\n\`\`\`openui-lang\n${seg3Base}`;

  // Initial render where seg0, seg1, seg2 are complete and seg3 is streaming
  context.renderHybridContentIntoContainer(container, prefixComplete, { isStreaming: true });

  const slot0 = container.children[0];
  const slot1 = container.children[1];
  const slot2 = container.children[2];
  const slot3 = container.children[3];

  const root1 = roots.get(slot1);
  const root3 = roots.get(slot3);
  if (!root1 || !root3) throw new Error("Expected OpenUI roots for slots 1 and 3");

  // Verify scripts marker was stripped on seg1
  const renderedSeg1Props = root1.renders[0].children[0].children[0].props;
  if (renderedSeg1Props.response.includes("openui:scripts")) {
    throw new Error("openui:scripts marker was not stripped!");
  }

  const initialToolProvider3 = root3.renders[0].children[0].children[0].props.toolProvider;
  const initialOnAction3 = root3.renders[0].children[0].children[0].props.onAction;

  // Reset counters before streaming 15 frames into segment 3
  mdCalls.length = 0;
  const seg1RendersBefore = root1.renders.length;
  const seg3RendersBefore = root3.renders.length;

  let curText = prefixComplete;
  for (let i = 0; i < 15; i++) {
    curText += `\nm${i + 2} = Metric("Item ${i}", "${i}%")`;
    context.renderHybridContentIntoContainer(container, curText, { isStreaming: true });
  }

  // Completed Markdown segments 0 and 2 must incur ZERO formatMarkdown calls
  if (mdCalls.length !== 0) {
    throw new Error(`Expected 0 formatMarkdown calls on completed segments, got ${mdCalls.length}`);
  }
  // Completed OpenUI segment 1 must incur ZERO reactRoot.render calls
  if (root1.renders.length !== seg1RendersBefore) {
    throw new Error(`Expected 0 re-renders on completed OpenUI slot 1, got ${root1.renders.length - seg1RendersBefore}`);
  }
  // Active OpenUI segment 3 should re-render 15 times with IDENTICAL toolProvider & onAction references
  if (root3.renders.length !== seg3RendersBefore + 15) {
    throw new Error(`Expected 15 renders on active OpenUI slot 3, got ${root3.renders.length - seg3RendersBefore}`);
  }
  for (let i = 1; i < root3.renders.length; i++) {
    const props = root3.renders[i].children[0].children[0].props;
    if (props.toolProvider !== initialToolProvider3) {
      throw new Error(`toolProvider reference changed on frame ${i}`);
    }
    if (props.onAction !== initialOnAction3) {
      throw new Error(`onAction reference changed on frame ${i}`);
    }
  }

  // Verify incremental parseHybridSegments matches stateless parseHybridSegments
  const stateless = window.HugurOpenUIHost.parseHybridSegments(curText, true);
  const scanState = { committedOffset: 0, committedPrefix: "", committedSegments: [] };
  let incremental = [];
  for (let i = 32; i <= curText.length; i += 32) {
    incremental = window.HugurOpenUIHost.parseHybridSegments(curText.slice(0, i), true, scanState);
  }
  incremental = window.HugurOpenUIHost.parseHybridSegments(curText, true, scanState);
  if (JSON.stringify(incremental) !== JSON.stringify(stateless)) {
    throw new Error("Incremental parseHybridSegments output diverged from stateless parseHybridSegments");
  }
  if (scanState.committedOffset <= 0) {
    throw new Error("Expected parseHybridSegments scanState.committedOffset to advance past closed segments");
  }

  // Verify theme change triggers re-render on OpenUI roots
  document.documentElement.setAttribute("data-theme", "light");
  const seg1BeforeTheme = root1.renders.length;
  context.renderHybridContentIntoContainer(container, curText, { isStreaming: true });
  if (root1.renders.length !== seg1BeforeTheme + 1) {
    throw new Error("Expected theme change to re-render OpenUI slot 1");
  }

  return {
    mdCallsOnCompleted: mdCalls.length,
    openuiRendersOnCompleted: root1.renders.length - seg1RendersBefore - 1,
    toolProviderStable: true,
    committedOffset: scanState.committedOffset,
  };
}

// ---------------------------------------------------------------------------
// 3. Scroll Reflow Verification (Zero Read-After-Write Layout Flushes)
// ---------------------------------------------------------------------------
function testScrollReflow() {
  let domWriteOccurred = false;
  const readsAfterWrite = [];
  const { context, document, MockNode } = buildRuntime({
    onDomWrite: () => { domWriteOccurred = true; },
  });

  let _scrollHeight = 1200;
  let _scrollTop = 750;
  let _clientHeight = 400; // distFromBottom = 50 (< 220)
  let scrollTopWrites = [];

  const mockMessagesList = {
    get scrollHeight() {
      if (domWriteOccurred) readsAfterWrite.push("scrollHeight");
      return _scrollHeight;
    },
    get scrollTop() {
      if (domWriteOccurred) readsAfterWrite.push("scrollTop");
      return _scrollTop;
    },
    set scrollTop(v) {
      scrollTopWrites.push(v);
      _scrollTop = Math.min(v, _scrollHeight - _clientHeight);
    },
    get clientHeight() {
      if (domWriteOccurred) readsAfterWrite.push("clientHeight");
      return _clientHeight;
    },
  };
  context.messagesList = mockMessagesList;

  const botMsg = new MockNode("DIV");
  const msgBody = new MockNode("DIV");
  msgBody.className = "msg-body";
  botMsg.appendChild(msgBody);
  document._registerId("bot-1", botMsg);

  const jobInfo = {
    targetSessionId: "sess-1",
    botMsgId: "bot-1",
    lastPhase: "Streaming...",
    streamThink: "thinking step",
    streamText: "# Title\n\nParagraph 1\n\n",
  };

  // Frame 1: pinned near bottom (dist = 50 < 220) -> must auto-scroll with ZERO read-after-write
  domWriteOccurred = false;
  readsAfterWrite.length = 0;
  scrollTopWrites = [];
  context.renderStreamingJobPreview(jobInfo);
  if (readsAfterWrite.length !== 0) {
    throw new Error(`Forced layout reads after DOM writes: ${readsAfterWrite.join(", ")}`);
  }
  if (scrollTopWrites.length !== 1) {
    throw new Error(`Expected 1 scrollTop assignment when pinned, got ${scrollTopWrites.length}`);
  }

  // Frame 2: user scrolled up > 220 px (dist = 1200 - 200 - 400 = 600 >= 220) -> must NOT auto-scroll
  _scrollTop = 200;
  domWriteOccurred = false;
  readsAfterWrite.length = 0;
  scrollTopWrites = [];
  jobInfo.streamText += "More streamed text here.";
  context.renderStreamingJobPreview(jobInfo);
  if (readsAfterWrite.length !== 0) {
    throw new Error(`Forced layout reads after DOM writes (scrolled up): ${readsAfterWrite.join(", ")}`);
  }
  if (scrollTopWrites.length !== 0) {
    throw new Error(`Expected 0 scrollTop assignments when scrolled up > 220px, got ${scrollTopWrites.length}`);
  }

  return { readsAfterWrite: 0, autoScrollPinned: true, autoScrollPausedWhenScrolledUp: true };
}

// ---------------------------------------------------------------------------
// 4. Reset & Lifecycle Handling
// ---------------------------------------------------------------------------
function testResetLifecycle() {
  const { context, document } = buildRuntime();
  const container = document.createElement("div");
  container._isTempFragmentHost = false;

  context.renderHybridContentIntoContainer(container, "# Old\n\nOld body\n\n", { isStreaming: true });
  context.resetStreamingContainerState(container);
  container.innerHTML = "";
  context.renderHybridContentIntoContainer(container, "# Fresh\n\nNew body", { isStreaming: true });

  const parts = [];
  for (const child of container.children) {
    const html = child._rawHtml !== undefined ? child._rawHtml : child._innerHTML;
    if (html && html.trim()) parts.push(html);
  }
  const got = parts.join("\n");
  const expected = context.formatMarkdown("# Fresh\n\nNew body");
  if (got !== expected) {
    throw new Error(`Reset rebuild mismatch:\nGOT: ${got}\nEXP: ${expected}`);
  }

  // Non-prefix container reuse (e.g. polling fallback text replacement) auto-resets cleanly
  context.renderHybridContentIntoContainer(container, "## Replaced\n\nReplaced body", { isStreaming: true });
  const parts2 = [];
  for (const child of container.children) {
    const html = child._rawHtml !== undefined ? child._rawHtml : child._innerHTML;
    if (html && html.trim()) parts2.push(html);
  }
  if (parts2.join("\n") !== context.formatMarkdown("## Replaced\n\nReplaced body")) {
    throw new Error("Non-prefix container reuse did not auto-reset cleanly");
  }

  return { resetOk: true };
}

// ---------------------------------------------------------------------------
// 5. Before-and-After Streaming Benchmark (50, 100, 200, 500 frames x 32 bytes)
// ---------------------------------------------------------------------------
function runBenchmark() {
  const { context, document } = buildRuntime();
  const blockUnit = [
    "## Section Overview",
    "",
    "This paragraph explains **streaming** performance with `formatMarkdown` and [docs](https://example.com).",
    "",
    "| Metric | Usage | Health |",
    "| --- | --- | --- |",
    "| CPU | 65% | 92% |",
    "| Disk | 48% | 98% |",
    "",
    "- Bullet point one with [####..]",
    "- Bullet point two with `inline_code`",
    "",
    "```javascript",
    "function compute(x) {",
    "  return x * 2;",
    "}",
    "```",
    "",
  ].join("\n");

  let fullDoc = "";
  while (fullDoc.length < 500 * 32 + 256) {
    fullDoc += blockUnit;
  }

  const frameCounts = [50, 100, 200, 500];
  const results = {};

  // Warmup V8 JIT
  for (let w = 0; w < 5; w++) {
    context.formatMarkdown(fullDoc.slice(0, 1024));
  }

  const singleStart = performance.now();
  context.formatMarkdown(fullDoc.slice(0, 500 * 32));
  const singleParseMs = performance.now() - singleStart;

  for (const frames of frameCounts) {
    const t0 = performance.now();
    for (let f = 1; f <= frames; f++) {
      context.formatMarkdown(fullDoc.slice(0, f * 32));
    }
    const baselineMs = performance.now() - t0;

    const container = document.createElement("div");
    container._isTempFragmentHost = false;
    const t1 = performance.now();
    for (let f = 1; f <= frames; f++) {
      context.renderHybridContentIntoContainer(container, fullDoc.slice(0, f * 32), { isStreaming: true });
    }
    const incrementalMs = performance.now() - t1;

    results[frames] = {
      bytes: frames * 32,
      baselineMs: Number(baselineMs.toFixed(3)),
      incrementalMs: Number(incrementalMs.toFixed(3)),
      speedup: Number((baselineMs / Math.max(0.001, incrementalMs)).toFixed(2)),
    };
  }

  return { singleParseMs: Number(singleParseMs.toFixed(3)), frames: results };
}

const output = {
  parity: testParityAndSecurity(),
  hybrid: testHybridMemoization(),
  scroll: testScrollReflow(),
  reset: testResetLifecycle(),
  benchmark: runBenchmark(),
};
console.log(JSON.stringify(output, null, 2));
"""


class TestStreamingMarkdownMemoization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node_bin = shutil.which("node")
        if not node_bin:
            raise unittest.SkipTest("node runtime is not available")
        env = os.environ.copy()
        env["APP_JS"] = str(APP_JS)
        env["OPENUI_HOST_JS"] = str(OPENUI_HOST_JS)
        proc = subprocess.run(
            [node_bin, "-"],
            input=NODE_HARNESS,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Node streaming harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        cls.results = json.loads(proc.stdout)

    def test_exact_html_parity_and_xss_sanitization(self):
        self.assertTrue(self.results["parity"]["parityOk"])
        self.assertGreater(self.results["parity"]["htmlLen"], 200)

    def test_hybrid_slot_and_openui_memoization(self):
        hybrid = self.results["hybrid"]
        self.assertEqual(hybrid["mdCallsOnCompleted"], 0)
        self.assertEqual(hybrid["openuiRendersOnCompleted"], 0)
        self.assertTrue(hybrid["toolProviderStable"])
        self.assertGreater(hybrid["committedOffset"], 0)

    def test_zero_forced_scroll_reflow_reads(self):
        scroll = self.results["scroll"]
        self.assertEqual(scroll["readsAfterWrite"], 0)
        self.assertTrue(scroll["autoScrollPinned"])
        self.assertTrue(scroll["autoScrollPausedWhenScrolledUp"])

    def test_reset_and_container_reuse_lifecycle(self):
        self.assertTrue(self.results["reset"]["resetOk"])

    def test_500_frame_streaming_performance_under_25ms(self):
        bench = self.results["benchmark"]
        f50 = bench["frames"]["50"]
        f500 = bench["frames"]["500"]
        max_incremental_ms = 100.0 if os.environ.get("CI") else 25.0
        self.assertLess(
            f500["incrementalMs"],
            max_incremental_ms,
            f"500-frame incremental parse took {f500['incrementalMs']} ms (limit {max_incremental_ms} ms)",
        )
        self.assertGreater(
            f500["speedup"], 5.0, f"Expected >5x speedup over baseline, got {f500}"
        )
        # Confirm scaling from 50 -> 500 frames is roughly linear (well under quadratic 60x+)
        if f50["incrementalMs"] > 0.05:
            scale_ratio = f500["incrementalMs"] / f50["incrementalMs"]
            self.assertLess(
                scale_ratio,
                25.0,
                f"Expected near-linear scaling 50->500, got {scale_ratio:.2f}x",
            )


if __name__ == "__main__":
    unittest.main()
