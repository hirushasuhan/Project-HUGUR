#!/usr/bin/env node
"use strict";

/**
 * Focused behavioral tests for the unified header Model & Memory popover in desktop/ui/app.js.
 *
 * Exercises the real functions extracted from desktop/ui/app.js against a lightweight DOM harness:
 *  1. Keyboard selection (ArrowDown/ArrowUp/Home/End/Enter/Escape + focus restoration)
 *  2. Active-model update (select value, trigger label, fit badge, aria-selected/.is-active)
 *  3. Memory popover (memory_status + model_fit_matrix hydration, XSS-safe textContent rendering,
 *     low-memory highlight, Optimize & Free Memory POST, KV profile sync, and #158 coexistence hook)
 *  4. Offline / no-model fallback (empty local models hint, cloud model offline fallback to Auto,
 *     blocked cloud option activation, and bridge-offline memory unavailable fallback)
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("../_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const APP_JS_SRC = readAllUiModulesSource();
const MARKDOWN_CORE_PATH = path.join(REPO_ROOT, "desktop", "ui", "markdown_core.js");
const MARKDOWN_CORE_SRC = fs.readFileSync(MARKDOWN_CORE_PATH, "utf8");
const KEYBOARD_MENU_HELPER_PATH = path.join(REPO_ROOT, "desktop", "ui", "keyboard_menu_helper.js");
const KEYBOARD_MENU_HELPER_SRC = fs.readFileSync(KEYBOARD_MENU_HELPER_PATH, "utf8");

function extractSlice(src, startMarker, endMarker) {
  const startIdx = src.indexOf(startMarker);
  assert.notEqual(startIdx, -1, `Could not find start marker: ${startMarker}`);
  const endIdx = endMarker ? src.indexOf(endMarker, startIdx + startMarker.length) : src.length;
  assert.notEqual(endIdx, -1, `Could not find end marker: ${endMarker}`);
  return src.slice(startIdx, endIdx);
}

class FakeClassList {
  constructor(el) {
    this._el = el;
    this._set = new Set();
  }
  _syncFromAttr(val) {
    this._set = new Set(String(val || "").split(/\s+/).filter(Boolean));
  }
  _syncToAttr() {
    this._el._attrs.class = Array.from(this._set).join(" ");
  }
  add(...names) {
    names.forEach((n) => {
      if (n) this._set.add(n);
    });
    this._syncToAttr();
  }
  remove(...names) {
    names.forEach((n) => this._set.delete(n));
    this._syncToAttr();
  }
  toggle(name, force) {
    if (force === undefined) {
      if (this._set.has(name)) {
        this._set.delete(name);
        this._syncToAttr();
        return false;
      }
      this._set.add(name);
      this._syncToAttr();
      return true;
    }
    if (force) this._set.add(name);
    else this._set.delete(name);
    this._syncToAttr();
    return Boolean(force);
  }
  contains(name) {
    return this._set.has(name);
  }
}

class FakeElement {
  constructor(tagName, doc) {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this._doc = doc;
    this._attrs = {};
    this.classList = new FakeClassList(this);
    this.children = [];
    this.parentNode = null;
    this.style = {};
    this.dataset = {};
    this.disabled = false;
    this.selected = false;
    this.checked = false;
    this._value = "";
    this._textContent = "";
    this._listeners = {};
  }
  get id() {
    return this._attrs.id || "";
  }
  set id(v) {
    this.setAttribute("id", v);
  }
  get className() {
    return this._attrs.class || "";
  }
  set className(v) {
    this.setAttribute("class", v);
  }
  get value() {
    if (this.tagName === "SELECT") {
      if (this._value) return this._value;
      const opts = this.options;
      const sel = opts.find((o) => o.selected);
      return sel ? sel.value : (opts[0] ? opts[0].value : "");
    }
    return this._value;
  }
  set value(v) {
    this._value = String(v);
    if (this.tagName === "SELECT") {
      this.options.forEach((o) => {
        o.selected = o.value === this._value;
      });
    }
  }
  get options() {
    const out = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.tagName === "OPTION") out.push(ch);
        else walk(ch);
      }
    };
    walk(this);
    return out;
  }
  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.children = [];
    this._textContent = String(v ?? "");
  }
  set innerHTML(html) {
    this.children = [];
    this._textContent = "";
    const parsed = parseSimpleHtml(String(html || ""), this._doc);
    parsed.forEach((node) => this.appendChild(node));
  }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  setAttribute(name, val) {
    const key = String(name);
    this._attrs[key] = String(val);
    if (key === "class") this.classList._syncFromAttr(val);
    if (key === "value") this._value = String(val);
  }
  getAttribute(name) {
    const key = String(name);
    return Object.prototype.hasOwnProperty.call(this._attrs, key) ? this._attrs[key] : null;
  }
  removeAttribute(name) {
    delete this._attrs[String(name)];
  }
  hasAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this._attrs, String(name));
  }
  addEventListener(type, fn) {
    if (!this._listeners[type]) this._listeners[type] = [];
    this._listeners[type].push(fn);
  }
  dispatchEvent(evt) {
    const e = Object.assign(
      {
        target: this,
        currentTarget: this,
        defaultPrevented: false,
        _stopped: false,
        preventDefault() {
          this.defaultPrevented = true;
        },
        stopPropagation() {
          this._stopped = true;
        },
      },
      evt
    );
    let node = this;
    while (node) {
      e.currentTarget = node;
      const list = node._listeners[e.type] || [];
      for (const fn of list) fn(e);
      if (e._stopped) break;
      node = node.parentNode;
    }
    if (!e._stopped && this._doc && this._doc._listeners[e.type]) {
      e.currentTarget = this._doc;
      for (const fn of this._doc._listeners[e.type]) fn(e);
    }
    return !e.defaultPrevented;
  }
  click() {
    this.dispatchEvent({ type: "click" });
  }
  focus() {
    if (this._doc) this._doc.activeElement = this;
  }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  matches(selector) {
    const parts = selector.split(",").map((s) => s.trim()).filter(Boolean);
    return parts.some((part) => {
      const tokens = part.split(/\s+/).filter(Boolean);
      if (tokens.length > 1) {
        const last = tokens[tokens.length - 1];
        if (!this.matches(last)) return false;
        let p = this.parentNode;
        let idx = tokens.length - 2;
        while (p && idx >= 0) {
          if (p.matches(tokens[idx])) idx--;
          p = p.parentNode;
        }
        return idx < 0;
      }
      const simple = tokens[0];
      const attrMatches = [...simple.matchAll(/\[([A-Za-z0-9_:-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g)];
      for (const am of attrMatches) {
        const attrName = am[1];
        const expectedVal = am[2] !== undefined ? am[2] : (am[3] !== undefined ? am[3] : am[4]);
        if (expectedVal === undefined) {
          if (!this.hasAttribute(attrName)) return false;
        } else if (this.getAttribute(attrName) !== expectedVal) {
          return false;
        }
      }
      const withoutAttrs = simple.replace(/\[[^\]]*\]/g, "");
      const idMatch = withoutAttrs.match(/#([A-Za-z0-9_-]+)/);
      if (idMatch && this.id !== idMatch[1]) return false;
      const classMatches = [...withoutAttrs.matchAll(/\.([A-Za-z0-9_-]+)/g)].map((m) => m[1]);
      for (const cls of classMatches) {
        if (!this.classList.contains(cls)) return false;
      }
      const tagMatch = withoutAttrs.match(/^([A-Za-z0-9]+)/);
      if (tagMatch && this.tagName !== tagMatch[1].toUpperCase()) return false;
      return true;
    });
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (typeof cur.matches === "function" && cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.matches(selector)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  getBoundingClientRect() {
    if (this.id === "custom-model-dropdown" || this.id === "custom-model-trigger") {
      return { left: 320, right: 640, top: 8, bottom: 38, width: 320, height: 30 };
    }
    if (this.classList.contains("sidebar")) {
      return { left: 0, right: 225, top: 0, bottom: 800, width: 225, height: 800 };
    }
    return { left: 340, right: 560, top: 60, bottom: 92, width: 220, height: 32 };
  }
}

function parseSimpleHtml(html, doc) {
  const roots = [];
  const stack = [];
  const tokenRe = /<!--[\s\S]*?-->|<\/([A-Za-z0-9-]+)\s*>|<([A-Za-z0-9-]+)([^>]*?)(\/?)>|([^<]+)/g;
  const voidTags = new Set(["br", "hr", "img", "input", "line", "polyline", "rect", "path", "circle"]);
  let m;
  while ((m = tokenRe.exec(html)) !== null) {
    if (m[0].startsWith("<!--")) continue;
    if (m[1]) {
      const closeTag = m[1].toUpperCase();
      for (let i = stack.length - 1; i >= 0; i--) {
        if (stack[i].tagName === closeTag) {
          stack.length = i;
          break;
        }
      }
    } else if (m[2]) {
      const el = new FakeElement(m[2], doc);
      const attrStr = m[3] || "";
      const attrRe = /([A-Za-z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
      let am;
      while ((am = attrRe.exec(attrStr)) !== null) {
        const val = am[2] !== undefined ? am[2] : (am[3] !== undefined ? am[3] : (am[4] !== undefined ? am[4] : ""));
        el.setAttribute(am[1], val);
      }
      if (stack.length > 0) stack[stack.length - 1].appendChild(el);
      else roots.push(el);
      const selfClose = Boolean(m[4]) || voidTags.has(m[2].toLowerCase());
      if (!selfClose) stack.push(el);
    } else if (m[5]) {
      const txt = m[5].replace(/\s+/g, " ");
      if (txt.trim() && stack.length > 0) {
        stack[stack.length - 1]._textContent += txt.trim();
      }
    }
  }
  return roots;
}

function createHarness(fetchImpl, options = {}) {
  const doc = {
    activeElement: null,
    _listeners: {},
    body: null,
    createElement(tag) {
      return new FakeElement(tag, doc);
    },
    addEventListener(type, fn) {
      if (!doc._listeners[type]) doc._listeners[type] = [];
      doc._listeners[type].push(fn);
    },
    getElementById(id) {
      return doc.body.querySelector(`#${id}`);
    },
    querySelector(sel) {
      return doc.body.querySelector(sel);
    },
    querySelectorAll(sel) {
      return doc.body.querySelectorAll(sel);
    },
  };
  doc.body = new FakeElement("BODY", doc);

  const sidebar = new FakeElement("ASIDE", doc);
  sidebar.classList.add("sidebar");
  doc.body.appendChild(sidebar);

  const selectEl = new FakeElement("SELECT", doc);
  selectEl.id = "header-model-select";
  doc.body.appendChild(selectEl);

  const dropdown = new FakeElement("DIV", doc);
  dropdown.id = "custom-model-dropdown";
  dropdown.classList.add("custom-model-dropdown");

  const trigger = new FakeElement("BUTTON", doc);
  trigger.id = "custom-model-trigger";
  trigger.classList.add("custom-model-trigger");
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.setAttribute("aria-controls", "custom-model-menu");
  trigger.setAttribute("aria-expanded", "false");

  const triggerText = new FakeElement("SPAN", doc);
  triggerText.id = "cmd-trigger-text";
  triggerText.textContent = "Auto (Balanced Routing)";
  const fitSep = new FakeElement("SPAN", doc);
  fitSep.id = "cmd-trigger-fit-sep";
  fitSep.classList.add("hidden");
  const fitEl = new FakeElement("SPAN", doc);
  fitEl.id = "cmd-trigger-fit";
  fitEl.classList.add("hidden");
  const memEl = new FakeElement("SPAN", doc);
  memEl.id = "cmd-trigger-mem";
  memEl.textContent = "RAM --";
  trigger.appendChild(triggerText);
  trigger.appendChild(fitSep);
  trigger.appendChild(fitEl);
  trigger.appendChild(memEl);
  dropdown.appendChild(trigger);

  const menu = new FakeElement("DIV", doc);
  menu.id = "custom-model-menu";
  menu.classList.add("custom-model-menu", "is-unified-popover", "hidden");
  menu.setAttribute("hidden", "");

  const modelsCol = new FakeElement("DIV", doc);
  modelsCol.id = "cmd-models-col";
  modelsCol.setAttribute("role", "menu");
  menu.appendChild(modelsCol);

  const memoryCol = new FakeElement("DIV", doc);
  memoryCol.id = "cmd-memory-col";
  const mkSpan = (id, txt = "") => {
    const el = new FakeElement("DIV", doc);
    el.id = id;
    el.textContent = txt;
    memoryCol.appendChild(el);
    return el;
  };
  mkSpan("popover-mem-ram-val", "Checking RAM...");
  mkSpan("popover-mem-ram-badge", "--");
  mkSpan("popover-mem-vram-val", "Checking VRAM...");
  mkSpan("popover-mem-vram-badge", "--");
  mkSpan("popover-mem-engines-val", "Idle (none resident)");
  const appsWrap = mkSpan("popover-mem-apps-wrap");
  appsWrap.classList.add("hidden");
  mkSpan("popover-mem-apps-list", "");
  const advEl = mkSpan("popover-mem-advisory", "");
  advEl.classList.add("hidden");

  const popProfile = new FakeElement("SELECT", doc);
  popProfile.id = "popover-hw-profile";
  ["auto_balanced", "max_context", "max_speed", "qlora_training_guard"].forEach((v) => {
    const o = new FakeElement("OPTION", doc);
    o.value = v;
    o.textContent = v;
    popProfile.appendChild(o);
  });
  popProfile.value = "auto_balanced";
  memoryCol.appendChild(popProfile);

  const popOptBtn = new FakeElement("BUTTON", doc);
  popOptBtn.id = "btn-popover-optimize-mem";
  popOptBtn.textContent = "Optimize & Free Memory";
  memoryCol.appendChild(popOptBtn);

  menu.appendChild(memoryCol);
  dropdown.appendChild(menu);
  doc.body.appendChild(dropdown);

  const settingProfile = new FakeElement("SELECT", doc);
  settingProfile.id = "setting-hw-profile";
  ["auto_balanced", "max_context", "max_speed", "qlora_training_guard"].forEach((v) => {
    const o = new FakeElement("OPTION", doc);
    o.value = v;
    o.textContent = v;
    settingProfile.appendChild(o);
  });
  settingProfile.value = "auto_balanced";
  doc.body.appendChild(settingProfile);

  const toggleInternet = new FakeElement("INPUT", doc);
  toggleInternet.id = "toggle-internet";
  toggleInternet.checked = true;
  doc.body.appendChild(toggleInternet);

  const toasts = [];
  const switchCalls = [];
  const fetchCalls = [];

  const wrappedFetch = async (url, opts) => {
    fetchCalls.push({ url, method: (opts && opts.method) || "GET", body: opts && opts.body });
    return fetchImpl(url, opts);
  };

  const escapeHtmlSrc = extractSlice(APP_JS_SRC, "function escapeHtml(text) {", "\n}\n") + "\n}\n";
  const dropdownSrc = extractSlice(
    APP_JS_SRC,
    "function getNavigableCustomModelItems() {",
    "\nasync function switchModel("
  );
  const memorySrc = extractSlice(
    APP_JS_SRC,
    "let _latestFitMatrixList = [];",
    "\n// HUGUR Studio ES Module:"
  );

  const sandbox = {
    console,
    URL,
    CSS: { escape: (s) => String(s) },
    Event: class Event {
      constructor(type) {
        this.type = type;
      }
    },
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Promise,
    Math,
    JSON,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
    innerWidth: 1280,
    innerHeight: 800,
    document: doc,
    API_BASE: "http://127.0.0.1:8765",
    headerModelSelect: selectEl,
    toggleInternet,
    activeModel: "qwen2.5-coder:7b",
    availableModels: [],
    fetch: wrappedFetch,
    getComputedStyle: (el) => ({ display: el.classList.contains("hidden") ? "none" : "grid" }),
    addEventListener: () => {},
    showToast: (msg, type, title) => toasts.push({ msg, type, title }),
    updateChatPlaceholderForActiveModel: () => {},
    updateVirtualModelsBarActive: () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  // Bind headerModelSelect change handler mirroring setupNavigation()
  selectEl.addEventListener("change", async (e) => {
    const selected = e.target.value;
    switchCalls.push(selected);
    const res = await wrappedFetch(`${sandbox.API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: selected }),
    });
    const data = await res.json();
    if (data && data.success) {
      sandbox.activeModel = selected;
      sandbox.updateTriggerLabel(selected);
    }
  });

  sandbox._latestFitMatrixByModel = {};
  sandbox._latestMemoryStatus = null;
  sandbox._activeTriggerLabel = "Auto (Balanced Routing)";
  sandbox._activeHwProfile = "auto_balanced";
  sandbox._hwProfileInitialized = false;
  sandbox.getLoadedFeatureModule = () => sandbox;
  sandbox.callIfLoaded = (_mod, fn, ...args) => (typeof sandbox[fn] === "function" ? sandbox[fn](...args) : undefined);
  sandbox.invokeLazyFeature = (_mod, fn, ...args) => (typeof sandbox[fn] === "function" ? sandbox[fn](...args) : undefined);
  sandbox.ensureFeature = async () => sandbox;
  sandbox.uiState = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(MARKDOWN_CORE_SRC, sandbox, { filename: MARKDOWN_CORE_PATH });
  if (options.loadKeyboardMenuHelper) {
    vm.runInContext(KEYBOARD_MENU_HELPER_SRC, sandbox, { filename: KEYBOARD_MENU_HELPER_PATH });
  }
  vm.runInContext(
    `${escapeHtmlSrc}\n${dropdownSrc}\n${memorySrc}\n` +
      `this.__exports = { setupCustomModelDropdown, setupMemoryOptimizer, populateModelSelectors, ` +
      `openCustomModelMenu, closeCustomModelMenu, updateTriggerLabel, applyMemoryStatusPayload, ` +
      `pollHeaderMemoryStatus, refreshMemoryOptimizerPill, refreshModelFitMatrix, applyHardwareResourceProfile, ` +
      `runSharedMemoryOptimization, getActiveModel: () => activeModel, setActiveModel: (m) => { activeModel = m; }, ` +
      `setAvailableModels: (m) => { availableModels = m; } };`,
    sandbox,
    { filename: APP_JS_PATH }
  );

  return { doc, sandbox, api: sandbox.__exports, toasts, switchCalls, fetchCalls };
}

async function flushMicrotasks() {
  for (let i = 0; i < 6; i++) {
    await new Promise((r) => setImmediate(r));
  }
}

async function runTests() {
  // -------------------------------------------------------------------------
  // 1. Keyboard selection + Active-model update + Memory popover
  // -------------------------------------------------------------------------
  {
    let optimizeCount = 0;
    const h = createHarness(async (url, opts) => {
      if (url.includes("/api/system/memory_status")) {
        return {
          ok: true,
          json: async () => ({
            success: true,
            avail_ram_mb: optimizeCount > 0 ? 12288 : 1200,
            total_ram_mb: 32768,
            vram_mb: 8192,
            active_engines: optimizeCount > 0 ? [] : ["ollama"],
            top_external_apps: [{ name: "<script>alert(1)</script>Chrome", ram_mb: 2400 }],
          }),
        };
      }
      if (url.includes("/api/hardware/deep_status")) {
        return { ok: true, json: async () => ({ success: true, profile: "auto_balanced" }) };
      }
      if (url.includes("/api/hardware/model_fit_matrix")) {
        return {
          ok: true,
          json: async () => ({
            success: true,
            profile: url.includes("max_context") ? "max_context" : "auto_balanced",
            matrix: [
              {
                model: "qwen2.5-coder:7b",
                fit_mode: "GPU_FULL",
                recommended_ctx_size: 32768,
                kv_cache_gb: 1.2,
                vram_free_mb: 6144,
              },
              {
                model: "llama3.2:3b",
                fit_mode: "HYBRID_GPU_RAM_OFFLOAD",
                recommended_ctx_size: 16384,
                kv_cache_gb: 0.6,
                vram_free_mb: 6144,
              },
            ],
          }),
        };
      }
      if (url.includes("/api/models/switch")) {
        const body = JSON.parse(opts.body || "{}");
        return { ok: true, json: async () => ({ success: true, model: body.model }) };
      }
      if (url.includes("/api/system/optimize_memory")) {
        optimizeCount += 1;
        return {
          ok: true,
          json: async () => ({
            success: true,
            freed_mb: 2048,
            avail_ram_mb: 12288,
            total_ram_mb: 32768,
            vram_mb: 8192,
            active_engines: [],
            actions: ["Evicted idle Ollama model"],
          }),
        };
      }
      if (url.includes("/api/hardware/tune_profile")) {
        const body = JSON.parse(opts.body || "{}");
        return { ok: true, json: async () => ({ success: true, profile: body.profile }) };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });

    const localModels = [
      { name: "qwen2.5-coder:7b", is_active: true },
      { name: "llama3.2:3b", is_active: false },
    ];
    h.api.setAvailableModels(localModels);
    h.api.setupCustomModelDropdown();
    h.api.setupCustomModelDropdown(); // idempotent guard check
    h.api.setupMemoryOptimizer();
    await flushMicrotasks();

    // Verify setupMemoryOptimizer did NOT issue a duplicate /api/system/memory_status call
    const startupMemCalls = h.fetchCalls.filter((c) => c.url.includes("/api/system/memory_status"));
    assert.equal(startupMemCalls.length, 0, "setupMemoryOptimizer must not duplicate DOMContentLoaded memory_status fetch");

    h.api.populateModelSelectors(localModels);
    const trigger = h.doc.getElementById("custom-model-trigger");
    const menu = h.doc.getElementById("custom-model-menu");

    // Keyboard open via ArrowDown on trigger
    trigger.focus();
    trigger.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    await flushMicrotasks();

    assert.equal(menu.classList.contains("hidden"), false, "ArrowDown on trigger must open popover");
    assert.equal(trigger.getAttribute("aria-expanded"), "true");
    assert.equal(h.doc.activeElement.getAttribute("data-value"), "qwen2.5-coder:7b", "Active option must receive initial focus");

    // Verify memory popover hydrated + low-memory highlight + XSS-safe textContent
    assert.equal(trigger.classList.contains("mem-low"), true, "avail_ram_mb < 1500 must set .mem-low on trigger");
    assert.match(h.doc.getElementById("cmd-trigger-mem").textContent, /1\.2G RAM · 8\.0G VRAM/);
    assert.equal(h.doc.getElementById("popover-mem-ram-badge").textContent, "Tight");
    assert.equal(h.doc.getElementById("popover-mem-engines-val").textContent, "ollama");
    assert.equal(
      h.doc.getElementById("popover-mem-apps-list").textContent,
      "<script>alert(1)</script>Chrome: 2400 MB"
    );
    assert.equal(h.doc.getElementById("popover-mem-apps-list").children.length, 0, "Top apps must render via textContent only");

    // Navigate down to llama3.2:3b and select with Enter
    menu.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.getAttribute("data-value"), "llama3.2:3b");

    menu.dispatchEvent({ type: "keydown", key: "Enter" });
    await flushMicrotasks();

    assert.equal(h.api.getActiveModel(), "llama3.2:3b", "Keyboard Enter must update activeModel");
    assert.equal(h.doc.getElementById("header-model-select").value, "llama3.2:3b");
    assert.equal(h.doc.getElementById("cmd-trigger-text").textContent, "llama3.2:3b");
    assert.equal(h.doc.getElementById("cmd-trigger-fit").textContent, "Hybrid Split");
    assert.equal(menu.classList.contains("hidden"), true, "Selecting option must close popover");
    assert.deepEqual(h.switchCalls, ["llama3.2:3b"]);

    // Re-open with Enter on trigger and verify Escape closes + restores focus to trigger
    trigger.focus();
    trigger.dispatchEvent({ type: "keydown", key: "Enter" });
    await flushMicrotasks();
    assert.equal(menu.classList.contains("hidden"), false);
    menu.dispatchEvent({ type: "keydown", key: "Escape" });
    assert.equal(menu.classList.contains("hidden"), true);
    assert.equal(trigger.getAttribute("aria-expanded"), "false");
    assert.equal(h.doc.activeElement, trigger, "Escape must restore focus to #custom-model-trigger");

    // Optimize & Free Memory inside popover -> POST /api/system/optimize_memory (never /api/mcp_apps/call)
    const optBtn = h.doc.getElementById("btn-popover-optimize-mem");
    optBtn.click();
    await flushMicrotasks();
    assert.equal(optimizeCount, 1);
    assert.equal(
      h.fetchCalls.some((c) => c.url.includes("/api/mcp_apps/call")),
      false,
      "Optimize button must not call /api/mcp_apps/call"
    );
    assert.equal(trigger.classList.contains("mem-low"), false, "Post-optimize 12 GB free must clear .mem-low");
    assert.match(h.doc.getElementById("cmd-trigger-mem").textContent, /12\.0G RAM/);

    // KV & Context Profile sync between popover and Settings
    const popProf = h.doc.getElementById("popover-hw-profile");
    popProf.value = "max_context";
    popProf.dispatchEvent({ type: "change" });
    await flushMicrotasks();
    assert.equal(h.doc.getElementById("setting-hw-profile").value, "max_context");

    // Coexistence hook: pollHeaderMemoryStatus() notifies optional workbench hook + optional #header-memory-pill
    let workbenchHookCalls = 0;
    h.sandbox.__hugurOnMemoryStatus = () => {
      workbenchHookCalls += 1;
    };
    await h.api.pollHeaderMemoryStatus();
    assert.equal(workbenchHookCalls, 1, "pollHeaderMemoryStatus must notify __hugurOnMemoryStatus coexistence hook");
  }

  // -------------------------------------------------------------------------
  // 2. Offline / No-Model Fallback + Bridge-Offline Memory Fallback
  // -------------------------------------------------------------------------
  {
    const h = createHarness(async (url) => {
      if (url.includes("/api/system/memory_status")) {
        throw new Error("ECONNREFUSED");
      }
      if (url.includes("/api/hardware/")) {
        throw new Error("ECONNREFUSED");
      }
      return { ok: true, json: async () => ({ success: true }) };
    });

    h.sandbox.__cloudProviders = [
      { id: "openai", name: "OpenAI", has_key: true, models: ["gpt-4o"] },
    ];
    h.sandbox.toggleInternet.checked = false; // Offline Air-Gap active
    h.api.setActiveModel("gpt-4o"); // Was on a cloud model before going offline
    h.api.setAvailableModels([]);
    h.api.setupCustomModelDropdown();
    h.api.populateModelSelectors([]);

    // Active model must fall back to "auto" when offline with no local models
    assert.equal(h.api.getActiveModel(), "auto", "Offline + no local models must fall back from cloud model to auto");
    assert.equal(h.doc.getElementById("cmd-trigger-text").textContent, "Auto (Balanced Routing)");
    assert.equal(h.doc.getElementById("cmd-trigger-fit").classList.contains("hidden"), true);
    assert.ok(
      h.doc.getElementById("cmd-no-local-models-hint"),
      "Empty local models must render #cmd-no-local-models-hint fallback"
    );

    // Cloud option must be disabled offline and blocked on click/keyboard Enter
    const allOpts = h.doc.querySelectorAll(".cmd-option");
    const gptOpt = allOpts.find((o) => o.getAttribute("data-value") === "gpt-4o");
    assert.ok(gptOpt, "Cloud option must be rendered in submenu");
    assert.equal(gptOpt.classList.contains("is-offline-disabled"), true);
    assert.equal(gptOpt.getAttribute("aria-disabled"), "true");

    const switchCountBefore = h.switchCalls.length;
    gptOpt.click();
    assert.equal(h.switchCalls.length, switchCountBefore, "Clicking offline-disabled cloud option must not switch model");
    assert.equal(h.api.getActiveModel(), "auto");
    assert.ok(
      h.toasts.some((t) => t.type === "warning" && /Offline/i.test(t.msg)),
      "Blocked offline cloud click must emit offline warning toast"
    );

    // Bridge-offline memory_status fetch must render graceful Unavailable fallback
    await h.api.refreshMemoryOptimizerPill(true);
    assert.equal(h.doc.getElementById("popover-mem-ram-val").textContent, "Unavailable (bridge offline)");
    assert.equal(h.doc.getElementById("popover-mem-ram-badge").textContent, "Offline");
    assert.equal(h.doc.getElementById("cmd-trigger-mem").textContent, "RAM --");
  }

  // -------------------------------------------------------------------------
  // 3. ARIA menuitem roles & HugurKeyboardMenu keyboard wiring for menu action buttons
  // -------------------------------------------------------------------------
  {
    const h = createHarness(
      async (url) => {
        if (url.includes("/api/system/memory_status")) {
          return {
            ok: true,
            json: async () => ({
              success: true,
              avail_ram_mb: 16384,
              total_ram_mb: 32768,
              vram_mb: 8192,
              active_engines: [],
              top_external_apps: [],
            }),
          };
        }
        if (url.includes("/api/hardware/model_fit_matrix")) {
          return { ok: true, json: async () => ({ success: true, profile: "auto_balanced", matrix: [] }) };
        }
        return { ok: true, json: async () => ({ success: true }) };
      },
      { loadKeyboardMenuHelper: true }
    );

    const presetDrawerCalls = [];
    let optimizeModalCalls = 0;
    const switchTabCalls = [];
    let compareUiSyncCalls = 0;

    h.sandbox.assistantPresets = [
      { id: "preset_code", name: "Code Reviewer", base_model: "qwen2.5-coder:7b" },
    ];
    h.sandbox.compareMode = true;
    h.sandbox.compareModels = ["qwen2.5-coder:7b"];
    h.sandbox.COMPARE_MAX_MODELS = 4;
    h.sandbox.openPresetEditorDrawer = (preset, opts) => {
      presetDrawerCalls.push({ preset, opts });
    };
    h.sandbox.openMemoryOptimizerModal = () => {
      optimizeModalCalls += 1;
    };
    h.sandbox.switchTab = (tab) => {
      switchTabCalls.push(tab);
    };
    h.sandbox.syncCompareModeUi = () => {
      compareUiSyncCalls += 1;
    };

    const localModels = [
      { name: "qwen2.5-coder:7b", is_active: true },
      { name: "llama3.2:3b", is_active: false },
    ];
    h.api.setAvailableModels(localModels);
    h.api.setupCustomModelDropdown();
    h.api.populateModelSelectors(localModels);

    const modelsCol = h.doc.getElementById("cmd-models-col");
    const trigger = h.doc.getElementById("custom-model-trigger");
    const menu = h.doc.getElementById("custom-model-menu");

    // Every <button> inside #cmd-models-col must declare role="menuitem" and roving tabindex
    const allButtonsInMenu = modelsCol.querySelectorAll("button");
    assert.equal(allButtonsInMenu.length, 6, "Expected 6 action buttons in #cmd-models-col with preset + compare mode");
    const plainButtons = allButtonsInMenu.filter((b) => b.getAttribute("role") !== "menuitem");
    assert.equal(plainButtons.length, 0, "No plain <button> without role='menuitem' may exist inside #cmd-models-col");

    // Owned containers #cmd-compare-banner and #cmd-hw-footer must declare role="group" with aria-label
    const compareBanner = h.doc.getElementById("cmd-compare-banner");
    assert.ok(compareBanner, "#cmd-compare-banner must be rendered in compare mode");
    assert.equal(compareBanner.getAttribute("role"), "group");
    assert.ok((compareBanner.getAttribute("aria-label") || "").trim().length > 0);

    const hwFooter = h.doc.getElementById("cmd-hw-footer");
    assert.ok(hwFooter, "#cmd-hw-footer must be rendered");
    assert.equal(hwFooter.getAttribute("role"), "group");
    assert.ok((hwFooter.getAttribute("aria-label") || "").trim().length > 0);

    // Open menu via click -> active aria-checked="true" model option must receive focus first (not #cmd-new-preset-btn or #cmd-compare-clear-btn)
    trigger.click();
    await flushMicrotasks();
    assert.equal(menu.classList.contains("hidden"), false, "Menu must open on trigger click");
    assert.equal(
      h.doc.activeElement.getAttribute("data-value"),
      "qwen2.5-coder:7b",
      "Initial focus must land on the active aria-checked='true' model option, not an action button"
    );

    // Home -> #cmd-compare-clear-btn, ArrowDown -> #cmd-compare-done-btn, ArrowDown -> #cmd-new-preset-btn
    modelsCol.dispatchEvent({ type: "keydown", key: "Home" });
    assert.equal(h.doc.activeElement.id, "cmd-compare-clear-btn", "Home must focus #cmd-compare-clear-btn");
    assert.equal(h.doc.activeElement.getAttribute("tabindex"), "0");

    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.id, "cmd-compare-done-btn", "ArrowDown must move to #cmd-compare-done-btn");

    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.id, "cmd-new-preset-btn", "ArrowDown must move to #cmd-new-preset-btn");

    // Activate #cmd-new-preset-btn with Enter (must fire once, preventDefault set)
    const enterNewPreset = { type: "keydown", key: "Enter" };
    modelsCol.dispatchEvent(enterNewPreset);
    assert.equal(presetDrawerCalls.length, 1, "Enter on #cmd-new-preset-btn must open preset drawer once");
    assert.equal(presetDrawerCalls[0].preset, null);

    // ArrowDown -> preset option -> ArrowDown -> .cmd-preset-edit-btn, activate with Space
    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.getAttribute("data-preset-id"), "preset_code");
    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.classList.contains("cmd-preset-edit-btn"), true);
    modelsCol.dispatchEvent({ type: "keydown", key: " " });
    assert.equal(presetDrawerCalls.length, 2, "Space on .cmd-preset-edit-btn must open preset drawer once");
    assert.equal(presetDrawerCalls[1].preset.id, "preset_code");

    // End -> #cmd-footer-models-btn, ArrowUp -> #cmd-footer-optimize-btn
    modelsCol.dispatchEvent({ type: "keydown", key: "End" });
    assert.equal(h.doc.activeElement.id, "cmd-footer-models-btn", "End must focus #cmd-footer-models-btn");
    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowUp" });
    assert.equal(h.doc.activeElement.id, "cmd-footer-optimize-btn", "ArrowUp must focus #cmd-footer-optimize-btn");

    // Activate #cmd-footer-optimize-btn with Space -> closes menu and opens memory optimizer modal once
    modelsCol.dispatchEvent({ type: "keydown", key: " " });
    assert.equal(optimizeModalCalls, 1, "Space on #cmd-footer-optimize-btn must open memory optimizer modal once");
    assert.equal(menu.classList.contains("hidden"), true, "Activating #cmd-footer-optimize-btn must close popover");

    // Re-open, End -> #cmd-footer-models-btn, activate with Enter -> switches tab to "models" once
    trigger.click();
    await flushMicrotasks();
    modelsCol.dispatchEvent({ type: "keydown", key: "End" });
    assert.equal(h.doc.activeElement.id, "cmd-footer-models-btn");
    modelsCol.dispatchEvent({ type: "keydown", key: "Enter" });
    assert.deepEqual(switchTabCalls, ["models"], "Enter on #cmd-footer-models-btn must switch to models tab once");

    // Re-open, Home -> #cmd-compare-clear-btn, activate with Enter -> clears compareModels and keeps focus
    trigger.click();
    await flushMicrotasks();
    modelsCol.dispatchEvent({ type: "keydown", key: "Home" });
    assert.equal(h.doc.activeElement.id, "cmd-compare-clear-btn");
    modelsCol.dispatchEvent({ type: "keydown", key: "Enter" });
    assert.equal(compareUiSyncCalls, 1, "Enter on #cmd-compare-clear-btn must sync compare UI once");
    assert.equal(h.sandbox.compareModels.length, 0, "Enter on #cmd-compare-clear-btn must clear compareModels");

    // ArrowDown -> #cmd-compare-done-btn, activate with Space -> closes menu and restores focus to trigger
    modelsCol.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    assert.equal(h.doc.activeElement.id, "cmd-compare-done-btn");
    modelsCol.dispatchEvent({ type: "keydown", key: " " });
    assert.equal(menu.classList.contains("hidden"), true, "Space on #cmd-compare-done-btn must close popover");
    assert.equal(h.doc.activeElement, trigger, "Closing via #cmd-compare-done-btn must restore focus to trigger");
  }

  console.log("PASS: header model & memory popover behavioral tests (keyboard, active-model, memory, offline/no-model fallback, menuitem roles & keyboard wiring)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
