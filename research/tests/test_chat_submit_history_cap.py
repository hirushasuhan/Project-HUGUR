"""Regression and benchmark-parity tests for persisted DAG history omission,
fallback history capping, and 4xx non-fallback handling in desktop/ui/app.js.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS_PATH = get_combined_ui_js_path()
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB (_MAX_REQUEST_BODY)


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
    n = len(source)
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
    """Write JS test script to a temp .cjs file and execute with Node."""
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


def _build_harness_preamble(app_src: str) -> str:
    """Build a self-contained Node.js vm preamble containing the real app.js functions."""
    fn_is_err = _extract_js_function(app_src, "isErrorAssistantRecord")
    fn_active_ver = _extract_js_function(app_src, "getActiveAssistantVersion")
    fn_clean = _extract_js_function(app_src, "buildCleanHistoryFromMessages")
    fn_has_dag = _extract_js_function(app_src, "hasPersistedBackendDagContext")
    fn_dispatch = _extract_js_function(app_src, "dispatchChatRequest")
    fn_regen = _extract_js_function(app_src, "regenerateAssistantMessage")
    fn_edit = _extract_js_function(app_src, "executeEditAndRegenerate")

    return f"""
const assert = require("assert");

// Shared mutable state mirroring desktop/ui/app.js globals
const API_BASE = "http://127.0.0.1:8765";
const activeChatJobs = new Map();
const MAX_FALLBACK_CHAT_HISTORY_MESSAGES = 20;
let activeSessionId = "sess_1";
let activeModel = "llama3.2:3b";
let activePresetId = null;
let activeProjectPath = "";
let activeRagCollectionIds = [];
let chatSessions = [];
let chatHistory = [];
let lastSentPrompt = "";
function __set_lastSentPrompt(v) {{ lastSentPrompt = v; return v; }}
function __set_chatHistory(v) {{ chatHistory = v; return v; }}
function __set_chatSessions(v) {{ chatSessions = v; return v; }}
function __set_activeSessionId(v) {{ activeSessionId = v; return v; }}
let activeDagState = {{
  sessionId: null,
  activeTopicId: null,
  branches: [],
  activePath: [],
}};

const fetchCalls = [];
let fetchImpl = async () => ({{ ok: true, status: 200, json: async () => ({{ success: true, task_id: "task_1" }}) }});
async function fetch(url, opts) {{
  fetchCalls.push({{ url, opts, body: opts && opts.body ? String(opts.body) : "" }});
  return fetchImpl(url, opts);
}}

const errorDisplayCalls = [];
const savedErrorRecords = [];
const streamedTasks = [];
let stopCalled = 0;

global.window = {{}};
const window = global.window;
const localStorage = {{
  _store: {{}},
  getItem(k) {{ return this._store[k] ?? null; }},
  setItem(k, v) {{ this._store[k] = String(v); }},
}};
const document = {{
  getElementById() {{ return null; }},
}};
const messagesList = null;
const chatInput = {{ focus() {{}} }};

function syncSendButtonForActiveSession() {{}}
function renderChatHistorySidebar() {{}}
function refreshMemoryOptimizerPill() {{}}
function getActiveSessionInferenceParams() {{
  return {{
    temperature: null,
    top_p: null,
    max_tokens: null,
    num_ctx: null,
    custom_system_prompt: "",
    response_format: null,
  }};
}}
// Structured Output validation is covered by its own feature tests. These
// history tests supply a valid, disabled format so submission reaches fetch.
function ensureStructuredOutputValidBeforeSend() {{ return {{ ok: true }}; }}
function isSessionGenerating() {{ return false; }}
function stopCurrentChatGeneration() {{ stopCalled += 1; }}
function appendAssistantPlaceholder() {{}}
function renderAttachmentsHtml() {{ return ""; }}
function escapeHtml(s) {{ return String(s || ""); }}
function bindUserMessageActions() {{}}
function hydrateAttachmentThumbnailsInContainer() {{}}
function finalizeAbortedChatJob() {{}}
async function streamChatJobUntilComplete(taskId) {{ streamedTasks.push(taskId); }}
function extractTurnMetaFromDagPath() {{ return null; }}
function generateChatMessageId(prefix) {{ return `${{prefix}}_1`; }}
function createErrorAssistantRecord(errText, promptToSend, targetMsgId) {{
  const rec = {{ id: targetMsgId || "err_1", role: "assistant", status: "error", errorText: errText, userPrompt: promptToSend }};
  savedErrorRecords.push(rec);
  return rec;
}}
function saveTurnToSessionById(_sid, _u, assistantRec) {{ return assistantRec; }}
function rebuildChatHistoryFromSession() {{}}
function renderAssistantSessionRecord() {{}}
function loadProjectFiles() {{}}
function applyDagTreeToUi() {{}}
function patchMessageNodeTurnMeta() {{}}
function renderBranchesDrawer() {{}}
function updateAssistantError(botMsgId, errText, promptToSend, opts) {{
  errorDisplayCalls.push({{ botMsgId, errText, promptToSend, opts }});
}}
function regeneratePrompt() {{ throw new Error("unexpected fallback to regeneratePrompt"); }}

{fn_is_err}
{fn_active_ver}
{fn_clean}
{fn_has_dag}
{fn_dispatch}
{fn_regen}
{fn_edit}
"""


class TestChatSubmitHistoryCap(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app_src = read_desktop_ui_js()
        cls.preamble = _build_harness_preamble(cls.app_src)

    def test_persisted_dag_and_explicit_selectors_omit_history(self) -> None:
        script = (
            self.preamble
            + """
(async () => {
  // 1. Persisted DAG session (activePath populated)
  activeSessionId = "sess_persisted";
  activeDagState = {
    sessionId: "sess_persisted",
    activeTopicId: "topic_main",
    branches: [{ topic_id: "topic_main", status: "active" }],
    activePath: Array.from({ length: 60 }, (_, i) => ({
      turn_id: `t_${i}`,
      role: i % 2 === 0 ? "user" : "assistant",
      content: `Turn ${i} content`,
    })),
  };
  chatSessions = [{
    id: "sess_persisted",
    messages: Array.from({ length: 60 }, (_, i) => ({
      role: i % 2 === 0 ? "user" : "assistant",
      text: `Turn ${i} content`,
    })),
  }];
  fetchCalls.length = 0;
  await dispatchChatRequest("Next question", "bot_1", [], null, false);
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, `${API_BASE}/api/chat/submit`);
  const payload1 = JSON.parse(fetchCalls[0].body);
  assert.strictEqual("history" in payload1, false, "Persisted DAG session must omit history");
  assert.strictEqual(payload1.session_id, "sess_persisted");

  // 2. Persisted DAG session with branches populated even if activePath is empty
  activeDagState = {
    sessionId: "sess_persisted",
    activeTopicId: "topic_main",
    branches: [{ topic_id: "topic_main", status: "active" }],
    activePath: [],
  };
  fetchCalls.length = 0;
  await dispatchChatRequest("Branch question", "bot_2", [], null, false);
  const payload2 = JSON.parse(fetchCalls[0].body);
  assert.strictEqual("history" in payload2, false, "Session with persisted branches must omit history");

  // 3. Explicit topicId selector omits history even when activeDagState is empty
  activeDagState = { sessionId: null, activeTopicId: null, branches: [], activePath: [] };
  fetchCalls.length = 0;
  await dispatchChatRequest("Explicit topic", "bot_3", [], null, false, { topicId: "topic_42" });
  const payload3 = JSON.parse(fetchCalls[0].body);
  assert.strictEqual("history" in payload3, false, "Explicit topicId must omit history");
  assert.strictEqual(payload3.topic_id, "topic_42");

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => { console.error(err); process.exit(1); });
"""
        )
        res = _run_node_script(script)
        self.assertTrue(res["ok"])

    def test_unpersisted_legacy_session_caps_fallback_history_at_20_messages(
        self,
    ) -> None:
        script = (
            self.preamble
            + """
(async () => {
  // Legacy localStorage session not yet stored on disk
  activeSessionId = "sess_legacy";
  activeDagState = { sessionId: "sess_legacy", activeTopicId: null, branches: [], activePath: [] };
  const msgs = Array.from({ length: 80 }, (_, i) => ({
    role: i % 2 === 0 ? "user" : "assistant",
    text: `Legacy message #${i}`,
  }));
  const userRec = { role: "user", text: "Current prompt" };
  msgs.push(userRec);
  chatSessions = [{ id: "sess_legacy", messages: msgs }];

  fetchCalls.length = 0;
  await dispatchChatRequest("Current prompt", "bot_legacy", [], userRec, false);
  assert.strictEqual(fetchCalls.length, 1);
  const payload = JSON.parse(fetchCalls[0].body);
  assert.strictEqual(Array.isArray(payload.history), true, "Unpersisted session must include fallback history");
  assert.strictEqual(payload.history.length, 20, "Fallback history must be capped at 20 messages");
  assert.strictEqual(payload.history[0].content, "Legacy message #60");
  assert.strictEqual(payload.history[19].content, "Legacy message #79");

  // Also check mismatched activeDagState.sessionId falls back safely with 20-message cap
  activeDagState = {
    sessionId: "sess_other",
    activeTopicId: "topic_other",
    branches: [{ topic_id: "topic_other" }],
    activePath: [{ turn_id: "other_1", role: "user", content: "Other" }],
  };
  fetchCalls.length = 0;
  await dispatchChatRequest("Current prompt 2", "bot_legacy_2", [], userRec, false);
  const payload2 = JSON.parse(fetchCalls[0].body);
  assert.strictEqual(payload2.history.length, 20);

  // Local UI session messages array must remain completely intact (all 81 records)
  assert.strictEqual(chatSessions[0].messages.length, 81);

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => { console.error(err); process.exit(1); });
"""
        )
        res = _run_node_script(script)
        self.assertTrue(res["ok"])

    def test_regenerate_and_edit_branch_omit_history_and_preserve_local_state(
        self,
    ) -> None:
        script = (
            self.preamble
            + """
(async () => {
  activeSessionId = "sess_dag";
  activeDagState = {
    sessionId: "sess_dag",
    activeTopicId: "topic_code",
    branches: [{ topic_id: "topic_code", status: "active" }],
    activePath: Array.from({ length: 50 }, (_, i) => ({
      turn_id: `turn_${i}`,
      role: i % 2 === 0 ? "user" : "assistant",
      content: `Message ${i}`,
    })),
  };

  // 1. regenerateAssistantMessage
  const mockAssistantEl = {
    id: "amsg_49",
    dataset: { sessionMsgId: "amsg_49" },
    nextElementSibling: null,
    getAttribute(name) {
      if (name === "data-parent-turn-id") return "turn_48";
      return null;
    },
    remove() {},
  };
  fetchCalls.length = 0;
  regenerateAssistantMessage(mockAssistantEl, "Retry prompt 48");
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.length, 1);
  const regenPayload = JSON.parse(fetchCalls[0].body);
  assert.strictEqual("history" in regenPayload, false, "regenerateAssistantMessage must omit history");
  assert.strictEqual(regenPayload.parent_turn_id, "turn_48");
  assert.strictEqual(regenPayload.topic_id, "topic_code");
  assert.strictEqual(regenPayload.regenerate, true);

  // 2. executeEditAndRegenerate
  const attrs = {
    "data-turn-id": "turn_30",
    "data-parent-turn-id": "turn_29",
  };
  const bodyEl = { innerHTML: "" };
  const mockUserEl = {
    nextElementSibling: null,
    previousElementSibling: null,
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null; },
    setAttribute(name, val) { attrs[name] = String(val); },
    removeAttribute(name) { delete attrs[name]; },
    querySelector(sel) { return sel === ".msg-body" ? bodyEl : null; },
  };
  fetchCalls.length = 0;
  executeEditAndRegenerate(mockUserEl, "Edited prompt 30", []);
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(fetchCalls.length, 1);
  const editPayload = JSON.parse(fetchCalls[0].body);
  assert.strictEqual("history" in editPayload, false, "executeEditAndRegenerate must omit history");
  assert.strictEqual(editPayload.parent_turn_id, "turn_29");
  assert.strictEqual(editPayload.topic_id, "topic_code");
  // Local UI chatHistory must still retain all 30 ancestor messages for display
  assert.strictEqual(chatHistory.length, 30);

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => { console.error(err); process.exit(1); });
"""
        )
        res = _run_node_script(script)
        self.assertTrue(res["ok"])

    def test_4xx_submit_errors_do_not_retry_sync_chat_while_fallback_statuses_do(
        self,
    ) -> None:
        script = (
            self.preamble
            + """
(async () => {
  activeSessionId = "sess_err";
  activeDagState = {
    sessionId: "sess_err",
    activeTopicId: "topic_1",
    branches: [{ topic_id: "topic_1" }],
    activePath: [{ turn_id: "t_0", role: "user", content: "hi" }],
  };

  // Negative controls: 400, 403, 413 must NOT fall back to /api/chat
  for (const [status, bodyObj, expectedErr] of [
    [400, { error: "Invalid JSON payload" }, "Invalid JSON payload"],
    [413, { error: "Payload Too Large" }, "Payload Too Large"],
    [403, { error: "Workspace boundary rejected" }, "Workspace boundary rejected"],
  ]) {
    fetchCalls.length = 0;
    errorDisplayCalls.length = 0;
    savedErrorRecords.length = 0;
    fetchImpl = async (url) => {
      assert.strictEqual(url, `${API_BASE}/api/chat/submit`, `Unexpected fallback call to ${url} on HTTP ${status}`);
      return {
        ok: false,
        status,
        text: async () => JSON.stringify(bodyObj),
      };
    };
    await dispatchChatRequest("Hello", `bot_${status}`, [], null, false);
    assert.strictEqual(fetchCalls.length, 1, `HTTP ${status} must make zero requests to /api/chat`);
    assert.strictEqual(errorDisplayCalls.length, 1, `HTTP ${status} must surface server error`);
    assert.strictEqual(errorDisplayCalls[0].errText, expectedErr);
    assert.strictEqual(savedErrorRecords.length, 1);
    assert.strictEqual(savedErrorRecords[0].status, "error");
    assert.strictEqual(activeChatJobs.size, 0, "Pending job must be cleaned up on 4xx rejection");
  }

  // Positive controls: 404, 405, 501, 500, 503, and network errors MUST still fall back to /api/chat
  for (const scenario of [404, 405, 501, 500, 503, "network"]) {
    fetchCalls.length = 0;
    fetchImpl = async (url) => {
      if (url.endsWith("/api/chat/submit")) {
        if (scenario === "network") {
          throw new TypeError("Failed to fetch");
        }
        return {
          ok: false,
          status: scenario,
          text: async () => JSON.stringify({ error: `Status ${scenario}` }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ success: true, response: "Sync fallback ok" }),
      };
    };
    await dispatchChatRequest("Fallback test", `bot_fb_${scenario}`, [], null, false);
    assert.strictEqual(fetchCalls.length, 2, `Scenario ${scenario} must fall back to /api/chat`);
    assert.strictEqual(fetchCalls[0].url, `${API_BASE}/api/chat/submit`);
    assert.strictEqual(fetchCalls[1].url, `${API_BASE}/api/chat`);
  }

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => { console.error(err); process.exit(1); });
"""
        )
        res = _run_node_script(script)
        self.assertTrue(res["ok"])

    def test_benchmark_parity_payload_sizes_across_turn_counts(self) -> None:
        """Replicate 20, 50, 150, 300, and 1,050-turn payload sizes and assert limits."""
        script = (
            self.preamble
            + f"""
(async () => {{
  const MAX_BODY = {MAX_REQUEST_BODY_BYTES};
  const results = {{}};

  // Standard conversation (~1.18 KiB per message -> ~712 KiB uncapped at 300 turns)
  const stdUserPad = "u".repeat(360);
  const stdAsstPad = "a".repeat(1960);

  for (const turns of [20, 50, 150, 300]) {{
    const msgs = [];
    const path = [];
    for (let i = 0; i < turns; i++) {{
      const uText = `Turn ${{i}} user: ${{stdUserPad}}`;
      const aText = `Turn ${{i}} assistant: ${{stdAsstPad}}`;
      msgs.push({{ role: "user", text: uText }}, {{ role: "assistant", text: aText }});
      path.push(
        {{ turn_id: `u_${{i}}`, role: "user", content: uText }},
        {{ turn_id: `a_${{i}}`, role: "assistant", content: aText }}
      );
    }}
    const curUser = {{ role: "user", text: "Summarize our progress so far." }};
    msgs.push(curUser);

    // Persisted DAG path
    activeSessionId = `sess_p_${{turns}}`;
    activeDagState = {{
      sessionId: activeSessionId,
      activeTopicId: "topic_main",
      branches: [{{ topic_id: "topic_main", status: "active" }}],
      activePath: path,
    }};
    chatSessions = [{{ id: activeSessionId, messages: msgs }}];
    fetchCalls.length = 0;
    await dispatchChatRequest(curUser.text, `bot_p_${{turns}}`, [], curUser, false);
    const persistedBytes = Buffer.byteLength(fetchCalls[0].body, "utf8");

    // Unpersisted fallback path
    activeSessionId = `sess_f_${{turns}}`;
    activeDagState = {{ sessionId: activeSessionId, activeTopicId: null, branches: [], activePath: [] }};
    chatSessions = [{{ id: activeSessionId, messages: msgs }}];
    fetchCalls.length = 0;
    await dispatchChatRequest(curUser.text, `bot_f_${{turns}}`, [], curUser, false);
    const fallbackBytes = Buffer.byteLength(fetchCalls[0].body, "utf8");
    const fallbackHistoryLen = JSON.parse(fetchCalls[0].body).history.length;

    results[String(turns)] = {{ persistedBytes, fallbackBytes, fallbackHistoryLen }};
  }}

  // Heavy 1,050-turn session (uncapped would exceed 16 MiB _MAX_REQUEST_BODY)
  const heavyUserPad = "U".repeat(2000);
  const heavyAsstPad = "A".repeat(14000);
  const heavyMsgs = [];
  const heavyPath = [];
  for (let i = 0; i < 1050; i++) {{
    const uText = `Heavy turn ${{i}} user: ${{heavyUserPad}}`;
    const aText = `Heavy turn ${{i}} assistant: ${{heavyAsstPad}}`;
    heavyMsgs.push({{ role: "user", text: uText }}, {{ role: "assistant", text: aText }});
    heavyPath.push(
      {{ turn_id: `hu_${{i}}`, role: "user", content: uText }},
      {{ turn_id: `ha_${{i}}`, role: "assistant", content: aText }}
    );
  }}
  const uncappedBytes = Buffer.byteLength(JSON.stringify({{ history: heavyMsgs }}), "utf8");
  assert.ok(uncappedBytes > MAX_BODY, `Expected uncapped 1050-turn payload (${{uncappedBytes}}) to exceed 16 MiB`);

  const heavyCur = {{ role: "user", text: "Continue heavy session." }};
  heavyMsgs.push(heavyCur);

  activeSessionId = "sess_heavy_p";
  activeDagState = {{
    sessionId: "sess_heavy_p",
    activeTopicId: "topic_heavy",
    branches: [{{ topic_id: "topic_heavy", status: "active" }}],
    activePath: heavyPath,
  }};
  chatSessions = [{{ id: "sess_heavy_p", messages: heavyMsgs }}];
  fetchCalls.length = 0;
  await dispatchChatRequest(heavyCur.text, "bot_hp", [], heavyCur, false);
  const heavyPersistedBytes = Buffer.byteLength(fetchCalls[0].body, "utf8");

  activeSessionId = "sess_heavy_f";
  activeDagState = {{ sessionId: "sess_heavy_f", activeTopicId: null, branches: [], activePath: [] }};
  chatSessions = [{{ id: "sess_heavy_f", messages: heavyMsgs }}];
  fetchCalls.length = 0;
  await dispatchChatRequest(heavyCur.text, "bot_hf", [], heavyCur, false);
  const heavyFallbackBytes = Buffer.byteLength(fetchCalls[0].body, "utf8");

  results["1050_heavy"] = {{
    uncappedBytes,
    persistedBytes: heavyPersistedBytes,
    fallbackBytes: heavyFallbackBytes,
  }};

  console.log(JSON.stringify(results));
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        )
        results = _run_node_script(script)

        # Persisted 300-turn payload must be strictly under 1 KiB (1024 B)
        self.assertLess(results["300"]["persistedBytes"], 1024)
        # Fallback 300-turn payload must be at or below 24.08 KiB (24,658 B) and 20 messages
        self.assertEqual(results["300"]["fallbackHistoryLen"], 20)
        self.assertLessEqual(results["300"]["fallbackBytes"], int(24.08 * 1024))
        # Heavy 1,050-turn session must stay well below 16 MiB on both paths
        self.assertGreater(
            results["1050_heavy"]["uncappedBytes"], MAX_REQUEST_BODY_BYTES
        )
        self.assertLess(results["1050_heavy"]["persistedBytes"], 1024)
        self.assertLess(results["1050_heavy"]["fallbackBytes"], 512 * 1024)


if __name__ == "__main__":
    unittest.main()
