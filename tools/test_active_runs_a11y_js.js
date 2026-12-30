#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and failing negative controls for
 * Active Runs & Tasks monitor polling focus preservation (WCAG 2.2 SC 2.4.3,
 * SC 2.4.7) and accessible row controls / aria-controls linkage (SC 4.1.2).
 *
 * Covers:
 * - Keyed in-place reconciliation in renderSupervisorRuns (workspace_providers.js)
 *   and loadCoworkTasks (cowork_controller.js) with zero innerHTML writes on poll.
 * - Deterministic sanitized supervisor-log-console-<safeRunId> IDs and aria-controls.
 * - Incremental log line appending without clearing existing role="log" nodes.
 * - Unique row-qualified aria-label values starting with visible button text.
 * - Synchronized stopSupervisorRun transient/error-recovery aria-label and focus.
 * - Deterministic fallback focus chain (same row -> adjacent row -> heading tabindex="-1")
 *   and zero focus theft when focus is outside #cowork-active-runs-card.
 * - Delegated click listeners (no duplicate handlers across polls) and XSS text safety.
 * - Failing negative controls proving destructive innerHTML and missing aria-controls fail.
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const COWORK_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "cowork", "cowork_controller.js");
const WORKSPACE_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "modules", "projects", "workspace_providers.js");

const COWORK_SRC = fs.readFileSync(COWORK_JS_PATH, "utf8");
const WORKSPACE_SRC = fs.readFileSync(WORKSPACE_JS_PATH, "utf8");

function stripModuleSyntax(src) {
  return src
    .replace(/^import\s+.*from\s+["']\.\.\/compat\/globals\.js["'];\s*$/gm, "")
    .replace(/^registerCompatGlobals\(.*\);\s*$/gm, "")
    .replace(/^defineGlobalState\(.*\);\s*$/gm, "")
    .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "");
}

function sliceBetween(src, startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  assert.notEqual(startIdx, -1, `Could not find start marker: ${startMarker}`);
  const endIdx = src.indexOf(endMarker, startIdx);
  assert.notEqual(endIdx, -1, `Could not find end marker: ${endMarker}`);
  return src.slice(startIdx, endIdx);
}

function createFakeDom() {
  const byId = new Map();
  let innerHtmlWriteCount = 0;

  class ClassList {
    constructor(el) {
      this._el = el;
    }
    _tokens() {
      return String(this._el.className || "").trim().split(/\s+/).filter(Boolean);
    }
    contains(cls) {
      return this._tokens().includes(cls);
    }
    add(...classes) {
      const set = new Set(this._tokens());
      classes.forEach((c) => {
        if (c) set.add(c);
      });
      this._el.className = Array.from(set).join(" ");
    }
    remove(...classes) {
      const drop = new Set(classes);
      this._el.className = this._tokens().filter((c) => !drop.has(c)).join(" ");
    }
    toggle(cls, force) {
      const has = this.contains(cls);
      const next = force === undefined ? !has : Boolean(force);
      if (next) this.add(cls);
      else this.remove(cls);
      return next;
    }
  }

  function unescapeCss(val) {
    return String(val || "").replace(/\\(.)/g, "$1");
  }

  function matchSingleSelector(el, sel) {
    if (!el || el.nodeType !== 1) return false;
    const s = sel.trim();
    if (!s) return false;
    if (s.startsWith("#")) return el.id === unescapeCss(s.slice(1));
    const attrRe = /\[([^\]=]+)(?:=(?:"((?:\\.|[^"])*)"|'((?:\\.|[^'])*)'|([^\]]*)))?\]/g;
    let remaining = s;
    const attrs = [];
    let m;
    while ((m = attrRe.exec(s)) !== null) {
      const rawVal = m[2] ?? m[3] ?? m[4] ?? null;
      attrs.push({ name: m[1].trim(), value: rawVal === null ? null : unescapeCss(rawVal) });
    }
    remaining = remaining.replace(attrRe, "");
    const parts = remaining.split(".").filter(Boolean);
    const hasLeadingDot = remaining.startsWith(".");
    let tagFilter = "";
    let classFilters = parts;
    if (!hasLeadingDot && parts.length > 0) {
      tagFilter = parts[0].toUpperCase();
      classFilters = parts.slice(1);
    }
    if (tagFilter && el.tagName !== tagFilter) return false;
    for (const cls of classFilters) {
      if (!el.classList.contains(cls)) return false;
    }
    for (const a of attrs) {
      if (!el.hasAttribute(a.name)) return false;
      if (a.value !== null && el.getAttribute(a.name) !== a.value) return false;
    }
    return true;
  }

  function matchesSelector(el, selector) {
    return String(selector || "")
      .split(",")
      .some((part) => matchSingleSelector(el, part));
  }

  function setConnectedRecursive(node, connected) {
    node.isConnected = connected;
    if (node.nodeType === 1 && node._id) {
      if (connected) byId.set(node._id, node);
      else if (byId.get(node._id) === node) byId.delete(node._id);
    }
    if (!connected && doc.activeElement === node) {
      doc.activeElement = body;
    }
    if (Array.isArray(node.childNodes)) {
      for (const ch of node.childNodes) {
        setConnectedRecursive(ch, connected);
      }
    }
  }

  class FakeTextNode {
    constructor(text) {
      this.nodeType = 3;
      this.textContent = String(text ?? "");
      this.parentNode = null;
      this.isConnected = false;
    }
  }

  class FakeElement {
    constructor(tagName) {
      this.nodeType = 1;
      this.tagName = String(tagName || "div").toUpperCase();
      this._id = "";
      this.className = "";
      this.classList = new ClassList(this);
      this.attributes = new Map();
      this.childNodes = [];
      this.parentNode = null;
      this.isConnected = false;
      this._textContent = "";
      this._disabled = false;
      this.title = "";
      this.type = "";
      this.scrollTop = 0;
      this.scrollHeight = 120;
      this.listeners = new Map();
      this.focusCalls = [];
    }

    get children() {
      return this.childNodes.filter((n) => n.nodeType === 1);
    }

    get firstChild() {
      return this.childNodes.length > 0 ? this.childNodes[0] : null;
    }

    get id() {
      return this._id;
    }

    set id(val) {
      if (this._id && byId.get(this._id) === this) {
        byId.delete(this._id);
      }
      this._id = String(val || "");
      this.attributes.set("id", this._id);
      if (this._id && this.isConnected) {
        byId.set(this._id, this);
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
      if (this.childNodes.length === 0) return this._textContent;
      return this.childNodes.map((n) => n.textContent).join("");
    }

    set textContent(val) {
      const str = val === null || val === undefined ? "" : String(val);
      for (const ch of this.childNodes) {
        ch.parentNode = null;
        setConnectedRecursive(ch, false);
      }
      this.childNodes = [];
      this._textContent = str;
    }

    get innerHTML() {
      return this.textContent;
    }

    set innerHTML(val) {
      innerHtmlWriteCount += 1;
      // Destructive clear simulates browser innerHTML replacement dropping activeElement to body
      for (const ch of this.childNodes) {
        ch.parentNode = null;
        setConnectedRecursive(ch, false);
      }
      this.childNodes = [];
      this._textContent = String(val || "");
    }

    setAttribute(name, value) {
      const key = String(name);
      const val = String(value);
      this.attributes.set(key, val);
      if (key === "id") this.id = val;
      if (key === "class") this.className = val;
    }

    getAttribute(name) {
      const key = String(name);
      if (key === "id") return this._id || null;
      if (key === "class") return this.className || null;
      return this.attributes.has(key) ? this.attributes.get(key) : null;
    }

    removeAttribute(name) {
      const key = String(name);
      this.attributes.delete(key);
      if (key === "id") this.id = "";
    }

    hasAttribute(name) {
      const key = String(name);
      if (key === "id") return Boolean(this._id);
      return this.attributes.has(key);
    }

    appendChild(child) {
      if (child.parentNode) {
        child.parentNode.removeChild(child);
      }
      child.parentNode = this;
      this.childNodes.push(child);
      setConnectedRecursive(child, this.isConnected);
      return child;
    }

    insertBefore(newNode, refNode) {
      if (newNode.parentNode) {
        newNode.parentNode.removeChild(newNode);
      }
      newNode.parentNode = this;
      if (!refNode) {
        this.childNodes.push(newNode);
      } else {
        const idx = this.childNodes.indexOf(refNode);
        if (idx >= 0) this.childNodes.splice(idx, 0, newNode);
        else this.childNodes.push(newNode);
      }
      setConnectedRecursive(newNode, this.isConnected);
      return newNode;
    }

    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) {
        this.childNodes.splice(idx, 1);
        child.parentNode = null;
        setConnectedRecursive(child, false);
      }
      return child;
    }

    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode || null;
      }
      return false;
    }

    closest(selector) {
      let cur = this;
      while (cur) {
        if (cur.nodeType === 1 && matchesSelector(cur, selector)) return cur;
        cur = cur.parentNode || null;
      }
      return null;
    }

    querySelectorAll(selector) {
      const out = [];
      const walk = (node) => {
        for (const ch of node.children) {
          if (matchesSelector(ch, selector)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    }

    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }

    async click() {
      const evt = {
        target: this,
        currentTarget: this,
        preventDefault() {},
        stopPropagation() {},
      };
      let cur = this;
      while (cur) {
        const fns = cur.listeners.get("click") || [];
        for (const fn of fns) {
          evt.currentTarget = cur;
          await fn(evt);
        }
        cur = cur.parentNode || null;
      }
    }

    focus(opts) {
      if (this._disabled || !this.isConnected) return;
      this.focusCalls.push(opts || {});
      doc.activeElement = this;
    }
  }

  const body = new FakeElement("body");
  body.isConnected = true;

  const doc = {
    body,
    readyState: "complete",
    activeElement: body,
    createElement(tag) {
      return new FakeElement(tag);
    },
    createTextNode(text) {
      return new FakeTextNode(text);
    },
    getElementById(id) {
      return byId.get(String(id)) || null;
    },
    addEventListener() {},
  };

  const externalInput = new FakeElement("textarea");
  externalInput.id = "chat-input";
  body.appendChild(externalInput);

  const card = new FakeElement("section");
  card.id = "cowork-active-runs-card";
  const heading = new FakeElement("h3");
  heading.id = "cowork-active-runs-title";
  heading.textContent = "Active Runs & Tasks";
  const countEl = new FakeElement("span");
  countEl.id = "cowork-active-runs-count";
  const emptyEl = new FakeElement("div");
  emptyEl.id = "cowork-active-runs-empty";
  const tasksTable = new FakeElement("div");
  tasksTable.id = "cowork-tasks-table";
  const supContainer = new FakeElement("div");
  supContainer.id = "cowork-supervisor-runs";

  card.appendChild(heading);
  card.appendChild(countEl);
  card.appendChild(emptyEl);
  card.appendChild(tasksTable);
  card.appendChild(supContainer);
  body.appendChild(card);

  return {
    document: doc,
    body,
    externalInput,
    heading,
    countEl,
    emptyEl,
    tasksTable,
    supContainer,
    getInnerHtmlWriteCount: () => innerHtmlWriteCount,
    resetInnerHtmlWriteCount: () => {
      innerHtmlWriteCount = 0;
    },
  };
}

function loadActiveRunsEnv(options = {}) {
  const dom = createFakeDom();
  const toasts = [];
  const handoffCalls = [];
  const bridgeCalls = [];
  const fetchCalls = [];
  let tasksPayload = [];
  let stopFetchHandler = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ success: true, run: null }),
  });

  const coworkCode = stripModuleSyntax(options.coworkSrc || COWORK_SRC);
  const workspaceSlice = sliceBetween(
    stripModuleSyntax(options.workspaceSrc || WORKSPACE_SRC),
    "// 8. Continuous Supervisor (Antigravity) & Active Runs Monitor",
    "async function runContinuousSupervisor"
  );

  const sandbox = {
    document: dom.document,
    console,
    Math,
    Number,
    String,
    Boolean,
    Object,
    Array,
    Map,
    Set,
    WeakSet,
    Promise,
    encodeURIComponent,
    CSS: {
      escape(v) {
        return String(v).replace(/([^A-Za-z0-9_-])/g, "\\$1");
      },
    },
    API_BASE: "http://127.0.0.1:8765",
    activeProjectPath: "/tmp/demo",
    _sseConnected: true,
    _supervisorPoller: {
      _running: false,
      isRunning() {
        return this._running;
      },
      start() {
        this._running = true;
      },
      stop() {
        this._running = false;
      },
    },
    _coworkFallbackPoller: {
      start() {},
      stop() {},
    },
    BridgeConnectionStore: {
      clearFailedPanel() {},
    },
    onDomReady(fn) {
      fn();
    },
    escapeHtml(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    },
    showToast(msg, level, title) {
      toasts.push({ msg, level, title });
    },
    renderPanelErrorState(container, opts) {
      container.textContent = opts.message;
    },
    formatPanelErrorMessage(name) {
      return `Failed to load ${name}`;
    },
    ensureOfficePolling() {},
    fetchOfficeStatusOnce() {},
    openSkillDistillModal() {},
    showPaiAlert: async () => {},
    openCoworkHandoffModal(taskObj) {
      handoffCalls.push(taskObj);
    },
    fetchBridgeJson: async (url) => {
      bridgeCalls.push(url);
      if (url === "/api/cowork/tasks") {
        return { ok: true, status: 200, data: { success: true, tasks: tasksPayload } };
      }
      return { ok: true, status: 200, data: { success: true } };
    },
    runBridgeAction: async (url, opts = {}) => {
      bridgeCalls.push(url);
      return { ok: true, status: 200, data: { success: true } };
    },
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return stopFetchHandler(url, opts);
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(coworkCode, sandbox, { filename: "cowork_controller.js" });
  vm.runInNewContext(workspaceSlice, sandbox, { filename: "workspace_providers.js" });

  return {
    dom,
    sandbox,
    toasts,
    handoffCalls,
    bridgeCalls,
    fetchCalls,
    setTasks(tasks) {
      tasksPayload = tasks;
    },
    setSupervisorRuns(runs) {
      vm.runInContext(`_supervisorRuns = ${JSON.stringify(runs)};`, sandbox);
    },
    setStopFetchHandler(fn) {
      stopFetchHandler = fn;
    },
    getSoloDispatchErrors() {
      return vm.runInContext("_soloTaskDispatchErrors", sandbox);
    },
  };
}

function assertSupervisorPollingContract(env) {
  const { dom, sandbox } = env;
  env.setSupervisorRuns([
    {
      run_id: "run:alpha/beta 1",
      task: "Audit auth middleware",
      status: "RUNNING",
      current_turn: 1,
      max_turns: 6,
      logs: [{ ts: "10:00:01", level: "info", text: "Started turn 1" }],
    },
    {
      run_id: "run-2",
      task: "Refactor build pipeline",
      status: "RUNNING",
      current_turn: 2,
      max_turns: 6,
      logs: [{ ts: "10:00:02", level: "info", text: "Checking build" }],
    },
  ]);

  sandbox.renderSupervisorRuns();
  assert.equal(dom.getInnerHtmlWriteCount(), 0, "renderSupervisorRuns must not use innerHTML");

  const rows = dom.supContainer.querySelectorAll(".supervisor-run-row");
  assert.equal(rows.length, 2);

  const toggleBtn1 = rows[0].querySelector(".btn-toggle-supervisor-logs");
  const stopBtn1 = rows[0].querySelector(".btn-stop-supervisor");
  const console1 = rows[0].querySelector(".supervisor-telemetry-console");
  const toggleBtn2 = rows[1].querySelector(".btn-toggle-supervisor-logs");
  const stopBtn2 = rows[1].querySelector(".btn-stop-supervisor");

  // Deterministic sanitized ID and aria-controls linkage
  assert.ok(console1.id.startsWith("supervisor-log-console-"), "Console must have deterministic prefix");
  assert.match(console1.id, /^[A-Za-z0-9_-]+$/, "Console ID must sanitize colons, slashes, and spaces");
  assert.equal(toggleBtn1.getAttribute("aria-controls"), console1.id, "Logs toggle must reference console id via aria-controls");
  assert.equal(dom.document.getElementById(toggleBtn1.getAttribute("aria-controls")), console1);
  assert.equal(toggleBtn1.getAttribute("aria-expanded"), "true");

  // Unique run-qualified aria-label starting with visible text
  assert.equal(toggleBtn1.getAttribute("aria-label"), "Logs for Audit auth middleware (run:alpha/beta 1)");
  assert.equal(toggleBtn2.getAttribute("aria-label"), "Logs for Refactor build pipeline (run-2)");
  assert.equal(stopBtn1.getAttribute("aria-label"), "Stop Supervisor Audit auth middleware (run:alpha/beta 1)");
  assert.equal(stopBtn2.getAttribute("aria-label"), "Stop Supervisor Refactor build pipeline (run-2)");
  assert.notEqual(toggleBtn1.getAttribute("aria-label"), toggleBtn2.getAttribute("aria-label"));
  assert.notEqual(stopBtn1.getAttribute("aria-label"), stopBtn2.getAttribute("aria-label"));

  // Focus preservation across poll tick + incremental log line append
  const firstLogNodeBefore = console1.children[0];
  console1.scrollTop = 42;
  toggleBtn1.focus();
  assert.equal(dom.document.activeElement, toggleBtn1);

  // Poll 2: no new log lines -> scrollTop preserved, focus node identity preserved
  env.setSupervisorRuns([
    {
      run_id: "run:alpha/beta 1",
      task: "Audit auth middleware",
      status: "RUNNING",
      current_turn: 2,
      max_turns: 6,
      logs: [{ ts: "10:00:01", level: "info", text: "Started turn 1" }],
    },
    {
      run_id: "run-2",
      task: "Refactor build pipeline",
      status: "RUNNING",
      current_turn: 2,
      max_turns: 6,
      logs: [{ ts: "10:00:02", level: "info", text: "Checking build" }],
    },
  ]);
  sandbox.renderSupervisorRuns();
  assert.equal(dom.document.activeElement, toggleBtn1, "Focus must stay on exact Logs button across poll");
  assert.equal(console1.children[0], firstLogNodeBefore, "Existing log line DOM node must not be replaced");
  assert.equal(console1.scrollTop, 42, "Scroll position must be preserved when no new log lines arrive");

  // Poll 3: new log line appended incrementally
  env.setSupervisorRuns([
    {
      run_id: "run:alpha/beta 1",
      task: "Audit auth middleware",
      status: "RUNNING",
      current_turn: 3,
      max_turns: 6,
      logs: [
        { ts: "10:00:01", level: "info", text: "Started turn 1" },
        { ts: "10:00:05", level: "warn", text: "Retrying lint step" },
      ],
    },
    {
      run_id: "run-2",
      task: "Refactor build pipeline",
      status: "RUNNING",
      current_turn: 2,
      max_turns: 6,
      logs: [{ ts: "10:00:02", level: "info", text: "Checking build" }],
    },
  ]);
  sandbox.renderSupervisorRuns();
  assert.equal(dom.document.activeElement, toggleBtn1, "Focus must stay on Logs button when new log lines append");
  assert.equal(console1.children.length, 2);
  assert.equal(console1.children[0], firstLogNodeBefore, "Old log line node must remain intact so role=log does not re-announce it");
  assert.equal(console1.children[1].classList.contains("is-warn"), true);
  assert.equal(dom.getInnerHtmlWriteCount(), 0);
}

async function assertCoworkTasksPollingContract(env) {
  const { dom, sandbox } = env;
  env.getSoloDispatchErrors().set("task-1", "Bridge timeout");
  env.setTasks([
    {
      task_id: "task-1",
      title: "Generate report",
      status: "RUNNING",
      checklist: [{ completed: true }, { completed: false }],
    },
    {
      task_id: "task-2",
      title: "Index docs",
      status: "PAUSED",
      checklist: [{ completed: false }],
    },
    {
      task_id: "task-3",
      title: "Ship release",
      status: "COMPLETED",
      workspace_dir: "/tmp/proj",
      checklist: [{ completed: true }],
    },
  ]);

  await sandbox.loadCoworkTasks();
  assert.equal(dom.getInnerHtmlWriteCount(), 0, "loadCoworkTasks must not use innerHTML");

  const rows = dom.tasksTable.querySelectorAll(".cowork-task-row");
  assert.equal(rows.length, 3);

  // Verify unique task-qualified aria-labels starting with visible button text
  const expectedLabels = [
    [".btn-retry-task", "Retry Generate report (#task-1)", rows[0]],
    [".btn-graph-task", "Graph Generate report (#task-1)", rows[0]],
    [".btn-handoff-task", "Handoff Generate report (#task-1)", rows[0]],
    [".btn-pause-task", "Pause Generate report (#task-1)", rows[0]],
    [".btn-cancel-task", "Cancel Generate report (#task-1)", rows[0]],
    [".btn-complete-task", "Mark Done Generate report (#task-1)", rows[0]],
    [".btn-graph-task", "Graph Index docs (#task-2)", rows[1]],
    [".btn-handoff-task", "Handoff Index docs (#task-2)", rows[1]],
    [".btn-resume-task", "Resume Index docs (#task-2)", rows[1]],
    [".btn-cancel-task", "Cancel Index docs (#task-2)", rows[1]],
    [".btn-package-cowork-skill", "Package Skill Ship release (#task-3)", rows[2]],
  ];
  const seenLabels = new Set();
  for (const [sel, expected, row] of expectedLabels) {
    const btn = row.querySelector(sel);
    assert.ok(btn, `Expected ${sel} button`);
    const actual = btn.getAttribute("aria-label");
    assert.equal(actual, expected);
    assert.ok(actual.startsWith(btn.textContent), `aria-label "${actual}" must start with visible text "${btn.textContent}"`);
    assert.equal(seenLabels.has(actual), false, `Duplicate aria-label detected: ${actual}`);
    seenLabels.add(actual);
  }

  // Focus Pause button and poll twice -> exact DOM node stays focused
  const pauseBtn = rows[0].querySelector(".btn-pause-task");
  pauseBtn.focus();
  assert.equal(dom.document.activeElement, pauseBtn);

  env.setTasks([
    {
      task_id: "task-1",
      title: "Generate report",
      status: "RUNNING",
      checklist: [{ completed: true }, { completed: true }],
    },
    {
      task_id: "task-2",
      title: "Index docs",
      status: "PAUSED",
      checklist: [{ completed: false }],
    },
    {
      task_id: "task-3",
      title: "Ship release",
      status: "COMPLETED",
      workspace_dir: "/tmp/proj",
      checklist: [{ completed: true }],
    },
  ]);
  await sandbox.loadCoworkTasks();
  await sandbox.loadCoworkTasks();
  assert.equal(dom.document.activeElement, pauseBtn, "Focused Pause button must survive multiple polls");
  assert.equal(dom.getInnerHtmlWriteCount(), 0);

  // Delegated click listener fires exactly once after multiple polls
  const handoffBtn = rows[0].querySelector(".btn-handoff-task");
  await handoffBtn.click();
  assert.equal(env.handoffCalls.length, 1, "Delegated click listener must fire once, not once per poll");
}

const TEST_CASES = {
  async supervisor_polling_preserves_focus_aria_controls_and_incremental_logs() {
    const env = loadActiveRunsEnv();
    assertSupervisorPollingContract(env);

    // Delegated toggle click works once after multiple polls
    const toggleBtn = env.dom.supContainer.querySelector(".btn-toggle-supervisor-logs");
    const console1 = env.dom.supContainer.querySelector(".supervisor-telemetry-console");
    assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");
    assert.equal(console1.classList.contains("hidden"), false);
    await toggleBtn.click();
    assert.equal(toggleBtn.getAttribute("aria-expanded"), "false");
    assert.equal(console1.classList.contains("hidden"), true);
    await toggleBtn.click();
    assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");
    assert.equal(console1.classList.contains("hidden"), false);
  },

  async supervisor_stop_syncs_aria_label_and_focus_fallback() {
    const env = loadActiveRunsEnv();
    const { dom, sandbox } = env;
    env.setSupervisorRuns([
      {
        run_id: "run-stop-1",
        task: "Deploy patch",
        status: "RUNNING",
        current_turn: 1,
        max_turns: 4,
        logs: [],
      },
    ]);
    sandbox.renderSupervisorRuns();

    const row = dom.supContainer.querySelector(".supervisor-run-row");
    const logsBtn = row.querySelector(".btn-toggle-supervisor-logs");
    const stopBtn = row.querySelector(".btn-stop-supervisor");

    // 1. Failing stop request: transient label + safe focus shift + error recovery label
    let sawStoppingLabel = "";
    env.setStopFetchHandler(async () => {
      sawStoppingLabel = stopBtn.getAttribute("aria-label");
      assert.equal(stopBtn.textContent, "Stopping...");
      assert.equal(stopBtn.disabled, true);
      assert.equal(dom.document.activeElement, logsBtn, "Disabling focused Stop button must move focus to Logs button");
      return {
        ok: false,
        status: 500,
        json: async () => ({ success: false, error: "Temporary failure" }),
      };
    });

    stopBtn.focus();
    await stopBtn.click();
    assert.equal(sawStoppingLabel, "Stopping Deploy patch (run-stop-1)");
    assert.equal(stopBtn.disabled, false);
    assert.equal(stopBtn.textContent, "Stop Supervisor");
    assert.equal(stopBtn.getAttribute("aria-label"), "Stop Supervisor Deploy patch (run-stop-1)");

    // 2. Successful transition to STOPPED removes Stop button and keeps focus on Logs button
    env.setStopFetchHandler(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        run: {
          run_id: "run-stop-1",
          task: "Deploy patch",
          status: "STOPPED",
          current_turn: 1,
          max_turns: 4,
          logs: [],
        },
      }),
    }));
    stopBtn.focus();
    await stopBtn.click();
    assert.equal(row.querySelector(".btn-stop-supervisor"), null);
    assert.equal(dom.document.activeElement, logsBtn);
  },

  async cowork_tasks_polling_preserves_focus_labels_and_delegated_clicks() {
    const env = loadActiveRunsEnv();
    await assertCoworkTasksPollingContract(env);
  },

  async focus_fallback_chain_and_no_external_focus_theft() {
    const env = loadActiveRunsEnv();
    const { dom, sandbox } = env;

    env.setTasks([
      { task_id: "t-1", title: "Alpha task", status: "RUNNING", checklist: [] },
      { task_id: "t-2", title: "Beta task", status: "RUNNING", checklist: [] },
    ]);
    await sandbox.loadCoworkTasks();

    // A. Same-row replacement: Pause focused -> task transitions to PAUSED -> focus moves to Resume
    const row1 = dom.tasksTable.querySelector('[data-task-id="t-1"]');
    const pauseBtn = row1.querySelector(".btn-pause-task");
    pauseBtn.focus();
    assert.equal(dom.document.activeElement, pauseBtn);

    env.setTasks([
      { task_id: "t-1", title: "Alpha task", status: "PAUSED", checklist: [] },
      { task_id: "t-2", title: "Beta task", status: "RUNNING", checklist: [] },
    ]);
    await sandbox.loadCoworkTasks();
    const resumeBtn = row1.querySelector(".btn-resume-task");
    assert.ok(resumeBtn, "Resume button should replace Pause");
    assert.equal(dom.document.activeElement, resumeBtn, "Focus must move to replacement Resume button in same row");
    assert.equal(resumeBtn.focusCalls[resumeBtn.focusCalls.length - 1].preventScroll, true);

    // B. Row removal -> first focusable button in adjacent row
    env.setTasks([
      { task_id: "t-2", title: "Beta task", status: "RUNNING", checklist: [] },
    ]);
    await sandbox.loadCoworkTasks();
    const row2FirstBtn = dom.tasksTable.querySelector('[data-task-id="t-2"]').querySelector("button");
    assert.equal(dom.document.activeElement, row2FirstBtn, "Focus must fall back to first button in adjacent row");

    // C. All rows removed -> #cowork-active-runs-title with tabindex="-1"
    env.setTasks([]);
    await sandbox.loadCoworkTasks();
    assert.equal(dom.document.activeElement, dom.heading, "Focus must fall back to #cowork-active-runs-title");
    assert.equal(dom.heading.getAttribute("tabindex"), "-1");

    // D. Focus outside monitor must NEVER be stolen during polling
    dom.externalInput.focus();
    assert.equal(dom.document.activeElement, dom.externalInput);
    env.setTasks([{ task_id: "t-3", title: "Gamma", status: "RUNNING", checklist: [] }]);
    await sandbox.loadCoworkTasks();
    env.setSupervisorRuns([{ run_id: "r-9", task: "Bg run", status: "RUNNING", logs: [] }]);
    sandbox.renderSupervisorRuns();
    env.setTasks([]);
    await sandbox.loadCoworkTasks();
    env.setSupervisorRuns([]);
    sandbox.renderSupervisorRuns();
    assert.equal(dom.document.activeElement, dom.externalInput, "Polling must never steal focus from outside the monitor");
  },

  async hostile_xss_payloads_remain_text_only() {
    const env = loadActiveRunsEnv();
    const { dom, sandbox } = env;
    const xss = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>';

    env.setTasks([{ task_id: 'id"1', title: xss, status: "RUNNING", checklist: [] }]);
    await sandbox.loadCoworkTasks();

    env.setSupervisorRuns([
      {
        run_id: `run:${xss}`,
        task: xss,
        status: "RUNNING",
        logs: [{ ts: "10:00", level: "info", text: xss }],
      },
    ]);
    sandbox.renderSupervisorRuns();

    assert.equal(dom.getInnerHtmlWriteCount(), 0);
    assert.equal(dom.tasksTable.querySelector("script"), null);
    assert.equal(dom.tasksTable.querySelector("img"), null);
    assert.equal(dom.supContainer.querySelector("script"), null);
    assert.equal(dom.supContainer.querySelector("img"), null);
    assert.equal(dom.tasksTable.querySelector("strong").textContent, xss);
    assert.equal(dom.supContainer.querySelector("strong").textContent, xss);
    assert.equal(sandbox.__xss, undefined);
  },

  async negative_controls_catch_destructive_innerhtml_and_missing_a11y() {
    // 1. Destructive innerHTML in renderSupervisorRuns must fail supervisor polling assertion
    const brokenSupSrc = WORKSPACE_SRC.replace(
      "const existingRowsById = new Map();",
      "container.innerHTML = ''; const existingRowsById = new Map();"
    );
    assert.notEqual(brokenSupSrc, WORKSPACE_SRC, "Mutation must inject destructive innerHTML in workspace_providers.js");
    const brokenSupEnv = loadActiveRunsEnv({ workspaceSrc: brokenSupSrc });
    assert.throws(
      () => assertSupervisorPollingContract(brokenSupEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: destructive innerHTML in renderSupervisorRuns was not caught"
    );

    // 2. Destructive innerHTML in loadCoworkTasks must fail cowork tasks polling assertion
    const brokenTasksSrc = COWORK_SRC.replace(
      "const existingRowsById = new Map();",
      "tasksTable.innerHTML = ''; const existingRowsById = new Map();"
    );
    assert.notEqual(brokenTasksSrc, COWORK_SRC, "Mutation must inject destructive innerHTML in cowork_controller.js");
    const brokenTasksEnv = loadActiveRunsEnv({ coworkSrc: brokenTasksSrc });
    await assert.rejects(
      async () => assertCoworkTasksPollingContract(brokenTasksEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: destructive innerHTML in loadCoworkTasks was not caught"
    );

    // 3. Omitting aria-controls on .btn-toggle-supervisor-logs must fail assertion
    const missingAriaControlsSrc = WORKSPACE_SRC.replace(
      'refs.toggleLogsBtn.setAttribute("aria-controls", consoleId);',
      "// stripped aria-controls for negative control"
    );
    assert.notEqual(missingAriaControlsSrc, WORKSPACE_SRC);
    const missingAriaEnv = loadActiveRunsEnv({ workspaceSrc: missingAriaControlsSrc });
    assert.throws(
      () => assertSupervisorPollingContract(missingAriaEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: missing aria-controls was not caught"
    );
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
