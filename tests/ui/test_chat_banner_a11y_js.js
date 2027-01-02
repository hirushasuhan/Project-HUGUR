#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and failing negative controls for
 * chat banner focus recovery and persistent ARIA live-region announcements
 * across #composer-overflow-banner and #archived-chat-banner
 * (WCAG 2.2 SC 2.4.3 Focus Order & SC 4.1.3 Status Messages).
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const INDEX_HTML_PATH = path.join(REPO_ROOT, "desktop", "ui", "index.html");
const A11Y_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "a11y_live.js");
const RENDERER_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "renderer.js");
const DAG_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "dag_branches.js");
const ARCHIVING_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "archiving.js");
const LIFECYCLE_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "client", "lifecycle.js");
const PARAMS_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "chat", "inference_params.js");

const INDEX_HTML = fs.readFileSync(INDEX_HTML_PATH, "utf8");
const A11Y_JS_SRC = fs.readFileSync(A11Y_JS_PATH, "utf8");
const RENDERER_JS_SRC = fs.readFileSync(RENDERER_JS_PATH, "utf8");
const DAG_JS_SRC = fs.readFileSync(DAG_JS_PATH, "utf8");
const ARCHIVING_JS_SRC = fs.readFileSync(ARCHIVING_JS_PATH, "utf8");
const LIFECYCLE_JS_SRC = fs.readFileSync(LIFECYCLE_JS_PATH, "utf8");
const PARAMS_JS_SRC = fs.readFileSync(PARAMS_JS_PATH, "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`(?:export\\s+)?(?:async\\s+)?function\\s+${name}\\s*\\(`);
  const m = re.exec(src);
  if (!m) {
    throw new Error(`Could not find function ${name}`);
  }
  const start = m.index;
  const closeParen = src.indexOf(")", start);
  const openBrace = src.indexOf("{", closeParen);
  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  for (let i = openBrace; i < src.length; i++) {
    const ch = src[i];
    const next = src[i + 1];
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
      if (ch === "\\") i += 1;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (ch === "\\") i += 1;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (ch === "\\") i += 1;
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
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) {
        return src.slice(start, i + 1).replace(/^export\s+/, "");
      }
    }
  }
  throw new Error(`Unclosed function ${name}`);
}

function createChatBannerEnv(options = {}) {
  const includeA11y = options.includeA11y !== false;
  const byId = new Map();
  let nowMs = 2_000_000;
  let nextTimerId = 1;
  const timers = new Map();
  const toasts = [];
  let doc = null;

  class FakeElement {
    constructor(tagName, id = "") {
      this.tagName = String(tagName || "div").toUpperCase();
      this._id = "";
      this.className = "";
      this.attributes = new Map();
      this.children = [];
      this.parentNode = null;
      this.isConnected = false;
      this._textContent = "";
      this.textWrites = [];
      this.dataset = {};
      this.style = {};
      this.hidden = false;
      this.inert = false;
      this._disabled = false;
      this._listeners = new Map();
      this.focusCalls = 0;
      const self = this;
      const classes = new Set();
      this.classList = {
        add(...names) {
          for (const n of names) classes.add(String(n));
          if (classes.has("hidden") && doc && self.contains(doc.activeElement)) {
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
          if (shouldAdd) this.add(key);
          else this.remove(key);
          return shouldAdd;
        },
      };
      if (id) {
        this.id = id;
      }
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

    get disabled() {
      return this._disabled;
    }

    set disabled(val) {
      this._disabled = Boolean(val);
      if (this._disabled && doc && doc.activeElement === this) {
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

    setAttribute(name, val) {
      const k = String(name);
      const v = String(val);
      this.attributes.set(k, v);
      if (k === "id") this.id = v;
    }

    getAttribute(name) {
      const k = String(name);
      return this.attributes.has(k) ? this.attributes.get(k) : null;
    }

    removeAttribute(name) {
      this.attributes.delete(String(name));
    }

    hasAttribute(name) {
      return this.attributes.has(String(name));
    }

    appendChild(child) {
      child.parentNode = this;
      const markConnected = (node, connected) => {
        node.isConnected = connected;
        if (node._id && connected) byId.set(node._id, node);
        for (const c of node.children) markConnected(c, connected);
      };
      markConnected(child, this.isConnected);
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
      if (selector.startsWith(".")) {
        const cls = selector.slice(1);
        for (const c of this.children) {
          if (c.classList.contains(cls)) return c;
          const nested = c.querySelector(selector);
          if (nested) return nested;
        }
      }
      return null;
    }

    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }

    click() {
      const list = this._listeners.get("click") || [];
      for (const fn of list) {
        fn({
          target: this,
          currentTarget: this,
          stopPropagation() {},
          preventDefault() {},
        });
      }
    }

    focus() {
      if (this._disabled || this.hidden || this.classList.contains("hidden")) return;
      this.focusCalls += 1;
      doc.activeElement = this;
    }
  }

  const body = new FakeElement("body");
  body.isConnected = true;

  doc = {
    body,
    activeElement: body,
    createElement(tag) {
      return new FakeElement(tag);
    },
    getElementById(id) {
      return byId.get(String(id)) || null;
    },
    querySelector(sel) {
      if (typeof sel === "string" && sel.startsWith("#")) {
        return byId.get(sel.slice(1)) || null;
      }
      return null;
    },
    addEventListener() {},
  };

  // Build DOM matching index.html structure for both banners and fallback targets
  const chatInput = new FakeElement("textarea", "chat-input");
  const messagesList = new FakeElement("div", "messages-list");
  const contextSummaryBtn = new FakeElement("button", "btn-composer-context-summary");

  const overflowBanner = new FakeElement("div", "composer-overflow-banner");
  overflowBanner.classList.add("hidden");
  overflowBanner.setAttribute("role", "region");
  overflowBanner.setAttribute("aria-label", "Context overflow notice");
  overflowBanner.setAttribute("data-severity", "warning");
  const overflowText = new FakeElement("span", "composer-overflow-banner-text");
  const switchPolicyBtn = new FakeElement("button", "btn-composer-overflow-switch-policy");
  const openParamsBtn = new FakeElement("button", "btn-composer-overflow-open-params");
  const dismissOverflowBtn = new FakeElement("button", "btn-composer-overflow-dismiss");
  overflowBanner.appendChild(overflowText);
  overflowBanner.appendChild(switchPolicyBtn);
  overflowBanner.appendChild(openParamsBtn);
  overflowBanner.appendChild(dismissOverflowBtn);

  const archivedBanner = new FakeElement("div", "archived-chat-banner");
  archivedBanner.classList.add("hidden");
  archivedBanner.setAttribute("role", "region");
  archivedBanner.setAttribute("aria-label", "Archived chat notice");
  const archivedCopy = new FakeElement("div");
  archivedCopy.classList.add("archived-chat-banner-copy");
  archivedCopy.textContent = "Archived Chat · Hidden from Saved Chats · Sending a reply restores this chat";
  const restoreArchivedBtn = new FakeElement("button", "btn-restore-archived-chat");
  archivedBanner.appendChild(archivedCopy);
  archivedBanner.appendChild(restoreArchivedBtn);

  body.appendChild(messagesList);
  body.appendChild(archivedBanner);
  body.appendChild(overflowBanner);
  body.appendChild(contextSummaryBtn);
  body.appendChild(chatInput);

  function fakeSetTimeout(fn, delay) {
    const id = nextTimerId++;
    timers.set(id, { id, fn, fireAt: nowMs + Math.max(0, Number(delay) || 0) });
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
      super(...(args.length === 0 ? [nowMs] : args));
    }
    static now() {
      return nowMs;
    }
  }

  const sessions = [
    { id: "s_active", title: "Active Chat", archived: false, ephemeral: false, messages: [] },
    { id: "s_arch_1", title: "Old Project Notes", archived: true, ephemeral: false, messages: [] },
    { id: "s_arch_2", title: "Quarterly Review", archived: true, ephemeral: false, messages: [] },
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
    Promise,
    encodeURIComponent,
    API_BASE: "http://127.0.0.1:8765",
    toastContainer: null,
    chatSessions: sessions,
    activeSessionId: "s_active",
    _composerOverflowBannerEventsBound: false,
    _dismissedOverflowBannerSig: "",
    _activeOverflowBannerNextPolicy: "stop_at_limit",
    persistActiveSessionInferenceParams: (patch) => ({ ...patch }),
    syncParamsInspectorFromSession: () => {},
    getActiveSessionObj: () => sessions.find((s) => s.id === sandbox.activeSessionId) || null,
    setParamsInspectorOpen: () => {},
    ensureChatHistoryReady: async () => {},
    invalidateSavedChatTagsCache: () => {},
    saveChatSessions: async () => {},
    renderChatHistorySidebar: () => {},
    renderArchivedChatsModal: () => {},
    fetch: () => Promise.resolve({ ok: true }),
    toasts,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  if (includeA11y) {
    vm.runInNewContext(A11Y_JS_SRC, sandbox, { filename: "desktop/ui/a11y_live.js" });
  }

  const validPoliciesMatch = PARAMS_JS_SRC.match(
    /export const VALID_CONTEXT_OVERFLOW_POLICIES = Object\.freeze\(\[[\s\S]*?\]\);/
  );
  assert.ok(validPoliciesMatch, "VALID_CONTEXT_OVERFLOW_POLICIES must exist in params_inspector.js");

  const combinedSrc = [
    validPoliciesMatch[0].replace(/^export\s+/, ""),
    extractFunction(PARAMS_JS_SRC, "normalizeContextOverflowPolicy"),
    options.rendererOverride ||
      [
        extractFunction(RENDERER_JS_SRC, "initComposerOverflowBannerEvents"),
        extractFunction(RENDERER_JS_SRC, "updateComposerOverflowBanner"),
      ].join("\n"),
    options.dagOverride || extractFunction(DAG_JS_SRC, "syncArchivedChatUi"),
    extractFunction(ARCHIVING_JS_SRC, "unarchiveChatSession"),
    extractFunction(LIFECYCLE_JS_SRC, "showToast"),
  ].join("\n\n");

  vm.runInNewContext(combinedSrc, sandbox, { filename: "chat_banner_a11y_bundle.js" });

  // Wire #btn-restore-archived-chat click like desktop/ui/modules/chat/history_db.js:1827-1832
  let lastRestorePromise = null;
  restoreArchivedBtn.addEventListener("click", () => {
    lastRestorePromise = (async () => {
      await sandbox.ensureChatHistoryReady();
      if (sandbox.activeSessionId) {
        await sandbox.unarchiveChatSession(sandbox.activeSessionId);
      }
    })();
  });

  return {
    sandbox,
    document: doc,
    body,
    chatInput,
    messagesList,
    contextSummaryBtn,
    overflowBanner,
    overflowText,
    switchPolicyBtn,
    dismissOverflowBtn,
    archivedBanner,
    restoreArchivedBtn,
    sessions,
    advance,
    waitForRestore: async () => {
      if (lastRestorePromise) await lastRestorePromise;
    },
  };
}

function nonEmptyWrites(el) {
  return el.textWrites.filter((w) => w.value !== "").map((w) => w.value);
}

const TEST_CASES = {
  html_static_banner_semantics() {
    const archMatch = INDEX_HTML.match(/<div\s+id="archived-chat-banner"[^>]*>/);
    assert.ok(archMatch, "#archived-chat-banner markup must exist in desktop/ui/index.html");
    const archTag = archMatch[0];
    assert.match(archTag, /\brole="region"/, "#archived-chat-banner must have role='region'");
    assert.match(archTag, /\baria-label="[^"]+"/, "#archived-chat-banner must have a clear aria-label");
    assert.doesNotMatch(archTag, /\baria-live=/, "#archived-chat-banner must not carry aria-live");
    assert.doesNotMatch(archTag, /\brole="(?:status|alert)"/, "#archived-chat-banner must not carry role=status/alert");
    assert.doesNotMatch(archTag, /\baria-atomic=/, "#archived-chat-banner must not carry aria-atomic");

    const overflowMatch = INDEX_HTML.match(/<div\s+id="composer-overflow-banner"[^>]*>/);
    assert.ok(overflowMatch, "#composer-overflow-banner markup must exist in desktop/ui/index.html");
    const overflowTag = overflowMatch[0];
    assert.match(overflowTag, /\brole="region"/, "#composer-overflow-banner must have role='region'");
    assert.match(overflowTag, /\baria-label="[^"]+"/, "#composer-overflow-banner must have a clear aria-label");
    assert.doesNotMatch(overflowTag, /\baria-live=/, "#composer-overflow-banner must not carry aria-live");
    assert.doesNotMatch(overflowTag, /\brole="(?:status|alert)"/, "#composer-overflow-banner must not carry role=status/alert");
    assert.doesNotMatch(overflowTag, /\baria-atomic=/, "#composer-overflow-banner must not carry aria-atomic");
  },

  overflow_banner_warning_danger_and_dismiss_focus_recovery() {
    const env = createChatBannerEnv();
    const politeEl = env.document.getElementById(env.sandbox.HugurA11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.sandbox.HugurA11y.ASSERTIVE_ID);

    env.chatInput.focus();

    // 1. Warning severity -> polite live region, no role/aria-live mutation on banner, no focus theft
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
    assert.equal(env.document.activeElement, env.chatInput);
    env.advance(35);
    assert.equal(nonEmptyWrites(politeEl).length, 1);
    assert.match(politeEl.textContent, /Context limit reached:/);

    // 2. Escalation to danger severity -> assertive live region, still no focus theft
    env.sandbox.updateComposerOverflowBanner(
      {
        num_ctx: 4096,
        total_tokens_est: 4300,
        overflow_policy: "stop_at_limit",
        context_length_exceeded: true,
      },
      { finishReason: "context_length_reached" }
    );
    assert.equal(env.overflowBanner.getAttribute("data-severity"), "danger");
    assert.equal(env.overflowBanner.getAttribute("role"), "region");
    assert.equal(env.overflowBanner.getAttribute("aria-live"), null);
    assert.equal(env.document.activeElement, env.chatInput);
    env.advance(35);
    assert.equal(nonEmptyWrites(assertiveEl).length, 1);
    assert.match(assertiveEl.textContent, /Stopped at context limit/);

    // 3. Keyboard dismiss from #btn-composer-overflow-dismiss moves focus to #chat-input & announces dismissal
    env.advance(500);
    env.dismissOverflowBtn.focus();
    assert.equal(env.document.activeElement, env.dismissOverflowBtn);
    env.dismissOverflowBtn.click();
    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput, "Dismiss must restore focus to #chat-input, not BODY");
    env.advance(35);
    assert.equal(nonEmptyWrites(politeEl).length, 2);
    assert.match(politeEl.textContent, /dismissed/i);
  },

  overflow_banner_switch_policy_focus_and_single_toast_announcement() {
    const env = createChatBannerEnv();
    const politeEl = env.document.getElementById(env.sandbox.HugurA11y.POLITE_ID);

    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4200,
      overflow_policy: "truncate_middle",
      compacted_turns: 1,
    });
    env.advance(500);
    const writesBeforeSwitch = nonEmptyWrites(politeEl).length;

    // Activate #btn-composer-overflow-switch-policy with keyboard focus inside banner
    env.switchPolicyBtn.focus();
    assert.equal(env.document.activeElement, env.switchPolicyBtn);
    env.switchPolicyBtn.click();

    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput, "Policy switch must move focus to #chat-input");

    env.advance(500);
    const newWrites = nonEmptyWrites(politeEl).slice(writesBeforeSwitch);
    assert.equal(
      newWrites.length,
      1,
      `Policy switch must announce exactly once via showToast, got: ${JSON.stringify(newWrites)}`
    );
    assert.match(newWrites[0], /Context Overflow Policy switched to Stop at limit/);
  },

  overflow_banner_fallback_chain_when_chat_input_unavailable() {
    const env = createChatBannerEnv();
    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4200,
      overflow_policy: "truncate_middle",
      compacted_turns: 1,
    });

    // Disable #chat-input -> should fall back to #btn-composer-context-summary
    env.chatInput.disabled = true;
    env.dismissOverflowBtn.focus();
    env.dismissOverflowBtn.click();
    assert.equal(env.document.activeElement, env.contextSummaryBtn);

    // Re-show with new telemetry, hide summaryBtn -> should fall back to #messages-list
    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4500,
      overflow_policy: "truncate_middle",
      compacted_turns: 2,
    });
    env.contextSummaryBtn.classList.add("hidden");
    env.dismissOverflowBtn.focus();
    env.dismissOverflowBtn.click();
    assert.equal(env.document.activeElement, env.messagesList);
    assert.equal(env.messagesList.getAttribute("tabindex"), "-1");
  },

  async archived_banner_announce_and_restore_focus_single_announcement() {
    const env = createChatBannerEnv();
    const politeEl = env.document.getElementById(env.sandbox.HugurA11y.POLITE_ID);

    // Keep focus on #messages-list while switching to archived session
    env.messagesList.focus();
    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);

    assert.equal(env.archivedBanner.classList.contains("hidden"), false);
    assert.equal(env.restoreArchivedBtn.disabled, false);
    assert.equal(env.archivedBanner.getAttribute("role"), "region");
    assert.equal(env.archivedBanner.getAttribute("aria-live"), null);
    assert.equal(env.document.activeElement, env.messagesList, "Loading archived chat must not steal focus");

    env.advance(35);
    assert.equal(nonEmptyWrites(politeEl).length, 1);
    assert.match(politeEl.textContent, /Archived Chat/);

    // Re-syncing the same archived session must NOT duplicate announcement
    env.advance(2000);
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.advance(50);
    assert.equal(nonEmptyWrites(politeEl).length, 1, "Repeated sync for same archived session must not re-announce");

    // Keyboard activation of #btn-restore-archived-chat runs unarchiveChatSession, hides banner,
    // disables button, moves focus to #chat-input, and announces ONCE via showToast
    env.restoreArchivedBtn.focus();
    assert.equal(env.document.activeElement, env.restoreArchivedBtn);
    env.restoreArchivedBtn.click();
    await env.waitForRestore();

    assert.equal(env.archivedBanner.classList.contains("hidden"), true);
    assert.equal(env.restoreArchivedBtn.disabled, true);
    assert.equal(env.document.activeElement, env.chatInput, "Restoring archived chat must move focus to #chat-input");

    env.advance(500);
    const writesAfterRestore = nonEmptyWrites(politeEl).slice(1);
    assert.equal(
      writesAfterRestore.length,
      1,
      `Archive restore must announce exactly once via showToast, got: ${JSON.stringify(writesAfterRestore)}`
    );
    assert.match(writesAfterRestore[0], /Restored "Old Project Notes"/);
  },

  async graceful_degradation_without_hugur_a11y() {
    const env = createChatBannerEnv({ includeA11y: false });
    assert.equal(env.sandbox.HugurA11y, undefined);

    env.sandbox.updateComposerOverflowBanner({
      num_ctx: 4096,
      total_tokens_est: 4200,
      overflow_policy: "truncate_middle",
      compacted_turns: 1,
    });
    env.dismissOverflowBtn.focus();
    env.dismissOverflowBtn.click();
    assert.equal(env.overflowBanner.classList.contains("hidden"), true);
    assert.equal(env.document.activeElement, env.chatInput);

    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.restoreArchivedBtn.focus();
    env.restoreArchivedBtn.click();
    await env.waitForRestore();
    assert.equal(env.archivedBanner.classList.contains("hidden"), true);
    assert.equal(env.restoreArchivedBtn.disabled, true);
    assert.equal(env.document.activeElement, env.chatInput);
  },

  async negative_control_unprotected_hide_drops_focus_to_body() {
    // Mutate syncArchivedChatUi to the old unprotected implementation without focus recovery.
    const legacyDag = `
      function syncArchivedChatUi(sessionOverride = null) {
        const ses = sessionOverride || (Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null);
        const isArchived = Boolean(ses && !ses.ephemeral && ses.archived);
        const banner = document.getElementById("archived-chat-banner");
        const restoreBtn = document.getElementById("btn-restore-archived-chat");
        if (banner) banner.classList.toggle("hidden", !isArchived);
        if (restoreBtn) restoreBtn.disabled = !isArchived;
      }
    `;
    const env = createChatBannerEnv({ dagOverride: legacyDag });
    env.sandbox.activeSessionId = "s_arch_1";
    env.sandbox.syncArchivedChatUi(env.sessions[1]);
    env.restoreArchivedBtn.focus();
    env.restoreArchivedBtn.click();
    await env.waitForRestore();
    assert.equal(
      env.document.activeElement,
      env.body,
      "Negative control: legacy syncArchivedChatUi must drop focus to BODY"
    );
    assert.notEqual(env.document.activeElement, env.chatInput);
  },
};

async function main() {
  for (const [name, fn] of Object.entries(TEST_CASES)) {
    await fn();
    console.log(`PASS ${name}`);
  }
  console.log(`OK (${Object.keys(TEST_CASES).length} test cases)`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
