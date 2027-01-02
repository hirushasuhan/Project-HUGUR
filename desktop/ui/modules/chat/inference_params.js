// HUGUR Studio ES Module: chat/inference_params.js
import { AriaTabController } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";

import { RightDrawerCoordinator, hasOpenModalForDrawerEscape } from "../ui/drawers.js";
const _chatInferenceParamsHooks = {};
export function registerInferenceParamsHooks(hooks = {}) {
  Object.assign(_chatInferenceParamsHooks, hooks);
}
export function assertInferenceParamsHooksRegistered() {
  const missing = ["clearComposerValidationBanner", "get_DisclosureOverlayController", "get_activeSessionId", "get_chatFolders", "get_chatSessions", "resolveSessionInferenceParams", "saveChatSessions", "syncCompareModeOptionsAndStatusBar"].filter((k) => typeof _chatInferenceParamsHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/inference_params] Missing required hooks: ${missing.join(", ")}`);
  }
}



// ==========================================================================
// Per-Chat Inference Parameters Inspector (System Prompt, Temp, Top-P, Tokens, Ctx)
// ==========================================================================

export const STRUCTURED_OUTPUT_TEMPLATES = Object.freeze({
  empty_object: JSON.stringify(
    {
      type: "object",
      properties: {},
      required: [],
      additionalProperties: false,
    },
    null,
    2
  ),
  entity_extraction: JSON.stringify(
    {
      type: "object",
      properties: {
        summary: { type: "string" },
        priority: {
          type: "string",
          enum: ["low", "medium", "high"],
        },
        tags: {
          type: "array",
          items: { type: "string" },
        },
      },
      required: ["summary", "priority", "tags"],
      additionalProperties: false,
    },
    null,
    2
  ),
  classification: JSON.stringify(
    {
      type: "object",
      properties: {
        label: {
          type: "string",
          enum: ["positive", "neutral", "negative"],
        },
        confidence: { type: "number" },
        rationale: { type: "string" },
      },
      required: ["label", "confidence", "rationale"],
      additionalProperties: false,
    },
    null,
    2
  ),
  list_of_items: JSON.stringify(
    {
      type: "object",
      properties: {
        items: {
          type: "array",
          items: {
            type: "object",
            properties: {
              title: { type: "string" },
              detail: { type: "string" },
            },
            required: ["title", "detail"],
            additionalProperties: false,
          },
        },
      },
      required: ["items"],
      additionalProperties: false,
    },
    null,
    2
  ),
});

export const DEFAULT_STRUCTURED_OUTPUT_STATE = Object.freeze({
  enabled: false,
  mode: "json_schema",
  name: "response_schema",
  template: "entity_extraction",
  schema_text: STRUCTURED_OUTPUT_TEMPLATES.entity_extraction,
});

export const VALID_REASONING_EFFORT_LEVELS = Object.freeze(["auto", "off", "low", "medium", "high"]);

export function normalizeReasoningEffort(raw) {
  if (typeof raw !== "string") return "auto";
  const cleaned = raw.trim().toLowerCase();
  return VALID_REASONING_EFFORT_LEVELS.includes(cleaned) ? cleaned : "auto";
}

export const VALID_CONTEXT_OVERFLOW_POLICIES = Object.freeze([
  "truncate_middle",
  "rolling_window",
  "stop_at_limit",
]);

export const CONTEXT_OVERFLOW_POLICY_HELPERS = Object.freeze({
  truncate_middle:
    "Keeps system prompt, first message, and recent turns when history exceeds the limit.",
  rolling_window:
    "Drops the oldest turns first to keep recent exchanges verbatim.",
  stop_at_limit:
    "Halts before inference when prompt tokens exceed the context length limit.",
});

export function normalizeContextOverflowPolicy(raw) {
  if (typeof raw !== "string") return "truncate_middle";
  const cleaned = raw.trim().toLowerCase();
  return VALID_CONTEXT_OVERFLOW_POLICIES.includes(cleaned)
    ? cleaned
    : "truncate_middle";
}

export const DEFAULT_CHAT_INFERENCE_PARAMS = Object.freeze({
  temperature: 0.3,
  top_p: 0.9,
  max_tokens: null,
  num_ctx: null,
  repeat_penalty: null,
  min_p: null,
  top_k: null,
  seed: null,
  stop: Object.freeze([]),
  reasoning_effort: "auto",
  context_overflow_policy: "truncate_middle",
  custom_system_prompt: "",
  response_format: null,
  structured_output: DEFAULT_STRUCTURED_OUTPUT_STATE,
});

export function _getJsonNestingDepth(value, current = 0) {
  if (current > 16 || value === null || typeof value !== "object") {
    return current;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return current + 1;
    let maxD = current + 1;
    for (const item of value) {
      maxD = Math.max(maxD, _getJsonNestingDepth(item, current + 1));
      if (maxD > 16) return maxD;
    }
    return maxD;
  }
  const vals = Object.values(value);
  if (vals.length === 0) return current + 1;
  let maxD = current + 1;
  for (const v of vals) {
    maxD = Math.max(maxD, _getJsonNestingDepth(v, current + 1));
    if (maxD > 16) return maxD;
  }
  return maxD;
}

export function validateStructuredOutputSchema(rawText) {
  const text = typeof rawText === "string" ? rawText.trim() : "";
  if (!text) {
    return { valid: false, parsed: null, message: "JSON Schema cannot be empty." };
  }
  if (text.length > 32768) {
    return { valid: false, parsed: null, message: "JSON Schema exceeds 32 KB limit." };
  }
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (err) {
    return {
      valid: false,
      parsed: null,
      message: err && err.message ? err.message : "Invalid JSON syntax.",
    };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return {
      valid: false,
      parsed: null,
      message: "JSON Schema root must be a JSON object.",
    };
  }
  if (_getJsonNestingDepth(parsed) > 16) {
    return {
      valid: false,
      parsed: null,
      message: "JSON Schema nesting depth exceeds maximum of 16.",
    };
  }
  return { valid: true, parsed, message: "Valid JSON Schema" };
}

export function sanitizeSchemaName(rawName) {
  const cleaned = String(rawName || "")
    .trim()
    .replace(/[^A-Za-z0-9_-]+/g, "_")
    .slice(0, 64);
  return cleaned || "response_schema";
}

export function buildResponseFormatFromStructuredState(so) {
  if (!so || !so.enabled) return null;
  if (so.mode === "json_object") {
    return { type: "json_object" };
  }
  const check = validateStructuredOutputSchema(so.schema_text);
  if (!check.valid || !check.parsed) return null;
  return {
    type: "json_schema",
    json_schema: {
      name: sanitizeSchemaName(so.name),
      strict: true,
      schema: check.parsed,
    },
  };
}

export function normalizeStructuredOutputState(rawSo, rawRf) {
  const src = rawSo && typeof rawSo === "object" ? rawSo : null;
  if (src) {
    const enabled = Boolean(src.enabled);
    const mode = src.mode === "json_object" ? "json_object" : "json_schema";
    const name = typeof src.name === "string" ? src.name.slice(0, 64) : "response_schema";
    const allowedTemplates = new Set([
      "empty_object",
      "entity_extraction",
      "classification",
      "list_of_items",
      "custom",
    ]);
    const template = allowedTemplates.has(src.template) ? src.template : "custom";
    const schema_text = typeof src.schema_text === "string"
      ? src.schema_text.slice(0, 32768)
      : STRUCTURED_OUTPUT_TEMPLATES.entity_extraction;
    return { enabled, mode, name, template, schema_text };
  }
  if (rawRf && typeof rawRf === "object") {
    const rfType = String(rawRf.type || "").trim().toLowerCase();
    if (rfType === "json_object") {
      return {
        ...DEFAULT_STRUCTURED_OUTPUT_STATE,
        enabled: true,
        mode: "json_object",
      };
    }
    if (rfType === "json_schema") {
      const js = rawRf.json_schema && typeof rawRf.json_schema === "object" ? rawRf.json_schema : rawRf;
      const schemaObj = js && typeof js.schema === "object" && js.schema ? js.schema : null;
      return {
        enabled: true,
        mode: "json_schema",
        name: sanitizeSchemaName(js?.name),
        template: "custom",
        schema_text: schemaObj
          ? JSON.stringify(schemaObj, null, 2)
          : STRUCTURED_OUTPUT_TEMPLATES.entity_extraction,
      };
    }
  }
  return { ...DEFAULT_STRUCTURED_OUTPUT_STATE };
}

export function parseStopSequences(raw) {
  let parts;
  if (Array.isArray(raw)) {
    parts = raw;
  } else if (typeof raw === "string") {
    parts = raw.split(/[,\r\n]+/);
  } else {
    return [];
  }
  const out = [];
  for (const item of parts) {
    if (typeof item !== "string") continue;
    const cleaned = item.trim().slice(0, 64);
    if (cleaned) {
      out.push(cleaned);
      if (out.length >= 8) break;
    }
  }
  return out;
}

export function normalizeChatInferenceParams(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  let temperature = DEFAULT_CHAT_INFERENCE_PARAMS.temperature;
  if (src.temperature !== undefined && src.temperature !== null && src.temperature !== "") {
    const t = Number(src.temperature);
    if (Number.isFinite(t)) {
      temperature = Math.round(Math.max(0, Math.min(2, t)) * 100) / 100;
    }
  }

  let top_p = DEFAULT_CHAT_INFERENCE_PARAMS.top_p;
  if (src.top_p !== undefined && src.top_p !== null && src.top_p !== "") {
    const p = Number(src.top_p);
    if (Number.isFinite(p) && p > 0) {
      top_p = Math.round(Math.min(1, p) * 100) / 100;
    }
  }

  let max_tokens = null;
  if (src.max_tokens !== undefined && src.max_tokens !== null && src.max_tokens !== "") {
    const m = parseInt(src.max_tokens, 10);
    if (Number.isFinite(m) && m > 0) {
      max_tokens = Math.min(m, 131072);
    }
  }

  let num_ctx = null;
  if (src.num_ctx !== undefined && src.num_ctx !== null && src.num_ctx !== "") {
    const c = parseInt(src.num_ctx, 10);
    if (Number.isFinite(c) && c > 0) {
      num_ctx = Math.min(c, 262144);
    }
  }

  let repeat_penalty = null;
  if (
    src.repeat_penalty !== undefined &&
    src.repeat_penalty !== null &&
    src.repeat_penalty !== "" &&
    typeof src.repeat_penalty !== "boolean"
  ) {
    const rp = Number(src.repeat_penalty);
    if (Number.isFinite(rp)) {
      repeat_penalty = Math.round(Math.max(0.5, Math.min(2.0, rp)) * 100) / 100;
    }
  }

  let min_p = null;
  if (
    src.min_p !== undefined &&
    src.min_p !== null &&
    src.min_p !== "" &&
    typeof src.min_p !== "boolean"
  ) {
    const mp = Number(src.min_p);
    if (Number.isFinite(mp)) {
      min_p = Math.round(Math.max(0.0, Math.min(1.0, mp)) * 100) / 100;
    }
  }

  let top_k = null;
  if (
    src.top_k !== undefined &&
    src.top_k !== null &&
    src.top_k !== "" &&
    typeof src.top_k !== "boolean"
  ) {
    const tk = parseInt(src.top_k, 10);
    if (Number.isFinite(tk) && tk >= 1) {
      top_k = Math.min(tk, 1000);
    }
  }

  let seed = null;
  if (
    src.seed !== undefined &&
    src.seed !== null &&
    src.seed !== "" &&
    typeof src.seed !== "boolean"
  ) {
    const sd = Number(src.seed);
    if (Number.isFinite(sd)) {
      const sdInt = Math.trunc(sd);
      seed = Math.max(-2147483648, Math.min(2147483647, sdInt));
    }
  }

  const stop = parseStopSequences(src.stop);

  const custom_system_prompt = typeof src.custom_system_prompt === "string"
    ? src.custom_system_prompt.slice(0, 8000)
    : "";

  const reasoning_effort = normalizeReasoningEffort(src.reasoning_effort);
  const context_overflow_policy = normalizeContextOverflowPolicy(
    src.context_overflow_policy
  );

  const structured_output = normalizeStructuredOutputState(
    src.structured_output,
    src.response_format
  );
  const response_format = buildResponseFormatFromStructuredState(structured_output);

  return {
    temperature,
    top_p,
    max_tokens,
    num_ctx,
    repeat_penalty,
    min_p,
    top_k,
    seed,
    stop,
    reasoning_effort,
    context_overflow_policy,
    custom_system_prompt,
    response_format,
    structured_output,
  };
}

export function hasActiveInferenceOverrides(params) {
  const p = normalizeChatInferenceParams(params);
  return (
    Math.abs(p.temperature - DEFAULT_CHAT_INFERENCE_PARAMS.temperature) > 1e-6 ||
    Math.abs(p.top_p - DEFAULT_CHAT_INFERENCE_PARAMS.top_p) > 1e-6 ||
    p.max_tokens !== null ||
    p.num_ctx !== null ||
    p.repeat_penalty !== null ||
    p.min_p !== null ||
    p.top_k !== null ||
    p.seed !== null ||
    (Array.isArray(p.stop) && p.stop.length > 0) ||
    p.reasoning_effort !== DEFAULT_CHAT_INFERENCE_PARAMS.reasoning_effort ||
    p.context_overflow_policy !== DEFAULT_CHAT_INFERENCE_PARAMS.context_overflow_policy ||
    p.custom_system_prompt.trim().length > 0 ||
    Boolean(p.structured_output && p.structured_output.enabled) ||
    p.response_format !== null
  );
}

export function extractStructuredJsonFromReply(rawText) {
  const text = String(rawText || "").trim();
  if (!text) return { valid: false, jsonText: "", parsed: null };
  let candidate = text;
  const fenceMatch = text.match(/^```(?:json)?\s*\n?([\s\S]*?)\n?```$/i);
  if (fenceMatch && fenceMatch[1]) {
    candidate = fenceMatch[1].trim();
  }
  try {
    const parsed = JSON.parse(candidate);
    if (parsed !== null && typeof parsed === "object") {
      return {
        valid: true,
        jsonText: JSON.stringify(parsed, null, 2),
        parsed,
      };
    }
    return { valid: false, jsonText: candidate, parsed: null };
  } catch {
    return { valid: false, jsonText: candidate, parsed: null };
  }
}

export function renderStructuredOutputValidationStatus(schemaText) {
  const statusEl = document.getElementById("chat-param-schema-status");
  const statusTextEl = document.getElementById("chat-param-schema-status-text");
  const editorEl = document.getElementById("chat-param-schema-editor");
  const result = validateStructuredOutputSchema(schemaText);
  if (statusEl) {
    statusEl.classList.toggle("valid", result.valid);
    statusEl.classList.toggle("invalid", !result.valid);
  }
  if (statusTextEl) {
    statusTextEl.textContent = result.message;
  }
  if (editorEl) {
    editorEl.classList.toggle("invalid", !result.valid);
    editorEl.setAttribute("aria-invalid", String(!result.valid));
  }
  if (result.valid && typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.clearComposerValidationBanner === "function" ? _chatInferenceParamsHooks.clearComposerValidationBanner : globalThis.clearComposerValidationBanner) === "function") {
    (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.clearComposerValidationBanner === "function" ? _chatInferenceParamsHooks.clearComposerValidationBanner : globalThis.clearComposerValidationBanner)("structured_output_invalid");
  }
  return result;
}

export function ensureStructuredOutputValidBeforeSend(params, options) {
  const opts = options && typeof options === "object" ? options : {};
  const openInspector = opts.openInspector !== false;
  const silentToast = Boolean(opts.silentToast);
  const p = normalizeChatInferenceParams(params);
  const so = p.structured_output;
  if (!so || !so.enabled || so.mode !== "json_schema") {
    return { ok: true, params: p };
  }
  const check = validateStructuredOutputSchema(so.schema_text);
  if (check.valid) {
    return { ok: true, params: p };
  }
  if (openInspector) {
    setParamsInspectorOpen(true);
    renderStructuredOutputValidationStatus(so.schema_text);
    const editorEl = document.getElementById("chat-param-schema-editor");
    editorEl?.focus();
  } else {
    renderStructuredOutputValidationStatus(so.schema_text);
  }
  if (!silentToast && typeof showToast === "function") {
    showToast("Invalid JSON Schema — fix syntax errors or disable Structured Output before sending.", "error");
  }
  return { ok: false, error: check.message, params: p };
}

export function getActiveSessionObj() {
  return (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_chatSessions === "function" ? _chatInferenceParamsHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_activeSessionId === "function" ? _chatInferenceParamsHooks.get_activeSessionId() : globalThis.activeSessionId)) || null;
}

export function getActiveSessionInferenceParams() {
  const session = getActiveSessionObj();
  if (typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.resolveSessionInferenceParams === "function" ? _chatInferenceParamsHooks.resolveSessionInferenceParams : globalThis.resolveSessionInferenceParams) === "function") {
    return (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.resolveSessionInferenceParams === "function" ? _chatInferenceParamsHooks.resolveSessionInferenceParams : globalThis.resolveSessionInferenceParams)(session, typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_chatFolders === "function" ? _chatInferenceParamsHooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" ? (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_chatFolders === "function" ? _chatInferenceParamsHooks.get_chatFolders() : globalThis.chatFolders) : []);
  }
  return normalizeChatInferenceParams(session ? session.inferenceParams : null);
}

export function updateParamsToggleIndicator(params) {
  const btn = document.getElementById("btn-toggle-params-inspector");
  const dot = document.getElementById("params-active-dot");
  const hasOverrides = hasActiveInferenceOverrides(params);
  if (btn) {
    btn.classList.toggle("has-overrides", hasOverrides);
  }
  if (dot) {
    dot.classList.toggle("hidden", !hasOverrides);
  }
  const so = params && params.structured_output;
  if ((!so || !so.enabled || so.mode !== "json_schema") && typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.clearComposerValidationBanner === "function" ? _chatInferenceParamsHooks.clearComposerValidationBanner : globalThis.clearComposerValidationBanner) === "function") {
    (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.clearComposerValidationBanner === "function" ? _chatInferenceParamsHooks.clearComposerValidationBanner : globalThis.clearComposerValidationBanner)("structured_output_invalid");
  }
  if (typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.syncCompareModeOptionsAndStatusBar === "function" ? _chatInferenceParamsHooks.syncCompareModeOptionsAndStatusBar : globalThis.syncCompareModeOptionsAndStatusBar) === "function") {
    (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.syncCompareModeOptionsAndStatusBar === "function" ? _chatInferenceParamsHooks.syncCompareModeOptionsAndStatusBar : globalThis.syncCompareModeOptionsAndStatusBar)();
  }
}

export function syncParamsInspectorFromSession(session) {
  const p = normalizeChatInferenceParams(session ? session.inferenceParams : null);
  const sysInput = document.getElementById("chat-param-system-prompt");
  const tempSlider = document.getElementById("chat-param-temperature");
  const tempVal = document.getElementById("chat-param-temperature-val");
  const topPSlider = document.getElementById("chat-param-top-p");
  const topPVal = document.getElementById("chat-param-top-p-val");
  const maxTokInput = document.getElementById("chat-param-max-tokens");
  const maxTokAutoBtn = document.getElementById("btn-chat-param-max-tokens-auto");
  const ctxSelect = document.getElementById("chat-param-num-ctx");

  if (sysInput) sysInput.value = p.custom_system_prompt;
  if (tempSlider) tempSlider.value = p.temperature.toFixed(2);
  if (tempVal) tempVal.textContent = p.temperature.toFixed(2);
  if (topPSlider) topPSlider.value = p.top_p.toFixed(2);
  if (topPVal) topPVal.textContent = p.top_p.toFixed(2);
  if (maxTokInput) maxTokInput.value = p.max_tokens !== null ? String(p.max_tokens) : "";
  if (maxTokAutoBtn) {
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed([maxTokAutoBtn], () => p.max_tokens === null);
    } else {
      maxTokAutoBtn.classList.toggle("active", p.max_tokens === null);
      maxTokAutoBtn.setAttribute("aria-pressed", p.max_tokens === null ? "true" : "false");
    }
  }
  if (ctxSelect) {
    const valStr = p.num_ctx !== null ? String(p.num_ctx) : "";
    if (valStr && !Array.from(ctxSelect.options).some(o => o.value === valStr)) {
      const opt = document.createElement("option");
      opt.value = valStr;
      opt.textContent = `${Number(valStr).toLocaleString()} tokens`;
      ctxSelect.appendChild(opt);
    }
    ctxSelect.value = valStr;
  }

  const overflowPolicyGroup = document.getElementById("chat-param-overflow-policy");
  if (overflowPolicyGroup) {
    const overflowBtns = Array.from(
      overflowPolicyGroup.querySelectorAll("[data-overflow-policy]")
    );
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed(
        overflowBtns,
        (btn) => btn.dataset.overflowPolicy === p.context_overflow_policy
      );
    } else {
      for (const btn of overflowBtns) {
        const isActive = btn.dataset.overflowPolicy === p.context_overflow_policy;
        btn.classList.toggle("active", isActive);
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
      }
    }
  }
  const overflowPolicyHelper = document.getElementById("chat-param-overflow-policy-helper");
  if (overflowPolicyHelper) {
    overflowPolicyHelper.textContent =
      CONTEXT_OVERFLOW_POLICY_HELPERS[p.context_overflow_policy] ||
      CONTEXT_OVERFLOW_POLICY_HELPERS.truncate_middle;
  }

  const repeatPenaltySlider = document.getElementById("chat-param-repeat-penalty");
  const repeatPenaltyVal = document.getElementById("chat-param-repeat-penalty-val");
  const minPSlider = document.getElementById("chat-param-min-p");
  const minPVal = document.getElementById("chat-param-min-p-val");
  const topKInput = document.getElementById("chat-param-top-k");
  const topKAutoBtn = document.getElementById("btn-chat-param-top-k-auto");
  const seedInput = document.getElementById("chat-param-seed");
  const seedRandomBtn = document.getElementById("btn-chat-param-seed-random");
  const stopInput = document.getElementById("chat-param-stop");

  if (repeatPenaltySlider) {
    repeatPenaltySlider.value = p.repeat_penalty !== null ? p.repeat_penalty.toFixed(2) : "1.10";
  }
  if (repeatPenaltyVal) {
    repeatPenaltyVal.textContent = p.repeat_penalty !== null ? p.repeat_penalty.toFixed(2) : "Auto";
  }
  if (minPSlider) {
    minPSlider.value = p.min_p !== null ? p.min_p.toFixed(2) : "0.00";
  }
  if (minPVal) {
    minPVal.textContent = p.min_p !== null ? p.min_p.toFixed(2) : "Auto";
  }
  if (topKInput) {
    topKInput.value = p.top_k !== null ? String(p.top_k) : "";
  }
  if (topKAutoBtn) {
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed([topKAutoBtn], () => p.top_k === null);
    } else {
      topKAutoBtn.classList.toggle("active", p.top_k === null);
      topKAutoBtn.setAttribute("aria-pressed", p.top_k === null ? "true" : "false");
    }
  }
  if (seedInput) {
    seedInput.value = p.seed !== null ? String(p.seed) : "";
  }
  if (seedRandomBtn) {
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed([seedRandomBtn], () => p.seed === null);
    } else {
      seedRandomBtn.classList.toggle("active", p.seed === null);
      seedRandomBtn.setAttribute("aria-pressed", p.seed === null ? "true" : "false");
    }
  }
  if (stopInput) {
    stopInput.value = Array.isArray(p.stop) && p.stop.length > 0 ? p.stop.join(", ") : "";
  }
  const reasoningGroup = document.getElementById("chat-param-reasoning-effort");
  if (reasoningGroup) {
    const reasoningBtns = Array.from(reasoningGroup.querySelectorAll("[data-reasoning-effort]"));
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed(reasoningBtns, (btn) => btn.dataset.reasoningEffort === p.reasoning_effort);
    } else {
      for (const btn of reasoningBtns) {
        const isActive = btn.dataset.reasoningEffort === p.reasoning_effort;
        btn.classList.toggle("active", isActive);
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
      }
    }
  }

  const so = p.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE;
  const soToggle = document.getElementById("chat-param-structured-toggle");
  const soControls = document.getElementById("chat-param-structured-controls");
  const btnModeSchema = document.getElementById("btn-structured-mode-schema");
  const btnModeObject = document.getElementById("btn-structured-mode-object");
  const schemaFields = document.getElementById("chat-param-schema-fields");
  const jsonObjNote = document.getElementById("chat-param-json-object-note");
  const schemaNameInput = document.getElementById("chat-param-schema-name");
  const templateSelect = document.getElementById("chat-param-schema-template");
  const schemaEditor = document.getElementById("chat-param-schema-editor");

  if (soToggle) soToggle.setAttribute("aria-checked", String(Boolean(so.enabled)));
  if (soControls) soControls.classList.toggle("hidden", !so.enabled);
  const isSchemaMode = so.mode !== "json_object";
  if (btnModeSchema) {
    btnModeSchema.classList.toggle("active", isSchemaMode);
    btnModeSchema.setAttribute("aria-pressed", String(isSchemaMode));
  }
  if (btnModeObject) {
    btnModeObject.classList.toggle("active", !isSchemaMode);
    btnModeObject.setAttribute("aria-pressed", String(!isSchemaMode));
  }
  if (schemaFields) schemaFields.classList.toggle("hidden", !isSchemaMode);
  if (jsonObjNote) jsonObjNote.classList.toggle("hidden", isSchemaMode);
  if (schemaNameInput) schemaNameInput.value = so.name || "response_schema";
  if (templateSelect) templateSelect.value = so.template || "custom";
  if (schemaEditor) schemaEditor.value = so.schema_text || "";
  if (isSchemaMode) {
    renderStructuredOutputValidationStatus(so.schema_text || "");
  }

  updateParamsToggleIndicator(p);
}

export function persistActiveSessionInferenceParams(partialUpdate) {
  const session = getActiveSessionObj();
  const current = normalizeChatInferenceParams(session ? session.inferenceParams : null);
  const merged = normalizeChatInferenceParams({ ...current, ...partialUpdate });
  if (session) {
    session.inferenceParams = merged;
    (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.saveChatSessions === "function" ? _chatInferenceParamsHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
  }
  updateParamsToggleIndicator(merged);
  return merged;
}

export function setParamsInspectorOpen(isOpen, options = {}) {
  const inspector = document.getElementById("chat-params-inspector");
  const toggleBtn = document.getElementById("btn-toggle-params-inspector");
  if (!inspector) return;
  const open = Boolean(isOpen);
  if (open) {
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
      RightDrawerCoordinator.beforeOpen("params");
    }
    if (typeof window !== "undefined" && window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
      window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
    }
  }
  if (typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-params-inspector")) {
    if (open) {
      (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).open("chat-params-inspector", options);
    } else {
      (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).close("chat-params-inspector", options);
    }
    return;
  }
  if (open) {
    inspector.classList.remove("collapsed");
    inspector.removeAttribute("inert");
    try { inspector.inert = false; } catch { /* ignore */ }
    inspector.setAttribute("aria-hidden", "false");
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", "true");
      toggleBtn.setAttribute("aria-pressed", "true");
      toggleBtn.classList.add("active");
    }
    if (options.focus !== false) {
      const focusTarget =
        document.getElementById("btn-close-params-inspector") ||
        inspector.querySelector('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])');
      if (focusTarget && typeof focusTarget.focus === "function") {
        focusTarget.focus();
      }
    }
  } else {
    const hadFocusInside = Boolean(
      typeof document !== "undefined" &&
      document.activeElement &&
      typeof inspector.contains === "function" &&
      inspector.contains(document.activeElement)
    );
    inspector.classList.add("collapsed");
    inspector.setAttribute("inert", "");
    try { inspector.inert = true; } catch { /* ignore */ }
    inspector.setAttribute("aria-hidden", "true");
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", "false");
      toggleBtn.setAttribute("aria-pressed", "false");
      toggleBtn.classList.remove("active");
    }
    if (options.restoreFocus !== false && (options.restoreFocus || hadFocusInside) && toggleBtn && typeof toggleBtn.focus === "function") {
      toggleBtn.focus();
    }
  }
}

export function initChatParamsInspector() {
  const toggleBtn = document.getElementById("btn-toggle-params-inspector");
  const closeBtn = document.getElementById("btn-close-params-inspector");
  const resetBtn = document.getElementById("btn-reset-chat-params");
  const inspector = document.getElementById("chat-params-inspector");
  const sysInput = document.getElementById("chat-param-system-prompt");
  const tempSlider = document.getElementById("chat-param-temperature");
  const tempVal = document.getElementById("chat-param-temperature-val");
  const topPSlider = document.getElementById("chat-param-top-p");
  const topPVal = document.getElementById("chat-param-top-p-val");
  const maxTokInput = document.getElementById("chat-param-max-tokens");
  const maxTokAutoBtn = document.getElementById("btn-chat-param-max-tokens-auto");
  const ctxSelect = document.getElementById("chat-param-num-ctx");

  if (typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined") {
    (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register("chat-params-inspector", {
      panel: "#chat-params-inspector",
      triggers: ["#btn-toggle-params-inspector"],
      hiddenClass: "collapsed",
      activeClassOnTrigger: "active",
      initialFocus: "#chat-param-system-prompt",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onOpen: () => {
        const btn = document.getElementById("btn-toggle-params-inspector");
        if (btn) btn.setAttribute("aria-pressed", "true");
      },
      onClose: () => {
        const btn = document.getElementById("btn-toggle-params-inspector");
        if (btn) btn.setAttribute("aria-pressed", "false");
        if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.afterClose === "function") {
          RightDrawerCoordinator.afterClose("params");
        }
      },
    });
  }

  // Always start collapsed by default for a clean chat workspace
  setParamsInspectorOpen(false, { restoreFocus: false });
  syncParamsInspectorFromSession(getActiveSessionObj());

  toggleBtn?.addEventListener("click", () => {
    const isCollapsed = inspector?.classList.contains("collapsed");
    setParamsInspectorOpen(Boolean(isCollapsed), { trigger: toggleBtn });
  });

  closeBtn?.addEventListener("click", () => {
    setParamsInspectorOpen(false, { restoreFocus: true });
  });

  if (typeof document !== "undefined" && document.documentElement && !document.documentElement.dataset.paramsInspectorEscBound) {
    document.documentElement.dataset.paramsInspectorEscBound = "1";
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (typeof (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.get_DisclosureOverlayController === "function" ? _chatInferenceParamsHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-params-inspector")) return;
      const drawer = document.getElementById("chat-params-inspector");
      if (!drawer || drawer.classList.contains("collapsed")) return;
      const chatOptionsPopover = document.getElementById("chat-options-popover");
      if (chatOptionsPopover && !chatOptionsPopover.classList.contains("hidden")) return;
      const hasOpenModal = typeof hasOpenModalForDrawerEscape === "function"
        ? hasOpenModalForDrawerEscape()
        : Boolean(document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'));
      if (hasOpenModal) return;
      e.preventDefault();
      setParamsInspectorOpen(false, { restoreFocus: true });
    });
  }

  sysInput?.addEventListener("input", () => {
    persistActiveSessionInferenceParams({ custom_system_prompt: sysInput.value });
  });

  tempSlider?.addEventListener("input", () => {
    const next = persistActiveSessionInferenceParams({ temperature: tempSlider.value });
    if (tempVal) tempVal.textContent = next.temperature.toFixed(2);
  });

  topPSlider?.addEventListener("input", () => {
    const next = persistActiveSessionInferenceParams({ top_p: topPSlider.value });
    if (topPVal) topPVal.textContent = next.top_p.toFixed(2);
  });

  const syncMaxTokensAutoPressed = (isAuto) => {
    if (!maxTokAutoBtn) return;
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed([maxTokAutoBtn], () => Boolean(isAuto));
    } else {
      maxTokAutoBtn.classList.toggle("active", Boolean(isAuto));
      maxTokAutoBtn.setAttribute("aria-pressed", isAuto ? "true" : "false");
    }
  };

  const handleMaxTokensUpdate = (strictClean = false) => {
    const raw = (maxTokInput?.value || "").trim();
    if (!raw) {
      persistActiveSessionInferenceParams({ max_tokens: null });
      syncMaxTokensAutoPressed(true);
      return;
    }
    const parsed = parseInt(raw, 10);
    if (Number.isFinite(parsed) && parsed > 0) {
      const clamped = Math.min(parsed, 131072);
      persistActiveSessionInferenceParams({ max_tokens: clamped });
      if (strictClean && maxTokInput && String(clamped) !== raw) {
        maxTokInput.value = String(clamped);
      }
      syncMaxTokensAutoPressed(false);
    } else if (strictClean) {
      if (maxTokInput) maxTokInput.value = "";
      persistActiveSessionInferenceParams({ max_tokens: null });
      syncMaxTokensAutoPressed(true);
    }
  };

  maxTokInput?.addEventListener("input", () => handleMaxTokensUpdate(false));
  maxTokInput?.addEventListener("change", () => handleMaxTokensUpdate(true));

  maxTokAutoBtn?.addEventListener("click", () => {
    if (maxTokInput) maxTokInput.value = "";
    persistActiveSessionInferenceParams({ max_tokens: null });
    syncMaxTokensAutoPressed(true);
  });

  ctxSelect?.addEventListener("change", () => {
    const raw = (ctxSelect.value || "").trim();
    persistActiveSessionInferenceParams({ num_ctx: raw ? parseInt(raw, 10) : null });
  });

  const overflowPolicyGroup = document.getElementById("chat-param-overflow-policy");
  if (overflowPolicyGroup) {
    const overflowBtns = Array.from(
      overflowPolicyGroup.querySelectorAll("[data-overflow-policy]")
    );
    for (const btn of overflowBtns) {
      btn.addEventListener("click", () => {
        const policy = normalizeContextOverflowPolicy(btn.dataset.overflowPolicy);
        const merged = persistActiveSessionInferenceParams({
          context_overflow_policy: policy,
        });
        if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
          AriaTabController.syncAriaPressed(
            overflowBtns,
            (el) => el.dataset.overflowPolicy === merged.context_overflow_policy
          );
        } else {
          for (const el of overflowBtns) {
            const isActive =
              el.dataset.overflowPolicy === merged.context_overflow_policy;
            el.classList.toggle("active", isActive);
            el.setAttribute("aria-pressed", isActive ? "true" : "false");
          }
        }
        const helperEl = document.getElementById("chat-param-overflow-policy-helper");
        if (helperEl) {
          helperEl.textContent =
            CONTEXT_OVERFLOW_POLICY_HELPERS[merged.context_overflow_policy] ||
            CONTEXT_OVERFLOW_POLICY_HELPERS.truncate_middle;
        }
      });
    }
  }

  const advancedToggle = document.getElementById("chat-param-advanced-toggle");
  const advancedBody = document.getElementById("chat-param-advanced-body");
  const repeatPenaltySlider = document.getElementById("chat-param-repeat-penalty");
  const repeatPenaltyVal = document.getElementById("chat-param-repeat-penalty-val");
  const minPSlider = document.getElementById("chat-param-min-p");
  const minPVal = document.getElementById("chat-param-min-p-val");
  const topKInput = document.getElementById("chat-param-top-k");
  const topKAutoBtn = document.getElementById("btn-chat-param-top-k-auto");
  const seedInput = document.getElementById("chat-param-seed");
  const seedRandomBtn = document.getElementById("btn-chat-param-seed-random");
  const stopInput = document.getElementById("chat-param-stop");

  const setAdvancedSamplingExpanded = (expanded) => {
    const isExpanded = Boolean(expanded);
    if (advancedToggle) {
      advancedToggle.setAttribute("aria-expanded", String(isExpanded));
    }
    if (advancedBody) {
      advancedBody.classList.toggle("hidden", !isExpanded);
    }
  };

  advancedToggle?.addEventListener("click", () => {
    const currentlyExpanded = advancedToggle.getAttribute("aria-expanded") === "true";
    setAdvancedSamplingExpanded(!currentlyExpanded);
  });

  repeatPenaltySlider?.addEventListener("input", () => {
    const next = persistActiveSessionInferenceParams({ repeat_penalty: repeatPenaltySlider.value });
    if (repeatPenaltyVal) {
      repeatPenaltyVal.textContent = next.repeat_penalty !== null ? next.repeat_penalty.toFixed(2) : "Auto";
    }
  });

  minPSlider?.addEventListener("input", () => {
    const next = persistActiveSessionInferenceParams({ min_p: minPSlider.value });
    if (minPVal) {
      minPVal.textContent = next.min_p !== null ? next.min_p.toFixed(2) : "Auto";
    }
  });

  const syncInlineAutoBtn = (btn, isAuto) => {
    if (!btn) return;
    if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
      AriaTabController.syncAriaPressed([btn], () => Boolean(isAuto));
    } else {
      btn.classList.toggle("active", Boolean(isAuto));
      btn.setAttribute("aria-pressed", isAuto ? "true" : "false");
    }
  };

  const handleTopKUpdate = (strictClean = false) => {
    const raw = (topKInput?.value || "").trim();
    if (!raw) {
      persistActiveSessionInferenceParams({ top_k: null });
      syncInlineAutoBtn(topKAutoBtn, true);
      return;
    }
    const parsed = parseInt(raw, 10);
    if (Number.isFinite(parsed) && parsed >= 1) {
      const clamped = Math.min(parsed, 1000);
      persistActiveSessionInferenceParams({ top_k: clamped });
      if (strictClean && topKInput && String(clamped) !== raw) {
        topKInput.value = String(clamped);
      }
      syncInlineAutoBtn(topKAutoBtn, false);
    } else if (strictClean) {
      if (topKInput) topKInput.value = "";
      persistActiveSessionInferenceParams({ top_k: null });
      syncInlineAutoBtn(topKAutoBtn, true);
    }
  };

  topKInput?.addEventListener("input", () => handleTopKUpdate(false));
  topKInput?.addEventListener("change", () => handleTopKUpdate(true));

  topKAutoBtn?.addEventListener("click", () => {
    if (topKInput) topKInput.value = "";
    persistActiveSessionInferenceParams({ top_k: null });
    syncInlineAutoBtn(topKAutoBtn, true);
  });

  const handleSeedUpdate = (strictClean = false) => {
    const raw = (seedInput?.value || "").trim();
    if (raw === "") {
      persistActiveSessionInferenceParams({ seed: null });
      syncInlineAutoBtn(seedRandomBtn, true);
      return;
    }
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) {
      const clamped = Math.max(-2147483648, Math.min(2147483647, Math.trunc(parsed)));
      persistActiveSessionInferenceParams({ seed: clamped });
      if (strictClean && seedInput && String(clamped) !== raw) {
        seedInput.value = String(clamped);
      }
      syncInlineAutoBtn(seedRandomBtn, false);
    } else if (strictClean) {
      if (seedInput) seedInput.value = "";
      persistActiveSessionInferenceParams({ seed: null });
      syncInlineAutoBtn(seedRandomBtn, true);
    }
  };

  seedInput?.addEventListener("input", () => handleSeedUpdate(false));
  seedInput?.addEventListener("change", () => handleSeedUpdate(true));

  seedRandomBtn?.addEventListener("click", () => {
    if (seedInput) seedInput.value = "";
    persistActiveSessionInferenceParams({ seed: null });
    syncInlineAutoBtn(seedRandomBtn, true);
  });

  const handleStopUpdate = (strictClean = false) => {
    const parsed = parseStopSequences(stopInput ? stopInput.value : "");
    persistActiveSessionInferenceParams({ stop: parsed });
    if (strictClean && stopInput) {
      stopInput.value = parsed.join(", ");
    }
  };

  stopInput?.addEventListener("input", () => handleStopUpdate(false));
  stopInput?.addEventListener("change", () => handleStopUpdate(true));
  const reasoningGroup = document.getElementById("chat-param-reasoning-effort");
  if (reasoningGroup) {
    const reasoningBtns = Array.from(reasoningGroup.querySelectorAll("[data-reasoning-effort]"));
    for (const btn of reasoningBtns) {
      btn.addEventListener("click", () => {
        const level = normalizeReasoningEffort(btn.dataset.reasoningEffort);
        const merged = persistActiveSessionInferenceParams({ reasoning_effort: level });
        if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
          AriaTabController.syncAriaPressed(reasoningBtns, (el) => el.dataset.reasoningEffort === merged.reasoning_effort);
        } else {
          for (const el of reasoningBtns) {
            const isActive = el.dataset.reasoningEffort === merged.reasoning_effort;
            el.classList.toggle("active", isActive);
            el.setAttribute("aria-pressed", isActive ? "true" : "false");
          }
        }
      });
    }
  }

  const soToggle = document.getElementById("chat-param-structured-toggle");
  const btnModeSchema = document.getElementById("btn-structured-mode-schema");
  const btnModeObject = document.getElementById("btn-structured-mode-object");
  const schemaNameInput = document.getElementById("chat-param-schema-name");
  const templateSelect = document.getElementById("chat-param-schema-template");
  const btnFormatSchema = document.getElementById("btn-format-json-schema");
  const schemaEditor = document.getElementById("chat-param-schema-editor");

  const updateStructuredState = (partial) => {
    const current = getActiveSessionInferenceParams();
    const nextSo = {
      ...(current.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE),
      ...partial,
    };
    const merged = persistActiveSessionInferenceParams({ structured_output: nextSo });
    syncParamsInspectorFromSession(getActiveSessionObj() || { inferenceParams: merged });
    return merged;
  };

  soToggle?.addEventListener("click", () => {
    const current = getActiveSessionInferenceParams();
    const curSo = current.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE;
    const nextEnabled = !curSo.enabled;
    const nextSchemaText = (curSo.schema_text || "").trim()
      ? curSo.schema_text
      : STRUCTURED_OUTPUT_TEMPLATES.entity_extraction;
    updateStructuredState({
      enabled: nextEnabled,
      schema_text: nextSchemaText,
    });
  });

  btnModeSchema?.addEventListener("click", () => {
    updateStructuredState({ mode: "json_schema" });
  });

  btnModeObject?.addEventListener("click", () => {
    updateStructuredState({ mode: "json_object" });
  });

  schemaNameInput?.addEventListener("input", () => {
    const current = getActiveSessionInferenceParams();
    const nextSo = {
      ...(current.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE),
      name: schemaNameInput.value.slice(0, 64),
    };
    persistActiveSessionInferenceParams({ structured_output: nextSo });
  });

  templateSelect?.addEventListener("change", () => {
    const tplKey = templateSelect.value;
    if (tplKey && STRUCTURED_OUTPUT_TEMPLATES[tplKey]) {
      updateStructuredState({
        template: tplKey,
        schema_text: STRUCTURED_OUTPUT_TEMPLATES[tplKey],
      });
    } else {
      updateStructuredState({ template: "custom" });
    }
  });

  schemaEditor?.addEventListener("input", () => {
    const rawVal = schemaEditor.value;
    renderStructuredOutputValidationStatus(rawVal);
    const current = getActiveSessionInferenceParams();
    const nextSo = {
      ...(current.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE),
      template: "custom",
      schema_text: rawVal,
    };
    if (templateSelect && templateSelect.value !== "custom") {
      templateSelect.value = "custom";
    }
    persistActiveSessionInferenceParams({ structured_output: nextSo });
  });

  btnFormatSchema?.addEventListener("click", () => {
    if (!schemaEditor) return;
    const check = renderStructuredOutputValidationStatus(schemaEditor.value);
    if (!check.valid || !check.parsed) {
      schemaEditor.focus();
      return;
    }
    const formatted = JSON.stringify(check.parsed, null, 2);
    schemaEditor.value = formatted;
    const current = getActiveSessionInferenceParams();
    const nextSo = {
      ...(current.structured_output || DEFAULT_STRUCTURED_OUTPUT_STATE),
      schema_text: formatted,
    };
    persistActiveSessionInferenceParams({ structured_output: nextSo });
    renderStructuredOutputValidationStatus(formatted);
  });

  resetBtn?.addEventListener("click", () => {
    const session = getActiveSessionObj();
    const defaults = normalizeChatInferenceParams(DEFAULT_CHAT_INFERENCE_PARAMS);
    if (session) {
      session.inferenceParams = defaults;
      (typeof _chatInferenceParamsHooks !== "undefined" && typeof _chatInferenceParamsHooks.saveChatSessions === "function" ? _chatInferenceParamsHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
    }
    setAdvancedSamplingExpanded(false);
    syncParamsInspectorFromSession(session);
  });
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("params", {
    autoCollapseHistory: true,
    isOpen: () => {
      const el = document.getElementById("chat-params-inspector");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof setParamsInspectorOpen === "function") {
        setParamsInspectorOpen(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
