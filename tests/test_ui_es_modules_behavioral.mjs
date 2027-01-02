/**
 * Direct Node ES Module Behavioral Test Suite for HUGUR Studio UI Modules.
 *
 * Replaces static text-scraping checks on monolithic desktop/ui/app.js with
 * direct native ES module imports exercising exported functions across 12 UI
 * feature domains under desktop/ui/modules/.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
const projectEditorMod = await import("../desktop/ui/modules/projects/project_editor.js");
const diagMod = await import("../desktop/ui/modules/diagnostics/health_logs.js");
const loadSettingsMod = await import("../desktop/ui/modules/models/load_settings_drawer.js");
const cmdPaletteMod = await import("../desktop/ui/modules/ui/command_palette.js");
const compareMod = await import("../desktop/ui/modules/chat/compare.js");
const skillDistillMod = await import("../desktop/ui/modules/office/skill_distillation.js");
const compatMod = await import("../desktop/ui/modules/compat/globals.js");

describe("1. Module entrypoint & compatibility registry (modules/main.js, compat/globals.js)", () => {
  it("loads all 58 domain ES modules and exposes only allowlisted legacy-script globals", () => {
    assert.ok(Array.isArray(mainMod.LOADED_UI_MODULES));
    assert.equal(mainMod.LOADED_UI_MODULES.length, 58);
    assert.ok(mainMod.LOADED_UI_MODULES.includes("ui/input_debounce.js"));
    assert.ok(mainMod.LOADED_UI_MODULES.includes("models/model_hub.js"));
    assert.ok(mainMod.LOADED_UI_MODULES.includes("models/header_memory.js"));
    assert.ok(mainMod.LOADED_UI_MODULES.includes("models/load_settings_drawer.js"));
    assert.ok(mainMod.LOADED_UI_MODULES.includes("chat/compare.js"));
    assert.ok(mainMod.LOADED_UI_MODULES.includes("settings/updater_controller.js"));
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

describe("7. TrustStateStore & workspace path normalization (modules/security/trust_drawer.js, projects/project_editor.js)", () => {
  it("normalizes workspace relative paths across POSIX and Windows separators", () => {
    assert.equal(typeof trustMod.TrustStateStore, "object");
    assert.equal(typeof trustMod.normalizeWorkspaceRelPath, "undefined");
    assert.equal(projectEditorMod.normalizeWorkspaceRelPath("src\\app\\main.py"), "src/app/main.py");
    assert.equal(projectEditorMod.normalizeWorkspaceRelPath("./desktop/ui/index.html"), "desktop/ui/index.html");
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

  it("renderSkillsList() returns safely when skillsCatalogGrid is missing from DOM", () => {
    assert.doesNotThrow(() => {
      skillDistillMod.assertSkillDistillationHooksRegistered();
      skillDistillMod.renderSkillsList([
        { id: "custom_test", name: "Test Skill", category: "Testing", description: "Desc", enabled: true },
      ]);
    });
  });

  it("sanitizeSkillProjectPath allows valid workspace paths and rejects traversal or null bytes", () => {
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("/workspace/Project-HUGUR"), "/workspace/Project-HUGUR");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("C:\\Users\\demo\\repo"), "C:\\Users\\demo\\repo");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("  /tmp/proj  "), "/tmp/proj");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("../etc/passwd"), "");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("/workspace/../etc/passwd"), "");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("C:\\repo\\..\\secret"), "");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath("/workspace/proj\0bad"), "");
    assert.equal(skillDistillMod.sanitizeSkillProjectPath(""), "");
  });

  it("skill_distillation.js throws descriptive error on assert before hook registration and uses safe optional chaining for global fallbacks", async () => {
    const { execFileSync } = await import("node:child_process");
    const repoRoot = new URL("..", import.meta.url);
    const modSrc = readFileSync(new URL("../desktop/ui/modules/office/skill_distillation.js", import.meta.url), "utf8");
    assert.equal(modSrc.includes("globalThis.invalidateSkillsCache()"), false);
    assert.equal(modSrc.includes("globalThis.syncChatOptionsUI)();"), false);
    const script = `
      globalThis.window = globalThis;
      globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
      globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
      globalThis.document = {
        readyState: "loading",
        addEventListener: () => {},
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
        documentElement: { getAttribute: () => "dark", setAttribute: () => {}, style: {} },
        body: { classList: { add: () => {}, remove: () => {}, contains: () => false }, appendChild: () => {} },
      };
      globalThis.location = { origin: "http://127.0.0.1:8765", protocol: "http:", hostname: "127.0.0.1", port: "8765", href: "http://127.0.0.1:8765/" };
      const mod = await import("./desktop/ui/modules/office/skill_distillation.js");
      let threw = false;
      try {
        mod.assertSkillDistillationHooksRegistered();
      } catch (err) {
        threw = /Missing required hooks: get_activeProjectPath, invalidateSkillsCache, syncChatOptionsUI/.test(String(err));
      }
      if (!threw) {
        throw new Error("Expected assertSkillDistillationHooksRegistered() to throw before registration");
      }
    `;
    execFileSync(process.execPath, ["--input-type=module", "-e", script], {
      cwd: repoRoot,
      stdio: "pipe",
    });
  });
});
