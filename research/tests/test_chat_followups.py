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
     tokens, Right Arrow ghost acceptance, Escape dismissal, ARIA hint, and abort lifecycle.
  7. Live Chromium Playwright keyboard regression tests for Tab traversal, ArrowRight
     acceptance + state clearing, Ctrl+A + Backspace non-rearming, Escape dismissal, and
     aria-describedby synchronization.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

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
from typing import Any
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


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
        from desktop.bridge.controllers.chat import handle_chat_followups

        handler, responses = self._make_handler()
        handle_chat_followups(handler, {"user_prompt": "", "assistant_response": "hi"})
        self.assertEqual(len(responses), 1)
        payload, status = responses[0]
        self.assertEqual(status, 400)
        self.assertFalse(payload["success"])

    def test_handler_returns_generated_followups(self):
        from desktop.bridge.controllers.chat import handle_chat_followups

        handler, responses = self._make_handler()
        expected = {
            "success": True,
            "follow_ups": ["Ask one", "Ask two", "Ask three"],
            "model": "llama3.2:3b",
        }
        with patch.object(
            bridge_server, "_generate_chat_followups", return_value=expected
        ) as mock_gen:
            handle_chat_followups(
                handler,
                {
                    "user_prompt": "How do I index SQLite?",
                    "assistant_response": "Use CREATE INDEX.",
                    "model": "llama3.2:3b",
                },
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
        self.assertIn('class="chat-followup-ghost-kbd">Right</kbd>', html)
        self.assertNotIn('class="chat-followup-ghost-kbd">Tab</kbd>', html)
        self.assertIn('id="chat-followup-ghost-hint" class="sr-only"', html)

    def test_views_css_defines_wcag_target_and_focus_tokens_for_chips(self):
        css = read_desktop_views_css()
        self.assertIn(".msg-followups-row", css)
        self.assertIn(".followup-chip-btn", css)
        self.assertIn("var(--target-min-size", css)
        self.assertIn(".followup-chip-btn:focus-visible", css)
        self.assertIn("var(--focus-ring-color)", css)
        self.assertIn(".chat-followup-ghost", css)

    def test_app_js_wires_async_followups_abort_right_arrow_escape_and_aria_hint(self):
        js = read_desktop_ui_js()
        self.assertIn("/api/chat/followups", js)
        self.assertIn("requestAndRenderFollowups", js)
        self.assertIn("abortPendingFollowupRequest", js)
        self.assertIn("buildFollowupChipsHtml", js)
        self.assertIn("syncComposerFollowupGhost", js)
        self.assertIn("FOLLOWUP_PREF_KEYS", js)
        self.assertIn("chat-followup-ghost-hint", js)
        self.assertIn("clearFollowupGhostText()", js)
        self.assertIn('e.key === "ArrowRight"', js)
        self.assertIn('e.key === "Escape"', js)
        self.assertIn("Follow-up suggestion dismissed.", js)

        # Ensure syncComposerFollowupGhost guards contextMentionsPopup and syncs aria-describedby
        sync_start = js.index("function syncComposerFollowupGhost()")
        sync_end = js.index("function setComposerFollowupGhostText(", sync_start)
        sync_block = js[sync_start:sync_end]
        self.assertIn("contextMentionsPopup", sync_block)
        self.assertIn("aria-describedby", sync_block)
        self.assertIn("chat-followup-ghost-hint", sync_block)

        # Ensure chatInput keydown never captures unmodified Tab for ghost text
        keydown_anchor = 'const contextOpen = contextMentionsPopup && !contextMentionsPopup.classList.contains("hidden");'
        keydown_start = js.index(keydown_anchor)
        keydown_end = js.index('if (e.key === "Enter" && !e.shiftKey)', keydown_start)
        keydown_block = js[keydown_start:keydown_end]
        self.assertNotIn('e.key === "Tab"', keydown_block)
        self.assertIn('e.key === "ArrowRight"', keydown_block)
        self.assertIn('e.key === "Escape"', keydown_block)
        self.assertIn("!e.isComposing", keydown_block)
        self.assertIn("clearFollowupGhostText()", keydown_block)


class _MockFollowupDesktopHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static assets and mocks /api/* endpoints for Playwright tests."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(REPO_ROOT / "desktop" / "ui"), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/system/preflight":
                self._send_json({"success": True, "all_ready": True, "checks": []})
                return
            if path == "/api/models":
                self._send_json({"success": True, "models": [], "installed": []})
                return
            if path == "/api/cloud/models":
                self._send_json({"success": True, "models": [], "providers": {}})
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestFollowupGhostKeyboardPlaywright(unittest.TestCase):
    """Live Chromium keyboard & ARIA regression tests for composer follow-up ghost text."""

    _pw: Any = None
    _browser: Any = None
    _server: ThreadingHTTPServer | None = None
    _thread: threading.Thread | None = None
    _base_url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls._pw, cls._browser = start_playwright_chromium()
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _MockFollowupDesktopHandler)
        port = cls._server.server_address[1]
        cls._base_url = f"http://127.0.0.1:{port}"
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls._pw, cls._browser)
        cls._pw = None
        cls._browser = None
        if cls._server is not None:
            cls._server.shutdown()
            cls._server.server_close()
            cls._server = None
        if cls._thread is not None:
            cls._thread.join(timeout=5)
            cls._thread = None

    def _open_studio_page(self):
        context = self._browser.new_context(
            viewport={"width": 1280, "height": 860},
            bypass_csp=True,
        )
        context.add_init_script(
            """
            try {
              localStorage.setItem('hugur_onboarding_done', '1');
              localStorage.setItem('pai_onboarding_done', '1');
              localStorage.setItem('hugur_auto_followups', '1');
            } catch (_) {}
            """
        )
        page = context.new_page()
        page.goto(f"{self._base_url}/index.html", wait_until="load", timeout=30000)
        page.wait_for_selector("#chat-input", state="visible", timeout=15000)
        page.evaluate(
            """
            () => {
              document.querySelectorAll('.modal-backdrop').forEach((m) => m.classList.add('hidden'));
              document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
            }
            """
        )
        return context, page

    def test_tab_exits_input_arrow_right_accepts_and_clears_escape_dismisses_and_aria_syncs(
        self,
    ) -> None:
        context, page = self._open_studio_page()
        try:
            suggestion = "Benchmark WAL vs rollback journal"
            # Pre-seed an unrelated aria-describedby token to verify token preservation.
            state_shown = page.evaluate(
                """
                (text) => {
                  const input = document.getElementById('chat-input');
                  input.setAttribute('aria-describedby', 'custom-existing-hint');
                  input.value = '';
                  setComposerFollowupGhostText(text);
                  input.focus();
                  return {
                    activeId: document.activeElement ? document.activeElement.id : null,
                    ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                    ghostText: document.getElementById('chat-followup-ghost-text').textContent,
                    kbdText: document.querySelector('#chat-followup-ghost .chat-followup-ghost-kbd').textContent.trim(),
                    hintText: document.getElementById('chat-followup-ghost-hint').textContent,
                    describedBy: input.getAttribute('aria-describedby'),
                  };
                }
                """,
                suggestion,
            )
            self.assertEqual(state_shown["activeId"], "chat-input")
            self.assertFalse(state_shown["ghostHidden"])
            self.assertEqual(state_shown["ghostText"], suggestion)
            self.assertEqual(state_shown["kbdText"], "Right")
            self.assertIn(suggestion, state_shown["hintText"])
            self.assertIn("Right Arrow", state_shown["hintText"])
            self.assertIn("Escape", state_shown["hintText"])
            self.assertEqual(
                state_shown["describedBy"].split(),
                ["custom-existing-hint", "chat-followup-ghost-hint"],
            )

            # 1. Unmodified Tab must move focus out of empty #chat-input without inserting ghost text.
            page.keyboard.press("Tab")
            after_tab = page.evaluate(
                """
                () => ({
                  activeId: document.activeElement ? document.activeElement.id : null,
                  activeTag: document.activeElement ? document.activeElement.tagName : null,
                  inputValue: document.getElementById('chat-input').value,
                  ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                })
                """
            )
            self.assertNotEqual(after_tab["activeId"], "chat-input")
            self.assertEqual(after_tab["inputValue"], "")
            self.assertFalse(after_tab["ghostHidden"])

            # 2. Refocus #chat-input and press ArrowRight to accept ghost text and clear active state.
            page.focus("#chat-input")
            page.keyboard.press("ArrowRight")
            page.wait_for_function(
                "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('Follow-up suggestion inserted')",
                timeout=3000,
            )
            after_accept = page.evaluate(
                """
                () => ({
                  inputValue: document.getElementById('chat-input').value,
                  ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                  hintText: document.getElementById('chat-followup-ghost-hint').textContent,
                  describedBy: document.getElementById('chat-input').getAttribute('aria-describedby'),
                  politeStatus: document.getElementById('hugur-a11y-live-polite')
                    ? document.getElementById('hugur-a11y-live-polite').textContent
                    : '',
                })
                """
            )
            self.assertEqual(after_accept["inputValue"], suggestion)
            self.assertTrue(after_accept["ghostHidden"])
            self.assertEqual(after_accept["hintText"], "")
            self.assertEqual(after_accept["describedBy"], "custom-existing-hint")
            self.assertIn("Follow-up suggestion inserted", after_accept["politeStatus"])

            # 3. Clearing the input with Ctrl+A + Backspace must NOT re-arm the accepted suggestion.
            page.keyboard.press("Control+a")
            page.keyboard.press("Backspace")
            after_clear = page.evaluate(
                """
                () => ({
                  inputValue: document.getElementById('chat-input').value,
                  ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                  describedBy: document.getElementById('chat-input').getAttribute('aria-describedby'),
                })
                """
            )
            self.assertEqual(after_clear["inputValue"], "")
            self.assertTrue(after_clear["ghostHidden"])
            self.assertEqual(after_clear["describedBy"], "custom-existing-hint")

            # Pressing ArrowRight now does not re-insert the cleared suggestion.
            page.keyboard.press("ArrowRight")
            self.assertEqual(
                page.evaluate("() => document.getElementById('chat-input').value"), ""
            )

            # 4. Escape dismisses an active ghost suggestion and removes aria-describedby cleanly.
            dismiss_text = "Inspect EXPLAIN QUERY PLAN output"
            page.evaluate(
                """
                (text) => {
                  const input = document.getElementById('chat-input');
                  input.removeAttribute('aria-describedby');
                  setComposerFollowupGhostText(text);
                  input.focus();
                }
                """,
                dismiss_text,
            )
            self.assertEqual(
                page.evaluate(
                    "() => document.getElementById('chat-input').getAttribute('aria-describedby')"
                ),
                "chat-followup-ghost-hint",
            )
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('Follow-up suggestion dismissed.')",
                timeout=3000,
            )
            after_escape = page.evaluate(
                """
                () => ({
                  inputValue: document.getElementById('chat-input').value,
                  ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                  hintText: document.getElementById('chat-followup-ghost-hint').textContent,
                  describedBy: document.getElementById('chat-input').getAttribute('aria-describedby'),
                  politeStatus: document.getElementById('hugur-a11y-live-polite')
                    ? document.getElementById('hugur-a11y-live-polite').textContent
                    : '',
                })
                """
            )
            self.assertEqual(after_escape["inputValue"], "")
            self.assertTrue(after_escape["ghostHidden"])
            self.assertEqual(after_escape["hintText"], "")
            self.assertIsNone(after_escape["describedBy"])
            self.assertIn(
                "Follow-up suggestion dismissed.", after_escape["politeStatus"]
            )

            # 5. Negative control: contextMentionsPopup hides ghost and strips aria-describedby.
            page.evaluate(
                """
                () => {
                  setComposerFollowupGhostText('Compare index sizes');
                  const popup = document.getElementById('context-mentions-popup');
                  if (popup) popup.classList.remove('hidden');
                  syncComposerFollowupGhost();
                }
                """
            )
            popup_state = page.evaluate(
                """
                () => ({
                  ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                  describedBy: document.getElementById('chat-input').getAttribute('aria-describedby'),
                })
                """
            )
            self.assertTrue(popup_state["ghostHidden"])
            self.assertIsNone(popup_state["describedBy"])

            # 6. Negative control: non-empty input preserves normal ArrowRight caret navigation.
            page.evaluate(
                """
                () => {
                  const popup = document.getElementById('context-mentions-popup');
                  if (popup) popup.classList.add('hidden');
                  const input = document.getElementById('chat-input');
                  input.value = 'abc';
                  input.focus();
                  input.setSelectionRange(0, 0);
                  setComposerFollowupGhostText('Should not overwrite typed text');
                }
                """
            )
            page.keyboard.press("ArrowRight")
            caret_state = page.evaluate(
                """
                () => {
                  const input = document.getElementById('chat-input');
                  return {
                    value: input.value,
                    selectionStart: input.selectionStart,
                    ghostHidden: document.getElementById('chat-followup-ghost').classList.contains('hidden'),
                  };
                }
                """
            )
            self.assertEqual(caret_state["value"], "abc")
            self.assertEqual(caret_state["selectionStart"], 1)
            self.assertTrue(caret_state["ghostHidden"])

            # 7. Negative control: IME compositionstart hides ghost and clears aria-describedby.
            ime_state = page.evaluate(
                """
                () => {
                  const input = document.getElementById('chat-input');
                  input.value = '';
                  setComposerFollowupGhostText('Check IME suppression');
                  const beforeHidden = document.getElementById('chat-followup-ghost').classList.contains('hidden');
                  input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
                  const duringHidden = document.getElementById('chat-followup-ghost').classList.contains('hidden');
                  const duringDescribedBy = input.getAttribute('aria-describedby');
                  input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
                  const afterHidden = document.getElementById('chat-followup-ghost').classList.contains('hidden');
                  return { beforeHidden, duringHidden, duringDescribedBy, afterHidden };
                }
                """
            )
            self.assertFalse(ime_state["beforeHidden"])
            self.assertTrue(ime_state["duringHidden"])
            self.assertIsNone(ime_state["duringDescribedBy"])
            self.assertFalse(ime_state["afterHidden"])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
