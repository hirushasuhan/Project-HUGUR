#!/usr/bin/env node
"use strict";

/**
 * Dynamic JavaScript behavioral & negative-control tests for:
 *   - createBoundedPoller (403/404 immediate stop, 5 consecutive failures with
 *     backoff cap, no overlapping requests, stopped/hidden-window cancellation)
 *   - BridgeConnectionStore (exactly-once panel reload after reconnect)
 *   - Office SSE fallback (_officeFallbackPoller + syncFallbackPollers +
 *     ensureOfficePolling + applyOfficeStatusSnapshot + mergeOfficeDeltaIntoState)
 *     compatibility with #267/#262 Virtual Office delta/org_chart UI changes.
 */

const assert = require("node:assert/strict");
const path = require("node:path");
const { readAllUiModulesSource } = require("../_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const APP_JS_SRC = readAllUiModulesSource().replace(/\r\n/g, "\n");

function extractBalancedBlock(source, marker, openChar = "{", closeChar = "}") {
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `Could not find ${marker} in ${APP_JS_PATH}`);
  let searchFrom = start + marker.length;
  // If extracting a function declaration (marker ends with '('), skip past balanced parameter list first
  if (marker.endsWith("(")) {
    let parenDepth = 1;
    let pInSingle = false;
    let pInDouble = false;
    let pInTemplate = false;
    let pEsc = false;
    for (let j = searchFrom; j < source.length; j += 1) {
      const ch = source[j];
      if (pInSingle) {
        if (pEsc) pEsc = false;
        else if (ch === "\\") pEsc = true;
        else if (ch === "'") pInSingle = false;
        continue;
      }
      if (pInDouble) {
        if (pEsc) pEsc = false;
        else if (ch === "\\") pEsc = true;
        else if (ch === '"') pInDouble = false;
        continue;
      }
      if (pInTemplate) {
        if (pEsc) pEsc = false;
        else if (ch === "\\") pEsc = true;
        else if (ch === "`") pInTemplate = false;
        continue;
      }
      if (ch === "'") pInSingle = true;
      else if (ch === '"') pInDouble = true;
      else if (ch === "`") pInTemplate = true;
      else if (ch === "(") parenDepth += 1;
      else if (ch === ")") {
        parenDepth -= 1;
        if (parenDepth === 0) {
          searchFrom = j + 1;
          break;
        }
      }
    }
  }
  const braceStart = source.indexOf(openChar, searchFrom);
  assert.notEqual(braceStart, -1, `Could not find opening '${openChar}' for ${marker}`);

  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  let escaped = false;

  for (let i = braceStart; i < source.length; i += 1) {
    const ch = source[i];
    const next = source[i + 1];

    if (inLineComment) {
      if (ch === "\n") inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        i += 1;
      }
      continue;
    }
    if (inSingle) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }

    if (ch === "/" && next === "/") {
      inLineComment = true;
      i += 1;
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      i += 1;
      continue;
    }
    if (ch === "'") {
      inSingle = true;
      continue;
    }
    if (ch === '"') {
      inDouble = true;
      continue;
    }
    if (ch === "`") {
      inTemplate = true;
      continue;
    }
    if (ch === openChar) {
      depth += 1;
    } else if (ch === closeChar) {
      depth -= 1;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  assert.fail(`Unterminated block for ${marker}`);
}

function extractConstDeclaration(source, constName) {
  const marker = `const ${constName} =`;
  const block = extractBalancedBlock(source, marker, "{", "}");
  const endIdx = source.indexOf(block) + block.length;
  const tail = source.slice(endIdx, endIdx + 8);
  if (tail.startsWith(")();")) return block + ")();";
  if (tail.startsWith(";")) return block + ";";
  return block + ";";
}

function extractOfficeFallbackPoller(source) {
  const marker = "const _officeFallbackPoller = (() => {";
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `Could not find ${marker} in ${APP_JS_PATH}`);
  const endMarker = "const _updateFallbackPoller =";
  const end = source.indexOf(endMarker, start);
  assert.notEqual(end, -1, `Could not find ${endMarker} after ${marker}`);
  return source.slice(start, end).trim();
}

function createFakeClock() {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const scheduledDelays = [];

  function fakeSetTimeout(fn, delay = 0) {
    const d = Math.max(0, Number(delay) || 0);
    const id = nextId++;
    scheduledDelays.push(d);
    timers.set(id, { id, fn, runAt: now + d, delay: d });
    return id;
  }

  function fakeClearTimeout(id) {
    timers.delete(id);
  }

  async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i += 1) {
      await Promise.resolve();
    }
  }

  async function advanceBy(ms) {
    const target = now + ms;
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.runAt <= target && (!earliest || t.runAt < earliest.runAt || (t.runAt === earliest.runAt && t.id < earliest.id))) {
          earliest = t;
        }
      }
      if (!earliest) break;
      timers.delete(earliest.id);
      now = earliest.runAt;
      earliest.fn();
      await flushMicrotasks();
    }
    now = target;
    await flushMicrotasks();
  }

  return {
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    advanceBy,
    flushMicrotasks,
    getNow: () => now,
    getPendingCount: () => timers.size,
    getScheduledDelays: () => scheduledDelays.slice(),
    clearScheduledDelays: () => {
      scheduledDelays.length = 0;
    },
  };
}

function createFakeElement(id) {
  const classes = new Set();
  return {
    id,
    className: "",
    textContent: "",
    title: "",
    disabled: false,
    innerHTML: "",
    classList: {
      add(cls) { classes.add(cls); },
      remove(cls) { classes.delete(cls); },
      contains(cls) { return classes.has(cls); },
      toggle(cls, force) {
        if (force === undefined) {
          if (classes.has(cls)) classes.delete(cls);
          else classes.add(cls);
        } else if (force) {
          classes.add(cls);
        } else {
          classes.delete(cls);
        }
      },
    },
  };
}

function buildCoreSandbox({ fetchImpl, hiddenInitial = false, checkServerHealthImpl = null } = {}) {
  const clock = createFakeClock();
  const elements = {
    "server-status-dot": createFakeElement("server-status-dot"),
    "server-status-text": createFakeElement("server-status-text"),
    "btn-bridge-reconnect": createFakeElement("btn-bridge-reconnect"),
  };
  elements["btn-bridge-reconnect"].classList.add("hidden");

  let hidden = hiddenInitial;
  const popoverStates = [];

  const bridgeStoreSrc = extractConstDeclaration(APP_JS_SRC, "BridgeConnectionStore");
  const fetchBridgeSrc = extractBalancedBlock(APP_JS_SRC, "async function fetchBridgeJson(");
  const pollerSrc = extractBalancedBlock(APP_JS_SRC, "function createBoundedPoller(");

  const sandbox = {
    console: { warn: () => {}, error: () => {}, log: () => {} },
    API_BASE: "http://127.0.0.1:8765",
    AbortController,
    Promise,
    Map,
    Set,
    Math,
    Number,
    Boolean,
    String,
    Object,
    Array,
    JSON,
    encodeURIComponent,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    fetch: fetchImpl || (async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) })),
    isAppWindowHidden: () => hidden,
    updateEngineHealthPopoverState: (st) => popoverStates.push(st),
    callIfLoaded: (_mod, fn, ...args) => {
      if (typeof sandbox[fn] === "function") return sandbox[fn](...args);
      return undefined;
    },
    getLoadedFeatureModule: () => sandbox,
    checkServerHealth: checkServerHealthImpl || (async () => true),
    _bridgeHooks: {
      updateEngineHealthPopoverState: (st) => popoverStates.push(st),
      checkServerHealth: checkServerHealthImpl || (async () => true),
    },
    document: {
      getElementById: (id) => elements[id] || null,
    },
    window: {},
  };
  sandbox.window = sandbox;
  sandbox.uiState = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(
    `
    ${bridgeStoreSrc}
    window.BridgeConnectionStore = BridgeConnectionStore;
    ${fetchBridgeSrc}
    window.fetchBridgeJson = fetchBridgeJson;
    ${pollerSrc}
    window.createBoundedPoller = createBoundedPoller;
    `,
    sandbox
  );

  return {
    sandbox,
    clock,
    elements,
    popoverStates,
    setHidden: (val) => { hidden = Boolean(val); },
  };
}

function buildOfficeFallbackSandbox({ fetchImpl, hiddenInitial = false, sseConnectedInitial = false } = {}) {
  const clock = createFakeClock();
  let hidden = hiddenInitial;

  const bridgeStoreSrc = extractConstDeclaration(APP_JS_SRC, "BridgeConnectionStore");
  const fetchBridgeSrc = extractBalancedBlock(APP_JS_SRC, "async function fetchBridgeJson(");
  const pollerSrc = extractBalancedBlock(APP_JS_SRC, "function createBoundedPoller(");
  const officePollerSrc = extractOfficeFallbackPoller(APP_JS_SRC);
  const stopFgSrc = extractBalancedBlock(APP_JS_SRC, "function stopForegroundFallbackPollers(");
  const stopAllSrc = extractBalancedBlock(APP_JS_SRC, "function stopAllFallbackPollers(");
  const syncFallbackSrc = extractBalancedBlock(APP_JS_SRC, "function syncFallbackPollers(");
  const handleOfficeErrSrc = extractBalancedBlock(APP_JS_SRC, "function handleOfficePollingError(");
  const mergeDeltaSrc = extractBalancedBlock(APP_JS_SRC, "function mergeOfficeDeltaIntoState(");
  const updateDelivSrc = extractBalancedBlock(APP_JS_SRC, "function updateCurrentDeliverablesFromSnap(");
  const applyOfficeSrc = extractBalancedBlock(APP_JS_SRC, "function applyOfficeStatusSnapshot(");
  const ensureOfficeSrc = extractBalancedBlock(APP_JS_SRC, "function ensureOfficePolling(");

  const stubPoller = () => ({ start() {}, stop() {}, isRunning() { return false; } });

  const renderCalls = [];
  const errorRenderCalls = [];
  const toasts = [];
  const resyncCalls = [];
  const fullFetchCalls = [];
  const deliverableTabCalls = [];
  const btnRunTeam = { disabled: true };
  const teamActivityFeed = { innerHTML: "" };

  const sandbox = {
    console: { warn: () => {}, error: () => {}, log: () => {} },
    API_BASE: "http://127.0.0.1:8765",
    AbortController,
    Promise,
    Map,
    Set,
    Math,
    Number,
    Boolean,
    String,
    Object,
    Array,
    JSON,
    encodeURIComponent,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    fetch: fetchImpl,
    isAppWindowHidden: () => hidden,
    checkServerHealth: async () => true,
    _bridgeHooks: {
      checkServerHealth: async () => true,
    },
    _lifecycleHooks: {
      getActiveOfficeSubscription: () => sandbox._activeOfficeSubscription,
      applyOfficeStatusSnapshot: (...args) => sandbox.applyOfficeStatusSnapshot(...args),
      handleOfficePollingError: (...args) => sandbox.handleOfficePollingError(...args),
      isSoftwareUpdateActive: () => Boolean(sandbox._isSoftwareUpdateActive),
    },
    document: { getElementById: () => null },
    window: {},
    _healthFallbackPoller: stubPoller(),
    _memoryFallbackPoller: stubPoller(),
    _updateFallbackPoller: stubPoller(),
    _coworkFallbackPoller: stubPoller(),
    _sseConnected: sseConnectedInitial,
    _isSoftwareUpdateActive: false,
    _trackedSoloCoworkTasks: new Map(),
    _activeOfficeSubscription: null,
    _activeOfficeRunId: "",
    _lastOfficeState: null,
    _lastOfficeSeq: 0,
    _lastOfficeRunId: "",
    _lastOfficeRevisions: {},
    _lastOfficeControlSnapshot: null,
    currentDeliverables: {},
    activeProjectPath: "",
    btnRunTeam,
    teamActivityFeed,
    scheduleVirtualOfficeRender: (opts) => renderCalls.push(opts),
    renderPanelErrorState: (container, opts) => errorRenderCalls.push({ container, opts }),
    showToast: (msg, type) => toasts.push({ msg, type }),
    triggerOfficeResync: (runId) => resyncCalls.push(runId),
    fetchOfficeStatusOnce: async (runId) => {
      fullFetchCalls.push(runId);
      return null;
    },
    isVirtualOfficeVisible: () => true,
    renderDeliverableTab: (tab) => deliverableTabCalls.push(tab),
    loadCoworkData: () => {},
    callIfLoaded: (_mod, fn, ...args) => {
      if (typeof sandbox[fn] === "function") return sandbox[fn](...args);
      return undefined;
    },
    getLoadedFeatureModule: () => sandbox,
  };
  sandbox.window = sandbox;
  sandbox.uiState = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(
    `
    ${bridgeStoreSrc}
    ${fetchBridgeSrc}
    ${pollerSrc}
    ${officePollerSrc}
    ${stopFgSrc}
    ${stopAllSrc}
    ${syncFallbackSrc}
    ${handleOfficeErrSrc}
    ${mergeDeltaSrc}
    ${updateDelivSrc}
    ${applyOfficeSrc}
    ${ensureOfficeSrc}
    window._officeFallbackPoller = _officeFallbackPoller;
    window.syncFallbackPollers = syncFallbackPollers;
    window.ensureOfficePolling = ensureOfficePolling;
    window.applyOfficeStatusSnapshot = applyOfficeStatusSnapshot;
    window.handleOfficePollingError = handleOfficePollingError;
    window.getOfficeRuntimeState = () => ({
      sseConnected: _sseConnected,
      activeOfficeSubscription: _activeOfficeSubscription,
      activeOfficeRunId: _activeOfficeRunId,
      lastOfficeState: _lastOfficeState,
      lastOfficeControlSnapshot: _lastOfficeControlSnapshot,
      lastOfficeSeq: _lastOfficeSeq,
    });
    window.setSseConnected = (v) => { _sseConnected = Boolean(v); };
    `,
    sandbox
  );

  return {
    sandbox,
    clock,
    btnRunTeam,
    renderCalls,
    errorRenderCalls,
    toasts,
    resyncCalls,
    fullFetchCalls,
    deliverableTabCalls,
    setHidden: (val) => { hidden = Boolean(val); },
  };
}

// ============================================================================
// Behavioral & Negative-Control Test Cases
// ============================================================================

async function testPoller403And404ImmediateStop() {
  for (const statusCode of [403, 404]) {
    let fetchCalls = 0;
    const errors = [];
    let tickCalls = 0;

    const { sandbox, clock } = buildCoreSandbox({
      fetchImpl: async () => {
        fetchCalls += 1;
        return {
          ok: false,
          status: statusCode,
          json: async () => ({ error: `HTTP ${statusCode}` }),
        };
      },
    });

    const poller = sandbox.createBoundedPoller({
      url: "/api/team/status?run_id=run_neg",
      intervalMs: 500,
      maxConsecutiveFailures: 5,
      onTick: () => { tickCalls += 1; },
      onError: (err) => { errors.push(err); },
    });

    assert.equal(poller.isRunning(), true);
    await clock.advanceBy(500);

    assert.equal(fetchCalls, 1, `HTTP ${statusCode} must stop after attempt 1`);
    assert.equal(tickCalls, 0, `HTTP ${statusCode} must not invoke onTick`);
    assert.equal(errors.length, 1, `HTTP ${statusCode} must invoke onError once`);
    assert.equal(errors[0].fatal, true);
    assert.equal(errors[0].status, statusCode);
    assert.equal(errors[0].consecutiveFailures, 1);
    assert.equal(poller.isRunning(), false, `Poller must not remain running after HTTP ${statusCode}`);
    assert.equal(clock.getPendingCount(), 0, `No retry timer may be scheduled after HTTP ${statusCode}`);

    // Advancing clock further must NOT trigger any additional requests
    await clock.advanceBy(30000);
    assert.equal(fetchCalls, 1, `No further requests allowed after HTTP ${statusCode} stop`);
  }
}

async function testPoller5ConsecutiveFailuresWithBackoffCap() {
  let fetchCalls = 0;
  const errors = [];
  let tickCalls = 0;

  const { sandbox, clock } = buildCoreSandbox({
    fetchImpl: async () => {
      fetchCalls += 1;
      return {
        ok: false,
        status: 500,
        json: async () => ({ error: "server exploded" }),
      };
    },
  });

  const poller = sandbox.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 1000,
    maxConsecutiveFailures: 5,
    backoffMultiplier: 2,
    maxIntervalMs: 5000,
    timeoutMs: 8000,
    onTick: () => { tickCalls += 1; },
    onError: (err) => { errors.push(err); },
  });

  // Track delays: initial 1000, after fail 1 -> 2000, fail 2 -> 4000, fail 3 -> 5000 (capped), fail 4 -> 5000 (capped), fail 5 -> stop!
  // Note: fetchBridgeJson also schedules a timeout timer of 8000ms per call, which is cleared on response.
  // Filter out the 8000ms fetch timeout timers to inspect poller backoff delays cleanly.
  await clock.advanceBy(1000); // Attempt 1 (fails -> schedules 2000)
  assert.equal(fetchCalls, 1);
  assert.equal(poller.isRunning(), true);
  assert.equal(errors.length, 0);

  await clock.advanceBy(2000); // Attempt 2 (fails -> schedules 4000)
  assert.equal(fetchCalls, 2);
  assert.equal(poller.isRunning(), true);

  await clock.advanceBy(4000); // Attempt 3 (fails -> schedules 5000 capped from 8000)
  assert.equal(fetchCalls, 3);
  assert.equal(poller.isRunning(), true);

  await clock.advanceBy(4999); // Not yet 5000ms
  assert.equal(fetchCalls, 3, "Backoff cap delay must not fire early");
  await clock.advanceBy(1); // Attempt 4 at +5000ms (fails -> schedules 5000 capped)
  assert.equal(fetchCalls, 4);
  assert.equal(poller.isRunning(), true);

  await clock.advanceBy(5000); // Attempt 5 (fails -> reaches maxConsecutiveFailures=5 -> stops!)
  assert.equal(fetchCalls, 5);
  assert.equal(tickCalls, 0);
  assert.equal(poller.isRunning(), false);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].fatal, true);
  assert.equal(errors[0].status, 500);
  assert.equal(errors[0].consecutiveFailures, 5);
  assert.equal(clock.getPendingCount(), 0, "Zero timers may remain after 5 consecutive failures");

  const pollerDelays = clock.getScheduledDelays().filter((d) => d !== 8000);
  assert.deepEqual(
    pollerDelays,
    [1000, 2000, 4000, 5000, 5000],
    `Expected capped exponential backoff delays [1000, 2000, 4000, 5000, 5000], got ${JSON.stringify(pollerDelays)}`
  );

  // Advancing further must not fire a 6th request
  await clock.advanceBy(60000);
  assert.equal(fetchCalls, 5);

  // Positive control: a successful tick resets consecutiveFailures back to 0
  let callNum = 0;
  const resetErrors = [];
  const { sandbox: sb2, clock: clk2 } = buildCoreSandbox({
    fetchImpl: async () => {
      callNum += 1;
      if (callNum === 3) {
        return { ok: true, status: 200, json: async () => ({ success: true }) };
      }
      return { ok: false, status: 503, json: async () => ({ error: "transient" }) };
    },
  });
  const poller2 = sb2.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 1000,
    maxConsecutiveFailures: 3,
    backoffMultiplier: 2,
    maxIntervalMs: 5000,
    onError: (e) => resetErrors.push(e),
  });
  await clk2.advanceBy(1000); // fail 1 -> +2000
  await clk2.advanceBy(2000); // fail 2 -> +4000
  await clk2.advanceBy(4000); // success 3 -> resets failures -> +1000
  assert.equal(callNum, 3);
  assert.equal(poller2.isRunning(), true);
  await clk2.advanceBy(1000); // fail 1 after reset -> +2000 (still running!)
  assert.equal(callNum, 4);
  assert.equal(poller2.isRunning(), true);
  assert.equal(resetErrors.length, 0);
  poller2.stop();
}

async function testPollerNoOverlappingRequests() {
  let inFlightNow = 0;
  let maxConcurrent = 0;
  let fetchCalls = 0;
  const resolvers = [];
  const tickResolvers = [];

  const { sandbox, clock } = buildCoreSandbox({
    fetchImpl: () => {
      fetchCalls += 1;
      inFlightNow += 1;
      if (inFlightNow > maxConcurrent) maxConcurrent = inFlightNow;
      return new Promise((resolve) => {
        resolvers.push(() => {
          inFlightNow -= 1;
          resolve({ ok: true, status: 200, json: async () => ({ ok: true }) });
        });
      });
    },
  });

  const poller = sandbox.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 500,
    timeoutMs: 30000,
    onTick: () => new Promise((resolve) => {
      tickResolvers.push(() => resolve(false));
    }),
  });

  await clock.advanceBy(500);
  assert.equal(fetchCalls, 1);
  assert.equal(poller.isInFlight(), true);

  // Advance 5x intervalMs while request #1 is still pending -> MUST NOT overlap!
  await clock.advanceBy(2500);
  assert.equal(fetchCalls, 1, "Must not start a second request while first fetch is in-flight");
  assert.equal(maxConcurrent, 1);

  // Resolve fetch #1, but keep async onTick #1 pending -> STILL must not start request #2!
  resolvers.shift()();
  await clock.flushMicrotasks();
  assert.equal(poller.isInFlight(), false);
  await clock.advanceBy(2000);
  assert.equal(fetchCalls, 1, "Must not schedule next request until async onTick settles");

  // Resolve onTick #1 -> schedules request #2 after intervalMs (500ms)
  tickResolvers.shift()();
  await clock.flushMicrotasks();
  await clock.advanceBy(499);
  assert.equal(fetchCalls, 1);
  await clock.advanceBy(1);
  assert.equal(fetchCalls, 2);
  assert.equal(maxConcurrent, 1);

  poller.stop();
}

async function testPollerStoppedAndHiddenWindowCancellation() {
  // 1. Stop while waiting before first tick
  let fetchCalls1 = 0;
  const { sandbox: sb1, clock: clk1 } = buildCoreSandbox({
    fetchImpl: async () => {
      fetchCalls1 += 1;
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
  });
  const p1 = sb1.createBoundedPoller({ url: "/api/team/status", intervalMs: 500 });
  p1.stop();
  assert.equal(p1.isRunning(), false);
  assert.equal(clk1.getPendingCount(), 0);
  await clk1.advanceBy(5000);
  assert.equal(fetchCalls1, 0, "Stopped poller must never fire pending timer");

  // 2. Stop while fetch is in-flight -> aborts AbortSignal immediately, suppresses onTick/onError
  let observedSignal = null;
  let abortFired = false;
  let tickCount2 = 0;
  let errCount2 = 0;
  const { sandbox: sb2, clock: clk2 } = buildCoreSandbox({
    fetchImpl: (_url, opts) => new Promise((_resolve, reject) => {
      observedSignal = opts && opts.signal;
      if (observedSignal) {
        observedSignal.addEventListener("abort", () => {
          abortFired = true;
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        }, { once: true });
      }
    }),
  });
  const p2 = sb2.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 500,
    timeoutMs: 10000,
    onTick: () => { tickCount2 += 1; },
    onError: () => { errCount2 += 1; },
  });
  await clk2.advanceBy(500);
  assert.equal(p2.isInFlight(), true);
  assert.ok(observedSignal, "fetchBridgeJson must pass an AbortSignal to fetch");
  assert.equal(observedSignal.aborted, false);

  p2.stop();
  await clk2.flushMicrotasks();
  assert.equal(abortFired, true, "stop() must abort the in-flight fetch signal");
  assert.equal(observedSignal.aborted, true);
  assert.equal(p2.isRunning(), false);
  assert.equal(p2.isInFlight(), false);
  assert.equal(tickCount2, 0, "Stopped poller must not invoke onTick");
  assert.equal(errCount2, 0, "Stopped poller must not invoke onError");
  assert.equal(clk2.getPendingCount(), 0, "Stopped poller must leave zero timers");

  // 3. Hidden-window cancellation (stopWhenHidden: true)
  let fetchCalls3 = 0;
  const { sandbox: sb3, clock: clk3, setHidden } = buildCoreSandbox({
    fetchImpl: async () => {
      fetchCalls3 += 1;
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
    hiddenInitial: false,
  });
  const p3 = sb3.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 500,
    stopWhenHidden: true,
  });
  assert.equal(p3.isRunning(), true);
  // Hide window before first tick fires -> tick cancels without making any request
  setHidden(true);
  await clk3.advanceBy(500);
  assert.equal(fetchCalls3, 0, "Hidden window must cancel poller before issuing fetch");
  assert.equal(p3.isRunning(), false);
  assert.equal(clk3.getPendingCount(), 0);

  // Starting a poller while window is already hidden must immediately stay stopped
  const p4 = sb3.createBoundedPoller({
    url: "/api/team/status",
    intervalMs: 500,
    stopWhenHidden: true,
  });
  assert.equal(p4.isRunning(), false);
  await clk3.advanceBy(5000);
  assert.equal(fetchCalls3, 0);
}

async function testStoreExactlyOncePanelReloadAfterReconnect() {
  let healthChecks = 0;
  const reloadCounts = { skills: 0, models: 0, projects: 0 };
  let resolveSkillsReload = null;

  const { sandbox, clock, elements, popoverStates } = buildCoreSandbox({
    checkServerHealthImpl: async () => {
      healthChecks += 1;
      sandbox.BridgeConnectionStore.setStatus({
        bridgeOk: true,
        ollamaOnline: true,
        status: "ready",
      });
      return true;
    },
  });

  const store = sandbox.BridgeConnectionStore;

  // Go offline and register 3 failed panels, then clear 'projects' before reconnect
  store.markOffline("Bridge unreachable");
  assert.equal(store.state, "offline");
  assert.equal(elements["server-status-text"].textContent, "Bridge Offline");
  assert.equal(elements["btn-bridge-reconnect"].classList.contains("hidden"), false);

  store.registerFailedPanel("skills", () => new Promise((resolve) => {
    reloadCounts.skills += 1;
    resolveSkillsReload = resolve;
  }));
  store.registerFailedPanel("models", () => {
    reloadCounts.models += 1;
  });
  store.registerFailedPanel("projects", () => {
    reloadCounts.projects += 1;
  });
  store.clearFailedPanel("projects");

  // Trigger manual reconnect (which calls checkServerHealth -> setStatus(offline->ready) -> reloadFailedPanelsOnce,
  // AND then reconnect() calls reloadFailedPanelsOnce() again while first reload is still in-flight!)
  const reconnectPromise = store.reconnect();
  await clock.flushMicrotasks();

  // Also fire a redundant setStatus while already online and a direct reloadFailedPanelsOnce()
  store.setStatus({ bridgeOk: true, ollamaOnline: true, status: "ready" });
  await store.reloadFailedPanelsOnce();

  assert.equal(reloadCounts.skills, 1, "skills panel must reload exactly once on reconnect");
  assert.equal(reloadCounts.models, 1, "models panel must reload exactly once on reconnect");
  assert.equal(reloadCounts.projects, 0, "cleared panel must not reload on reconnect");

  resolveSkillsReload();
  await reconnectPromise;
  await clock.flushMicrotasks();

  // Subsequent online status updates or manual reloadFailedPanelsOnce must NOT re-invoke panels
  store.setStatus({ bridgeOk: true, ollamaOnline: true, status: "ready" });
  await store.reloadFailedPanelsOnce();
  assert.equal(healthChecks, 1);
  assert.equal(reloadCounts.skills, 1, "skills must still be reloaded exactly once");
  assert.equal(reloadCounts.models, 1, "models must still be reloaded exactly once");
  assert.equal(elements["server-status-text"].textContent, "Engine Ready");
  assert.equal(elements["btn-bridge-reconnect"].classList.contains("hidden"), true);
  assert.equal(popoverStates[popoverStates.length - 1], "online");
}

async function testOfficeSseFallbackWith267And262Ui() {
  const fetchUrls = [];
  let responseQueue = [];

  const {
    sandbox,
    clock,
    btnRunTeam,
    renderCalls,
    errorRenderCalls,
    fullFetchCalls,
    deliverableTabCalls,
    setHidden,
  } = buildOfficeFallbackSandbox({
    fetchImpl: async (url) => {
      fetchUrls.push(String(url));
      const next = responseQueue.shift();
      assert.ok(next, `Unexpected fetch to ${url}`);
      return next;
    },
    hiddenInitial: false,
    sseConnectedInitial: true,
  });

  const completions = [];
  btnRunTeam.disabled = true;

  // 1. With SSE connected, ensureOfficePolling does NOT start fallback poller
  sandbox.ensureOfficePolling("run_267", "", (snap) => completions.push(snap));
  assert.equal(sandbox._officeFallbackPoller.isRunning(), false, "Fallback poller must stay idle while SSE is connected");

  // 2. Apply #267 compact delta SSE event with office_control.org_chart
  sandbox.applyOfficeStatusSnapshot({
    delta: true,
    run_id: "run_267",
    seq: 1,
    status: "RUNNING",
    overall_progress_pct: 25,
    active_role: "planner",
    roles_patch: {
      planner: { status: "WORKING", progress_pct: 50, current_task: "Drafting plan" },
    },
    office_control: {
      org_chart: { planner: { title: "Planner" }, qa_engineer: { title: "QA Engineer" } },
    },
    messages_append: [{ id: "m1", sender: "planner", content: "Plan started" }],
  });

  let rt = sandbox.getOfficeRuntimeState();
  assert.equal(rt.lastOfficeState.overall_progress_pct, 25);
  assert.equal(rt.lastOfficeControlSnapshot.org_chart.planner.title, "Planner");
  assert.equal(renderCalls.length, 1);
  assert.equal(fetchUrls.length, 0);

  // 3. SSE disconnects -> syncFallbackPollers starts bounded _officeFallbackPoller
  responseQueue = [
    {
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        run_id: "run_267",
        seq: 2,
        status: "RUNNING",
        overall_progress_pct: 60,
        active_role: "senior_developer",
        roles: {
          planner: { status: "DONE", progress_pct: 100 },
          senior_developer: { status: "WORKING", progress_pct: 60 },
        },
        office_control: {
          org_chart: { planner: { title: "Planner" }, senior_developer: { title: "Senior Dev" } },
        },
        messages: [{ id: "m1", sender: "planner", content: "Plan started" }],
      }),
    },
    {
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        run_id: "run_267",
        seq: 3,
        status: "COMPLETED",
        overall_progress_pct: 100,
        active_role: "qa_engineer",
        plan: "Final sprint plan",
        qa_verdict: "PASS",
        roles: {
          planner: { status: "DONE", progress_pct: 100 },
          senior_developer: { status: "DONE", progress_pct: 100 },
          qa_engineer: { status: "DONE", progress_pct: 100 },
        },
        messages: [{ id: "m1" }, { id: "m2" }],
      }),
    },
  ];

  sandbox.setSseConnected(false);
  sandbox.syncFallbackPollers();
  assert.equal(sandbox._officeFallbackPoller.isRunning(), true, "Fallback poller must start when SSE drops");

  // Tick 1 (850ms): RUNNING snapshot applied, org_chart preserved
  await clock.advanceBy(850);
  assert.equal(fetchUrls.length, 1);
  assert.ok(fetchUrls[0].includes("/api/team/status?run_id=run_267"));
  rt = sandbox.getOfficeRuntimeState();
  assert.equal(rt.lastOfficeState.overall_progress_pct, 60);
  assert.equal(rt.lastOfficeControlSnapshot.org_chart.senior_developer.title, "Senior Dev");
  assert.equal(sandbox._officeFallbackPoller.isRunning(), true);

  // Window hides -> syncFallbackPollers stops fallback poller cleanly
  setHidden(true);
  sandbox.syncFallbackPollers();
  assert.equal(sandbox._officeFallbackPoller.isRunning(), false, "Fallback poller must stop when window hides");
  await clock.advanceBy(5000);
  assert.equal(fetchUrls.length, 1, "No fallback fetches allowed while window is hidden");

  // Window shows -> syncFallbackPollers resumes fallback poller -> Tick 2 delivers COMPLETED
  setHidden(false);
  sandbox.syncFallbackPollers();
  assert.equal(sandbox._officeFallbackPoller.isRunning(), true);
  await clock.advanceBy(850);

  assert.equal(fetchUrls.length, 2);
  assert.equal(sandbox._officeFallbackPoller.isRunning(), false, "Fallback poller must stop on COMPLETED");
  assert.equal(btnRunTeam.disabled, false, "btnRunTeam must unlock on COMPLETED");
  assert.equal(completions.length, 1, "onComplete must fire exactly once");
  assert.equal(completions[0].status, "COMPLETED");
  assert.equal(fullFetchCalls.length, 0, "Full fallback snapshot must not trigger redundant extra full fetch");
  assert.deepEqual(deliverableTabCalls, ["plan"]);

  // 4. Negative control: 404 during SSE fallback stops immediately, unlocks btnRunTeam, and renders error card
  const failCompletions = [];
  btnRunTeam.disabled = true;
  responseQueue = [
    { ok: false, status: 404, json: async () => ({ error: "run missing" }) },
  ];
  sandbox.ensureOfficePolling("run_missing", "", (snap) => failCompletions.push(snap));
  assert.equal(sandbox._officeFallbackPoller.isRunning(), true);
  await clock.advanceBy(850);

  assert.equal(fetchUrls.length, 3, "404 in office fallback must stop on attempt 1");
  assert.equal(sandbox._officeFallbackPoller.isRunning(), false);
  assert.equal(btnRunTeam.disabled, false, "btnRunTeam must unlock after 404 fallback error");
  assert.equal(errorRenderCalls.length, 1, "Inline panel error card must be rendered on fallback error");
  assert.equal(failCompletions.length, 1);
  assert.equal(failCompletions[0].status, "FAILED");
}

const CASES = {
  poller_403_404_immediate_stop: testPoller403And404ImmediateStop,
  poller_5_consecutive_failures_backoff_cap: testPoller5ConsecutiveFailuresWithBackoffCap,
  poller_no_overlapping_requests: testPollerNoOverlappingRequests,
  poller_stopped_and_hidden_window_cancellation: testPollerStoppedAndHiddenWindowCancellation,
  store_exactly_once_panel_reload_after_reconnect: testStoreExactlyOncePanelReloadAfterReconnect,
  office_sse_fallback_with_267_262_ui: testOfficeSseFallbackWith267And262Ui,
};

async function main() {
  const args = process.argv.slice(2);
  const caseFlagIdx = args.indexOf("--case");
  const selected = caseFlagIdx !== -1 ? [args[caseFlagIdx + 1]] : Object.keys(CASES);

  for (const name of selected) {
    const fn = CASES[name];
    assert.ok(fn, `Unknown test case: ${name}`);
    await fn();
    console.log(`PASS ${name}`);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
