"""Playwright browser smoke tests for HUGUR Studio Command Palette, shortcuts, and chat drafts."""

from __future__ import annotations

import functools
import http.server
import json
import os
import socketserver
import threading
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _MockStudioHandler(http.server.SimpleHTTPRequestHandler):
    """Serves desktop/ui static assets and lightweight mocked /api/* responses."""

    stop_requests: list[str] = []
    get_requests: list[str] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # client disconnected while response was being written

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        self.__class__.get_requests.append(path)
        if path == "/api/status":
            self._send_json(
                {"ok": True, "ready": True, "version": "1.5.4-beta.1", "offline": False}
            )
            return
        if path == "/api/preflight":
            self._send_json(
                {
                    "success": True,
                    "ready": True,
                    "ollama": {"running": True},
                    "models": [],
                }
            )
            return
        if path == "/api/models":
            self._send_json(
                {
                    "success": True,
                    "models": [{"name": "llama3.2:3b", "size": 2_000_000_000}],
                }
            )
            return
        if path == "/api/cloud/models":
            self._send_json({"success": True, "providers": []})
            return
        if path.startswith("/api/"):
            self._send_json(
                {
                    "success": True,
                    "items": [],
                    "projects": [],
                    "skills": [],
                    "servers": [],
                    "roles": [],
                    "roster": [],
                    "available_models": [],
                }
            )
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        if path in ("/api/chat/stop", "/api/chat/abort"):
            self.__class__.stop_requests.append(path)
            self._send_json({"success": True, "stopped": True})
            return
        self._send_json({"success": True})


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = os.name != "nt"


class TestDesktopCommandPaletteStatic(unittest.TestCase):
    """Zero-dependency static checks that run in all CI environments (with or without Playwright)."""

    def test_index_html_declares_command_palette_and_shortcuts_modals(self) -> None:
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        for element_id in (
            'id="command-palette-modal"',
            'id="command-palette-input"',
            'id="command-palette-list"',
            'id="shortcuts-help-modal"',
            'id="shortcuts-help-list"',
            'id="btn-close-shortcuts-modal"',
        ):
            self.assertIn(element_id, html)

    def test_style_css_defines_command_palette_and_shortcuts_styles(self) -> None:
        css_parts = [(UI_DIR / "style.css").read_text(encoding="utf-8")]
        styles_dir = UI_DIR / "styles"
        if styles_dir.is_dir():
            css_parts.extend(
                p.read_text(encoding="utf-8") for p in sorted(styles_dir.rglob("*.css"))
            )
        css = "\n".join(css_parts)
        for selector in (
            ".command-palette-card",
            ".command-palette-item.active",
            ".command-palette-footer",
            ".shortcuts-help-card",
            ".shortcuts-help-row",
        ):
            self.assertIn(selector, css)

    def test_app_js_wires_shortcuts_registry_palette_and_chat_drafts(self) -> None:
        js = read_desktop_ui_js()
        for symbol in (
            "const KEYBOARD_SHORTCUTS =",
            'const CHAT_DRAFTS_STORAGE_KEY = "pai_chat_drafts"',
            "function openCommandPalette(",
            "function closeCommandPalette(",
            "function toggleCommandPalette(",
            "function openShortcutsHelpModal(",
            "function toggleShortcutsHelpModal(",
            "function hasOpenOverlayForEscape(",
            "function saveChatDrafts(",
            "function loadChatDrafts(",
            "function setChatDraft(",
            "function clearChatDraft(",
        ):
            self.assertIn(symbol, js)

    def test_startup_omits_live_environment_telemetry_and_preserves_weather_command(
        self,
    ) -> None:
        js = read_desktop_ui_js()
        self.assertNotIn("initLiveEnvironmentTelemetry", js)
        self.assertIn('cmd: "/weather"', js)

    def test_theme_toggle_tooltip_and_sync_modal_guard_symbols(self) -> None:
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn(
            'id="btn-theme-mode-toggle" class="theme-toggle-btn" title="Toggle Light / Dark Workstation Mode (Ctrl+Shift+D)"',
            html,
        )
        self.assertNotIn(
            'title="Toggle Light / Dark Workstation Mode (Ctrl+Shift+L)"',
            html,
        )
        js = read_desktop_ui_js()
        for symbol in (
            "function getTopModal(",
            "function hasOpenModal(",
            "function closeModal(",
            "function shouldBlockGlobalShortcutForModal(",
        ):
            self.assertIn(symbol, js)


class TestDesktopCommandPaletteAndDrafts(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pw = None
        cls.browser = None
        cls.httpd = None
        cls.pw, cls.browser = start_playwright_chromium()
        _MockStudioHandler.stop_requests = []
        _MockStudioHandler.get_requests = []
        handler = functools.partial(_MockStudioHandler, directory=str(UI_DIR))
        try:
            cls.httpd = _ReusableTCPServer(("127.0.0.1", 0), handler)
            cls.port = cls.httpd.server_address[1]
            cls.server_thread = threading.Thread(
                target=cls.httpd.serve_forever, daemon=True
            )
            cls.server_thread.start()
        except BaseException:
            stop_playwright_chromium(cls.pw, cls.browser)
            cls.pw = None
            cls.browser = None
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        cls.browser = None
        cls.pw = None
        if getattr(cls, "httpd", None):
            cls.httpd.shutdown()
            cls.httpd.server_close()
            cls.httpd = None

    def setUp(self) -> None:
        _MockStudioHandler.stop_requests.clear()
        _MockStudioHandler.get_requests.clear()
        self.context = self.browser.new_context(viewport={"width": 1366, "height": 860})
        self.page = self.context.new_page()
        self.page_errors: list[str] = []
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        url = (
            f"http://127.0.0.1:{self.port}/index.html#token=testtoken&port={self.port}"
        )
        self.page.goto(url, wait_until="domcontentloaded")
        self.page.wait_for_function(
            "() => { const o = document.getElementById('startup-resource-overlay'); return !o || o.style.display === 'none'; }",
            timeout=15000,
        )
        # Ensure clean localStorage state
        self.page.evaluate("() => { localStorage.clear(); }")
        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_function(
            "() => { const o = document.getElementById('startup-resource-overlay'); return !o || o.style.display === 'none'; }",
            timeout=15000,
        )

    def tearDown(self) -> None:
        self.context.close()

    def test_command_palette_filter_navigate_and_select(self) -> None:
        page = self.page
        page.keyboard.press("Control+k")
        palette = page.locator("#command-palette-modal")
        self.assertFalse("hidden" in (palette.get_attribute("class") or ""))

        # Default groups should include Actions, Saved Chats, Switch Model
        titles = page.locator(".command-palette-group-title").all_inner_texts()
        titles_upper = [t.strip().upper() for t in titles]
        self.assertIn("ACTIONS", titles_upper)
        self.assertIn("SAVED CHATS", titles_upper)
        self.assertIn("SWITCH MODEL", titles_upper)

        # Filter to Fast strategy model and select with Enter
        page.fill("#command-palette-input", "Fast (Speed")
        items = page.locator(".command-palette-item")
        self.assertGreaterEqual(items.count(), 1)
        page.keyboard.press("Enter")
        self.assertIn("hidden", palette.get_attribute("class") or "")
        selected_model = page.eval_on_selector("#header-model-select", "el => el.value")
        self.assertEqual(selected_model, "auto:fast")

        # Open again, search for /doctor command, select it -> populates #chat-input
        page.keyboard.press("Control+k")
        page.fill("#command-palette-input", "/doctor")
        page.keyboard.press("Enter")
        self.assertEqual(page.input_value("#chat-input"), "/doctor")

        # Open again and close with Escape
        page.keyboard.press("Control+k")
        self.assertFalse("hidden" in (palette.get_attribute("class") or ""))
        page.keyboard.press("Escape")
        self.assertIn("hidden", palette.get_attribute("class") or "")
        self.assertEqual(self.page_errors, [])

    def test_ctrl_n_creates_new_session_and_switches_to_chat(self) -> None:
        page = self.page
        # Switch away from Chat tab first (Ctrl+8 -> Settings)
        page.locator("body").click(position={"x": 10, "y": 10})
        page.keyboard.press("Control+8")
        self.assertIn(
            "active", page.locator("#view-settings").get_attribute("class") or ""
        )

        before_count = page.evaluate("() => chatSessions.length")
        page.keyboard.press("Control+n")
        after_count = page.evaluate("() => chatSessions.length")
        self.assertEqual(after_count, before_count + 1)
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")
        self.assertEqual(self.page_errors, [])

    def test_shortcuts_modal_and_help_command_parity(self) -> None:
        page = self.page
        shortcuts_modal = page.locator("#shortcuts-help-modal")

        # Typing '?' inside #chat-input must NOT open shortcuts modal
        page.locator("#chat-input").click()
        page.keyboard.type("?")
        self.assertIn("hidden", shortcuts_modal.get_attribute("class") or "")
        self.assertEqual(page.input_value("#chat-input"), "?")

        # Clear input and test Ctrl+/ toggles modal
        page.fill("#chat-input", "")
        page.keyboard.press("Control+/")
        self.assertFalse("hidden" in (shortcuts_modal.get_attribute("class") or ""))
        modal_keys = [
            k.strip()
            for k in page.locator("#shortcuts-help-list kbd").all_inner_texts()
        ]
        expected_keys = [
            "Ctrl+K",
            "Ctrl+N",
            "Ctrl+/",
            "Ctrl+B",
            "Ctrl+Shift+D",
            "Ctrl+Shift+L",
            "Ctrl+1..8",
            "Enter",
            "Shift+Enter",
            "ArrowUp",
            "Escape",
            "Ctrl+S",
        ]
        for key in expected_keys:
            self.assertIn(key, modal_keys)
        self.assertNotIn(
            "? outside inputs", page.locator("#shortcuts-help-list").inner_text()
        )

        # Escape closes shortcuts modal
        page.keyboard.press("Escape")
        self.assertIn("hidden", shortcuts_modal.get_attribute("class") or "")

        # Bare '?' outside inputs must NOT open shortcuts modal (WCAG 2.2 SC 2.1.4)
        page.evaluate("() => document.activeElement?.blur()")
        page.keyboard.press("?")
        self.assertIn("hidden", shortcuts_modal.get_attribute("class") or "")

        # Run /help in chat and verify every shortcut key appears in rendered output
        page.fill("#chat-input", "/help")
        page.locator("#chat-input").press("Enter")
        help_text = page.locator("#messages-list").inner_text()
        self.assertIn("Keyboard Shortcuts", help_text)
        self.assertNotIn("? outside inputs", help_text)
        for key in expected_keys:
            self.assertIn(key, help_text)
        self.assertEqual(self.page_errors, [])

    def test_escape_precedence_and_generation_abort(self) -> None:
        page = self.page
        # Simulate an active chat generation job for the current session
        page.evaluate("""() => {
            const botId = 'msg-sim-gen';
            appendAssistantPlaceholder(botId, false);
            const ctrl = new AbortController();
            activeChatJobs.set('task_sim_1', {
                taskId: 'task_sim_1',
                targetSessionId: activeSessionId,
                botMsgId: botId,
                promptToSend: 'Explain KV cache',
                abortController: ctrl,
                isTeam: false,
            });
            setSendButtonState('generating');
        }""")

        # Open Command Palette while generating -> Escape must close palette ONLY, NOT abort
        page.keyboard.press("Control+k")
        self.assertFalse(
            "hidden"
            in (page.locator("#command-palette-modal").get_attribute("class") or "")
        )
        page.keyboard.press("Escape")
        self.assertIn(
            "hidden",
            page.locator("#command-palette-modal").get_attribute("class") or "",
        )
        still_generating = page.evaluate(
            "() => isSessionGenerating(activeSessionId) && activeChatJobs.has('task_sim_1')"
        )
        self.assertTrue(still_generating)
        self.assertEqual(_MockStudioHandler.stop_requests, [])

        # Open slash popup while generating -> Escape must close popup ONLY, NOT abort
        page.locator("#chat-input").click()
        page.fill("#chat-input", "/he")
        self.assertFalse(
            "hidden"
            in (page.locator("#slash-commands-popup").get_attribute("class") or "")
        )
        page.keyboard.press("Escape")
        self.assertIn(
            "hidden", page.locator("#slash-commands-popup").get_attribute("class") or ""
        )
        still_generating = page.evaluate(
            "() => isSessionGenerating(activeSessionId) && activeChatJobs.has('task_sim_1')"
        )
        self.assertTrue(still_generating)
        self.assertEqual(_MockStudioHandler.stop_requests, [])

        # Now with no modal/popup open, Escape MUST abort active generation
        page.keyboard.press("Escape")
        page.wait_for_function(
            "() => !isSessionGenerating(activeSessionId) && !activeChatJobs.has('task_sim_1')",
            timeout=5000,
        )
        self.assertNotIn(
            "btn-stop-mode", page.locator("#btn-send").get_attribute("class") or ""
        )
        self.assertTrue(
            any(
                p in ("/api/chat/stop", "/api/chat/abort")
                for p in _MockStudioHandler.stop_requests
            )
        )
        self.assertEqual(self.page_errors, [])

    def test_per_session_drafts_isolation_and_cleanup(self) -> None:
        page = self.page
        session_a = page.evaluate("() => activeSessionId")

        # Type draft in Session A
        page.fill("#chat-input", "Draft for session A\nSecond line")
        drafts_a = page.evaluate(
            "() => JSON.parse(localStorage.getItem('pai_chat_drafts') || '{}')"
        )
        self.assertEqual(drafts_a.get(session_a), "Draft for session A\nSecond line")

        # Create Session B via Ctrl+N -> composer clears, Session A draft preserved
        page.keyboard.press("Control+n")
        session_b = page.evaluate("() => activeSessionId")
        self.assertNotEqual(session_a, session_b)
        self.assertEqual(page.input_value("#chat-input"), "")

        # Command Palette should label Session A with "Draft saved"
        page.keyboard.press("Control+k")
        palette_text = page.locator("#command-palette-list").inner_text()
        self.assertIn("Draft saved", palette_text)
        page.keyboard.press("Escape")

        # Type distinct draft in Session B
        page.fill("#chat-input", "Draft for session B")

        # Switch back to Session A -> restores A's draft
        page.evaluate("(id) => switchChatSession(id)", session_a)
        self.assertEqual(
            page.input_value("#chat-input"), "Draft for session A\nSecond line"
        )

        # Switch to Session B -> restores B's draft
        page.evaluate("(id) => switchChatSession(id)", session_b)
        self.assertEqual(page.input_value("#chat-input"), "Draft for session B")

        # Sending /help clears Session B's draft
        page.fill("#chat-input", "/help")
        page.locator("#chat-input").press("Enter")
        drafts_after_send = page.evaluate(
            "() => JSON.parse(localStorage.getItem('pai_chat_drafts') || '{}')"
        )
        self.assertNotIn(session_b, drafts_after_send)
        self.assertEqual(
            drafts_after_send.get(session_a), "Draft for session A\nSecond line"
        )

        # Deleting Session A removes its draft from localStorage
        page.evaluate("(id) => deleteChatSession(id)", session_a)
        drafts_after_del = page.evaluate(
            "() => JSON.parse(localStorage.getItem('pai_chat_drafts') || '{}')"
        )
        self.assertNotIn(session_a, drafts_after_del)

        # QuotaExceededError on localStorage.setItem must not break typing
        page.evaluate("""() => {
            Storage.prototype._origSetItem = Storage.prototype.setItem;
            Storage.prototype.setItem = function() { throw new DOMException('QuotaExceededError'); };
        }""")
        page.fill("#chat-input", "Still works despite quota error")
        self.assertEqual(
            page.input_value("#chat-input"), "Still works despite quota error"
        )
        page.evaluate(
            "() => { if (Storage.prototype._origSetItem) Storage.prototype.setItem = Storage.prototype._origSetItem; }"
        )
        self.assertEqual(self.page_errors, [])

    def test_existing_shortcuts_preserved(self) -> None:
        page = self.page
        # Ctrl+B toggles sidebar collapse
        sidebar_before = page.locator("#app-sidebar").get_attribute("class") or ""
        page.keyboard.press("Control+b")
        sidebar_after = page.locator("#app-sidebar").get_attribute("class") or ""
        self.assertNotEqual("collapsed" in sidebar_before, "collapsed" in sidebar_after)

        # Ctrl+Shift+D toggles light/dark theme (Ctrl+Shift+L is Developer Logs)
        is_light_before = page.locator("html").get_attribute("data-theme") == "light"
        page.keyboard.press("Control+Shift+D")
        is_light_after = page.locator("html").get_attribute("data-theme") == "light"
        self.assertNotEqual(is_light_before, is_light_after)
        self.assertEqual(self.page_errors, [])

    def test_startup_negative_control_no_page_errors_and_zero_weather_requests(
        self,
    ) -> None:
        page = self.page
        # Allow deferred startup hydration (setTimeout(..., 0) -> hydrateDeferredStartupCatalogs)
        # to complete before checking page errors and recorded API traffic.
        page.wait_for_timeout(
            300
        )  # allow-fixed-wait: negative timing check allowing deferred startup hydration to complete and confirming zero weather requests
        self.assertEqual(self.page_errors, [])
        weather_requests = [
            path
            for path in _MockStudioHandler.get_requests
            if path.startswith("/api/weather")
        ]
        self.assertEqual(weather_requests, [])

        # On-demand /weather [city] slash command must remain available in Chat.
        page.locator("#chat-input").click()
        page.fill("#chat-input", "/weather")
        popup = page.locator("#slash-commands-popup")
        self.assertFalse("hidden" in (popup.get_attribute("class") or ""))
        self.assertIn("/weather", popup.inner_text())
        page.keyboard.press("Escape")
        self.assertEqual(self.page_errors, [])

    def test_command_palette_focus_retention_and_fallback_restoration(self) -> None:
        page = self.page
        settle_js = (
            "() => new Promise(resolve => requestAnimationFrame(() => "
            "requestAnimationFrame(() => resolve({"
            "activeId: document.activeElement ? document.activeElement.id : null, "
            "appInert: Boolean(document.querySelector('.app-container')?.inert)"
            "}))))"
        )

        # 1. Selecting a Slash Command item leaves focus in #chat-input
        page.locator("#btn-theme-mode-toggle").focus()
        page.keyboard.press("Control+k")
        page.fill("#command-palette-input", "/doctor")
        page.keyboard.press("Enter")
        state = page.evaluate(settle_js)
        self.assertEqual(state["activeId"], "chat-input")
        self.assertFalse(state["appInert"])
        self.assertEqual(page.input_value("#chat-input"), "/doctor")

        # 2. Selecting a Saved Chat item leaves focus in #chat-input
        page.evaluate("""() => {
            if (typeof chatSessions !== 'undefined' && chatSessions.length > 0) {
                chatSessions[0].title = 'Saved Focus Target Chat';
            }
            createNewChatSession();
        }""")
        page.locator("#btn-theme-mode-toggle").focus()
        page.keyboard.press("Control+k")
        page.fill("#command-palette-input", "Saved Focus Target Chat")
        page.keyboard.press("Enter")
        state = page.evaluate(settle_js)
        self.assertEqual(state["activeId"], "chat-input")
        self.assertFalse(state["appInert"])

        # 3. Selecting a non-focusing item restores focus to the prior control
        page.locator("#btn-theme-mode-toggle").focus()
        is_light_before = page.locator("html").get_attribute("data-theme") == "light"
        page.keyboard.press("Control+k")
        page.fill("#command-palette-input", "Toggle Dark / Light Theme")
        page.keyboard.press("Enter")
        state = page.evaluate(settle_js)
        is_light_after = page.locator("html").get_attribute("data-theme") == "light"
        self.assertNotEqual(is_light_before, is_light_after)
        self.assertEqual(state["activeId"], "btn-theme-mode-toggle")
        self.assertFalse(state["appInert"])
        self.assertEqual(self.page_errors, [])

    def test_modal_shortcut_isolation_and_topmost_toggle_close(self) -> None:
        page = self.page
        confirmation_modal_ids = [
            "online-consent-modal",
            "pai-dialog-modal",
            "model-delete-confirm-modal",
            "api-key-remove-modal",
        ]

        for modal_id in confirmation_modal_ids:
            page.evaluate(
                """(id) => {
                    const m = document.getElementById(id);
                    if (m) m.classList.remove('hidden');
                }""",
                modal_id,
            )
            page.evaluate(
                "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
            )

            before_sessions = page.evaluate("() => chatSessions.length")
            before_theme = page.locator("html").get_attribute("data-theme")
            before_sidebar = page.locator("#app-sidebar").get_attribute("class") or ""
            before_drawer = (
                page.locator("#developer-log-drawer").get_attribute("class") or ""
            )

            for chord in (
                "Control+n",
                "Control+b",
                "Control+Shift+D",
                "Control+Shift+L",
                "Control+2",
                "Meta+2",
                "Control+k",
                "Control+/",
                "?",
            ):
                page.keyboard.press(chord)

            self.assertIn(
                "active",
                page.locator("#view-chat").get_attribute("class") or "",
                f"Tab changed while {modal_id} was open",
            )
            self.assertEqual(
                page.evaluate("() => chatSessions.length"),
                before_sessions,
                f"New chat created while {modal_id} was open",
            )
            self.assertEqual(
                page.locator("html").get_attribute("data-theme"),
                before_theme,
                f"Theme toggled while {modal_id} was open",
            )
            self.assertEqual(
                "collapsed"
                in (page.locator("#app-sidebar").get_attribute("class") or ""),
                "collapsed" in before_sidebar,
                f"Sidebar toggled while {modal_id} was open",
            )
            self.assertEqual(
                "hidden"
                in (page.locator("#developer-log-drawer").get_attribute("class") or ""),
                "hidden" in before_drawer,
                f"Developer Logs drawer toggled while {modal_id} was open",
            )
            self.assertIn(
                "hidden",
                page.locator("#command-palette-modal").get_attribute("class") or "",
                f"Command Palette opened while {modal_id} was open",
            )
            self.assertIn(
                "hidden",
                page.locator("#shortcuts-help-modal").get_attribute("class") or "",
                f"Shortcuts Help modal opened while {modal_id} was open",
            )

            page.evaluate(
                """(id) => {
                    const m = document.getElementById(id);
                    if (m) m.classList.add('hidden');
                }""",
                modal_id,
            )
            page.evaluate(
                "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
            )

        # Ctrl+K closes #command-palette-modal when it is topmost
        palette = page.locator("#command-palette-modal")
        page.keyboard.press("Control+k")
        self.assertFalse("hidden" in (palette.get_attribute("class") or ""))
        page.keyboard.press("Control+k")
        self.assertIn("hidden", palette.get_attribute("class") or "")

        # Ctrl+/ closes #shortcuts-help-modal when it is topmost
        shortcuts_modal = page.locator("#shortcuts-help-modal")
        page.keyboard.press("Control+/")
        self.assertFalse("hidden" in (shortcuts_modal.get_attribute("class") or ""))
        page.keyboard.press("Control+/")
        self.assertIn("hidden", shortcuts_modal.get_attribute("class") or "")
        self.assertEqual(self.page_errors, [])

    def test_cmd_tab_shortcuts_editable_targets_and_theme_tooltip(self) -> None:
        page = self.page

        # Tooltip matches Ctrl+Shift+D
        self.assertEqual(
            page.locator("#btn-theme-mode-toggle").get_attribute("title"),
            "Toggle Light / Dark Workstation Mode (Ctrl+Shift+D)",
        )

        # Cmd+2 (metaKey: true) outside editable targets switches to Cowork tab
        page.evaluate("() => document.activeElement?.blur()")
        page.keyboard.press("Meta+2")
        self.assertIn(
            "active", page.locator("#view-cowork").get_attribute("class") or ""
        )

        # Cmd+1 switches back to Chat tab
        page.keyboard.press("Meta+1")
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")

        # Ctrl+2 and Cmd+2 inside a SELECT element must NOT switch tabs
        page.locator("#header-model-select").focus()
        page.keyboard.press("Control+2")
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")
        page.keyboard.press("Meta+2")
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")

        # Ctrl+2 and Cmd+2 inside a contenteditable element must NOT switch tabs
        page.evaluate("""() => {
            const el = document.createElement('div');
            el.id = 'test-contenteditable-target';
            el.setAttribute('contenteditable', 'true');
            el.setAttribute('tabindex', '0');
            el.textContent = 'Editable note';
            document.querySelector('.app-container').appendChild(el);
            el.focus();
        }""")
        page.keyboard.press("Control+2")
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")
        page.keyboard.press("Meta+2")
        self.assertIn("active", page.locator("#view-chat").get_attribute("class") or "")
        page.evaluate(
            "() => document.getElementById('test-contenteditable-target')?.remove()"
        )
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
