"""Automated DOM and live Chromium accessibility tests for dictation audio notices (T185).

Verifies:
1. `#composer-audio-notice` uses `role="region"` + `aria-label="Audio status notice"`
   without `role="status"`, `aria-live`, or `aria-atomic` on the interactive container
   (WCAG 2.2 SC 4.1.2 / SC 4.1.3), and `#audio-voice-settings-card h3` carries
   `tabindex="-1"`.
2. `showComposerAudioNotice()` routes `warn` notices through `HugurA11y.announceAlert`
   (`#hugur-a11y-live-assertive`) and `info` notices through `HugurA11y.announceStatus`
   (`#hugur-a11y-live-polite`) using `textContent` only.
3. Keyboard focus is preserved across dismiss, refresh (in-flight, unavailable, ready),
   retry (in-flight, failed, succeeded), and settings navigation without dropping to
   `BODY` (WCAG 2.2 SC 2.4.3), while programmatic updates outside the notice never
   steal focus and `aria-disabled="true"` blocks duplicate async activation.
"""

from __future__ import annotations

import json
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
VIEWS_CSS = UI_DIR / "styles" / "views.css"


class _MockAudioBridgeState:
    """Thread-safe controllable mock state for `/api/audio/*` endpoints."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stt_available = False
        self.install_status = "idle"
        self.install_requests = 0
        self.audio_status_calls = 0
        self.status_gate: threading.Event | None = None
        self.status_started: threading.Event | None = None
        self.transcription_calls = 0
        self.transcription_status = 503
        self.transcription_payload: dict[str, Any] = {
            "success": False,
            "error": "Local Whisper model 'base' is not cached offline.",
        }
        self.transcription_gate: threading.Event | None = None
        self.transcription_started: threading.Event | None = None

    def reset(self) -> None:
        with self.lock:
            self.stt_available = False
            self.install_status = "idle"
            self.install_requests = 0
            self.audio_status_calls = 0
            self.status_gate = None
            self.status_started = None
            self.transcription_calls = 0
            self.transcription_status = 503
            self.transcription_payload = {
                "success": False,
                "error": "Local Whisper model 'base' is not cached offline.",
            }
            self.transcription_gate = None
            self.transcription_started = None


def _make_handler_class(
    state: _MockAudioBridgeState,
) -> type[SimpleHTTPRequestHandler]:
    class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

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
                if path == "/api/history":
                    self._send_json({"success": True, "conversations": []})
                    return
                if path == "/api/settings":
                    self._send_json({"success": True, "settings": {}})
                    return
                if path == "/api/audio/status":
                    with state.lock:
                        state.audio_status_calls += 1
                        started = state.status_started
                        gate = state.status_gate
                    if started is not None:
                        started.set()
                    if gate is not None:
                        gate.wait(timeout=5.0)
                    with state.lock:
                        stt_ready = state.stt_available
                        install_state = state.install_status
                    self._send_json(
                        {
                            "success": True,
                            "local_only": True,
                            "stt": {
                                "available": stt_ready,
                                "engine": "faster-whisper" if stt_ready else None,
                                "engines": ["faster-whisper"] if stt_ready else [],
                                "models": ["tiny", "base", "small", "medium"],
                                "default_model": "base",
                                "install": {
                                    "status": install_state,
                                    "message": "mock install failure"
                                    if install_state == "failed"
                                    else "",
                                },
                                "setup_instructions": ""
                                if stt_ready
                                else "Install faster-whisper locally.",
                            },
                            "tts": {
                                "available": False,
                                "engine": None,
                                "engines": [],
                                "voices": [],
                            },
                        }
                    )
                    return
                if path == "/api/runtime/telemetry/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    return
                self._send_json({"success": True})
                return
            super().do_GET()

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                self.rfile.read(length)
            if path == "/api/audio/install_stt":
                with state.lock:
                    state.install_requests += 1
                    install_state = state.install_status
                    if install_state != "failed":
                        state.install_status = "ready"
                        state.stt_available = True
                self._send_json({"success": True, "status": "installing"}, status=202)
                return
            if path == "/api/audio/transcriptions":
                with state.lock:
                    state.transcription_calls += 1
                    started = state.transcription_started
                    gate = state.transcription_gate
                if started is not None:
                    started.set()
                if gate is not None:
                    gate.wait(timeout=5.0)
                with state.lock:
                    status = state.transcription_status
                    payload = dict(state.transcription_payload)
                self._send_json(payload, status=status)
                return
            self._send_json({"success": True})

    return _MockDesktopBridgeHandler


class TestDictationRecoveryNoticeA11yStatic(unittest.TestCase):
    """Static HTML and CSS contract checks for dictation audio notice accessibility."""

    def test_composer_audio_notice_uses_region_without_live_attributes(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        match = re.search(r'<div[^>]+id="composer-audio-notice"[^>]*>', html)
        self.assertIsNotNone(match, "Missing #composer-audio-notice element")
        tag = match.group(0)
        self.assertIn('role="region"', tag)
        self.assertIn('aria-label="Audio status notice"', tag)
        self.assertNotIn('role="status"', tag)
        self.assertNotIn("aria-live", tag)
        self.assertNotIn("aria-atomic", tag)

    def test_audio_settings_heading_is_programmatically_focusable(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        card_idx = html.index('id="audio-voice-settings-card"')
        snippet = html[card_idx : card_idx + 900]
        self.assertRegex(snippet, r'<h3[^>]+tabindex="-1"')
        self.assertIn('id="btn-refresh-audio-status"', snippet)

    def test_aria_disabled_notice_button_styles_present(self) -> None:
        from tests._ui_modules import read_all_views_css_source

        css = read_all_views_css_source()
        self.assertIn('.composer-audio-notice-btn[aria-disabled="true"]', css)


class TestDictationRecoveryNoticeA11yBrowser(unittest.TestCase):
    """Live headless Chromium verification for focus retention and HugurA11y routing."""

    state: _MockAudioBridgeState
    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    pw: Any = None
    browser: Any = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
        cls.state = _MockAudioBridgeState()
        handler_cls = _make_handler_class(cls.state)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls.pw, cls.browser)
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
        if hasattr(cls, "server_thread"):
            cls.server_thread.join(timeout=3)

    def setUp(self) -> None:
        self.state.reset()
        self.context = self.browser.new_context(
            viewport={"width": 1280, "height": 800},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(f"{self.base_url}/index.html", wait_until="load")
        self.page.wait_for_function(
            "typeof showComposerAudioNotice === 'function' "
            "&& typeof hideComposerAudioNotice === 'function' "
            "&& typeof openAudioSettings === 'function' "
            "&& typeof _showDictationPreflightNotice === 'function' "
            "&& typeof _showDictationRecoveryNotice === 'function' "
            "&& window.HugurA11y && document.getElementById('hugur-a11y-live-polite') "
            "&& document.getElementById('hugur-a11y-live-assertive')"
        )
        # Ensure chat tab is active and no onboarding overlay obscures composer
        self.page.evaluate(
            """() => {
                if (typeof switchTab === 'function') switchTab('chat');
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
            }"""
        )

    def tearDown(self) -> None:
        self.context.close()

    def test_install_button_success_and_failure_states(self) -> None:
        self.page.evaluate("() => _showDictationPreflightNotice('No STT runtime')")
        button = self.page.locator("#btn-audio-notice-install-stt")
        self.assertTrue(button.is_visible())
        button.click()
        self.page.wait_for_function(
            "() => document.getElementById('composer-audio-notice-text').textContent.includes('installed')"
        )
        self.assertEqual(self.state.install_requests, 1)

        with self.state.lock:
            self.state.install_status = "failed"
            self.state.stt_available = False
        self.page.evaluate("() => _showDictationPreflightNotice('No STT runtime')")
        self.page.locator("#btn-audio-notice-install-stt").click()
        self.page.wait_for_function(
            "() => document.getElementById('composer-audio-notice-text').textContent.includes('mock install failure')"
        )
        self.assertTrue(self.page.locator("#btn-audio-notice-install-stt").is_enabled())
        self.assertEqual(self.state.install_requests, 2)

    def test_live_region_routing_warn_assertive_and_info_polite(self) -> None:
        xss_warn = "Mic unavailable <img src=x onerror=alert(1)>"
        self.page.evaluate(
            "(msg) => showComposerAudioNotice(msg, 'warn')",
            xss_warn,
        )
        self.page.wait_for_function(
            "(expected) => document.getElementById('hugur-a11y-live-assertive').textContent === expected",
            arg=xss_warn,
        )
        notice_imgs = self.page.evaluate(
            "() => document.getElementById('composer-audio-notice').querySelectorAll('img').length"
        )
        self.assertEqual(notice_imgs, 0)
        assertive_imgs = self.page.evaluate(
            "() => document.getElementById('hugur-a11y-live-assertive').querySelectorAll('img').length"
        )
        self.assertEqual(assertive_imgs, 0)

        info_msg = "Local speech-to-text is ready."
        self.page.evaluate(
            "(msg) => showComposerAudioNotice(msg, 'info')",
            info_msg,
        )
        self.page.wait_for_function(
            "(expected) => document.getElementById('hugur-a11y-live-polite').textContent === expected",
            arg=info_msg,
        )

    def test_dismiss_restores_focus_to_chat_input_and_falls_back_to_dictate(
        self,
    ) -> None:
        self.page.evaluate("() => _showDictationPreflightNotice('No STT runtime')")
        self.page.locator("#btn-dismiss-audio-notice").focus()
        self.page.keyboard.press("Enter")

        hidden = self.page.evaluate(
            "() => document.getElementById('composer-audio-notice').classList.contains('hidden')"
        )
        self.assertTrue(hidden)
        active_id = self.page.evaluate("() => document.activeElement?.id || ''")
        self.assertEqual(active_id, "chat-input")

        # Fallback to #btn-dictate when #chat-input is disabled
        self.page.evaluate(
            """() => {
                document.getElementById('chat-input').disabled = true;
                _showDictationPreflightNotice('No STT runtime');
            }"""
        )
        self.page.locator("#btn-dismiss-audio-notice").focus()
        self.page.keyboard.press("Enter")
        active_id = self.page.evaluate("() => document.activeElement?.id || ''")
        self.assertEqual(active_id, "btn-dictate")

    def test_refresh_keeps_focus_in_flight_and_handles_unavailable_and_ready(
        self,
    ) -> None:
        # Gate the first refresh so we can assert in-flight focus and duplicate-click guard
        started = threading.Event()
        gate = threading.Event()
        with self.state.lock:
            self.state.stt_available = False
            self.state.audio_status_calls = 0
            self.state.status_started = started
            self.state.status_gate = gate

        self.page.evaluate("() => _showDictationPreflightNotice('No STT runtime')")
        self.page.locator("#btn-audio-notice-refresh").focus()
        self.page.keyboard.press("Enter")
        self.assertTrue(started.wait(timeout=3.0), "Expected /api/audio/status request")

        in_flight = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-audio-notice-refresh');
                return {
                    activeId: document.activeElement?.id || '',
                    ariaDisabled: btn?.getAttribute('aria-disabled'),
                    nativeDisabled: Boolean(btn?.disabled),
                    text: btn?.textContent || '',
                };
            }"""
        )
        self.assertEqual(in_flight["activeId"], "btn-audio-notice-refresh")
        self.assertEqual(in_flight["ariaDisabled"], "true")
        self.assertFalse(in_flight["nativeDisabled"])
        self.assertEqual(in_flight["text"], "Checking...")

        # Negative control: pressing Enter again while in-flight must NOT fire a duplicate request
        self.page.keyboard.press("Enter")
        with self.state.lock:
            self.assertEqual(self.state.audio_status_calls, 1)

        # Release first refresh (STT still unavailable) -> focus restored to #btn-audio-notice-refresh
        gate.set()
        self.page.wait_for_function(
            "() => document.getElementById('btn-audio-notice-refresh')?.textContent === 'Refresh Status'"
        )
        after_unavail = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-audio-notice-refresh');
                return {
                    activeId: document.activeElement?.id || '',
                    ariaDisabled: btn?.getAttribute('aria-disabled'),
                };
            }"""
        )
        self.assertEqual(after_unavail["activeId"], "btn-audio-notice-refresh")
        self.assertIsNone(after_unavail["ariaDisabled"])
        self.page.wait_for_function(
            "() => document.getElementById('hugur-a11y-live-assertive').textContent.includes('still unavailable')"
        )

        # Second refresh succeeds (STT ready) -> info notice with no action buttons -> focus #btn-dismiss-audio-notice
        with self.state.lock:
            self.state.stt_available = True
            self.state.status_started = None
            self.state.status_gate = None

        self.page.keyboard.press("Enter")
        self.page.wait_for_function(
            "() => document.getElementById('composer-audio-notice').classList.contains('is-info')"
        )
        active_id = self.page.evaluate("() => document.activeElement?.id || ''")
        self.assertEqual(active_id, "btn-dismiss-audio-notice")
        self.page.wait_for_function(
            "() => document.getElementById('hugur-a11y-live-polite').textContent.includes('Local speech-to-text is ready')"
        )

    def test_retry_keeps_focus_in_flight_and_restores_on_failure_and_success(
        self,
    ) -> None:
        started = threading.Event()
        gate = threading.Event()
        with self.state.lock:
            self.state.transcription_calls = 0
            self.state.transcription_status = 503
            self.state.transcription_payload = {
                "success": False,
                "error": "Transcription backend busy.",
            }
            self.state.transcription_started = started
            self.state.transcription_gate = gate

        self.page.evaluate(
            """() => {
                const blob = new Blob([new Uint8Array([82, 73, 70, 70])], { type: 'audio/wav' });
                _pendingDictationRecovery = {
                    blob,
                    mimeType: 'audio/wav',
                    durationSec: 4,
                    retrying: false,
                    objectUrls: [],
                };
                _showDictationRecoveryNotice('Initial failure.', _pendingDictationRecovery);
            }"""
        )
        self.page.locator("#btn-audio-notice-retry").focus()
        self.page.keyboard.press("Enter")
        self.assertTrue(
            started.wait(timeout=3.0), "Expected /api/audio/transcriptions request"
        )

        in_flight = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-audio-notice-retry');
                return {
                    activeId: document.activeElement?.id || '',
                    ariaDisabled: btn?.getAttribute('aria-disabled'),
                    nativeDisabled: Boolean(btn?.disabled),
                    text: btn?.textContent || '',
                };
            }"""
        )
        self.assertEqual(in_flight["activeId"], "btn-audio-notice-retry")
        self.assertEqual(in_flight["ariaDisabled"], "true")
        self.assertFalse(in_flight["nativeDisabled"])
        self.assertEqual(in_flight["text"], "Retrying...")

        # Duplicate activation while retrying must be ignored
        self.page.keyboard.press("Enter")
        with self.state.lock:
            self.assertEqual(self.state.transcription_calls, 1)

        # Release failed retry -> focus restored to #btn-audio-notice-retry
        gate.set()
        self.page.wait_for_function(
            "() => document.getElementById('btn-audio-notice-retry')?.textContent === 'Retry'"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "btn-audio-notice-retry",
        )
        self.page.wait_for_function(
            "() => document.getElementById('hugur-a11y-live-assertive').textContent.includes('Transcription backend busy.')"
        )

        # Now succeed -> transcript inserted and focus moves to #chat-input
        with self.state.lock:
            self.state.transcription_status = 200
            self.state.transcription_payload = {
                "success": True,
                "text": "Recovered dictation text",
            }
            self.state.transcription_started = None
            self.state.transcription_gate = None

        self.page.keyboard.press("Enter")
        self.page.wait_for_function(
            "() => document.getElementById('composer-audio-notice').classList.contains('hidden')"
        )
        result = self.page.evaluate(
            """() => ({
                activeId: document.activeElement?.id || '',
                inputVal: document.getElementById('chat-input')?.value || '',
            })"""
        )
        self.assertEqual(result["activeId"], "chat-input")
        self.assertIn("Recovered dictation text", result["inputVal"])

    def test_open_audio_settings_focuses_heading_and_falls_back_to_refresh(
        self,
    ) -> None:
        self.page.evaluate("() => _showDictationPreflightNotice('No STT runtime')")
        self.page.locator("#btn-audio-notice-settings").focus()
        self.page.keyboard.press("Enter")

        focused = self.page.evaluate(
            """() => {
                const settingsView = document.getElementById('view-settings');
                const heading = document.querySelector('#audio-voice-settings-card h3');
                return {
                    settingsActive: Boolean(settingsView?.classList.contains('active')),
                    activeTag: document.activeElement?.tagName || '',
                    isHeading: document.activeElement === heading,
                };
            }"""
        )
        self.assertTrue(focused["settingsActive"])
        self.assertTrue(focused["isHeading"])
        self.assertEqual(focused["activeTag"], "H3")

        # Fallback to #btn-refresh-audio-status if heading lacks tabindex
        self.page.evaluate(
            """() => {
                const heading = document.querySelector('#audio-voice-settings-card h3');
                heading.removeAttribute('tabindex');
                if (typeof switchTab === 'function') switchTab('chat');
                _showDictationPreflightNotice('No STT runtime');
            }"""
        )
        self.page.locator("#btn-audio-notice-settings").focus()
        self.page.keyboard.press("Enter")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "btn-refresh-audio-status",
        )

    def test_programmatic_show_and_hide_do_not_steal_external_focus(self) -> None:
        self.page.locator("#chat-input").focus()
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "chat-input",
        )

        self.page.evaluate(
            "() => showComposerAudioNotice('Background audio warning', 'warn')"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "chat-input",
        )

        self.page.evaluate("() => hideComposerAudioNotice()")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "chat-input",
        )


if __name__ == "__main__":
    unittest.main()
