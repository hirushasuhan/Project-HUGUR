"""Unit, bridge integration, negative-control, and UI contract tests for per-chat Context Overflow Policy (Threat T185).

Covers:
  1. ContextWindowAssembler.assemble across truncate_middle, rolling_window, and stop_at_limit:
     - distinct assembled outputs for the same long conversation
     - first user message preservation under truncate_middle
     - oldest-turn dropping under rolling_window
     - no silent compaction/truncation under stop_at_limit
     - ContextTelemetry fields: overflow_policy, context_length_exceeded, dropped_turns, stages_applied
     - static KV-prefix ordering preservation
  2. model_resource_manager.enforce_context_budget_with_cascade policy handling.
  3. desktop.bridge_server._sanitize_context_overflow_policy and _parse_inference_params validation + negative controls.
  4. POST /api/chat and POST /api/chat/submit short-circuiting before LLM invocation with
     finish_reason == "context_length_reached" and full context_telemetry when stop_at_limit overflows.
  5. Desktop UI HTML, CSS, and JS contract checks for #chat-param-overflow-policy and #composer-overflow-banner.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from research import context_engine, model_resource_manager  # noqa: E402
from research.thinking_engine import ContextBudget  # noqa: E402


def _build_long_history(
    num_pairs: int = 8, filler_chars: int = 600
) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = [
        {
            "role": "user",
            "content": "INITIAL_SPEC_ANCHOR: Always preserve strict TypeScript error handling.",
        },
        {
            "role": "assistant",
            "content": "Acknowledged initial specification. " + ("A" * filler_chars),
        },
    ]
    for i in range(1, num_pairs):
        turns.append(
            {
                "role": "user",
                "content": f"MIDDLE_TURN_{i}_USER: detail block "
                + ("U" * filler_chars),
            }
        )
        turns.append(
            {
                "role": "assistant",
                "content": f"MIDDLE_TURN_{i}_ASSISTANT: response block "
                + ("R" * filler_chars),
            }
        )
    turns.append({"role": "user", "content": "LATEST_TURN_USER: Add unit tests now."})
    turns.append(
        {
            "role": "assistant",
            "content": "LATEST_TURN_ASSISTANT: Ready to write unit tests.",
        }
    )
    return turns


class TestContextEngineOverflowPolicies(unittest.TestCase):
    def test_distinct_outputs_and_telemetry_across_three_policies(self):
        budget = ContextBudget(
            tier="COMPACT",
            num_ctx=2048,
            max_tokens=512,
            reasoning_depth="standard",
            rationale="test tight budget",
        )
        sys_prompt = "STATIC_KV_PREFIX_CORE\n<operational_parameters>\nmode=chat\n</operational_parameters>"
        history = _build_long_history(num_pairs=8, filler_chars=650)
        query = "Explain the next refactoring step."

        prompt_mid, tel_mid = context_engine.ContextWindowAssembler.assemble(
            budget=budget,
            cognitive_system_prompt=sys_prompt,
            user_query=query,
            history_turns=history,
            overflow_policy="truncate_middle",
        )
        prompt_roll, tel_roll = context_engine.ContextWindowAssembler.assemble(
            budget=budget,
            cognitive_system_prompt=sys_prompt,
            user_query=query,
            history_turns=history,
            overflow_policy="rolling_window",
        )
        prompt_stop, tel_stop = context_engine.ContextWindowAssembler.assemble(
            budget=budget,
            cognitive_system_prompt=sys_prompt,
            user_query=query,
            history_turns=history,
            overflow_policy="stop_at_limit",
        )

        # Distinct assembled outputs for each policy
        self.assertNotEqual(prompt_mid, prompt_roll)
        self.assertNotEqual(prompt_mid, prompt_stop)
        self.assertNotEqual(prompt_roll, prompt_stop)

        # Static KV-prefix ordering intact across all policies
        for assembled in (prompt_mid, prompt_roll, prompt_stop):
            self.assertTrue(assembled.startswith("STATIC_KV_PREFIX_CORE"))
            self.assertIn("<recent_conversation_context>", assembled)
            self.assertLess(
                assembled.index("<recent_conversation_context>"),
                assembled.index("User Query:"),
            )

        # truncate_middle preserves first user message and newest turn while compacting middle
        self.assertIn("INITIAL_SPEC_ANCHOR", prompt_mid)
        self.assertIn("LATEST_TURN_ASSISTANT", prompt_mid)
        self.assertEqual(tel_mid.overflow_policy, "truncate_middle")
        self.assertGreater(tel_mid.compacted_turns, 0)
        self.assertFalse(tel_mid.context_length_exceeded)

        # rolling_window drops oldest turns first and keeps newest turns verbatim
        self.assertNotIn("INITIAL_SPEC_ANCHOR", prompt_roll)
        self.assertIn("LATEST_TURN_ASSISTANT", prompt_roll)
        self.assertNotIn("<compacted_phase_summary>", prompt_roll)
        self.assertEqual(tel_roll.overflow_policy, "rolling_window")
        self.assertEqual(tel_roll.compacted_turns, 0)
        self.assertGreater(tel_roll.dropped_turns, 0)

        # stop_at_limit skips silent truncation and flags context_length_exceeded
        self.assertIn("INITIAL_SPEC_ANCHOR", prompt_stop)
        self.assertIn("MIDDLE_TURN_3_USER", prompt_stop)
        self.assertIn("LATEST_TURN_ASSISTANT", prompt_stop)
        self.assertEqual(tel_stop.overflow_policy, "stop_at_limit")
        self.assertEqual(tel_stop.compacted_turns, 0)
        self.assertEqual(tel_stop.dropped_turns, 0)
        self.assertTrue(tel_stop.context_length_exceeded)
        self.assertIn("stage4_context_budget_exceeded", tel_stop.stages_applied)
        self.assertIn("stop_at_limit_halt", tel_stop.stages_applied)

    def test_invalid_overflow_policy_falls_back_to_truncate_middle(self):
        budget = ContextBudget(
            tier="BALANCED",
            num_ctx=4096,
            max_tokens=512,
            reasoning_depth="standard",
            rationale="default test",
        )
        _, tel = context_engine.ContextWindowAssembler.assemble(
            budget=budget,
            cognitive_system_prompt="System prompt",
            user_query="Hello",
            overflow_policy="invalid_mode_xyz",
        )
        self.assertEqual(tel.overflow_policy, "truncate_middle")


class TestCascadeOverflowPolicy(unittest.TestCase):
    def test_stop_at_limit_does_not_elide_history_or_project_files(self):
        orig_project = "PROJECT_MARKER_START " + ("P" * 4000) + " PROJECT_MARKER_END"
        orig_history = "HISTORY_MARKER_START " + ("H" * 4000) + " HISTORY_MARKER_END"
        cascade = model_resource_manager.enforce_context_budget_with_cascade(
            sections={
                "system": "System core",
                "project_files": orig_project,
                "history": orig_history,
                "user_query": "Check overflow",
            },
            deployed_n_ctx=2048,
            max_output_tokens=512,
            overflow_policy="stop_at_limit",
        )
        self.assertEqual(cascade["sections"]["project_files"], orig_project)
        self.assertEqual(cascade["sections"]["history"], orig_history)
        self.assertTrue(cascade["context_length_exceeded"])
        self.assertIn("stage4_context_budget_exceeded", cascade["stages_applied"])
        self.assertIn("stop_at_limit_halt", cascade["stages_applied"])
        self.assertFalse(
            any(s.startswith("stage2_") for s in cascade["stages_applied"])
        )

    def test_rolling_window_trims_oldest_history_prefix(self):
        orig_history = "OLDEST_MARKER " + ("H" * 5000) + " NEWEST_MARKER"
        cascade = model_resource_manager.enforce_context_budget_with_cascade(
            sections={
                "system": "System core",
                "history": orig_history,
                "user_query": "Keep recent turns",
            },
            deployed_n_ctx=1536,
            max_output_tokens=512,
            overflow_policy="rolling_window",
        )
        self.assertNotIn("OLDEST_MARKER", cascade["sections"]["history"])
        self.assertIn("NEWEST_MARKER", cascade["sections"]["history"])
        self.assertIn("stage2_rolling_window_history", cascade["stages_applied"])


class TestBridgeServerOverflowPolicy(unittest.TestCase):
    def test_sanitize_context_overflow_policy_valid_and_negative_controls(self):
        for raw, expected in [
            ("truncate_middle", "truncate_middle"),
            ("rolling_window", "rolling_window"),
            ("stop_at_limit", "stop_at_limit"),
            ("  STOP_AT_LIMIT  ", "stop_at_limit"),
            ("Rolling_Window", "rolling_window"),
        ]:
            self.assertEqual(
                bridge_server._sanitize_context_overflow_policy(raw), expected
            )

        for invalid in [
            None,
            "",
            "   ",
            "drop_all",
            "stopAtLimit",
            True,
            False,
            0,
            1,
            ["stop_at_limit"],
            {"policy": "stop_at_limit"},
            "stop_at_limit; DROP TABLE sessions;",
        ]:
            self.assertEqual(
                bridge_server._sanitize_context_overflow_policy(invalid),
                "truncate_middle",
                f"Expected invalid value {invalid!r} to fall back to truncate_middle",
            )

    def test_parse_inference_params_context_overflow_policy(self):
        self.assertEqual(
            bridge_server._parse_inference_params({})["context_overflow_policy"],
            "truncate_middle",
        )
        self.assertEqual(
            bridge_server._parse_inference_params(
                {"context_overflow_policy": "stop_at_limit"}
            )["context_overflow_policy"],
            "stop_at_limit",
        )
        self.assertEqual(
            bridge_server._parse_inference_params({"context_overflow_policy": "bogus"})[
                "context_overflow_policy"
            ],
            "truncate_middle",
        )

    def _make_stub_handler(self):
        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)
        sent: list[tuple[dict, int]] = []

        def _fake_send_json(data, status=200):
            sent.append((data, status))

        handler._send_json = _fake_send_json
        return handler, sent

    def test_post_chat_and_chat_submit_short_circuit_on_stop_at_limit_overflow(self):
        long_history = _build_long_history(num_pairs=10, filler_chars=700)
        body = {
            "prompt": "Summarize the audit findings.",
            "model": "qwen2.5:7b",
            "num_ctx": 2048,
            "context_overflow_policy": "stop_at_limit",
            "history": long_history,
            "ephemeral": True,
        }

        with (
            patch.object(
                bridge_server, "_execute_local_with_failover"
            ) as mock_local_failover,
            patch.object(
                bridge_server, "_execute_local_ollama_query"
            ) as mock_ollama_query,
            patch.object(
                bridge_server, "_execute_local_ollama_chat"
            ) as mock_ollama_chat,
            patch.object(bridge_server, "query_cloud_ai") as mock_cloud,
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "qwen2.5:7b"}], {}),
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
        ):
            # 1) Direct POST /api/chat handler
            handler, sent = self._make_stub_handler()
            handler._handle_chat(dict(body))
            self.assertEqual(len(sent), 1)
            res_chat, status_chat = sent[0]
            self.assertEqual(status_chat, 200)
            self.assertTrue(res_chat.get("success"))
            self.assertEqual(res_chat.get("finish_reason"), "context_length_reached")
            tel = res_chat.get("context_telemetry") or {}
            self.assertEqual(tel.get("overflow_policy"), "stop_at_limit")
            self.assertTrue(tel.get("context_length_exceeded"))
            self.assertIn("stop_at_limit_halt", tel.get("stages_applied") or [])

            # 2) Async POST /api/chat/submit handler
            handler_sub, sent_sub = self._make_stub_handler()
            handler_sub._handle_chat_submit(dict(body))
            self.assertEqual(len(sent_sub), 1)
            sub_ack, status_sub = sent_sub[0]
            self.assertEqual(status_sub, 200)
            task_id = sub_ack.get("task_id")
            self.assertTrue(task_id)

            deadline = time.monotonic() + 10.0
            final_job = None
            while time.monotonic() < deadline:
                job = bridge_server._chat_job_manager.get_job(task_id)
                if job and job.get("status") in ("completed", "error", "aborted"):
                    final_job = job
                    break
                time.sleep(0.05)

            self.assertIsNotNone(final_job, "Background chat job did not finish")
            self.assertEqual(final_job.get("status"), "completed")
            sub_res = final_job.get("result") or {}
            self.assertEqual(sub_res.get("finish_reason"), "context_length_reached")
            sub_tel = sub_res.get("context_telemetry") or {}
            self.assertEqual(sub_tel.get("overflow_policy"), "stop_at_limit")
            self.assertTrue(sub_tel.get("context_length_exceeded"))

            # Verify zero LLM invocations occurred
            mock_local_failover.assert_not_called()
            mock_ollama_query.assert_not_called()
            mock_ollama_chat.assert_not_called()
            mock_cloud.assert_not_called()


class TestFrontendOverflowPolicyContract(unittest.TestCase):
    def test_index_html_contains_overflow_policy_control_and_inline_banner(self):
        html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="chat-param-overflow-policy"', html)
        self.assertIn('data-overflow-policy="truncate_middle"', html)
        self.assertIn('data-overflow-policy="rolling_window"', html)
        self.assertIn('data-overflow-policy="stop_at_limit"', html)
        self.assertLess(
            html.index('id="chat-param-num-ctx"'),
            html.index('id="chat-param-overflow-policy"'),
        )
        self.assertIn('id="composer-overflow-banner"', html)
        self.assertIn('id="btn-composer-overflow-switch-policy"', html)
        self.assertIn('id="btn-composer-overflow-open-params"', html)
        self.assertIn('id="btn-composer-overflow-dismiss"', html)
        self.assertLess(
            html.index('id="composer-overflow-banner"'),
            html.index('id="composer-context-bar"'),
        )

    def test_views_css_contains_segmented_3_and_overflow_banner_rules(self):
        from tests._ui_modules import read_all_views_css_source

        css = read_all_views_css_source()
        self.assertIn(".params-segmented-3", css)
        self.assertIn(".composer-overflow-banner", css)
        self.assertIn(".composer-overflow-action-btn", css)

    def test_app_js_normalization_and_override_detection_in_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node runtime unavailable")

        from tests._ui_modules import read_all_ui_modules_source

        app_js = read_all_ui_modules_source()
        # Extract the pure inference parameter helpers from app.js
        m = re.search(
            r"(const VALID_REASONING_EFFORT_LEVELS[\s\S]*?function hasActiveInferenceOverrides\(params\)\s*\{[\s\S]*?\n\})",
            app_js,
        )
        self.assertIsNotNone(m, "Could not locate inference param helpers in app.js")
        snippet = m.group(1)

        script = (
            "const DEFAULT_STRUCTURED_OUTPUT_STATE = Object.freeze({ enabled: false, mode: 'json_schema', name: 'response_schema', template: 'custom', schema_text: '' });\n"
            "function parseStopSequences(v) { return Array.isArray(v) ? v : []; }\n"
            "function normalizeStructuredOutputState() { return DEFAULT_STRUCTURED_OUTPUT_STATE; }\n"
            "function buildResponseFormatFromStructuredState() { return null; }\n"
            + snippet
            + """
const res = {
  defPolicy: DEFAULT_CHAT_INFERENCE_PARAMS.context_overflow_policy,
  normValid: normalizeContextOverflowPolicy("  STOP_AT_LIMIT "),
  normInvalid: normalizeContextOverflowPolicy("unknown_mode"),
  normNull: normalizeContextOverflowPolicy(null),
  hasOverrideDefault: hasActiveInferenceOverrides(DEFAULT_CHAT_INFERENCE_PARAMS),
  hasOverrideRolling: hasActiveInferenceOverrides({ context_overflow_policy: "rolling_window" }),
  hasOverrideStop: hasActiveInferenceOverrides({ context_overflow_policy: "stop_at_limit" }),
  resetNorm: normalizeChatInferenceParams({ ...DEFAULT_CHAT_INFERENCE_PARAMS }).context_overflow_policy,
};
console.log(JSON.stringify(res));
"""
        )
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["defPolicy"], "truncate_middle")
        self.assertEqual(data["normValid"], "stop_at_limit")
        self.assertEqual(data["normInvalid"], "truncate_middle")
        self.assertEqual(data["normNull"], "truncate_middle")
        self.assertFalse(data["hasOverrideDefault"])
        self.assertTrue(data["hasOverrideRolling"])
        self.assertTrue(data["hasOverrideStop"])
        self.assertEqual(data["resetNorm"], "truncate_middle")

    def test_ui_overflow_banner_escaping_and_context_bar_isolation(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not available")

        js_probe = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");

function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`Missing function ${name}`);
  let depth = 0, i = src.indexOf("{", start);
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`Unclosed function ${name}`);
}

const validPoliciesMatch = src.match(/const VALID_CONTEXT_OVERFLOW_POLICIES = Object\.freeze\(\[[\s\S]*?\]\);/);
if (!validPoliciesMatch) throw new Error("Missing VALID_CONTEXT_OVERFLOW_POLICIES");

function makeEl(id) {
  const attrs = {};
  const classes = new Set(["hidden"]);
  return {
    id,
    attrs,
    dataset: {},
    children: [],
    style: {},
    _text: "",
    _innerHTML: "",
    set textContent(v) { this._text = String(v); },
    get textContent() { return this._text; },
    set innerHTML(v) { this._innerHTML = String(v); this.children = []; },
    get innerHTML() { return this._innerHTML; },
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => attrs[k],
    appendChild: function (child) { this.children.push(child); return child; },
    addEventListener: () => {},
    contains: () => false,
  };
}

const els = {
  "composer-overflow-banner": makeEl("composer-overflow-banner"),
  "composer-overflow-banner-text": makeEl("composer-overflow-banner-text"),
  "btn-composer-overflow-switch-policy": makeEl("btn-composer-overflow-switch-policy"),
  "composer-context-bar": makeEl("composer-context-bar"),
  "composer-context-popover": makeEl("composer-context-popover"),
  "composer-context-summary": makeEl("composer-context-summary"),
  "composer-context-fill": makeEl("composer-context-fill"),
  "composer-context-track": makeEl("composer-context-track"),
  "composer-context-popover-meta": makeEl("composer-context-popover-meta"),
  "composer-context-sections": makeEl("composer-context-sections"),
  "composer-context-footer": makeEl("composer-context-footer"),
};

const ctx = vm.createContext({
  activeSessionId: "sess-1",
  _dismissedOverflowBannerSig: "",
  _activeOverflowBannerNextPolicy: "stop_at_limit",
  composerOverflowBannerEventsBound: true,
  composerContextBarEventsBound: true,
  initComposerOverflowBannerEvents: () => {},
  initComposerContextBarEvents: () => {},
  setComposerContextPopoverOpen: () => {},
  formatContextSectionLabel: (k) => String(k),
  document: {
    getElementById: (id) => els[id] || null,
    createElement: (tag) => makeEl(tag),
    addEventListener: () => {},
  },
});

vm.runInContext(
  [
    validPoliciesMatch[0],
    extractFn("normalizeContextOverflowPolicy"),
    extractFn("updateComposerOverflowBanner"),
    extractFn("updateComposerContextBar"),
  ].join("\n"),
  ctx
);

ctx.updateComposerContextBar(
  {
    num_ctx: 4096,
    total_tokens_est: 4200,
    overflow_policy: '<img src=x onerror=alert(1)>',
    compacted_turns: 3,
    dropped_turns: 1,
    sections: { history: 3500 },
  },
  { finishReason: "<script>alert(2)</script>" }
);

const bannerEl = els["composer-overflow-banner"];
const textEl = els["composer-overflow-banner-text"];
const switchBtn = els["btn-composer-overflow-switch-policy"];
if (bannerEl.classList.contains("hidden")) {
  throw new Error("Expected overflow banner to be visible");
}
if (textEl._innerHTML !== "" || switchBtn._innerHTML !== "") {
  throw new Error("Overflow banner unexpectedly used innerHTML");
}
if (textEl.textContent.includes("<script>") || textEl.textContent.includes("<img")) {
  throw new Error("Unexpected raw HTML payload in banner text: " + textEl.textContent);
}
if (bannerEl.getAttribute("data-severity") !== "warning") {
  throw new Error("Expected warning severity for compacted turns");
}

ctx.updateComposerOverflowBanner(
  {
    num_ctx: 4096,
    total_tokens_est: 4200,
    overflow_policy: "stop_at_limit",
    context_length_exceeded: true,
  },
  { finishReason: "context_length_reached" }
);
if (bannerEl.getAttribute("data-severity") !== "danger" || bannerEl.getAttribute("role") !== "alert") {
  throw new Error("Expected danger/alert attributes for stop_at_limit");
}
console.log("OK");
"""
        import tempfile

        from tests._ui_modules import read_all_ui_modules_source

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tmp_js:
            tmp_js.write(read_all_ui_modules_source())
            tmp_js_path = Path(tmp_js.name)
        try:
            proc = subprocess.run(
                [node_bin, "-e", js_probe, str(tmp_js_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        finally:
            tmp_js_path.unlink(missing_ok=True)
        self.assertEqual(
            proc.returncode,
            0,
            f"Node overflow banner escaping probe failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )
        self.assertEqual(proc.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
