/**
 * HUGUR Studio Dedicated Local Markdown & Hybrid Segment Web Worker
 *
 * Pure off-thread parser executing exact FINDING-09 (sanitizeUrl, escapeHtml)
 * and T55 (stripScriptsMarker) logic via markdown_core.js.
 * Never accesses network, storage, or host APIs.
 */
"use strict";

importScripts("markdown_core.js");

let _workerHljsLoaded = false;
let _workerKatexLoaded = false;

function _hasFencedCodeDelimiter(text) {
  if (!text || text.indexOf("```") === -1) return false;
  const matches = text.match(/```([a-zA-Z0-9_-]+)/g);
  if (!matches) return false;
  for (let i = 0; i < matches.length; i++) {
    const lang = matches[i].slice(3).toLowerCase();
    if (lang && lang !== "mermaid" && lang !== "openui" && lang !== "openui-lang") {
      return true;
    }
  }
  return false;
}

function _ensureWorkerVendors(text, core) {
  if (!text) return;
  if (!_workerHljsLoaded && _hasFencedCodeDelimiter(text)) {
    try {
      importScripts("assets/vendor/hljs.min.js");
      if (self.hljs && typeof self.hljs.highlight === "function") {
        _workerHljsLoaded = true;
      }
    } catch { /* ignore */ }
  }
  if (
    !_workerKatexLoaded &&
    core &&
    typeof core.hasRenderableMath === "function" &&
    core.hasRenderableMath(text)
  ) {
    try {
      importScripts("assets/vendor/katex.min.js");
      if (self.katex && typeof self.katex.renderToString === "function") {
        _workerKatexLoaded = true;
      }
    } catch { /* ignore */ }
  }
}

self.onmessage = function (ev) {
  const msg = ev && ev.data ? ev.data : null;
  if (!msg || (msg.type !== "parse" && msg.type !== "parse_chunk")) return;

  const taskId = msg.taskId;
  const gen = msg.gen;

  try {
    const core = self.HugurMarkdownCore;
    if (!core || typeof core.parseStreamingPayload !== "function") {
      self.postMessage({
        type: "error",
        taskId,
        gen,
        error: "HugurMarkdownCore unavailable in worker",
      });
      return;
    }

    const inputText = msg.text || "";
    _ensureWorkerVendors(inputText, core);

    if (msg.type === "parse_chunk") {
      const html = core.formatMarkdown(inputText);
      self.postMessage({
        type: "parsed_chunk",
        taskId,
        gen,
        html,
      });
      return;
    }

    const result = core.parseStreamingPayload(inputText, !!msg.isStreaming);
    self.postMessage({
      type: "parsed",
      taskId,
      gen,
      result,
    });
  } catch (err) {
    self.postMessage({
      type: "error",
      taskId,
      gen,
      error: err && err.message ? String(err.message) : "Markdown worker parse failed",
    });
  }
};
