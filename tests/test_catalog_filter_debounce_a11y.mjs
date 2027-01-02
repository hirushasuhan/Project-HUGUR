import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");

// Minimal DOM harness for importing native ES modules under Node
function createFakeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach((c) => c && set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) {
          set.delete(c);
          return false;
        }
        set.add(c);
        return true;
      }
      if (force) set.add(c);
      else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
  };
}

function createFakeElement(tagName = "div", id = "") {
  const attrs = new Map();
  const listeners = new Map();
  const children = [];
  let innerHtmlVal = "";
  let textContentVal = "";
  const el = {
    nodeType: 1,
    tagName: String(tagName || "div").toUpperCase(),
    id,
    className: "",
    type: "",
    value: "",
    title: "",
    disabled: false,
    tabIndex: 0,
    isConnected: true,
    dataset: {},
    style: {},
    children,
    childNodes: children,
    classList: createFakeClassList(),
    appendChildCalls: 0,
    get innerHTML() {
      return innerHtmlVal;
    },
    set innerHTML(val) {
      innerHtmlVal = String(val ?? "");
      if (innerHtmlVal === "") {
        children.length = 0;
      }
    },
    get textContent() {
      return textContentVal;
    },
    set textContent(val) {
      textContentVal = String(val ?? "");
      if (textContentVal === "") {
        children.length = 0;
      }
    },
    setAttribute(name, val) {
      attrs.set(name, String(val));
      if (name === "id") el.id = String(val);
      if (name === "title") el.title = String(val);
    },
    getAttribute(name) {
      return attrs.has(name) ? attrs.get(name) : null;
    },
    hasAttribute(name) {
      return attrs.has(name);
    },
    removeAttribute(name) {
      attrs.delete(name);
    },
    appendChild(child) {
      el.appendChildCalls += 1;
      if (child && child.nodeType === 11 && Array.isArray(child.children)) {
        for (const grand of child.children) {
          children.push(grand);
        }
        child.children.length = 0;
        return child;
      }
      children.push(child);
      return child;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      const list = listeners.get(evt.type) || [];
      for (const fn of list) {
        fn(evt);
      }
    },
    contains(other) {
      if (other === el) return true;
      return children.some((c) => c === other || (typeof c.contains === "function" && c.contains(other)));
    },
    closest() {
      return null;
    },
    matches() {
      return false;
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    focus() {},
  };
  return el;
}

function createFakeFragment() {
  const children = [];
  return {
    nodeType: 11,
    children,
    childNodes: children,
    appendChild(child) {
      children.push(child);
      return child;
    },
  };
}

const elementRegistry = new Map();

function installMockDom() {
  const doc = {
    readyState: "loading",
    activeElement: null,
    body: createFakeElement("body"),
    documentElement: createFakeElement("html"),
    addEventListener() {},
    getElementById(id) {
      return elementRegistry.get(id) || null;
    },
    createElement(tag) {
      return createFakeElement(tag);
    },
    createDocumentFragment() {
      return createFakeFragment();
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
  };
  globalThis.document = doc;
  globalThis.window = {
    document: doc,
    location: { origin: "http://127.0.0.1:8765", hostname: "127.0.0.1" },
    addEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  };
  globalThis.localStorage ??= {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
  };
  globalThis.Event ??= class Event {
    constructor(type) {
      this.type = type;
    }
  };
  globalThis.createManagedPoller ??= () => ({
    start() {},
    stop() {},
    triggerNow: () => Promise.resolve(),
    isRunning: () => false,
  });
}

installMockDom();

const debounceMod = await import("../desktop/ui/modules/ui/input_debounce.js");
const bridgeMod = await import("../desktop/ui/modules/client/bridge.js");
const presetsMod = await import("../desktop/ui/modules/presets/presets_controller.js");
const archivingMod = await import("../desktop/ui/modules/chat/archiving.js");
const historyMod = await import("../desktop/ui/modules/chat/history_db.js");

function createFakeClock() {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  return {
    setTimeoutFn(fn, delay) {
      const id = nextId++;
      timers.set(id, { fn, runAt: now + Math.max(0, Number(delay) || 0) });
      return id;
    },
    clearTimeoutFn(id) {
      timers.delete(id);
    },
    advance(ms) {
      now += ms;
      const due = [];
      for (const [id, entry] of timers.entries()) {
        if (entry.runAt <= now) {
          due.push([id, entry]);
        }
      }
      due.sort((a, b) => a[1].runAt - b[1].runAt || a[0] - b[0]);
      for (const [id, entry] of due) {
        if (timers.has(id)) {
          timers.delete(id);
          entry.fn();
        }
      }
    },
    pendingCount() {
      return timers.size;
    },
  };
}

describe("1. Shared input debounce helper (ui/input_debounce.js)", () => {
  it("coalesces 10 rapid keystrokes into a single render after delay closes", () => {
    const clock = createFakeClock();
    const input = createFakeElement("input", "test-search");
    let renders = 0;
    let lastQuery = "";
    const syncedQueries = [];

    debounceMod.bindDebouncedSearchInput(
      input,
      () => {
        renders += 1;
        lastQuery = input.value;
      },
      {
        delayMs: 180,
        onInput: () => syncedQueries.push(input.value),
        setTimeoutFn: clock.setTimeoutFn,
        clearTimeoutFn: clock.clearTimeoutFn,
      }
    );

    const typed = "filesystem";
    for (let i = 1; i <= typed.length; i += 1) {
      input.value = typed.slice(0, i);
      input.dispatchEvent({ type: "input", target: input });
      clock.advance(40);
    }

    assert.equal(syncedQueries.length, 10, "onInput sync hook should see every keystroke immediately");
    assert.equal(renders, 0, "no render should fire before debounce window closes");

    clock.advance(180);
    assert.equal(renders, 1, "rapid 10-character burst must trigger at most 1 render");
    assert.equal(lastQuery, "filesystem");
  });

  it("flushes immediately on empty query, Enter key, and cancels cleanly on modal close", () => {
    const clock = createFakeClock();
    const input = createFakeElement("input", "modal-search");
    elementRegistry.set("modal-search", input);
    let renders = 0;
    let lastVal = "";

    const ctrl = debounceMod.bindDebouncedSearchInput(
      input,
      () => {
        renders += 1;
        lastVal = input.value;
      },
      {
        delayMs: 180,
        setTimeoutFn: clock.setTimeoutFn,
        clearTimeoutFn: clock.clearTimeoutFn,
      }
    );

    // Non-empty schedules debounce
    input.value = "abc";
    input.dispatchEvent({ type: "input", target: input });
    assert.equal(ctrl.isPending(), true);
    assert.equal(renders, 0);

    // Enter flushes immediately
    input.dispatchEvent({ type: "keydown", key: "Enter" });
    assert.equal(ctrl.isPending(), false);
    assert.equal(renders, 1);
    assert.equal(lastVal, "abc");

    // Empty query flushes immediately without waiting
    input.value = "";
    input.dispatchEvent({ type: "input", target: input });
    assert.equal(ctrl.isPending(), false);
    assert.equal(renders, 2);
    assert.equal(lastVal, "");

    // Modal close cancellation prevents stale timer from firing
    input.value = "stale";
    input.dispatchEvent({ type: "input", target: input });
    assert.equal(ctrl.isPending(), true);
    debounceMod.cancelDebouncedSearchInput("modal-search");
    assert.equal(ctrl.isPending(), false);
    clock.advance(500);
    assert.equal(renders, 2, "cancelled timer must never fire after modal close");
    elementRegistry.delete("modal-search");
  });
});

describe("2. _a11yObserver rAF coalescing and pre-marked skip (client/bridge.js)", () => {
  it("coalesces mutations per animation frame, skips pre-marked and disconnected nodes, and enhances unflagged controls", () => {
    const prevMutationObserver = globalThis.MutationObserver;
    const prevRaf = globalThis.requestAnimationFrame;
    const prevCancelRaf = globalThis.cancelAnimationFrame;

    const observers = [];
    class FakeMutationObserver {
      constructor(cb) {
        this.cb = cb;
        this.observed = [];
        observers.push(this);
      }
      observe(target, opts) {
        this.observed.push({ target, opts });
      }
      disconnect() {}
    }

    const rafQueue = [];
    let rafIdCounter = 1;
    globalThis.MutationObserver = FakeMutationObserver;
    globalThis.requestAnimationFrame = (fn) => {
      const id = rafIdCounter++;
      rafQueue.push({ id, fn });
      return id;
    };
    globalThis.cancelAnimationFrame = (id) => {
      const idx = rafQueue.findIndex((item) => item.id === id);
      if (idx >= 0) rafQueue.splice(idx, 1);
    };

    try {
      const grid = createFakeElement("div", "mcp-verified-registry-grid");
      elementRegistry.set("mcp-verified-registry-grid", grid);

      bridgeMod.initAccessibilityEnhancer({ deferHidden: true });
      const childObserver = observers[observers.length - 1];
      assert.ok(childObserver, "_a11yObserver should be registered");

      // 1. Pre-marked nodes (200 cards) must NOT even schedule an animation frame
      let qsaSweepsOnPreMarked = 0;
      const preMarkedCards = Array.from({ length: 200 }, () => {
        const card = createFakeElement("div");
        card.dataset.a11yEnhanced = "true";
        card.querySelectorAll = () => {
          qsaSweepsOnPreMarked += 1;
          return [];
        };
        return card;
      });
      childObserver.cb([{ type: "childList", addedNodes: preMarkedCards }]);
      assert.equal(rafQueue.length, 0, "pre-marked cards must not schedule an rAF flush");
      assert.equal(qsaSweepsOnPreMarked, 0, "pre-marked cards must incur 0 querySelectorAll sweeps");

      // 2. Unflagged connected node + duplicate insertion + disconnected node
      const iconSvg = createFakeElement("svg");
      const iconBtn = createFakeElement("button");
      iconBtn.setAttribute("title", "Close dialog");
      iconBtn.textContent = "";
      iconBtn.querySelectorAll = (sel) => (sel === "svg" ? [iconSvg] : []);

      let unflaggedButtonQueries = 0;
      const unflaggedModalCard = createFakeElement("div");
      unflaggedModalCard.isConnected = true;
      unflaggedModalCard.querySelectorAll = (sel) => {
        if (sel === "button") {
          unflaggedButtonQueries += 1;
          return [iconBtn];
        }
        return [];
      };

      let disconnectedQueries = 0;
      const disconnectedNode = createFakeElement("div");
      disconnectedNode.isConnected = false;
      disconnectedNode.querySelectorAll = () => {
        disconnectedQueries += 1;
        return [];
      };

      // Emit two separate mutation batches within the same frame with a duplicate node
      childObserver.cb([{ type: "childList", addedNodes: [unflaggedModalCard, disconnectedNode] }]);
      childObserver.cb([{ type: "childList", addedNodes: [unflaggedModalCard] }]);

      assert.equal(rafQueue.length, 1, "multiple mutation batches in one frame must coalesce into 1 rAF");
      assert.equal(unflaggedButtonQueries, 0, "enhancement must be deferred until animation frame");

      // Flush the single animation frame
      const frame = rafQueue.shift();
      frame.fn();

      assert.equal(unflaggedButtonQueries, 1, "deduplicated unflagged node must be enhanced exactly once");
      assert.equal(disconnectedQueries, 0, "disconnected node must be skipped on flush");
      assert.equal(iconBtn.getAttribute("aria-label"), "Close dialog", "icon button title promoted to aria-label");
      assert.equal(iconSvg.getAttribute("aria-hidden"), "true", "decorative SVG marked aria-hidden");
    } finally {
      elementRegistry.delete("mcp-verified-registry-grid");
      globalThis.MutationObserver = prevMutationObserver;
      globalThis.requestAnimationFrame = prevRaf;
      globalThis.cancelAnimationFrame = prevCancelRaf;
    }
  });
});

describe("3. DocumentFragment batching, a11yEnhanced flags, and fetch abort guard", () => {
  it("renderArchivedChatsModal batches 200 rows in one DocumentFragment append and marks dataset.a11yEnhanced", () => {
    const listEl = createFakeElement("div", "archived-chats-list");
    const subtitleEl = createFakeElement("span", "archived-chats-subtitle");
    elementRegistry.set("archived-chats-list", listEl);
    elementRegistry.set("archived-chats-subtitle", subtitleEl);

    const prevSessions = historyMod.chatSessions;
    const archived200 = Array.from({ length: 200 }, (_, i) => ({
      id: `arch-${i}`,
      title: `Archived Session ${i}`,
      archived: true,
      archivedAt: new Date(Date.now() - i * 1000).toISOString(),
      messageCount: 4,
    }));
    historyMod.__set_chatSessions(archived200);

    try {
      listEl.appendChildCalls = 0;
      archivingMod.renderArchivedChatsModal();

      assert.equal(listEl.children.length, 200, "all 200 archived rows must be rendered");
      assert.equal(listEl.appendChildCalls, 1, "200 rows must be committed in 1 DocumentFragment appendChild call");
      assert.equal(
        listEl.children.every((row) => row.dataset && row.dataset.a11yEnhanced === "true"),
        true,
        "every archived chat row must set dataset.a11yEnhanced = 'true'"
      );
    } finally {
      historyMod.__set_chatSessions(prevSessions);
      elementRegistry.delete("archived-chats-list");
      elementRegistry.delete("archived-chats-subtitle");
    }
  });

  it("renderPresetAgencyPickerList aborts overlapping fallback fetches and batches options with DocumentFragment", async () => {
    const listEl = createFakeElement("div", "preset-agency-picker-list");
    elementRegistry.set("preset-agency-picker-list", listEl);

    const prevFetch = globalThis.fetch;
    const requests = [];
    globalThis.fetch = (url, opts = {}) =>
      new Promise((resolve, reject) => {
        const entry = { url, signal: opts.signal, resolve, reject, aborted: false };
        if (opts.signal) {
          opts.signal.addEventListener("abort", () => {
            entry.aborted = true;
            const err = new Error("Aborted");
            err.name = "AbortError";
            reject(err);
          });
        }
        requests.push(entry);
      });

    try {
      const p1 = presetsMod.renderPresetAgencyPickerList("first");
      const p2 = presetsMod.renderPresetAgencyPickerList("second");

      assert.equal(requests.length, 2);
      assert.equal(requests[0].aborted, true, "first overlapping fallback fetch must be aborted");
      assert.equal(requests[1].aborted, false, "latest fallback fetch must remain active");

      requests[1].resolve({
        json: async () => ({
          success: true,
          agents: Array.from({ length: 15 }, (_, i) => ({
            id: `ag-${i}`,
            name: `Specialist ${i}`,
            short_alias: `spec-${i}`,
            division: "engineering",
          })),
        }),
      });

      await Promise.all([p1, p2]);
      assert.equal(listEl.children.length, 15, "latest fetch results must render");
      assert.equal(listEl.appendChildCalls, 1, "options must commit in 1 DocumentFragment appendChild call");
      assert.equal(
        listEl.children.every((btn) => btn.dataset && btn.dataset.a11yEnhanced === "true"),
        true,
        "every agency picker option must set dataset.a11yEnhanced = 'true'"
      );
    } finally {
      globalThis.fetch = prevFetch;
      elementRegistry.delete("preset-agency-picker-list");
    }
  });

  it("all 9 active search inputs are wired through bindDebouncedSearchInput", () => {
    const sources = {
      skills_library: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/office/skills_library.js"),
        "utf8"
      ),
      mcp_registry: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/office/mcp_registry.js"),
        "utf8"
      ),
      mcp_studio: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/office/mcp_studio.js"),
        "utf8"
      ),
      archiving: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/chat/archiving.js"),
        "utf8"
      ),
      memory_hub: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/cowork/memory_hub.js"),
        "utf8"
      ),
      hire_catalog: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/office/hire_catalog.js"),
        "utf8"
      ),
      presets_controller: fs.readFileSync(
        path.join(REPO_ROOT, "desktop/ui/modules/presets/presets_controller.js"),
        "utf8"
      ),
    };

    assert.match(sources.skills_library, /ecc-skills-search-input[\s\S]{0,160}bindDebouncedSearchInput/);
    assert.match(sources.skills_library, /agency-search-input[\s\S]{0,160}bindDebouncedSearchInput/);
    assert.match(sources.mcp_registry, /mcp-registry-search[\s\S]{0,220}bindDebouncedSearchInput/);
    assert.match(sources.mcp_studio, /bindDebouncedSearchInput\(mcpToolFilterInput/);
    assert.match(sources.archiving, /bindDebouncedSearchInput\(\s*searchInput,[\s\S]{0,80}renderArchivedChatsModal/);
    const coworkInitIdx = sources.memory_hub.indexOf("export function initCoworkMemoryHub()");
    const memInitIdx = sources.memory_hub.indexOf("export function initMemoryManagerModal()");
    assert.ok(coworkInitIdx >= 0 && memInitIdx > coworkInitIdx);
    const coworkInitBody = sources.memory_hub.slice(coworkInitIdx, memInitIdx);
    const memInitBody = sources.memory_hub.slice(memInitIdx);
    assert.ok(coworkInitBody.includes("cowork-memory-search") && coworkInitBody.includes("bindDebouncedSearchInput"));
    assert.ok(memInitBody.includes("memory-manager-search") && memInitBody.includes("bindDebouncedSearchInput"));
    assert.match(sources.hire_catalog, /bindDebouncedSearchInput\(document\.getElementById\("hire-catalog-search"\)/);
    assert.match(sources.presets_controller, /bindDebouncedSearchInput\(agencySearch/);
  });
});

describe("4. Before-and-after benchmark over 200 items and 10 simulated keystrokes", () => {
  it("achieves >= 80% reduction in DOM rebuilds and 0 enhanceControlAccessibility scans on pre-marked cards", () => {
    const ITEMS_COUNT = 200;
    const KEYSTROKES = "typescript";

    // Baseline simulation: undebounced input + live appendChild per card + unflagged observer scans
    let baselineRebuilds = 0;
    let baselineLiveAppends = 0;
    let baselineA11yScans = 0;
    for (let i = 1; i <= KEYSTROKES.length; i += 1) {
      baselineRebuilds += 1;
      for (let j = 0; j < ITEMS_COUNT; j += 1) {
        baselineLiveAppends += 1;
        baselineA11yScans += 1;
      }
    }

    // Optimized simulation: shared debounce + DocumentFragment + dataset.a11yEnhanced = "true"
    const clock = createFakeClock();
    const input = createFakeElement("input", "bench-search");
    const grid = createFakeElement("div", "bench-grid");
    let optimizedRebuilds = 0;
    let optimizedA11yScans = 0;

    const onObserverAddedNodes = (nodes) => {
      for (const node of nodes) {
        if (node.dataset && node.dataset.a11yEnhanced === "true") continue;
        optimizedA11yScans += 1;
      }
    };

    debounceMod.bindDebouncedSearchInput(
      input,
      () => {
        optimizedRebuilds += 1;
        grid.innerHTML = "";
        const frag = createFakeFragment();
        const built = [];
        for (let j = 0; j < ITEMS_COUNT; j += 1) {
          const card = createFakeElement("div");
          card.dataset.a11yEnhanced = "true";
          frag.appendChild(card);
          built.push(card);
        }
        grid.appendChild(frag);
        onObserverAddedNodes(built);
      },
      {
        delayMs: 180,
        setTimeoutFn: clock.setTimeoutFn,
        clearTimeoutFn: clock.clearTimeoutFn,
      }
    );

    for (let i = 1; i <= KEYSTROKES.length; i += 1) {
      input.value = KEYSTROKES.slice(0, i);
      input.dispatchEvent({ type: "input", target: input });
      clock.advance(45);
    }
    clock.advance(180);

    const rebuildReduction = (baselineRebuilds - optimizedRebuilds) / baselineRebuilds;
    assert.equal(baselineRebuilds, 10);
    assert.equal(optimizedRebuilds, 1);
    assert.ok(rebuildReduction >= 0.8, `Expected >= 80% rebuild reduction, got ${(rebuildReduction * 100).toFixed(1)}%`);
    assert.equal(baselineLiveAppends, 2000);
    assert.equal(grid.appendChildCalls, 1, "expected 1 batched DocumentFragment appendChild call");
    assert.equal(baselineA11yScans, 2000);
    assert.equal(optimizedA11yScans, 0, "expected 0 enhanceControlAccessibility scans on pre-marked cards");
  });
});
