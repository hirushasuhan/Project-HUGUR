/**
 * Node ES Module Behavioral Tests for Model Hub Queue Completion Refresh,
 * Active-Only Queue Badge, Completed Card Actions, and Enqueue Lock.
 */

import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";

// Minimal DOM & browser host shims for direct ES module execution in Node
class FakeClassList {
  constructor(initial = []) {
    this._set = new Set(initial);
  }
  add(...names) {
    names.forEach((n) => this._set.add(n));
  }
  remove(...names) {
    names.forEach((n) => this._set.delete(n));
  }
  toggle(name, force) {
    if (force === undefined) {
      if (this._set.has(name)) {
        this._set.delete(name);
        return false;
      }
      this._set.add(name);
      return true;
    }
    if (force) {
      this._set.add(name);
      return true;
    }
    this._set.delete(name);
    return false;
  }
  contains(name) {
    return this._set.has(name);
  }
}

class FakeElement {
  constructor(tagName = "div", id = "") {
    this.tagName = tagName.toUpperCase();
    this.id = id;
    this.className = "";
    this.classList = new FakeClassList();
    this.dataset = {};
    this.attributes = new Map();
    this.textContent = "";
    this.innerHTML = "";
    this.disabled = false;
    this.isConnected = true;
    this.children = [];
    this.listeners = new Map();
  }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
  }
  getAttribute(k) {
    return this.attributes.has(k) ? this.attributes.get(k) : null;
  }
  removeAttribute(k) {
    this.attributes.delete(k);
  }
  hasAttribute(k) {
    return this.attributes.has(k);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  async click() {
    if (this.disabled) return;
    const fns = this.listeners.get("click") || [];
    for (const fn of fns) {
      await fn({ target: this, preventDefault: () => {} });
    }
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  querySelector(selector) {
    if (selector === ".btn-q-use-chat" && this.innerHTML.includes("btn-q-use-chat")) {
      if (!this._useChatBtn) {
        this._useChatBtn = new FakeElement("button");
        this._useChatBtn.className = "btn btn-primary btn-xs btn-q-use-chat";
        this._useChatBtn.textContent = "Use in Chat";
      }
      return this._useChatBtn;
    }
    return null;
  }
  querySelectorAll(selector) {
    if (selector === ".btn-q-action") return [];
    return [];
  }
}

const domRegistry = new Map();
const toastContainerEl = new FakeElement("div", "toast-container");
domRegistry.set("toast-container", toastContainerEl);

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
  _data: new Map([["pai_toast_auto_dismiss", "false"]]),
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
globalThis.API_BASE = "http://127.0.0.1:8765";
const escapeHtmlShim = (v) =>
  String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
globalThis.HugurMarkdownCore = { escapeHtml: escapeHtmlShim };

globalThis.document = {
  readyState: "loading",
  addEventListener: () => {},
  getElementById: (id) => domRegistry.get(id) || null,
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: (tag) => new FakeElement(tag),
  documentElement: { getAttribute: () => "dark", setAttribute: () => {}, style: {} },
  body: { classList: new FakeClassList(), appendChild: () => {} },
};

const {
  _hubState,
  loadHubQueue,
  renderHubQueue,
  handleHubQueueAction,
  hasActiveQueueJobForSelection,
  syncHubInspectorQueueButton,
  _resolveCompletedQueueModelName,
} = await import("../desktop/ui/modules/models/model_hub.js");
const lifecycleMod = await import("../desktop/ui/modules/client/lifecycle.js");

function makeJsonResponse(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (h) => (String(h).toLowerCase() === "content-type" ? "application/json" : null) },
    json: async () => payload,
  };
}

function resetHarness() {
  domRegistry.clear();
  toastContainerEl.children = [];
  toastContainerEl.innerHTML = "";
  domRegistry.set("toast-container", toastContainerEl);
  domRegistry.set("hub-queue-list", new FakeElement("div", "hub-queue-list"));
  domRegistry.set("hub-queue-count-badge", new FakeElement("span", "hub-queue-count-badge"));
  domRegistry.set("btn-hub-queue-download", new FakeElement("button", "btn-hub-queue-download"));

  _hubState.activeTab = "queue";
  _hubState.selectedDetail = null;
  _hubState.selectedQuantIdx = 0;
  _hubState.includeMmproj = false;
  _hubState.targetRuntime = "llama.cpp";
  _hubState.watchFolders = [];
  _hubState.detectedFolders = [];
  _hubState.indexedModels = [];
  _hubState.queueJobs = [];
  _hubState.knownCompletedJobIds = new Set();
  _hubState.queueHydrated = false;
  _hubState.enqueueInFlight = false;
  _hubState.queuePoller = null;
}

describe("Model Hub Queue completion refresh, active-only badge, and enqueue lock", () => {
  beforeEach(() => {
    resetHarness();
  });

  it("refreshes watch folders and installed models once when a job transitions to completed, updates badge strictly to activeCount, and stops poller", async () => {
    const events = [];
    let pollerStarts = 0;
    let pollerStops = 0;
    let watchFolderFetches = 0;
    let installedModelLoads = 0;

    let pollerRunning = false;
    globalThis.createManagedPoller = () => ({
      start: () => {
        pollerRunning = true;
        pollerStarts += 1;
        events.push("poller:start");
      },
      stop: () => {
        pollerRunning = false;
        pollerStops += 1;
        events.push("poller:stop");
      },
      triggerNow: () => Promise.resolve(),
      isRunning: () => pollerRunning,
    });

    let currentJobs = [
      {
        job_id: "dl-101",
        model_id: "bartowski/Llama-3.2-3B-Instruct-GGUF",
        quantization: "Q4_K_M",
        runtime: "llama.cpp",
        status: "downloading",
        progress_pct: 55.0,
        files: [
          {
            filename: "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
            downloaded_bytes: 1100000000,
            size_bytes: 2020000000,
            status: "downloading",
            sha256_verified: false,
          },
        ],
      },
    ];

    globalThis.fetch = async (url) => {
      if (String(url).includes("/api/hub/queue")) {
        return makeJsonResponse({ success: true, jobs: currentJobs });
      }
      if (String(url).includes("/api/hub/watch_folders")) {
        watchFolderFetches += 1;
        events.push("loadHubWatchFolders");
        return makeJsonResponse({
          success: true,
          watch_folders: [{ path: "/models", model_count: 1 }],
          detected_folders: [],
          models: [
            {
              name: "Llama-3.2-3B-Instruct-Q4_K_M",
              path: "/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
              quantization: "Q4_K_M",
              size_gb: 2.02,
            },
          ],
        });
      }
      if (String(url).includes("/api/system/preflight")) {
        installedModelLoads += 1;
        events.push("loadInstalledModels");
        return makeJsonResponse({
          ollama: { running: true },
          models: { installed: [], recommended: [] },
        });
      }
      return makeJsonResponse({ success: true });
    };

    // Poll 1: active download -> badge is "1", not muted, poller starts
    await loadHubQueue();
    const badge = domRegistry.get("hub-queue-count-badge");
    assert.equal(badge.textContent, "1");
    assert.equal(badge.classList.contains("hub-tab-count-muted"), false);
    assert.equal(pollerStarts, 1);
    assert.equal(watchFolderFetches, 0);
    assert.equal(installedModelLoads, 0);

    // Poll 2: job transitions to completed alongside another cancelled historical job
    currentJobs = [
      {
        ...currentJobs[0],
        status: "completed",
        progress_pct: 100.0,
        files: [
          {
            filename: "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
            downloaded_bytes: 2020000000,
            size_bytes: 2020000000,
            status: "completed",
            sha256_verified: true,
          },
        ],
      },
      {
        job_id: "dl-100",
        model_id: "old/cancelled-model-GGUF",
        quantization: "Q4_K_M",
        runtime: "llama.cpp",
        status: "cancelled",
        progress_pct: 10.0,
        files: [],
      },
    ];

    await loadHubQueue();

    // Badge strictly reflects activeCount (0) and is muted even with 2 historical jobs
    assert.equal(badge.textContent, "0");
    assert.equal(badge.classList.contains("hub-tab-count-muted"), true);

    // Both refreshes ran once before stopping the poller
    assert.equal(watchFolderFetches, 1);
    assert.equal(installedModelLoads, 1);
    assert.equal(pollerStops, 1);
    assert.ok(events.indexOf("loadHubWatchFolders") < events.indexOf("poller:stop"));
    assert.ok(events.indexOf("loadInstalledModels") < events.indexOf("poller:stop"));

    // Model Ready toast with Open Chat action fired once
    assert.equal(toastContainerEl.children.length, 1);
    assert.match(toastContainerEl.children[0].className, /toast-success/);
    assert.match(toastContainerEl.children[0].innerHTML, /Model Ready/);
    assert.match(toastContainerEl.children[0].innerHTML, /Open Chat/);

    // Poll 3: same completed job remains -> no redundant disk scans or duplicate toasts
    await loadHubQueue();
    assert.equal(watchFolderFetches, 1);
    assert.equal(installedModelLoads, 1);
    assert.equal(toastContainerEl.children.length, 1);
  });

  it("renders completed queue card with confirmation copy, Use in Chat, and Dismiss, and switches model to Chat on click", async () => {
    const switchedModels = [];
    lifecycleMod.switchTab("models");
    globalThis.fetch = async (url, opts = {}) => {
      if (String(url).includes("/api/models/switch") && opts.method === "POST") {
        const body = JSON.parse(opts.body || "{}");
        switchedModels.push(body.model);
        return makeJsonResponse({ success: true, active_model: body.model });
      }
      return makeJsonResponse({ success: true, models: { installed: [], recommended: [] } });
    };

    _hubState.indexedModels = [
      {
        name: "Llama-3.2-3B-Instruct-Q4_K_M",
        path: "/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
      },
    ];

    const completedJob = {
      job_id: "dl-201",
      model_id: "bartowski/Llama-3.2-3B-Instruct-GGUF",
      quantization: "Q4_K_M",
      runtime: "llama.cpp",
      status: "completed",
      progress_pct: 100,
      files: [
        {
          filename: "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
          downloaded_bytes: 2020000000,
          size_bytes: 2020000000,
          status: "completed",
          sha256_verified: true,
        },
      ],
    };

    assert.equal(
      _resolveCompletedQueueModelName(completedJob),
      "Llama-3.2-3B-Instruct-Q4_K_M",
    );

    renderHubQueue([completedJob]);
    const listEl = domRegistry.get("hub-queue-list");
    assert.equal(listEl.children.length, 1);
    const card = listEl.children[0];
    assert.match(card.innerHTML, /Added to Local Libraries and ready in Chat/);
    assert.match(card.innerHTML, /Use in Chat/);
    assert.match(card.innerHTML, /Dismiss/);
    assert.match(card.innerHTML, /SHA-256 OK/);

    const useChatBtn = card.querySelector(".btn-q-use-chat");
    assert.ok(useChatBtn);
    await useChatBtn.click();
    assert.deepEqual(switchedModels, ["Llama-3.2-3B-Instruct-Q4_K_M"]);
    assert.equal(lifecycleMod.currentTab, "chat");
    assert.equal(useChatBtn.disabled, false);
  });

  it("locks #btn-hub-queue-download while POST /api/hub/queue is in flight, sends only one request on rapid double-click, and re-enables on failure", async () => {
    const detail = {
      id: "bartowski/Llama-3.2-3B-Instruct-GGUF",
      registry: "huggingface",
      quantizations: [
        {
          quant: "Q4_K_M",
          size_gb: 2.02,
          shards: [
            {
              filename: "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
              url: "https://huggingface.co/example/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
              size_bytes: 2020000000,
              sha256: "abc",
            },
          ],
        },
      ],
      mmproj_files: [],
    };
    _hubState.selectedDetail = detail;
    _hubState.selectedQuantIdx = 0;
    _hubState.targetRuntime = "llama.cpp";

    let postCount = 0;
    let resolvePost;
    const pendingPost = new Promise((resolve) => {
      resolvePost = resolve;
    });

    globalThis.fetch = async (url, opts = {}) => {
      if (String(url).includes("/api/hub/queue") && opts.method === "POST") {
        postCount += 1;
        return pendingPost;
      }
      return makeJsonResponse({ success: true, jobs: [] });
    };

    const btn = domRegistry.get("btn-hub-queue-download");

    // Fire two rapid calls before the first resolves
    const first = handleHubQueueAction(detail);
    assert.equal(_hubState.enqueueInFlight, true);
    assert.equal(btn.disabled, true);
    assert.equal(btn.textContent, "Queueing download...");
    assert.equal(btn.getAttribute("aria-busy"), "true");

    const second = handleHubQueueAction(detail);
    assert.equal(postCount, 1);

    // Fail the request -> finally block must unlock and restore CTA
    resolvePost(makeJsonResponse({ success: false, error: "Bridge offline" }, 503));
    await Promise.all([first, second]);

    assert.equal(postCount, 1);
    assert.equal(_hubState.enqueueInFlight, false);
    assert.equal(btn.disabled, false);
    assert.equal(btn.getAttribute("aria-busy"), null);
    assert.equal(btn.textContent, "Queue Download (llama.cpp)");
    assert.equal(toastContainerEl.children.length, 1);
    assert.match(toastContainerEl.children[0].className, /toast-error/);
  });

  it("disables #btn-hub-queue-download with Already in Queue for active matching model, quantization, and runtime", () => {
    const detail = {
      id: "bartowski/Llama-3.2-3B-Instruct-GGUF",
      registry: "huggingface",
      quantizations: [
        { quant: "Q4_K_M", shards: [{ filename: "a.gguf", url: "https://example.invalid/a.gguf" }] },
        { quant: "Q8_0", shards: [{ filename: "b.gguf", url: "https://example.invalid/b.gguf" }] },
      ],
    };
    _hubState.selectedDetail = detail;
    _hubState.selectedQuantIdx = 0;
    _hubState.targetRuntime = "llama.cpp";
    _hubState.queueJobs = [
      {
        job_id: "dl-301",
        model_id: "bartowski/Llama-3.2-3B-Instruct-GGUF",
        quantization: "Q4_K_M",
        runtime: "llama.cpp",
        status: "downloading",
      },
    ];

    const btn = domRegistry.get("btn-hub-queue-download");
    assert.equal(hasActiveQueueJobForSelection(detail, 0, "llama.cpp"), true);
    syncHubInspectorQueueButton(detail);
    assert.equal(btn.disabled, true);
    assert.equal(btn.textContent, "Already in Queue");

    // Switching quantization re-enables the button
    _hubState.selectedQuantIdx = 1;
    assert.equal(hasActiveQueueJobForSelection(detail, 1, "llama.cpp"), false);
    syncHubInspectorQueueButton(detail);
    assert.equal(btn.disabled, false);
    assert.equal(btn.textContent, "Queue Download (llama.cpp)");

    // Switching runtime on Q4_K_M to ollama also re-enables the button
    _hubState.selectedQuantIdx = 0;
    _hubState.targetRuntime = "ollama";
    assert.equal(hasActiveQueueJobForSelection(detail, 0, "ollama"), false);
    syncHubInspectorQueueButton(detail);
    assert.equal(btn.disabled, false);
    assert.equal(btn.textContent, "Queue Download (Ollama)");

    // Completed job does NOT block re-enqueueing
    _hubState.targetRuntime = "llama.cpp";
    _hubState.queueJobs[0].status = "completed";
    assert.equal(hasActiveQueueJobForSelection(detail, 0, "llama.cpp"), false);
    syncHubInspectorQueueButton(detail);
    assert.equal(btn.disabled, false);
    assert.equal(btn.textContent, "Queue Download (llama.cpp)");
  });
});
