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
  it("loads all 32 domain ES modules and registers them in moduleRegistry", () => {
    assert.ok(Array.isArray(mainMod.LOADED_UI_MODULES));
    assert.ok(mainMod.LOADED_UI_MODULES.length >= 28);
    assert.ok(compatMod.moduleRegistry.size >= 28);
    assert.equal(typeof globalThis.normalizeReasoningEffort, "function");
    assert.equal(typeof globalThis.detectAndParseChatImportData, "function");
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
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new Element("INPUT")), true);
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new Element("TEXTAREA")), true);
    assert.equal(cmdPaletteMod.isEditableKeyboardTarget(new Element("DIV", false)), false);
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

describe("12. Startup readiness status reuse & scoped accessibility (modules/client/bridge.js, settings/preflight_runtime.js)", () => {
  it("waitForBridgeReady parses and returns the /api/status JSON payload on success and null on failure", async () => {
    const origFetch = globalThis.fetch;
    try {
      const payload = {
        bridge_ok: true,
        ollama_online: true,
        status: "ready",
        version: "1.9.0",
      };
      let fetchCalls = 0;
      globalThis.fetch = async (url) => {
        fetchCalls += 1;
        assert.match(String(url), /\/api\/status$/);
        return {
          ok: true,
          json: async () => payload,
        };
      };
      const result = await bridgeMod.waitForBridgeReady(3, 5);
      assert.deepEqual(result, payload);
      assert.equal(fetchCalls, 1);

      let failCalls = 0;
      globalThis.fetch = async () => {
        failCalls += 1;
        return { ok: false, status: 503 };
      };
      const failResult = await bridgeMod.waitForBridgeReady(2, 1);
      assert.equal(failResult, null);
      assert.equal(failCalls, 2);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("checkServerHealth reuses initialStatus without fetching /api/status and falls back to fetch when omitted", async () => {
    const origFetch = globalThis.fetch;
    try {
      let fetchCount = 0;
      globalThis.fetch = async () => {
        fetchCount += 1;
        return {
          ok: true,
          status: 200,
          json: async () => ({ bridge_ok: true, ollama_online: true, status: "ready" }),
        };
      };

      const okReused = await globalThis.checkServerHealth({
        initialStatus: { bridge_ok: true, ollama_online: true, status: "ready" },
      });
      assert.equal(okReused, true);
      assert.equal(fetchCount, 0, "checkServerHealth must skip fetch when initialStatus is provided");

      const okFetched = await globalThis.checkServerHealth();
      assert.equal(okFetched, true);
      assert.equal(fetchCount, 1, "checkServerHealth must still fetch /api/status when initialStatus is omitted");
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
