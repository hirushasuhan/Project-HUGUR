/**
 * HUGUR Studio Dedicated Local Markdown & Hybrid Segment Web Worker
 *
 * Pure off-thread parser executing exact FINDING-09 (sanitizeUrl, escapeHtml)
 * and T55 (stripScriptsMarker) logic via markdown_core.js.
 * Never accesses network, storage, or host APIs.
 */
"use strict";

try {
  importScripts("assets/vendor/hljs.min.js");
} catch (_) {}
try {
  importScripts("assets/vendor/katex.min.js");
} catch (_) {}
importScripts("markdown_core.js");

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

    if (msg.type === "parse_chunk") {
      const html = core.formatMarkdown(msg.text || "");
      self.postMessage({
        type: "parsed_chunk",
        taskId,
        gen,
        html,
      });
      return;
    }

    const result = core.parseStreamingPayload(msg.text || "", !!msg.isStreaming);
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
