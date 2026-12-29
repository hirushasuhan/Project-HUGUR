"""Unit, integration, and negative-control tests for async follow-up suggestions (Threat T145).

Covers:
  1. Route policy registration (`POST /api/chat/followups` under `_WORKSPACE_FREE_POLICY`).
  2. Strict JSON schema forwarding to `_execute_local_ollama_chat` (Ollama & GGUF) with
     clamped timeout and `<turn_transcript>` delimiting.
  3. Output parsing, normalization, deduplication, length bounds, and malformed JSON
     silent-fallback negative controls.
  4. Local-only privacy boundary negative controls: cloud model requests when
     `is_internet_enabled() == False` never call `_call_cloud_chat_with_fallback`.
  5. HTTP handler validation (`400` on missing/invalid inputs, `200` on valid turn).
  6. Frontend HTML/CSS/JS contract verification for Chat Options defaults, WCAG focus/target
     tokens, Tab ghost text, and abort lifecycle.
"""

from __future__ import annotations

import json
import sys
import unittest

try:
    from research.tests._desktop_sources import (
        read_desktop_ui_js,
        read_desktop_views_css,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            read_desktop_ui_js,
            read_desktop_views_css,
        )
    except ImportError:
        from _desktop_sources import (
            read_desktop_ui_js,
            read_desktop_views_css,
        )
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402


class TestFollowupRouteAndParsing(unittest.TestCase):
    def test_route_policy_registered_workspace_free(self):
        policy = bridge_server.BRIDGE_API_WORKSPACE_POLICIES.get(
            ("POST", "/api/chat/followups")
        )
        self.assertIsNotNone(policy)
        self.assertIs(policy, bridge_server._WORKSPACE_FREE_POLICY)

    def test_parse_strict_json_object(self):
        raw = json.dumps(
            {
                "follow_ups": [
                    "1. Write a migration for the index",
                    '- "Benchmark WAL vs rollback journal"',
                    "Inspect the query plan with EXPLAIN QUERY PLAN",
                    "Write a migration for the index",  # duplicate
                    "Compare SQLite page cache settings",
                    "Extra fifth item should be truncated",
                ]
            }
        )
        items = bridge_server._parse_followup_suggestions(raw, max_suggestions=4)
        self.assertEqual(
            items,
            [
                "Write a migration for the index",
                "Benchmark WAL vs rollback journal",
                "Inspect the query plan with EXPLAIN QUERY PLAN",
                "Compare SQLite page cache settings",
            ],
        )

    def test_parse_fenced_json_fallback(self):
        raw = (
            "Here are suggestions:\n```json\n"
            '{"follow_ups": ["Check index selectivity", "Measure write latency", "Enable WAL checkpointing"]}\n'
            "```"
        )
        items = bridge_server._parse_followup_suggestions(raw, max_suggestions=3)
        self.assertEqual(
            items,
            [
                "Check index selectivity",
                "Measure write latency",
                "Enable WAL checkpointing",
            ],
        )

    def test_parse_malformed_json_negative_control(self):
        self.assertEqual(
            bridge_server._parse_followup_suggestions("not json at all"), []
        )
        self.assertEqual(bridge_server._parse_followup_suggestions("{broken"), [])
        self.assertEqual(
            bridge_server._parse_followup_suggestions('{"wrong": 123}'), []
        )
        self.assertEqual(bridge_server._parse_followup_suggestions(""), [])
        self.assertEqual(bridge_server._parse_followup_suggestions(None), [])

    def test_parse_enforces_length_bounds_and_strips_control_chars(self):
        long_prompt = "A" * 250
        raw = json.dumps(
            {
                "follow_ups": [
                    "ok",  # too short (< 4 chars)
                    "Valid\nwith\tcontrol\x00chars",
                    long_prompt,
                    "Third valid follow-up prompt",
                ]
            }
        )
        items = bridge_server._parse_followup_suggestions(raw, max_suggestions=4)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0], "Valid with control chars")
        self.assertLessEqual(len(items[1]), bridge_server._FOLLOWUP_MAX_ITEM_CHARS)
        self.assertEqual(items[2], "Third valid follow-up prompt")


class TestFollowupGenerationAndPrivacy(unittest.TestCase):
    def test_local_generation_uses_structured_schema_and_clamped_timeout(self):
        captured: dict = {}

        def fake_local_chat(**kwargs):
            captured.update(kwargs)
            return True, {
                "content": json.dumps(
                    {
                        "follow_ups": [
                            "Write a migration to add the composite index",
                            "Benchmark WAL mode vs rollback journal",
                            "Inspect the query plan with EXPLAIN QUERY PLAN",
                        ]
                    }
                )
            }

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "is_cloud_model", return_value=False),
            patch.object(
                bridge_server, "_execute_local_ollama_chat", side_effect=fake_local_chat
            ),
        ):
            res = bridge_server._generate_chat_followups(
                user_prompt="Why is my SQLite query slow?",
                assistant_response="Add a composite index and enable WAL mode.",
                model="llama3.2:3b",
                max_suggestions=4,
                timeout=999.0,  # should be clamped to 15.0
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["model"], "llama3.2:3b")
        self.assertEqual(len(res["follow_ups"]), 3)
        self.assertEqual(
            captured["response_format"], bridge_server._FOLLOWUP_RESPONSE_FORMAT
        )
        self.assertFalse(captured["stream"])
        self.assertEqual(captured["timeout"], bridge_server._FOLLOWUP_MAX_TIMEOUT_SEC)
        self.assertIn("<turn_transcript>", captured["ollama_messages"][1]["content"])

    def test_local_only_privacy_boundary_blocks_cloud_model_when_offline(self):
        mock_cloud = MagicMock()
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = []

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server, "is_cloud_model", side_effect=lambda m: m == "gpt-4o"
            ),
            patch.object(bridge_server, "get_current_model", return_value="gpt-4o"),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
            patch.object(bridge_server, "_call_cloud_chat_with_fallback", mock_cloud),
        ):
            res = bridge_server._generate_chat_followups(
                user_prompt="Secret local database schema",
                assistant_response="Here is the index analysis.",
                model="gpt-4o",
            )

        mock_cloud.assert_not_called()
        self.assertTrue(res["success"])
        self.assertEqual(res["follow_ups"], [])
        self.assertEqual(res.get("skipped"), "local_only")

    def test_local_only_privacy_boundary_falls_back_to_local_model_when_offline(self):
        mock_cloud = MagicMock()
        mock_local = MagicMock(
            return_value=(
                True,
                {
                    "content": json.dumps(
                        {
                            "follow_ups": [
                                "Verify index usage",
                                "Check WAL file size",
                                "Profile read throughput",
                            ]
                        }
                    )
                },
            )
        )

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server,
                "is_cloud_model",
                side_effect=lambda m: str(m).startswith("gpt-"),
            ),
            patch.object(bridge_server, "get_current_model", return_value="qwen2.5:3b"),
            patch.object(bridge_server, "_call_cloud_chat_with_fallback", mock_cloud),
            patch.object(bridge_server, "_execute_local_ollama_chat", mock_local),
        ):
            res = bridge_server._generate_chat_followups(
                user_prompt="Private query",
                assistant_response="Private answer",
                model="gpt-4o",
            )

        mock_cloud.assert_not_called()
        mock_local.assert_called_once()
        self.assertEqual(res["model"], "qwen2.5:3b")
        self.assertEqual(len(res["follow_ups"]), 3)

    def test_timeout_or_exception_fails_silently_with_empty_list(self):
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "is_cloud_model", return_value=False),
            patch.object(
                bridge_server,
                "_execute_local_ollama_chat",
                side_effect=TimeoutError("local model timed out"),
            ),
        ):
            res = bridge_server._generate_chat_followups(
                user_prompt="Explain WAL",
                assistant_response="WAL appends writes sequentially.",
                model="llama3.2:3b",
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["follow_ups"], [])


class TestFollowupHttpHandler(unittest.TestCase):
    def _make_handler(self):
        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)
        responses: list[tuple[dict, int]] = []
        handler._send_json = lambda payload, status=200: responses.append(
            (payload, status)
        )
        return handler, responses

    def test_handler_rejects_missing_turn_fields(self):
        handler, responses = self._make_handler()
        handler._handle_chat_followups({"user_prompt": "", "assistant_response": "hi"})
        self.assertEqual(len(responses), 1)
        payload, status = responses[0]
        self.assertEqual(status, 400)
        self.assertFalse(payload["success"])

    def test_handler_returns_generated_followups(self):
        handler, responses = self._make_handler()
        expected = {
            "success": True,
            "follow_ups": ["Ask one", "Ask two", "Ask three"],
            "model": "llama3.2:3b",
        }
        with patch.object(
            bridge_server, "_generate_chat_followups", return_value=expected
        ) as mock_gen:
            handler._handle_chat_followups(
                {
                    "user_prompt": "How do I index SQLite?",
                    "assistant_response": "Use CREATE INDEX.",
                    "model": "llama3.2:3b",
                }
            )
        mock_gen.assert_called_once()
        self.assertEqual(responses, [(expected, 200)])


class TestFollowupFrontendContract(unittest.TestCase):
    def test_index_html_has_preferences_and_ghost_text_markup(self):
        html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="chk-auto-followups"', html)
        self.assertIn('id="chk-keep-followups"', html)
        self.assertIn('id="chk-insert-followup"', html)
        self.assertIn('id="select-followup-model"', html)
        self.assertIn('id="chat-followup-ghost"', html)
        self.assertIn('id="chat-followup-ghost-text"', html)
        self.assertIn('class="chat-followup-ghost-kbd">Tab</kbd>', html)

    def test_views_css_defines_wcag_target_and_focus_tokens_for_chips(self):
        css = read_desktop_views_css()
        self.assertIn(".msg-followups-row", css)
        self.assertIn(".followup-chip-btn", css)
        self.assertIn("var(--target-min-size", css)
        self.assertIn(".followup-chip-btn:focus-visible", css)
        self.assertIn("var(--focus-ring-color)", css)
        self.assertIn(".chat-followup-ghost", css)

    def test_app_js_wires_async_followups_abort_and_tab_completion(self):
        js = read_desktop_ui_js()
        self.assertIn("/api/chat/followups", js)
        self.assertIn("requestAndRenderFollowups", js)
        self.assertIn("abortPendingFollowupRequest", js)
        self.assertIn("buildFollowupChipsHtml", js)
        self.assertIn("syncComposerFollowupGhost", js)
        self.assertIn("FOLLOWUP_PREF_KEYS", js)
        self.assertIn('e.key === "Tab"', js)


if __name__ == "__main__":
    unittest.main()
