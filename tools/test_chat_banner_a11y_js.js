#!/usr/bin/env node
"use strict";

/**
 * Behavioral Node.js accessibility tests and negative controls for chat banners:
 * - #composer-overflow-banner (desktop/ui/modules/chat/renderer.js)
 * - #archived-chat-banner (desktop/ui/modules/chat/dag_branches.js + archiving.js)
 * - desktop/ui/index.html static ARIA contracts
 * - desktop/ui/a11y_live.js shared focus-recovery and persistent live regions
 *
 * Satisfies WCAG 2.2 SC 2.4.3 (Focus Order) and SC 4.1.3 (Status Messages).
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const A11Y_SRC = fs.readFileSync(path.join(REPO_ROOT, "desktop", "ui", "a11y_live.js"), "utf8");
const INDEX_HTML = fs.readFileSync(path.join(REPO_ROOT, "desktop", "ui", "index.html"), "utf8");
const RENDERER_SRC = fs.readFileSync(
  path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "renderer.js"),
  "utf8"
);
const DAG_SRC = fs.readFileSync(
  path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "dag_branches.js"),
  "utf8"
);
const ARCHIVING_SRC = fs.readFileSync(
  path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "archiving.js"),
  "utf8"
);
const LIFECYCLE_SRC = fs.readFileSync(
  path.join(REPO_ROOT, "desktop", "ui", "modules", "client", "lifecycle.js"),
  "utf8"
);
const INFERENCE_SRC = fs.readFileSync(
  path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "inference_params.js"),
  "utf8"
);

function extractFn(src, name) {
  const re = new RegExp(`(?:export\\s+)?(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(src);
  if (!m) throw new Error(`Missing function ${name}`);
  const start = m.index;
  let parenDepth = 0;
  let i = src.indexOf("(", start);
  for (; i < src.length; i++) {
    if (src[i] === "(") parenDepth++;
    else if (src[i] === ")") {
      parenDepth--;
      if (parenDepth === 0) break;
    }
  }
  let depth = 0;
  i = src.indexOf("{", i);
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) {
        return src.slice(start, i + 1).replace(/^export\s+/, "");
      }
    }
  }
  throw new Error(`Unclosed function ${name}`);
}

function createHarness(options = {}) {
  const includeA11y = options.includeA11y !== false;
  const rendererSrc = options.rendererSrc || RENDERER_SRC;
  const dagSrc = options.dagSrc || DAG_SRC;

  let nowMs = 2_000_000;
  let nextTimerId = 1;
  const timers = new Map();
  const byId = new Map();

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
        if (
          t.fireAt <= target &&
          (!next || t.fireAt < next.fireAt || (t.fireAt === next.fireAt && t.id < next.id))
        ) {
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
      if (args.length === 0) super(nowMs);
      else super(...args);
    }
    static now() {
      return nowMs;
    }
  }

  let doc;
  let body;

  class FakeElement {
    constructor(tagName) {
      this.tagName = String(tagName || "div").toUpperCase();
      this._id = "";
      this._classes = new Set();
      this.attributes = new Map();
      this.dataset = {};
      this.children = [];
      this.parentNode = null;
      this.isConnected = false;
      this._disabled = false;
      this.hidden = false;
      this.inert = false;
      this.style = {};
      this._textContent = "";
      this.textWrites = [];
      this.listeners = new Map();
      this.focusCalls = 0;

      this.classList = {
        add: (...names) => {
          for (const n of names) {
            if (n) this._classes.add(String(n));
          }
          if (this._classes.has("hidden") && this.contains(doc.activeElement)) {
            doc.activeElement = body;
          }
        },
        remove: (...names) => {
          for (const n of names) {
            this._classes.delete(String(n));
          }
        },
        toggle: (name, force) => {
          const n = String(name);
          const shouldAdd = force === undefined ? !this._classes.has(n) : Boolean(force);
          if (shouldAdd) this.classList.add(n);
          else this.classList.remove(n);
          return shouldAdd;
        },
        contains: (name) => this._classes.has(String(name)),
      };
    }

    get id() {
      return this._id;
    }

    set id(val) {
      if (this._id && byId.get(this._id) === this) byId.delete(this._id);
      this._id = String(val || "");
      if (this._id && this.isConnected) byId.set(this._id, this);
    }

    get className() {
      return Array.from(this._classes).join(" ");
    }

    set className(val) {
      this._classes = new Set(String(val || "").split(/\s+/).filter(Boolean));
      if (this._classes.has("hidden") && this.contains(doc.activeElement)) {
        doc.activeElement = body;
      }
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

    get textContent() {
      if (this.children.length > 0 && !this._textContent) {
        return this.children.map((c) => c.textContent).join(" ");
      }
      return this._textContent;
    }

    set textContent(val) {
      const str = val === null || val === undefined ? "" : String(val);
      this._textContent = str;
      this.textWrites.push({ value: str, at: nowMs });
    }

    setAttribute(name, value) {
      const key = String(name);
      const val = String(value);
      this.attributes.set(key, val);
      if (key === "id") this.id = val;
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
      const propagateConnect = (node, connected) => {
        node.isConnected = connected;
        if (node._id && connected) byId.set(node._id, node);
        for (const ch of node.children) propagateConnect(ch, connected);
      };
      propagateConnect(child, this.isConnected);
      this.children.push(child);
      return child;
    }

    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    }

    querySelector(selector) {
      const cls = selector.startsWith(".") ? selector.slice(1) : null;
      const id = selector.startsWith("#") ? selector.slice(1) : null;
      const walk = (node) => {
        for (const ch of node.children) {
          if (cls && ch.classList.contains(cls)) return ch;
          if (id && ch.id === id) return ch;
          const found = walk(ch);
          if (found) return found;
        }
        return null;
      };
      return walk(this);
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }

    async click() {
      const fns = this.listeners.get("click") || [];
      for (const fn of fns) {
        await fn({ target: this, currentTarget: this, stopPropagation() {}, preventDefault() {} });
      }
    }

    focus() {
      if (this.disabled || this.hidden || this.classList.contains("hidden")) return;
      this.focusCalls += 1;
      doc.activeElement = this;
    }
  }

  body = new FakeElement("body");
  body.isConnected = true;

  doc = {
    body,
    activeElement: body,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => byId.get(String(id)) || null,
    querySelector: (sel) => {
      if (sel.startsWith("#")) return byId.get(sel.slice(1)) || null;
      return body.querySelector(sel);
    },
    addEventListener() {},
  };

  function makeAttached(tag, id, classes = [], parent = body) {
    const el = new FakeElement(tag);
    if (id) el.id = id;
    for (const c of classes) el.classList.add(c);
    parent.appendChild(el);
    return el;
  }

  const chatInput = makeAttached("textarea", "chat-input");
  const messagesList = makeAttached("div", "messages-list");
  const ctxBar = makeAttached("div", "composer-context-bar");
  const ctxSummaryBtn = makeAttached("button", "btn-composer-context-summary", [], ctxBar);

  const overflowBanner = makeAttached("div", "composer-overflow-banner", ["composer-overflow-banner", "hidden"]);
  overflowBanner.setAttribute("role", "region");
  overflowBanner.setAttribute("aria-label", "Context overflow notice");
  overflowBanner.setAttribute("data-severity", "warning");
  const overflowText = makeAttached("span", "composer-overflow-banner-text", [], overflowBanner);
  const switchBtn = makeAttached("button", "btn-composer-overflow-switch-policy", [], overflowBanner);
  const openParamsBtn = makeAttached("button", "btn-composer-overflow-open-params", [], overflowBanner);
  const dismissBtn = makeAttached("button", "btn-composer-overflow-dismiss", [], overflowBanner);

  const archivedBanner = makeAttached("div", "archived-chat-banner", ["archived-chat-banner", "hidden"]);
  archivedBanner.setAttribute("role", "region");
  archivedBanner.setAttribute("aria-label", "Archived chat notice");
  const archivedCopy = makeAttached("div", "archived-chat-banner-copy-wrap", ["archived-chat-banner-copy"], archivedBanner);
  archivedCopy.textContent = "Archived Chat · Hidden from Saved Chats · Sending a reply restores this chat";
  const restoreBtn = makeAttached("button", "btn-restore-archived-chat", [], archivedBanner);

  const validPoliciesMatch = INFERENCE_SRC.match(
    /const VALID_CONTEXT_OVERFLOW_POLICIES = Object\.freeze\(\[[\s\S]*?\]\);/
  );
  assert.ok(validPoliciesMatch, "Missing VALID_CONTEXT_OVERFLOW_POLICIES");

  const toastCalls = [];
  const fetchCalls = [];
  const sessions = [
    { id: "s_active", title: "Active Chat", archived: false, ephemeral: false },
    { id: "s_arch_1", title: "Archived Alpha", archived: true, ephemeral: false },
    { id: "s_arch_2", title: "Archived Beta", archived: true, ephemeral: false },
  ];

  const sandbox = {
    document: doc,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    Date: FakeDate,
    console,
    Math,
    Number,
    String,
    Boolean,
    Object,
    Array,
    encodeURIComponent,
    API_BASE: "http://127.0.0.1:8765",
    toastContainer: null,
    activeSessionId: "s_active",
    chatSessions: sessions,
    _composerOverflowBannerEventsBound: false,
    _dismissedOverflowBannerSig: "",
    _activeOverflowBannerNextPolicy: "stop_at_limit",
    persistActiveSessionInferenceParams: (patch) => ({
      context_overflow_policy: patch.context_overflow_policy || "stop_at_limit",
    }),
    syncParamsInspectorFromSession: () => {},
    getActiveSessionObj: () => ({ id: "s_active", inferenceParams: {} }),
    setParamsInspectorOpen: () => {},
    ensureChatHistoryReady: async () => {},
    invalidateSavedChatTagsCache: () => {},
    saveChatSessions: async () => {},
    renderChatHistorySidebar: () => {},
    renderArchivedChatsModal: () => {},
    fetch: (url, init) => {
      fetchCalls.push({ url, init });
      return Promise.resolve({ ok: true });
    },
    __toastCalls: toastCalls,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  if (includeA11y) {
    vm.runInContext(A11Y_SRC, sandbox, { filename: "desktop/ui/a11y_live.js" });
  }

  const combined = [
    validPoliciesMatch[0],
    extractFn(INFERENCE_SRC, "normalizeContextOverflowPolicy"),
    extractFn(LIFECYCLE_SRC, "showToast"),
    extractFn(rendererSrc, "initComposerOverflowBannerEvents"),
    extractFn(rendererSrc, "updateComposerOverflowBanner"),
    extractFn(dagSrc, "syncArchivedChatUi"),
    extractFn(ARCHIVING_SRC, "unarchiveChatSession"),
  ].join("\n\n");

  vm.runInContext(combined, sandbox, { filename: "chat-banners-combined.js" });

  // Wire #btn-restore-archived-chat like history_db.js:L1827-L1832
  restoreBtn.addEventListener("click", async () => {
    await sandbox.ensureChatHistoryReady();
    if (sandbox.activeSessionId) {
      await sandbox.unarchiveChatSession(sandbox.activeSessionId);
    }
  });

  return {
    sandbox,
    document: doc,
    body,
    chatInput,
    messagesList,
    ctxBar,
    ctxSummaryBtn,
    overflowBanner,
    overflowText,
    switchBtn,
    openParamsBtn,
    dismissBtn,
    archivedBanner,
    restoreBtn,
    sessions,
    fetchCalls,
    advance,
    politeEl: () => (sandbox.HugurA11y ? doc.getElementById(sandbox.HugurA11y.POLITE_ID) : null),
    assertiveEl: () => (sandbox.HugurA11y ? doc.getElementById(sandbox.HugurA11y.ASSERTIVE_ID) : null),
  };
}

function nonEmptyWrites(el) {
  return el ? el.textWrites.filter((w) => w.value !== "").map((w) => w.value) : [];
}

const TEST_CASES = {
  static_html_non_live_region_semantics() {
    const archivedTag = INDEX_HTML.match(/<div[^>]+id="archived-chat-banner"[^>]*>/);
    const overflowTag = INDEX_HTML.match(/<div[^>]+id="composer-overflow-banner"[^>]*>/);
    assert.ok(archivedTag, "Missing #archived-chat-banner in index.html");
    assert.ok(overflowTag, "Missing #composer-overflow-banner in index.html");

    for (const [name, tag] of [
      ["#archived-chat-banner", archivedTag[0]],
      ["#composer-overflow-banner", overflowTag[0]],
    ]) {
      assert.ok(tag.includes('role="region"'), `${name} must use role="region"`);
      assert.ok(/aria-label="[^"]+"/.test(tag), `${name} must have a non-empty aria-label`);
      assert.ok(!tag.includes("aria-live="), `${name} must not carry aria-live on a .hidden container`);
      assert.ok(!tag.includes('role="status"'), `${name} must not carry role="status"`);
      assert.ok(!tag.includes('role="alert"'), `${name} must not carry role="alert"`);
      assert.ok(!tag.includes("aria-atomic="), `${name} must not carry aria-atomic`);
    }
  },

  overflow_banner_announcements_and_keyboard_dismiss() {
    const env = createHarness();
    env.chatInput.focus();

    // 1. Warning severity writes to polite region and does not mutate role/aria-live
    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4200,
      overflow_policy: "truncate_middle",
      compacted_turns: 2,
    });
    assert.equal(env.overflowBanner.classList.contains("hidden"), false);
    assert.equal(env.overflowBanner.getAttribute("data-severity"), "warning");
    assert.equal(env.overflowBanner.getAttribute("role"), "region");
    assert.equal(env.overflowBanner.getAttribute("aria-live"), null);
    assert.equal(env.document.activeElement, env.chatInput, "Showing warning banner must not steal focus");
    env.advance(50);
    assert.equal(nonEmptyWrites(env.politeEl()).length, 1);
    assert.match(nonEmptyWrites(env.politeEl())[0], /2 middle turns compacted/);

    // 2. Escalation to danger writes to assertive region without moving focus
    env.sandbox.updateComposerOverflowBanner(
      {
        num_ctx: 4096,
        total_tokens_est: 4400,
        overflow_policy: "stop_at_limit",
        context_length_exceeded: true,
      },
      { finishReason: "context_length_reached" }
    );
    assert.equal(env.overflowBanner.getAttribute("data-severity"), "danger");
    assert.equal(env.overflowBanner.getAttribute("role"), "region");
    assert.equal(env.overflowBanner.getAttribute("aria-live"), null);
    assert.equal(env.document.activeElement, env.chatInput, "Escalation to danger must not steal focus");
    env.advance(50);
    assert.equal(nonEmptyWrites(env.assertiveEl()).length, 1);
    assert.match(nonEmptyWrites(env.assertiveEl())[0], /Stopped at context limit/);

    // 3. Keyboard dismiss moves focus from #btn-composer-overflow-dismiss to #chat-input and announces once
    env.advance(500);
    env.dismissBtn.focus();
    assert.equal(env.document.activeElement, env.dismissBtn);
    env.dismissBtn.click();
    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput, "Dismiss must recover focus to #chat-input");
    env.advance(50);
    const politeWrites = nonEmptyWrites(env.politeEl());
    assert.equal(politeWrites.length, 2);
    assert.equal(politeWrites[1], "Context overflow warning dismissed.");
  },

  overflow_banner_policy_switch_single_announcement_and_fallback() {
    const env = createHarness();

    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4300,
      overflow_policy: "truncate_middle",
      compacted_turns: 3,
    });
    env.advance(500);
    const beforeCount = nonEmptyWrites(env.politeEl()).length;

    // Activate switch-policy via keyboard
    env.switchBtn.focus();
    assert.equal(env.document.activeElement, env.switchBtn);
    env.switchBtn.click();
    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput, "Switch policy must recover focus to #chat-input");
    env.advance(500);
    const afterWrites = nonEmptyWrites(env.politeEl());
    assert.equal(
      afterWrites.length,
      beforeCount + 1,
      "Policy switch must announce exactly once via showToast (no duplicate live-region announcement)"
    );
    assert.match(afterWrites[afterWrites.length - 1], /Context Overflow Policy switched to Stop at limit/);

    // Fallback test: when #chat-input is disabled, focus moves to #btn-composer-context-summary
    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4500,
      overflow_policy: "rolling_window",
      dropped_turns: 2,
    });
    env.chatInput.disabled = true;
    env.dismissBtn.focus();
    env.dismissBtn.click();
    assert.equal(env.document.activeElement, env.ctxSummaryBtn);
  },

  archived_banner_announce_and_keyboard_restore() {
    const env = createHarness();
    env.chatInput.focus();

    // 1. Switch to archived session announces notice politely without moving focus
    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    assert.equal(env.archivedBanner.classList.contains("hidden"), false);
    assert.equal(env.restoreBtn.disabled, false);
    assert.equal(env.document.activeElement, env.chatInput, "Opening archived session must not steal focus");
    env.advance(50);
    const openWrites = nonEmptyWrites(env.politeEl());
    assert.equal(openWrites.length, 1);
    assert.match(openWrites[0], /Archived Chat/);

    // Re-syncing the same archived session must not spam duplicate announcements
    env.advance(500);
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.advance(50);
    assert.equal(nonEmptyWrites(env.politeEl()).length, 1);

    // 2. Activating #btn-restore-archived-chat via keyboard restores, hides, disables, moves focus to #chat-input, announces once
    env.advance(500);
    env.restoreBtn.focus();
    assert.equal(env.document.activeElement, env.restoreBtn);
    return env.restoreBtn.click().then(() => {
      assert.equal(env.sessions[1].archived, false);
      assert.equal(env.archivedBanner.classList.contains("hidden"), true);
      assert.equal(env.restoreBtn.disabled, true);
      assert.equal(
        env.document.activeElement,
        env.chatInput,
        "Restore Chat must move focus to #chat-input instead of document.body"
      );
      env.advance(500);
      const restoreWrites = nonEmptyWrites(env.politeEl());
      assert.equal(
        restoreWrites.length,
        2,
        "Archive restore must announce once via showToast without duplicate announcement"
      );
      assert.match(restoreWrites[1], /Restored "Archived Alpha"/);
    });
  },

  absent_hugur_a11y_graceful_fallback() {
    const env = createHarness({ includeA11y: false });
    assert.equal(env.sandbox.HugurA11y, undefined);

    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4200,
      overflow_policy: "truncate_middle",
      compacted_turns: 1,
    });
    env.dismissBtn.focus();
    env.dismissBtn.click();
    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput);

    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.restoreBtn.focus();
    return env.restoreBtn.click().then(() => {
      assert.equal(env.archivedBanner.classList.contains("hidden"), true);
      assert.equal(env.restoreBtn.disabled, true);
      assert.equal(env.document.activeElement, env.chatInput);
    });
  },

  negative_control_focus_drop_caught_without_helper() {
    // Mutate dag_branches.js to bypass HugurA11y.hideBanner and directly hide + disable
    const brokenDag = DAG_SRC.replace(
      "if (a11y && typeof a11y.hideBanner === \"function\") {",
      "if (false) {"
    ).replace(
      "if (banner && typeof document !== \"undefined\" && banner.contains?.(document.activeElement)) {",
      "if (false) {"
    );
    assert.notEqual(brokenDag, DAG_SRC, "Mutation must disable focus recovery in syncArchivedChatUi");
    const env = createHarness({ dagSrc: brokenDag });
    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.restoreBtn.focus();
    return env.restoreBtn.click().then(() => {
      assert.equal(
        env.document.activeElement,
        env.body,
        "Negative control: removing focus recovery must drop activeElement to document.body"
      );
    });
  },
};

async function main() {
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
    await TEST_CASES[name]();
    console.log(`PASS ${name}`);
  }
  console.log(`OK (${selected.length} test cases)`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
