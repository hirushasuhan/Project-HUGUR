#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral tests for showToast timing and persistence
 * in desktop/ui/app.js (WCAG 2.2 SC 2.2.1 Techniques G4 and G198).
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("./_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const APP_JS_SRC = readAllUiModulesSource();

function extractFunctionSource(source, fnName) {
  const marker = `function ${fnName}(`;
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `Could not find ${marker} in ${APP_JS_PATH}`);
  const braceStart = source.indexOf("{", start);
  assert.notEqual(braceStart, -1, `Could not find opening brace for ${fnName}`);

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
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === "'") {
        inSingle = false;
      }
      continue;
    }
    if (inDouble) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inDouble = false;
      }
      continue;
    }
    if (inTemplate) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === "`") {
        inTemplate = false;
      }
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
    if (ch === "{") {
      depth += 1;
    } else if (ch === "}") {
      depth -= 1;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  assert.fail(`Unterminated function body for ${fnName}`);
}

function extractToastSystemSource(source) {
  const startMarker = "// Toast Notification System";
  const endMarker = "// 1. Navigation & Global Controls";
  const start = source.indexOf(startMarker);
  assert.notEqual(start, -1, `Could not find ${startMarker} in ${APP_JS_PATH}`);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(end, -1, `Could not find ${endMarker} after ${startMarker} in ${APP_JS_PATH}`);
  return source.slice(start, end);
}

const ACCESSIBLE_HELPER_SRC = [
  "_markSvgDecorativeHtml",
  "_assertSafeA11yAttrName",
  "renderAccessibleIconButtonHtml",
].map((name) => extractFunctionSource(APP_JS_SRC, name)).join("\n");
const SHOW_TOAST_SRC = extractToastSystemSource(APP_JS_SRC);

function createMockElement(tagName) {
  const listeners = new Map();
  const classes = new Set();
  const children = new Set();
  let removedCount = 0;

  const el = {
    tagName: String(tagName || "div").toUpperCase(),
    className: "",
    innerHTML: "",
    isConnected: false,
    _listeners: listeners,
    _children: children,
    _closeBtn: null,
    _removedCount: 0,
    _hidingAddedCount: 0,
    classList: {
      add(cls) {
        if (cls === "toast-hiding") {
          el._hidingAddedCount += 1;
        }
        classes.add(cls);
      },
      contains(cls) {
        return classes.has(cls);
      },
      remove(cls) {
        classes.delete(cls);
      },
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(type, eventObj = {}) {
      const handlers = listeners.get(type) || [];
      let defaultPrevented = false;
      let propagationStopped = false;
      const evt = Object.assign(
        {
          type,
          preventDefault() {
            defaultPrevented = true;
          },
          stopPropagation() {
            propagationStopped = true;
          },
        },
        eventObj
      );
      for (const fn of handlers) {
        fn(evt);
      }
      return { defaultPrevented, propagationStopped };
    },
    querySelector(selector) {
      if (selector === ".toast-close") {
        if (!el._closeBtn) {
          el._closeBtn = createMockElement("button");
          children.add(el._closeBtn);
        }
        return el._closeBtn;
      }
      return null;
    },
    contains(target) {
      return target === el || children.has(target);
    },
    remove() {
      el.isConnected = false;
      removedCount += 1;
      el._removedCount = removedCount;
    },
  };
  return el;
}

function createHarness(options = {}) {
  let now = 1000;
  let nextTimerId = 1;
  const timers = new Map();
  const clearedIds = [];
  const scheduledRecords = [];

  const fakeDate = {
    now() {
      return now;
    },
  };

  function fakeSetTimeout(fn, delay) {
    const id = nextTimerId++;
    const record = { id, fn, delay, runAt: now + delay, cancelled: false, fired: false };
    timers.set(id, record);
    scheduledRecords.push(record);
    return id;
  }

  function fakeClearTimeout(id) {
    clearedIds.push(id);
    const record = timers.get(id);
    if (record) {
      record.cancelled = true;
      timers.delete(id);
    }
  }

  function advanceBy(ms) {
    const target = now + ms;
    while (true) {
      let nextRecord = null;
      for (const rec of timers.values()) {
        if (rec.runAt <= target && (!nextRecord || rec.runAt < nextRecord.runAt || (rec.runAt === nextRecord.runAt && rec.id < nextRecord.id))) {
          nextRecord = rec;
        }
      }
      if (!nextRecord) break;
      now = nextRecord.runAt;
      timers.delete(nextRecord.id);
      nextRecord.fired = true;
      nextRecord.fn();
    }
    now = target;
  }

  const appendedToasts = [];
  const toastContainer = {
    appendChild(node) {
      node.isConnected = true;
      appendedToasts.push(node);
      return node;
    },
  };

  const storageMap = new Map(Object.entries(options.localStorageData || {}));
  const localStorageObj = options.throwOnStorage
    ? {
        getItem() {
          throw new Error("SecurityError: storage unavailable");
        },
      }
    : {
        getItem(key) {
          return storageMap.has(key) ? storageMap.get(key) : null;
        },
      };

  const sandbox = {
    console,
    Map,
    Set,
    Math,
    Number,
    String,
    Boolean,
    Object,
    Array,
    Date: fakeDate,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    localStorage: options.omitLocalStorage ? undefined : localStorageObj,
    toastContainer,
    document: {
      createElement(tag) {
        return createMockElement(tag);
      },
    },
    SVG_ICONS: {
      check: "<svg>check</svg>",
      alert: "<svg>alert</svg>",
      info: "<svg>info</svg>",
    },
    escapeHtml(s) {
      return String(s ?? "");
    },
  };

  vm.runInNewContext(`${ACCESSIBLE_HELPER_SRC}\n${SHOW_TOAST_SRC}`, sandbox, { filename: APP_JS_PATH });
  assert.equal(typeof sandbox.showToast, "function", "showToast must be defined");

  return {
    showToast: sandbox.showToast,
    appendedToasts,
    timers,
    clearedIds,
    scheduledRecords,
    advanceBy,
    getNow: () => now,
  };
}

function runTest(name, fn) {
  try {
    fn();
    console.log(`PASS: ${name}`);
  } catch (err) {
    console.error(`FAIL: ${name}`);
    throw err;
  }
}

// 1. Default 4000 ms auto-dismiss for info, success, and warning
runTest("info, success, and warning toasts auto-dismiss after 4000 ms by default", () => {
  for (const type of ["info", "success", "warning"]) {
    const h = createHarness();
    h.showToast(`Message for ${type}`, type);
    assert.equal(h.appendedToasts.length, 1);
    const toast = h.appendedToasts[0];
    assert.equal(h.timers.size, 1);

    h.advanceBy(3999);
    assert.equal(toast.classList.contains("toast-hiding"), false);
    assert.equal(toast._removedCount, 0);

    h.advanceBy(1);
    assert.equal(toast.classList.contains("toast-hiding"), true);
    assert.equal(toast._removedCount, 0);

    h.advanceBy(250);
    assert.equal(toast._removedCount, 1);
  }
});

// 2. Error toasts persist by default until manually dismissed
runTest("error toasts persist by default and can be dismissed manually", () => {
  const h = createHarness();
  h.showToast("API key removal failed", "error", "Error");
  assert.equal(h.appendedToasts.length, 1);
  const toast = h.appendedToasts[0];
  assert.equal(h.timers.size, 0, "error toast must not schedule auto-dismiss timer");

  h.advanceBy(60000);
  assert.equal(toast.classList.contains("toast-hiding"), false);
  assert.equal(toast._removedCount, 0);

  toast._closeBtn.dispatchEvent("click");
  assert.equal(toast.classList.contains("toast-hiding"), true);
  h.advanceBy(250);
  assert.equal(toast._removedCount, 1);
});

// 3. Explicit positive duration is honored (including on error toasts)
runTest("explicit positive durations are honored for info and error toasts", () => {
  const h = createHarness();
  h.showToast("Update ready", "success", "Update Ready", 8000);
  h.showToast("Transient error", "error", "Error", 5000);
  const [t1, t2] = h.appendedToasts;

  h.advanceBy(4999);
  assert.equal(t1.classList.contains("toast-hiding"), false);
  assert.equal(t2.classList.contains("toast-hiding"), false);

  h.advanceBy(1);
  assert.equal(t2.classList.contains("toast-hiding"), true);
  assert.equal(t1.classList.contains("toast-hiding"), false);

  h.advanceBy(3000);
  assert.equal(t1.classList.contains("toast-hiding"), true);
});

// 4. Non-positive durations disable auto-dismissal
runTest("duration <= 0 disables auto-dismissal", () => {
  for (const dur of [0, -1, -500]) {
    const h = createHarness();
    h.showToast("Sticky notice", "info", "Notice", dur);
    const toast = h.appendedToasts[0];
    assert.equal(h.timers.size, 0, `duration ${dur} must not schedule auto-dismiss timer`);
    h.advanceBy(30000);
    assert.equal(toast.classList.contains("toast-hiding"), false);
  }
});

// 5. localStorage pai_toast_auto_dismiss === "false" disables auto-dismissal
runTest('localStorage pai_toast_auto_dismiss="false" disables auto-dismissal for all toasts', () => {
  const h = createHarness({ localStorageData: { pai_toast_auto_dismiss: "false" } });
  h.showToast("Info message", "info");
  h.showToast("Explicit duration message", "success", "Title", 4500);
  assert.equal(h.timers.size, 0);

  h.advanceBy(60000);
  for (const toast of h.appendedToasts) {
    assert.equal(toast.classList.contains("toast-hiding"), false);
    assert.equal(toast._removedCount, 0);
  }
});

// 6. Restricted/throwing localStorage does not break showToast
runTest("throwing localStorage.getItem is caught safely", () => {
  const h = createHarness({ throwOnStorage: true });
  h.showToast("Safe fallback", "info");
  const toast = h.appendedToasts[0];
  assert.equal(h.timers.size, 1);
  h.advanceBy(4000);
  assert.equal(toast.classList.contains("toast-hiding"), true);
});

// 7. Hover pause and resume with remaining time
runTest("mouseenter pauses timer and mouseleave resumes with remaining time", () => {
  const h = createHarness();
  h.showToast("Hoverable toast", "info");
  const toast = h.appendedToasts[0];

  h.advanceBy(1500);
  toast.dispatchEvent("mouseenter");
  assert.equal(h.timers.size, 0, "timer must be cleared while hovered");

  // Stay hovered for 10 seconds; toast must remain visible
  h.advanceBy(10000);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  // Leave hover: remaining time should be 2500 ms
  toast.dispatchEvent("mouseleave");
  assert.equal(h.timers.size, 1);

  h.advanceBy(2499);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  h.advanceBy(1);
  assert.equal(toast.classList.contains("toast-hiding"), true);
});

// 8. Minimum resume floor (1000 ms) when paused just before expiry
runTest("pausing near expiry applies 1000 ms minimum resume floor", () => {
  const h = createHarness();
  h.showToast("Almost expired", "info");
  const toast = h.appendedToasts[0];

  // Pause at 3800 ms (only 200 ms left)
  h.advanceBy(3800);
  toast.dispatchEvent("mouseenter");
  assert.equal(h.timers.size, 0);

  // Resume: must grant at least 1000 ms instead of vanishing after 200 ms
  toast.dispatchEvent("mouseleave");
  h.advanceBy(999);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  h.advanceBy(1);
  assert.equal(toast.classList.contains("toast-hiding"), true);
});

// 9. Focus pause, internal focusout ignored, external focusout resumes
runTest("focusin pauses, internal focusout stays paused, external focusout resumes", () => {
  const h = createHarness();
  h.showToast("Focusable toast", "warning");
  const toast = h.appendedToasts[0];
  const innerChild = createMockElement("span");
  toast._children.add(innerChild);
  const outsideEl = createMockElement("button");

  h.advanceBy(1000);
  toast.dispatchEvent("focusin");
  assert.equal(h.timers.size, 0);

  // Moving focus between elements inside the toast must NOT resume
  toast.dispatchEvent("focusout", { relatedTarget: toast._closeBtn });
  assert.equal(h.timers.size, 0, "focusout to child inside toast must not resume timer");

  toast.dispatchEvent("focusout", { relatedTarget: innerChild });
  assert.equal(h.timers.size, 0, "focusout to another child inside toast must not resume timer");

  h.advanceBy(10000);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  // Moving focus outside the toast resumes with remaining 3000 ms
  toast.dispatchEvent("focusout", { relatedTarget: outsideEl });
  assert.equal(h.timers.size, 1);

  h.advanceBy(2999);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  h.advanceBy(1);
  assert.equal(toast.classList.contains("toast-hiding"), true);
});

// 10. Combined hover and focus stays paused until both clear
runTest("toast remains paused while either hovered or focused", () => {
  const h = createHarness();
  h.showToast("Hover and focus", "info");
  const toast = h.appendedToasts[0];

  h.advanceBy(1200);
  toast.dispatchEvent("mouseenter");
  toast.dispatchEvent("focusin");
  assert.equal(h.timers.size, 0);

  // Leaving hover while still focused must NOT resume
  toast.dispatchEvent("mouseleave");
  assert.equal(h.timers.size, 0);

  h.advanceBy(5000);
  assert.equal(toast.classList.contains("toast-hiding"), false);

  // Focus leaves to null (blur) -> now resumes with remaining 2800 ms
  toast.dispatchEvent("focusout", { relatedTarget: null });
  assert.equal(h.timers.size, 1);

  h.advanceBy(2799);
  assert.equal(toast.classList.contains("toast-hiding"), false);
  h.advanceBy(1);
  assert.equal(toast.classList.contains("toast-hiding"), true);
});

// 11. Escape keydown dismisses persistent and paused toasts and clears pending timers
runTest("Escape keydown dismisses persistent and active toasts and clears timers", () => {
  const h = createHarness();
  h.showToast("Persistent error", "error");
  h.showToast("Active info", "info");
  const [errToast, infoToast] = h.appendedToasts;

  const errRes = errToast.dispatchEvent("keydown", { key: "Escape" });
  assert.equal(errRes.defaultPrevented, true);
  assert.equal(errRes.propagationStopped, true);
  assert.equal(errToast.classList.contains("toast-hiding"), true);

  // Non-Escape key does not dismiss
  infoToast.dispatchEvent("keydown", { key: "Enter" });
  assert.equal(infoToast.classList.contains("toast-hiding"), false);

  // Escape dismisses active info toast and clears its auto-dismiss timer
  const activeTimerCountBefore = h.clearedIds.length;
  infoToast.dispatchEvent("keydown", { key: "Escape" });
  assert.equal(infoToast.classList.contains("toast-hiding"), true);
  assert.equal(h.clearedIds.length, activeTimerCountBefore + 1, "active auto-dismiss timer must be cleared");

  h.advanceBy(250);
  assert.equal(errToast._removedCount, 1);
  assert.equal(infoToast._removedCount, 1);
});

// 12. Idempotent dismiss() prevents duplicate removal and leaks no timers
runTest("dismiss() is idempotent across close click, Escape, and timer teardown", () => {
  const h = createHarness();
  h.showToast("Idempotent toast", "info");
  const toast = h.appendedToasts[0];
  assert.equal(h.scheduledRecords.length, 1);
  const autoTimerId = h.scheduledRecords[0].id;

  // Trigger manual click, second click, and Escape
  toast._closeBtn.dispatchEvent("click");
  toast._closeBtn.dispatchEvent("click");
  toast.dispatchEvent("keydown", { key: "Escape" });

  assert.ok(h.clearedIds.includes(autoTimerId), "auto-dismiss timer must be cleared on manual dismiss");
  assert.equal(toast._hidingAddedCount, 1, "toast-hiding class must be added only once");

  // Only one 250 ms removal timer should have been scheduled
  const removalTimers = h.scheduledRecords.filter((r) => r.delay === 250);
  assert.equal(removalTimers.length, 1, "removal timer must be scheduled only once");

  // Subsequent mouseleave/focusout after dismissal must not schedule a new timer
  toast.dispatchEvent("mouseleave");
  toast.dispatchEvent("focusout", { relatedTarget: null });
  assert.equal(h.scheduledRecords.length, 2, "no new timers may be scheduled after dismiss");

  h.advanceBy(5000);
  assert.equal(toast._removedCount, 1, "toast.remove() must be called exactly once");
});

// 13. Deduplicating a hovered toast preserves pause and resets remaining duration
runTest("deduplicating a hovered timed toast preserves hover pause and resets remaining duration", () => {
  const h = createHarness();
  h.showToast("Syncing...", "info", "Status", 4000);
  assert.equal(h.appendedToasts.length, 1);
  const toast = h.appendedToasts[0];

  h.advanceBy(2500);
  toast.dispatchEvent("mouseenter");
  assert.equal(h.timers.size, 0, "timer must be paused while hovered");

  // Duplicate toast arrives while hovered: must not add a second DOM node or restart timer
  h.showToast("Syncing...", "info", "Status", 4000);
  assert.equal(h.appendedToasts.length, 1, "duplicate toast must not append a second DOM node");
  assert.equal(h.timers.size, 0, "duplicate toast must not override active hover pause");

  // Leaving hover resumes with reset 4000 ms duration
  toast.dispatchEvent("mouseleave");
  h.advanceBy(3999);
  assert.equal(toast.classList.contains("toast-hiding"), false, "toast must stay visible for full reset duration");
  h.advanceBy(1);
  assert.equal(toast.classList.contains("toast-hiding"), true, "toast must dismiss after full reset duration");
});

// 14. Persistent error toasts remain bounded by MAX_VISIBLE_TOASTS = 3 and deduplicated
runTest("persistent error toasts are deduplicated and bounded at MAX_VISIBLE_TOASTS = 3", () => {
  const h = createHarness();
  h.showToast("Disk full", "error", "Storage");
  h.showToast("Disk full", "error", "Storage");
  assert.equal(h.appendedToasts.length, 1, "duplicate persistent error toast must be deduplicated");
  assert.equal(h.timers.size, 0, "deduplicated persistent error toast must not schedule an auto-dismiss timer");

  h.showToast("Error 2", "error", "Storage");
  h.showToast("Error 3", "error", "Storage");
  h.showToast("Error 4", "error", "Storage");
  assert.equal(h.appendedToasts[0]._removedCount, 1, "oldest persistent error must be evicted when 4th error arrives");
  assert.equal(h.appendedToasts[3].isConnected, true, "newest persistent error must remain connected");
  assert.equal(h.timers.size, 0, "persistent error toasts must remain without auto-dismiss timers");
});

console.log("ALL TOAST TIMING TESTS PASSED");
