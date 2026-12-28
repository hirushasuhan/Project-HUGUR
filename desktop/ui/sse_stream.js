/**
 * HUGUR Studio Shared Server-Sent Events (SSE) Stream Parser
 * - Decodes UTF-8 ReadableStream chunks with streaming TextDecoder
 * - Splits SSE blocks on LF (\n\n) and CRLF (\r\n\r\n) delimiters
 * - Skips empty and comment (:) lines, defaults missing event names to "message",
 *   and supports both "data:" and " data:  " prefixes across multi-line data blocks
 * - Supports early termination via onEvent() === false or shouldContinue() === false
 *   with clean reader cancellation, plus optional EOF tail flushing
 */
(function (global) {
  "use strict";

  const BLOCK_SPLIT_RE = /\r?\n\r?\n/;
  const LINE_SPLIT_RE = /\r?\n/;

  /**
   * Parse a single raw SSE block into { event, data }, or null if no data lines exist.
   *
   * @param {string} rawBlock
   * @returns {{ event: string, data: string } | null}
   */
  function parseSseBlock(rawBlock) {
    if (!rawBlock || !rawBlock.trim()) {
      return null;
    }

    let eventName = "message";
    const dataLines = [];
    const lines = rawBlock.split(LINE_SPLIT_RE);

    for (let i = 0; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (!trimmed || trimmed.startsWith(":")) {
        continue;
      }
      if (trimmed.startsWith("event:")) {
        const parsedEvent = trimmed.slice(6).trim();
        if (parsedEvent) {
          eventName = parsedEvent;
        }
      } else if (trimmed.startsWith("data:")) {
        dataLines.push(trimmed.slice(5).trim());
      }
    }

    if (dataLines.length === 0) {
      return null;
    }

    return {
      event: eventName,
      data: dataLines.join("\n"),
    };
  }

  function cancelReaderQuietly(reader) {
    if (!reader || typeof reader.cancel !== "function") {
      return;
    }
    try {
      const result = reader.cancel();
      if (result && typeof result.catch === "function") {
        result.catch(function () {});
      }
    } catch (_) {}
  }

  /**
   * Consume a fetch Response ReadableStream containing SSE events.
   *
   * @param {ReadableStream} body
   * @param {Object} [options]
   * @param {Function} [options.onEvent] - Callback (eventName, data); return false to stop early
   * @param {AbortSignal} [options.signal] - Optional AbortSignal to stop reading
   * @param {Function} [options.shouldContinue] - Optional predicate returning false to stop reading
   * @param {boolean} [options.flushTailOnEof=false] - Flush any trailing unterminated block on EOF
   * @returns {Promise<{ stoppedEarly: boolean }>}
   */
  async function consumeSseStream(body, options) {
    if (!body || typeof body.getReader !== "function") {
      throw new TypeError("consumeSseStream requires a ReadableStream body");
    }

    const opts = options || {};
    const onEvent = typeof opts.onEvent === "function" ? opts.onEvent : null;
    const signal = opts.signal || null;
    const shouldContinue =
      typeof opts.shouldContinue === "function" ? opts.shouldContinue : null;
    const flushTailOnEof = Boolean(opts.flushTailOnEof);

    const reader = body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    function canContinue() {
      if (signal && signal.aborted) {
        return false;
      }
      if (shouldContinue && !shouldContinue()) {
        return false;
      }
      return true;
    }

    async function dispatchBlock(rawBlock) {
      const parsed = parseSseBlock(rawBlock);
      if (!parsed || !onEvent) {
        return true;
      }
      let result = onEvent(parsed.event, parsed.data);
      if (result && typeof result.then === "function") {
        result = await result;
      }
      return result !== false;
    }

    while (canContinue()) {
      const { done, value } = await reader.read();

      if (done) {
        buffer += decoder.decode();
        if (flushTailOnEof && buffer.trim() && canContinue()) {
          const tailBlocks = buffer.split(BLOCK_SPLIT_RE);
          for (let i = 0; i < tailBlocks.length; i++) {
            if (!canContinue()) {
              return { stoppedEarly: true };
            }
            const keepGoing = await dispatchBlock(tailBlocks[i]);
            if (!keepGoing) {
              return { stoppedEarly: true };
            }
          }
        }
        return { stoppedEarly: false };
      }

      if (!canContinue()) {
        cancelReaderQuietly(reader);
        return { stoppedEarly: true };
      }

      if (typeof value === "string") {
        buffer += value;
      } else if (value != null) {
        buffer += decoder.decode(value, { stream: true });
      }

      const blocks = buffer.split(BLOCK_SPLIT_RE);
      buffer = blocks.pop() || "";

      for (let i = 0; i < blocks.length; i++) {
        if (!canContinue()) {
          cancelReaderQuietly(reader);
          return { stoppedEarly: true };
        }
        const keepGoing = await dispatchBlock(blocks[i]);
        if (!keepGoing) {
          cancelReaderQuietly(reader);
          return { stoppedEarly: true };
        }
      }
    }

    cancelReaderQuietly(reader);
    return { stoppedEarly: true };
  }

  const api = {
    consumeSseStream,
    parseSseBlock,
  };

  global.consumeSseStream = consumeSseStream;
  global.HugurSseStream = api;
  if (typeof globalThis !== "undefined" && globalThis !== global) {
    globalThis.consumeSseStream = consumeSseStream;
    globalThis.HugurSseStream = api;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
