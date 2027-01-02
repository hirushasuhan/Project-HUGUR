/**
 * Unit tests for bounded RAG batch upload concurrency, deferRender,
 * throttled #rag-dropzone-target progress updates, and error resilience in:
 *   - desktop/ui/modules/rag/documents_drawer.js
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
  const attrs = new Map();
  const el = {
    tagName,
    className: "",
    classList: makeClassList(),
    dataset: {},
    style: {},
    children: [],
    textContent: "",
    value: "",
    disabled: false,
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
    setAttribute(name, val) {
      attrs.set(String(name), String(val));
    },
    getAttribute(name) {
      return attrs.has(String(name)) ? attrs.get(String(name)) : null;
    },
    removeAttribute(name) {
      attrs.delete(String(name));
    },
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

function makeJsonResponse(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (h) => (String(h).toLowerCase() === "content-type" ? "application/json" : null),
    },
    text: async () => JSON.stringify(payload),
    json: async () => payload,
  };
}

function makeMockFile(name, content = "sample document text", extra = {}) {
  return {
    name,
    size: extra.size !== undefined ? extra.size : content.length,
    webkitRelativePath: extra.webkitRelativePath || "",
    _content: content,
    _failRead: Boolean(extra.failRead),
    _throwRead: Boolean(extra.throwRead),
  };
}

class MockFileReader {
  readAsDataURL(file) {
    if (file && file._throwRead) {
      throw new Error("Simulated synchronous FileReader failure");
    }
    queueMicrotask(() => {
      if (file && file._failRead) {
        if (typeof this.onerror === "function") {
          this.onerror(new Error("Simulated FileReader onerror"));
        }
        return;
      }
      const b64 = Buffer.from(String((file && file._content) || ""), "utf8").toString("base64");
      this.result = `data:text/plain;base64,${b64}`;
      if (typeof this.onload === "function") {
        this.onload();
      }
    });
  }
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
globalThis.FileReader = MockFileReader;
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
const listEl = makeMockElement("DIV");
const dropzoneEl = makeMockElement("DIV");
const targetHintEl = makeMockElement("DIV");
const targetSelectEl = makeMockElement("SELECT");

globalThis.document = {
  readyState: "loading",
  activeElement: null,
  addEventListener: () => {},
  getElementById: (id) => elementsById.get(id) || null,
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: (tag) => makeMockElement(String(tag || "div").toUpperCase()),
  createTextNode: (text) => ({ nodeType: 3, textContent: String(text) }),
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

const toasts = [];
globalThis.window.HugurA11y = {
  announceStatus: (msg) => toasts.push({ level: "status", msg }),
  announceAlert: (msg) => toasts.push({ level: "alert", msg }),
};

const drawerMod = await import("../desktop/ui/modules/rag/documents_drawer.js");

const SAMPLE_COLLECTION = {
  id: "col-docs",
  name: "Project Docs",
  file_count: 0,
  documents: [],
};

function resetHarness() {
  elementsById.clear();
  for (const el of [listEl, dropzoneEl, targetHintEl, targetSelectEl]) {
    el.innerHTML = "";
    el._innerHtmlWrites = 0;
    el.children = [];
    el.textContent = "";
    el.value = "";
    el.disabled = false;
  }
  dropzoneEl.removeAttribute("aria-busy");
  elementsById.set("rag-collections-list", listEl);
  elementsById.set("rag-dropzone", dropzoneEl);
  elementsById.set("rag-dropzone-target", targetHintEl);
  elementsById.set("rag-dropzone-target-select", targetSelectEl);

  toasts.length = 0;
  drawerMod.__set_ragCollections([{ ...SAMPLE_COLLECTION, documents: [] }]);
  drawerMod.__set_ragCollectionsLoadedOnce(true);
  drawerMod.__set_ragCollectionsLoading(false);
  drawerMod.__set_ragCollectionsError("");
  drawerMod.__set_ragPendingUploads([]);
  drawerMod.__set_ragPendingUploadSeq(0);

  delete globalThis.requestAnimationFrame;
  delete globalThis.cancelAnimationFrame;
}

async function flushMicrotasks(rounds = 8) {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
  }
}

describe("RAG batch upload bounded concurrency and throttled DOM updates", () => {
  beforeEach(() => {
    resetHarness();
  });

  it("caps default concurrency at 3 for a 10-file batch and rebuilds #rag-collections-list at most twice", async () => {
    let inFlight = 0;
    let maxInFlight = 0;
    let uploadCalls = 0;
    let refreshCalls = 0;
    const pendingUploads = [];
    const observedHints = [];

    // Mock requestAnimationFrame so we can verify in-place progress updates
    let nextFrameId = 1;
    const frameCallbacks = new Map();
    globalThis.requestAnimationFrame = (cb) => {
      const id = nextFrameId++;
      frameCallbacks.set(id, cb);
      return id;
    };
    globalThis.cancelAnimationFrame = (id) => {
      frameCallbacks.delete(id);
    };
    const flushAnimationFrames = () => {
      const entries = Array.from(frameCallbacks.entries());
      frameCallbacks.clear();
      for (const [, cb] of entries) {
        cb();
      }
    };

    globalThis.fetch = async (url, init) => {
      if (String(url).endsWith("/api/rag/collections/upload")) {
        uploadCalls += 1;
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        const body = JSON.parse(init.body);
        const gate = deferred();
        pendingUploads.push({ body, gate });
        const payload = await gate.promise;
        inFlight -= 1;
        return makeJsonResponse(payload, 200);
      }
      if (String(url).endsWith("/api/rag/collections")) {
        refreshCalls += 1;
        return makeJsonResponse({
          success: true,
          collections: [
            {
              ...SAMPLE_COLLECTION,
              file_count: uploadCalls,
              documents: Array.from({ length: uploadCalls }, (_, idx) => ({
                id: `doc-${idx + 1}`,
                filename: `doc-${idx + 1}.md`,
                chunk_count: 2,
              })),
            },
          ],
        });
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    };

    const files = Array.from({ length: 10 }, (_, idx) =>
      makeMockFile(`doc-${idx + 1}.md`, `# Document ${idx + 1}`)
    );

    const batchPromise = drawerMod.uploadBatchToRagCollection(files, "col-docs", {
      isBatch: true,
    });

    await flushMicrotasks();

    // Immediately after batch start: 1 full list rebuild, busy state set, and exactly 3 workers in flight
    assert.equal(listEl._innerHtmlWrites, 1, "Expected exactly 1 list rebuild at batch start");
    assert.equal(dropzoneEl.getAttribute("aria-busy"), "true");
    assert.equal(targetHintEl.textContent, "Indexing 0/10 files...");
    assert.equal(inFlight, 3, "Expected exactly 3 concurrent uploads at default concurrency");
    assert.equal(maxInFlight, 3);

    // Complete uploads in waves while checking that #rag-collections-list is NOT rebuilt mid-batch
    while (pendingUploads.length > 0) {
      const current = pendingUploads.shift();
      current.gate.resolve({
        success: true,
        document: { id: `id-${current.body.name}`, chunk_count: 2 },
      });
      await flushMicrotasks();
      flushAnimationFrames();
      if (targetHintEl.textContent.startsWith("Indexing ")) {
        observedHints.push(targetHintEl.textContent);
      }
      // Still only the initial list rebuild until the batch finishes
      if (pendingUploads.length > 0) {
        assert.equal(
          listEl._innerHtmlWrites,
          1,
          "Expected zero #rag-collections-list rebuilds during active batch uploads"
        );
      }
    }

    const result = await batchPromise;

    assert.deepEqual(result, { uploaded: 10, skipped: 0, failed: 0 });
    assert.equal(uploadCalls, 10);
    assert.equal(refreshCalls, 1, "Expected exactly 1 trailing fetchRagCollections call");
    assert.equal(maxInFlight, 3, "Default concurrency must cap in-flight uploads at 3");
    assert.equal(
      listEl._innerHtmlWrites,
      2,
      "Expected at most 2 #rag-collections-list rebuilds (batch start + trailing fetch)"
    );
    assert.equal(dropzoneEl.getAttribute("aria-busy"), "false");
    assert.equal(drawerMod.ragPendingUploads.length, 0, "No stale pending uploads may remain");
    assert.ok(
      observedHints.some((h) => /^Indexing [1-9]\/10 files\.\.\.$/.test(h)),
      `Expected throttled in-place progress updates on #rag-dropzone-target, got: ${JSON.stringify(observedHints)}`
    );
    assert.equal(frameCallbacks.size, 0, "Pending animation frames must be cancelled in finally");
    assert.equal(toasts.length, 1);
    assert.match(toasts[0].msg, /Indexed 10 files into Project Docs/);
  });

  it("clamps options.concurrency to [1, 4] and defaults invalid values to 3", async () => {
    const cases = [
      { input: 0, expectedMax: 1 },
      { input: -3, expectedMax: 1 },
      { input: 1, expectedMax: 1 },
      { input: 2, expectedMax: 2 },
      { input: 4, expectedMax: 4 },
      { input: 10, expectedMax: 4 },
      { input: "not-a-number", expectedMax: 3 },
    ];

    for (const tc of cases) {
      resetHarness();
      let inFlight = 0;
      let maxInFlight = 0;

      globalThis.fetch = async (url) => {
        if (String(url).endsWith("/api/rag/collections/upload")) {
          inFlight += 1;
          maxInFlight = Math.max(maxInFlight, inFlight);
          await new Promise((r) => setTimeout(r, 15));
          inFlight -= 1;
          return makeJsonResponse({ success: true, document: { id: "d1", chunk_count: 1 } });
        }
        return makeJsonResponse({ success: true, collections: [SAMPLE_COLLECTION] });
      };

      const files = Array.from({ length: 6 }, (_, idx) =>
        makeMockFile(`clamp-${idx}.txt`, `content ${idx}`)
      );
      const res = await drawerMod.uploadBatchToRagCollection(files, "col-docs", {
        isBatch: true,
        concurrency: tc.input,
      });

      assert.deepEqual(res, { uploaded: 6, skipped: 0, failed: 0 });
      assert.equal(
        maxInFlight,
        tc.expectedMax,
        `Expected maxInFlight=${tc.expectedMax} for concurrency=${String(tc.input)}, got ${maxInFlight}`
      );
      assert.equal(listEl._innerHtmlWrites, 2);
    }
  });

  it("preserves exact uploaded/skipped/failed counts and cleans ragPendingUploads on partial failures", async () => {
    let refreshCalls = 0;

    globalThis.fetch = async (url, init) => {
      if (String(url).endsWith("/api/rag/collections/upload")) {
        const body = JSON.parse(init.body);
        await new Promise((r) => setTimeout(r, 10));
        if (body.name === "http-fail.md") {
          return makeJsonResponse({ success: false, error: "Indexing error" }, 500);
        }
        if (body.name === "net-fail.md") {
          throw new Error("Connection reset");
        }
        return makeJsonResponse({
          success: true,
          document: { id: `id-${body.name}`, chunk_count: 3 },
        });
      }
      if (String(url).endsWith("/api/rag/collections")) {
        refreshCalls += 1;
        return makeJsonResponse({ success: true, collections: [SAMPLE_COLLECTION] });
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const files = [
      makeMockFile("good-1.md", "ok 1"),
      makeMockFile("http-fail.md", "fails with 500"),
      makeMockFile("net-fail.md", "fails with network error"),
      makeMockFile("reader-onerror.md", "fails onerror", { failRead: true }),
      makeMockFile("reader-throw.md", "fails sync throw", { throwRead: true }),
      makeMockFile("good-2.py", "print(1)"),
      makeMockFile("diagram.png", "binary", { webkitRelativePath: "docs/diagram.png" }),
      makeMockFile("HEAD", "ref", { webkitRelativePath: "docs/.git/HEAD" }),
      makeMockFile("tool.exe", "MZ"),
    ];

    const result = await drawerMod.uploadBatchToRagCollection(files, "col-docs", {
      isBatch: true,
    });

    assert.deepEqual(result, { uploaded: 2, skipped: 3, failed: 4 });
    assert.equal(refreshCalls, 1);
    assert.equal(listEl._innerHtmlWrites, 2);
    assert.equal(drawerMod.ragPendingUploads.length, 0, "ragPendingUploads must be empty after failures");
    assert.equal(dropzoneEl.getAttribute("aria-busy"), "false");
    assert.equal(toasts.length, 1);
    assert.equal(toasts[0].level, "alert");
    assert.match(toasts[0].msg, /Indexed 2 files into Project Docs \(3 skipped, 4 failed\)/);
  });

  it("updates #rag-dropzone-target via 100ms timer fallback when requestAnimationFrame is unavailable", async () => {
    const observedHints = [];
    const pendingUploads = [];

    globalThis.fetch = async (url, init) => {
      if (String(url).endsWith("/api/rag/collections/upload")) {
        const body = JSON.parse(init.body);
        const gate = deferred();
        pendingUploads.push({ body, gate });
        const payload = await gate.promise;
        return makeJsonResponse(payload, 200);
      }
      return makeJsonResponse({ success: true, collections: [SAMPLE_COLLECTION] });
    };

    const files = Array.from({ length: 4 }, (_, idx) =>
      makeMockFile(`fallback-${idx + 1}.txt`, `hello ${idx + 1}`)
    );

    const batchPromise = drawerMod.uploadBatchToRagCollection(files, "col-docs", {
      isBatch: true,
    });
    await flushMicrotasks();

    // Resolve first file -> leading-edge fallback updates #rag-dropzone-target immediately
    pendingUploads.shift().gate.resolve({ success: true, document: { id: "d1", chunk_count: 1 } });
    await flushMicrotasks();
    observedHints.push(targetHintEl.textContent);

    // Resolve remaining files
    while (pendingUploads.length > 0) {
      pendingUploads.shift().gate.resolve({ success: true, document: { id: "dx", chunk_count: 1 } });
      await flushMicrotasks();
    }

    const result = await batchPromise;
    assert.deepEqual(result, { uploaded: 4, skipped: 0, failed: 0 });
    assert.equal(listEl._innerHtmlWrites, 2);
    assert.ok(
      observedHints.some((h) => h === "Indexing 1/4 files..."),
      `Expected leading-edge fallback hint update, got: ${JSON.stringify(observedHints)}`
    );

    // Wait >100ms to confirm cancelled fallback timer does NOT overwrite post-batch hint text
    const postBatchHint = targetHintEl.textContent;
    await new Promise((r) => setTimeout(r, 125));
    assert.equal(targetHintEl.textContent, postBatchHint);
  });

  it("keeps single-file upload behavior unchanged when isBatch is false", async () => {
    let refreshCalls = 0;

    globalThis.fetch = async (url) => {
      if (String(url).endsWith("/api/rag/collections/upload")) {
        return makeJsonResponse({
          success: true,
          document: { id: "doc-single", chunk_count: 5 },
        });
      }
      if (String(url).endsWith("/api/rag/collections")) {
        refreshCalls += 1;
        return makeJsonResponse({ success: true, collections: [SAMPLE_COLLECTION] });
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const res = await drawerMod.uploadBatchToRagCollection(
      [makeMockFile("single.md", "# Single")],
      "col-docs"
    );

    assert.deepEqual(res, { uploaded: 1, skipped: 0, failed: 0 });
    assert.equal(refreshCalls, 1);
    assert.equal(listEl._innerHtmlWrites, 2, "Single-file upload renders pending spinner then refreshed list");
    assert.equal(drawerMod.ragPendingUploads.length, 0);
    assert.equal(toasts.length, 1);
    assert.match(toasts[0].msg, /Indexed single\.md \(5 chunks\)/);
  });
});
