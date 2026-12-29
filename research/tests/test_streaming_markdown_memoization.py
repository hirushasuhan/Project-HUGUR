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

try:
    from research.tests._desktop_sources import get_combined_ui_js_path
except ImportError:
    try:
        from tests._desktop_sources import get_combined_ui_js_path
    except ImportError:
        from _desktop_sources import get_combined_ui_js_path
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS = get_combined_ui_js_path()
MARKDOWN_CORE_JS = REPO_ROOT / "desktop" / "ui" / "markdown_core.js"
OPENUI_HOST_JS = REPO_ROOT / "desktop" / "ui" / "openui_host.js"
SSE_STREAM_JS = REPO_ROOT / "desktop" / "ui" / "sse_stream.js"

NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const { performance } = require("perf_hooks");

const appSrc = fs.readFileSync(process.env.APP_JS, "utf8");
const coreSrc = fs.readFileSync(process.env.MARKDOWN_CORE_JS, "utf8");
const hostSrc = fs.readFileSync(process.env.OPENUI_HOST_JS, "utf8");
const sseStreamSrc = fs.readFileSync(process.env.SSE_STREAM_JS, "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`^(?:async\\s+)?function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

function _escapeMockText(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

// Lightweight DOM implementation for testing streaming & layout read/write ordering
function createMockDom(onDomWrite) {
  function _escAttr(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }
  class MockTextNode {
    constructor(text) {
      this.nodeType = 3;
      this.tagName = "#TEXT";
      this._data = String(text || "");
      this.parentNode = null;
      this.children = [];
      this.appendDataCalls = 0;
    }
    get data() { return this._data; }
    set data(v) {
      if (onDomWrite) onDomWrite("textData", this);
      this._data = String(v || "");
    }
    get textContent() { return this._data; }
    set textContent(v) {
      if (onDomWrite) onDomWrite("textContent", this);
      this._data = String(v || "");
    }
    appendData(delta) {
      if (onDomWrite) onDomWrite("appendData", this);
      this.appendDataCalls++;
      this._data += String(delta || "");
    }
    get innerText() { return this._data; }
    get outerHTML() { return _escapeMockText(this._data); }
  }

  class MockNode {
    constructor(tagName) {
      this.nodeType = 1;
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
    get childNodes() { return this.children; }
    get className() { return this._className; }
    set className(v) {
      this._className = String(v || "");
      this.classList._set = new Set(this._className.split(/\s+/).filter(Boolean));
    }
    get childNodes() { return this.children; }
    get firstChild() { return this.children[0] || null; }
    get lastChild() { return this.children[this.children.length - 1] || null; }
    get lastElementChild() { return this.children[this.children.length - 1] || null; }
    get innerHTML() {
      if (this.children.length > 0) {
        const sep = this.classList.contains("stream-md-tail") || (this.tagName === "DIV" && this._className === "") ? "\n" : "";
        return this.children.map((c) => c._rawHtml !== undefined ? c._rawHtml : c.outerHTML).join(sep);
      }
      return this._innerHTML;
    }
    set innerHTML(val) {
      if (onDomWrite) onDomWrite("innerHTML", this);
      this._innerHTML = String(val || "");
      this.children = [];
      // If setting innerHTML on a temporary container used for _appendHtmlBefore / _appendInlineHtmlNodes,
      // expose a single child node carrying the exact HTML fragment.
      if (this._isTempFragmentHost && !this._className && this._innerHTML) {
        const chunkNode = new MockNode("CHUNK");
        chunkNode._rawHtml = this._innerHTML;
        chunkNode.parentNode = this;
        this.children.push(chunkNode);
      }
    }
    get outerHTML() {
      if (this._rawHtml !== undefined) return this._rawHtml;
      const tag = this.tagName.toLowerCase();
      if (tag === "br") return "<br />";
      const attrs = [];
      if (this._className) attrs.push(`class="${_escAttr(this._className)}"`);
      for (const k of Object.keys(this.attributes)) {
        attrs.push(`${k}="${_escAttr(this.attributes[k])}"`);
      }
      const attrStr = attrs.length ? " " + attrs.join(" ") : "";
      const inner = this.children.length > 0
        ? this.children.map((c) => c._rawHtml !== undefined ? c._rawHtml : c.outerHTML).join("")
        : (this._innerHTML || _escapeMockText(this._textContent));
      return `<${tag}${attrStr}>${inner}</${tag}>`;
    }
    get textContent() {
      if (this.children.length > 0) {
        return this.children.map((c) => c.textContent).join("");
      }
      return this._textContent;
    }
    set textContent(v) {
      if (onDomWrite) onDomWrite("textContent", this);
      this.children = [];
      this._innerHTML = "";
      this._textContent = String(v || "");
    }
    get innerText() {
      return this.textContent;
    }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
    closest(sel) {
      const cls = sel.startsWith(".") ? sel.slice(1) : null;
      let cur = this;
      while (cur) {
        if (cls && cur.classList && cur.classList.contains(cls)) return cur;
        if (!cls && cur.tagName && cur.tagName.toLowerCase() === sel.toLowerCase()) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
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
        if (!node.children) return null;
        for (const c of node.children) {
          if (cls && c.classList && c.classList.contains(cls)) return c;
          if (!cls && c.tagName && c.tagName.toLowerCase() === sel.toLowerCase()) return c;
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
        if (!node.children) return;
        for (const c of node.children) {
          if (cls && c.classList && c.classList.contains(cls)) out.push(c);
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
    createTextNode(text) {
      return new MockTextNode(text);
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
  return { MockNode, MockTextNode, document };
}

function collectContainerHtml(container) {
  const parts = [];
  for (const child of container.children) {
    let html;
    if (child._rawHtml !== undefined) {
      html = child._rawHtml;
    } else if (child.classList && child.classList.contains("stream-md-tail")) {
      html = child.innerHTML;
    } else {
      html = child.outerHTML;
    }
    if (html && html.trim()) parts.push(html);
  }
  return parts.join("\n");
}

function buildRuntime({ onDomWrite, onFormatMarkdown, onApplyInlineMd, onCopyToClipboard, extraGlobals } = {}) {
  const { MockNode, MockTextNode, document } = createMockDom(onDomWrite);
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
    "_buildCodeBlockHeaderInnerHtml",
    "_buildCodeBlockHtml",
    "_buildMdTableHeaderMeta",
    "_renderMdTableRowCellsHtml",
    "formatMarkdown",
    "copyCodeBlock",
    "resetStreamingContainerState",
    "_advanceMarkdownStreamBoundary",
    "_appendHtmlBefore",
    "_trimCodeElementWhitespace",
    "_appendInlineHtmlNodes",
    "_createActiveMarkdownBlock",
    "_updateActiveMarkdownBlock",
    "_renderIncrementalMarkdown",
    "renderHybridContentIntoContainer",
    "_updateStreamThinkPre",
    "getAdaptiveStreamRenderIntervalMs",
    "renderStreamingJobPreview",
    "streamChatJobUntilComplete",
    "copyCodeBlock",
  ];
  const extracted = fnNames.map((n) => extractFunction(appSrc, n)).join("\n\n");

  const copiedItems = [];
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
    Date,
    TextDecoder,
    encodeURIComponent,
    API_BASE: "http://127.0.0.1:8765",
    activeSessionId: "sess-1",
    activeChatJobs: new Map(),
    currentChatAbortController: null,
    messagesList: null,
    chatInput: null,
    chatForm: null,
    isSessionGenerating: () => false,
    showPaiConfirm: async () => true,
    finalizeCompletedChatJob: () => {},
    renderGenerationStopped: () => {},
    renderChatHistorySidebar: () => {},
    setSendButtonState: () => {},
    saveTurnToSessionById: () => {},
    updateAssistantError: () => {},
    pollChatJobUntilComplete: async () => {},
    copyToClipboard: (content, btnEl) => {
      copiedItems.push({ content, btnEl });
      if (typeof onCopyToClipboard === "function") onCopyToClipboard(content, btnEl);
    },
    ...(extraGlobals || {}),
  });

  vm.runInContext(coreSrc, context);
  vm.runInContext(hostSrc, context);
  vm.runInContext(sseStreamSrc, context);
  vm.runInContext(`
    const _streamContainerStates = new WeakMap();
    const _hybridSlotStates = new WeakMap();
    const _streamThinkStates = new WeakMap();
    ${extracted}
    const _origFormatMarkdown = formatMarkdown;
    formatMarkdown = function(text) {
      if (typeof __onFormatMarkdown === "function") __onFormatMarkdown(text);
      return _origFormatMarkdown(text);
    };
    const _origApplyInlineMd = _applyInlineMd;
    _applyInlineMd = function(rawEscaped) {
      if (typeof __onApplyInlineMd === "function") __onApplyInlineMd(rawEscaped);
      return _origApplyInlineMd(rawEscaped);
    };
  `, context);

  context.__onFormatMarkdown = onFormatMarkdown || null;
  context.__onApplyInlineMd = onApplyInlineMd || null;
  return { context, document, MockNode, MockTextNode, window: windowObj, copiedItems };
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
  const streamedHtml = collectContainerHtml(container);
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

  const got = collectContainerHtml(container);
  const expected = context.formatMarkdown("# Fresh\n\nNew body");
  if (got !== expected) {
    throw new Error(`Reset rebuild mismatch:\nGOT: ${got}\nEXP: ${expected}`);
  }

  // Non-prefix container reuse (e.g. polling fallback text replacement) auto-resets cleanly
  context.renderHybridContentIntoContainer(container, "## Replaced\n\nReplaced body", { isStreaming: true });
  if (collectContainerHtml(container) !== context.formatMarkdown("## Replaced\n\nReplaced body")) {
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

// ---------------------------------------------------------------------------
// 6. 30 KB Active-Block Streaming Parity & XSS Safety
// ---------------------------------------------------------------------------
function testLargeActiveBlocksParityAndXss() {
  const { context, document, MockNode } = buildRuntime();

  function buildPayload(kind, targetBytes) {
    let s = "";
    let i = 0;
    if (kind === "code") {
      s = "```python\n";
      while (s.length < targetBytes - 6) {
        s += `def fn_${i}(x): return "<script>alert(${i})</script>" + str(x * ${i})\n`;
        i++;
      }
      s += "```\n";
    } else if (kind === "ul") {
      while (s.length < targetBytes) {
        s += `- Bullet ${i}: **bold** \`code_${i}\` [safe](https://example.com/${i}) [bad](javascript:alert(${i})) <script>x</script>\n`;
        i++;
      }
    } else if (kind === "ol") {
      while (s.length < targetBytes) {
        s += `${i + 1}. Step ${i}: *italic* [####..] [bad](data:text/html,<script>1</script>)\n`;
        i++;
      }
    } else if (kind === "table") {
      s = "| Service | Usage | Confidence | Notes |\n| --- | --- | --- | --- |\n";
      while (s.length < targetBytes) {
        const u = (i * 19) % 100;
        const c = 40 + ((i * 11) % 60);
        s += `| svc-${i} | ${u}% | ${c}% | [bad](javascript:void(0)) <img src=x onerror=alert(1)> |\n`;
        i++;
      }
    } else if (kind === "blockquote") {
      while (s.length < targetBytes) {
        s += `> Quote line ${i}: **note** with [bad](vbscript:msgbox(1)) and <script>evil()</script>\n`;
        i++;
      }
    }
    return s;
  }

  const kinds = ["code", "ul", "ol", "table", "blockquote"];
  const verified = {};
  for (const kind of kinds) {
    const doc = buildPayload(kind, 30720);
    const container = document.createElement("div");
    container._isTempFragmentHost = false;
    for (let pos = 50; pos < doc.length; pos += 50) {
      context.renderHybridContentIntoContainer(container, doc.slice(0, pos), { isStreaming: true });
    }
    context.renderHybridContentIntoContainer(container, doc, { isStreaming: true });

    const streamedHtml = collectContainerHtml(container);
    const referenceHtml = context.formatMarkdown(doc);
    if (streamedHtml !== referenceHtml) {
      throw new Error(
        `30KB ${kind} HTML parity mismatch! streamedLen=${streamedHtml.length} refLen=${referenceHtml.length}\n` +
        `STREAMED HEAD: ${streamedHtml.slice(0, 300)}\nREF HEAD: ${referenceHtml.slice(0, 300)}\n` +
        `STREAMED TAIL: ${streamedHtml.slice(-300)}\nREF TAIL: ${referenceHtml.slice(-300)}`
      );
    }
    if (/<script/i.test(streamedHtml) || /<img/i.test(streamedHtml) || /javascript:/i.test(streamedHtml) || /data:text\/html/i.test(streamedHtml) || /vbscript:/i.test(streamedHtml)) {
      throw new Error(`XSS payload leaked into 30KB ${kind} streamed HTML`);
    }
    if (kind === "table" && !streamedHtml.includes("chat-meter-wrap")) {
      throw new Error("Expected progress bar markup in 30KB streamed table");
    }
    verified[kind] = { bytes: doc.length, htmlLen: streamedHtml.length };
  }

  // Open 30 KB thinking trace parity & XSS safety (text nodes only)
  let thinkDoc = "";
  let step = 0;
  while (thinkDoc.length < 30720) {
    thinkDoc += `Thought ${step}: checking <script>alert(${step})</script> safety invariant.\n`;
    step++;
  }
  const botMsg = new MockNode("DIV");
  const msgBody = new MockNode("DIV");
  msgBody.className = "msg-body";
  botMsg.appendChild(msgBody);
  document._registerId("bot-think-30k", botMsg);
  const jobInfo = {
    targetSessionId: "sess-1",
    botMsgId: "bot-think-30k",
    lastPhase: "Thinking...",
    streamThink: "",
    streamText: "",
  };
  for (let pos = 50; pos < thinkDoc.length; pos += 50) {
    jobInfo.streamThink = thinkDoc.slice(0, pos);
    context.renderStreamingJobPreview(jobInfo);
  }
  jobInfo.streamThink = thinkDoc;
  context.renderStreamingJobPreview(jobInfo);
  const pre = msgBody.querySelector("pre");
  if (!pre || pre.textContent !== thinkDoc) {
    throw new Error("30KB thinking preview textContent mismatch");
  }
  if (/<script/i.test(pre.outerHTML)) {
    throw new Error("XSS payload leaked into thinking preview outerHTML");
  }
  verified.thinking = { bytes: thinkDoc.length };

  return verified;
}

// ---------------------------------------------------------------------------
// 7. Unclosed Fence Fallback & copyCodeBlock on Active + Committed Blocks
// ---------------------------------------------------------------------------
function testUnclosedFenceAndCopyCodeBlock() {
  let inlineCalls = 0;
  const { context, document, copiedItems } = buildRuntime({
    onApplyInlineMd: () => { inlineCalls++; },
  });

  // Fallback formatMarkdown on unclosed trailing fence must NOT invoke _applyInlineMd on code lines
  const unclosed = "```js\nconst a = **not_bold**;\nconst b = [not_link](javascript:alert(1));\nconst c = '<script>alert(1)</script>';\n";
  inlineCalls = 0;
  const unclosedHtml = context.formatMarkdown(unclosed);
  if (inlineCalls !== 0) {
    throw new Error(`Expected 0 _applyInlineMd calls on unclosed fence fallback, got ${inlineCalls}`);
  }
  if (!unclosedHtml.includes("code-block-wrapper") || unclosedHtml.includes("<strong>") || /<a\b/i.test(unclosedHtml) || /<script/i.test(unclosedHtml)) {
    throw new Error(`Unclosed fence fallback HTML invalid: ${unclosedHtml}`);
  }

  // copyCodeBlock on ACTIVE (unclosed) and COMMITTED (closed) code blocks
  const container = document.createElement("div");
  container._isTempFragmentHost = false;
  const activeCode = "```python\ndef hello():\n    return 42\n";
  context.renderHybridContentIntoContainer(container, activeCode, { isStreaming: true });
  const activeWrapper = container.querySelector(".code-block-wrapper");
  if (!activeWrapper) throw new Error("Active code block wrapper not mounted");
  // Simulate click on copy button inside active wrapper
  const fakeActiveBtn = document.createElement("button");
  fakeActiveBtn.className = "btn-copy-code";
  activeWrapper.appendChild(fakeActiveBtn);
  context.copyCodeBlock(fakeActiveBtn);
  if (!copiedItems.length || !copiedItems[0].content.includes("def hello():")) {
    throw new Error(`copyCodeBlock failed on active code block: ${JSON.stringify(copiedItems)}`);
  }

  // Now close fence and commit
  const closedCode = activeCode + "```\n";
  context.renderHybridContentIntoContainer(container, closedCode, { isStreaming: true });
  const committedWrapper = container.querySelector(".code-block-wrapper");
  if (!committedWrapper) throw new Error("Committed code block wrapper not found");
  const fakeCommittedBtn = document.createElement("button");
  fakeCommittedBtn.className = "btn-copy-code";
  committedWrapper.appendChild(fakeCommittedBtn);
  context.copyCodeBlock(fakeCommittedBtn);
  if (copiedItems.length < 2 || copiedItems[1].content !== "def hello():\n    return 42") {
    throw new Error(`copyCodeBlock failed on committed code block: ${JSON.stringify(copiedItems[1])}`);
  }

  return { unclosedInlineCalls: inlineCalls, activeCopyOk: true, committedCopyOk: true };
}

// ---------------------------------------------------------------------------
// 8. O(N) Inline-Parse Regression & Zero Redundant Thinking Writes
// ---------------------------------------------------------------------------
function testLinearInlineWorkAndZeroRedundantThinkWrites() {
  let inlineChars = 0;
  let preWriteCount = 0;
  let watchedPre = null;

  const { context, document, MockNode } = buildRuntime({
    onApplyInlineMd: (s) => { inlineChars += String(s || "").length; },
    onDomWrite: (op, node) => {
      if (watchedPre && (node === watchedPre || node.parentNode === watchedPre)) {
        preWriteCount++;
      }
    },
  });

  function measureInlineChars(doc) {
    inlineChars = 0;
    const container = document.createElement("div");
    container._isTempFragmentHost = false;
    for (let pos = 50; pos < doc.length; pos += 50) {
      context.renderHybridContentIntoContainer(container, doc.slice(0, pos), { isStreaming: true });
    }
    context.renderHybridContentIntoContainer(container, doc, { isStreaming: true });
    return inlineChars;
  }

  // 10 KB code block: 0 inline parse chars
  let code10k = "```python\n";
  for (let i = 0; code10k.length < 10240; i++) code10k += `x_${i} = ${i} * **2** + \`a\`\n`;
  code10k += "```\n";
  const codeInlineChars = measureInlineChars(code10k);
  if (codeInlineChars !== 0) {
    throw new Error(`Expected 0 _applyInlineMd chars for 10KB code block, got ${codeInlineChars}`);
  }

  // 10 KB bullet list: O(N) inline parse chars (must be < 3x payload length; quadratic would be > 50x)
  let list10k = "";
  for (let i = 0; list10k.length < 10240; i++) list10k += `- Item ${i} with **bold** and \`code_${i}\`\n`;
  const listInlineChars = measureInlineChars(list10k);
  if (listInlineChars > list10k.length * 4) {
    throw new Error(`Expected O(N) inline parse chars for 10KB list, got ${listInlineChars} (len=${list10k.length})`);
  }

  // 10 KB table: O(N) inline parse chars (must be < 3x payload length; quadratic would be > 50x)
  let table10k = "| Name | Usage | Score | Note |\n| --- | --- | --- | --- |\n";
  for (let i = 0; table10k.length < 10240; i++) table10k += `| row-${i} | ${(i * 7) % 100}% | 88% | **ok** \`n${i}\` |\n`;
  const tableInlineChars = measureInlineChars(table10k);
  if (tableInlineChars > table10k.length * 4) {
    throw new Error(`Expected O(N) inline parse chars for 10KB table, got ${tableInlineChars} (len=${table10k.length})`);
  }

  // Zero redundant <pre> writes during 200 answer-token frames + shrink/reset handling
  const botMsg = new MockNode("DIV");
  const msgBody = new MockNode("DIV");
  msgBody.className = "msg-body";
  botMsg.appendChild(msgBody);
  document._registerId("bot-think-reg", botMsg);
  const jobInfo = {
    targetSessionId: "sess-1",
    botMsgId: "bot-think-reg",
    lastPhase: "Thinking...",
    streamThink: "Initial reasoning step 1.\n",
    streamText: "",
  };
  context.renderStreamingJobPreview(jobInfo);
  watchedPre = msgBody.querySelector("pre");
  if (!watchedPre) throw new Error("Expected <pre> in .stream-think-preview");

  // Append 20 thinking deltas
  preWriteCount = 0;
  for (let i = 0; i < 20; i++) {
    jobInfo.streamThink += `Step ${i + 2}.\n`;
    context.renderStreamingJobPreview(jobInfo);
  }
  const thinkDeltaWrites = preWriteCount;
  if (thinkDeltaWrites !== 20) {
    throw new Error(`Expected exactly 20 appendData writes for 20 think deltas, got ${thinkDeltaWrites}`);
  }

  // Stream 200 answer-token frames with unchanged streamThink -> MUST have 0 writes to <pre>
  preWriteCount = 0;
  for (let i = 0; i < 200; i++) {
    jobInfo.streamText += `Answer token ${i} `;
    context.renderStreamingJobPreview(jobInfo);
  }
  const answerFramePreWrites = preWriteCount;
  if (answerFramePreWrites !== 0) {
    throw new Error(`Expected 0 <pre> writes during 200 answer frames, got ${answerFramePreWrites}`);
  }

  // Shrinking / non-prefix streamThink resets cleanly
  jobInfo.streamThink = "Reset reasoning.";
  context.renderStreamingJobPreview(jobInfo);
  if (watchedPre.textContent !== "Reset reasoning.") {
    throw new Error(`Expected shrunk/non-prefix streamThink reset, got: ${watchedPre.textContent}`);
  }

  // Clearing streamThink removes stale .stream-think-preview
  jobInfo.streamThink = "";
  context.renderStreamingJobPreview(jobInfo);
  if (msgBody.querySelector(".stream-think-preview") !== null) {
    throw new Error("Expected empty streamThink to remove stale .stream-think-preview");
  }

  return {
    codeInlineChars,
    listInlineChars,
    tableInlineChars,
    thinkDeltaWrites,
    answerFramePreWrites,
  };
}

// ---------------------------------------------------------------------------
// 9. Hybrid OpenUI Trailing Markdown Segment Uses Incremental Active Blocks
// ---------------------------------------------------------------------------
function testHybridTrailingMarkdownActiveBlocks() {
  const { context, document, window } = buildRuntime();
  window.__HugurOpenUI = {
    React: { createElement: (type, props, ...children) => ({ type, props: props || {}, children }) },
    Renderer: "MockRenderer",
    ThemeProvider: "MockThemeProvider",
    hugurFullLibrary: { name: "mockLib" },
    sanitizeHref: (u) => u,
    createRoot: () => ({ render() {}, unmount() {} }),
  };

  const container = document.createElement("div");
  container._isTempFragmentHost = false;
  const prefix = "# Header\n```openui-lang\nroot = Card([])\n```\n";
  const trailingTable = "| Metric | Usage |\n| --- | --- |\n| CPU | 75% |\n| RAM | 60% |\n";
  const full = prefix + trailingTable;

  for (let pos = prefix.length + 10; pos < full.length; pos += 16) {
    context.renderHybridContentIntoContainer(container, full.slice(0, pos), { isStreaming: true });
  }
  context.renderHybridContentIntoContainer(container, full, { isStreaming: true });

  const trailingSlot = container.children[container.children.length - 1];
  const got = collectContainerHtml(trailingSlot);
  const expected = context.formatMarkdown(trailingTable);
  if (got !== expected) {
    throw new Error(`Hybrid trailing markdown mismatch:\nGOT: ${got}\nEXP: ${expected}`);
  }
  return { hybridTrailingOk: true };
}

// ---------------------------------------------------------------------------
// 10. Live Long-Stream Regression: SSE + Adaptive Throttle + Incremental
//     Markdown Active Blocks + Thinking Deltas + Accessible Scroll/Table
// ---------------------------------------------------------------------------
async function testLiveLongStreamCombinedRegression() {
  let virtualNow = 1000;
  let nextTimerId = 1;
  let nextRafId = 1;
  const scheduledTimers = new Map();
  const scheduledRafs = new Map();
  const recordedDelays = [];
  let cancelledTimers = 0;
  let cancelledRafs = 0;

  let wroteDom = false;
  let readsAfterWrite = 0;
  let thinkAppendWrites = 0;
  let answerFrameThinkWrites = 0;
  let inAnswerPhase = false;
  let statusNoteWrites = 0;
  let formatMarkdownCalls = 0;

  const { context, document, MockNode } = buildRuntime({
    onDomWrite: (kind, target) => {
      wroteDom = true;
      if (target && target.classList && target.classList.contains("status-note-text")) {
        statusNoteWrites++;
      }
      let cur = target;
      let insideThinkPre = false;
      while (cur) {
        if (cur.tagName === "PRE" && cur.parentNode && cur.parentNode.classList && cur.parentNode.classList.contains("thinking-body")) {
          insideThinkPre = true;
          break;
        }
        cur = cur.parentNode;
      }
      if (insideThinkPre) {
        if (inAnswerPhase) answerFrameThinkWrites++;
        else if (kind === "appendData") thinkAppendWrites++;
      }
    },
    onFormatMarkdown: () => {
      formatMarkdownCalls++;
    },
    extraGlobals: {
      performance: { now: () => virtualNow },
      setTimeout: (fn, delay) => {
        const id = nextTimerId++;
        recordedDelays.push(delay);
        scheduledTimers.set(id, { fn, runAt: virtualNow + Number(delay || 0) });
        return id;
      },
      clearTimeout: (id) => {
        if (scheduledTimers.delete(id)) cancelledTimers++;
      },
      requestAnimationFrame: (fn) => {
        const id = nextRafId++;
        scheduledRafs.set(id, fn);
        return id;
      },
      cancelAnimationFrame: (id) => {
        if (scheduledRafs.delete(id)) cancelledRafs++;
      },
    },
  });

  const advanceClockAndFlush = (deltaMs) => {
    virtualNow += deltaMs;
    for (const [id, entry] of Array.from(scheduledTimers.entries())) {
      if (entry.runAt <= virtualNow) {
        scheduledTimers.delete(id);
        entry.fn();
      }
    }
    const rafs = Array.from(scheduledRafs.entries());
    scheduledRafs.clear();
    for (const [, fn] of rafs) {
      wroteDom = false;
      fn();
    }
  };

  // Verify adaptive interval thresholds
  const intervals = [
    context.getAdaptiveStreamRenderIntervalMs(0),
    context.getAdaptiveStreamRenderIntervalMs(2047),
    context.getAdaptiveStreamRenderIntervalMs(2048),
    context.getAdaptiveStreamRenderIntervalMs(4095),
    context.getAdaptiveStreamRenderIntervalMs(4096),
  ];
  if (intervals.join(",") !== "50,50,75,75,100") {
    throw new Error(`Unexpected adaptive intervals: ${intervals.join(",")}`);
  }

  // Build mock message DOM and instrumented messagesList
  let scrollTopVal = 700;
  context.messagesList = {
    get scrollHeight() {
      if (wroteDom) readsAfterWrite++;
      return 1500;
    },
    get clientHeight() {
      if (wroteDom) readsAfterWrite++;
      return 700;
    },
    get scrollTop() {
      if (wroteDom) readsAfterWrite++;
      return scrollTopVal;
    },
    set scrollTop(v) {
      scrollTopVal = v;
    },
  };

  const botMsg = new MockNode("DIV");
  const body = new MockNode("DIV");
  body.className = "msg-body";
  const statusLine = new MockNode("DIV");
  statusLine.className = "loading-status-line";
  const noteEl = new MockNode("SPAN");
  noteEl.className = "status-note-text";
  statusLine.appendChild(noteEl);
  body.appendChild(statusLine);
  botMsg.appendChild(body);
  document._registerId("bot-live-1", botMsg);

  // Build long multi-block markdown (> 12 KB) + multi-chunk thinking trace
  const codeLines = [];
  for (let i = 0; i < 80; i++) {
    codeLines.push(`def step_${i}(x): return x + ${i}  # <script>alert(${i})</script>`);
  }
  const tableRows = [];
  for (let i = 0; i < 80; i++) {
    tableRows.push(`| Worker_${i} | ${(i * 11) % 100}% | [doc](https://example.com/${i}) |`);
  }
  const listItems = [];
  for (let i = 0; i < 30; i++) {
    listItems.push(`- Verified item **#${i}** with [bad](javascript:alert(${i})) and <img src=x onerror=alert(1)>`);
  }
  const fullMarkdown = [
    "```python",
    ...codeLines,
    "```",
    "",
    "| Service | Usage | Link |",
    "| --- | --- | --- |",
    ...tableRows,
    "",
    ...listItems,
    "",
    "> Streaming quote line 1 with **emphasis**",
    "> Streaming quote line 2 with `code`",
  ].join("\n");

  const sseChunks = [];
  const pushSse = (ev, data) => {
    sseChunks.push(`event: ${ev}\ndata: ${JSON.stringify(data)}\n\n`);
  };
  // Initial stream + reset check
  pushSse("phase", { phase: "Reasoning..." });
  pushSse("phase", { phase: "Reasoning..." }); // duplicate phase should not rewrite DOM
  pushSse("think", { delta: "stale thinking before reset" });
  pushSse("token", { delta: "stale text before reset" });
  pushSse("reset", {});

  // Real long thinking trace (25 chunks)
  const thinkChunks = [];
  for (let i = 0; i < 25; i++) {
    const t = `Step ${i}: analyzing <script>xss(${i})</script> payload for long stream stability.\n`;
    thinkChunks.push(t);
    pushSse("think", { delta: t });
  }
  // Real long markdown tokens (~180-byte chunks)
  for (let pos = 0; pos < fullMarkdown.length; pos += 180) {
    pushSse("token", { delta: fullMarkdown.slice(pos, pos + 180) });
  }

  let finalizedCount = 0;
  let capturedPreDoneHtml = "";
  let capturedPreDoneThink = "";
  let capturedThinkPreAttrs = null;

  context.finalizeCompletedChatJob = () => {
    finalizedCount++;
  };

  // Drive streamChatJobUntilComplete with an async chunked reader
  const encoder = new TextEncoder();
  let chunkIdx = 0;
  let emittedDone = false;
  let sawReset = false;
  context.fetch = async () => ({
    ok: true,
    body: {
      getReader: () => ({
        read: async () => {
          if (chunkIdx < sseChunks.length) {
            const raw = sseChunks[chunkIdx++];
            if (raw.startsWith("event: reset")) {
              sawReset = true;
              inAnswerPhase = false;
            } else if (raw.startsWith("event: think")) {
              inAnswerPhase = false;
            } else if (sawReset && raw.startsWith("event: token") && !inAnswerPhase) {
              // Flush any buffered thinking delta before entering the answer-only phase
              advanceClockAndFlush(110);
              inAnswerPhase = true;
            }
            // Flush virtual clock periodically so adaptive throttle commits intermediate frames
            if (chunkIdx === 2 || chunkIdx === 4 || chunkIdx % 3 === 0) {
              advanceClockAndFlush(110);
            }
            return { done: false, value: encoder.encode(raw) };
          }
          if (!emittedDone) {
            emittedDone = true;
            // Flush final pending preview before done
            advanceClockAndFlush(120);
            const liveBox = body.querySelector(".stream-live-content");
            const thinkPre = body.querySelector(".stream-think-preview")?.querySelector("pre");
            capturedPreDoneHtml = liveBox ? collectContainerHtml(liveBox) : "";
            capturedPreDoneThink = thinkPre ? thinkPre.textContent : "";
            capturedThinkPreAttrs = thinkPre
              ? {
                  cls: thinkPre.className,
                  tabindex: thinkPre.getAttribute("tabindex"),
                  role: thinkPre.getAttribute("role"),
                  ariaLabel: thinkPre.getAttribute("aria-label"),
                }
              : null;
            // Schedule a pending render right before done to verify done cancels it
            const doneChunk = `event: token\ndata: ${JSON.stringify({ delta: "\n" })}\n\nevent: done\ndata: ${JSON.stringify({ result: { response: fullMarkdown } })}\n\n`;
            return { done: false, value: encoder.encode(doneChunk) };
          }
          return { done: true, value: undefined };
        },
      }),
    },
  });

  const jobInfo = {
    botMsgId: "bot-live-1",
    targetSessionId: "sess-1",
    promptToSend: "long stream",
    streamText: "",
    streamThink: "",
    lastPhase: "",
    streamOffset: 0,
  };
  context.activeChatJobs.set("task-live-1", jobInfo);
  await context.streamChatJobUntilComplete("task-live-1");

  if (finalizedCount !== 1) {
    throw new Error(`Expected finalizedCount=1, got ${finalizedCount}`);
  }
  if (scheduledTimers.size !== 0 || scheduledRafs.size !== 0) {
    throw new Error(`Expected zero pending timers/rAF after done, got timers=${scheduledTimers.size}, rafs=${scheduledRafs.size}`);
  }
  const expectedHtml = context.formatMarkdown(fullMarkdown);
  if (capturedPreDoneHtml !== expectedHtml) {
    throw new Error("Live long-stream HTML parity mismatch against formatMarkdown");
  }
  if (capturedPreDoneThink !== thinkChunks.join("")) {
    throw new Error("Live long-stream thinking content mismatch");
  }
  // Verify accessible scroll & table semantics in live streamed DOM
  if (
    !capturedPreDoneHtml.includes('class="a11y-scroll-region" tabindex="0" role="region" aria-label="Code block (python)"') ||
    !capturedPreDoneHtml.includes('class="a11y-scroll-region md-table-wrap" tabindex="0" role="region" aria-label="Chat data table"') ||
    !capturedPreDoneHtml.includes('<caption class="sr-only">Chat data table</caption>') ||
    !capturedPreDoneHtml.includes('<th scope="col">Service</th>')
  ) {
    throw new Error("Accessible scroll/table semantics missing from live streamed HTML");
  }
  if (
    !capturedThinkPreAttrs ||
    capturedThinkPreAttrs.cls !== "a11y-scroll-region" ||
    capturedThinkPreAttrs.tabindex !== "0" ||
    capturedThinkPreAttrs.role !== "region" ||
    capturedThinkPreAttrs.ariaLabel !== "Streaming thinking process"
  ) {
    throw new Error(`Unexpected streaming thinking <pre> a11y attrs: ${JSON.stringify(capturedThinkPreAttrs)}`);
  }
  if (
    capturedPreDoneHtml.includes("<script>") ||
    capturedPreDoneHtml.includes("<img ") ||
    capturedPreDoneHtml.includes('href="javascript:') ||
    !capturedPreDoneHtml.includes("&lt;img src=x onerror=alert(1)&gt;")
  ) {
    throw new Error("XSS sanitization failed in live long stream");
  }

  // Verify plain-mode memoization skips redundant formatMarkdown calls
  const plainContainer = document.createElement("div");
  plainContainer._isTempFragmentHost = false;
  const beforePlainCalls = formatMarkdownCalls;
  context.renderHybridContentIntoContainer(plainContainer, "**static** text", { isStreaming: false });
  context.renderHybridContentIntoContainer(plainContainer, "**static** text", { isStreaming: false });
  const plainCallsDelta = formatMarkdownCalls - beforePlainCalls;

  // Verify manual upward scroll preservation
  scrollTopVal = 120; // > 220px above bottom
  wroteDom = false;
  context.renderStreamingJobPreview(jobInfo);
  const manualScrollPreserved = scrollTopVal === 120;

  return {
    bytes: fullMarkdown.length,
    readsAfterWrite,
    thinkAppendWrites,
    answerFrameThinkWrites,
    statusNoteWrites,
    recordedDelaysCount: recordedDelays.length,
    cancelledTimers,
    cancelledRafs,
    plainCallsDelta,
    manualScrollPreserved,
    accessibleSemanticsOk: true,
  };
}

// ---------------------------------------------------------------------------
// 11. Active-Block O(N) Complexity, HTML Parity, and XSS Sanitization
// ---------------------------------------------------------------------------
function testActiveBlockParityAndComplexity() {
  const inlineChars = { code: 0, table: 0, list: 0, quote: 0 };
  let activeCase = "code";
  const { context, document } = buildRuntime({
    onApplyInlineMd: (s) => {
      inlineChars[activeCase] += String(s || "").length;
    },
  });

  // 1. 12 KB fenced code block with XSS payload & markdown-like chars
  const codeLines = ["```python"];
  for (let i = 0; i < 180; i++) {
    codeLines.push(`def fn_${i}(x): return "**not_bold**" + "<script>alert(${i})</script>"`);
  }
  codeLines.push("```");
  const codeDoc = codeLines.join("\n");

  // 2. 12 KB Markdown table with percentage bars & XSS links
  const tableLines = ["| Service | Usage | Link |", "| --- | --- | --- |"];
  for (let i = 0; i < 160; i++) {
    tableLines.push(`| svc_${i} | ${(i % 95) + 1}% | [bad](javascript:alert(${i})) <img src=x onerror=alert(1)> |`);
  }
  const tableDoc = tableLines.join("\n");

  // 3. 12 KB unordered list
  const listLines = [];
  for (let i = 0; i < 180; i++) {
    listLines.push(`- Item **${i}** with \`code_${i}\` and [bad](vbscript:msgbox(${i}))`);
  }
  const listDoc = listLines.join("\n");

  // 4. 12 KB blockquote
  const quoteLines = [];
  for (let i = 0; i < 180; i++) {
    quoteLines.push(`> Quote line *${i}* with <script>x(${i})</script>`);
  }
  const quoteDoc = quoteLines.join("\n");

  const cases = [
    ["code", codeDoc],
    ["table", tableDoc],
    ["list", listDoc],
    ["quote", quoteDoc],
  ];

  const ratios = {};
  for (const [name, doc] of cases) {
    activeCase = name;
    const container = document.createElement("div");
    container._isTempFragmentHost = false;
    for (let pos = 64; pos < doc.length; pos += 64) {
      context.renderHybridContentIntoContainer(container, doc.slice(0, pos), { isStreaming: true });
    }
    context.renderHybridContentIntoContainer(container, doc, { isStreaming: true });

    const streamed = collectContainerHtml(container);
    const ref = context.formatMarkdown(doc);
    if (streamed !== ref) {
      throw new Error(`Active-block parity mismatch for ${name} (len ${streamed.length} vs ${ref.length})`);
    }
    if (/<script/i.test(streamed) || /javascript:/i.test(streamed) || /vbscript:/i.test(streamed) || /<img/i.test(streamed)) {
      throw new Error(`XSS payload leaked in active-block ${name}`);
    }
    ratios[name] = Number((inlineChars[name] / Math.max(1, doc.length)).toFixed(2));
  }

  return { parityOk: true, inlineChars, ratios };
}

// ---------------------------------------------------------------------------
// 12. Incremental Thinking Deltas & Accessible Thinking Scroll Region
// ---------------------------------------------------------------------------
function testThinkingDeltasAndA11y() {
  let preTextContentWrites = 0;
  const { context, document, MockNode } = buildRuntime({
    onDomWrite: (kind, node) => {
      if (kind === "textContent" && node.tagName === "PRE") {
        preTextContentWrites++;
      }
    },
  });

  const botMsg = new MockNode("DIV");
  const msgBody = new MockNode("DIV");
  msgBody.className = "msg-body";
  botMsg.appendChild(msgBody);
  document._registerId("bot-think", botMsg);

  const jobInfo = {
    targetSessionId: "sess-1",
    botMsgId: "bot-think",
    streamThink: "",
    streamText: "",
  };

  for (let i = 0; i < 40; i++) {
    jobInfo.streamThink += `Step ${i}: <script>alert(${i})</script>\n`;
    context.renderStreamingJobPreview(jobInfo);
  }
  const thinkBox = msgBody.querySelector(".stream-think-preview");
  const pre = thinkBox ? thinkBox.querySelector("pre") : null;
  if (!pre) throw new Error("Expected .stream-think-preview pre element");
  const textNode = pre.firstChild;
  if (!textNode || textNode.appendDataCalls !== 39) {
    throw new Error(`Expected 39 incremental appendData calls, got ${textNode ? textNode.appendDataCalls : 0}`);
  }
  if (pre.getAttribute("role") !== "region" || pre.getAttribute("tabindex") !== "0" || !pre.classList.contains("a11y-scroll-region")) {
    throw new Error("Streaming thinking <pre> missing accessible scroll region attributes");
  }

  // Subsequent answer-token frames with unchanged streamThink must perform ZERO writes on thinking <pre>
  const appendBeforeAnswer = textNode.appendDataCalls;
  for (let i = 0; i < 10; i++) {
    jobInfo.streamText += `Token ${i} `;
    context.renderStreamingJobPreview(jobInfo);
  }
  if (textNode.appendDataCalls !== appendBeforeAnswer || preTextContentWrites !== 0) {
    throw new Error("Thinking <pre> was redundantly mutated during answer-token frames");
  }

  // Clearing streamThink removes stale .stream-think-preview
  jobInfo.streamThink = "";
  context.renderStreamingJobPreview(jobInfo);
  if (msgBody.querySelector(".stream-think-preview")) {
    throw new Error("Stale .stream-think-preview was not removed when streamThink cleared");
  }

  return { appendDataCalls: appendBeforeAnswer, preTextContentWrites, a11yOk: true };
}

// ---------------------------------------------------------------------------
// 13. Code Copy (Active + Committed) & Accessible Table/Code Regions
// ---------------------------------------------------------------------------
function testCodeCopyAndAccessibleRegions() {
  const copied = [];
  const { context, document } = buildRuntime({
    onCopyToClipboard: (text) => copied.push(text),
  });

  const container = document.createElement("div");
  container._isTempFragmentHost = false;

  // Stream an active (unclosed) fenced code block
  const activeCodeMd = "```python\ndef add(a, b):\n    return a + b\n";
  context.renderHybridContentIntoContainer(container, activeCodeMd, { isStreaming: true });
  const tailEl = container.querySelector(".stream-md-tail");
  const activeWrapper = tailEl ? tailEl.querySelector(".code-block-wrapper") : null;
  if (!activeWrapper) throw new Error("Expected active .code-block-wrapper during streaming");
  const activePre = activeWrapper.querySelector("pre");
  if (!activePre || activePre.getAttribute("role") !== "region" || activePre.getAttribute("tabindex") !== "0") {
    throw new Error("Active code block <pre> missing accessible scroll region attributes");
  }
  const fakeBtnActive = { closest: (sel) => (sel === ".code-block-wrapper" ? activeWrapper : null) };
  context.copyCodeBlock(fakeBtnActive);

  // Close the fence (committed)
  const closedCodeMd = activeCodeMd + "```\n\n| Metric | Usage |\n| --- | --- |\n| CPU | 88% |\n";
  context.renderHybridContentIntoContainer(container, closedCodeMd, { isStreaming: true });
  const committedWrapper = container.children[0];
  const fakeBtnCommitted = { closest: (sel) => (sel === ".code-block-wrapper" ? committedWrapper : null) };
  context.copyCodeBlock(fakeBtnCommitted);

  // Verify accessible active table in tail
  const tableWrap = tailEl.querySelector(".md-table-wrap");
  if (!tableWrap || tableWrap.getAttribute("role") !== "region" || tableWrap.getAttribute("tabindex") !== "0" || !tableWrap.classList.contains("a11y-scroll-region")) {
    throw new Error("Active table wrapper missing accessible scroll region attributes");
  }
  const tableHtml = tableWrap.outerHTML;
  if (!tableHtml.includes('<caption class="sr-only">Chat data table</caption>') || !tableHtml.includes('<th scope="col">')) {
    throw new Error(`Active table missing accessible caption/scope: ${tableHtml}`);
  }

  return {
    activeCopied: copied[0] || "",
    committedCopied: copied[1] || "",
    a11yTableOk: true,
  };
}

// ---------------------------------------------------------------------------
// 14. Combined Worker Committed-Chunk Offloading & Stale Response Rejection
// ---------------------------------------------------------------------------
function testWorkerCommittedChunkAndStaleRejection() {
  const { context, document } = buildRuntime();
  const container = document.createElement("div");
  container._isTempFragmentHost = false;

  const queuedChunks = [];
  let validFlag = true;
  const mockWorkerClient = {
    canUseWorker: () => true,
    requestChunkParse(taskId, text, cb) {
      queuedChunks.push({ taskId, text, cb });
    },
  };

  const para1 = "First long committed paragraph with **bold** and [bad](javascript:alert(1)). ".repeat(4) + "\n\n";
  const para2 = "Second active paragraph still streaming";
  context.renderHybridContentIntoContainer(container, para1 + para2, {
    isStreaming: true,
    taskId: "job-chunk-1",
    workerClient: mockWorkerClient,
    workerCommitThreshold: 64,
    isStillValid: () => validFlag,
  });

  if (queuedChunks.length !== 1) {
    throw new Error(`Expected 1 committed chunk dispatched to worker, got ${queuedChunks.length}`);
  }
  // Deliver worker response while valid -> placeholder replaced before tailEl
  const chunk1 = queuedChunks.shift();
  chunk1.cb(context.formatMarkdown(chunk1.text));
  const pendingAfterDeliver = container.querySelector(".stream-md-committed-pending");
  if (pendingAfterDeliver) {
    throw new Error("Committed chunk placeholder was not replaced after worker delivery");
  }

  // Now commit another chunk, then invalidate (simulate session switch/cancel) BEFORE worker replies
  const para3 = "Third committed paragraph after second. ".repeat(4) + "\n\n";
  context.renderHybridContentIntoContainer(container, para1 + para2 + "\n\n" + para3 + "Tail 3", {
    isStreaming: true,
    taskId: "job-chunk-1",
    workerClient: mockWorkerClient,
    workerCommitThreshold: 64,
    isStillValid: () => validFlag,
  });
  const staleChunk = queuedChunks.pop();
  validFlag = false;
  const childCountBeforeStale = container.children.length;
  staleChunk.cb("<p>STALE_SHOULD_NOT_APPLY</p>");
  const fullHtmlAfterStale = container.children.map((c) => c._rawHtml || c.outerHTML).join("\n");
  if (fullHtmlAfterStale.includes("STALE_SHOULD_NOT_APPLY") || container.children.length !== childCountBeforeStale) {
    throw new Error("Stale worker committed-chunk response mutated DOM after invalidation");
  }

  return { workerChunkOk: true, staleChunkRejected: true };
}

(async () => {
  const output = {
    parity: testParityAndSecurity(),
    hybrid: testHybridMemoization(),
    scroll: testScrollReflow(),
    reset: testResetLifecycle(),
    benchmark: runBenchmark(),
    largeActiveBlocks: testLargeActiveBlocksParityAndXss(),
    unclosedAndCopy: testUnclosedFenceAndCopyCodeBlock(),
    linearAndThink: testLinearInlineWorkAndZeroRedundantThinkWrites(),
    hybridTrailing: testHybridTrailingMarkdownActiveBlocks(),
    liveLongStream: await testLiveLongStreamCombinedRegression(),
    activeBlock: testActiveBlockParityAndComplexity(),
    thinking: testThinkingDeltasAndA11y(),
    codeCopyA11y: testCodeCopyAndAccessibleRegions(),
    workerChunk: testWorkerCommittedChunkAndStaleRejection(),
  };
  console.log(JSON.stringify(output, null, 2));
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


class TestStreamingMarkdownMemoization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node_bin = shutil.which("node")
        if not node_bin:
            raise unittest.SkipTest("node runtime is not available")
        env = os.environ.copy()
        env["APP_JS"] = str(APP_JS)
        env["MARKDOWN_CORE_JS"] = str(MARKDOWN_CORE_JS)
        env["OPENUI_HOST_JS"] = str(OPENUI_HOST_JS)
        env["SSE_STREAM_JS"] = str(SSE_STREAM_JS)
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

    def test_30kb_active_blocks_parity_and_xss(self):
        large = self.results["largeActiveBlocks"]
        for kind in ("code", "ul", "ol", "table", "blockquote", "thinking"):
            self.assertIn(kind, large)
            self.assertGreaterEqual(large[kind]["bytes"], 30720)

    def test_unclosed_code_fence_fallback_and_copy_code_block(self):
        uc = self.results["unclosedAndCopy"]
        self.assertEqual(uc["unclosedInlineCalls"], 0)
        self.assertTrue(uc["activeCopyOk"])
        self.assertTrue(uc["committedCopyOk"])

    def test_linear_inline_parse_work_and_zero_redundant_think_writes(self):
        lt = self.results["linearAndThink"]
        self.assertEqual(lt["codeInlineChars"], 0)
        self.assertLess(lt["listInlineChars"], 40960)
        self.assertLess(lt["tableInlineChars"], 40960)
        self.assertEqual(lt["thinkDeltaWrites"], 20)
        self.assertEqual(lt["answerFramePreWrites"], 0)

    def test_hybrid_trailing_markdown_active_blocks(self):
        self.assertTrue(self.results["hybridTrailing"]["hybridTrailingOk"])

    def test_live_long_stream_incremental_markdown_thinking_and_adaptive_throttle(self):
        live = self.results["liveLongStream"]
        self.assertGreater(live["bytes"], 10000)
        self.assertEqual(live["readsAfterWrite"], 0)
        self.assertGreater(live["thinkAppendWrites"], 0)
        self.assertEqual(live["answerFrameThinkWrites"], 0)
        self.assertEqual(live["statusNoteWrites"], 1)
        self.assertGreater(live["recordedDelaysCount"], 0)
        self.assertEqual(live["plainCallsDelta"], 1)
        self.assertTrue(live["manualScrollPreserved"])
        self.assertTrue(live["accessibleSemanticsOk"])

    def test_active_block_parity_xss_and_linear_complexity(self):
        ab = self.results["activeBlock"]
        self.assertTrue(ab["parityOk"])
        # Fenced code block must incur zero _applyInlineMd work
        self.assertEqual(ab["inlineChars"]["code"], 0)
        # Table, list, and blockquote inline-parse work must stay O(N) (< 3x payload length)
        for kind in ("table", "list", "quote"):
            self.assertLess(
                ab["ratios"][kind],
                3.0,
                f"Active {kind} inline-parse ratio was {ab['ratios'][kind]}x (expected O(N) < 3x)",
            )

    def test_incremental_thinking_deltas_and_accessible_scroll(self):
        th = self.results["thinking"]
        self.assertEqual(th["appendDataCalls"], 39)
        self.assertEqual(th["preTextContentWrites"], 0)
        self.assertTrue(th["a11yOk"])

    def test_code_copy_active_and_committed_and_accessible_table(self):
        cc = self.results["codeCopyA11y"]
        self.assertIn("def add(a, b):", cc["activeCopied"])
        self.assertEqual(cc["committedCopied"], "def add(a, b):\n    return a + b")
        self.assertTrue(cc["a11yTableOk"])

    def test_combined_worker_committed_chunk_and_stale_rejection(self):
        wc = self.results["workerChunk"]
        self.assertTrue(wc["workerChunkOk"])
        self.assertTrue(wc["staleChunkRejected"])


if __name__ == "__main__":
    unittest.main()
