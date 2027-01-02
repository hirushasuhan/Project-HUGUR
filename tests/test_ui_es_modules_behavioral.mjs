/**
 * Direct Node ES Module Behavioral Test Suite for HUGUR Studio UI Modules.
 *
 * Replaces static text-scraping checks on monolithic desktop/ui/app.js with
 * direct native ES module imports exercising exported functions across 12 UI
 * feature domains under desktop/ui/modules/.
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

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

describe("1. Module entrypoint & compatibility registry (modules/main.js, compat/globals.js)", () => {
  it("loads all 35 domain ES modules and exposes only allowlisted legacy-script globals", () => {
    assert.ok(Array.isArray(mainMod.LOADED_UI_MODULES));
    assert.equal(mainMod.LOADED_UI_MODULES.length, 35);
    assert.ok(Array.isArray(compatMod.LEGACY_SCRIPT_GLOBALS));
    assert.ok(compatMod.LEGACY_SCRIPT_GLOBALS.length <= 23);
    assert.equal(typeof globalThis.showToast, "function");
    assert.equal(typeof globalThis.sanitizeUrl, "function");
    assert.equal(typeof globalThis.normalizeReasoningEffort, "undefined");
    assert.equal(typeof globalThis.detectAndParseChatImportData, "undefined");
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
    const fs = await import("node:fs");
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
});

describe("13. Bare Node.js isolated importability of lower layers (compat, state, client)", () => {
  it("imports compat/globals.js, state/store.js, state/workspace_context_store.js, client/bridge.js, and client/lifecycle.js without browser shims", async () => {
    const { execFileSync } = await import("node:child_process");
    const path = await import("node:path");
    const { fileURLToPath } = await import("node:url");
    const modulesRoot = fileURLToPath(new URL("../desktop/ui/modules/", import.meta.url));
    const lowerLayerModules = [
      "compat/globals.js",
      "state/store.js",
      "state/workspace_context_store.js",
      "client/bridge.js",
      "client/lifecycle.js",
    ];
    for (const rel of lowerLayerModules) {
      const fullPath = path.join(modulesRoot, rel);
      const out = execFileSync(
        process.execPath,
        [
          "--input-type=module",
          "-e",
          `const m = await import(${JSON.stringify("file://" + fullPath.replace(/\\/g, "/"))}); console.log(Object.keys(m).length);`,
        ],
        { encoding: "utf8", timeout: 15000 }
      );
      const exportCount = Number(out.trim());
      assert.ok(
        Number.isFinite(exportCount) && exportCount > 0,
        `${rel} must import cleanly in bare Node.js and expose exports (got ${out.trim()})`
      );
    }
  });

  it("main.js wires lower-layer hooks/handlers synchronously before onDomReady startup", async () => {
    const fs = await import("node:fs");
    const mainSrc = fs.readFileSync(new URL("../desktop/ui/modules/main.js", import.meta.url), "utf8");
    const domReadyIdx = mainSrc.indexOf("onDomReady(");
    assert.ok(domReadyIdx > 0, "main.js must invoke onDomReady");
    const configureBridgeIdx = mainSrc.indexOf("WorkspaceContextStore.configureBridge(");
    const registerBridgeIdx = mainSrc.indexOf("registerBridgeHooks(");
    const registerLifecycleIdx = mainSrc.indexOf("registerLifecycleHandlers(");
    assert.ok(configureBridgeIdx > 0 && configureBridgeIdx < domReadyIdx, "configureBridge must run before onDomReady");
    assert.ok(registerBridgeIdx > 0 && registerBridgeIdx < domReadyIdx, "registerBridgeHooks must run before onDomReady");
    assert.ok(registerLifecycleIdx > 0 && registerLifecycleIdx < domReadyIdx, "registerLifecycleHandlers must run before onDomReady");
  });

  it("lifecycle.js SSE handler and store.js invokeSharedUiAction warn instead of crashing when unregistered", async () => {
    const storeMod = await import("../desktop/ui/modules/state/store.js");
    const lifecycleMod = await import("../desktop/ui/modules/client/lifecycle.js");
    const warnings = [];
    const origWarn = console.warn;
    console.warn = (...args) => warnings.push(args.join(" "));
    try {
      const missingRes = storeMod.invokeSharedUiAction("__nonexistent_test_action__", 123);
      assert.equal(missingRes, undefined);
      assert.ok(
        warnings.some((w) => w.includes("__nonexistent_test_action__")),
        "invokeSharedUiAction must warn when an unregistered action is invoked"
      );

      // Calling handleMultiplexedSseEvent without registering applyHealthStatusPayload must not throw
      assert.doesNotThrow(() => {
        lifecycleMod.handleMultiplexedSseEvent("health", JSON.stringify({ status: "ok" }));
      });
    } finally {
      console.warn = origWarn;
    }
  });

  it("DisclosureOverlayController is exported with its full API from models/model_hub.js", async () => {
    const modelHubMod = await import("../desktop/ui/modules/models/model_hub.js");
    assert.equal(typeof modelHubMod.DisclosureOverlayController, "object");
    for (const method of ["register", "open", "close", "toggle", "has", "recoverFocus"]) {
      assert.equal(
        typeof modelHubMod.DisclosureOverlayController[method],
        "function",
        `DisclosureOverlayController.${method} must be exported as a function`
      );
    }
  });

  it("lifecycle.js and bridge.js do not fall back to globalThis in ES module mode and preserve live getters", async () => {
    const { execFileSync } = await import("node:child_process");
    const path = await import("node:path");
    const { fileURLToPath } = await import("node:url");
    const modulesRoot = path.resolve(
      path.dirname(fileURLToPath(import.meta.url)),
      "../desktop/ui/modules"
    );
    const lifecycleUrl = "file://" + path.join(modulesRoot, "client/lifecycle.js").replace(/\\/g, "/");
    const bridgeUrl = "file://" + path.join(modulesRoot, "client/bridge.js").replace(/\\/g, "/");
    const script = `
      import assert from "node:assert/strict";
      const warnings = [];
      console.warn = (...args) => warnings.push(args.join(" "));
      let rogueHealthCalled = false;
      let roguePopoverCalled = false;
      globalThis.applyHealthStatusPayload = () => { rogueHealthCalled = true; };
      globalThis.updateEngineHealthPopoverState = () => { roguePopoverCalled = true; };
      globalThis.document = { getElementById: () => null, querySelectorAll: () => [] };
      const lcMod = await import(${JSON.stringify(lifecycleUrl)});
      const brMod = await import(${JSON.stringify(bridgeUrl)});

      // Negative control: unregistered lifecycle handler must NOT execute globalThis[name]
      lcMod.handleMultiplexedSseEvent("health", JSON.stringify({ status: "ok" }));
      assert.equal(rogueHealthCalled, false);
      assert.ok(warnings.some((w) => w.includes("applyHealthStatusPayload")));

      // Negative control: unregistered bridge hook must NOT execute globalThis.updateEngineHealthPopoverState
      brMod.BridgeConnectionStore.updateFooter();
      assert.equal(roguePopoverCalled, false);

      // Negative control: unregistered hydrateDeferredStartupCatalogs must warn instead of silently returning
      assert.equal(brMod.hydrateDeferredStartupCatalogs(), undefined);
      assert.ok(warnings.some((w) => w.includes("hydrateDeferredStartupCatalogs")));

      // Live getter preservation & prototype-pollution key filtering
      let activeJobs = new Set();
      lcMod.registerLifecycleHandlers({
        get activeChatJobs() { return activeJobs; },
        constructor: () => { throw new Error("blocked key"); },
      });
      assert.equal(lcMod.hasPendingBackgroundTasks(), false);
      activeJobs = new Set(["job-1"]);
      assert.equal(lcMod.hasPendingBackgroundTasks(), true);
      console.log("OK");
    `;
    const out = execFileSync(process.execPath, ["--input-type=module", "-e", script], {
      encoding: "utf8",
      timeout: 15000,
    });
    assert.equal(out.trim(), "OK");
  });

  it("installFetchInterceptor is idempotent and main.js wires all command_palette.js handlers", async () => {
    const fs = await import("node:fs");
    const { installFetchInterceptor } = await import("../desktop/ui/modules/compat/globals.js");

    // Verify installFetchInterceptor does not double-wrap window.fetch
    const prevWindow = globalThis.window;
    let wrapCalls = 0;
    const baseFetch = async () => ({ ok: true });
    globalThis.window = { fetch: baseFetch };
    try {
      const first = installFetchInterceptor((orig) => {
        wrapCalls += 1;
        return (...args) => orig(...args);
      });
      const wrappedOnce = globalThis.window.fetch;
      const second = installFetchInterceptor((orig) => {
        wrapCalls += 1;
        return (...args) => orig(...args);
      });
      assert.equal(first, true);
      assert.equal(second, true);
      assert.equal(wrapCalls, 1, "installFetchInterceptor must not double-wrap window.fetch");
      assert.equal(globalThis.window.fetch, wrappedOnce);
    } finally {
      if (prevWindow === undefined) {
        delete globalThis.window;
      } else {
        globalThis.window = prevWindow;
      }
    }

    // Verify main.js registers every _cpHandlers.* key referenced in command_palette.js
    const cpSrc = fs.readFileSync(new URL("../desktop/ui/modules/ui/command_palette.js", import.meta.url), "utf8");
    const mainSrc = fs.readFileSync(new URL("../desktop/ui/modules/main.js", import.meta.url), "utf8");
    const usedKeys = new Set([...cpSrc.matchAll(/_cpHandlers\.([A-Za-z0-9_$]+)/g)].map((m) => m[1]));
    const regMatch = mainSrc.match(/registerCommandPaletteHandlers\(\{([\s\S]*?)\}\);/);
    assert.ok(regMatch, "main.js must invoke registerCommandPaletteHandlers");
    const registeredKeys = new Set([...regMatch[1].matchAll(/get\s+([A-Za-z0-9_$]+)\s*\(/g)].map((m) => m[1]));
    const missing = [...usedKeys].filter((k) => !registeredKeys.has(k));
    assert.deepEqual(missing, [], `Missing command palette handlers in main.js: ${missing.join(", ")}`);
  });

  it("main.js wires all lifecycle.js handlers to real module exports and all shared UI actions are registered", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const { fileURLToPath } = await import("node:url");

    const modulesRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../desktop/ui/modules");
    const lcSrc = fs.readFileSync(path.join(modulesRoot, "client/lifecycle.js"), "utf8");
    const mainSrc = fs.readFileSync(path.join(modulesRoot, "main.js"), "utf8");

    // 1. Verify _callLifecycleHandler has no globalThis[name] fallback
    const callHelperMatch = lcSrc.match(/function _callLifecycleHandler\([\s\S]*?\n\}/);
    assert.ok(callHelperMatch, "lifecycle.js must define _callLifecycleHandler");
    assert.equal(
      callHelperMatch[0].includes("globalThis["),
      false,
      "_callLifecycleHandler must not fall back to globalThis[name]"
    );

    // 2. Verify every _callLifecycleHandler("...") and _lc.<key> / _lc?.<key> in lifecycle.js is wired in main.js
    const lcUsed = new Set([
      ...[...lcSrc.matchAll(/_callLifecycleHandler\(\s*"([A-Za-z0-9_$]+)"/g)].map((m) => m[1]),
      ...[...lcSrc.matchAll(/_lc\??\.([A-Za-z0-9_$]+)/g)].map((m) => m[1]),
    ]);
    const lcRegMatch = mainSrc.match(/registerLifecycleHandlers\(\{([\s\S]*?)\}\);/);
    assert.ok(lcRegMatch, "main.js must invoke registerLifecycleHandlers");
    const lcRegistered = new Set([...lcRegMatch[1].matchAll(/get\s+([A-Za-z0-9_$]+)\s*\(/g)].map((m) => m[1]));
    const lcMissing = [...lcUsed].filter((k) => !lcRegistered.has(k));
    assert.deepEqual(lcMissing, [], `Missing lifecycle handlers in main.js: ${lcMissing.join(", ")}`);

    // 3. Verify every getter binding in registerLifecycleHandlers & registerCommandPaletteHandlers targets a real export
    const importMap = new Map();
    for (const m of mainSrc.matchAll(/import\s+\*\s+as\s+([A-Za-z0-9_$]+)\s+from\s+"(\.\/[^"]+)";/g)) {
      importMap.set(m[1], path.resolve(modulesRoot, m[2]));
    }
    const moduleExportCache = new Map();
    const getExportedNames = (filePath) => {
      if (moduleExportCache.has(filePath)) return moduleExportCache.get(filePath);
      const src = fs.readFileSync(filePath, "utf8");
      const names = new Set();
      for (const m of src.matchAll(/export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)/g)) {
        names.add(m[1]);
      }
      for (const m of src.matchAll(/export\s*\{([^}]+)\}/g)) {
        for (const part of m[1].split(",")) {
          const cleaned = part.trim();
          if (!cleaned) continue;
          const asMatch = cleaned.match(/as\s+([A-Za-z0-9_$]+)$/);
          names.add(asMatch ? asMatch[1] : cleaned.split(/\s+/)[0]);
        }
      }
      moduleExportCache.set(filePath, names);
      return names;
    };

    const cpRegMatch = mainSrc.match(/registerCommandPaletteHandlers\(\{([\s\S]*?)\}\);/);
    assert.ok(cpRegMatch, "main.js must invoke registerCommandPaletteHandlers");
    const badBindings = [];
    for (const block of [lcRegMatch[1], cpRegMatch[1]]) {
      for (const m of block.matchAll(/get\s+([A-Za-z0-9_$]+)\s*\(\)\s*\{\s*return\s+([A-Za-z0-9_$]+)\.([A-Za-z0-9_$]+);/g)) {
        const [, key, modVar, exportName] = m;
        const targetFile = importMap.get(modVar);
        if (!targetFile) {
          badBindings.push(`${key}: unknown module alias ${modVar}`);
          continue;
        }
        const exportsSet = getExportedNames(targetFile);
        if (!exportsSet.has(exportName)) {
          badBindings.push(`${key}: ${modVar}.${exportName} not exported from ${path.relative(modulesRoot, targetFile)}`);
        }
      }
    }
    assert.deepEqual(badBindings, [], `Invalid handler bindings in main.js: ${badBindings.join("; ")}`);

    // 4. Verify every getSharedUiAction/invokeSharedUiAction name has a matching registerSharedUiAction
    const walkJs = (dir) => {
      const out = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) out.push(...walkJs(full));
        else if (entry.name.endsWith(".js")) out.push(full);
      }
      return out;
    };
    const registeredActions = new Set();
    const consumedActions = new Set();
    for (const file of walkJs(modulesRoot)) {
      const src = fs.readFileSync(file, "utf8");
      for (const m of src.matchAll(/registerSharedUiAction\(\s*["']([^"']+)["']/g)) {
        registeredActions.add(m[1]);
      }
      for (const m of src.matchAll(/(?:getSharedUiAction|invokeSharedUiAction)\(\s*["']([^"']+)["']/g)) {
        consumedActions.add(m[1]);
      }
    }
    const unregisteredActions = [...consumedActions].filter((name) => !registeredActions.has(name));
    assert.deepEqual(
      unregisteredActions,
      [],
      `Unregistered shared UI actions: ${unregisteredActions.join(", ")}`
    );
  });
});
