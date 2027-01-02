#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and failing negative controls for
 * desktop/ui/a11y_live.js (WCAG 2.2 SC 4.1.2 & SC 4.1.3).
 *
 * Covers:
 * - Eager live-region mounting and zero keyboard focus theft.
 * - Polite channel deduplication, whitespace normalization, and trailing-edge throttling.
 * - Assertive alert immediate delivery (independent of polite throttle) and setStatusBanner.
 * - setProgressBar value clamping, rounding, NaN fallback, aria-valuetext, and labelling.
 * - announceProgressMilestone frequency suppression (25/50/75%) and lifecycle transitions.
 * - textContent-only rendering under hostile HTML/SVG/script payloads.
 * - Failing negative controls proving throttling and hostile-text injection checks fail
 *   when the respective guards are removed.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const A11Y_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "a11y_live.js");
const A11Y_JS_SRC = fs.readFileSync(A11Y_JS_PATH, "utf8");

function createFakeDom(options = {}) {
  const allowUnsafeInnerHtmlParse = Boolean(options.allowUnsafeInnerHtmlParse);
  const byId = new Map();
  let innerHtmlWriteCount = 0;
  let injectedElementCount = 0;
  let scriptExecutionAttempts = 0;

  class FakeElement {
    constructor(tagName) {
      this.tagName = String(tagName || "div").toUpperCase();
      this._id = "";
      this.className = "";
      this.attributes = new Map();
      this.children = [];
      this.parentNode = null;
      this.isConnected = false;
      this._textContent = "";
      this.textWrites = [];
      this.focusCalls = 0;
      this._disabled = false;
      this.hidden = false;
      this.inert = false;
      this.style = {};
      const self = this;
      const classes = new Set();
      this.classList = {
        add(...names) {
          for (const n of names) classes.add(String(n));
          if (classes.has("hidden") && self.contains(doc.activeElement)) {
            doc.activeElement = body;
          }
        },
        remove(...names) {
          for (const n of names) classes.delete(String(n));
        },
        contains(name) {
          return classes.has(String(name));
        },
        toggle(name, force) {
          const key = String(name);
          const shouldAdd = force === undefined ? !classes.has(key) : Boolean(force);
          if (shouldAdd) {
            this.add(key);
          } else {
            this.remove(key);
          }
          return shouldAdd;
        },
      };
    }

    get disabled() {
      return this._disabled;
    }

    set disabled(val) {
      this._disabled = Boolean(val);
      if (this._disabled && doc.activeElement === this) {
        doc.activeElement = body;
      }
    }

    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    }

    get id() {
      return this._id;
    }

    set id(val) {
      if (this._id && byId.get(this._id) === this) {
        byId.delete(this._id);
      }
      this._id = String(val || "");
      if (this._id && this.isConnected) {
        byId.set(this._id, this);
      }
    }

    get textContent() {
      return this._textContent;
    }

    set textContent(val) {
      const str = val === null || val === undefined ? "" : String(val);
      this._textContent = str;
      this.children = [];
      this.textWrites.push({ value: str, at: clockNow() });
    }

    get innerHTML() {
      return this._textContent;
    }

    set innerHTML(val) {
      innerHtmlWriteCount += 1;
      const str = String(val || "");
      if (!allowUnsafeInnerHtmlParse) {
        throw new Error(`FORBIDDEN_INNERHTML_SINK: attempted innerHTML write: ${str}`);
      }
      this._textContent = str;
      // Simulate HTML parser turning markup tags / inline handlers into DOM nodes
      const tagMatches = str.match(/<\s*(script|img|svg|iframe|div)\b[^>]*>/gi) || [];
      for (const match of tagMatches) {
        const tag = match.match(/<\s*([a-z]+)/i)[1];
        const child = new FakeElement(tag);
        child.isConnected = this.isConnected;
        child.parentNode = this;
        this.children.push(child);
        injectedElementCount += 1;
        if (/on[a-z]+\s*=|<\s*script\b/i.test(match)) {
          scriptExecutionAttempts += 1;
        }
      }
    }

    set outerHTML(val) {
      innerHtmlWriteCount += 1;
      throw new Error(`FORBIDDEN_OUTERHTML_SINK: ${val}`);
    }

    insertAdjacentHTML(_pos, val) {
      innerHtmlWriteCount += 1;
      throw new Error(`FORBIDDEN_INSERT_ADJACENT_HTML_SINK: ${val}`);
    }

    setAttribute(name, value) {
      const key = String(name);
      const val = String(value);
      this.attributes.set(key, val);
      if (key === "id") {
        this.id = val;
      }
    }

    getAttribute(name) {
      const key = String(name);
      return this.attributes.has(key) ? this.attributes.get(key) : null;
    }

    removeAttribute(name) {
      this.attributes.delete(String(name));
    }

    hasAttribute(name) {
      return this.attributes.has(String(name));
    }

    appendChild(child) {
      child.parentNode = this;
      child.isConnected = this.isConnected;
      this.children.push(child);
      if (child._id && child.isConnected) {
        byId.set(child._id, child);
      }
      return child;
    }

    focus() {
      if (this._disabled || this.hidden || this.classList.contains("hidden")) return;
      this.focusCalls += 1;
      doc.activeElement = this;
    }
  }

  let clockNow = () => 0;

  const body = new FakeElement("body");
  body.isConnected = true;

  const focusedInput = new FakeElement("textarea");
  focusedInput.id = "chat-input";
  body.appendChild(focusedInput);

  const doc = {
    body,
    activeElement: focusedInput,
    createElement(tag) {
      return new FakeElement(tag);
    },
    getElementById(id) {
      return byId.get(String(id)) || null;
    },
    addEventListener() {},
  };

  return {
    document: doc,
    FakeElement,
    focusedInput,
    setClockNow(fn) {
      clockNow = fn;
    },
    getStats() {
      return {
        innerHtmlWriteCount,
        injectedElementCount,
        scriptExecutionAttempts,
      };
    },
  };
}

function loadA11yModule(options = {}) {
  const source = options.source || A11Y_JS_SRC;
  const dom = createFakeDom(options);
  let nowMs = 1_000_000;
  let nextTimerId = 1;
  const timers = new Map();

  dom.setClockNow(() => nowMs);

  function fakeSetTimeout(fn, delay) {
    const id = nextTimerId++;
    const ms = Math.max(0, Number(delay) || 0);
    timers.set(id, { id, fn, fireAt: nowMs + ms });
    return id;
  }

  function fakeClearTimeout(id) {
    timers.delete(id);
  }

  function advance(ms) {
    const target = nowMs + ms;
    while (true) {
      let next = null;
      for (const t of timers.values()) {
        if (t.fireAt <= target && (!next || t.fireAt < next.fireAt || (t.fireAt === next.fireAt && t.id < next.id))) {
          next = t;
        }
      }
      if (!next) break;
      timers.delete(next.id);
      nowMs = next.fireAt;
      next.fn();
    }
    nowMs = target;
  }

  class FakeDate extends Date {
    constructor(...args) {
      if (args.length === 0) {
        super(nowMs);
      } else {
        super(...args);
      }
    }
    static now() {
      return nowMs;
    }
  }

  const sandbox = {
    document: dom.document,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    Date: FakeDate,
    console,
    Math,
    Number,
    String,
    Boolean,
    Object,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(source, sandbox, { filename: "desktop/ui/a11y_live.js" });

  return {
    a11y: sandbox.HugurA11y,
    window: sandbox,
    document: dom.document,
    FakeElement: dom.FakeElement,
    focusedInput: dom.focusedInput,
    advance,
    getNow: () => nowMs,
    getStats: dom.getStats,
  };
}

function nonEmptyWrites(el) {
  return el.textWrites.filter((w) => w.value !== "").map((w) => w.value);
}

/**
 * Shared behavioral assertion for polite trailing-edge throttling.
 * Reused by both the positive test and the failing negative control.
 */
function assertPoliteBurstThrottled(env) {
  const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
  assert.ok(politeEl, "polite live region must exist");

  assert.equal(env.a11y.announceStatus("Step 1"), true);
  env.advance(35);
  assert.deepEqual(nonEmptyWrites(politeEl), ["Step 1"]);

  // Rapid burst inside the 400ms polite throttle window
  env.advance(40);
  env.a11y.announceStatus("Step 2");
  env.advance(40);
  env.a11y.announceStatus("Step 3");
  env.advance(40);
  env.a11y.announceStatus("Step 4");

  // Before the 400ms window completes, intermediate messages must NOT be flushed
  env.advance(50);
  assert.deepEqual(
    nonEmptyWrites(politeEl),
    ["Step 1"],
    "Rapid polite burst must not flush intermediate messages before throttle window expires"
  );

  // After throttle window + clear delay, ONLY the latest trailing message ("Step 4") is written
  env.advance(350);
  assert.deepEqual(
    nonEmptyWrites(politeEl),
    ["Step 1", "Step 4"],
    "Polite throttle must coalesce burst to trailing-edge message only"
  );
}

/**
 * Shared behavioral assertion for milestone announcement frequency.
 * Reused by both the positive test and the failing negative control.
 */
function assertMilestoneFrequencyBounded(env) {
  const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
  assert.equal(
    env.a11y.announceProgressMilestone("pull:llama3", { label: "Llama3", status: "started" }),
    true
  );
  // Duplicate started must be suppressed
  assert.equal(
    env.a11y.announceProgressMilestone("pull:llama3", { label: "Llama3", status: "started" }),
    false
  );
  env.advance(500);

  const triggeredPcts = [];
  for (let pct = 1; pct <= 99; pct += 1) {
    const announced = env.a11y.announceProgressMilestone("pull:llama3", {
      label: "Llama3",
      status: "progress",
      pct,
    });
    if (announced) {
      triggeredPcts.push(pct);
    }
    env.advance(500);
  }

  assert.deepEqual(
    triggeredPcts,
    [25, 50, 75],
    "Progress ticks 1..99% must announce strictly at 25%, 50%, and 75% milestones"
  );
  assert.deepEqual(nonEmptyWrites(politeEl), [
    "Llama3 started.",
    "Llama3: 25% complete.",
    "Llama3: 50% complete.",
    "Llama3: 75% complete.",
  ]);
}

/**
 * Shared behavioral assertion for textContent-only hostile text safety.
 * Reused by both the positive test and the failing negative control.
 */
function assertHostileTextSafe(env) {
  const hostilePayloads = [
    "<img src=x onerror=alert(1)>",
    "<script>window.__pwned = true;</script>",
    '"><svg/onload=eval("pwn")>',
  ];
  const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
  const assertiveEl = env.document.getElementById(env.a11y.ASSERTIVE_ID);

  for (const payload of hostilePayloads) {
    assert.equal(env.a11y.announceStatus(payload, { force: true }), true);
    env.advance(450);
    assert.equal(politeEl.textContent, payload);
    assert.equal(politeEl.children.length, 0, "Polite live region must never parse HTML children");

    assert.equal(env.a11y.announceAlert(payload, { force: true }), true);
    env.advance(50);
    assert.equal(assertiveEl.textContent, payload);
    assert.equal(assertiveEl.children.length, 0, "Assertive live region must never parse HTML children");
  }

  const stats = env.getStats();
  assert.equal(stats.innerHtmlWriteCount, 0, "a11y_live.js must never write to innerHTML");
  assert.equal(stats.injectedElementCount, 0, "Hostile payloads must never create DOM elements");
  assert.equal(stats.scriptExecutionAttempts, 0, "Hostile payloads must never trigger inline handlers");
  assert.equal(env.window.__pwned, undefined);
}

const TEST_CASES = {
  eager_regions_and_no_focus_theft() {
    const env = loadA11yModule();
    const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.a11y.ASSERTIVE_ID);

    assert.equal(env.a11y.INERT_EXEMPT_ATTR, "data-a11y-inert-exempt");
    assert.ok(politeEl, "Polite region should be eagerly mounted on load");
    assert.ok(assertiveEl, "Assertive region should be eagerly mounted on load");
    assert.equal(politeEl.getAttribute("role"), "status");
    assert.equal(politeEl.getAttribute("aria-live"), "polite");
    assert.equal(politeEl.getAttribute("aria-atomic"), "true");
    assert.equal(politeEl.getAttribute(env.a11y.INERT_EXEMPT_ATTR), "true");
    assert.equal(assertiveEl.getAttribute("role"), "alert");
    assert.equal(assertiveEl.getAttribute("aria-live"), "assertive");
    assert.equal(assertiveEl.getAttribute("aria-atomic"), "true");
    assert.equal(assertiveEl.getAttribute(env.a11y.INERT_EXEMPT_ATTR), "true");

    // ensureRegions() must restore the inert-exemption attribute if stripped externally
    politeEl.removeAttribute(env.a11y.INERT_EXEMPT_ATTR);
    assertiveEl.removeAttribute(env.a11y.INERT_EXEMPT_ATTR);
    assert.equal(env.a11y.ensureRegions(), true);
    assert.equal(politeEl.getAttribute(env.a11y.INERT_EXEMPT_ATTR), "true");
    assert.equal(assertiveEl.getAttribute(env.a11y.INERT_EXEMPT_ATTR), "true");

    assert.equal(env.document.activeElement, env.focusedInput);
    env.a11y.announceStatus("Model ready");
    env.a11y.announceAlert("Connection lost");
    env.advance(50);
    assert.equal(env.document.activeElement, env.focusedInput, "Live announcements must never steal focus");
    assert.equal(politeEl.focusCalls, 0);
    assert.equal(assertiveEl.focusCalls, 0);
  },

  polite_throttle_and_dedupe() {
    const env = loadA11yModule();
    assertPoliteBurstThrottled(env);

    const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
    // Immediate duplicate (and whitespace-normalized duplicate) inside 1500ms dedupe window is suppressed
    assert.equal(env.a11y.announceStatus("Step 4"), false);
    assert.equal(env.a11y.announceStatus("  Step   4 \n"), false);
    env.advance(100);
    assert.deepEqual(nonEmptyWrites(politeEl), ["Step 1", "Step 4"]);

    // Empty/whitespace-only message is ignored
    assert.equal(env.a11y.announceStatus("   "), false);
    assert.equal(env.a11y.announceStatus(null), false);

    // After dedupe window (>= 1500ms), identical message is accepted again
    env.advance(1500);
    assert.equal(env.a11y.announceStatus("Step 4"), true);
    env.advance(35);
    assert.deepEqual(nonEmptyWrites(politeEl), ["Step 1", "Step 4", "Step 4"]);

    // Explicit force: true bypasses dedupe window
    env.advance(450);
    assert.equal(env.a11y.announceStatus("Step 4", { force: true }), true);
    env.advance(35);
    assert.deepEqual(nonEmptyWrites(politeEl), ["Step 1", "Step 4", "Step 4", "Step 4"]);
  },

  assertive_alert_delivery() {
    const env = loadA11yModule();
    const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.a11y.ASSERTIVE_ID);

    // Put polite channel into an active throttle window
    env.a11y.announceStatus("Background sync");
    env.advance(50);
    env.a11y.announceStatus("Background sync 2");

    // Assertive alert delivers immediately without waiting for polite throttle
    assert.equal(env.a11y.announceAlert("Bridge disconnected"), true);
    env.advance(35);
    assert.deepEqual(nonEmptyWrites(assertiveEl), ["Bridge disconnected"]);

    // Identical back-to-back assertive alert within 1000ms is deduplicated
    assert.equal(env.a11y.announceAlert("Bridge disconnected"), false);

    // Distinct assertive alert delivers immediately (no polite-style throttling)
    assert.equal(env.a11y.announceAlert("Out of VRAM"), true);
    env.advance(35);
    assert.deepEqual(nonEmptyWrites(assertiveEl), ["Bridge disconnected", "Out of VRAM"]);

    // Identical alert after 1000ms dedupe window delivers again
    env.advance(1000);
    assert.equal(env.a11y.announceAlert("Out of VRAM"), true);
    env.advance(35);
    assert.deepEqual(nonEmptyWrites(assertiveEl), [
      "Bridge disconnected",
      "Out of VRAM",
      "Out of VRAM",
    ]);

    // setStatusBanner switches role/aria-live and routes announcements accurately
    const banner = env.document.createElement("div");
    env.a11y.setStatusBanner(banner, {
      isError: true,
      announce: true,
      message: "Fine-tune crashed",
    });
    assert.equal(banner.getAttribute("role"), "alert");
    assert.equal(banner.getAttribute("aria-live"), "assertive");
    assert.equal(banner.getAttribute("aria-atomic"), "true");
    env.advance(35);
    assert.equal(assertiveEl.textContent, "Fine-tune crashed");

    env.advance(500);
    env.a11y.setStatusBanner(banner, {
      isError: false,
      announce: true,
      message: "Fine-tune ready",
    });
    assert.equal(banner.getAttribute("role"), "status");
    assert.equal(banner.getAttribute("aria-live"), "polite");
    env.advance(35);
    assert.equal(politeEl.textContent, "Fine-tune ready");
  },

  progress_clamping_and_milestone_frequency() {
    const env = loadA11yModule();
    const track = env.document.createElement("div");

    // Below min clamps to 0
    assert.equal(
      env.a11y.setProgressBar(track, { value: -42, min: 0, max: 100, label: "Model download" }),
      0
    );
    assert.equal(track.getAttribute("role"), "progressbar");
    assert.equal(track.getAttribute("aria-valuemin"), "0");
    assert.equal(track.getAttribute("aria-valuemax"), "100");
    assert.equal(track.getAttribute("aria-valuenow"), "0");
    assert.equal(track.getAttribute("aria-label"), "Model download");

    // Above max clamps to 100
    assert.equal(env.a11y.setProgressBar(track, { value: 189.4 }), 100);
    assert.equal(track.getAttribute("aria-valuenow"), "100");

    // Fractional rounding + aria-valuetext
    assert.equal(
      env.a11y.setProgressBar(track, { value: 33.6, valueText: "34% (1.2 GB / 3.5 GB)" }),
      34
    );
    assert.equal(track.getAttribute("aria-valuenow"), "34");
    assert.equal(track.getAttribute("aria-valuetext"), "34% (1.2 GB / 3.5 GB)");

    // NaN / non-finite falls back to custom min; empty valueText removes aria-valuetext
    assert.equal(
      env.a11y.setProgressBar(track, {
        value: Number.NaN,
        min: 10,
        max: 90,
        valueText: "   ",
        labelledBy: "dl-title",
      }),
      10
    );
    assert.equal(track.getAttribute("aria-valuemin"), "10");
    assert.equal(track.getAttribute("aria-valuemax"), "90");
    assert.equal(track.getAttribute("aria-valuenow"), "10");
    assert.equal(track.hasAttribute("aria-valuetext"), false);
    assert.equal(track.getAttribute("aria-labelledby"), "dl-title");

    // Milestone frequency across 1..99% ticks
    assertMilestoneFrequencyBounded(env);

    // Jump from 0% straight to 80% announces only highest crossed milestone (75%)
    const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.a11y.ASSERTIVE_ID);
    env.advance(500);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "progress", pct: 80 }),
      true
    );
    env.advance(50);
    assert.equal(politeEl.textContent, "Update v2: 75% complete.");

    // Paused, verifying, completed (resets tracker), and failed (routes to assertive alert)
    env.advance(500);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "paused", pct: 80 }),
      true
    );
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "paused", pct: 80 }),
      false
    );
    env.advance(500);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "verifying", pct: 100 }),
      true
    );
    env.advance(500);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "completed" }),
      true
    );
    env.advance(50);
    assert.equal(politeEl.textContent, "Update v2 completed.");

    // Completed clears milestone state, so starting the same key again announces started
    env.advance(500);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "started" }),
      true
    );
    env.advance(50);
    assert.equal(
      env.a11y.announceProgressMilestone("update:v2", { label: "Update v2", status: "failed" }),
      true
    );
    env.advance(50);
    assert.equal(assertiveEl.textContent, "Update v2 failed.");
  },

  textcontent_only_hostile_text() {
    const env = loadA11yModule();
    assertHostileTextSafe(env);

    // Also test hostile strings in setProgressBar and announceProgressMilestone
    const track = env.document.createElement("div");
    const hostile = '<img src=x onerror="window.__pwned=1">';
    env.a11y.setProgressBar(track, { value: 50, label: hostile, valueText: hostile });
    assert.equal(track.getAttribute("aria-label"), hostile);
    assert.equal(track.getAttribute("aria-valuetext"), hostile);
    assert.equal(env.getStats().innerHtmlWriteCount, 0);
  },

  negative_control_throttling_failure() {
    // Negative control 1: removing polite throttle (DEFAULT_POLITE_THROTTLE_MS -> 0)
    // MUST cause assertPoliteBurstThrottled to fail.
    const unthrottledSrc = A11Y_JS_SRC.replace(
      "const DEFAULT_POLITE_THROTTLE_MS = 400;",
      "const DEFAULT_POLITE_THROTTLE_MS = 0;"
    );
    assert.notEqual(unthrottledSrc, A11Y_JS_SRC, "Mutation must alter throttle constant");
    const unthrottledEnv = loadA11yModule({ source: unthrottledSrc });

    assert.throws(
      () => assertPoliteBurstThrottled(unthrottledEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: unthrottled announcer was not caught by throttling assertion"
    );

    // Negative control 2: disabling milestone reached deduplication
    // MUST cause assertMilestoneFrequencyBounded to fail.
    const chattyMilestoneSrc = A11Y_JS_SRC.replace(
      "if (pct >= m && !rec.reached[m]) {",
      "if (pct >= 1) {"
    );
    assert.notEqual(chattyMilestoneSrc, A11Y_JS_SRC, "Mutation must alter milestone guard");
    const chattyEnv = loadA11yModule({ source: chattyMilestoneSrc });

    assert.throws(
      () => assertMilestoneFrequencyBounded(chattyEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: chatty per-tick milestone announcer was not caught"
    );
  },

  accessible_description_helper_and_token_preservation() {
    const env = loadA11yModule();
    const btn = env.document.createElement("button");
    btn.id = "custom-model-trigger";
    btn.setAttribute("aria-describedby", "external-hint");
    env.document.body.appendChild(btn);

    const descEl = env.window.HugurA11y.setAccessibleDescription(
      btn,
      "  Model selector.   RAM: 8.0 GB free.  "
    );
    assert.ok(descEl, "setAccessibleDescription must return the created .sr-only element");
    assert.equal(descEl.id, "custom-model-trigger-desc");
    assert.ok(String(descEl.className).includes("sr-only"), "description node must have sr-only class");
    assert.equal(descEl.textContent, "Model selector. RAM: 8.0 GB free.");
    assert.equal(
      btn.getAttribute("aria-describedby"),
      "external-hint custom-model-trigger-desc",
      "must preserve existing aria-describedby tokens"
    );

    // Updating reuses the same node and normalizes text without duplicating tokens
    const updated = env.window.HugurA11y.setAccessibleDescription(
      btn,
      "<img src=x onerror=alert(1)> Warning: Low memory"
    );
    assert.equal(updated, descEl, "subsequent update must reuse existing description element");
    assert.equal(descEl.textContent, "<img src=x onerror=alert(1)> Warning: Low memory");
    assert.equal(env.getStats().innerHtmlWriteCount, 0, "must use textContent-only writes");
    assert.equal(
      btn.getAttribute("aria-describedby"),
      "external-hint custom-model-trigger-desc"
    );

    // Clearing removes only the managed token and preserves external-hint
    env.window.HugurA11y.setAccessibleDescription(btn, "   ");
    assert.equal(descEl.textContent, "");
    assert.equal(btn.getAttribute("aria-describedby"), "external-hint");
  },

  negative_control_injection_failure() {
    // Mutate textContent write inside writeLiveText to an unsafe innerHTML sink.
    const unsafeHtmlSrc = A11Y_JS_SRC.replace(
      "el.textContent = text;",
      "el.innerHTML = text;"
    );
    assert.notEqual(unsafeHtmlSrc, A11Y_JS_SRC, "Mutation must replace textContent with innerHTML");

    // 1. Strict DOM double must throw FORBIDDEN_INNERHTML_SINK immediately on write.
    const strictEnv = loadA11yModule({ source: unsafeHtmlSrc, allowUnsafeInnerHtmlParse: false });
    assert.throws(
      () => assertHostileTextSafe(strictEnv),
      /FORBIDDEN_INNERHTML_SINK/,
      "Negative control failed: strict DOM double did not reject innerHTML sink"
    );

    // 2. Permissive HTML-parsing DOM double must fail assertHostileTextSafe on parsed children / handler execution.
    const parsingEnv = loadA11yModule({ source: unsafeHtmlSrc, allowUnsafeInnerHtmlParse: true });
    assert.throws(
      () => assertHostileTextSafe(parsingEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: hostile-text injection check did not catch innerHTML parsing"
    );
    assert.ok(
      parsingEnv.getStats().injectedElementCount > 0,
      "Permissive parser negative control should record injected DOM elements"
    );
    assert.ok(
      parsingEnv.getStats().scriptExecutionAttempts > 0,
      "Permissive parser negative control should record inline handler/script attempts"
    );
  },

  banner_focus_recovery_and_hide_helpers() {
    const env = loadA11yModule();
    const politeEl = env.document.getElementById(env.a11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.a11y.ASSERTIVE_ID);

    const banner = env.document.createElement("div");
    banner.id = "test-chat-banner";
    const dismissBtn = env.document.createElement("button");
    dismissBtn.id = "btn-test-dismiss";
    banner.appendChild(dismissBtn);
    env.document.body.appendChild(banner);

    const summaryBtn = env.document.createElement("button");
    summaryBtn.id = "btn-composer-context-summary";
    env.document.body.appendChild(summaryBtn);

    const messagesList = env.document.createElement("div");
    messagesList.id = "messages-list";
    env.document.body.appendChild(messagesList);

    // 1. Focus inside banner recovers to default #chat-input BEFORE hide & disable
    dismissBtn.focus();
    assert.equal(env.document.activeElement, dismissBtn);
    const res1 = env.a11y.hideBanner(banner, {
      fallbacks: ["#btn-composer-context-summary", "#messages-list"],
      disableControls: [dismissBtn],
      announce: "Banner dismissed.",
    });
    assert.equal(res1.hidden, true);
    assert.equal(res1.focusTarget, env.focusedInput);
    assert.equal(env.document.activeElement, env.focusedInput);
    assert.equal(banner.classList.contains("hidden"), true);
    assert.equal(dismissBtn.disabled, true);
    env.advance(35);
    assert.equal(politeEl.textContent, "Banner dismissed.");

    // 2. syncBannerVisibility(true) shows banner, re-enables control, announces without stealing focus
    const otherBtn = env.document.createElement("button");
    otherBtn.id = "btn-other";
    env.document.body.appendChild(otherBtn);
    otherBtn.focus();
    env.advance(500);
    const resShow = env.a11y.syncBannerVisibility(banner, true, {
      disableControls: [dismissBtn],
      announce: "Danger context stop.",
      severity: "danger",
    });
    assert.equal(resShow.hidden, false);
    assert.equal(resShow.announced, true);
    assert.equal(banner.classList.contains("hidden"), false);
    assert.equal(dismissBtn.disabled, false);
    assert.equal(env.document.activeElement, otherBtn, "Showing banner must not steal focus");
    env.advance(35);
    assert.equal(assertiveEl.textContent, "Danger context stop.");

    // 3. Hiding banner when focus is outside must NOT steal focus
    const resOutside = env.a11y.hideBanner(banner, {
      fallbacks: ["#btn-composer-context-summary"],
    });
    assert.equal(resOutside.focusTarget, null);
    assert.equal(env.document.activeElement, otherBtn, "Hiding unfocused banner must not steal focus");

    // 4. Fallback chain skips disabled #chat-input -> moves to #btn-composer-context-summary
    env.a11y.syncBannerVisibility(banner, true, { disableControls: [dismissBtn] });
    env.focusedInput.disabled = true;
    dismissBtn.focus();
    const resFallback1 = env.a11y.hideBanner(banner, {
      fallbacks: ["#btn-composer-context-summary", "#messages-list"],
    });
    assert.equal(resFallback1.focusTarget, summaryBtn);
    assert.equal(env.document.activeElement, summaryBtn);

    // 5. Fallback chain skips hidden summaryBtn -> moves to #messages-list and sets tabindex=-1
    env.a11y.syncBannerVisibility(banner, true, { disableControls: [dismissBtn] });
    summaryBtn.classList.add("hidden");
    dismissBtn.focus();
    const resFallback2 = env.a11y.hideBanner(banner, {
      fallbacks: ["#btn-composer-context-summary", "#messages-list"],
    });
    assert.equal(resFallback2.focusTarget, messagesList);
    assert.equal(env.document.activeElement, messagesList);
    assert.equal(messagesList.getAttribute("tabindex"), "-1");
  },

  negative_control_banner_focus_order() {
    // Mutate hideBanner so recoverBannerFocus runs AFTER banner.classList.add(hiddenClass).
    // Because hiding drops focus to document.body, recoverBannerFocus sees activeElement === body
    // and fails to restore focus to #chat-input.
    const brokenOrderSrc = A11Y_JS_SRC.replace(
      'const focusTarget = recoverBannerFocus(banner, options);\n\n    if (banner.classList && typeof banner.classList.add === "function") {\n      banner.classList.add(hiddenClass);\n    }',
      'if (banner.classList && typeof banner.classList.add === "function") {\n      banner.classList.add(hiddenClass);\n    }\n\n    const focusTarget = recoverBannerFocus(banner, options);'
    );
    assert.notEqual(brokenOrderSrc, A11Y_JS_SRC, "Mutation must reorder hideBanner focus recovery");
    const brokenEnv = loadA11yModule({ source: brokenOrderSrc });
    const banner = brokenEnv.document.createElement("div");
    banner.id = "broken-banner";
    const btn = brokenEnv.document.createElement("button");
    btn.id = "btn-broken";
    banner.appendChild(btn);
    brokenEnv.document.body.appendChild(banner);
    btn.focus();
    brokenEnv.a11y.hideBanner(banner);
    assert.equal(
      brokenEnv.document.activeElement,
      brokenEnv.document.body,
      "Negative control: hiding before focus recovery must drop activeElement to body"
    );
    assert.notEqual(brokenEnv.document.activeElement, brokenEnv.focusedInput);
  },
};

function main() {
  const args = process.argv.slice(2);
  let selected = Object.keys(TEST_CASES);
  const caseIdx = args.indexOf("--case");
  if (caseIdx !== -1 && args[caseIdx + 1]) {
    const name = args[caseIdx + 1];
    if (!Object.prototype.hasOwnProperty.call(TEST_CASES, name)) {
      console.error(`Unknown test case: ${name}`);
      process.exit(2);
    }
    selected = [name];
  }

  for (const name of selected) {
    TEST_CASES[name]();
    console.log(`PASS ${name}`);
  }
  console.log(`OK (${selected.length} test cases)`);
}

main();
