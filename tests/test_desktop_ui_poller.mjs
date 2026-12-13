import { describe, it } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");
const POLLER_PATH = path.join(REPO_ROOT, "desktop", "ui", "poller.js");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const INDEX_HTML_PATH = path.join(REPO_ROOT, "desktop", "ui", "index.html");

/**
 * Deterministic fake-timer + mock DOM/window harness for desktop/ui/poller.js.
 */
function createPollerHarness({ initialHidden = false } = {}) {
  let now = 0;
  let nextTimerId = 1;
  const timers = new Map();

  function fakeSetTimeout(fn, delay = 0) {
    const id = nextTimerId++;
    timers.set(id, { id, fn, due: now + Math.max(0, Number(delay) || 0) });
    return id;
  }

  function fakeClearTimeout(id) {
    timers.delete(id);
  }

  async function flushMicrotasks(rounds = 6) {
    for (let i = 0; i < rounds; i++) {
      await Promise.resolve();
    }
  }

  async function advanceTime(ms) {
    const target = now + ms;
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.due <= target && (!earliest || t.due < earliest.due || (t.due === earliest.due && t.id < earliest.id))) {
          earliest = t;
        }
      }
      if (!earliest) break;
      now = earliest.due;
      timers.delete(earliest.id);
      earliest.fn();
      await flushMicrotasks();
    }
    now = target;
    await flushMicrotasks();
  }

  const docListeners = new Map();
  const winListeners = new Map();

  const mockDocument = {
    hidden: initialHidden,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn);
    },
    dispatchEvent(type) {
      for (const fn of Array.from(docListeners.get(type) || [])) {
        fn({ type });
      }
    },
  };

  const sandbox = {
    document: mockDocument,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    console,
    Date: { now: () => now },
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      winListeners.get(type)?.delete(fn);
    },
    dispatchWindowEvent(type) {
      for (const fn of Array.from(winListeners.get(type) || [])) {
        fn({ type });
      }
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  const code = fs.readFileSync(POLLER_PATH, "utf8");
  vm.runInNewContext(code, sandbox, { filename: "desktop/ui/poller.js" });

  return {
    createManagedPoller: sandbox.createManagedPoller,
    HugurPoller: sandbox.HugurPoller,
    document: mockDocument,
    setHidden(val, { dispatch = true } = {}) {
      mockDocument.hidden = Boolean(val);
      if (dispatch) {
        mockDocument.dispatchEvent("visibilitychange");
      }
    },
    dispatchFocus() {
      sandbox.dispatchWindowEvent("focus");
    },
    advanceTime,
    flushMicrotasks,
    pendingTimerCount: () => timers.size,
    now: () => now,
  };
}

describe("desktop/ui/poller.js visibility-aware single-flight poller", () => {
  it("hidden idle benchmark: 60 simulated minutes with 4 permanent pollers fires 0 HTTP requests (vs 906/hr baseline)", async () => {
    const h = createPollerHarness({ initialHidden: false });
    let statusCalls = 0;
    let memoryCalls = 0;
    let weatherCalls = 0;
    let clockTicks = 0;

    const pHealth = h.createManagedPoller({
      name: "checkServerHealth",
      intervalMs: 5000,
      hiddenIntervalMs: null,
      run: async () => { statusCalls++; },
    });
    const pMem = h.createManagedPoller({
      name: "memoryOptimizerPill",
      intervalMs: 20000,
      hiddenIntervalMs: null,
      run: async () => { memoryCalls++; },
    });
    const pWeather = h.createManagedPoller({
      name: "liveWeather",
      intervalMs: 10 * 60 * 1000,
      hiddenIntervalMs: null,
      run: async () => { weatherCalls++; },
    });
    const pClock = h.createManagedPoller({
      name: "liveClock",
      intervalMs: 1000,
      hiddenIntervalMs: null,
      run: () => { clockTicks++; },
    });

    // Hide window to system tray
    h.setHidden(true);
    assert.equal(h.pendingTimerCount(), 0, "all permanent timers should be cleared while hidden");

    // Simulate 60 minutes (3,600,000 ms) in tray mode
    await h.advanceTime(60 * 60 * 1000);

    const totalHttpHidden = statusCalls + memoryCalls + weatherCalls;
    assert.equal(totalHttpHidden, 0, "expected 0 HTTP requests during 60 hidden minutes");
    assert.equal(clockTicks, 0, "expected 0 clock DOM ticks during 60 hidden minutes");

    pHealth.stop();
    pMem.stop();
    pWeather.stop();
    pClock.stop();
  });

  it("visibility restore triggers exactly 1 immediate refresh per active poller and deduplicates follow-up focus", async () => {
    const h = createPollerHarness({ initialHidden: true });
    const events = { health: [], mem: [], weather: [], clock: [] };

    const p1 = h.createManagedPoller({
      name: "health",
      intervalMs: 5000,
      hiddenIntervalMs: null,
      run: async (ctx) => { events.health.push(ctx); },
    });
    const p2 = h.createManagedPoller({
      name: "mem",
      intervalMs: 20000,
      hiddenIntervalMs: null,
      run: async (ctx) => { events.mem.push(ctx); },
    });
    const p3 = h.createManagedPoller({
      name: "weather",
      intervalMs: 600000,
      hiddenIntervalMs: null,
      run: async (ctx) => { events.weather.push(ctx); },
    });
    const p4 = h.createManagedPoller({
      name: "clock",
      intervalMs: 1000,
      hiddenIntervalMs: null,
      run: (ctx) => { events.clock.push(ctx); },
    });

    // Advance 5 minutes while hidden — nothing should run
    await h.advanceTime(5 * 60 * 1000);
    assert.equal(events.health.length, 0);
    assert.equal(events.mem.length, 0);
    assert.equal(events.weather.length, 0);
    assert.equal(events.clock.length, 0);

    // Restore from tray: visibilitychange followed immediately by focus
    h.setHidden(false, { dispatch: true });
    h.dispatchFocus();
    await h.flushMicrotasks();

    assert.equal(events.health.length, 1);
    assert.equal(events.mem.length, 1);
    assert.equal(events.weather.length, 1);
    assert.equal(events.clock.length, 1);
    assert.equal(events.health[0].reason, "visible");
    assert.equal(events.health[0].hidden, false);

    // Subsequent visible interval tick works normally
    await h.advanceTime(5000);
    assert.equal(events.health.length, 2);
    assert.equal(events.health[1].reason, "interval");

    p1.stop();
    p2.stop();
    p3.stop();
    p4.stop();
  });

  it("window focus fallback triggers immediate refresh when visibilitychange did not fire", async () => {
    const h = createPollerHarness({ initialHidden: false });
    let count = 0;

    const p = h.createManagedPoller({
      name: "health",
      intervalMs: 5000,
      hiddenIntervalMs: null,
      run: async () => { count++; },
    });

    h.setHidden(true, { dispatch: true });
    await h.advanceTime(60000);
    assert.equal(count, 0);

    // Simulate OS/WebView restoring without firing visibilitychange, only focus
    h.setHidden(false, { dispatch: false });
    h.dispatchFocus();
    await h.flushMicrotasks();

    assert.equal(count, 1);
    p.stop();
  });

  it("slow-response overlap guard keeps max concurrent in-flight requests at 1 for 350ms and 850ms pollers with 2500ms latency", async () => {
    const h = createPollerHarness({ initialHidden: false });

    for (const intervalMs of [350, 850]) {
      const resolvers = [];
      let currentInFlight = 0;
      let maxInFlight = 0;
      let completed = 0;

      const slowPoller = h.createManagedPoller({
        name: `slow_fetch_${intervalMs}`,
        intervalMs,
        hiddenIntervalMs: 5000,
        run: () =>
          new Promise((resolve) => {
            currentInFlight++;
            if (currentInFlight > maxInFlight) maxInFlight = currentInFlight;
            resolvers.push(() => {
              currentInFlight--;
              completed++;
              resolve();
            });
          }),
      });

      // Advance past first interval tick -> 1 request starts
      await h.advanceTime(intervalMs);
      assert.equal(currentInFlight, 1);
      assert.equal(maxInFlight, 1);

      // Advance 2500ms while first request is still pending (would stack 7 requests on 350ms setInterval)
      await h.advanceTime(2500);
      assert.equal(currentInFlight, 1, `interval ${intervalMs}ms must not stack requests while in flight`);
      assert.equal(maxInFlight, 1);
      assert.equal(resolvers.length, 1);

      // Also try manual triggerNow while in flight -> must be guarded
      await slowPoller.triggerNow();
      assert.equal(maxInFlight, 1);
      assert.equal(resolvers.length, 1);

      // Complete first request -> schedules next after intervalMs
      resolvers.shift()();
      await h.flushMicrotasks();
      assert.equal(completed, 1);
      assert.equal(currentInFlight, 0);

      // Advance intervalMs -> second request starts
      await h.advanceTime(intervalMs);
      assert.equal(currentInFlight, 1);
      assert.equal(maxInFlight, 1);

      resolvers.shift()();
      await h.flushMicrotasks();
      assert.equal(completed, 2);

      slowPoller.stop();
    }
  });

  it("active job pollers throttle to hiddenIntervalMs when hidden and stop cleanly from inside run()", async () => {
    const h = createPollerHarness({ initialHidden: false });
    const ticks = [];

    const jobPoller = h.createManagedPoller({
      name: "officePoll",
      intervalMs: 850,
      hiddenIntervalMs: 5000,
      run: async (ctx) => {
        ticks.push({ t: h.now(), hidden: ctx.hidden, reason: ctx.reason });
        if (ticks.length === 3) {
          jobPoller.stop();
        }
      },
    });

    // Switch to hidden immediately
    h.setHidden(true);

    // Advance 20 seconds while hidden: should fire at 5s, 10s, 15s, then stop at 3rd tick
    await h.advanceTime(20000);
    assert.equal(ticks.length, 3);
    assert.deepEqual(
      ticks.map((x) => x.t),
      [5000, 10000, 15000]
    );
    assert.ok(ticks.every((x) => x.hidden === true));
    assert.equal(jobPoller.isRunning(), false);
    assert.equal(h.HugurPoller.getActivePollerCount(), 0);
  });

  it("stop() cancels pending timers and unregisters from visibilitychange", async () => {
    const h = createPollerHarness({ initialHidden: false });
    let runs = 0;

    const p = h.createManagedPoller({
      name: "preflight",
      intervalMs: 1500,
      hiddenIntervalMs: null,
      run: () => { runs++; },
    });

    assert.equal(h.HugurPoller.getActivePollerCount(), 1);
    p.stop();
    assert.equal(h.HugurPoller.getActivePollerCount(), 0);
    assert.equal(h.pendingTimerCount(), 0);

    // Hide and restore should not revive stopped poller
    h.setHidden(true);
    h.setHidden(false);
    await h.advanceTime(10000);
    assert.equal(runs, 0);
  });
});

describe("static audit of desktop/ui/app.js, desktop/ui/poller.js, and desktop/ui/index.html", () => {
  it("desktop/ui/app.js has 0 raw setInterval calls and routes all polling loops through createManagedPoller", () => {
    const appSrc = fs.readFileSync(APP_JS_PATH, "utf8");
    const rawSetIntervals = appSrc.match(/\bsetInterval\s*\(/g) || [];
    const managedPollers = appSrc.match(/\bcreateManagedPoller\s*\(/g) || [];

    assert.equal(rawSetIntervals.length, 0, `Expected 0 raw setInterval calls in app.js, found ${rawSetIntervals.length}`);
    assert.equal(managedPollers.length, 10, `Expected 10 createManagedPoller calls in app.js (duplicate solo Cowork poller removed, Developer tab poller migrated), found ${managedPollers.length}`);
  });

  it("desktop/ui/poller.js contains visibilitychange listener, document.hidden check, and inFlight guard", () => {
    const pollerSrc = fs.readFileSync(POLLER_PATH, "utf8");
    assert.match(pollerSrc, /addEventListener\(\s*["']visibilitychange["']/);
    assert.match(pollerSrc, /document\.hidden/);
    assert.match(pollerSrc, /\binFlight\b/);
  });

  it("desktop/ui/index.html loads poller.js before app.js", () => {
    const html = fs.readFileSync(INDEX_HTML_PATH, "utf8");
    const pollerIdx = html.indexOf('src="poller.js');
    const appIdx = html.indexOf('src="app.js');
    assert.ok(pollerIdx !== -1, "index.html must include poller.js");
    assert.ok(appIdx !== -1, "index.html must include app.js");
    assert.ok(pollerIdx < appIdx, "poller.js must be loaded before app.js");
  });
});

describe("negative-control regression checks", () => {
  it("removing document.hidden check causes hidden idle traffic to leak (>0 requests/hr)", async () => {
    const rawCode = fs.readFileSync(POLLER_PATH, "utf8");
    const mutatedCode = rawCode.replace(
      "return Boolean(typeof document !== \"undefined\" && document && document.hidden === true);",
      "return false;"
    );
    assert.notEqual(mutatedCode, rawCode, "mutation must apply cleanly");

    let now = 0;
    let nextId = 1;
    const timers = new Map();
    const sandbox = {
      document: { hidden: true, addEventListener() {} },
      setTimeout: (fn, d = 0) => { const id = nextId++; timers.set(id, { id, fn, due: now + d }); return id; },
      clearTimeout: (id) => timers.delete(id),
      addEventListener() {},
      console,
      Date: { now: () => now },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(mutatedCode, sandbox);

    let calls = 0;
    const p = sandbox.createManagedPoller({ intervalMs: 5000, hiddenIntervalMs: null, run: async () => { calls++; } });
    // Advance 60 seconds
    const target = 60000;
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.due <= target && (!earliest || t.due < earliest.due)) earliest = t;
      }
      if (!earliest) break;
      now = earliest.due;
      timers.delete(earliest.id);
      earliest.fn();
      for (let i = 0; i < 4; i++) await Promise.resolve();
    }
    p.stop();
    assert.ok(calls > 0, "negative control: disabling document.hidden check must cause background ticks to fire");
  });

  it("removing inFlight guard allows concurrent overlapping calls on manual/visibility trigger", async () => {
    const rawCode = fs.readFileSync(POLLER_PATH, "utf8");
    const mutatedCode = rawCode.replace("if (!active || inFlight) return;", "if (!active) return;");
    assert.notEqual(mutatedCode, rawCode, "mutation must apply cleanly");

    const sandbox = {
      document: { hidden: false, addEventListener() {} },
      setTimeout: () => 1,
      clearTimeout: () => {},
      addEventListener() {},
      console,
      Date: { now: () => 0 },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(mutatedCode, sandbox);

    let inFlight = 0;
    let maxInFlight = 0;
    const resolvers = [];
    const p = sandbox.createManagedPoller({
      intervalMs: 350,
      autoStart: true,
      run: () => new Promise((r) => {
        inFlight++;
        if (inFlight > maxInFlight) maxInFlight = inFlight;
        resolvers.push(() => { inFlight--; r(); });
      }),
    });

    p.triggerNow();
    p.triggerNow();
    await Promise.resolve();
    assert.ok(maxInFlight > 1, "negative control: disabling inFlight guard must allow overlapping executions");
    while (resolvers.length) resolvers.shift()();
    p.stop();
  });
});
