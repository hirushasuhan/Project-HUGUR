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
const installedModelsListEl = makeMockElement("DIV");
const followupModelSelectEl = makeMockElement("SELECT");
elementsById.set("installed-models-list", installedModelsListEl);
elementsById.set("select-followup-model", followupModelSelectEl);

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
globalThis.HugurMarkdownCore = {
  escapeHtml: (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;"),
};

const hwFitMod = await import("../desktop/ui/modules/models/hardware_fit.js");
const hubMod = await import("../desktop/ui/modules/models/model_hub.js");
const lifecycleMod = await import("../desktop/ui/modules/client/lifecycle.js");
const featureLoaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
await featureLoaderMod.ensureTabFeatures("models");

lifecycleMod.registerLifecycleHooks({
  loadInstalledModels: hwFitMod.loadInstalledModels,
  getHubState: () => hubMod._hubState,
  loadHubQueue: hubMod.loadHubQueue,
  loadHubSearch: hubMod.loadHubSearch,
  loadHubWatchFolders: hubMod.loadHubWatchFolders,
});

function makeJsonResponse(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (h) => (String(h).toLowerCase() === "content-type" ? "application/json" : null) },
    text: async () => JSON.stringify(payload),
    json: async () => payload,
  };
}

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
  installedModelsListEl.innerHTML = "";
  installedModelsListEl._innerHtmlWrites = 0;
  installedModelsListEl.children = [];
  followupModelSelectEl.innerHTML = "";
  followupModelSelectEl._innerHtmlWrites = 0;
  followupModelSelectEl.children = [];

  hwFitMod.hwFitCache.profile = "auto_balanced";
  hwFitMod.hwFitCache.deepHardware = null;
  hwFitMod.hwFitCache.fitMatrix = [];
  hwFitMod.hwFitCache.fitByModel = new Map();
  hwFitMod.hwFitCache.memoryStatus = null;
  hwFitMod.hwFitCache.lastFetchedAt = 0;
  hwFitMod.hwFitCache.inFlight = null;

  hubMod._hubState.activeTab = "discover";
  hubMod._hubState.models = [];

  hwFitMod.__set_availableModels([]);
  hwFitMod.__set_activeModel("qwen2.5:7b");
  elementsById.set("installed-models-list", installedModelsListEl);
  elementsById.set("select-followup-model", followupModelSelectEl);
  elementsById.set("storage-free-display", makeMockElement("SPAN"));
  elementsById.set("setting-hw-profile", Object.assign(makeMockElement("SELECT"), { value: "auto_balanced" }));
  elementsById.set("hub-model-list", makeMockElement("DIV"));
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
    const hubLoaderCalls = { search: 0, watch: 0, queue: 0 };

    globalThis.fetch = (url) => {
      const sUrl = String(url);
      if (sUrl.includes("/api/system/preflight")) {
        startedRequests.push("/api/system/preflight");
        return preflightDef.promise;
      }
      if (sUrl.endsWith("/api/hardware/deep_status")) {
        startedRequests.push(sUrl);
        return deepDef.promise;
      }
      if (sUrl.includes("/api/hardware/model_fit_matrix?profile=auto_balanced")) {
        startedRequests.push(sUrl);
        return fitDef.promise;
      }
      if (sUrl.includes("/api/hub/search")) {
        hubLoaderCalls.search += 1;
        return Promise.resolve(makeJsonResponse({ success: true, models: [] }));
      }
      if (sUrl.includes("/api/hub/watch_folders")) {
        hubLoaderCalls.watch += 1;
        return Promise.resolve(makeJsonResponse({ success: true, watch_folders: [], detected_folders: [], models: [] }));
      }
      if (sUrl.includes("/api/hub/queue")) {
        hubLoaderCalls.queue += 1;
        return Promise.resolve(makeJsonResponse({ success: true, jobs: [] }));
      }
      throw new Error(`Unexpected fetch URL: ${sUrl}`);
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
    assert.equal(installedModelsListEl._innerHtmlWrites, 0);
    assert.equal(followupModelSelectEl._innerHtmlWrites, 0);

    // Resolve all three concurrently
    preflightDef.resolve(makeJsonResponse(SAMPLE_PREFLIGHT.data));
    deepDef.resolve(
      makeJsonResponse({
        profile: "auto_balanced",
        deep_hardware: { budget: { compute_tier: "BALANCED" } },
      }),
    );
    fitDef.resolve(
      makeJsonResponse({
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
    );

    // Wait for microtasks / Promise.allSettled completion
    await new Promise((r) => setTimeout(r, 15));

    // Exactly ONE render of installed models and ONE render of selectors
    assert.equal(installedModelsListEl._innerHtmlWrites, 1);
    assert.equal(followupModelSelectEl._innerHtmlWrites, 1);
    assert.equal(installedModelsListEl.children.length, 1);
    // The single render already has the hardware fit badge populated (zero badge churn)
    assert.match(installedModelsListEl.children[0].innerHTML, /GPU Full/);
  });

  it("repeat switchTab('models') within 8s reuses hwFitCache without re-fetching hardware endpoints", async () => {
    const fetchCalls = [];

    globalThis.fetch = async (url) => {
      const sUrl = String(url);
      if (sUrl.includes("/api/system/preflight")) {
        fetchCalls.push("/api/system/preflight");
        return makeJsonResponse(SAMPLE_PREFLIGHT.data);
      }
      if (sUrl.endsWith("/api/hardware/deep_status")) {
        fetchCalls.push(sUrl);
        return makeJsonResponse({
          profile: "auto_balanced",
          deep_hardware: { budget: { compute_tier: "BALANCED" } },
        });
      }
      if (sUrl.includes("/api/hardware/model_fit_matrix")) {
        fetchCalls.push(sUrl);
        return makeJsonResponse({
          matrix: [{ model: "qwen2.5:7b", fit_mode: "GPU_FULL", recommended_ctx_size: 8192 }],
        });
      }
      if (sUrl.includes("/api/hub/")) {
        return makeJsonResponse({ success: true, models: [], watch_folders: [], detected_folders: [], jobs: [] });
      }
      throw new Error(`Unexpected fetch URL: ${sUrl}`);
    };

    // Cold visit
    lifecycleMod.switchTab("models");
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(fetchCalls.length, 3);
    assert.equal(installedModelsListEl._innerHtmlWrites, 1);
    assert.equal(followupModelSelectEl._innerHtmlWrites, 1);

    // Repeat visit within 8s TTL
    fetchCalls.length = 0;
    lifecycleMod.switchTab("models");
    await new Promise((r) => setTimeout(r, 15));

    assert.deepEqual(fetchCalls, ["/api/system/preflight"]);
    assert.equal(installedModelsListEl._innerHtmlWrites, 2);
    assert.equal(followupModelSelectEl._innerHtmlWrites, 2);
    assert.match(installedModelsListEl.children[0].innerHTML, /GPU Full/);
  });

  it("scopes switchTab('models') to the active hub sub-tab and preserves switchHubTab lazy loading", async () => {
    const calls = { preflight: 0, search: 0, watch: 0, queue: 0 };
    const hubFetchUrls = [];
    globalThis.fetch = async (url) => {
      const sUrl = String(url);
      hubFetchUrls.push(sUrl);
      if (sUrl.includes("/api/system/preflight")) {
        calls.preflight += 1;
        return makeJsonResponse(SAMPLE_PREFLIGHT.data);
      }
      if (sUrl.includes("/api/hub/search")) {
        calls.search += 1;
      } else if (sUrl.includes("/api/hub/watch_folders")) {
        calls.watch += 1;
      } else if (sUrl.includes("/api/hub/queue")) {
        calls.queue += 1;
      }
      return makeJsonResponse({ success: true, models: [], watch_folders: [], detected_folders: [], jobs: [], matrix: [] });
    };

    hubMod._hubState.activeTab = "local";
    lifecycleMod.switchTab("models");
    assert.equal(calls.preflight, 1);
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
    globalThis.fetch = async (url) => {
      if (String(url).includes("/api/system/preflight")) {
        return makeJsonResponse(SAMPLE_PREFLIGHT.data);
      }
      throw new Error("Simulated hardware timeout");
    };

    await hwFitMod.loadInstalledModels({ forceFit: true });

    assert.equal(installedModelsListEl._innerHtmlWrites, 1);
    assert.equal(followupModelSelectEl._innerHtmlWrites, 1);
    assert.equal(installedModelsListEl.children.length, 1);
    // Neutral render without throwing when fit cache is empty
    assert.doesNotMatch(installedModelsListEl.children[0].innerHTML, /model-fit-badge/);
  });
});
