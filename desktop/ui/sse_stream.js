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
    } catch { /* ignore */ }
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

  /**
   * Create an adaptive rAF + setTimeout render scheduler for streaming UI updates.
   *
   * @param {Object} [options]
   * @param {Function} [options.getTextLength] - Returns current streamed text length
   * @param {Function} [options.onRender] - Render callback invoked on committed frame / flush
   * @param {Function} [options.canCommit] - Optional guard predicate; skips render when falsy
   * @param {Function} [options.getIntervalMs] - Optional adaptive interval resolver (defaults to getAdaptiveStreamRenderIntervalMs or 50ms)
   * @returns {{ schedule: Function, cancel: Function, flushNow: Function, markRendered: Function, finish: Function, isFinished: Function }}
   */
  function createAdaptiveStreamRenderScheduler(options) {
    const opts = options || {};
    const getTextLength =
      typeof opts.getTextLength === "function" ? opts.getTextLength : null;
    const onRender =
      typeof opts.onRender === "function" ? opts.onRender : null;
    const canCommit =
      typeof opts.canCommit === "function" ? opts.canCommit : null;

    const nowMs = function () {
      return typeof performance !== "undefined" &&
        typeof performance.now === "function"
        ? performance.now()
        : Date.now();
    };

    const resolveIntervalMs = function (textLength) {
      if (typeof opts.getIntervalMs === "function") {
        return opts.getIntervalMs(textLength);
      }
      if (typeof getAdaptiveStreamRenderIntervalMs === "function") {
        return getAdaptiveStreamRenderIntervalMs(textLength);
      }
      if (
        global &&
        typeof global.getAdaptiveStreamRenderIntervalMs === "function"
      ) {
        return global.getAdaptiveStreamRenderIntervalMs(textLength);
      }
      return 50;
    };

    let rafId = null;
    let timerId = null;
    let lastRenderAt = 0;
    let dirty = false;
    let finished = false;

    const cancel = function () {
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      dirty = false;
    };

    const commitRender = function () {
      rafId = null;
      if (!dirty || finished) return;
      if (canCommit && !canCommit()) return;
      dirty = false;
      lastRenderAt = nowMs();
      if (onRender) onRender();
    };

    const scheduleRafCommit = function () {
      if (rafId !== null || finished) return;
      rafId = requestAnimationFrame(commitRender);
    };

    const schedule = function () {
      if (finished) return;
      dirty = true;
      if (rafId !== null || timerId !== null) return;
      const now = nowMs();
      const textLen = getTextLength ? Number(getTextLength() || 0) : 0;
      const intervalMs = resolveIntervalMs(textLen);
      const elapsed = lastRenderAt > 0 ? now - lastRenderAt : intervalMs;
      if (elapsed >= intervalMs) {
        scheduleRafCommit();
      } else {
        const delay = Math.max(0, intervalMs - elapsed);
        timerId = setTimeout(function () {
          timerId = null;
          scheduleRafCommit();
        }, delay);
      }
    };

    const flushNow = function () {
      const hadPending = dirty || timerId !== null || rafId !== null;
      cancel();
      if (!hadPending || finished) return false;
      if (canCommit && !canCommit()) return false;
      lastRenderAt = nowMs();
      if (onRender) onRender();
      return true;
    };

    const markRendered = function () {
      lastRenderAt = nowMs();
    };

    const finish = function () {
      finished = true;
      cancel();
    };

    const isFinished = function () {
      return finished;
    };

    return {
      schedule,
      cancel,
      flushNow,
      markRendered,
      finish,
      isFinished,
    };
  }

  function isPlainObject(val) {
    return Boolean(val) && typeof val === "object" && !Array.isArray(val);
  }

  /**
   * Lightweight runtime shape guard for bridge SSE JSON payloads.
   *
   * @param {string} eventName
   * @param {unknown} payload
   * @returns {{ valid: boolean, reason?: string }}
   */
  function validateSsePayloadShape(eventName, payload) {
    if (!isPlainObject(payload)) {
      return { valid: false, reason: "Payload must be a JSON object." };
    }
    switch (eventName) {
      case "snapshot":
        if (typeof payload.mode !== "string" || !payload.mode) {
          return { valid: false, reason: "snapshot requires string 'mode'." };
        }
        if (
          !isPlainObject(payload.health) ||
          !isPlainObject(payload.memory) ||
          !isPlainObject(payload.office) ||
          !isPlainObject(payload.update) ||
          !isPlainObject(payload.cowork)
        ) {
          return {
            valid: false,
            reason: "snapshot requires health, memory, office, update, and cowork objects.",
          };
        }
        return { valid: true };
      case "cowork":
        if (typeof payload.task_id !== "string" || !payload.task_id) {
          return { valid: false, reason: "cowork requires non-empty string 'task_id'." };
        }
        if (typeof payload.status !== "string" || !payload.status) {
          return { valid: false, reason: "cowork requires non-empty string 'status'." };
        }
        return { valid: true };
      case "chat_job":
        if (typeof payload.task_id !== "string" || !payload.task_id) {
          return { valid: false, reason: "chat_job requires non-empty string 'task_id'." };
        }
        return { valid: true };
      case "office":
        if (typeof payload.run_id !== "string" || !payload.run_id) {
          return { valid: false, reason: "office requires non-empty string 'run_id'." };
        }
        return { valid: true };
      case "telemetry":
        if (typeof payload.state !== "string" || !payload.state) {
          return { valid: false, reason: "telemetry requires non-empty string 'state'." };
        }
        return { valid: true };
      case "error":
        if (typeof payload.error !== "string" || !payload.error) {
          return { valid: false, reason: "error requires non-empty string 'error'." };
        }
        return { valid: true };
      case "update":
        if (
          payload.download_state !== undefined &&
          payload.download_state !== null &&
          !isPlainObject(payload.download_state)
        ) {
          return { valid: false, reason: "update.download_state must be an object." };
        }
        return { valid: true };
      default:
        return { valid: true };
    }
  }

  const api = {
    consumeSseStream,
    parseSseBlock,
    createAdaptiveStreamRenderScheduler,
    validateSsePayloadShape,
  };

  global.consumeSseStream = consumeSseStream;
  global.createAdaptiveStreamRenderScheduler =
    createAdaptiveStreamRenderScheduler;
  global.validateSsePayloadShape = validateSsePayloadShape;
  global.HugurSseStream = api;
  if (typeof globalThis !== "undefined" && globalThis !== global) {
    globalThis.consumeSseStream = consumeSseStream;
    globalThis.createAdaptiveStreamRenderScheduler =
      createAdaptiveStreamRenderScheduler;
    globalThis.validateSsePayloadShape = validateSsePayloadShape;
    globalThis.HugurSseStream = api;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
