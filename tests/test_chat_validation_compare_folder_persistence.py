"""Tests for unified pre-send validation, Compare Mode payload parity,
Compare Mode status/toggle UI, backend pc_control_mode suppression,
and folder chat persistence when Temporary Chat by Default is enabled.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "desktop" / "ui" / "app.js"
INDEX_HTML_PATH = REPO_ROOT / "desktop" / "ui" / "index.html"


def _extract_js_function(source: str, fn_name: str) -> str:
    """Extract a top-level JS function (sync or async) by brace matching."""
    for prefix in (f"async function {fn_name}(", f"function {fn_name}("):
        idx = source.find(prefix)
        if idx != -1:
            break
    else:
        raise AssertionError(f"Function {fn_name!r} not found in desktop/ui/app.js")

    paren_start = source.find("(", idx)
    if paren_start == -1:
        raise AssertionError(f"Parameter list not found for {fn_name!r}")
    p_depth = 0
    i = paren_start
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == "(":
            p_depth += 1
        elif ch == ")":
            p_depth -= 1
            if p_depth == 0:
                break
        i += 1
    brace_start = source.find("{", i + 1)
    if brace_start == -1:
        raise AssertionError(f"Opening brace not found for {fn_name!r}")

    depth = 0
    in_str: str | None = None
    escape = False
    i = brace_start
    while i < n:
        ch = source[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'", "`"):
                in_str = ch
            elif ch == "/" and i + 1 < n and source[i + 1] == "/":
                nl = source.find("\n", i + 2)
                if nl == -1:
                    break
                i = nl
            elif ch == "/" and i + 1 < n and source[i + 1] == "*":
                end_c = source.find("*/", i + 2)
                if end_c == -1:
                    break
                i = end_c + 1
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return source[idx : i + 1]
        i += 1
    raise AssertionError(f"Unbalanced braces for {fn_name!r}")


def _run_node_script(js_code: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        raise unittest.SkipTest("node binary not available")

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".cjs",
        encoding="utf-8",
        delete=False,
    ) as tmp:
        tmp.write(js_code)
        tmp_path = tmp.name

    try:
        proc = subprocess.run(
            [node_bin, tmp_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if proc.returncode != 0:
        raise AssertionError(
            f"Node test script failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout)


class TestPreSendValidationAndCompareParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app_src = read_all_ui_modules_source()
        cls.index_html = INDEX_HTML_PATH.read_text(encoding="utf-8")

    def test_index_html_has_compare_status_bar_and_validation_banner_above_chat_form(
        self,
    ) -> None:
        compare_idx = self.index_html.find('id="composer-compare-status-bar"')
        banner_idx = self.index_html.find('id="composer-validation-banner"')
        form_idx = self.index_html.find('<form id="chat-form"')
        self.assertGreater(compare_idx, 0)
        self.assertGreater(banner_idx, compare_idx)
        self.assertGreater(form_idx, banner_idx)
        self.assertIn('id="btn-composer-validation-action"', self.index_html)
        self.assertIn('id="btn-composer-validation-dismiss"', self.index_html)

    def test_submit_handler_runs_validateBeforeChatSubmit_before_mutating_state(
        self,
    ) -> None:
        idx_submit = self.app_src.find('chatForm.addEventListener("submit"')
        self.assertGreater(idx_submit, 0)
        idx_team = self.app_src.find("const isTeam = false;", idx_submit)
        self.assertGreater(idx_team, idx_submit)
        window = self.app_src[idx_team : idx_team + 3500]
        val_pos = window.find("validateBeforeChatSubmit")
        clear_input_pos = window.find('chatInput.value = ""')
        filter_att_pos = window.find("currentChatAttachments.filter(")
        append_user_pos = window.find("appendUserMessage(")
        push_msg_pos = window.find("currentSession.messages.push(userMsgRecord)")
        self.assertGreater(val_pos, 0)
        self.assertLess(val_pos, clear_input_pos)
        self.assertLess(val_pos, filter_att_pos)
        self.assertLess(val_pos, append_user_pos)
        self.assertLess(val_pos, push_msg_pos)

    def test_pre_send_validation_and_recovery_buttons_and_xss_negative_control(
        self,
    ) -> None:
        fns = "\n\n".join(
            [
                _extract_js_function(self.app_src, name)
                for name in (
                    "clearComposerValidationBanner",
                    "showComposerValidationBanner",
                    "validateBeforeChatSubmit",
                    "ensureStructuredOutputValidBeforeSend",
                    "renderStructuredOutputValidationStatus",
                )
            ]
        )
        script = f"""
const assert = require("assert");

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add(c) {{ set.add(c); }},
    remove(c) {{ set.delete(c); }},
    contains(c) {{ return set.has(c); }},
    toggle(c, force) {{
      if (force === undefined) {{
        if (set.has(c)) {{ set.delete(c); return false; }}
        set.add(c); return true;
      }}
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
  }};
}}

function makeEl(id, initialClasses = []) {{
  const attrs = {{}};
  const listeners = {{}};
  return {{
    id,
    classList: makeClassList(initialClasses),
    textContent: "",
    innerHTML: "",
    focused: false,
    dataset: {{}},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    removeAttribute(k) {{ delete attrs[k]; }},
    addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
    click() {{ (listeners.click || []).forEach((fn) => fn({{ preventDefault() {{}} }})); }},
    focus() {{ this.focused = true; }},
  }};
}}

const elements = {{
  "composer-validation-banner": makeEl("composer-validation-banner", ["hidden"]),
  "composer-validation-banner-text": makeEl("composer-validation-banner-text"),
  "btn-composer-validation-action": makeEl("btn-composer-validation-action", ["hidden"]),
  "btn-composer-validation-dismiss": makeEl("btn-composer-validation-dismiss"),
  "chat-param-schema-editor": makeEl("chat-param-schema-editor"),
  "chat-param-schema-status": makeEl("chat-param-schema-status"),
  "chat-param-schema-status-text": makeEl("chat-param-schema-status-text"),
}};
const document = {{ getElementById(id) {{ return elements[id] || null; }} }};

const COMPARE_MIN_MODELS = 2;
const COMPARE_MAX_MODELS = 4;
let compareMode = true;
let compareModels = ["llama3.2:3b"];
let _activeComposerValidationCode = "";
let _activeComposerValidationAction = null;
const uiState = {{
  get compareMode() {{ return compareMode; }},
  set compareMode(v) {{ compareMode = v; }},
  get compareModels() {{ return compareModels; }},
  set compareModels(v) {{ compareModels = v; }},
  get _activeComposerValidationCode() {{ return _activeComposerValidationCode; }},
  set _activeComposerValidationCode(v) {{ _activeComposerValidationCode = v; }},
  get _activeComposerValidationAction() {{ return _activeComposerValidationAction; }},
  set _activeComposerValidationAction(v) {{ _activeComposerValidationAction = v; }},
}};
let modelMenuOpened = 0;
let inspectorOpened = 0;
let activeParams = {{
  structured_output: {{ enabled: false, mode: "json_schema", schema_text: "" }},
}};

function normalizeChatInferenceParams(p) {{ return p || activeParams; }}
function getActiveSessionInferenceParams() {{ return activeParams; }}
function validateStructuredOutputSchema(text) {{
  try {{
    JSON.parse(text);
    return {{ valid: true, message: "Valid JSON Schema" }};
  }} catch (err) {{
    return {{ valid: false, message: "<img src=x onerror=alert(1)> " + err.message }};
  }}
}}
function openCustomModelMenu() {{ modelMenuOpened += 1; }}
function setParamsInspectorOpen(v) {{ if (v) inspectorOpened += 1; }}
function showToast() {{}}

{fns}

// 1. Compare Mode with < 2 models fails validation and keeps draft/attachments untouched
const chatInput = {{ value: "Keep this drafted prompt" }};
const currentChatAttachments = [{{ name: "photo.png", image_base64: "data:image/png;base64,AAA" }}];
const sessionMessages = [];
const resCompare = validateBeforeChatSubmit({{ isTeam: false }});
assert.strictEqual(resCompare.ok, false);
assert.strictEqual(resCompare.code, "compare_min_models");
assert.strictEqual(chatInput.value, "Keep this drafted prompt");
assert.strictEqual(currentChatAttachments.length, 1);
assert.strictEqual(sessionMessages.length, 0);
assert.strictEqual(elements["composer-validation-banner"].classList.contains("hidden"), false);
assert.strictEqual(elements["btn-composer-validation-action"].textContent, "Select Models");
elements["btn-composer-validation-action"].click();
assert.strictEqual(modelMenuOpened, 1);

// Dismiss works
elements["btn-composer-validation-dismiss"].click();
assert.strictEqual(elements["composer-validation-banner"].classList.contains("hidden"), true);

// 2. Invalid JSON Schema in Compare Mode (with 2 models) fails validation & XSS is neutralized
compareModels = ["llama3.2:3b", "qwen2.5:7b"];
activeParams = {{
  structured_output: {{ enabled: true, mode: "json_schema", schema_text: "{{invalid json" }},
}};
const resSchema = validateBeforeChatSubmit({{ isTeam: false }});
assert.strictEqual(resSchema.ok, false);
assert.strictEqual(resSchema.code, "structured_output_invalid");
assert.strictEqual(elements["composer-validation-banner"].classList.contains("hidden"), false);
assert.strictEqual(elements["btn-composer-validation-action"].textContent, "Fix JSON Schema");
// textContent-only rendering (innerHTML never touched)
assert.strictEqual(elements["composer-validation-banner-text"].innerHTML, "");
assert.ok(elements["composer-validation-banner-text"].textContent.includes("<img src=x onerror=alert(1)>"));
elements["btn-composer-validation-action"].click();
assert.strictEqual(inspectorOpened, 1);
assert.strictEqual(elements["chat-param-schema-editor"].focused, true);

// 3. Valid schema clears banner
activeParams = {{
  structured_output: {{ enabled: true, mode: "json_schema", schema_text: '{{"type":"object"}}' }},
}};
const resOk = validateBeforeChatSubmit({{ isTeam: false }});
assert.strictEqual(resOk.ok, true);
assert.strictEqual(elements["composer-validation-banner"].classList.contains("hidden"), true);

console.log(JSON.stringify({{ ok: true }}));
"""
        out = _run_node_script(script)
        self.assertTrue(out["ok"])

    def test_compare_dispatch_and_retry_payload_parity_and_status_bar_ui(self) -> None:
        fns = "\n\n".join(
            [
                _extract_js_function(self.app_src, name)
                for name in (
                    "_getCompareColumnDom",
                    "clearComposerValidationBanner",
                    "buildChatSubmitPayload",
                    "syncCompareModeOptionsAndStatusBar",
                    "syncCompareModeUi",
                    "dispatchCompareChatRequest",
                    "retryCompareColumn",
                )
            ]
        )
        script = f"""
const assert = require("assert");

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add(c) {{ set.add(c); }},
    remove(c) {{ set.delete(c); }},
    contains(c) {{ return set.has(c); }},
    toggle(c, force) {{
      if (force === undefined) {{
        if (set.has(c)) {{ set.delete(c); return false; }}
        set.add(c); return true;
      }}
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
  }};
}}

function makeEl(id, extra = {{}}) {{
  const attrs = {{}};
  const children = [];
  return {{
    id,
    classList: makeClassList(extra.classes || []),
    dataset: {{}},
    children,
    _textContent: "",
    get textContent() {{ return this._textContent; }},
    set textContent(v) {{ this._textContent = String(v); if (v === "") this.children.length = 0; }},
    checked: Boolean(extra.checked),
    disabled: false,
    value: extra.value || "",
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    removeAttribute(k) {{ delete attrs[k]; }},
    appendChild(child) {{ children.push(child); return child; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
  }};
}}

const elements = {{
  "chk-deep-think-mode": makeEl("chk-deep-think-mode", {{ checked: true }}),
  "chk-chat-council-mode": makeEl("chk-chat-council-mode", {{ checked: true }}),
  "chk-pc-control-mode": makeEl("chk-pc-control-mode", {{ checked: true }}),
  "label-chat-council-mode": makeEl("label-chat-council-mode"),
  "label-pc-control-mode": makeEl("label-pc-control-mode"),
  "select-openui-mode": makeEl("select-openui-mode", {{ value: "interactive" }}),
  "btn-compare-mode-toggle": makeEl("btn-compare-mode-toggle"),
  "compare-mode-toggle-label": makeEl("compare-mode-toggle-label"),
  "composer-compare-status-bar": makeEl("composer-compare-status-bar", {{ classes: ["hidden"] }}),
  "composer-compare-status-label": makeEl("composer-compare-status-label"),
  "composer-compare-status-chips": makeEl("composer-compare-status-chips"),
  "composer-validation-banner": makeEl("composer-validation-banner", {{ classes: ["hidden"] }}),
}};
elements["label-chat-council-mode"].setAttribute("title", "Default council title");
elements["label-pc-control-mode"].setAttribute("title", "Default PC control title");

const document = {{
  getElementById(id) {{ return elements[id] || null; }},
  createElement(tag) {{ return makeEl(tag); }},
}};
const localStorage = {{ getItem() {{ return "auto"; }} }};

const API_BASE = "http://127.0.0.1:8765";
const COMPARE_MIN_MODELS = 2;
const COMPARE_MAX_MODELS = 4;
let compareMode = true;
let compareModels = ["llama3.2:3b", "qwen2.5:7b"];
let activeSessionId = "session_cmp_1";
let activeModel = "llama3.2:3b";
let activeProjectPath = "/tmp/proj";
let activeRagCollectionIds = ["col_1"];
let activePresetId = "preset_analyst";
let _activeComposerValidationCode = "";
let _activeComposerValidationAction = null;
const DEFAULT_CHAT_INFERENCE_PARAMS = {{ temperature: 0.3, top_p: 0.9, max_tokens: null }};
const chatSessions = [{{ id: "session_cmp_1", messages: [] }}];
const chatHistory = [];
const activeDagState = {{ activeTopicId: "topic_1" }};
const activeChatJobs = new Map();
const uiState = {{
  get compareMode() {{ return compareMode; }},
  set compareMode(v) {{ compareMode = v; }},
  get compareModels() {{ return compareModels; }},
  set compareModels(v) {{ compareModels = v; }},
  get activeSessionId() {{ return activeSessionId; }},
  set activeSessionId(v) {{ activeSessionId = v; }},
  get activeModel() {{ return activeModel; }},
  set activeModel(v) {{ activeModel = v; }},
  get activeProjectPath() {{ return activeProjectPath; }},
  set activeProjectPath(v) {{ activeProjectPath = v; }},
  get activeRagCollectionIds() {{ return activeRagCollectionIds; }},
  set activeRagCollectionIds(v) {{ activeRagCollectionIds = v; }},
  get activePresetId() {{ return activePresetId; }},
  set activePresetId(v) {{ activePresetId = v; }},
  get _activeComposerValidationCode() {{ return _activeComposerValidationCode; }},
  set _activeComposerValidationCode(v) {{ _activeComposerValidationCode = v; }},
  get _activeComposerValidationAction() {{ return _activeComposerValidationAction; }},
  set _activeComposerValidationAction(v) {{ _activeComposerValidationAction = v; }},
  chatSessions,
  chatHistory,
  activeDagState,
  activeChatJobs,
}};
const messagesList = makeEl("messages-list");

let mockPresetObj = {{
  id: "preset_analyst",
  name: "Analyst",
  temperature: 0.15,
  top_p: 0.85,
  max_tokens: 1024,
  reasoning_effort: "low",
}};
let mockSessionInferenceParams = {{
  temperature: 0.3,
  top_p: 0.9,
  max_tokens: null,
  num_ctx: 8192,
  reasoning_effort: "auto",
  custom_system_prompt: "Be concise.",
  structured_output: {{ enabled: true, mode: "json_object" }},
  response_format: {{ type: "json_object" }},
}};
function getActivePresetObject() {{
  return mockPresetObj;
}}
function getActiveSessionInferenceParams() {{
  return {{ ...mockSessionInferenceParams }};
}}
function isTemporarySession() {{ return false; }}
function buildCleanHistoryFromMessages() {{ return []; }}
function createCompareTurnCardElement(cfg) {{
  const el = makeEl(cfg.cardId);
  el._compareState = {{
    ...cfg,
    columns: cfg.columns.map((c) => ({{ ...c }})),
  }};
  return el;
}}
function _applyCompareColumnUiState() {{}}
function syncSendButtonForActiveSession() {{}}
function renderChatHistorySidebar() {{}}
function showToast() {{}}
async function streamCompareColumnJob() {{}}

const postedPayloads = [];
async function fetch(url, opts) {{
  const body = JSON.parse(opts.body);
  postedPayloads.push({{ url, body }});
  if (Array.isArray(body.models)) {{
    return {{
      ok: true,
      json: async () => ({{
        success: true,
        compare_group_id: "cmp_grp_1",
        user_turn_id: "turn_u_1",
        topic_id: "topic_1",
        tasks: body.models.map((m, i) => ({{ task_id: "task_" + i, model: m, queued: false }})),
      }}),
    }};
  }}
  return {{
    ok: true,
    json: async () => ({{ success: true, task_id: "retry_task_1" }}),
  }};
}}

{fns}

(async () => {{
  // 1. Compare Mode UI disables incompatible toggles and renders forwarded/paused chips
  syncCompareModeUi();
  assert.strictEqual(elements["chk-chat-council-mode"].disabled, true);
  assert.strictEqual(elements["chk-pc-control-mode"].disabled, true);
  assert.strictEqual(elements["label-chat-council-mode"].classList.contains("is-compare-paused"), true);
  assert.strictEqual(elements["label-pc-control-mode"].classList.contains("is-compare-paused"), true);
  assert.strictEqual(elements["composer-compare-status-bar"].classList.contains("hidden"), false);
  const chipTexts = elements["composer-compare-status-chips"].children.map((c) => c.textContent);
  assert.ok(chipTexts.some((t) => t.includes("Deep Think") && t.includes("Forwarded")));
  assert.ok(chipTexts.some((t) => t.includes("Structured Output") && t.includes("Forwarded")));
  assert.ok(chipTexts.some((t) => t.includes("Preset: Analyst") && t.includes("Forwarded")));
  assert.ok(chipTexts.some((t) => t.includes("Model Council") && t.includes("Paused")));
  assert.ok(chipTexts.some((t) => t.includes("PC Control") && t.includes("Paused")));

  // 2. Initial compare send forwards preset_id + overrides, reasoning_effort preset fallback, response_format, is_deep_think, forces council/pc false
  await dispatchCompareChatRequest("Compare these", [{{ name: "doc.txt" }}], {{ role: "user", text: "Compare these" }});
  assert.strictEqual(postedPayloads.length, 1);
  const initial = postedPayloads[0].body;
  assert.strictEqual(initial.preset_id, "preset_analyst");
  assert.strictEqual(initial.temperature, 0.15);
  assert.strictEqual(initial.top_p, 0.85);
  assert.strictEqual(initial.max_tokens, 1024);
  assert.strictEqual(initial.reasoning_effort, "low");
  assert.deepStrictEqual(initial.response_format, {{ type: "json_object" }});
  assert.strictEqual(initial.is_deep_think, true);
  assert.strictEqual(initial.is_council_mode, false);
  assert.strictEqual(initial.pc_control_mode, false);

  // 3. Column retry also forwards preset_id + overrides, reasoning_effort preset fallback, response_format, is_deep_think, forces council/pc false
  const cardEl = messagesList.children[0];
  await retryCompareColumn(cardEl, 1);
  assert.strictEqual(postedPayloads.length, 2);
  const retry = postedPayloads[1].body;
  assert.strictEqual(retry.model, "qwen2.5:7b");
  assert.strictEqual(retry.preset_id, "preset_analyst");
  assert.strictEqual(retry.temperature, 0.15);
  assert.strictEqual(retry.top_p, 0.85);
  assert.strictEqual(retry.max_tokens, 1024);
  assert.strictEqual(retry.reasoning_effort, "low");
  assert.deepStrictEqual(retry.response_format, {{ type: "json_object" }});
  assert.strictEqual(retry.is_deep_think, true);
  assert.strictEqual(retry.is_council_mode, false);
  assert.strictEqual(retry.pc_control_mode, false);
  assert.strictEqual(retry.parent_turn_id, "turn_u_1");
  assert.strictEqual(retry.compare_group_id, "cmp_grp_1");
  assert.strictEqual(retry.regenerate, true);

  // 3b. Explicit session reasoning_effort overrides preset value on initial compare send and column retry
  mockSessionInferenceParams.reasoning_effort = "high";
  await dispatchCompareChatRequest("Override high", [], {{ role: "user", text: "Override high" }});
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "high");
  const overrideHighCard = messagesList.children[messagesList.children.length - 1];
  await retryCompareColumn(overrideHighCard, 0);
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "high");

  mockSessionInferenceParams.reasoning_effort = "off";
  await dispatchCompareChatRequest("Override off", [], {{ role: "user", text: "Override off" }});
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "off");
  const overrideOffCard = messagesList.children[messagesList.children.length - 1];
  await retryCompareColumn(overrideOffCard, 1);
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "off");

  // 3c. Explicit reasoning_effort without active preset forwards normalized value on initial send and retry
  activePresetId = "";
  mockPresetObj = null;
  mockSessionInferenceParams.reasoning_effort = "  Medium ";
  await dispatchCompareChatRequest("Explicit medium", [], {{ role: "user", text: "Explicit medium" }});
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "medium");
  const explicitMedCard = messagesList.children[messagesList.children.length - 1];
  await retryCompareColumn(explicitMedCard, 0);
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "medium");

  // 3d. Invalid reasoning_effort values normalize to "auto" on initial send and column retry
  mockSessionInferenceParams.reasoning_effort = "turbo-max";
  await dispatchCompareChatRequest("Invalid effort", [], {{ role: "user", text: "Invalid effort" }});
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "auto");
  const invalidCard = messagesList.children[messagesList.children.length - 1];
  await retryCompareColumn(invalidCard, 1);
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "auto");

  activePresetId = "preset_analyst";
  mockPresetObj = {{
    id: "preset_analyst",
    name: "Analyst",
    temperature: 0.15,
    top_p: 0.85,
    max_tokens: 1024,
    reasoning_effort: "invalid-preset-effort",
  }};
  mockSessionInferenceParams.reasoning_effort = "not-valid";
  await dispatchCompareChatRequest("Invalid both", [], {{ role: "user", text: "Invalid both" }});
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "auto");
  const invalidBothCard = messagesList.children[messagesList.children.length - 1];
  await retryCompareColumn(invalidBothCard, 0);
  assert.strictEqual(postedPayloads[postedPayloads.length - 1].body.reasoning_effort, "auto");

  // 4. Exiting Compare Mode re-enables toggles and restores default titles
  compareMode = false;
  syncCompareModeUi();
  assert.strictEqual(elements["chk-chat-council-mode"].disabled, false);
  assert.strictEqual(elements["chk-pc-control-mode"].disabled, false);
  assert.strictEqual(elements["label-chat-council-mode"].getAttribute("title"), "Default council title");
  assert.strictEqual(elements["label-pc-control-mode"].getAttribute("title"), "Default PC control title");
  assert.strictEqual(elements["composer-compare-status-bar"].classList.contains("hidden"), true);

  console.log(JSON.stringify({{ ok: true }}));
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        out = _run_node_script(script)
        self.assertTrue(out["ok"])

    def test_folder_chat_persists_when_temporary_chat_default_is_enabled(self) -> None:
        fns = "\n\n".join(
            [
                _extract_js_function(self.app_src, name)
                for name in (
                    "createNewChatSession",
                    "createNewChatSessionInFolder",
                )
            ]
        )
        script = f"""
const assert = require("assert");

let activeSessionId = null;
let chatSessions = [];
let chatHistory = [];
function __set_activeSessionId(v) {{ activeSessionId = v; return v; }}
function __set_chatSessions(v) {{ chatSessions = v; return v; }}
function __set_chatHistory(v) {{ chatHistory = v; return v; }}
const uiState = {{
  get activeSessionId() {{ return activeSessionId; }},
  set activeSessionId(v) {{ activeSessionId = v; }},
  get chatSessions() {{ return chatSessions; }},
  set chatSessions(v) {{ chatSessions = v; }},
  get chatHistory() {{ return chatHistory; }},
  set chatHistory(v) {{ chatHistory = v; }},
}};
const savedSessionIds = [];
let sidebarRendered = 0;

const messagesList = {{
  setAttribute() {{}},
  innerHTML: "",
  querySelectorAll() {{ return []; }},
}};
const chatInput = {{ value: "" }};
const currentChatTitle = {{ textContent: "" }};
const window = {{}};
const document = {{ getElementById() {{ return null; }} }};
const chatHistoryStore = {{ saveFolder() {{}} }};
const folderObj = {{ id: "folder_work", name: "Work", isExpanded: false }};

function isTemporaryChatDefaultEnabled() {{ return true; }}
function isTemporarySession(id) {{
  const s = chatSessions.find((x) => x.id === id);
  return Boolean(s && s.ephemeral);
}}
function getFolderById(id) {{ return id === folderObj.id ? folderObj : null; }}
function getEffectiveFolderDefaults() {{ return {{}}; }}
function saveChatSessions(id) {{
  const s = chatSessions.find((x) => x.id === id);
  if (s && !s.ephemeral) savedSessionIds.push(id);
}}
function renderChatHistorySidebar() {{ sidebarRendered += 1; }}
function syncTemporaryChatBanner() {{}}
function renderWelcomeMessage() {{}}
function syncSendButtonForActiveSession() {{}}
function syncActiveChatHeaderTitle() {{}}
function syncChatContextBar() {{}}
function resetActiveDagState() {{}}
function syncTemporaryChatUi() {{}}
function renderBranchesDrawer() {{}}
function setChatDraft() {{}}

{fns}

// 1. Folder chat overrides Temporary Chat by Default -> ephemeral: false, persisted, visible
const folderChat = createNewChatSessionInFolder("folder_work", true);
assert.ok(folderChat);
assert.strictEqual(folderChat.ephemeral, false);
assert.strictEqual(folderChat.folderId, "folder_work");
assert.ok(folderChat.id.startsWith("session_"));
assert.ok(savedSessionIds.includes(folderChat.id));
assert.ok(sidebarRendered >= 1);

// 2. Standalone chat outside folder still honors Temporary Chat by Default -> ephemeral: true
createNewChatSession(false);
const standaloneChat = chatSessions.find((s) => s.id === activeSessionId);
assert.ok(standaloneChat);
assert.strictEqual(standaloneChat.ephemeral, true);
assert.ok(standaloneChat.id.startsWith("temp_session_"));
assert.ok(!savedSessionIds.includes(standaloneChat.id));

console.log(JSON.stringify({{ ok: true }}));
"""
        out = _run_node_script(script)
        self.assertTrue(out["ok"])


class TestBackendComparePcControlGuard(unittest.TestCase):
    def test_compare_submit_forces_pc_control_and_council_false_while_forwarding_settings(
        self,
    ) -> None:
        from desktop import bridge_server
        from desktop.bridge.controllers import chat as chat_controller

        captured_bodies: list[dict] = []
        done_event = threading.Event()
        sent_responses: list[tuple[int, dict]] = []

        class _FakeHandler:
            def _send_json(self, data: dict, status: int = 200) -> None:
                sent_responses.append((status, data))

        def _fake_execute_chat_pipeline_sync(
            body: dict, task_id: str | None = None
        ) -> dict:
            captured_bodies.append(dict(body))
            if len(captured_bodies) >= 2:
                done_event.set()
            return {
                "success": True,
                "response": f"reply from {body.get('model')}",
                "model": body.get("model"),
            }

        handler = _FakeHandler()
        body = {
            "prompt": "Compare models",
            "models": ["llama3.2:3b", "qwen2.5:7b"],
            "session_id": "sess_cmp_guard",
            "ephemeral": True,
            "is_council_mode": True,
            "pc_control_mode": True,
            "is_deep_think": True,
            "preset_id": "preset_analyst",
            "response_format": {"type": "json_object"},
        }

        with (
            mock.patch.object(
                chat_controller,
                "execute_chat_pipeline_sync",
                side_effect=_fake_execute_chat_pipeline_sync,
            ),
            mock.patch.object(
                bridge_server, "is_cloud_model", side_effect=lambda _m: True
            ),
            mock.patch.object(
                bridge_server._chat_job_manager, "register_job", return_value=None
            ),
            mock.patch.object(
                bridge_server._chat_job_manager, "is_job_aborted", return_value=False
            ),
            mock.patch.object(
                bridge_server._chat_job_manager, "update_job", return_value=None
            ),
            mock.patch.object(
                bridge_server._chat_job_manager, "emit_event", return_value=None
            ),
        ):
            chat_controller.handle_chat_compare_submit(
                handler, body, ["llama3.2:3b", "qwen2.5:7b"]
            )
            self.assertTrue(
                done_event.wait(timeout=5.0),
                "Compare worker threads did not finish within 5s",
            )

        self.assertEqual(len(sent_responses), 1)
        status, resp = sent_responses[0]
        self.assertEqual(status, 200)
        self.assertTrue(resp["success"])
        self.assertEqual(len(captured_bodies), 2)
        for worker_body in captured_bodies:
            self.assertIs(worker_body["is_council_mode"], False)
            self.assertIs(worker_body["pc_control_mode"], False)
            self.assertIs(worker_body["is_deep_think"], True)
            self.assertEqual(worker_body["preset_id"], "preset_analyst")
            self.assertEqual(worker_body["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()
