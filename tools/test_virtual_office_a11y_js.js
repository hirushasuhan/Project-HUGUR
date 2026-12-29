#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js tests and failing negative controls for
 * Virtual Office & Agency Directory in-place DOM reconciliation, focus
 * preservation (WCAG 2.2 SC 2.4.3), progressbar semantics (SC 4.1.2), and
 * ARIA live-region status/alert announcements (SC 4.1.3).
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("./_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const A11Y_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "a11y_live.js");
const APP_JS_SRC = readAllUiModulesSource();
const A11Y_JS_SRC = fs.readFileSync(A11Y_JS_PATH, "utf8");

function sliceBetween(src, startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  assert.notEqual(startIdx, -1, `Could not find start marker: ${startMarker}`);
  const endIdx = src.indexOf(endMarker, startIdx);
  assert.notEqual(endIdx, -1, `Could not find end marker: ${endMarker}`);
  return src.slice(startIdx, endIdx);
}

function unescapeAttr(val) {
  return String(val || "")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&")
    .replace(/&bull;/g, "\u2022");
}

function createFakeDom() {
  const byId = new Map();
  let clockNow = () => 0;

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

  function matchSingleSelector(el, sel) {
    const s = sel.trim();
    if (!s) return false;
    if (s.startsWith("#")) return el.id === s.slice(1);
    const attrRe = /\[([^\]=]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
    let remaining = s;
    const attrs = [];
    let m;
    while ((m = attrRe.exec(s)) !== null) {
      attrs.push({ name: m[1].trim(), value: m[2] ?? m[3] ?? m[4] ?? null });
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
    if (node._id) {
      if (connected) byId.set(node._id, node);
      else if (byId.get(node._id) === node) byId.delete(node._id);
    }
    if (!connected && doc.activeElement === node) {
      doc.activeElement = body;
    }
    for (const ch of node.children) {
      setConnectedRecursive(ch, connected);
    }
  }

  function parseHtmlInto(parent, html) {
    const str = String(html || "");
    const tokenRe = /<(\/?)([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
    const stack = [parent];
    const voidTags = new Set(["input", "img", "br", "hr"]);
    let match;
    while ((match = tokenRe.exec(str)) !== null) {
      if (match[4] !== undefined) {
        const txt = unescapeAttr(match[4]);
        const cur = stack[stack.length - 1];
        if (cur && cur.children.length === 0) {
          cur._textContent += txt;
        }
        continue;
      }
      const isClose = match[1] === "/";
      const tag = match[2].toLowerCase();
      const attrStr = match[3] || "";
      if (isClose) {
        if (stack.length > 1) stack.pop();
        continue;
      }
      const el = new FakeElement(tag);
      const aRe = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
      let am;
      while ((am = aRe.exec(attrStr)) !== null) {
        const name = am[1];
        const rawVal = am[2] ?? am[3] ?? am[4] ?? "";
        if (name === "class") el.className = unescapeAttr(rawVal);
        else if (name === "id") el.id = unescapeAttr(rawVal);
        else if (name === "title") el.title = unescapeAttr(rawVal);
        else if (name === "disabled") el.disabled = true;
        else if (name === "type") el.type = unescapeAttr(rawVal);
        else el.setAttribute(name, unescapeAttr(rawVal));
      }
      stack[stack.length - 1].appendChild(el);
      const selfClose = /\/\s*$/.test(attrStr) || voidTags.has(tag);
      if (!selfClose) {
        stack.push(el);
      }
    }
  }

  class FakeElement {
    constructor(tagName) {
      this.tagName = String(tagName || "div").toUpperCase();
      this._id = "";
      this.className = "";
      this.classList = new ClassList(this);
      this.attributes = new Map();
      this.dataset = {};
      this.style = {};
      this.children = [];
      this.parentNode = null;
      this.isConnected = false;
      this._textContent = "";
      this._disabled = false;
      this.title = "";
      this.type = "";
      this.value = "";
      this.listeners = new Map();
      this.textWrites = [];
      this.focusCalls = 0;
    }

    get id() {
      return this._id;
    }
    set id(val) {
      if (this._id && byId.get(this._id) === this) byId.delete(this._id);
      this._id = String(val || "");
      if (this._id && this.isConnected) byId.set(this._id, this);
    }

    get parentElement() {
      return this.parentNode;
    }
    get childElementCount() {
      return this.children.length;
    }
    get firstElementChild() {
      return this.children[0] || null;
    }
    get lastElementChild() {
      return this.children[this.children.length - 1] || null;
    }

    get disabled() {
      return this._disabled;
    }
    set disabled(val) {
      this._disabled = Boolean(val);
      if (this._disabled) {
        this.attributes.set("disabled", "");
        if (doc.activeElement === this) {
          doc.activeElement = body;
        }
      } else {
        this.attributes.delete("disabled");
      }
    }

    get textContent() {
      if (this.children.length === 0) return this._textContent;
      return this.children.map((c) => c.textContent).join("");
    }
    set textContent(val) {
      const str = val === null || val === undefined ? "" : String(val);
      for (const ch of this.children.slice()) {
        ch.parentNode = null;
        setConnectedRecursive(ch, false);
      }
      this.children = [];
      this._textContent = str;
      this.textWrites.push({ value: str, at: clockNow() });
    }

    get innerHTML() {
      return this._textContent;
    }
    set innerHTML(val) {
      for (const ch of this.children.slice()) {
        ch.parentNode = null;
        setConnectedRecursive(ch, false);
      }
      this.children = [];
      this._textContent = "";
      parseHtmlInto(this, val);
    }

    setAttribute(name, value) {
      const key = String(name);
      const val = String(value);
      this.attributes.set(key, val);
      if (key === "id") this.id = val;
      if (key === "class") this.className = val;
      if (key === "title") this.title = val;
      if (key === "disabled") this.disabled = true;
    }
    getAttribute(name) {
      const key = String(name);
      if (key === "id") return this._id || null;
      if (key === "class") return this.className || null;
      if (key === "title") return this.title || null;
      return this.attributes.has(key) ? this.attributes.get(key) : null;
    }
    removeAttribute(name) {
      const key = String(name);
      this.attributes.delete(key);
      if (key === "disabled") this._disabled = false;
    }
    hasAttribute(name) {
      return this.attributes.has(String(name));
    }

    appendChild(child) {
      if (child.tagName === "#FRAGMENT") {
        for (const ch of child.children.slice()) {
          this.appendChild(ch);
        }
        return child;
      }
      if (child.parentNode) {
        const idx = child.parentNode.children.indexOf(child);
        if (idx !== -1) child.parentNode.children.splice(idx, 1);
      }
      child.parentNode = this;
      this.children.push(child);
      setConnectedRecursive(child, this.isConnected);
      return child;
    }

    insertBefore(child, refNode) {
      if (!refNode) return this.appendChild(child);
      const hadFocusInside = doc.activeElement && child.contains(doc.activeElement);
      if (child.parentNode) {
        const oldIdx = child.parentNode.children.indexOf(child);
        if (oldIdx !== -1) child.parentNode.children.splice(oldIdx, 1);
      }
      const refIdx = this.children.indexOf(refNode);
      child.parentNode = this;
      if (refIdx === -1) this.children.push(child);
      else this.children.splice(refIdx, 0, child);
      setConnectedRecursive(child, this.isConnected);
      // Real Chromium blurs focused descendants moved via insertBefore
      if (hadFocusInside) {
        doc.activeElement = body;
      }
      return child;
    }

    remove() {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx !== -1) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
      setConnectedRecursive(this, false);
    }

    replaceWith(nextEl) {
      if (!this.parentNode) return;
      const parent = this.parentNode;
      const idx = parent.children.indexOf(this);
      if (idx === -1) return;
      parent.children.splice(idx, 1, nextEl);
      nextEl.parentNode = parent;
      this.parentNode = null;
      setConnectedRecursive(this, false);
      setConnectedRecursive(nextEl, parent.isConnected);
    }

    contains(target) {
      let cur = target;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    }

    closest(selector) {
      let cur = this;
      while (cur) {
        if (matchesSelector(cur, selector)) return cur;
        cur = cur.parentNode;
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

    focus() {
      if (!this.isConnected || this._disabled) return;
      this.focusCalls += 1;
      doc.activeElement = this;
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }

    async click() {
      const fns = this.listeners.get("click") || [];
      for (const fn of fns) {
        await fn({ currentTarget: this, target: this });
      }
    }
  }

  const body = new FakeElement("body");
  body.isConnected = true;

  const doc = {
    body,
    activeElement: body,
    createElement(tag) {
      return new FakeElement(tag);
    },
    createDocumentFragment() {
      return new FakeElement("#FRAGMENT");
    },
    getElementById(id) {
      return byId.get(String(id)) || null;
    },
    addEventListener() {},
  };

  return {
    document: doc,
    body,
    FakeElement,
    setClockNow(fn) {
      clockNow = fn;
    },
  };
}

function buildHarness(options = {}) {
  const dom = createFakeDom();
  let nowMs = 2_000_000;
  let nextTimerId = 1;
  const timers = new Map();
  dom.setClockNow(() => nowMs);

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
      if (args.length === 0) super(nowMs);
      else super(...args);
    }
    static now() {
      return nowMs;
    }
  }

  // Mount minimal Virtual Office + Agency Directory skeleton
  const mk = (tag, id, cls, attrs = {}) => {
    const el = dom.document.createElement(tag);
    if (id) el.id = id;
    if (cls) el.className = cls;
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    return el;
  };

  const overallStatus = mk("span", "office-overall-status", "office-live-badge", {
    role: "status",
    "aria-live": "polite",
    "aria-atomic": "true",
  });
  overallStatus.textContent = "IDLE";
  const batonLabel = mk("span", "office-baton-label", "office-baton-label");
  batonLabel.textContent = "Ready — assign a goal above or pick a desk to inspect";
  const overallPct = mk("span", "office-overall-pct");
  overallPct.textContent = "0%";
  const overallTrack = mk("div", "office-overall-progress-track", "office-progress-track", {
    role: "progressbar",
    "aria-valuemin": "0",
    "aria-valuemax": "100",
    "aria-valuenow": "0",
    "aria-label": "Overall sprint completion",
  });
  const overallFill = mk("div", "office-overall-bar-fill", "office-progress-fill");
  overallTrack.appendChild(overallFill);

  const budgetText = mk("span", "office-budget-text");
  const budgetTrack = mk("div", "office-budget-progress-track", "office-budget-track", {
    role: "progressbar",
    "aria-valuemin": "0",
    "aria-valuemax": "100",
    "aria-valuenow": "0",
    "aria-label": "Sprint budget utilization",
  });
  const budgetFill = mk("div", "office-budget-fill", "office-budget-fill");
  budgetTrack.appendChild(budgetFill);
  const budgetStatus = mk("span", "office-budget-status", "office-budget-pill", {
    role: "status",
    "aria-live": "polite",
    "aria-atomic": "true",
  });
  budgetStatus.textContent = "OK";

  const pmRow = mk("div", "office-pm-row");
  const floorGrid = mk("div", "office-floor-grid");
  const inspStatus = mk("span", "office-insp-status", "office-role-status-pill", {
    role: "status",
    "aria-live": "polite",
    "aria-atomic": "true",
  });
  inspStatus.textContent = "WAITING";

  const ticketCount = mk("span", "office-ticket-count");
  const btnAddTicket = mk("button", "btn-add-ticket", "btn");
  const tabTickets = mk("button", "office-ctrl-tab-tickets", "deliv-tab-btn");
  const ticketBoard = mk("div", "office-ticket-board", "office-list-stack");
  const btnAddRoutine = mk("button", "btn-add-routine", "btn");
  const tabRoutines = mk("button", "office-ctrl-tab-routines", "deliv-tab-btn");
  const routinesList = mk("div", "office-routines-list", "office-list-stack");

  const agencySearch = mk("input", "agency-search-input");
  const agencyDivision = mk("select", "agency-division-filter");
  agencyDivision.value = "all";
  const agencyGrid = mk("div", "agency-catalog-grid", "skills-grid agency-catalog-grid");

  [
    overallStatus,
    batonLabel,
    overallPct,
    overallTrack,
    budgetText,
    budgetTrack,
    budgetStatus,
    pmRow,
    floorGrid,
    inspStatus,
    ticketCount,
    btnAddTicket,
    tabTickets,
    ticketBoard,
    btnAddRoutine,
    tabRoutines,
    routinesList,
    agencySearch,
    agencyDivision,
    agencyGrid,
  ].forEach((el) => dom.body.appendChild(el));

  let catalogAgents = [];
  const staffedIds = new Set();
  const toasts = [];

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
    Array,
    Map,
    Set,
    Promise,
    API_BASE: "http://127.0.0.1:8765",
    _lastOfficeControlSnapshot: null,
    _lastOfficeState: null,
    _lastRenderedTicketsSig: "",
    _lastRenderedRoutinesSig: "",
    _lastRenderedParaSig: "",
    _officeControlPanesBound: false,
    _officeDeskListenersBound: false,
    _selectedOfficeRole: "project_manager",
    _officeAutoFollow: true,
    _activeOfficeRunId: "run-1",
    _lastOfficeWireHandoffKey: "",
    _lastOfficeWireLayoutKey: "",
    OFFICE_ROLE_UI: {
      project_manager: { badge: "PM", shortTitle: "Project Manager", fullTitle: "Product & Project Manager" },
      senior_developer: { badge: "DEV", shortTitle: "Senior Dev", fullTitle: "Senior Developer" },
      qa_engineer: { badge: "QA", shortTitle: "QA Auditor", fullTitle: "QA Auditor" },
    },
    OFFICE_DESK_ORDER: ["senior_developer", "qa_engineer"],
    escapeHtml(str) {
      return String(str === null || str === undefined ? "" : str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    },
    getOfficeRoleIconSvg() {
      return "";
    },
    syncOfficeRosterSelectors() {},
    renderOfficeWires() {},
    ensureOfficeControlPaneListeners() {},
    getFilteredAgencyAgents(q) {
      const needle = String(q || "").trim().toLowerCase();
      if (!needle) return catalogAgents.slice();
      return catalogAgents.filter((a) => String(a.name || "").toLowerCase().includes(needle));
    },
    isCatalogAgentStaffed(ag) {
      return staffedIds.has(String(ag.id));
    },
    buildCatalogHirePayload(ag) {
      return { id: ag.id, title: ag.name };
    },
    showToast(msg, type, title) {
      toasts.push({ msg, type, title });
    },
    switchTab() {},
    chatInput: null,
    invalidateSkillsCache() {},
    async fetchOfficeStatusOnce() {},
    async fetchOfficeControlPlane() {},
    async loadTeamRoster() {},
    async fetch(url, init) {
      if (String(url).endsWith("/api/team/hire")) {
        const body = JSON.parse(init.body);
        staffedIds.add(String(body.id));
        return {
          async json() {
            return { success: true, org_chart: {} };
          },
        };
      }
      return {
        async json() {
          return { success: true };
        },
      };
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  if (options.withA11y !== false) {
    vm.runInNewContext(A11Y_JS_SRC, sandbox, { filename: "desktop/ui/a11y_live.js" });
  }

  let controlSlice = sliceBetween(
    APP_JS_SRC,
    "function _focusAdjacentOfficeControl(",
    "const paraEl = document.getElementById(\"office-para-list\");"
  ) + "\n}\n";
  let stageSlice = sliceBetween(
    APP_JS_SRC,
    "function _syncOfficeProgressBar(",
    "function stopOfficePolling()"
  );
  let agencySlice = sliceBetween(
    APP_JS_SRC,
    "function patchAgencyDirectoryCard(",
    "let mcpVerifiedCatalog = [];"
  );

  if (typeof options.mutateControlSlice === "function") {
    controlSlice = options.mutateControlSlice(controlSlice);
  }
  if (typeof options.mutateAgencySlice === "function") {
    agencySlice = options.mutateAgencySlice(agencySlice);
  }

  vm.runInNewContext(controlSlice, sandbox, { filename: "desktop/ui/app.js#office-control" });
  vm.runInNewContext(stageSlice, sandbox, { filename: "desktop/ui/app.js#office-stage" });
  vm.runInNewContext(agencySlice, sandbox, { filename: "desktop/ui/app.js#agency-directory" });

  return {
    sandbox,
    document: dom.document,
    body: dom.body,
    advance,
    setCatalogAgents(list) {
      catalogAgents = list;
    },
    staffedIds,
    toasts,
  };
}

function nonEmptyWrites(el) {
  return el.textWrites.filter((w) => w.value !== "").map((w) => w.value);
}

function assertTicketFocusRetainedOnUpdate(env) {
  env.sandbox.renderOfficeControlPanes({
    tickets: {
      tickets: [
        { ticket_id: "HUG-1", status: "todo", title: "Initial title", assignee_role: "senior_developer" },
        { ticket_id: "HUG-2", status: "todo", title: "Second ticket", assignee_role: "qa_engineer" },
      ],
    },
  });
  const board = env.document.getElementById("office-ticket-board");
  const row1Before = board.querySelector('[data-ticket-id="HUG-1"]');
  const runBtn1Before = row1Before.querySelector('[data-run-ticket="HUG-1"]');
  assert.ok(row1Before && runBtn1Before, "Ticket row and Run button must render");
  runBtn1Before.focus();
  assert.equal(env.document.activeElement, runBtn1Before);

  // Live update: status, title, lock owner, and blocker change
  env.sandbox.renderOfficeControlPanes({
    tickets: {
      tickets: [
        {
          ticket_id: "HUG-1",
          status: "in_progress",
          title: "Updated title",
          checked_out_by: "senior_developer",
          blocked_by: ["HUG-0"],
        },
        { ticket_id: "HUG-2", status: "todo", title: "Second ticket", assignee_role: "qa_engineer" },
      ],
    },
  });

  const row1After = board.querySelector('[data-ticket-id="HUG-1"]');
  const runBtn1After = row1After.querySelector('[data-run-ticket="HUG-1"]');
  assert.equal(row1After, row1Before, "Ticket row element must be patched in place");
  assert.equal(runBtn1After, runBtn1Before, "Focused Run button must not be detached");
  assert.equal(env.document.activeElement, runBtn1Before, "Keyboard focus must stay on Run button");
  assert.equal(row1After.querySelector(".office-ticket-status").textContent, "in_progress");
  assert.equal(row1After.querySelector('[data-ticket-field="title"]').textContent, "Updated title");
  assert.equal(row1After.querySelector('[data-ticket-field="owner"]').textContent, "lock: senior_developer");
  assert.equal(row1After.querySelector('[data-ticket-field="blockers"]').textContent, "blocked by: HUG-0");
  assert.equal(runBtn1After.getAttribute("data-ticket-title"), "Updated title");
}

async function assertAgencyHireFocusMovesToChat(env) {
  env.setCatalogAgents([
    { id: "sec-auditor", short_alias: "sec-auditor", name: "Security Auditor", division: "Engineering", nexus_role: "auditor", description: "Checks security" },
    { id: "ui-craft", short_alias: "ui-craft", name: "UI Craft", division: "Design", nexus_role: "designer", description: "Polishes UI" },
  ]);
  env.sandbox.renderAgencyDirectory();

  const grid = env.document.getElementById("agency-catalog-grid");
  const card1Before = grid.querySelector('[data-agency-id="sec-auditor"]');
  assert.ok(card1Before, "Agency card must have data-agency-id");
  const hireBtn = card1Before.querySelector(".btn-hire-agency-office");
  const chatBtn = card1Before.querySelector(".btn-use-agency-chat");
  hireBtn.focus();
  assert.equal(env.document.activeElement, hireBtn);

  await hireBtn.click();

  const card1After = grid.querySelector('[data-agency-id="sec-auditor"]');
  assert.equal(card1After, card1Before, "Agency card must be reconciled in place on hire");
  assert.equal(hireBtn.disabled, true, "Hire button must become disabled when staffed");
  assert.equal(hireBtn.textContent, "Staffed in Office");
  assert.ok(card1After.querySelector(".office-staffed-badge"), "Staffed badge must be added in place");
  assert.equal(
    env.document.activeElement,
    chatBtn,
    "When focused Hire button becomes disabled, focus must move to .btn-use-agency-chat on the same card"
  );
}

const TEST_CASES = {
  ticket_rows_patch_in_place_and_focus_fallback() {
    const env = buildHarness();
    assertTicketFocusRetainedOnUpdate(env);

    const board = env.document.getElementById("office-ticket-board");
    const runBtn2 = board.querySelector('[data-run-ticket="HUG-2"]');

    // Transition focused HUG-1 to done -> Run button removed -> focus moves to HUG-2 Run button
    env.sandbox.renderOfficeControlPanes({
      tickets: {
        tickets: [
          { ticket_id: "HUG-1", status: "done", title: "Updated title", assignee_role: "senior_developer" },
          { ticket_id: "HUG-2", status: "todo", title: "Second ticket", assignee_role: "qa_engineer" },
        ],
      },
    });
    assert.equal(board.querySelector('[data-run-ticket="HUG-1"]'), null);
    assert.equal(env.document.activeElement, runBtn2, "Focus must move to adjacent Run button when ticket completes");

    // Empty ticket list -> focus falls back to #btn-add-ticket instead of document.body
    env.sandbox.renderOfficeControlPanes({ tickets: { tickets: [] } });
    assert.equal(
      env.document.activeElement,
      env.document.getElementById("btn-add-ticket"),
      "Focus must fall back to #btn-add-ticket when ticket board empties"
    );
  },

  routine_rows_reconcile_in_place_and_focus_fallback() {
    const env = buildHarness();
    env.sandbox.renderOfficeControlPanes({
      routines: [
        { id: "rt-1", status: "active", title: "Hourly QA", assignee_role: "qa_engineer", cadence: "hourly", activity_gated: true },
        { id: "rt-2", status: "paused", title: "Daily Audit", assignee_role: "explorer", cadence: "daily", activity_gated: false },
      ],
    });
    const list = env.document.getElementById("office-routines-list");
    const row1Before = list.querySelector('[data-routine-id="rt-1"]');
    const toggle1Before = row1Before.querySelector('[data-toggle-routine="rt-1"]');
    toggle1Before.focus();
    assert.equal(env.document.activeElement, toggle1Before);
    assert.equal(toggle1Before.textContent, "Pause");

    // Toggle status active -> paused and clear activity_gated
    env.sandbox.renderOfficeControlPanes({
      routines: [
        { id: "rt-1", status: "paused", title: "Hourly QA v2", assignee_role: "qa_engineer", cadence: "hourly", activity_gated: false },
        { id: "rt-2", status: "paused", title: "Daily Audit", assignee_role: "explorer", cadence: "daily", activity_gated: false },
      ],
    });
    const row1After = list.querySelector('[data-routine-id="rt-1"]');
    const toggle1After = row1After.querySelector('[data-toggle-routine="rt-1"]');
    assert.equal(row1After, row1Before, "Routine row must be reconciled in place");
    assert.equal(toggle1After, toggle1Before, "Routine toggle button must stay attached");
    assert.equal(env.document.activeElement, toggle1Before, "Focus must stay on routine toggle button");
    assert.equal(toggle1After.textContent, "Activate");
    assert.equal(row1After.querySelector('[data-routine-field="gate"]'), null);

    // Remove focused routine rt-1 -> focus moves to rt-2 control
    env.sandbox.renderOfficeControlPanes({
      routines: [
        { id: "rt-2", status: "paused", title: "Daily Audit", assignee_role: "explorer", cadence: "daily", activity_gated: false },
      ],
    });
    const row2 = list.querySelector('[data-routine-id="rt-2"]');
    assert.equal(row2.contains(env.document.activeElement), true, "Focus must move to remaining routine row");
  },

  async agency_directory_reconciles_and_moves_focus_on_hire() {
    const env = buildHarness();
    await assertAgencyHireFocusMovesToChat(env);

    // Filtering to 0 matches while focused inside grid moves focus to #agency-search-input
    const searchEl = env.document.getElementById("agency-search-input");
    searchEl.value = "nonexistent-agent-xyz";
    env.sandbox.renderAgencyDirectory();
    assert.equal(
      env.document.activeElement,
      searchEl,
      "Emptying #agency-catalog-grid while focused inside must move focus to #agency-search-input"
    );
  },

  virtual_office_aria_progressbars_and_live_announcements() {
    const env = buildHarness();
    const politeEl = env.document.getElementById(env.sandbox.HugurA11y.POLITE_ID);
    const assertiveEl = env.document.getElementById(env.sandbox.HugurA11y.ASSERTIVE_ID);
    const batonEl = env.document.getElementById("office-baton-label");

    // Baton label must NOT carry inline aria-live to prevent double-speaking
    assert.equal(batonEl.getAttribute("aria-live"), null);

    // Running sprint with rapid baton handoffs
    env.sandbox.renderVirtualOfficeStage({
      status: "RUNNING",
      active_role: "senior_developer",
      overall_progress_pct: 42,
      roles: {
        project_manager: { status: "DONE", progress_pct: 100, current_task: "Planned sprint" },
        senior_developer: { status: "WORKING", progress_pct: 55, current_task: "Step A" },
        qa_engineer: { status: "WAITING", progress_pct: 0, current_task: "Standing by" },
      },
      budget: { calls_used: 14, calls_limit: 28, est_tokens_used: 60000, token_budget: 120000, utilization_pct: 50, status: "healthy" },
    });

    const overallTrack = env.document.getElementById("office-overall-progress-track");
    const budgetTrack = env.document.getElementById("office-budget-progress-track");
    const devDeskCard = env.document.getElementById("office-floor-grid").querySelector('[data-office-role="senior_developer"]');
    const devDeskBar = devDeskCard && devDeskCard.querySelector(".office-desk-bar");

    assert.equal(overallTrack.getAttribute("role"), "progressbar");
    assert.equal(overallTrack.getAttribute("aria-valuenow"), "42");
    assert.equal(overallTrack.getAttribute("aria-valuetext"), "42% (RUNNING)");
    assert.equal(budgetTrack.getAttribute("role"), "progressbar");
    assert.equal(budgetTrack.getAttribute("aria-valuenow"), "50");
    assert.equal(devDeskBar.getAttribute("role"), "progressbar");
    assert.equal(devDeskBar.getAttribute("aria-valuenow"), "55");
    assert.equal(devDeskBar.getAttribute("aria-label"), "Senior Dev progress");

    env.advance(35);
    assert.deepEqual(nonEmptyWrites(politeEl), ["Currently with Senior Dev: Step A"]);

    // Rapid burst of baton handoffs inside 400ms throttle window coalesces to trailing message
    env.advance(50);
    env.sandbox.renderVirtualOfficeStage({
      status: "RUNNING",
      active_role: "senior_developer",
      overall_progress_pct: 60,
      roles: {
        senior_developer: { status: "WORKING", progress_pct: 75, current_task: "Step B" },
      },
    });
    env.advance(50);
    env.sandbox.renderVirtualOfficeStage({
      status: "RUNNING",
      active_role: "qa_engineer",
      overall_progress_pct: 80,
      roles: {
        senior_developer: { status: "DONE", progress_pct: 100, current_task: "Finished" },
        qa_engineer: { status: "WORKING", progress_pct: 30, current_task: "Verifying tests" },
      },
    });
    assert.equal(devDeskBar.getAttribute("aria-valuenow"), "100");
    env.advance(400);
    assert.deepEqual(nonEmptyWrites(politeEl), [
      "Currently with Senior Dev: Step A",
      "Currently with QA Auditor: Verifying tests",
    ]);

    // Sprint failure and budget hold escalate via role="alert" + announceAlert
    env.sandbox.renderVirtualOfficeStage({
      status: "FAILED",
      error: "Build exited 1",
      active_role: "qa_engineer",
      overall_progress_pct: 80,
      roles: {
        qa_engineer: { status: "ERROR", progress_pct: 30, current_task: "Test failed" },
      },
      budget: { calls_used: 28, calls_limit: 28, est_tokens_used: 120000, token_budget: 120000, utilization_pct: 100, status: "paused_hold", paused_hold: true },
    });
    const overallStatus = env.document.getElementById("office-overall-status");
    const budgetStatus = env.document.getElementById("office-budget-status");
    const inspStatus = env.document.getElementById("office-insp-status");
    assert.equal(overallStatus.getAttribute("role"), "alert");
    assert.equal(overallStatus.getAttribute("aria-live"), "assertive");
    assert.equal(budgetStatus.getAttribute("role"), "alert");
    assert.equal(budgetStatus.getAttribute("aria-live"), "assertive");
    assert.equal(inspStatus.getAttribute("role"), "alert");
    env.advance(35);
    assert.ok(
      nonEmptyWrites(assertiveEl).some((m) => m.includes("Sprint failed: Build exited 1") || m.includes("Sprint budget hold reached")),
      "Assertive live region must receive sprint failure / budget hold escalations"
    );

    // Fallback when window.HugurA11y is absent must not throw and still updates ARIA attributes
    const noA11yEnv = buildHarness({ withA11y: false });
    noA11yEnv.sandbox.renderVirtualOfficeStage({
      status: "RUNNING",
      active_role: "senior_developer",
      overall_progress_pct: 73,
      roles: { senior_developer: { status: "WORKING", progress_pct: 61, current_task: "Coding" } },
    });
    assert.equal(
      noA11yEnv.document.getElementById("office-overall-progress-track").getAttribute("aria-valuenow"),
      "73"
    );
  },

  async negative_control_destructive_dom_breaks_focus_and_hostile_text_safe() {
    // Negative control 1: reverting ticket row patch to rowEl.replaceWith(nextEl) MUST fail focus check
    const brokenTicketEnv = buildHarness({
      mutateControlSlice(src) {
        const mutated = src.replace(
          "const patchRes = patchOfficeTicketRow(rowEl, tk);",
          "const tmp2 = document.createElement('div'); tmp2.innerHTML = buildOfficeTicketRowHtml(tk).trim(); rowEl.replaceWith(tmp2.firstElementChild); const patchRes = { removedFocusedRunBtn: false };"
        );
        assert.notEqual(mutated, src, "Negative control mutation must modify ticket patch site");
        return mutated;
      },
    });
    assert.throws(
      () => assertTicketFocusRetainedOnUpdate(brokenTicketEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: replaceWith regression was not caught by focus-retention assertion"
    );

    // Negative control 2: reverting renderAgencyDirectory to grid.innerHTML = "" MUST fail focus check
    const brokenAgencyEnv = buildHarness({
      mutateAgencySlice(src) {
        const mutated = src.replace(
          "const existingById = new Map();",
          'grid.innerHTML = ""; const existingById = new Map();'
        );
        assert.notEqual(mutated, src, "Negative control mutation must modify agency directory reconciliation");
        return mutated;
      },
    });
    await assert.rejects(
      async () => assertAgencyHireFocusMovesToChat(brokenAgencyEnv),
      (err) => err instanceof assert.AssertionError,
      "Negative control failed: grid.innerHTML wipe was not caught by agency focus assertion"
    );

    // Hostile payload safety: literal HTML strings remain plain text with zero injected elements
    const safeEnv = buildHarness();
    const hostile = '<img src=x onerror="alert(1)"><script>pwn()</script>';
    safeEnv.sandbox.renderOfficeControlPanes({
      tickets: { tickets: [{ ticket_id: "HUG-X", status: "todo", title: "Safe", assignee_role: "dev" }] },
      routines: [{ id: "rt-x", status: "active", title: "Safe", assignee_role: "qa", cadence: "daily" }],
    });
    safeEnv.sandbox.renderOfficeControlPanes({
      tickets: { tickets: [{ ticket_id: "HUG-X", status: "in_progress", title: hostile, checked_out_by: hostile }] },
      routines: [{ id: "rt-x", status: "paused", title: hostile, assignee_role: hostile, cadence: "daily" }],
    });
    const board = safeEnv.document.getElementById("office-ticket-board");
    const routines = safeEnv.document.getElementById("office-routines-list");
    assert.equal(board.querySelector('[data-ticket-field="title"]').textContent, hostile);
    assert.equal(routines.querySelector('[data-routine-field="title"]').textContent, hostile);
    assert.equal(board.querySelectorAll("img").length, 0);
    assert.equal(board.querySelectorAll("script").length, 0);
    assert.equal(routines.querySelectorAll("img").length, 0);
    assert.equal(routines.querySelectorAll("script").length, 0);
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
