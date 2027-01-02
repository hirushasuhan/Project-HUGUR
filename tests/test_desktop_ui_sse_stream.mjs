import { readAllUiModulesSource } from "./_ui_module_loader.mjs";
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");
const SSE_STREAM_PATH = path.join(REPO_ROOT, "desktop", "ui", "sse_stream.js");
const INDEX_HTML_PATH = path.join(REPO_ROOT, "desktop", "ui", "index.html");

function loadSseModule(overrideCode) {
  const sandbox = {
    TextDecoder,
    TextEncoder,
    console,
    Promise,
    TypeError,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  const code = overrideCode ?? fs.readFileSync(SSE_STREAM_PATH, "utf8");
  vm.runInNewContext(code, sandbox, { filename: "desktop/ui/sse_stream.js" });
  return {
    consumeSseStream: sandbox.consumeSseStream,
    HugurSseStream: sandbox.HugurSseStream,
    sandbox,
  };
}

function makeChunkedBody(chunks, { includeCancel = true, cancelThrows = false, onReadError = null } = {}) {
  const encoder = new TextEncoder();
  const encoded = chunks.map((c) => (c instanceof Uint8Array ? c : encoder.encode(c)));
  let index = 0;
  let cancelled = false;
  let reads = 0;

  const reader = {
    read() {
      reads += 1;
      if (onReadError && index === onReadError.atIndex) {
        return Promise.reject(onReadError.error);
      }
      if (index >= encoded.length) {
        return Promise.resolve({ done: true, value: undefined });
      }
      const value = encoded[index++];
      return Promise.resolve({ done: false, value });
    },
  };

  if (includeCancel) {
    reader.cancel = () => {
      cancelled = true;
      if (cancelThrows) {
        return Promise.reject(new Error("cancel failed"));
      }
      return Promise.resolve();
    };
  }

  return {
    body: { getReader: () => reader },
    wasCancelled: () => cancelled,
    readCount: () => reads,
  };
}

function extractFunction(src, name) {
  const re = new RegExp(`^(?:async\\s+)?function\\s+${name}\\s*\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Missing function: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

describe("desktop/ui/sse_stream.js shared SSE parser", () => {
  it("parses LF and CRLF delimited blocks identically and defaults missing event names to 'message'", async () => {
    const { consumeSseStream } = loadSseModule();

    const lfEvents = [];
    const crlfEvents = [];

    const lfStream = makeChunkedBody([
      'event: telemetry\ndata: {"vram":1024}\n\ndata: {"plain":true}\n\n',
    ]);
    const crlfStream = makeChunkedBody([
      'event: telemetry\r\ndata: {"vram":1024}\r\n\r\ndata: {"plain":true}\r\n\r\n',
    ]);

    await consumeSseStream(lfStream.body, {
      onEvent: (event, data) => lfEvents.push({ event, data }),
    });
    await consumeSseStream(crlfStream.body, {
      onEvent: (event, data) => crlfEvents.push({ event, data }),
    });

    const expected = [
      { event: "telemetry", data: '{"vram":1024}' },
      { event: "message", data: '{"plain":true}' },
    ];
    assert.deepEqual(lfEvents, expected);
    assert.deepEqual(crlfEvents, expected);
  });

  it("handles split chunks across delimiters, lines, and multi-byte UTF-8 sequences", async () => {
    const { consumeSseStream } = loadSseModule();
    const events = [];

    // Split a 4-byte UTF-8 character across two Uint8Array chunks + split CRLF delimiter across chunks
    const encoder = new TextEncoder();
    const emojiBytes = encoder.encode("✓ café");
    const part1 = emojiBytes.slice(0, 2);
    const part2 = emojiBytes.slice(2);

    const stream = makeChunkedBody([
      encoder.encode("event: tok"),
      encoder.encode("en\r\ndata: "),
      part1,
      part2,
      encoder.encode("\r\n"),
      encoder.encode("\r\ndata: second\n"),
      encoder.encode("\n"),
    ]);

    await consumeSseStream(stream.body, {
      onEvent: (event, data) => events.push({ event, data }),
    });

    assert.deepEqual(events, [
      { event: "token", data: "✓ café" },
      { event: "message", data: "second" },
    ]);
  });

  it("skips empty and comment lines while supporting data:, ' data:  ', and multi-line data blocks", async () => {
    const { consumeSseStream } = loadSseModule();
    const events = [];

    const stream = makeChunkedBody([
      ": keepalive\n\n" +
      "\n\n" +
      ": leading comment\nevent: update\ndata:{\"compact\":1}\n\n" +
      "  data:   {\"spaced\":2}  \r\n\r\n" +
      "event: multi\ndata: line-1\n data:  line-2\ndata:line-3\n\n" +
      "event: nodata\n: only comment\n\n",
    ]);

    await consumeSseStream(stream.body, {
      onEvent: (event, data) => events.push({ event, data }),
    });

    assert.deepEqual(events, [
      { event: "update", data: '{"compact":1}' },
      { event: "message", data: '{"spaced":2}' },
      { event: "multi", data: "line-1\nline-2\nline-3" },
    ]);
  });

  it("supports optional EOF tail flushing via flushTailOnEof", async () => {
    const { consumeSseStream } = loadSseModule();

    const withoutFlush = [];
    const s1 = makeChunkedBody(['data: {"status":"progress"}\n\ndata: {"status":"success"}']);
    await consumeSseStream(s1.body, {
      flushTailOnEof: false,
      onEvent: (event, data) => withoutFlush.push({ event, data }),
    });
    assert.deepEqual(withoutFlush, [{ event: "message", data: '{"status":"progress"}' }]);

    const withFlush = [];
    const s2 = makeChunkedBody(['data: {"status":"progress"}\n\n data:  {"status":"success"}']);
    await consumeSseStream(s2.body, {
      flushTailOnEof: true,
      onEvent: (event, data) => withFlush.push({ event, data }),
    });
    assert.deepEqual(withFlush, [
      { event: "message", data: '{"status":"progress"}' },
      { event: "message", data: '{"status":"success"}' },
    ]);
  });

  it("stops early and cancels reader cleanly when onEvent returns false or shouldContinue returns false", async () => {
    const { consumeSseStream } = loadSseModule();

    // 1. onEvent returns false mid-chunk
    const seen1 = [];
    const s1 = makeChunkedBody([
      'event: token\ndata: {"delta":"a"}\n\nevent: done\ndata: {"ok":true}\n\nevent: token\ndata: {"delta":"ignored"}\n\n',
      'event: token\ndata: {"delta":"never-read"}\n\n',
    ]);
    const res1 = await consumeSseStream(s1.body, {
      onEvent: (event, data) => {
        seen1.push({ event, data });
        if (event === "done") return false;
      },
    });
    assert.equal(res1.stoppedEarly, true);
    assert.equal(s1.wasCancelled(), true);
    assert.equal(s1.readCount(), 1);
    assert.deepEqual(seen1, [
      { event: "token", data: '{"delta":"a"}' },
      { event: "done", data: '{"ok":true}' },
    ]);

    // 2. shouldContinue returns false after first event (even when reader has no cancel())
    let allow = true;
    const seen2 = [];
    const s2 = makeChunkedBody(
      ['data: first\n\n', 'data: second\n\n'],
      { includeCancel: false }
    );
    const res2 = await consumeSseStream(s2.body, {
      shouldContinue: () => allow,
      onEvent: (_ev, data) => {
        seen2.push(data);
        allow = false;
      },
    });
    assert.equal(res2.stoppedEarly, true);
    assert.deepEqual(seen2, ["first"]);

    // 3. Reader cancel() rejection is swallowed cleanly
    const s3 = makeChunkedBody(['data: stop\n\n'], { cancelThrows: true });
    const res3 = await consumeSseStream(s3.body, {
      onEvent: () => false,
    });
    assert.equal(res3.stoppedEarly, true);
    assert.equal(s3.wasCancelled(), true);
  });

  it("propagates AbortError from reader.read() and throws TypeError for invalid body", async () => {
    const { consumeSseStream } = loadSseModule();

    const abortErr = new Error("Aborted");
    abortErr.name = "AbortError";
    const s = makeChunkedBody(['data: ok\n\n', 'data: never\n\n'], {
      onReadError: { atIndex: 1, error: abortErr },
    });

    const received = [];
    await assert.rejects(
      () =>
        consumeSseStream(s.body, {
          onEvent: (_ev, data) => received.push(data),
        }),
      (err) => err && err.name === "AbortError"
    );
    assert.deepEqual(received, ["ok"]);

    await assert.rejects(() => consumeSseStream(null, {}), TypeError);
  });
});

describe("consumer behavior verification with desktop/ui/sse_stream.js", () => {
  it("connectRuntimeTelemetryStream handles CRLF and LF frames identically", async () => {
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const fnSrc = extractFunction(appSrc, "connectRuntimeTelemetryStream");

    const payloads = [];
    let frameIndex = 0;
    const frames = [
      'event: telemetry\r\ndata: {"state":"BUSY","vram_used_mb":4096}\r\n\r\n',
      'event: telemetry\ndata: {"state":"IDLE","vram_used_mb":1024}\n\n',
    ];

    const sandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      Object,
      JSON,
      Error,
      _runtimeSsePaused: false,
      _runtimeSseController: null,
      _runtimeSseConnected: false,
      _runtimeSseReconnectAttempt: 0,
      _isRuntimeWindowHidden: () => false,
      clearRuntimeSseReconnectTimer: () => {},
      disconnectRuntimeTelemetryStream: () => {},
      updateRuntimeStreamBadge: () => {},
      stopRuntimePollingFallback: () => {},
      scheduleRuntimeSseReconnect: () => {},
      applyMemoryStatusPayload: (p) => payloads.push(p),
      fetch: async () => {
        const current = frames[frameIndex++];
        return {
          ok: true,
          status: 200,
          body: makeChunkedBody([current]).body,
        };
      },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.uiState = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    vm.runInContext(fnSrc, sandbox);

    await sandbox.connectRuntimeTelemetryStream();
    await sandbox.connectRuntimeTelemetryStream();

    assert.equal(payloads.length, 2);
    assert.deepEqual(
      { ...payloads[0] },
      { success: true, state: "BUSY", vram_used_mb: 4096 }
    );
    assert.deepEqual(
      { ...payloads[1] },
      { success: true, state: "IDLE", vram_used_mb: 1024 }
    );
  });

  it("startModelDownload handles data: and ' data:  ' frames and EOF tail flushing", async () => {
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const fnSrc = extractFunction(appSrc, "startModelDownload");

    const successes = [];
    const failures = [];
    const uiUpdates = [];

    const sandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      Date,
      Math,
      JSON,
      Error,
      console,
      document: { getElementById: () => null },
      window: null,
      btnPullModel: null,
      latestRecommendedModels: [],
      activeDownloadAbortController: null,
      activeDownloadModel: null,
      activeDownloadPct: 0,
      activeDownloadBytes: "",
      activeDownloadSpeed: "",
      isDownloadPaused: false,
      lastSpeedSampleTime: 0,
      lastSpeedSampleBytes: 0,
      escapeHtml: (s) => String(s),
      syncDownloadUI: (pct, msg) => uiUpdates.push({ pct, msg }),
      renderRecommendedModels: () => {},
      handleDownloadSuccess: (name) => successes.push(name),
      handleDownloadFailure: (msg) => failures.push(msg),
      fetch: async () => ({
        ok: true,
        status: 200,
        body: makeChunkedBody([
          'data:{"status":"Downloading weights","completed":5242880,"total":10485760}\n\n',
          ' data:  {"status":"success"}',
        ]).body,
      }),
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.uiState = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    vm.runInContext(fnSrc, sandbox);

    sandbox.startModelDownload({ tag: "test-model" }, "");
    await new Promise((r) => setTimeout(r, 30));

    assert.deepEqual(failures, []);
    assert.deepEqual(successes, ["test-model"]);
    assert.ok(uiUpdates.some((u) => u.pct === 100));
  });

  it("startDeveloperLogStream preserves JSON log ingestion and skips keepalive comments", async () => {
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const fnSrc = extractFunction(appSrc, "startDeveloperLogStream");

    const entries = [];
    const sandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      JSON,
      Number,
      Math,
      Array,
      String,
      Error,
      encodeURIComponent,
      setTimeout: () => 1,
      clearTimeout: () => {},
      stopDeveloperLogStream: () => {},
      _setDevLogLiveIndicator: () => {},
      renderDevLogDrawerBody: () => {},
      appendDevLogEntry: (e) => entries.push(e),
      devLogDrawerOpen: true,
      devLogPaused: false,
      devLogBuffer: [],
      devLogLastId: 0,
      DEV_LOG_MAX_BUFFER: 500,
      devLogStreamAbort: null,
      devLogReconnectTimer: null,
      fetch: async (url) => {
        if (url.includes("/api/logs?")) {
          return { ok: true, status: 200, json: async () => ({ entries: [] }) };
        }
        return {
          ok: true,
          status: 200,
          body: makeChunkedBody([
            ': connected\n\n',
            'data: {"id":1,"level":"INFO","message":"boot"}\n\n',
            'data:{"id":2,"level":"WARN","message":"slow"}\r\n\r\n',
          ]).body,
        };
      },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.uiState = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    vm.runInContext(fnSrc, sandbox);

    await sandbox.startDeveloperLogStream();

    assert.deepEqual(entries, [
      { id: 1, level: "INFO", message: "boot" },
      { id: 2, level: "WARN", message: "slow" },
    ]);
  });
});

describe("static audit of desktop/ui/app.js, desktop/ui/sse_stream.js, and desktop/ui/index.html", () => {
  it("desktop/ui/index.html loads sse_stream.js before app.js", () => {
    const html = fs.readFileSync(INDEX_HTML_PATH, "utf8");
    const sseIdx = html.indexOf('src="sse_stream.js');
    const appIdx = html.indexOf('src="modules/main.js');
    assert.ok(sseIdx !== -1, "index.html must include sse_stream.js");
    assert.ok(appIdx !== -1, "index.html must include app.js");
    assert.ok(sseIdx < appIdx, "sse_stream.js must be loaded before app.js");
  });

  it("desktop/ui/app.js has 0 inline getReader() calls and delegates all six SSE consumers to consumeSseStream", () => {
    const appSrc = readAllUiModulesSource();
    const getReaderMatches = appSrc.match(/\.getReader\s*\(/g) || [];
    assert.equal(
      getReaderMatches.length,
      0,
      `Expected 0 inline getReader() calls in app.js, found ${getReaderMatches.length}`
    );

    const consumers = [
      "connectStatusStream",
      "streamChatJobUntilComplete",
      "startModelDownload",
      "startDeveloperLogStream",
      "connectRuntimeTelemetryStream",
      "streamCompareColumnJob",
    ];

    for (const fnName of consumers) {
      const fnSrc = extractFunction(appSrc, fnName);
      assert.match(
        fnSrc,
        /\bconsumeSseStream\s*\(/,
        `${fnName} must delegate SSE stream reading to consumeSseStream`
      );
    }

    for (const fnName of ["streamChatJobUntilComplete", "streamCompareColumnJob"]) {
      const fnSrc = extractFunction(appSrc, fnName);
      assert.match(
        fnSrc,
        /\bcreateAdaptiveStreamRenderScheduler\s*\(/,
        `${fnName} must use createAdaptiveStreamRenderScheduler`
      );
    }

    const compareSrc = extractFunction(appSrc, "streamCompareColumnJob");
    assert.doesNotMatch(
      compareSrc,
      /\blet\s+finished\s*=\s*false\b/,
      "streamCompareColumnJob must not shadow finished state with a local variable"
    );
  });
});

describe("createAdaptiveStreamRenderScheduler shared throttling state machine", () => {
  function createSchedulerHarness({ includeIntervalHelper = true, includePerformance = true } = {}) {
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");

    let now = 1000;
    let nextTimerId = 1;
    let nextRafId = 1;
    const timers = new Map();
    const rafs = new Map();

    const FakeDate = {
      now: () => now,
    };

    const sandbox = {
      TextDecoder,
      TextEncoder,
      console,
      Promise,
      TypeError,
      Number,
      Math,
      Error,
      Date: FakeDate,
      setTimeout: (cb, delay) => {
        const id = nextTimerId++;
        timers.set(id, { cb, delay, fireAt: now + Number(delay || 0) });
        return id;
      },
      clearTimeout: (id) => {
        timers.delete(id);
      },
      requestAnimationFrame: (cb) => {
        const id = nextRafId++;
        rafs.set(id, cb);
        return id;
      },
      cancelAnimationFrame: (id) => {
        rafs.delete(id);
      },
    };
    if (includePerformance) {
      sandbox.performance = { now: () => now };
    }
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.uiState = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    if (includeIntervalHelper) {
      vm.runInContext(extractFunction(appSrc, "getAdaptiveStreamRenderIntervalMs"), sandbox);
    }
    vm.runInContext(extractFunction(appSrc, "createAdaptiveStreamRenderScheduler"), sandbox);

    const flushRafs = () => {
      const pending = Array.from(rafs.entries());
      rafs.clear();
      for (const [, cb] of pending) {
        cb(now);
      }
    };

    const advanceTime = (ms) => {
      now += ms;
      for (const [id, entry] of Array.from(timers.entries())) {
        if (entry.fireAt <= now) {
          timers.delete(id);
          entry.cb();
        }
      }
    };

    return {
      sandbox,
      timers,
      rafs,
      getNow: () => now,
      setNow: (v) => {
        now = v;
      },
      flushRafs,
      advanceTime,
    };
  }

  it("enforces adaptive 50ms / 75ms / 100ms throttling intervals based on text length", () => {
    const h = createSchedulerHarness();
    let textLen = 100;
    let renderCount = 0;

    const scheduler = h.sandbox.createAdaptiveStreamRenderScheduler({
      getTextLength: () => textLen,
      onRender: () => {
        renderCount += 1;
      },
    });

    // First schedule fires on immediate rAF
    scheduler.schedule();
    assert.equal(h.rafs.size, 1);
    assert.equal(h.timers.size, 0);
    h.flushRafs();
    assert.equal(renderCount, 1);

    // < 2048 chars -> 50ms interval
    h.setNow(h.getNow() + 10);
    scheduler.schedule();
    assert.equal(h.rafs.size, 0);
    assert.equal(h.timers.size, 1);
    const [timer50] = Array.from(h.timers.values());
    assert.equal(timer50.delay, 40);
    h.advanceTime(40);
    assert.equal(h.rafs.size, 1);
    h.flushRafs();
    assert.equal(renderCount, 2);

    // >= 2048 chars -> 75ms interval
    textLen = 2048;
    h.setNow(h.getNow() + 15);
    scheduler.schedule();
    const [timer75] = Array.from(h.timers.values());
    assert.equal(timer75.delay, 60);
    h.advanceTime(60);
    h.flushRafs();
    assert.equal(renderCount, 3);

    // >= 4096 chars -> 100ms interval
    textLen = 4096;
    h.setNow(h.getNow() + 20);
    scheduler.schedule();
    const [timer100] = Array.from(h.timers.values());
    assert.equal(timer100.delay, 80);
    h.advanceTime(80);
    h.flushRafs();
    assert.equal(renderCount, 4);
  });

  it("falls back to Date.now when performance.now is unavailable and 50ms when getAdaptiveStreamRenderIntervalMs is missing", () => {
    const h = createSchedulerHarness({
      includeIntervalHelper: false,
      includePerformance: false,
    });
    let renderCount = 0;

    const scheduler = h.sandbox.createAdaptiveStreamRenderScheduler({
      getTextLength: () => 8192,
      onRender: () => {
        renderCount += 1;
      },
    });

    scheduler.schedule();
    h.flushRafs();
    assert.equal(renderCount, 1);

    h.setNow(h.getNow() + 10);
    scheduler.schedule();
    assert.equal(h.timers.size, 1);
    const [fallbackTimer] = Array.from(h.timers.values());
    assert.equal(fallbackTimer.delay, 40, "fallback interval must be 50ms (50 - 10 = 40ms)");
    h.advanceTime(40);
    h.flushRafs();
    assert.equal(renderCount, 2);
  });

  it("supports cancel, markRendered, flushNow (pending vs idle), canCommit guards, and finish state transitions", () => {
    const h = createSchedulerHarness();
    let allowCommit = true;
    let renderCount = 0;

    const scheduler = h.sandbox.createAdaptiveStreamRenderScheduler({
      getTextLength: () => 64,
      canCommit: () => allowCommit,
      onRender: () => {
        renderCount += 1;
      },
    });

    // flushNow on idle scheduler does not render
    assert.equal(scheduler.flushNow(), false);
    assert.equal(renderCount, 0);

    // markRendered records timestamp so immediate schedule waits for interval
    scheduler.markRendered();
    h.setNow(h.getNow() + 10);
    scheduler.schedule();
    assert.equal(h.timers.size, 1);
    assert.equal(h.rafs.size, 0);

    // cancel clears timer without rendering
    scheduler.cancel();
    assert.equal(h.timers.size, 0);
    assert.equal(h.rafs.size, 0);
    assert.equal(scheduler.flushNow(), false);
    assert.equal(renderCount, 0);

    // flushNow renders once when work is pending and clears timer
    scheduler.schedule();
    assert.equal(h.timers.size, 1);
    assert.equal(scheduler.flushNow(), true);
    assert.equal(h.timers.size, 0);
    assert.equal(renderCount, 1);

    // canCommit returning false skips render on rAF and flushNow
    allowCommit = false;
    h.setNow(h.getNow() + 100);
    scheduler.schedule();
    assert.equal(h.rafs.size, 1);
    h.flushRafs();
    assert.equal(renderCount, 1);

    scheduler.schedule();
    assert.equal(scheduler.flushNow(), false);
    assert.equal(renderCount, 1);

    // finish cancels pending work and permanently suppresses further schedules/flushes
    allowCommit = true;
    scheduler.schedule();
    assert.equal(h.rafs.size, 1);
    assert.equal(scheduler.isFinished(), false);
    scheduler.finish();
    assert.equal(scheduler.isFinished(), true);
    assert.equal(h.rafs.size, 0);
    assert.equal(h.timers.size, 0);

    scheduler.schedule();
    assert.equal(h.rafs.size, 0);
    assert.equal(h.timers.size, 0);
    assert.equal(scheduler.flushNow(), false);
    assert.equal(renderCount, 1);
  });

  it("streamCompareColumnJob honors scheduler.isFinished() on done/aborted/error and preserves external cancel reference semantics", async () => {
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const fnSrc = extractFunction(appSrc, "streamCompareColumnJob");

    const uiStates = [];
    const tickCalls = [];
    let bodyStream = null;

    const activeChatJobs = new Map();
    const sandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      JSON,
      Number,
      Math,
      Date,
      Array,
      Error,
      encodeURIComponent,
      activeChatJobs,
      activeSessionId: "sess-1",
      activeDagState: { sessionId: "sess-1", activeTopicId: "", branches: [], activePath: [] },
      chatHistory: [],
      setTimeout: (cb) => {
        cb();
        return 1;
      },
      clearTimeout: () => {},
      requestAnimationFrame: (cb) => {
        cb();
        return 1;
      },
      cancelAnimationFrame: () => {},
      _renderCompareColumnStreamTick: (_cardEl, idx) => tickCalls.push(idx),
      _applyCompareColumnUiState: (cardEl, idx) =>
        uiStates.push(cardEl._compareState.columns[idx].status),
      _getCompareColumnDom: () => ({ bodyEl: {} }),
      resetStreamingContainerState: () => {},
      _cancelStreamingMarkdownJob: () => {},
      _invalidateStreamingMarkdownJob: () => {},
      syncSendButtonForActiveSession: () => {},
      syncLocalSessionFromDagPath: () => {},
      renderBranchesDrawer: () => {},
      fetch: async () => ({
        ok: true,
        status: 200,
        body: bodyStream.body,
      }),
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.uiState = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    vm.runInContext(extractFunction(appSrc, "getAdaptiveStreamRenderIntervalMs"), sandbox);
    vm.runInContext(extractFunction(appSrc, "createAdaptiveStreamRenderScheduler"), sandbox);
    vm.runInContext(fnSrc, sandbox);

    // Case 1: done event must stop consumeSseStream early and NOT fall into post-stream error overwrite
    bodyStream = makeChunkedBody([
      'event: token\ndata: {"delta":"Hello "}\n\n',
      'event: done\ndata: {"result":{"response":"Hello world","assistant_turn_id":"turn-1"}}\n\n',
      'event: token\ndata: {"delta":"should-not-read"}\n\n',
    ]);
    const cardEl1 = {
      attrs: {},
      setAttribute(k, v) {
        this.attrs[k] = v;
      },
      _compareState: {
        selectedTurnId: "",
        columns: [{ status: "running", text: "", error: "", turnId: "", startTime: Date.now() }],
      },
    };
    const job1 = { targetSessionId: "sess-1", streamOffset: 0, streamText: "" };
    activeChatJobs.set("cmp-done", job1);

    await sandbox.streamCompareColumnJob("cmp-done", cardEl1, 0);

    assert.equal(cardEl1._compareState.columns[0].status, "completed");
    assert.equal(cardEl1._compareState.columns[0].error, "");
    assert.equal(cardEl1._compareState.columns[0].text, "Hello world");
    assert.equal(bodyStream.wasCancelled(), true, "done must stop consumeSseStream early");
    assert.equal(bodyStream.readCount(), 2, "must not read chunk after done");
    assert.equal(job1._cancelScheduledRender, null);
    assert.equal(cardEl1._compareState.columns[0]._cancelScheduledRender, null);
    assert.equal(tickCalls.length, 1);

    // Case 2: unexpected EOF without terminal event triggers error state
    bodyStream = makeChunkedBody([
      'event: token\ndata: {"delta":"partial"}\n\n',
    ]);
    const cardEl2 = {
      attrs: {},
      setAttribute(k, v) {
        this.attrs[k] = v;
      },
      _compareState: {
        selectedTurnId: "",
        columns: [{ status: "running", text: "", error: "", turnId: "", startTime: Date.now() }],
      },
    };
    const job2 = { targetSessionId: "sess-1", streamOffset: 0, streamText: "" };
    activeChatJobs.set("cmp-eof", job2);

    await sandbox.streamCompareColumnJob("cmp-eof", cardEl2, 0);

    assert.equal(cardEl2._compareState.columns[0].status, "error");
    assert.equal(cardEl2._compareState.columns[0].error, "Stream ended unexpectedly");
    assert.equal(job2._cancelScheduledRender, null);
    assert.equal(cardEl2._compareState.columns[0]._cancelScheduledRender, null);

    // Case 3: if col._cancelScheduledRender was replaced by a retry, finally must not clobber the newer reference
    const replacementCancel = () => {};
    bodyStream = makeChunkedBody([
      'event: done\ndata: {"result":{"response":"ok"}}\n\n',
    ]);
    const cardEl3 = {
      attrs: {},
      setAttribute(k, v) {
        this.attrs[k] = v;
      },
      _compareState: {
        selectedTurnId: "",
        columns: [{ status: "running", text: "", error: "", turnId: "", startTime: Date.now() }],
      },
    };
    const job3 = { targetSessionId: "sess-1", streamOffset: 0, streamText: "" };
    activeChatJobs.set("cmp-ref", job3);
    const origApply = sandbox._applyCompareColumnUiState;
    sandbox._applyCompareColumnUiState = (cardEl, idx) => {
      cardEl._compareState.columns[idx]._cancelScheduledRender = replacementCancel;
      origApply(cardEl, idx);
    };

    await sandbox.streamCompareColumnJob("cmp-ref", cardEl3, 0);
    assert.equal(
      cardEl3._compareState.columns[0]._cancelScheduledRender,
      replacementCancel,
      "finally must only clear _cancelScheduledRender if it still matches this scheduler.cancel"
    );
  });
});

describe("negative-control regression check", () => {
  it("reverting BLOCK_SPLIT_RE to LF-only breaks CRLF SSE frame delivery", async () => {
    const rawCode = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const mutatedCode = rawCode.replace(
      "const BLOCK_SPLIT_RE = /\\r?\\n\\r?\\n/;",
      'const BLOCK_SPLIT_RE = "\\n\\n";'
    );
    assert.notEqual(mutatedCode, rawCode, "mutation must apply cleanly");

    const { consumeSseStream } = loadSseModule(mutatedCode);
    const events = [];
    const crlfStream = makeChunkedBody([
      'event: telemetry\r\ndata: {"state":"IDLE"}\r\n\r\n',
    ]);
    await consumeSseStream(crlfStream.body, {
      onEvent: (event, data) => events.push({ event, data }),
    });

    assert.equal(
      events.length,
      0,
      "negative-control: LF-only delimiter must fail to deliver CRLF SSE frames"
    );
  });
});

function loadPythonContractManifest() {
  const candidates = process.platform === "win32" ? ["python", "python3"] : ["python3", "python"];
  let lastErr = null;
  for (const bin of candidates) {
    try {
      const out = execFileSync(bin, ["-m", "desktop.bridge.contracts", "--manifest"], {
        cwd: REPO_ROOT,
        encoding: "utf8",
        stdio: ["ignore", "pipe", "pipe"],
      });
      return JSON.parse(out);
    } catch (err) {
      lastErr = err;
    }
  }
  throw lastErr || new Error("Failed to export Python contract manifest");
}

describe("cross-layer Python-to-JS SSE & bridge contract verification", () => {
  it("handleMultiplexedSseEvent consumes Python-generated /api/events/stream fixtures and rejects drifted keys", async () => {
    const manifest = loadPythonContractManifest();
    const sseFixtures = manifest.sse.streams["/api/events/stream"];
    assert.ok(Array.isArray(sseFixtures) && sseFixtures.length >= 7);

    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");
    const fnSrc = extractFunction(appSrc, "handleMultiplexedSseEvent");

    const received = {
      health: [],
      memory: [],
      office: [],
      update: [],
      cowork: [],
      chat_job: [],
    };
    const sandbox = {
      TextDecoder,
      TextEncoder,
      JSON,
      Date,
      Array,
      Object,
      Set,
      _lastStatusSnapshotAt: 0,
      _trackedSoloCoworkTasks: new Set(["cw-contract-1"]),
      _lifecycleHooks: {
        applyHealthStatusPayload: (p) => received.health.push(p),
        applyMemoryStatusPayload: (p) => received.memory.push(p),
        applyOfficeStatusSnapshot: (p) => received.office.push(p),
        applySoftwareUpdateState: (p) => received.update.push(p),
        isSoftwareUpdateActive: () => true,
      },
      applyCoworkTaskEvent: (p) => received.cowork.push(p),
      applyChatJobLifecycleEvent: (p) => received.chat_job.push(p),
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(sseSrc, sandbox);
    vm.runInContext(fnSrc, sandbox);

    const wireStream = makeChunkedBody(sseFixtures.map((f) => f.wire));
    await sandbox.consumeSseStream(wireStream.body, {
      onEvent: (evName, rawData) => {
        sandbox.handleMultiplexedSseEvent(evName, rawData);
      },
    });

    // Snapshot dispatches all 5 nested sections, plus individual frames dispatch each type again
    assert.equal(received.health.length, 2);
    assert.equal(received.memory.length, 2);
    assert.equal(received.office.length, 2);
    assert.equal(received.update.length, 2);
    assert.equal(received.cowork.length, 2);
    assert.equal(received.chat_job.length, 1);

    // Negative controls: drifted/missing required keys must be rejected by validateSsePayloadShape
    const beforeCounts = {
      cowork: received.cowork.length,
      office: received.office.length,
      chat_job: received.chat_job.length,
      health: received.health.length,
    };
    assert.equal(
      sandbox.validateSsePayloadShape("cowork", { status: "RUNNING" }).valid,
      false,
      "cowork without task_id must fail shape guard"
    );
    assert.equal(
      sandbox.validateSsePayloadShape("office", { status: "RUNNING" }).valid,
      false,
      "office without run_id must fail shape guard"
    );
    assert.equal(
      sandbox.validateSsePayloadShape("snapshot", { mode: "foreground" }).valid,
      false,
      "snapshot missing nested objects must fail shape guard"
    );

    sandbox.handleMultiplexedSseEvent("cowork", JSON.stringify({ status: "RUNNING" }));
    sandbox.handleMultiplexedSseEvent("office", JSON.stringify({ status: "RUNNING" }));
    sandbox.handleMultiplexedSseEvent("chat_job", JSON.stringify({ status: "completed" }));
    sandbox.handleMultiplexedSseEvent("snapshot", JSON.stringify({ mode: "foreground" }));
    sandbox.handleMultiplexedSseEvent("health", JSON.stringify(["not-an-object"]));

    assert.equal(received.cowork.length, beforeCounts.cowork);
    assert.equal(received.office.length, beforeCounts.office);
    assert.equal(received.chat_job.length, beforeCounts.chat_job);
    assert.equal(received.health.length, beforeCounts.health);
  });

  it("consumers process Python-generated telemetry, log, and model pull wire frames", async () => {
    const manifest = loadPythonContractManifest();
    const appSrc = readAllUiModulesSource();
    const sseSrc = fs.readFileSync(SSE_STREAM_PATH, "utf8");

    // 1. /api/system/runtime_stream telemetry fixture
    const telemetryFrames = manifest.sse.streams["/api/system/runtime_stream"];
    assert.equal(telemetryFrames.length, 1);
    const { HugurSseStream } = loadSseModule();
    assert.equal(
      HugurSseStream.validateSsePayloadShape("telemetry", telemetryFrames[0].payload).valid,
      true
    );
    assert.equal(
      HugurSseStream.validateSsePayloadShape("telemetry", { vram_used_mb: 1024 }).valid,
      false,
      "negative control: telemetry without state must fail shape guard"
    );

    // 2. /api/logs/stream fixture via startDeveloperLogStream
    const logFrames = manifest.sse.streams["/api/logs/stream"];
    const entries = [];
    const logSandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      JSON,
      Number,
      Math,
      Array,
      String,
      Error,
      encodeURIComponent,
      setTimeout: () => 1,
      clearTimeout: () => {},
      stopDeveloperLogStream: () => {},
      _setDevLogLiveIndicator: () => {},
      renderDevLogDrawerBody: () => {},
      appendDevLogEntry: (e) => entries.push(e),
      devLogDrawerOpen: true,
      devLogPaused: false,
      devLogBuffer: [],
      devLogLastId: 0,
      DEV_LOG_MAX_BUFFER: 500,
      devLogStreamAbort: null,
      devLogReconnectTimer: null,
      fetch: async (url) => {
        if (url.includes("/api/logs?")) {
          return { ok: true, status: 200, json: async () => ({ entries: [] }) };
        }
        return {
          ok: true,
          status: 200,
          body: makeChunkedBody(logFrames.map((f) => f.wire)).body,
        };
      },
    };
    logSandbox.window = logSandbox;
    logSandbox.globalThis = logSandbox;
    logSandbox.uiState = logSandbox;
    vm.createContext(logSandbox);
    vm.runInContext(sseSrc, logSandbox);
    vm.runInContext(extractFunction(appSrc, "startDeveloperLogStream"), logSandbox);
    await logSandbox.startDeveloperLogStream();
    assert.equal(entries.length, 1);
    assert.equal(entries[0].id, logFrames[0].payload.id);
    assert.equal(entries[0].level, logFrames[0].payload.level);

    // 3. /api/models/pull fixtures via startModelDownload
    const pullFrames = manifest.sse.streams["/api/models/pull"];
    const successes = [];
    const failures = [];
    const pullSandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      TextDecoder,
      TextEncoder,
      Promise,
      Date,
      Math,
      JSON,
      Error,
      console,
      document: { getElementById: () => null },
      btnPullModel: null,
      latestRecommendedModels: [],
      activeDownloadAbortController: null,
      activeDownloadModel: null,
      activeDownloadPct: 0,
      activeDownloadBytes: "",
      activeDownloadSpeed: "",
      isDownloadPaused: false,
      lastSpeedSampleTime: 0,
      lastSpeedSampleBytes: 0,
      escapeHtml: (s) => String(s),
      syncDownloadUI: () => {},
      renderRecommendedModels: () => {},
      handleDownloadSuccess: (name) => successes.push(name),
      handleDownloadFailure: (msg) => failures.push(msg),
      fetch: async () => ({
        ok: true,
        status: 200,
        body: makeChunkedBody(pullFrames.map((f) => f.wire)).body,
      }),
    };
    pullSandbox.window = pullSandbox;
    pullSandbox.globalThis = pullSandbox;
    pullSandbox.uiState = pullSandbox;
    vm.createContext(pullSandbox);
    vm.runInContext(sseSrc, pullSandbox);
    vm.runInContext(extractFunction(appSrc, "startModelDownload"), pullSandbox);
    pullSandbox.startModelDownload({ tag: "contract-model" }, "");
    await new Promise((r) => setTimeout(r, 30));
    assert.deepEqual(failures, []);
    assert.deepEqual(successes, ["contract-model"]);
  });

  it("fetchBridgeJson surfaces field_errors and error_code from bridge HTTP 400 validation envelopes", async () => {
    const appSrc = readAllUiModulesSource();
    const fnSrc = extractFunction(appSrc, "fetchBridgeJson");
    const sandbox = {
      API_BASE: "http://127.0.0.1:8765",
      AbortController,
      Promise,
      Number,
      Math,
      Array,
      setTimeout,
      clearTimeout,
      BridgeConnectionStore: { state: "online" },
      checkServerHealth: () => {},
      fetch: async () => ({
        ok: false,
        status: 400,
        json: async () => ({
          success: false,
          error: "Validation failed for 'max_rounds': Expected an integer.",
          error_code: "validation_error",
          field_errors: [
            { field: "max_rounds", message: "Expected an integer.", code: "invalid_type" },
          ],
        }),
      }),
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(fnSrc, sandbox);

    const res = await sandbox.fetchBridgeJson("/api/skills/optimize", { method: "POST" });
    assert.equal(res.ok, false);
    assert.equal(res.kind, "http");
    assert.equal(res.status, 400);
    assert.equal(res.errorCode, "validation_error");
    assert.equal(res.fieldErrors.length, 1);
    assert.equal(res.fieldErrors[0].field, "max_rounds");
    assert.match(res.message, /max_rounds/);
  });
});
