#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral & negative-control tests for desktop/ui/openui_host.js:
 * - Explicit slot lifecycle (`loading` -> `ready` and `loading` -> `error` -> `Retry Load` -> `ready`)
 * - Monochrome skeleton placeholder while assets are pending
 * - Error fallback card with plain message, `Retry Load` button, and single collapsed `View OpenUI Source` disclosure
 * - Hostile OpenUI DSL remains literal textContent (no innerHTML injection)
 * - Bubbling `hugur-openui-state-change` event emitted on state transitions
 */

const assert = require("node:assert/strict");
const { describe, test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const MARKDOWN_CORE_PATH = path.join(REPO_ROOT, "desktop", "ui", "markdown_core.js");
const MARKDOWN_CORE_SRC = fs.readFileSync(MARKDOWN_CORE_PATH, "utf8");
const HOST_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "openui_host.js");
const HOST_JS_SRC = fs.readFileSync(HOST_JS_PATH, "utf8");
const HUGUR_LIB_PATH = path.join(REPO_ROOT, "desktop", "openui_bundle", "src", "hugurLibrary.tsx");
const OPENUI_BUNDLE_PATH = path.join(REPO_ROOT, "desktop", "ui", "assets", "openui", "openui-bundle.min.js");
const OPENUI_THEME_CSS_PATH = path.join(REPO_ROOT, "desktop", "ui", "openui_theme.css");
const TOKENS_CSS_PATH = path.join(REPO_ROOT, "desktop", "ui", "styles", "tokens.css");

function makeFakeEl(tag) {
  const listeners = {};
  const attrs = {};
  const children = [];
  const classes = new Set();
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    isConnected: true,
    parentNode: null,
    get className() {
      return Array.from(classes).join(" ");
    },
    set className(val) {
      classes.clear();
      String(val || "")
        .split(/\s+/)
        .filter(Boolean)
        .forEach((c) => classes.add(c));
    },
    textContent: "",
    type: "",
    href: "",
    src: "",
    rel: "",
    async: false,
    children,
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    setAttribute: (k, v) => {
      if (/^on/i.test(String(k))) throw new Error(`Forbidden inline event attr: ${k}`);
      attrs[String(k)] = String(v);
    },
    removeAttribute: (k) => {
      delete attrs[String(k)];
    },
    getAttribute: (k) => (Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null),
    appendChild: (child) => {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    insertBefore: (child, ref) => {
      child.parentNode = el;
      const idx = children.indexOf(ref);
      if (idx === -1) children.push(child);
      else children.splice(idx, 0, child);
      return child;
    },
    remove: () => {
      if (el.parentNode) {
        const idx = el.parentNode.children.indexOf(el);
        if (idx !== -1) el.parentNode.children.splice(idx, 1);
        el.parentNode = null;
      }
    },
    replaceChildren: (...nodes) => {
      children.forEach((c) => {
        if (c) c.parentNode = null;
      });
      children.length = 0;
      nodes.forEach((n) => {
        if (n) {
          n.parentNode = el;
          children.push(n);
        }
      });
    },
    addEventListener: (ev, fn) => {
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    },
    removeEventListener: (ev, fn) => {
      if (!listeners[ev]) return;
      listeners[ev] = listeners[ev].filter((item) => item !== fn);
    },
    dispatchEvent: (ev) => {
      const name = typeof ev === "string" ? ev : ev.type;
      const list = (listeners[name] || []).slice();
      list.forEach((fn) => fn(ev));
      return true;
    },
    querySelector: (sel) => {
      const match = (node) => {
        if (sel.startsWith(".")) {
          return node.classList.contains(sel.slice(1));
        }
        return node.tagName.toLowerCase() === sel.toLowerCase();
      };
      for (const ch of children) {
        if (match(ch)) return ch;
        const nested = ch.querySelector(sel);
        if (nested) return nested;
      }
      return null;
    },
    querySelectorAll: (sel) => {
      const out = [];
      const walk = (node) => {
        for (const ch of node.children) {
          if (sel.startsWith(".") ? ch.classList.contains(sel.slice(1)) : ch.tagName.toLowerCase() === sel.toLowerCase()) {
            out.push(ch);
          }
          walk(ch);
        }
      };
      walk(el);
      return out;
    },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return ""; },
    set(val) { throw new Error(`Forbidden innerHTML write on <${el.tagName}>: ${val}`); },
  });
  return el;
}

class FakeCustomEvent {
  constructor(type, opts) {
    this.type = type;
    this.bubbles = Boolean(opts && opts.bubbles);
    this.detail = opts ? opts.detail : undefined;
  }
}

function loadOpenUIHost(opts = {}) {
  const head = makeFakeEl("head");
  const docEl = makeFakeEl("html");
  docEl.setAttribute("data-theme", "dark");
  const createdAssets = [];
  const doc = {
    documentElement: docEl,
    head,
    createElement: (tag) => {
      const node = makeFakeEl(tag);
      if (tag === "link" || tag === "script") {
        createdAssets.push(node);
      }
      return node;
    },
    querySelector: (sel) => head.querySelector(sel),
    querySelectorAll: () => [],
  };
  const alerts = [];
  const scheduledTimers = [];
  let nextTimerId = 1;
  const fakeSetTimeout = (fn, ms) => {
    const id = nextTimerId++;
    scheduledTimers.push({ id, fn, ms, cleared: false });
    return id;
  };
  const fakeClearTimeout = (id) => {
    const t = scheduledTimers.find((item) => item.id === id);
    if (t) t.cleared = true;
  };
  const sandbox = {
    console,
    Map,
    WeakMap,
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Error,
    Promise,
    Proxy,
    JSON,
    setTimeout: opts.useFakeTimers ? fakeSetTimeout : setTimeout,
    clearTimeout: opts.useFakeTimers ? fakeClearTimeout : clearTimeout,
    CustomEvent: FakeCustomEvent,
    document: doc,
    HugurMarkdownCore: {
      stripScriptsMarker: (dsl) => String(dsl || "").split("]]>openui:scripts")[0],
      parseHybridSegments: () => [],
      hasOpenUISegments: () => false,
    },
    HugurA11y: { announceAlert: (msg) => alerts.push(msg) },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(MARKDOWN_CORE_SRC, sandbox, { filename: MARKDOWN_CORE_PATH });
  vm.runInNewContext(HOST_JS_SRC, sandbox, { filename: HOST_JS_PATH });
  return { host: sandbox.HugurOpenUIHost, sandbox, createdAssets, alerts, head, scheduledTimers };
}

describe("desktop/ui/openui_host.js behavioral and accessibility tests", () => {
  test("OpenUI host loading skeleton, error fallback, retry recovery, timeout, and accessible Select overrides", async () => {
    let passed = 0;

  // Test 1: Pending load renders monochrome skeleton + loading state, then failure renders plain-language error fallback with Retry and collapsed source/diagnostics disclosure
  const { host, sandbox, createdAssets, alerts } = loadOpenUIHost({ useFakeTimers: true });
  const slot = makeFakeEl("div");
  const stateEvents = [];
  slot.addEventListener("hugur-openui-state-change", (ev) => {
    stateEvents.push(ev.detail && ev.detail.state);
  });

  const hostileDsl = 'root = Card(title="<img src=x onerror=alert(1)>")';
  const mountedSync = host.mountOrUpdate(slot, { response: hostileDsl, isStreaming: false });
  assert.equal(mountedSync, false, "mountOrUpdate should return false while assets are loading");
  assert.equal(host.getSlotState(slot), "loading", "Slot state must be 'loading' while pending");
  assert.equal(slot.getAttribute("aria-busy"), "true", "Slot must set aria-busy=true while loading");
  assert.ok(slot.querySelector(".hugur-openui-skeleton"), "Monochrome skeleton placeholder must be rendered while loading");

  // Trigger asset load failure
  const linkEl = createdAssets.find((a) => a.tagName === "LINK");
  const scriptEl = createdAssets.find((a) => a.tagName === "SCRIPT");
  assert.ok(linkEl && scriptEl, "Stylesheet and bundle script should be requested");
  scriptEl.dispatchEvent("error");
  linkEl.dispatchEvent("load");
  await new Promise((r) => setImmediate(r));

  assert.equal(host.getSlotState(slot), "error", "Slot state must transition to 'error' on bundle load failure");
  assert.equal(slot.getAttribute("aria-busy"), "false", "Slot must clear aria-busy on error");
  assert.ok(slot.querySelector(".hugur-openui-error-fallback"), "Error fallback card must be rendered");
  const topEl = slot.querySelector(".hugur-openui-error-top");
  assert.equal(topEl.querySelector(".hugur-openui-error-code"), null, "ERR_* badge must not appear in card header");
  const descEl = slot.querySelector(".hugur-openui-error-desc");
  assert.ok(descEl && !descEl.textContent.includes("OpenUI bundle"), "Header copy must not expose internal OpenUI bundle jargon");
  const retryBtn = slot.querySelector(".hugur-openui-retry-btn");
  assert.ok(retryBtn && retryBtn.textContent === "Retry", "Retry button must be present");
  const detailsEls = slot.querySelectorAll("details");
  assert.equal(detailsEls.length, 1, "Fallback must contain exactly one collapsed source disclosure");
  assert.ok(!detailsEls[0].open && !detailsEls[0].getAttribute("open"), "Source disclosure must start collapsed");
  const diagCode = detailsEls[0].querySelector(".hugur-openui-error-code");
  assert.ok(diagCode && diagCode.textContent === "ERR_BUNDLE_LOAD", "Diagnostic code must be inside collapsed disclosure");
  const preEl = slot.querySelector("pre");
  assert.ok(preEl && preEl.textContent === hostileDsl, "Hostile DSL must remain literal textContent");
  assert.ok(alerts.length >= 1, "Screen reader alert must be announced on fallback");
  passed += 1;
  console.log("ok - OpenUI slot renders loading skeleton, transitions to plain-language error fallback with Retry + collapsed diagnostics, and preserves hostile DSL as textContent");

  // Test 2: Clicking Retry transitions back to loading, then mounts React and transitions to ready
  let renderedElements = 0;
  retryBtn.dispatchEvent("click");
  assert.equal(host.getSlotState(slot), "loading", "Clicking Retry must transition slot back to loading");
  assert.ok(slot.querySelector(".hugur-openui-skeleton"), "Clicking Retry must display skeleton loader");

  const retryScript = createdAssets.filter((a) => a.tagName === "SCRIPT").pop();
  assert.ok(retryScript && retryScript !== scriptEl, "Retry must append a fresh bundle script");
  sandbox.__HugurOpenUI = {
    React: { createElement: (type, props, ...children) => ({ type, props, children }) },
    Renderer: function Renderer() {},
    ErrorBoundary: function ErrorBoundary() {},
    ThemeProvider: function ThemeProvider() {},
    hugurFullLibrary: {},
    createRoot: () => ({
      render: () => { renderedElements += 1; },
      unmount: () => {},
    }),
  };
  retryScript.dispatchEvent("load");
  await new Promise((r) => setImmediate(r));

  assert.equal(host.getSlotState(slot), "ready", "Successful Retry must transition slot to ready");
  assert.equal(renderedElements, 1, "React root must render after Retry succeeds");
  assert.deepEqual(stateEvents, ["loading", "error", "loading", "ready"], "Lifecycle state events must fire in exact order");
  passed += 1;
  console.log("ok - Clicking Retry re-runs ensureLoaded and recovers slot to ready state");

  // Test 3: Stalled stylesheet or bundle script times out after 10s, removes stalled tags, shows plain-language timeout card, and Retry recovers
  {
    const env = loadOpenUIHost({ useFakeTimers: true });
    const timeoutSlot = makeFakeEl("div");
    env.host.mountOrUpdate(timeoutSlot, { response: "root = Card([])", isStreaming: false });
    assert.equal(env.host.getSlotState(timeoutSlot), "loading");
    assert.equal(env.scheduledTimers.length, 2, "Both stylesheet and bundle script must register 10s timeout timers");
    assert.ok(env.scheduledTimers.every((t) => t.ms === 10000), "Asset timeout timers must be 10000ms");

    const stalledLink = env.createdAssets.find((a) => a.tagName === "LINK");
    const stalledScript = env.createdAssets.find((a) => a.tagName === "SCRIPT");
    assert.equal(stalledLink.parentNode, env.head);
    assert.equal(stalledScript.parentNode, env.head);

    // Fire both 10s timeout callbacks
    for (const t of env.scheduledTimers) {
      if (!t.cleared) t.fn();
    }
    await new Promise((r) => setImmediate(r));

    assert.equal(stalledLink.parentNode, null, "Stalled stylesheet link must be removed from DOM on timeout");
    assert.equal(stalledScript.parentNode, null, "Stalled bundle script must be removed from DOM on timeout");
    assert.equal(env.host.getSlotState(timeoutSlot), "error");
    assert.equal(timeoutSlot.getAttribute("aria-busy"), "false");
    assert.equal(timeoutSlot.querySelector(".hugur-openui-skeleton"), null, "Loading skeleton must be cleared on timeout");
    assert.equal(timeoutSlot.querySelector(".hugur-openui-error-title").textContent, "Interactive view timed out");
    assert.equal(
      timeoutSlot.querySelector(".hugur-openui-error-desc").textContent,
      "This view took too long to load. Try loading it again or inspect the raw source below."
    );
    assert.equal(
      timeoutSlot.querySelector(".hugur-openui-error-top").querySelector(".hugur-openui-error-code"),
      null,
      "Header must not show raw ERR_BUNDLE_TIMEOUT badge"
    );
    const details = timeoutSlot.querySelector("details");
    assert.equal(details.querySelector(".hugur-openui-error-code").textContent, "ERR_BUNDLE_TIMEOUT");

    // Retry after timeout recovers cleanly
    const timeoutRetryBtn = timeoutSlot.querySelector(".hugur-openui-retry-btn");
    timeoutRetryBtn.dispatchEvent("click");
    assert.equal(env.host.getSlotState(timeoutSlot), "loading");
    const freshLink = env.createdAssets.filter((a) => a.tagName === "LINK").pop();
    const freshScript = env.createdAssets.filter((a) => a.tagName === "SCRIPT").pop();
    env.sandbox.__HugurOpenUI = {
      React: { createElement: (type, props, ...children) => ({ type, props, children }) },
      Renderer: function Renderer() {},
      ErrorBoundary: function ErrorBoundary() {},
      ThemeProvider: function ThemeProvider() {},
      hugurFullLibrary: {},
      createRoot: () => ({ render: () => {}, unmount: () => {} }),
    };
    freshLink.dispatchEvent("load");
    freshScript.dispatchEvent("load");
    await new Promise((r) => setImmediate(r));
    assert.equal(env.host.getSlotState(timeoutSlot), "ready", "Retry after timeout must recover to ready");
    passed += 1;
    console.log("ok - Stalled OpenUI assets time out after 10s, remove stalled tags, render plain-language timeout card, and recover on Retry");
  }

  // Test 3: OpenUI FormControl & Select accessibility overrides in source and compiled bundle
  const hugurLibSrc = fs.readFileSync(HUGUR_LIB_PATH, "utf8");
  assert.match(
    hugurLibSrc,
    /const AccessibleFormControl\s*=\s*defineComponent\(/,
    "hugurLibrary.tsx must define AccessibleFormControl override",
  );
  assert.match(
    hugurLibSrc,
    /const AccessibleSelect\s*=\s*defineComponent\(/,
    "hugurLibrary.tsx must define AccessibleSelect override",
  );
  assert.match(
    hugurLibSrc,
    /React\.useId\(\)/,
    "AccessibleFormControl must generate unique label IDs with React.useId()",
  );
  assert.match(
    hugurLibSrc,
    /aria-labelledby=\{hasContextLabel \? labelCtx!\.labelId : undefined\}/,
    "AccessibleSelect must wire aria-labelledby (ARIA16) from FormControl context",
  );
  assert.match(
    hugurLibSrc,
    /aria-label=\{fallbackAriaLabel\}/,
    "AccessibleSelect must fall back to aria-label (ARIA14) when standalone",
  );
  assert.match(
    hugurLibSrc,
    /override:\s*\[[\s\S]*AccessibleFormControl[\s\S]*AccessibleSelect[\s\S]*\]/,
    "hugurFullLibrary must register AccessibleFormControl and AccessibleSelect overrides",
  );
  const bundleSrc = fs.readFileSync(OPENUI_BUNDLE_PATH, "utf8");
  assert.ok(
    bundleSrc.includes("Select option") && bundleSrc.includes("aria-labelledby"),
    "Compiled openui-bundle.min.js must include AccessibleFormControl/AccessibleSelect overrides",
  );
  passed += 1;
  console.log("ok - hugurLibrary.tsx and openui-bundle.min.js include FormControl/Select accessible naming overrides");

  // Test 4: OpenUI Select trigger resting border contrast token mapping & disabled preservation
  const themeCss = fs.readFileSync(OPENUI_THEME_CSS_PATH, "utf8");
  const tokensCss = fs.readFileSync(TOKENS_CSS_PATH, "utf8");
  assert.match(
    themeCss,
    /--openui-border-default:\s*var\(--border-subtle\);/,
    "openui_theme.css must preserve --openui-border-default mapped to --border-subtle",
  );
  assert.match(
    themeCss,
    /--openui-border-interactive:\s*var\(--border-control\);/,
    "openui_theme.css must map --openui-border-interactive to --border-control",
  );
  assert.match(
    themeCss,
    /\.hugur-openui-root\s+\.openui-select-trigger\s*\{[^}]*border-color:\s*var\(--openui-border-interactive\);/s,
    "openui_theme.css must map .hugur-openui-root .openui-select-trigger border-color to --openui-border-interactive",
  );
  assert.match(
    themeCss,
    /\.hugur-openui-root\s+\.openui-select-trigger:disabled\s*\{[^}]*border-color:\s*var\(--openui-border-default\);/s,
    "openui_theme.css must preserve :disabled border-color with --openui-border-default",
  );
  assert.match(
    tokensCss,
    /--border-control:\s*#6b6b6b;/,
    "tokens.css dark theme must define --border-control: #6b6b6b",
  );
  assert.match(
    tokensCss,
    /--border-control:\s*#767676;/,
    "tokens.css light theme must define --border-control: #767676",
  );
  passed += 1;
  console.log("ok - openui_theme.css maps .openui-select-trigger border to --openui-border-interactive (--border-control) and preserves :disabled");

    assert.equal(passed, 5, "Expected all 5 OpenUI host test assertions to complete");
    console.log(`\nSUCCESS: ${passed} JavaScript OpenUI Host tests passed.`);
  });
});
