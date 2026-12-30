/**
 * Regression & timing tests for Model Manager tab fetch coalescing and
 * single-render behavior across:
 *   - desktop/ui/modules/models/hardware_fit.js
 *   - desktop/ui/modules/client/lifecycle.js
 *   - desktop/ui/modules/models/model_hub.js
 */

import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";

function makeClassList() {
  const set = new Set();
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) set.delete(c);
        else set.add(c);
      } else if (force) {
        set.add(c);
      } else {
        set.delete(c);
      }
    },
    contains: (c) => set.has(c),
  };
}

function makeMockElement(tagName = "DIV") {
  let innerHtmlValue = "";
  const el = {
    tagName,
    className: "",
    classList: makeClassList(),
    dataset: {},
    style: {},
    children: [],
    textContent: "",
    value: "",
    _innerHtmlWrites: 0,
    set innerHTML(val) {
      el._innerHtmlWrites += 1;
      innerHtmlValue = String(val ?? "");
      if (innerHtmlValue === "") {
        el.children = [];
      }
    },
    get innerHTML() {
      return innerHtmlValue;
    },
    appendChild(child) {
      el.children.push(child);
      return child;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
    setAttribute: () => {},
    getAttribute: () => null,
    contains: () => false,
  };
  return el;
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

// Minimal browser globals so ES modules can be imported cleanly in Node
globalThis.Element ??= class Element {
  constructor(tagName = "DIV") {
    this.tagName = tagName;
  }
  closest() {
    return null;
  }
};
globalThis.window = globalThis;
globalThis.localStorage ??= {
  _data: new Map(),
  getItem(k) {
    return this._data.has(k) ? this._data.get(k) : null;
  },
  setItem(k, v) {
    this._data.set(String(k), String(v));
  },
  removeItem(k) {
    this._data.delete(String(k));
  },
};
globalThis.sessionStorage ??= {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
};
globalThis.matchMedia ??= () => ({ matches: false, addEventListener: () => {} });
globalThis.location ??= {
  origin: "http://127.0.0.1:8765",
  protocol: "http:",
  hostname: "127.0.0.1",
  port: "8765",
  href: "http://127.0.0.1:8765/",
};
globalThis.addEventListener ??= () => {};
globalThis.createManagedPoller ??= () => ({
  start: () => {},
  stop: () => {},
  triggerNow: () => Promise.resolve(),
  isRunning: () => false,
});

const elementsById = new Map();
globalThis.document = {
  readyState: "loading",
  activeElement: null,
  addEventListener: () => {},
  getElementById: (id) => elementsById.get(id) || null,
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: (tag) => makeMockElement(String(tag || "div").toUpperCase()),
  documentElement: { getAttribute: () => "dark", setAttribute: () => {}, style: {} },
  body: {
    classList: makeClassList(),
    appendChild: () => {},
  },
};

globalThis.API_BASE = "http://127.0.0.1:8765";
globalThis._detectedPlatformOs = "linux";
globalThis.availableModels = [];
globalThis.activeModel = "";
globalThis.serverVisionReady = false;
globalThis.serverContextWindow = 8192;
globalThis.toggleInternet = { checked: true };
globalThis.currentTab = "chat";
globalThis.navItems = [];
globalThis.tabViews = [];
globalThis.recommendedModelsGrid = null;
globalThis.headerModelSelect = null;
globalThis.installedModelsList = null;
globalThis.escapeHtml = (s) => String(s ?? "");
globalThis.formatFitModeInfo = (mode) => {
  const m = String(mode || "").toUpperCase();
  if (m === "GPU_FULL") return { label: "GPU Full", cssClass: "fit-full" };
  if (m === "HYBRID_GPU_RAM_OFFLOAD") return { label: "Hybrid Split", cssClass: "fit-hybrid" };
  return { label: m || "Unknown", cssClass: "fit-muted" };
};
globalThis.BridgeConnectionStore = {
  clearFailedPanel: () => {},
  markFailedPanel: () => {},
};
globalThis.AriaTabController = {
  syncAriaCurrent: () => {},
};
globalThis.renderPanelErrorState = () => {};
globalThis.formatPanelErrorMessage = (label, res) => `${label}: ${res && res.message ? res.message : "error"}`;
globalThis.updateAttachmentCapabilities = () => {};
globalThis.closeChatOptionsPopover = () => {};
globalThis.showToast = () => {};
globalThis.populateTitleGenerationModelSelectors = () => {};

const hwFitMod = await import("../desktop/ui/modules/models/hardware_fit.js");
const hubMod = await import("../desktop/ui/modules/models/model_hub.js");
const lifecycleMod = await import("../desktop/ui/modules/client/lifecycle.js");

const SAMPLE_PREFLIGHT = {
  ok: true,
  data: {
    ollama: { running: true },
    models: {
      installed: [
        {
          name: "qwen2.5:7b",
          size_gb: 4.7,
          runtime: "ollama",
          is_active: true,
        },
      ],
      recommended: [],
      vision_ready: false,
      active_context_window: 8192,
      storage: { free_gb: 120.5, drive: "C:" },
    },
  },
};

function resetHarness() {
  elementsById.clear();
  hwFitMod.hwFitCache.profile = "auto_balanced";
  hwFitMod.hwFitCache.deepHardware = null;
  hwFitMod.hwFitCache.fitMatrix = [];
  hwFitMod.hwFitCache.fitByModel = new Map();
  hwFitMod.hwFitCache.memoryStatus = null;
  hwFitMod.hwFitCache.lastFetchedAt = 0;
  hwFitMod.hwFitCache.inFlight = null;

  hubMod._hubState.activeTab = "discover";
  hubMod._hubState.models = [];

  globalThis.availableModels = [];
  globalThis.activeModel = "qwen2.5:7b";
  globalThis.installedModelsList = makeMockElement("DIV");
  globalThis.headerModelSelect = null;
  elementsById.set("storage-free-display", makeMockElement("SPAN"));
  elementsById.set("setting-hw-profile", Object.assign(makeMockElement("SELECT"), { value: "auto_balanced" }));
  elementsById.set("hub-model-list", makeMockElement("DIV"));

  // Ensure lifecycle/model_hub global hooks point to real loadInstalledModels
  globalThis.loadInstalledModels = hwFitMod.loadInstalledModels;
  globalThis.refreshHardwareFitCache = hwFitMod.refreshHardwareFitCache;
  globalThis._hubState = hubMod._hubState;
  globalThis.updateAttachmentCapabilities = () => {};
}

describe("Model Manager tab fetch coalescing and single render", () => {
  beforeEach(() => {
    resetHarness();
  });

  it("cold switchTab('models') overlaps preflight, deep_status, and model_fit_matrix, scopes hub loaders, and renders once", async () => {
    const preflightDef = deferred();
    const deepDef = deferred();
    const fitDef = deferred();

    const startedRequests = [];
    let selectorRenderCount = 0;
    const hubLoaderCalls = { search: 0, watch: 0, queue: 0 };

    globalThis.populateFollowUpModelSelector = () => {
      selectorRenderCount += 1;
    };
    globalThis.loadHubSearch = () => {
      hubLoaderCalls.search += 1;
      return Promise.resolve();
    };
    globalThis.loadHubWatchFolders = () => {
      hubLoaderCalls.watch += 1;
      return Promise.resolve();
    };
    globalThis.loadHubQueue = () => {
      hubLoaderCalls.queue += 1;
      return Promise.resolve();
    };

    globalThis.fetchBridgeJson = (url) => {
      startedRequests.push(url);
      if (url === "/api/system/preflight") {
        return preflightDef.promise;
      }
      throw new Error(`Unexpected fetchBridgeJson URL: ${url}`);
    };

    globalThis.fetch = (url) => {
      startedRequests.push(url);
      if (url.endsWith("/api/hardware/deep_status")) {
        return deepDef.promise;
      }
      if (url.includes("/api/hardware/model_fit_matrix?profile=auto_balanced")) {
        return fitDef.promise;
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    };

    hubMod._hubState.activeTab = "discover";
    lifecycleMod.switchTab("models");

    // All three endpoints must be started concurrently before any resolves
    assert.deepEqual(startedRequests, [
      "/api/system/preflight",
      "http://127.0.0.1:8765/api/hardware/deep_status",
      "http://127.0.0.1:8765/api/hardware/model_fit_matrix?profile=auto_balanced",
    ]);
    // Only the active Model Hub sub-tab loader ('discover') should fire
    assert.deepEqual(hubLoaderCalls, { search: 1, watch: 0, queue: 0 });
    // Nothing rendered yet while requests are still in flight
    assert.equal(globalThis.installedModelsList._innerHtmlWrites, 0);
    assert.equal(selectorRenderCount, 0);

    // Resolve all three concurrently
    preflightDef.resolve(SAMPLE_PREFLIGHT);
    deepDef.resolve({
      json: async () => ({
        profile: "auto_balanced",
        deep_hardware: { budget: { compute_tier: "BALANCED" } },
      }),
    });
    fitDef.resolve({
      json: async () => ({
        matrix: [
          {
            model: "qwen2.5:7b",
            fit_mode: "GPU_FULL",
            recommended_ctx_size: 8192,
            kv_cache_gb: 0.6,
            kv_dtype: "q8_0",
            n_gpu_layers: 32,
          },
        ],
      }),
    });

    // Wait for microtasks / Promise.allSettled completion
    await new Promise((r) => setTimeout(r, 15));

    // Exactly ONE render of installed models and ONE render of selectors
    assert.equal(globalThis.installedModelsList._innerHtmlWrites, 1);
    assert.equal(selectorRenderCount, 1);
    assert.equal(globalThis.installedModelsList.children.length, 1);
    // The single render already has the hardware fit badge populated (zero badge churn)
    assert.match(globalThis.installedModelsList.children[0].innerHTML, /GPU Full/);
  });

  it("repeat switchTab('models') within 8s reuses hwFitCache without re-fetching hardware endpoints", async () => {
    const fetchCalls = [];
    let selectorRenderCount = 0;

    globalThis.populateFollowUpModelSelector = () => {
      selectorRenderCount += 1;
    };
    globalThis.loadHubSearch = () => Promise.resolve();
    globalThis.loadHubWatchFolders = () => Promise.resolve();
    globalThis.loadHubQueue = () => Promise.resolve();
    globalThis.fetchBridgeJson = async (url) => {
      fetchCalls.push(url);
      return SAMPLE_PREFLIGHT;
    };
    globalThis.fetch = async (url) => {
      fetchCalls.push(url);
      if (url.endsWith("/api/hardware/deep_status")) {
        return {
          json: async () => ({
            profile: "auto_balanced",
            deep_hardware: { budget: { compute_tier: "BALANCED" } },
          }),
        };
      }
      if (url.includes("/api/hardware/model_fit_matrix")) {
        return {
          json: async () => ({
            matrix: [{ model: "qwen2.5:7b", fit_mode: "GPU_FULL", recommended_ctx_size: 8192 }],
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    };

    // Cold visit
    lifecycleMod.switchTab("models");
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(fetchCalls.length, 3);
    assert.equal(globalThis.installedModelsList._innerHtmlWrites, 1);
    assert.equal(selectorRenderCount, 1);

    // Repeat visit within 8s TTL
    fetchCalls.length = 0;
    lifecycleMod.switchTab("models");
    await new Promise((r) => setTimeout(r, 15));

    assert.deepEqual(fetchCalls, ["/api/system/preflight"]);
    assert.equal(globalThis.installedModelsList._innerHtmlWrites, 2);
    assert.equal(selectorRenderCount, 2);
    assert.match(globalThis.installedModelsList.children[0].innerHTML, /GPU Full/);
  });

  it("scopes switchTab('models') to the active hub sub-tab and preserves switchHubTab lazy loading", async () => {
    const calls = { installed: [], search: 0, watch: 0, queue: 0 };
    const hubFetchUrls = [];
    globalThis.loadInstalledModels = (opts) => {
      calls.installed.push(opts);
      return Promise.resolve();
    };
    globalThis.loadHubSearch = () => {
      calls.search += 1;
    };
    globalThis.loadHubWatchFolders = () => {
      calls.watch += 1;
    };
    globalThis.loadHubQueue = () => {
      calls.queue += 1;
    };
    globalThis.fetch = async (url) => {
      hubFetchUrls.push(String(url));
      return {
        ok: true,
        text: async () => JSON.stringify({ success: true, models: [], watch_folders: [], detected_folders: [], jobs: [] }),
        json: async () => ({ success: true, models: [], watch_folders: [], detected_folders: [], jobs: [] }),
      };
    };

    hubMod._hubState.activeTab = "local";
    lifecycleMod.switchTab("models");
    assert.deepEqual(calls.installed, [{ forceFit: false }]);
    assert.equal(calls.watch, 1);
    assert.equal(calls.search, 0);
    assert.equal(calls.queue, 0);

    hubMod._hubState.activeTab = "queue";
    lifecycleMod.switchTab("models");
    assert.equal(calls.queue, 1);
    assert.equal(calls.watch, 1);
    assert.equal(calls.search, 0);

    // Switching hub sub-tabs directly still loads the newly selected sub-tab
    hubMod.switchHubTab("discover");
    hubMod.switchHubTab("local");
    hubMod.switchHubTab("queue");
    await new Promise((r) => setTimeout(r, 15));

    assert.ok(hubFetchUrls.some((u) => u.includes("/api/hub/search")), `expected /api/hub/search in ${JSON.stringify(hubFetchUrls)}`);
    assert.ok(hubFetchUrls.some((u) => u.includes("/api/hub/watch_folders")), `expected /api/hub/watch_folders in ${JSON.stringify(hubFetchUrls)}`);
    assert.ok(hubFetchUrls.some((u) => u.includes("/api/hub/queue")), `expected /api/hub/queue in ${JSON.stringify(hubFetchUrls)}`);
    assert.deepEqual(calls.installed[calls.installed.length - 1], { forceFit: false });
  });

  it("re-fetches model_fit_matrix when deep_status returns a different server profile, and honors explicit profileOverride", async () => {
    const fetchCalls = [];
    globalThis.fetch = async (url) => {
      fetchCalls.push(url);
      if (url.endsWith("/api/hardware/deep_status")) {
        return {
          json: async () => ({
            profile: "max_speed",
            deep_hardware: { budget: { compute_tier: "PERFORMANCE" } },
          }),
        };
      }
      if (url.includes("profile=auto_balanced")) {
        return {
          json: async () => ({
            matrix: [{ model: "qwen2.5:7b", fit_mode: "HYBRID_GPU_RAM_OFFLOAD" }],
          }),
        };
      }
      if (url.includes("profile=max_speed")) {
        return {
          json: async () => ({
            matrix: [{ model: "qwen2.5:7b", fit_mode: "GPU_FULL" }],
          }),
        };
      }
      if (url.includes("profile=max_context")) {
        return {
          json: async () => ({
            matrix: [{ model: "qwen2.5:7b", fit_mode: "HYBRID_GPU_RAM_OFFLOAD", recommended_ctx_size: 32768 }],
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    };

    // Cold load where client default ('auto_balanced') differs from server ('max_speed')
    await hwFitMod.refreshHardwareFitCache({ force: false, skipRender: true });
    assert.deepEqual(fetchCalls, [
      "http://127.0.0.1:8765/api/hardware/deep_status",
      "http://127.0.0.1:8765/api/hardware/model_fit_matrix?profile=auto_balanced",
      "http://127.0.0.1:8765/api/hardware/model_fit_matrix?profile=max_speed",
    ]);
    assert.equal(hwFitMod.hwFitCache.profile, "max_speed");
    assert.equal(hwFitMod.lookupModelFit("qwen2.5:7b").fit_mode, "GPU_FULL");

    // Explicit profile change forces fresh fit matrix fetch for the requested profile without fallback re-fetch
    fetchCalls.length = 0;
    await hwFitMod.refreshHardwareFitCache({ profileOverride: "max_context", force: true, skipRender: true });
    assert.deepEqual(fetchCalls, [
      "http://127.0.0.1:8765/api/hardware/deep_status",
      "http://127.0.0.1:8765/api/hardware/model_fit_matrix?profile=max_context",
    ]);
    assert.equal(hwFitMod.hwFitCache.profile, "max_context");
    assert.equal(hwFitMod.lookupModelFit("qwen2.5:7b").recommended_ctx_size, 32768);
  });

  it("still renders installed models and selectors once if hardware endpoints fail or time out", async () => {
    let selectorRenderCount = 0;
    globalThis.populateFollowUpModelSelector = () => {
      selectorRenderCount += 1;
    };
    globalThis.fetchBridgeJson = async () => SAMPLE_PREFLIGHT;
    globalThis.fetch = async () => {
      throw new Error("Simulated hardware timeout");
    };

    await hwFitMod.loadInstalledModels({ forceFit: true });

    assert.equal(globalThis.installedModelsList._innerHtmlWrites, 1);
    assert.equal(selectorRenderCount, 1);
    assert.equal(globalThis.installedModelsList.children.length, 1);
    // Neutral render without throwing when fit cache is empty
    assert.doesNotMatch(globalThis.installedModelsList.children[0].innerHTML, /model-fit-badge/);
  });
});
