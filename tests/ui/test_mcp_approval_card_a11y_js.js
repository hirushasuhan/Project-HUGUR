#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and negative control for MCP Tool
 * Approval card (.hitl-action-card) accessibility:
 * - WCAG 2.2 SC 2.4.3 Focus Order (Technique G59): focus transfers to
 *   .hitl-action-card (or #chat-input fallback) before disabling buttons,
 *   restores to triggering button on network error if focus stayed on card,
 *   and never steals focus if the user tabbed away.
 * - WCAG 2.2 SC 2.1.1 Keyboard (Technique G202) & SC 2.4.7 Focus Visible:
 *   .hitl-args-body carries a11y-scroll-region, tabindex="0", role="region",
 *   aria-label="Tool arguments JSON", and inset focus ring in components.css.
 * - WCAG 2.2 SC 4.1.3 Status Messages (Techniques ARIA22 & ARIA19):
 *   .hitl-status-badge does not rely on a hidden aria-live node; finalizeCard
 *   announces outcomes through window.HugurA11y without duplicate speech from
 *   showToast.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { readAllUiModulesSource } = require("../_ui_module_loader.cjs");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const RENDERER_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "renderer.js");
const LIFECYCLE_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "client", "lifecycle.js");
const A11Y_LIVE_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "a11y_live.js");
const STYLES_DIR = path.join(REPO_ROOT, "desktop", "ui", "styles");

const RENDERER_SRC = fs.readFileSync(RENDERER_JS_PATH, "utf8");
const LIFECYCLE_SRC = fs.readFileSync(LIFECYCLE_JS_PATH, "utf8");
const A11Y_LIVE_SRC = fs.readFileSync(A11Y_LIVE_JS_PATH, "utf8");
const COMPONENTS_CSS_SRC = [
  "components_popups.css",
  "components.css",
  "components_overlays.css",
  "components_dock_compare.css",
]
  .map((name) => path.join(STYLES_DIR, name))
  .filter((p) => fs.existsSync(p))
  .map((p) => fs.readFileSync(p, "utf8"))
  .join("\n");
const ALL_UI_SRC = readAllUiModulesSource();

function extractBlock(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  assert.notEqual(s, -1, `Missing start marker: ${startMarker}`);
  const e = src.indexOf(endMarker, s);
  assert.notEqual(e, -1, `Missing end marker: ${endMarker}`);
  return src.slice(s, e);
}

const MARKUP_BLOCK_SRC = extractBlock(
  RENDERER_SRC,
  "const mcpResolution = extra && extra.mcp_confirmation_resolution",
  "\n  if (extra && extra.thought_graph_mermaid"
);

const HANDLER_BLOCK_SRC = extractBlock(
  RENDERER_SRC,
  'const hitlCard = body.querySelector(".hitl-action-card");',
  '\n  const statusStrip = body.querySelector(".security-status-strip[data-action-id]");'
);

const TOAST_BLOCK_SRC = extractBlock(
  LIFECYCLE_SRC,
  "// Toast Notification System",
  "\n// 1. Navigation & Global Controls"
).replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "");

const ESCAPE_HTML_SRC = extractBlock(ALL_UI_SRC, "function escapeHtml(", "\nfunction ");

class FakeClassList {
  constructor(initial = []) {
    this._set = new Set(initial);
  }
  add(...cls) {
    cls.forEach((c) => this._set.add(c));
  }
  remove(...cls) {
    cls.forEach((c) => this._set.delete(c));
  }
  contains(c) {
    return this._set.has(c);
  }
  toggle(c, force) {
    if (force === undefined) {
      if (this._set.has(c)) {
        this._set.delete(c);
        return false;
      }
      this._set.add(c);
      return true;
    }
    if (force) {
      this._set.add(c);
      return true;
    }
    this._set.delete(c);
    return false;
  }
}

class FakeElement {
  constructor(doc, tag, { id = "", classes = [], attrs = {} } = {}) {
    this._doc = doc;
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this.className = classes.join(" ");
    this.classList = new FakeClassList(classes);
    this.attributes = { ...attrs };
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.textContent = "";
    this.innerHTML = "";
    this.isConnected = true;
    this._disabled = false;
    this.focusCalls = [];
    this.style = {};
  }
  get disabled() {
    return this._disabled;
  }
  set disabled(val) {
    const next = Boolean(val);
    this._disabled = next;
    // Simulate real browser behavior: disabling the currently focused control
    // drops document.activeElement to document.body (WCAG 2.2 SC 2.4.3).
    if (next && this._doc && this._doc.activeElement === this) {
      this._doc.activeElement = this._doc.body;
    }
  }
  focus(opts) {
    if (this._disabled || !this.isConnected) return;
    this.focusCalls.push(opts || null);
    if (this._doc) {
      this._doc.activeElement = this;
    }
  }
  setAttribute(k, v) {
    this.attributes[String(k)] = String(v);
  }
  getAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this.attributes, String(k))
      ? this.attributes[String(k)]
      : null;
  }
  hasAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this.attributes, String(k));
  }
  appendChild(child) {
    child.parentNode = this;
    child.isConnected = this.isConnected;
    this.children.push(child);
    return child;
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null;
    }
    this.isConnected = false;
  }
  contains(node) {
    if (node === this) return true;
    return this.children.some((c) => c.contains(node));
  }
  addEventListener(type, fn) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }
  async click() {
    const fns = this.listeners.click || [];
    for (const fn of fns) {
      await fn({ target: this, currentTarget: this, preventDefault() {} });
    }
  }
  querySelector(selector) {
    const cls = selector.startsWith(".") ? selector.slice(1) : null;
    const walk = (node) => {
      for (const child of node.children) {
        if (cls && child.classList.contains(cls)) return child;
        if (selector.startsWith("#") && child.id === selector.slice(1)) return child;
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    return walk(this);
  }
}

function createFakeDocument() {
  const doc = {
    activeElement: null,
    body: null,
    _byId: new Map(),
    createElement(tag) {
      return new FakeElement(doc, tag);
    },
    getElementById(id) {
      return doc._byId.get(id) || null;
    },
    registerId(id, el) {
      el.id = id;
      doc._byId.set(id, el);
      return el;
    },
  };
  doc.body = new FakeElement(doc, "body");
  doc.activeElement = doc.body;
  return doc;
}

function buildApprovalCardDom(doc) {
  const body = new FakeElement(doc, "div", { classes: ["msg-body"] });
  const hitlCard = new FakeElement(doc, "div", {
    classes: ["hitl-action-card", "mt-2"],
    attrs: { role: "region", "aria-label": "MCP Tool Approval Required", tabindex: "-1" },
  });
  const statusBadge = new FakeElement(doc, "span", { classes: ["hitl-status-badge", "hidden"] });
  const detail = new FakeElement(doc, "div", { classes: ["hitl-detail"] });
  const argsToggle = new FakeElement(doc, "button", {
    classes: ["hitl-args-toggle"],
    attrs: { "aria-expanded": "true" },
  });
  const argsBody = new FakeElement(doc, "div", {
    classes: ["hitl-args-body", "a11y-scroll-region"],
    attrs: { tabindex: "0", role: "region", "aria-label": "Tool arguments JSON" },
  });
  const btnAllowOnce = new FakeElement(doc, "button", {
    classes: ["btn", "btn-approve-mcp-tool"],
  });
  const btnAllowSession = new FakeElement(doc, "button", {
    classes: ["btn", "btn-always-allow-mcp-tool"],
  });
  const btnDeny = new FakeElement(doc, "button", {
    classes: ["btn", "btn-deny-mcp-tool"],
  });

  hitlCard.appendChild(statusBadge);
  hitlCard.appendChild(detail);
  hitlCard.appendChild(argsToggle);
  hitlCard.appendChild(argsBody);
  hitlCard.appendChild(btnAllowOnce);
  hitlCard.appendChild(btnAllowSession);
  hitlCard.appendChild(btnDeny);
  body.appendChild(hitlCard);
  doc.body.appendChild(body);

  return {
    body,
    hitlCard,
    statusBadge,
    detail,
    argsToggle,
    argsBody,
    btnAllowOnce,
    btnAllowSession,
    btnDeny,
  };
}

function createHarness({ fetchImpl, useRealA11y = false } = {}) {
  const doc = createFakeDocument();
  const chatInput = doc.registerId("chat-input", new FakeElement(doc, "textarea", { id: "chat-input" }));
  const toastContainer = new FakeElement(doc, "div", { id: "toast-container" });
  doc.body.appendChild(chatInput);
  doc.body.appendChild(toastContainer);

  const announceCalls = { status: [], alert: [] };
  const win = {
    document: doc,
    HugurA11y: null,
    HugurMarkdownCore: {
      escapeHtml(value) {
        return String(value ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      },
    },
  };

  if (useRealA11y) {
    const a11yCtx = vm.createContext({
      window: win,
      document: doc,
      setTimeout,
      clearTimeout,
      Date,
    });
    vm.runInContext(A11Y_LIVE_SRC, a11yCtx);
    const origStatus = win.HugurA11y.announceStatus;
    const origAlert = win.HugurA11y.announceAlert;
    win.HugurA11y.announceStatus = (msg, opts) => {
      const res = origStatus(msg, opts);
      announceCalls.status.push({ msg, opts, res });
      return res;
    };
    win.HugurA11y.announceAlert = (msg, opts) => {
      const res = origAlert(msg, opts);
      announceCalls.alert.push({ msg, opts, res });
      return res;
    };
  } else {
    win.HugurA11y = {
      announceStatus(msg, opts) {
        announceCalls.status.push({ msg, opts });
        return true;
      },
      announceAlert(msg, opts) {
        announceCalls.alert.push({ msg, opts });
        return true;
      },
    };
  }

  const ctx = vm.createContext({
    window: win,
    document: doc,
    chatInput,
    toastContainer,
    API_BASE: "http://127.0.0.1:8765",
    SVG_ICONS: { check: "", alert: "", info: "" },
    renderAccessibleIconButtonHtml: () => "<button></button>",
    fetch: fetchImpl || (async () => ({ ok: true, status: 200, json: async () => ({ success: true, result: "OK" }) })),
    setTimeout,
    clearTimeout,
    localStorage: { getItem: () => null },
    Date,
    Math,
    JSON,
    Object,
    String,
    Boolean,
    Number,
    Map,
    Set,
  });

  vm.runInContext(`${ESCAPE_HTML_SRC}\n${TOAST_BLOCK_SRC}`, ctx);

  function mountCard(pmOverride = {}) {
    const dom = buildApprovalCardDom(doc);
    const extra = {
      pending_mcp_confirmation: {
        server: "filesystem",
        tool: "write_file",
        arguments: { path: "/tmp/very-long-argument-path-for-horizontal-scroll-testing.txt", content: "hello" },
        risk: "WRITE",
        reason: "Writes to local disk",
        ...pmOverride,
      },
    };
    ctx.body = dom.body;
    ctx.extra = extra;
    vm.runInContext(`(function () {\n${HANDLER_BLOCK_SRC}\n})();`, ctx);
    return { ...dom, extra };
  }

  function renderMarkup(pmOverride = {}) {
    ctx.html = "";
    ctx.extra = {
      pending_mcp_confirmation: {
        server: "filesystem",
        tool: "write_file",
        arguments: { path: "/tmp/test.txt" },
        risk: "WRITE",
        reason: "Writes to local disk",
        ...pmOverride,
      },
    };
    vm.runInContext(MARKUP_BLOCK_SRC, ctx);
    return ctx.html;
  }

  return { doc, chatInput, toastContainer, win, announceCalls, mountCard, renderMarkup };
}

function createDeferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function runTests() {
  // 1. Markup & CSS static/rendered checks
  {
    const { renderMarkup } = createHarness();
    const html = renderMarkup();
    assert.match(
      html,
      /<div class="hitl-action-card mt-2" role="region" aria-label="MCP Tool Approval Required" tabindex="-1">/,
      ".hitl-action-card must include tabindex=\"-1\" for programmatic focus"
    );
    assert.match(
      html,
      /<span class="hitl-status-badge hidden"><\/span>/,
      ".hitl-status-badge must NOT carry aria-live on a hidden node"
    );
    assert.ok(
      !html.includes('hitl-status-badge hidden" aria-live'),
      ".hitl-status-badge must not have aria-live attribute"
    );
    assert.match(
      html,
      /<div id="hitl-mcp-args-[^"]+" class="hitl-args-body a11y-scroll-region" tabindex="0" role="region" aria-label="Tool arguments JSON">/,
      ".hitl-args-body must include a11y-scroll-region, tabindex=\"0\", role=\"region\", and aria-label"
    );

    const utilitiesIdx = COMPONENTS_CSS_SRC.indexOf("@layer utilities");
    assert.notEqual(utilitiesIdx, -1, "components.css must define @layer utilities");
    const utilitiesSlice = COMPONENTS_CSS_SRC.slice(utilitiesIdx);
    assert.match(
      utilitiesSlice,
      /\.hitl-args-panel\s+\.hitl-args-body:focus-visible\s*\{[^}]*outline-offset:\s*-2px;/,
      "components.css @layer utilities must inset .hitl-args-panel .hitl-args-body:focus-visible outline-offset: -2px"
    );
  }

  // 2. Allow Once, Always Allow (Session), and Deny keep focus off document.body and announce once
  for (const scenario of [
    {
      name: "allow_once",
      btnKey: "btnAllowOnce",
      response: { success: true, result: "Wrote 5 bytes" },
      expectedBadge: "Allowed Once",
      expectedChannel: "status",
    },
    {
      name: "allow_session",
      btnKey: "btnAllowSession",
      response: { success: true, session_approved: true, result: "Allowed for session" },
      expectedBadge: "Allowed (Session)",
      expectedChannel: "status",
    },
    {
      name: "deny",
      btnKey: "btnDeny",
      ok: true,
      status: 200,
      response: { success: true, denied: true },
      expectedBadge: "Denied",
      expectedChannel: "status",
    },
    {
      name: "blocked_error",
      btnKey: "btnAllowOnce",
      ok: false,
      status: 403,
      response: { success: false, error: "Policy blocked write" },
      expectedBadge: "Blocked by Policy",
      expectedChannel: "alert",
    },
  ]) {
    const deferred = createDeferred();
    const harness = createHarness({ fetchImpl: () => deferred.promise });
    const card = harness.mountCard();
    const triggerBtn = card[scenario.btnKey];
    triggerBtn.focus();
    assert.equal(harness.doc.activeElement, triggerBtn);

    const clickPromise = triggerBtn.click();
    // Immediately upon click (while fetch is still pending), focus must already be on hitlCard
    assert.equal(
      harness.doc.activeElement,
      card.hitlCard,
      `[${scenario.name}] focus must move to hitlCard before buttons are disabled`
    );
    assert.notEqual(harness.doc.activeElement, harness.doc.body);
    assert.equal(
      card.hitlCard.focusCalls[0] && card.hitlCard.focusCalls[0].preventScroll,
      true,
      `[${scenario.name}] hitlCard.focus must be called with { preventScroll: true }`
    );
    assert.equal(triggerBtn.disabled, true);

    deferred.resolve({
      ok: scenario.ok !== undefined ? scenario.ok : true,
      status: scenario.status !== undefined ? scenario.status : 200,
      json: async () => scenario.response,
    });
    await clickPromise;

    assert.equal(harness.doc.activeElement, card.hitlCard);
    assert.equal(card.statusBadge.textContent, scenario.expectedBadge);
    assert.equal(card.statusBadge.classList.contains("hidden"), false);

    if (scenario.expectedChannel === "status") {
      assert.equal(
        harness.announceCalls.status.length,
        1,
        `[${scenario.name}] expected exactly 1 announceStatus call (no duplicate from showToast)`
      );
      assert.equal(harness.announceCalls.alert.length, 0);
      assert.equal(
        harness.announceCalls.status[0].opts && harness.announceCalls.status[0].opts.force,
        true,
        `[${scenario.name}] announceStatus must be called with { force: true }`
      );
    } else {
      assert.equal(
        harness.announceCalls.alert.length,
        1,
        `[${scenario.name}] expected exactly 1 announceAlert call (no duplicate from showToast)`
      );
      assert.equal(harness.announceCalls.status.length, 0);
      assert.equal(
        harness.announceCalls.alert[0].opts && harness.announceCalls.alert[0].opts.force,
        true,
        `[${scenario.name}] announceAlert must be called with { force: true }`
      );
    }

    // Visual toast should still render, without a redundant live role
    assert.equal(harness.toastContainer.children.length, 1);
    assert.equal(harness.toastContainer.children[0].hasAttribute("role"), false);
  }

  // 3. Disconnected card falls back to #chat-input
  {
    const harness = createHarness();
    const card = harness.mountCard();
    card.btnAllowOnce.focus();
    card.hitlCard.isConnected = false;

    await card.btnAllowOnce.click();
    assert.equal(
      harness.doc.activeElement,
      harness.chatInput,
      "Disconnected hitlCard must fall back to #chat-input"
    );
    assert.notEqual(harness.doc.activeElement, harness.doc.body);
  }

  // 4. Tabbing away while fetch is pending must NOT steal focus on resolve
  {
    const deferred = createDeferred();
    const harness = createHarness({ fetchImpl: () => deferred.promise });
    const card = harness.mountCard();
    const otherControl = new FakeElement(harness.doc, "button");
    harness.doc.body.appendChild(otherControl);

    card.btnAllowOnce.focus();
    const clickPromise = card.btnAllowOnce.click();
    assert.equal(harness.doc.activeElement, card.hitlCard);

    // User tabs away while request is in flight
    otherControl.focus();
    assert.equal(harness.doc.activeElement, otherControl);

    deferred.resolve({ ok: true, status: 200, json: async () => ({ success: true, result: "Done" }) });
    await clickPromise;

    assert.equal(
      harness.doc.activeElement,
      otherControl,
      "finalizeCard must not steal focus when user tabbed away during pending fetch"
    );
  }

  // 5. Network error re-enables buttons and restores focus to triggering button if focus stayed on hitlCard
  {
    const deferred = createDeferred();
    const harness = createHarness({ fetchImpl: () => deferred.promise });
    const card = harness.mountCard();

    card.btnAllowSession.focus();
    const clickPromise = card.btnAllowSession.click();
    assert.equal(harness.doc.activeElement, card.hitlCard);
    assert.equal(card.btnAllowSession.disabled, true);

    deferred.reject(new Error("Connection reset"));
    await clickPromise;

    assert.equal(card.btnAllowOnce.disabled, false);
    assert.equal(card.btnAllowSession.disabled, false);
    assert.equal(card.btnDeny.disabled, false);
    assert.equal(
      harness.doc.activeElement,
      card.btnAllowSession,
      "Network error must restore focus to triggering button when focus remained on hitlCard"
    );
    assert.equal(
      harness.announceCalls.alert.length,
      1,
      "Network error toast should announce via HugurA11y.announceAlert"
    );
  }

  // 6. Network error must NOT steal focus if user tabbed away while fetch was pending
  {
    const deferred = createDeferred();
    const harness = createHarness({ fetchImpl: () => deferred.promise });
    const card = harness.mountCard();
    const otherControl = new FakeElement(harness.doc, "button");
    harness.doc.body.appendChild(otherControl);

    card.btnDeny.focus();
    const clickPromise = card.btnDeny.click();
    otherControl.focus();

    deferred.reject(new Error("Timeout"));
    await clickPromise;

    assert.equal(card.btnDeny.disabled, false);
    assert.equal(
      harness.doc.activeElement,
      otherControl,
      "Network error must not steal focus when user tabbed away"
    );
  }

  // 7. Back-to-back identical resolutions bypass 1500ms dedupe window via { force: true }
  {
    const harness = createHarness({
      useRealA11y: true,
      fetchImpl: async () => ({ ok: true, status: 200, json: async () => ({ success: true, denied: true }) }),
    });
    const card1 = harness.mountCard();
    const card2 = harness.mountCard();

    card1.btnDeny.focus();
    await card1.btnDeny.click();
    card2.btnDeny.focus();
    await card2.btnDeny.click();

    assert.equal(harness.announceCalls.status.length, 2);
    assert.equal(harness.announceCalls.status[0].res, true);
    assert.equal(
      harness.announceCalls.status[1].res,
      true,
      "Second identical outcome must still announce via { force: true }"
    );
  }

  // 8. Negative control: disabling a focused button without focus transfer drops focus to document.body
  {
    const doc = createFakeDocument();
    const btn = new FakeElement(doc, "button");
    doc.body.appendChild(btn);
    btn.focus();
    assert.equal(doc.activeElement, btn);
    btn.disabled = true;
    assert.equal(
      doc.activeElement,
      doc.body,
      "Negative control: disabling focused button without transfer must drop activeElement to body"
    );
  }

  console.log("PASS: test_mcp_approval_card_a11y_js (all 8 test groups passed)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
