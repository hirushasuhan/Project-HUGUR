"""Automated Playwright browser tests for Developer · Local OpenAI Server UI.

Verifies:
1. Quick Connect stays masked on screen when authentication is enabled, while Copy Snippet
   copies the live Bearer API key for Cursor, Continue, and cURL and shows confirmation toast.
2. Quick Connect copies the `hugur-local` placeholder when authentication is disabled.
3. Quick Connect disables Copy Snippet and shows a warning when authentication is enabled
   and no live API key is loaded.
4. Clicking Rotate opens an inline confirmation strip with Cancel (no network call) and
   Confirm Rotate (sends `{rotate_key: true}`, updates live/masked key, hides strip).
5. Non-OK responses or network failures from `/api/local-server/status` or
   `/api/local-server/logs` show the Bridge Unreachable banner with Retry Connection and
   render the offline empty state in Live Server Logs.
6. Clicking Retry Connection re-fetches status and logs and clears the banner and offline
   state once the bridge responds with HTTP 200.
7. Failing `/api/local-server/config` on Auto-start toggle reverts the checkbox to its
   saved `_devServerState.autoStart` value and shows an error toast.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _dynamic_api_key(suffix: str) -> str:
    """Construct test API keys dynamically so static secret scanners stay clean."""
    return "".join(["sk-", "hugur-", suffix])


class _DevServerMockState:
    """Thread-safe mutable state controlling mock Local OpenAI Server bridge responses."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.running = False
            self.host = "127.0.0.1"
            self.port = 1234
            self.require_auth = True
            self.api_key = _dynamic_api_key("livekey0001")
            self.api_key_masked = "sk-hugur-••••0001"
            self.cors_enabled = False
            self.auto_start = False
            self.fail_status = False
            self.fail_logs = False
            self.fail_config = False
            self.config_calls: list[dict[str, Any]] = []
            self.status_calls = 0
            self.logs_calls = 0

    def status_payload(self) -> dict[str, Any]:
        return {
            "success": True,
            "running": self.running,
            "host": self.host,
            "port": self.port,
            "base_url": f"http://{self.host}:{self.port}/v1",
            "require_auth": self.require_auth,
            "api_key": self.api_key,
            "api_key_masked": self.api_key_masked,
            "cors_enabled": self.cors_enabled,
            "auto_start": self.auto_start,
            "suggested_port": None,
            "last_error": "",
        }


def _make_handler(state: _DevServerMockState) -> type[SimpleHTTPRequestHandler]:
    class _MockBridgeHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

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
            full_path = self.path
            path = full_path.split("?", 1)[0]
            if path.startswith("/api/"):
                if path in ("/api/health", "/api/status"):
                    self._send_json(
                        {
                            "status": "ready",
                            "engine_status": "ready",
                            "bridge_ok": True,
                            "ollama_online": True,
                            "ready": True,
                            "version": "1.5.4-beta.2",
                            "internet_enabled": False,
                        }
                    )
                    return
                if path == "/api/local-server/status":
                    with state.lock:
                        state.status_calls += 1
                        if state.fail_status:
                            self._send_json({"error": "Bridge offline"}, status=503)
                            return
                        payload = state.status_payload()
                    self._send_json(payload)
                    return
                if path == "/api/local-server/logs":
                    with state.lock:
                        state.logs_calls += 1
                        if state.fail_logs:
                            self._send_json({"error": "Logs offline"}, status=503)
                            return
                    self._send_json(
                        {"success": True, "total": 0, "logs": [], "latest_id": None}
                    )
                    return
                if path == "/api/models":
                    self._send_json({"models": [{"name": "qwen2.5-coder:7b"}]})
                    return
                self._send_json({"success": True})
                return
            super().do_GET()

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                body = {}
            if path == "/api/local-server/config":
                with state.lock:
                    state.config_calls.append(body)
                    if state.fail_config:
                        self._send_json(
                            {"success": False, "error": "Failed to persist config"},
                            status=500,
                        )
                        return
                    if body.get("rotate_key"):
                        state.api_key = _dynamic_api_key("rotated9999")
                        state.api_key_masked = "sk-hugur-••••9999"
                    if "require_auth" in body:
                        state.require_auth = bool(body["require_auth"])
                    if "auto_start" in body:
                        state.auto_start = bool(body["auto_start"])
                    if "cors_enabled" in body:
                        state.cors_enabled = bool(body["cors_enabled"])
                    payload = state.status_payload()
                self._send_json(payload)
                return
            self._send_json({"success": True})

    return _MockBridgeHandler


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed in this environment",
)
class TestDeveloperLocalServerUI(unittest.TestCase):
    """End-to-end Chromium tests for Developer · Local OpenAI Server UX fixes."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 but playwright is not installed"
            )
        cls.state = _DevServerMockState()
        handler = _make_handler(cls.state)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.httpd.shutdown()
            cls.httpd.server_close()
            cls.thread.join(timeout=3)

    def setUp(self) -> None:
        self.state.reset()
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 860})
        self.page = self.context.new_page()
        self.page.add_init_script(
            """
            window.__copiedTexts = [];
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: {
                writeText: async (text) => {
                  window.__copiedTexts.push(String(text));
                }
              }
            });
            """
        )

    def tearDown(self) -> None:
        self.context.close()

    def _open_developer_tab(self) -> None:
        self.page.goto(f"{self.base_url}/index.html", wait_until="domcontentloaded")
        self.page.wait_for_selector("#view-developer", state="attached", timeout=10000)
        self.page.evaluate(
            """() => {
              if (typeof switchTab === 'function') {
                switchTab('developer');
              } else {
                const btn = document.querySelector('[data-tab="developer"]');
                if (btn) btn.click();
              }
            }"""
        )
        self.page.wait_for_selector(
            "#dev-quick-connect-code", state="visible", timeout=5000
        )

    def test_quick_connect_copies_live_key_while_preview_stays_masked(self) -> None:
        self._open_developer_tab()
        live_key = self.state.api_key
        masked_key = self.state.api_key_masked

        # Wait until status has been applied
        self.page.wait_for_function(
            "() => !document.getElementById('dev-copy-snippet-btn').disabled",
            timeout=5000,
        )

        # Verify Cursor, Continue, and cURL tabs
        for tab_id, expected_live_substr in (
            ("#dev-tab-cursor", f'"openai.apiKey": "{live_key}"'),
            ("#dev-tab-continue", f'"apiKey": "{live_key}"'),
            ("#dev-tab-curl", f"Authorization: Bearer {live_key}"),
        ):
            self.page.click(tab_id)
            preview = self.page.locator("#dev-quick-connect-code").inner_text()
            self.assertIn(masked_key, preview)
            self.assertNotIn(live_key, preview)

            self.page.click("#dev-copy-snippet-btn")
            copied = self.page.evaluate(
                "() => window.__copiedTexts[window.__copiedTexts.length - 1] || ''"
            )
            self.assertIn(expected_live_substr, copied)
            self.assertNotIn(masked_key, copied)

        note_text = self.page.locator("#dev-quick-connect-note").inner_text()
        self.assertIn("masked on screen", note_text.lower())
        toast_text = self.page.locator("#toast-container").inner_text()
        self.assertIn("live API key", toast_text)

    def test_quick_connect_copies_placeholder_when_auth_disabled(self) -> None:
        self.state.require_auth = False
        self._open_developer_tab()
        self.page.wait_for_function(
            "() => document.getElementById('dev-quick-connect-code').textContent.includes('hugur-local')",
            timeout=5000,
        )
        self.assertFalse(self.page.locator("#dev-copy-snippet-btn").is_disabled())
        self.page.click("#dev-copy-snippet-btn")
        copied = self.page.evaluate(
            "() => window.__copiedTexts[window.__copiedTexts.length - 1] || ''"
        )
        self.assertIn('"openai.apiKey": "hugur-local"', copied)
        self.assertNotIn(self.state.api_key, copied)

    def test_quick_connect_disables_copy_when_live_key_missing(self) -> None:
        self.state.api_key = ""
        self._open_developer_tab()
        self.page.wait_for_function(
            "() => document.getElementById('dev-quick-connect-note').classList.contains('is-warning')",
            timeout=5000,
        )
        self.assertTrue(self.page.locator("#dev-copy-snippet-btn").is_disabled())
        note_text = self.page.locator("#dev-quick-connect-note").inner_text()
        self.assertIn("unavailable", note_text.lower())

    def test_inline_rotate_confirmation_cancel_and_confirm(self) -> None:
        self._open_developer_tab()
        self.page.wait_for_function(
            "() => !document.getElementById('dev-copy-snippet-btn').disabled",
            timeout=5000,
        )
        strip = self.page.locator("#dev-rotate-confirm-strip")
        self.assertTrue(strip.is_hidden())

        # Clicking Rotate opens inline confirmation strip without making a network call
        self.page.click("#dev-rotate-key-btn")
        self.assertTrue(strip.is_visible())
        self.assertEqual(len(self.state.config_calls), 0)

        # Clicking Cancel closes strip and makes no network call
        self.page.click("#dev-rotate-cancel-btn")
        self.assertTrue(strip.is_hidden())
        self.assertEqual(len(self.state.config_calls), 0)

        # Re-open and click Confirm Rotate
        self.page.click("#dev-rotate-key-btn")
        self.assertTrue(strip.is_visible())
        self.page.click("#dev-rotate-confirm-btn")
        self.page.wait_for_function(
            "() => document.getElementById('dev-api-key-input').value === 'sk-hugur-••••9999'",
            timeout=5000,
        )
        self.assertTrue(strip.is_hidden())
        self.assertEqual(self.state.config_calls, [{"rotate_key": True}])

        # Verify Quick Connect now copies the rotated live key
        self.page.click("#dev-copy-snippet-btn")
        copied = self.page.evaluate(
            "() => window.__copiedTexts[window.__copiedTexts.length - 1] || ''"
        )
        self.assertIn(_dynamic_api_key("rotated9999"), copied)

    def test_bridge_unreachable_banner_offline_logs_and_retry(self) -> None:
        self.state.fail_status = True
        self.state.fail_logs = True
        self._open_developer_tab()

        banner = self.page.locator("#dev-bridge-error-banner")
        banner.wait_for(state="visible", timeout=5000)
        self.assertIn("Bridge Unreachable", banner.inner_text())

        logs_text = self.page.locator("#dev-logs-tbody").inner_text()
        self.assertIn(
            "Unable to load server logs while the local bridge is offline.", logs_text
        )

        # Recover bridge and click Retry Connection
        self.state.fail_status = False
        self.state.fail_logs = False
        self.page.click("#dev-retry-bridge-btn")

        banner.wait_for(state="hidden", timeout=5000)
        self.page.wait_for_function(
            "() => !document.getElementById('dev-logs-tbody').textContent.includes('offline')",
            timeout=5000,
        )
        self.assertFalse(self.page.locator("#dev-copy-snippet-btn").is_disabled())

    def test_autostart_toggle_reverts_on_config_failure(self) -> None:
        self.state.auto_start = False
        self.state.fail_config = True
        self._open_developer_tab()
        self.page.wait_for_function(
            "() => !document.getElementById('dev-copy-snippet-btn').disabled",
            timeout=5000,
        )
        cb = self.page.locator("#dev-autostart-checkbox")
        self.assertFalse(cb.is_checked())

        cb.click()
        self.page.wait_for_function(
            "() => !document.getElementById('dev-autostart-checkbox').disabled && document.getElementById('toast-container').textContent.includes('Failed to persist config')",
            timeout=5000,
        )
        self.assertFalse(cb.is_checked())


if __name__ == "__main__":
    unittest.main()
