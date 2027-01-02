/**
 * Direct Node ES Module Behavioral Test Suite for HUGUR Studio UI Modules.
 *
 * Replaces static text-scraping checks on monolithic desktop/ui/app.js with
 * direct native ES module imports exercising exported functions across 12 UI
 * feature domains under desktop/ui/modules/.
 */

import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs, { readFileSync } from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

// Minimal host globals so browser-targeted ES modules can be imported in Node
globalThis.Element ??= class Element {
  constructor(tagName = "DIV", isContentEditable = false) {
    this.tagName = tagName;
    this.isContentEditable = isContentEditable;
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
globalThis.document ??= {
  readyState: "loading",
  addEventListener: () => {},
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  documentElement: { getAttribute: () => "dark", setAttribute: () => {}, style: {} },
  body: {
    classList: { add: () => {}, remove: () => {}, contains: () => false },
    appendChild: () => {},
  },
};
globalThis.matchMedia ??= () => ({ matches: false, addEventListener: () => {} });
globalThis.location ??= {
  origin: "http://127.0.0.1:8765",
  protocol: "http:",
  hostname: "127.0.0.1",
  port: "8765",
  href: "http://127.0.0.1:8765/",
};
globalThis.createManagedPoller ??= () => ({
  start: () => {},
  stop: () => {},
  triggerNow: () => Promise.resolve(),
  isRunning: () => false,
});
globalThis.addEventListener ??= () => {};

const mainMod = await import("../desktop/ui/modules/main.js");
const bridgeMod = await import("../desktop/ui/modules/client/bridge.js");
const inferenceMod = await import("../desktop/ui/modules/chat/inference_params.js");
const importMod = await import("../desktop/ui/modules/chat/import_modal.js");
const historyMod = await import("../desktop/ui/modules/chat/history_db.js");
const archivingMod = await import("../desktop/ui/modules/chat/archiving.js");
const trustMod = await import("../desktop/ui/modules/security/trust_drawer.js");
const diagMod = await import("../desktop/ui/modules/diagnostics/health_logs.js");
const loadSettingsMod = await import("../desktop/ui/modules/models/load_settings_drawer.js");
const cmdPaletteMod = await import("../desktop/ui/modules/ui/command_palette.js");
const compareMod = await import("../desktop/ui/modules/chat/compare.js");
const compatMod = await import("../desktop/ui/modules/compat/globals.js");

const featureLoaderMod = await import("../desktop/ui/modules/core/feature_loader.js");

describe("1. Module entrypoint & compatibility registry (modules/main.js, compat/globals.js, core/feature_loader.js)", () => {
  it("keeps non-initial feature modules out of main.js static imports", () => {
    const here = path.dirname(fileURLToPath(import.meta.url));
    const mainSrc = fs.readFileSync(
      path.join(here, "..", "desktop", "ui", "modules", "main.js"),
      "utf8"
    );
    const staticImports = new Set(
      Array.from(
        mainSrc.matchAll(/import\s+(?:[\s\S]*?\s+from\s+)?["']\.\/([^"']+\.js)["'];/g),
        (m) => m[1]
      )
    );
    assert.ok(Array.isArray(mainMod.LAZY_UI_MODULES));
    assert.equal(mainMod.LAZY_UI_MODULES.length, 17);
    for (const lazyMod of mainMod.LAZY_UI_MODULES) {
      assert.equal(
        staticImports.has(lazyMod),
        false,
        `Non-initial module ${lazyMod} must not be statically imported in main.js`
      );
    }
    assert.ok(staticImports.size <= 20);
  });

  it("exports full 35-module manifest, exposes only allowlisted legacy-script globals, and deduplicates lazy module loading", async () => {
    assert.ok(Array.isArray(mainMod.LOADED_UI_MODULES));
    assert.equal(mainMod.LOADED_UI_MODULES.length, 35);
    assert.ok(Array.isArray(mainMod.ALL_UI_MODULES));
    assert.ok(mainMod.ALL_UI_MODULES.length >= 35);
    assert.ok(Array.isArray(compatMod.LEGACY_SCRIPT_GLOBALS));
    assert.ok(compatMod.LEGACY_SCRIPT_GLOBALS.length <= 23);
    assert.equal(typeof globalThis.showToast, "function");
    assert.equal(typeof globalThis.sanitizeUrl, "function");
    assert.equal(typeof globalThis.normalizeReasoningEffort, "undefined");
    assert.equal(typeof globalThis.detectAndParseChatImportData, "undefined");

    // Verify deduplication of concurrent ensureModule calls
    const [m1, m2] = await Promise.all([
      featureLoaderMod.ensureModule("cowork/cowork_controller.js"),
      featureLoaderMod.ensureModule("cowork/cowork_controller.js"),
    ]);
    assert.equal(m1, m2);

    await Promise.all(
      mainMod.LAZY_UI_MODULES.map((relPath) => featureLoaderMod.ensureModule(relPath))
    );
    assert.equal(typeof featureLoaderMod.getLoadedModule("cowork/cowork_controller.js"), "object");
  });
});

describe("2. Bridge API module (modules/api/bridge.js)", () => {
  it("formats performative labels and error messages safely", () => {
    assert.equal(typeof bridgeMod.BridgeConnectionStore, "object");
    const errMsg = bridgeMod.formatPanelErrorMessage(new Error("Loopback timeout"));
    assert.match(errMsg, /Loopback timeout/i);
    assert.equal(typeof bridgeMod._escapeCssIdent("panel:1"), "string");
    assert.ok(bridgeMod.formatPerformativeLabel("INFORM").length > 0);
  });
});

describe("3. Chat inference parameters & reasoning effort (modules/chat/inference_params.js)", () => {
  it("normalizes reasoning effort levels and rejects unknown values", () => {
    assert.equal(inferenceMod.normalizeReasoningEffort("high"), "high");
    assert.equal(inferenceMod.normalizeReasoningEffort("LOW"), "low");
    assert.equal(inferenceMod.normalizeReasoningEffort("invalid-level"), "auto");
    assert.equal(inferenceMod.normalizeReasoningEffort(null), "auto");
  });

  it("parses stop sequences and validates structured output JSON schemas", () => {
    const stops = inferenceMod.parseStopSequences("END\n###\nEND");
    assert.ok(Array.isArray(stops));
    assert.ok(stops.includes("END") && stops.includes("###"));

    const cleanName = inferenceMod.sanitizeSchemaName("My Schema! 123");
    assert.match(cleanName, /^[A-Za-z0-9_-]+$/);

    const validSchema = inferenceMod.validateStructuredOutputSchema(
      JSON.stringify({ type: "object", properties: { answer: { type: "string" } } })
    );
    assert.equal(validSchema.valid, true);

    const invalidSchema = inferenceMod.validateStructuredOutputSchema("{not valid json");
    assert.equal(invalidSchema.valid, false);
  });

  it("normalizes advanced sampling parameters and detects active overrides", () => {
    const norm = inferenceMod.normalizeChatInferenceParams({
      temperature: 0.7,
      top_p: 0.9,
      top_k: 40,
      repeat_penalty: 1.15,
      reasoning_effort: "medium",
    });
    assert.equal(norm.temperature, 0.7);
    assert.equal(norm.top_p, 0.9);
    assert.equal(norm.reasoning_effort, "medium");
    assert.equal(inferenceMod.hasActiveInferenceOverrides(norm), true);
  });
});

describe("4. Guided chat import module (modules/chat/import_modal.js)", () => {
  it("rejects unsafe session IDs and sanitizes traversal/control characters", () => {
    assert.equal(importMod.isUnsafeImportSessionId("../etc/passwd"), true);
    assert.equal(importMod.isUnsafeImportSessionId("sess_valid_123"), false);
    const sanitized = importMod.sanitizeImportSessionId("../bad/id");
    assert.equal(importMod.isUnsafeImportSessionId(sanitized), false);
  });

  it("detects and parses HUGUR v1 JSON chat export payloads", () => {
    const payload = {
      format: "hugur_chats_export",
      version: 1,
      sessions: [
        {
          id: "sess_demo_1",
          title: "Modular Import Test",
          messages: [
            { role: "user", content: "Hello HUGUR" },
            { role: "assistant", content: "Hello from ES modules!" },
          ],
        },
      ],
    };
    const parsed = importMod.detectAndParseChatImportData(payload, new Set());
    assert.ok(parsed);
    assert.equal(parsed.formatKey, "hugur_backup");
    assert.equal(parsed.items.length, 1);
    assert.equal(parsed.items[0].title, "Modular Import Test");
  });
});

describe("5. Chat history search cache (modules/chat/history_db.js)", () => {
  it("builds lowercase search digests and strips inline base64 data URIs", () => {
    const digest = historyMod.buildSessionSearchText([
      {
        role: "user",
        text: "Architecture notes: (data:image/png;base64,AAAAABBBBBCCCCC) router.py",
      },
    ]);
    assert.ok(digest.toLowerCase().includes("architecture notes"));
    assert.ok(digest.toLowerCase().includes("router.py"));
    assert.equal(digest.toLowerCase().includes("aaaaabbbbbccccc"), false);
  });
});

describe("6. Chat archiving helpers (modules/chat/archiving.js)", () => {
  it("formats relative archive timestamps deterministically", () => {
    const nowIso = new Date().toISOString();
    const label = archivingMod.formatRelativeArchiveTime(nowIso);
    assert.equal(typeof label, "string");
    assert.ok(label.length > 0);
  });
});

describe("7. TrustStateStore & workspace path normalization (modules/security/trust_drawer.js)", () => {
  it("normalizes workspace relative paths across POSIX and Windows separators", () => {
    assert.equal(typeof trustMod.TrustStateStore, "object");
    assert.equal(trustMod.normalizeWorkspaceRelPath("src\\app\\main.py"), "src/app/main.py");
    assert.equal(trustMod.normalizeWorkspaceRelPath("./desktop/ui/index.html"), "desktop/ui/index.html");
  });
});

describe("8. Diagnostics & developer log filtering (modules/diagnostics/health_logs.js)", () => {
  it("builds redacted plain-text diagnostics summaries and filters log entries", () => {
    const summary = diagMod.buildDiagnosticsPlainTextSummary({
      app_version: "1.5.2",
      os: "Linux",
      ollama: { running: true, models_count: 2 },
    });
    assert.equal(typeof summary, "string");
    assert.ok(summary.length > 0);
    assert.equal(typeof diagMod.formatSidecarSummary({}), "string");
  });
});

describe("9. Per-model load settings helpers (modules/models/load_settings_drawer.js)", () => {
  it("distinguishes local GGUF/llama.cpp models from cloud provider models", () => {
    assert.equal(
      loadSettingsMod._isLocalGgufModelEntry({ name: "qwen2.5-7b.gguf", runtime: "llama.cpp" }),
      true
    );
    assert.equal(
      loadSettingsMod._isLocalGgufModelEntry({ name: "gpt-4o", provider: "openai", is_cloud: true }),
      false
    );
  });
});

describe("10. Command palette & keyboard target detection (modules/ui/command_palette.js)", () => {
  it("identifies editable vs non-editable keyboard event targets", () => {
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new globalThis.Element("INPUT")), true);
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new globalThis.Element("TEXTAREA")), true);
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new globalThis.Element("DIV", false)), false);
  });
});

describe("11. Inline multi-model compare helpers (modules/chat/compare.js)", () => {
  it("formats compare telemetry strings cleanly", () => {
    const text = compareMod._formatCompareTelemetryText({
      tokens_per_sec: 42.5,
      latency_ms: 850,
      eval_count: 120,
    });
    assert.equal(typeof text, "string");
    assert.ok(text.length > 0);
  });
});

describe("12. Startup hydration, /api/status reuse & scoped a11y (modules/client/bridge.js, settings/preflight_runtime.js)", () => {
  it("waitForBridgeReady parses and caches /api/status JSON payload and checkServerHealth reuses it without a second fetch", async () => {
    const preflightMod = await import("../desktop/ui/modules/settings/preflight_runtime.js");
    const origFetch = globalThis.fetch;
    let statusCalls = 0;
    const statusPayload = {
      status: "ready",
      bridge_ok: true,
      ollama_online: true,
      engine_status: "ready",
      version: "2.3.4",
    };
    globalThis.fetch = async (url) => {
      if (String(url).includes("/api/status")) {
        statusCalls += 1;
        return {
          ok: true,
          status: 200,
          json: async () => statusPayload,
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    };
    try {
      const readiness = await bridgeMod.waitForBridgeReady(1, 1);
      assert.deepEqual(readiness, statusPayload);
      assert.deepEqual(bridgeMod.getInitialBridgeStatusPayload(), statusPayload);
      assert.equal(statusCalls, 1);

      const ok = await preflightMod.checkServerHealth({ statusPayload: readiness });
      assert.equal(ok, true);
      assert.equal(statusCalls, 1, "checkServerHealth({ statusPayload }) must not issue a second GET /api/status");

      // Manual reconnect and polling callers without statusPayload must still fetch /api/status
      const manualOk = await preflightMod.checkServerHealth({ manual: true, statusPayload: readiness });
      assert.equal(manualOk, true);
      assert.equal(statusCalls, 2, "manual checkServerHealth must always fetch fresh /api/status");

      const pollOk = await preflightMod.checkServerHealth();
      assert.equal(pollOk, true);
      assert.equal(statusCalls, 3, "polling checkServerHealth() without statusPayload must fetch /api/status");
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("waitForBridgeReady returns false when /api/status is unreachable", async () => {
    const origFetch = globalThis.fetch;
    globalThis.fetch = async () => {
      throw new Error("ECONNREFUSED");
    };
    try {
      const readiness = await bridgeMod.waitForBridgeReady(1, 1);
      assert.equal(readiness, false);
      assert.equal(bridgeMod.getInitialBridgeStatusPayload(), null);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("main.js onDomReady starts ensureChatHistoryReady before initBridgeConfig and scopes initial a11y scan", async () => {
    const mainSrc = fs.readFileSync(new URL("../desktop/ui/modules/main.js", import.meta.url), "utf8");
    const domReadyIdx = mainSrc.indexOf("onDomReady(");
    assert.ok(domReadyIdx > 0);
    const startupBody = mainSrc.slice(domReadyIdx);

    const a11yInitIdx = startupBody.indexOf("initAccessibilityEnhancer({ deferHidden: true })");
    const chatHydrateIdx = startupBody.indexOf("ensureChatHistoryReady(");
    const bridgeCfgIdx = startupBody.indexOf("initBridgeConfig()");
    const bridgeReadyIdx = startupBody.indexOf("waitForBridgeReady(");
    const reuseHealthIdx = startupBody.indexOf("checkServerHealth({ statusPayload: bridgeStatus })");

    assert.ok(a11yInitIdx >= 0, "startup must scope initAccessibilityEnhancer with deferHidden: true");
    assert.equal(startupBody.includes("enhanceControlAccessibility(document)"), false, "startup must not run full-document enhanceControlAccessibility(document)");
    assert.ok(chatHydrateIdx >= 0 && chatHydrateIdx < bridgeCfgIdx, "ensureChatHistoryReady must start before initBridgeConfig");
    assert.ok(bridgeCfgIdx < bridgeReadyIdx, "initBridgeConfig must precede waitForBridgeReady");
    assert.ok(reuseHealthIdx > bridgeReadyIdx, "startup must pass bridgeStatus into checkServerHealth");
  });

  it("lower-layer modules (compat, state, client) import cleanly in bare Node.js without browser shims", async () => {
    const { execFileSync } = await import("node:child_process");
    const repoRoot = new URL("..", import.meta.url);
    const script = `
      for (const spec of [
        "./desktop/ui/modules/compat/globals.js",
        "./desktop/ui/modules/state/store.js",
        "./desktop/ui/modules/state/workspace_context_store.js",
        "./desktop/ui/modules/client/bridge.js",
        "./desktop/ui/modules/client/lifecycle.js",
      ]) {
        const mod = await import(spec);
        if (!mod || Object.keys(mod).length === 0) {
          throw new Error("Expected exports from " + spec);
        }
      }
      if (typeof window !== "undefined" || typeof document !== "undefined") {
        throw new Error("Bare Node.js test must not rely on browser globals");
      }
    `;
    execFileSync(process.execPath, ["--input-type=module", "-e", script], {
      cwd: repoRoot,
      stdio: "pipe",
    });
  });

  it("hook registries enforce fail-fast assertions when unregistered and main.js wires 100% of declared hooks", async () => {
    const { execFileSync } = await import("node:child_process");
    const repoRoot = new URL("..", import.meta.url);
    const script = `
      const bridge = await import("./desktop/ui/modules/client/bridge.js");
      const lifecycle = await import("./desktop/ui/modules/client/lifecycle.js");

      // Negative control: calling assert* before registration must throw
      let bridgeThrew = false;
      try {
        bridge.assertBridgeHooksRegistered();
      } catch (err) {
        bridgeThrew = /Missing required bridge hooks/.test(String(err));
      }
      if (!bridgeThrew) {
        throw new Error("Expected assertBridgeHooksRegistered() to throw before hooks are registered");
      }

      let lifecycleThrew = false;
      try {
        lifecycle.assertLifecycleHooksRegistered();
      } catch (err) {
        lifecycleThrew = /Missing required lifecycle hooks/.test(String(err));
      }
      if (!lifecycleThrew) {
        throw new Error("Expected assertLifecycleHooksRegistered() to throw before hooks are registered");
      }

      // Positive control: registering all missing hooks makes assertions pass
      const bridgeStubs = Object.fromEntries(bridge.getMissingBridgeHooks().map((k) => [k, () => {}]));
      bridge.registerBridgeHooks(bridgeStubs);
      bridge.assertBridgeHooksRegistered();

      const lifecycleStubs = Object.fromEntries(lifecycle.getMissingLifecycleHooks().map((k) => [k, () => {}]));
      lifecycle.registerLifecycleHooks(lifecycleStubs);
      lifecycle.assertLifecycleHooksRegistered();
    `;
    execFileSync(process.execPath, ["--input-type=module", "-e", script], {
      cwd: repoRoot,
      stdio: "pipe",
    });

    const mainSrc = readFileSync(new URL("../desktop/ui/modules/main.js", import.meta.url), "utf8");
    const domReadyIdx = mainSrc.indexOf("onDomReady(");
    assert.ok(domReadyIdx > 0, "main.js must invoke onDomReady");

    const registries = [
      ["desktop/ui/modules/client/bridge.js", "_bridgeHooks", "registerBridgeHooks", "assertBridgeHooksRegistered"],
      ["desktop/ui/modules/client/lifecycle.js", "_lifecycleHooks", "registerLifecycleHooks", "assertLifecycleHooksRegistered"],
      ["desktop/ui/modules/diagnostics/health_logs.js", "_healthLogsHooks", "registerHealthLogsHooks", "assertHealthLogsHooksRegistered"],
      ["desktop/ui/modules/diagnostics/telemetry_bar.js", "_telemetryBarHooks", "registerTelemetryBarHooks", "assertTelemetryBarHooksRegistered"],
      ["desktop/ui/modules/ui/command_palette.js", "_paletteHooks", "registerCommandPaletteHooks", "assertCommandPaletteHooksRegistered"],
    ];

    for (const [relPath, objName, regFn, assertFn] of registries) {
      const modSrc = readFileSync(new URL(`../${relPath}`, import.meta.url), "utf8");
      const declMatch = modSrc.match(new RegExp(`const\\s+${objName}\\s*=\\s*\\{([\\s\\S]*?)\\n\\};`));
      assert.ok(declMatch, `${relPath} must declare ${objName}`);
      const declaredKeys = [...declMatch[1].matchAll(/^\s*([A-Za-z0-9_]+)\s*:/gm)].map((m) => m[1]);
      assert.ok(declaredKeys.length > 0, `${relPath} must declare at least one hook in ${objName}`);

      const wireMatch = mainSrc.match(new RegExp(`${regFn}\\(\\{([\\s\\S]*?)\\n\\}\\);`));
      assert.ok(wireMatch, `main.js must call ${regFn}({...})`);
      const wiredKeys = new Set([...wireMatch[1].matchAll(/^\s*([A-Za-z0-9_]+)\s*:/gm)].map((m) => m[1]));
      const missing = declaredKeys.filter((k) => !wiredKeys.has(k));
      assert.deepEqual(missing, [], `main.js ${regFn} is missing declared hooks from ${relPath}`);

      const assertIdx = mainSrc.indexOf(`${assertFn}()`);
      assert.ok(assertIdx > 0 && assertIdx < domReadyIdx, `main.js must call ${assertFn}() before onDomReady()`);
    }
  });
});

describe("13. Lazy feature contracts, deferred stylesheets, & HugurMarkdownCore parity", () => {
  const uiDir = fileURLToPath(new URL("../desktop/ui", import.meta.url));
  const modulesDir = path.join(uiDir, "modules");

  it("every callIfLoaded / invokeLazyFeature invocation targets a registered feature and exported function", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const registry = loaderMod.FEATURE_REGISTRY;
    const jsFiles = [];
    const walk = (dir) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(full);
        else if (entry.name.endsWith(".js")) jsFiles.push(full);
      }
    };
    walk(modulesDir);

    const moduleSrcCache = new Map();
    const errors = [];
    const callRe = /\b(callIfLoaded|invokeLazyFeature)\(\s*"([^"]+)"\s*,\s*"([^"]+)"/g;
    for (const filePath of jsFiles) {
      const src = fs.readFileSync(filePath, "utf8");
      for (const match of src.matchAll(callRe)) {
        const [, helper, featureKey, fnName] = match;
        const entry = registry[featureKey];
        if (!entry) {
          errors.push(`${path.relative(modulesDir, filePath)}: ${helper}("${featureKey}", "${fnName}") uses unknown feature key`);
          continue;
        }
        if (!moduleSrcCache.has(entry.module)) {
          moduleSrcCache.set(entry.module, fs.readFileSync(path.join(modulesDir, entry.module), "utf8"));
        }
        const modSrc = moduleSrcCache.get(entry.module);
        const exportRe = new RegExp(
          `export\\s+(?:async\\s+)?(?:function|const|let|var)\\s+${fnName}\\b|export\\s*\\{[^}]*\\b${fnName}\\b`
        );
        if (!exportRe.test(modSrc)) {
          errors.push(`${path.relative(modulesDir, filePath)}: ${helper}("${featureKey}", "${fnName}") is not exported by ${entry.module}`);
        }
      }
    }
    assert.deepEqual(errors, [], `Lazy feature contract violations:\n${errors.join("\n")}`);
  });

  it("desktop/ui/markdown_core.js exposes every HugurMarkdownCore method delegated by chat/renderer.js", () => {
    const rendererSrc = fs.readFileSync(path.join(modulesDir, "chat/renderer.js"), "utf8");
    const mdCoreSrc = fs.readFileSync(path.join(uiDir, "markdown_core.js"), "utf8");
    const sandbox = { window: {}, globalThis: {} };
    sandbox.globalThis = sandbox;
    vm.runInNewContext(mdCoreSrc, sandbox);
    const api = sandbox.window.HugurMarkdownCore || {};

    const called = new Set();
    for (const match of rendererSrc.matchAll(/(?:HugurMarkdownCore|core)\.([A-Za-z0-9_]+)\s*\(/g)) {
      called.add(match[1]);
    }
    assert.ok(called.size >= 10, "Expected renderer.js to delegate markdown helpers to HugurMarkdownCore");
    const missing = [...called].filter((name) => typeof api[name] !== "function");
    assert.deepEqual(missing, [], `Missing HugurMarkdownCore methods: ${missing.join(", ")}`);
  });

  it("every media=\"not all\" deferred stylesheet in index.html is registered in feature_loader.js", () => {
    const indexHtml = fs.readFileSync(path.join(uiDir, "index.html"), "utf8");
    const loaderSrc = fs.readFileSync(path.join(modulesDir, "core/feature_loader.js"), "utf8");
    const deferredLinks = [...indexHtml.matchAll(/<link[^>]+media="not all"[^>]*>/g)];
    assert.ok(deferredLinks.length >= 14, "Expected deferred non-initial stylesheets in index.html");

    const missing = [];
    for (const [tag] of deferredLinks) {
      const hrefMatch = tag.match(/href="([^"]+)"/);
      assert.ok(hrefMatch, `Deferred link missing href: ${tag}`);
      const baseHref = hrefMatch[1].split("?")[0];
      if (!loaderSrc.includes(baseHref)) {
        missing.push(baseHref);
      }
    }
    assert.deepEqual(missing, [], `Deferred stylesheets missing from feature_loader.js: ${missing.join(", ")}`);
  });

  it("ensureStylesheet promotes existing media=\"not all\" link elements to media=\"all\"", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const fakeLink = {
      media: "not all",
      sheet: {},
      getAttribute(attr) {
        if (attr === "href") return "styles/views/test_lazy_promote.css?v=1";
        if (attr === "media") return this.media;
        return null;
      },
      setAttribute(attr, val) {
        if (attr === "media") this.media = val;
      },
    };
    const origDocument = globalThis.document;
    globalThis.document = {
      head: {},
      createElement: () => ({}),
      querySelectorAll: (sel) => (sel === 'link[rel="stylesheet"]' ? [fakeLink] : []),
    };
    try {
      await loaderMod.ensureStylesheet("styles/views/test_lazy_promote.css?v=1");
      assert.equal(fakeLink.media, "all", "ensureStylesheet must promote media='not all' to media='all'");
    } finally {
      if (origDocument === undefined) delete globalThis.document;
      else globalThis.document = origDocument;
    }
  });

  it("confirmLeaveTemporaryChatIfNeeded fails closed with retry and Force Leave recovery action when trust_drawer fails to load", () => {
    const dagSrc = fs.readFileSync(path.join(modulesDir, "chat/dag_branches.js"), "utf8");
    const startIdx = dagSrc.indexOf("export async function confirmLeaveTemporaryChatIfNeeded()");
    assert.ok(startIdx >= 0, "confirmLeaveTemporaryChatIfNeeded must exist");
    const endIdx = dagSrc.indexOf("export function createNewTemporaryChatSession", startIdx);
    const fnBody = dagSrc.slice(startIdx, endIdx);
    assert.match(fnBody, /return false;\s*\}/, "confirmLeaveTemporaryChatIfNeeded must fail closed (return false) on confirmation failure");
    assert.doesNotMatch(fnBody, /window\.confirm\s*\(/, "confirmLeaveTemporaryChatIfNeeded must not use native window.confirm()");
    assert.match(fnBody, /for\s*\(let attempt = 0;\s*attempt < 2/, "confirmLeaveTemporaryChatIfNeeded must retry loading trust_drawer before failing closed");
    assert.match(fnBody, /actionLabel:\s*"Force Leave"/, "confirmLeaveTemporaryChatIfNeeded must offer a Force Leave recovery action in the error toast");
  });

  it("deleteSelectedChatSessions retries dialog load and offers a Retry toast action on failure", () => {
    const bulkSrc = fs.readFileSync(path.join(modulesDir, "chat/bulk_select.js"), "utf8");
    const startIdx = bulkSrc.indexOf("export async function deleteSelectedChatSessions()");
    assert.ok(startIdx >= 0, "deleteSelectedChatSessions must exist");
    const endIdx = bulkSrc.indexOf("if (!confirmed) return;", startIdx);
    const fnBody = bulkSrc.slice(startIdx, endIdx);
    assert.match(fnBody, /for\s*\(let attempt = 0;\s*attempt < 2/, "deleteSelectedChatSessions must auto-retry loading trust_drawer once");
    assert.match(fnBody, /actionLabel:\s*"Retry"/, "deleteSelectedChatSessions must offer a Retry toast action when dialog is unavailable");
  });

  it("renderer.js markdown wrappers guard missing HugurMarkdownCore without throwing", () => {
    const rendererSrc = fs.readFileSync(path.join(modulesDir, "chat/renderer.js"), "utf8");
    const startIdx = rendererSrc.indexOf("// Markdown Formatting & Copy Utilities");
    const endIdx = rendererSrc.indexOf("// Clipboard & Regenerate Utilities", startIdx);
    assert.ok(startIdx >= 0 && endIdx > startIdx);
    const block = rendererSrc.slice(startIdx, endIdx).replace(/\bexport\s+/g, "");
    const sandbox = {
      window: {},
      globalThis: {},
      console: { warn: () => {} },
    };
    sandbox.globalThis = sandbox;
    vm.runInNewContext(
      `${block}\nglobalThis.__exports = { escapeHtml, formatMarkdown, _isMdTableRow, _splitTableCells, _buildCodeBlockHtml };`,
      sandbox
    );
    const api = sandbox.__exports;
    assert.equal(api.escapeHtml("<script>&\"'"), "&lt;script&gt;&amp;&quot;&#039;");
    assert.equal(api.escapeHtml(null), "");
    assert.equal(api.escapeHtml(undefined), "");
    assert.equal(api.escapeHtml(""), "");
    // Verify fallback matches HugurMarkdownCore.escapeHtml byte-for-byte
    const mdCoreSrc = fs.readFileSync(path.join(uiDir, "markdown_core.js"), "utf8");
    const mdSandbox = { window: {}, globalThis: {} };
    mdSandbox.window = mdSandbox;
    mdSandbox.globalThis = mdSandbox;
    vm.runInNewContext(mdCoreSrc, mdSandbox);
    for (const sample of [null, undefined, "", "<script>&\"'test", "plain text"]) {
      assert.equal(
        api.escapeHtml(sample),
        mdSandbox.HugurMarkdownCore.escapeHtml(sample),
        `Fallback escapeHtml must match HugurMarkdownCore.escapeHtml for ${JSON.stringify(sample)}`
      );
    }
    assert.equal(api.formatMarkdown("<b>hi</b>"), "&lt;b&gt;hi&lt;/b&gt;");
    assert.equal(api._isMdTableRow("| a | b |"), false);
    assert.deepEqual(Array.from(api._splitTableCells("| a | b |")), []);
    assert.equal(api._buildCodeBlockHtml("js", "<x>"), "<pre><code>&lt;x&gt;</code></pre>");
  });

  it("feature_loader rejects path traversal, external URLs, and unregistered module paths", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    await assert.rejects(() => loaderMod.ensureModule("../evil.js"), /Invalid module path/);
    await assert.rejects(() => loaderMod.ensureModule("https://evil.example/a.js"), /Invalid module path/);
    await assert.rejects(() => loaderMod.ensureModule("chat/not_registered.js"), /Unregistered lazy module path/);
    await assert.rejects(() => loaderMod.ensureStylesheet("../secrets.css"), /Invalid stylesheet path/);
    await assert.rejects(() => loaderMod.ensureStylesheet("https://evil.example/a.css"), /Invalid stylesheet path/);
    await assert.rejects(() => loaderMod.ensureClassicScript("../evil.js"), /Invalid script path/);
    await assert.rejects(() => loaderMod.ensureClassicScript("javascript:alert(1)"), /Invalid script path/);
    assert.equal(loaderMod.getLoadedFeatureModule("constructor"), null);
    assert.equal(loaderMod.getLoadedFeatureModule("toString"), null);
  });

  it("desktop/ui/index.html loads csp_sanitizer.js before openui_host.js and mcp_app_host.js", () => {
    const html = fs.readFileSync(path.join(uiDir, "index.html"), "utf8");
    const sanitizerIdx = html.indexOf('src="csp_sanitizer.js');
    const openuiIdx = html.indexOf('src="openui_host.js');
    const mcpIdx = html.indexOf('src="mcp_app_host.js');
    assert.ok(sanitizerIdx >= 0 && openuiIdx >= 0 && mcpIdx >= 0, "Expected csp_sanitizer.js, openui_host.js, and mcp_app_host.js script tags");
    assert.ok(sanitizerIdx < openuiIdx, "csp_sanitizer.js must load before openui_host.js");
    assert.ok(sanitizerIdx < mcpIdx, "csp_sanitizer.js must load before mcp_app_host.js");
  });

  it("invokeLazyFeature honors non-stub globalThis test overrides uniformly", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const orig = globalThis.__testOverrideFn;
    let calledWith = null;
    globalThis.__testOverrideFn = async (payload) => {
      calledWith = payload;
      return "override-ok";
    };
    try {
      const res = await loaderMod.invokeLazyFeature("trust_drawer", "__testOverrideFn", { a: 1 });
      assert.equal(res, "override-ok");
      assert.deepEqual(calledWith, { a: 1 });
    } finally {
      if (orig === undefined) delete globalThis.__testOverrideFn;
      else globalThis.__testOverrideFn = orig;
    }
  });

  it("ensureStylesheet logs load errors, clears in-flight state, and allows retry on subsequent calls", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const listenersByAttempt = [];
    let attemptCount = 0;
    const appendedLinks = [];
    const warnings = [];
    const origDocument = globalThis.document;
    const origWarn = console.warn;
    console.warn = (...args) => warnings.push(args.join(" "));
    globalThis.document = {
      head: {
        appendChild(link) {
          appendedLinks.push(link);
          const idx = attemptCount++;
          const handlers = listenersByAttempt[idx];
          if (idx === 0 && handlers && handlers.error) {
            queueMicrotask(() => handlers.error());
          } else if (handlers && handlers.load) {
            queueMicrotask(() => handlers.load());
          }
        },
      },
      createElement() {
        const handlers = {};
        listenersByAttempt.push(handlers);
        return {
          dataset: {},
          addEventListener(type, fn) {
            handlers[type] = fn;
          },
        };
      },
      querySelectorAll: () => [],
    };
    try {
      await loaderMod.ensureStylesheet("styles/views/test_retry_error.css?v=1");
      assert.equal(appendedLinks.length, 1, "First attempt should append link element");
      assert.ok(
        warnings.some((w) => w.includes("Failed to load stylesheet")),
        "Stylesheet error should log a console.warn diagnostic"
      );
      // Because the first attempt errored, it must not be cached as loaded and a retry must append again.
      await loaderMod.ensureStylesheet("styles/views/test_retry_error.css?v=1");
      assert.equal(appendedLinks.length, 2, "Second attempt should retry after a prior load error");
      // Third attempt after a successful load must be deduplicated (cached).
      await loaderMod.ensureStylesheet("styles/views/test_retry_error.css?v=1");
      assert.equal(appendedLinks.length, 2, "Loaded stylesheet must be cached after succeeding");
    } finally {
      console.warn = origWarn;
      if (origDocument === undefined) delete globalThis.document;
      else globalThis.document = origDocument;
    }
  });

  it("ensureFeature resolves only after ES module evaluation and feature initialization complete", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const mod = await loaderMod.ensureFeature("python_runner");
    assert.ok(mod && typeof mod === "object", "ensureFeature must resolve to the evaluated module namespace");
    assert.equal(
      loaderMod.getLoadedFeatureModule("python_runner"),
      mod,
      "getLoadedFeatureModule must synchronously return the initialized module immediately after ensureFeature resolves"
    );
    assert.equal(loaderMod.isFeatureLoaded("python_runner"), true);
  });

  it("registerLazyAsyncStub enforces strict allow-list and freezes registered stubs", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    assert.throws(() => loaderMod.registerLazyAsyncStub("__proto__", "trust_drawer"), /Unregistered lazy async stub/);
    assert.throws(() => loaderMod.registerLazyAsyncStub("constructor", "trust_drawer"), /Unregistered lazy async stub/);
    assert.throws(() => loaderMod.registerLazyAsyncStub("prototype", "trust_drawer"), /Unregistered lazy async stub/);
    assert.throws(() => loaderMod.registerLazyAsyncStub("evilInjectedFn", "trust_drawer"), /Unregistered lazy async stub/);
    assert.throws(() => loaderMod.registerLazyAsyncStub("showPaiModal", "compare"), /Unregistered lazy async stub/);

    const orig = Object.getOwnPropertyDescriptor(globalThis, "showPaiModal");
    delete globalThis.showPaiModal;
    try {
      loaderMod.registerLazyAsyncStub("showPaiModal", "trust_drawer");
      assert.equal(typeof globalThis.showPaiModal, "function");
      assert.equal(Object.isFrozen(globalThis.showPaiModal), true, "Registered lazy async stub must be frozen");
      assert.equal(globalThis.showPaiModal.__hugurLazyStub, "trust_drawer");
      const stubDesc = Object.getOwnPropertyDescriptor(globalThis, "showPaiModal");
      assert.equal(stubDesc?.enumerable, false, "Registered lazy async stub must be non-enumerable on globalThis");
      const nsDesc = Object.getOwnPropertyDescriptor(globalThis, "__HUGUR_LAZY_STUBS__");
      assert.equal(nsDesc?.enumerable, false, "__HUGUR_LAZY_STUBS__ namespace must be non-enumerable on globalThis");
      assert.equal(globalThis.__HUGUR_LAZY_STUBS__?.showPaiModal, globalThis.showPaiModal);
    } finally {
      if (orig) Object.defineProperty(globalThis, "showPaiModal", orig);
      else delete globalThis.showPaiModal;
    }
  });

  it("PREVIEW_HOSTS pins valid SHA-384 SRI hashes and ensureClassicScript enforces allow-list and SRI", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    for (const [hostKey, spec] of Object.entries(loaderMod.PREVIEW_HOSTS)) {
      const relPath = spec.script.split("?")[0];
      const fileBytes = fs.readFileSync(path.join(uiDir, relPath));
      const expectedSri = `sha384-${crypto.createHash("sha384").update(fileBytes).digest("base64")}`;
      assert.equal(
        spec.integrity,
        expectedSri,
        `PREVIEW_HOSTS.${hostKey}.integrity must match SHA-384 digest of desktop/ui/${relPath}`
      );
    }

    await assert.rejects(
      () => loaderMod.ensureClassicScript("unregistered_host.js"),
      /Unregistered classic script path/
    );
    await assert.rejects(
      () => loaderMod.ensureClassicScript("openui_host.js?v=20261210", { integrity: "sha384-wrong" }),
      /Classic script integrity mismatch/
    );

    const appendedScripts = [];
    const origDocument = globalThis.document;
    globalThis.document = {
      head: {},
      body: {
        appendChild(script) {
          appendedScripts.push(script);
          if (script._onLoad) queueMicrotask(() => script._onLoad());
        },
      },
      createElement() {
        return {
          dataset: {},
          remove() {},
          addEventListener(type, fn) {
            if (type === "load") this._onLoad = fn;
          },
        };
      },
      querySelectorAll: () => [],
    };
    try {
      await loaderMod.ensureClassicScript(loaderMod.PREVIEW_HOSTS.mcp_app.script);
      assert.equal(appendedScripts.length, 1);
      assert.equal(
        appendedScripts[0].integrity,
        loaderMod.PREVIEW_HOSTS.mcp_app.integrity,
        "ensureClassicScript must set script.integrity to the pinned SHA-384 SRI hash"
      );
    } finally {
      if (origDocument === undefined) delete globalThis.document;
      else globalThis.document = origDocument;
    }
  });

  it("ensureStylesheet forces media='all' on existing link error and allows retry", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const warnings = [];
    const origWarn = console.warn;
    const origDocument = globalThis.document;
    console.warn = (...args) => warnings.push(args.join(" "));
    let linkHandlers = {};
    let attachCount = 0;
    let shouldSucceed = false;
    const existingLink = {
      media: "not all",
      sheet: null,
      getAttribute(attr) {
        if (attr === "href") return "styles/views/test_existing_error_fallback.css?v=1";
        if (attr === "media") return this.media;
        return null;
      },
      setAttribute(attr, val) {
        if (attr === "media") this.media = val;
      },
      addEventListener(type, fn) {
        linkHandlers[type] = fn;
        if (!shouldSucceed && type === "error") {
          attachCount += 1;
          queueMicrotask(() => fn());
        } else if (shouldSucceed && type === "load") {
          attachCount += 1;
          queueMicrotask(() => {
            this.sheet = {};
            fn();
          });
        }
      },
    };
    globalThis.document = {
      head: {},
      createElement: () => ({}),
      querySelectorAll: (sel) => (sel === 'link[rel="stylesheet"]' ? [existingLink] : []),
    };
    try {
      await loaderMod.ensureStylesheet("styles/views/test_existing_error_fallback.css?v=1");
      assert.equal(existingLink.media, "all", "Existing deferred link must remain media='all' after load error");
      assert.equal(attachCount, 1, "Initial load attempt must attach listener once");
      assert.ok(warnings.some((w) => w.includes("Failed to load stylesheet")));

      shouldSucceed = true;
      await loaderMod.ensureStylesheet("styles/views/test_existing_error_fallback.css?v=1");
      assert.equal(
        attachCount,
        2,
        "Subsequent ensureStylesheet call must retry after a previous error (done(false) must not cache)"
      );
    } finally {
      console.warn = origWarn;
      if (origDocument === undefined) delete globalThis.document;
      else globalThis.document = origDocument;
    }
  });

  it("no UI module calls globalThis.showPaiConfirm/Prompt/Modal without awaiting", () => {
    const walkJs = (dir) => {
      const out = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) out.push(...walkJs(full));
        else if (entry.isFile() && entry.name.endsWith(".js")) out.push(full);
      }
      return out;
    };
    for (const filePath of walkJs(modulesDir)) {
      if (filePath.endsWith(path.join("core", "feature_loader.js"))) continue;
      const src = fs.readFileSync(filePath, "utf8");
      const lines = src.split(/\r?\n/);
      for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (/globalThis\.showPai(?:Confirm|Prompt|Modal)\s*\(/.test(line)) {
          assert.match(
            line,
            /\bawait\s+globalThis\.showPai(?:Confirm|Prompt|Modal)\s*\(/,
            `${path.relative(uiDir, filePath)}:${i + 1} must await globalThis.showPai* fallback calls`
          );
        }
      }
    }
  });

  it("registerLegacyScriptGlobals in main.js only references CORE_UI_MODULES or lazy loader wrappers", () => {
    const mainSrc = fs.readFileSync(path.join(modulesDir, "main.js"), "utf8");
    const startIdx = mainSrc.indexOf("registerLegacyScriptGlobals({");
    assert.ok(startIdx >= 0, "registerLegacyScriptGlobals call must exist in main.js");
    const endIdx = mainSrc.indexOf("});", startIdx);
    const block = mainSrc.slice(startIdx, endIdx);
    assert.match(block, /DisclosureOverlayController:\s*uiDrawersMod\.DisclosureOverlayController/);
    assert.match(block, /RightDrawerCoordinator:\s*uiDrawersMod\.RightDrawerCoordinator/);
    assert.match(block, /setDocumentsDrawerOpen:\s*\(\.\.\.args\)\s*=>\s*featureLoaderMod\.invokeLazyFeature\("documents_drawer"/);
    assert.match(block, /showPaiConfirm:\s*\(\.\.\.args\)\s*=>\s*featureLoaderMod\.invokeLazyFeature\("trust_drawer"/);
  });

  it("registerLazyAsyncStub rejects Object.prototype keys in all environments", async () => {
    const modUrl = pathToFileURL(path.join(modulesDir, "core/feature_loader.js")).href;
    const loader = await import(modUrl);
    for (const protoKey of ["__proto__", "constructor", "prototype", "toString", "valueOf", "hasOwnProperty"]) {
      assert.throws(
        () => loader.registerLazyAsyncStub(protoKey, "trust_drawer"),
        /Unregistered lazy async stub/,
        `registerLazyAsyncStub must reject Object.prototype key "${protoKey}"`
      );
    }
  });

  it("applyDagTreeToUi enforces a per-session Map circuit breaker on compare lazy-load failures", () => {
    const dagSrc = fs.readFileSync(path.join(modulesDir, "chat/dag_branches.js"), "utf8");
    assert.match(dagSrc, /const _compareHydrationStateBySession = new Map\(\);/);
    assert.match(dagSrc, /MAX_COMPARE_HYDRATION_FAILURES\s*=\s*3/);
    assert.match(dagSrc, /!_cmpState\.inFlight\s*&&\s*_cmpState\.failures\s*<\s*MAX_COMPARE_HYDRATION_FAILURES/);
  });

  it("registerLazyAsyncStub refuses to register globals in production Tauri even if navigator.webdriver is spoofed", async () => {
    const loaderMod = await import("../desktop/ui/modules/core/feature_loader.js");
    const origFn = Object.getOwnPropertyDescriptor(globalThis, "showPaiPrompt");
    const origWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
    const origNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    const origFlag = Object.getOwnPropertyDescriptor(globalThis, "__HUGUR_ENABLE_TEST_GLOBALS__");
    const origNodeEnv = process.env.NODE_ENV;
    const origNodeTestCtx = process.env.NODE_TEST_CONTEXT;
    delete globalThis.showPaiPrompt;
    delete globalThis.__HUGUR_ENABLE_TEST_GLOBALS__;
    delete process.env.NODE_ENV;
    delete process.env.NODE_TEST_CONTEXT;
    Object.defineProperty(globalThis, "window", {
      value: { __TAURI__: {} },
      configurable: true,
      writable: true,
    });
    Object.defineProperty(globalThis, "navigator", {
      value: { webdriver: true },
      configurable: true,
      writable: true,
    });
    try {
      loaderMod.registerLazyAsyncStub("showPaiPrompt", "trust_drawer");
      assert.equal(
        Object.prototype.hasOwnProperty.call(globalThis, "showPaiPrompt"),
        false,
        "registerLazyAsyncStub must not mutate globalThis in production Tauri even when navigator.webdriver is spoofed"
      );
    } finally {
      if (origNodeEnv === undefined) delete process.env.NODE_ENV;
      else process.env.NODE_ENV = origNodeEnv;
      if (origNodeTestCtx === undefined) delete process.env.NODE_TEST_CONTEXT;
      else process.env.NODE_TEST_CONTEXT = origNodeTestCtx;
      if (origFlag) Object.defineProperty(globalThis, "__HUGUR_ENABLE_TEST_GLOBALS__", origFlag);
      else delete globalThis.__HUGUR_ENABLE_TEST_GLOBALS__;
      if (origWindow) Object.defineProperty(globalThis, "window", origWindow);
      else delete globalThis.window;
      if (origNav) Object.defineProperty(globalThis, "navigator", origNav);
      else delete globalThis.navigator;
      if (origFn) Object.defineProperty(globalThis, "showPaiPrompt", origFn);
      else delete globalThis.showPaiPrompt;
    }
  });

  it("main.js registers bridge hooks from eager chat/bulk_select before onDomReady and tracks fine-grained catalog hydration keys", () => {
    const mainSrc = fs.readFileSync(path.join(modulesDir, "main.js"), "utf8");
    const regIdx = mainSrc.indexOf("clientBridgeMod.registerBridgeHooks({");
    const assertIdx = mainSrc.indexOf("clientBridgeMod.assertBridgeHooksRegistered()");
    const domReadyIdx = mainSrc.indexOf("onDomReady(async () => {");
    assert.ok(regIdx >= 0 && assertIdx > regIdx && domReadyIdx > assertIdx, "registerBridgeHooks and assertBridgeHooksRegistered must execute synchronously before onDomReady");
    assert.match(mainSrc, /CORE_UI_MODULES[\s\S]*?"chat\/bulk_select\.js"/, "chat/bulk_select.js must remain in CORE_UI_MODULES");
    for (const key of ["memory_pill", "projects", "model_storage_path", "team_roster", "mcp_servers", "trust_state"]) {
      assert.match(
        mainSrc,
        new RegExp(`_hydratedDeferredCatalogs\\.has\\("${key}"\\)`),
        `hydrateDeferredStartupCatalogs must track fine-grained key "${key}"`
      );
    }
  });

  it("main.js asserts all eager hook registries and health_logs beforeInit hook registration", () => {
    const mainSrc = fs.readFileSync(path.join(modulesDir, "main.js"), "utf8");
    assert.match(mainSrc, /clientBridgeMod\.assertBridgeHooksRegistered\(\)/);
    assert.match(mainSrc, /diagnosticsTelemetryBarMod\.assertTelemetryBarHooksRegistered\(\)/);
    assert.match(mainSrc, /uiCommandPaletteMod\.assertCommandPaletteHooksRegistered\(\)/);
    assert.match(mainSrc, /clientLifecycleMod\.assertLifecycleHooksRegistered\(\)/);
    assert.match(
      mainSrc,
      /featureLoaderMod\.registerBeforeFeatureInit\("health_logs"[\s\S]*?healthLogsMod\.registerHealthLogsHooks\([\s\S]*?healthLogsMod\.assertHealthLogsHooksRegistered\(\)/
    );
  });
});

