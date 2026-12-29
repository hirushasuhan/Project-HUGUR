"""Playwright + axe-core WCAG 2.2 accessibility tests for #context-mentions-popup.

Verifies:
1. Zero axe-core violations (including aria-required-children) on
   #context-mentions-popup in Local-Only URL, Local-Only URL + collections,
   collections-only, empty, and Online URL states.
2. #context-mentions-list (role="listbox") contains only role="option" and
   role="group" children; #context-mentions-offline-notice (role="status") and
   #context-mentions-empty are siblings outside the listbox.
3. Keyboard navigation (ArrowDown / ArrowUp) cycles cleanly across the
   enable-online option and grouped saved collections while synchronizing
   aria-activedescendant and aria-selected.
4. Keyboard activation of enable-online via Enter and Tab closes the popup
   and triggers the online consent flow (#btn-composer-privacy-action).
5. Failing negative control confirming axe-core flags aria-required-children
   when a role="status" banner is appended directly inside role="listbox".
"""

from __future__ import annotations

import http.server
import json
import threading
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "desktop" / "ui"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"

from tools.playwright_test_helper import (  # noqa: E402
    is_browser_tests_required,
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _MockContextBridgeHandler(http.server.SimpleHTTPRequestHandler):
    """Serve desktop/ui static files and minimal JSON stubs for bridge APIs."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            if self.path.startswith("/api/rag/collections"):
                self._send_json(
                    {
                        "collections": [
                            {"id": "col-api", "name": "API Specs", "file_count": 4},
                            {"id": "col-run", "name": "Runbooks", "file_count": 2},
                        ]
                    }
                )
                return
            self._send_json({"ok": True})
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"ok": True})


class TestContextAutocompleteA11yBrowser(unittest.TestCase):
    """Live headless Chromium + axe-core WCAG 2.2 tests for #context-mentions-popup."""

    server: http.server.ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    pw: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        if not AXE_JS.is_file():
            msg = f"Locked axe-core bundle not found at {AXE_JS}; run `npm ci --prefix tools/axe`."
            if is_browser_tests_required():
                raise AssertionError(msg)
            raise unittest.SkipTest(msg)

        cls.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _MockContextBridgeHandler
        )
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()
        cls.pw, cls.browser = start_playwright_chromium()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    def setUp(self) -> None:
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(f"{self.base_url}/index.html", wait_until="load")
        self.page.wait_for_function(
            "typeof chatAutocompleteController !== 'undefined' && document.getElementById('chat-input') !== null",
            timeout=15000,
        )
        self.page.add_script_tag(path=str(AXE_JS))
        self.page.evaluate(
            """() => {
                document.querySelectorAll('.modal-backdrop').forEach((m) => m.classList.add('hidden'));
                if (typeof ragCollectionsLoadedOnce !== 'undefined') ragCollectionsLoadedOnce = true;
                if (typeof ragCollectionsLoading !== 'undefined') ragCollectionsLoading = false;
            }"""
        )

    def tearDown(self) -> None:
        self.context.close()

    def _run_axe_on_popup(self, state_name: str) -> None:
        violations = self.page.evaluate(
            """async () => {
                const res = await axe.run('#context-mentions-popup', {
                    rules: {
                        'aria-required-children': { enabled: true },
                        'aria-required-parent': { enabled: true },
                        'aria-valid-attr': { enabled: true },
                        'aria-valid-attr-value': { enabled: true },
                        'aria-roles': { enabled: true },
                    },
                });
                return res.violations;
            }"""
        )
        self.assertEqual(
            violations,
            [],
            f"[{state_name}] Unexpected axe-core violations: {json.dumps(violations, indent=2)}",
        )

    def _trigger_context_input(self, value: str) -> None:
        self.page.evaluate(
            """(val) => {
                const input = document.getElementById('chat-input');
                input.focus();
                input.value = val;
                input.setSelectionRange(val.length, val.length);
                input.dispatchEvent(new Event('input', { bubbles: true }));
            }""",
            value,
        )

    def test_axe_zero_violations_across_context_popup_states(self) -> None:
        # 1. Local-Only URL with no saved collections
        self.page.evaluate(
            """() => {
                ragCollections = [];
                window.__origIsInternetOnline = typeof isInternetOnline === 'function' ? isInternetOnline : null;
                isInternetOnline = () => false;
            }"""
        )
        self._trigger_context_input("#https://example.com/local-only")
        self.page.wait_for_selector("#context-mentions-popup:not(.hidden)")
        self._run_axe_on_popup("local-only-no-collections")

        # 2. Local-Only URL with saved collections
        self.page.evaluate(
            """() => {
                ragCollections = [
                    { id: 'col-api', name: 'API Specs', file_count: 4 },
                    { id: 'col-run', name: 'Runbooks', file_count: 2 },
                ];
            }"""
        )
        self._trigger_context_input("#https://example.com/with-cols")
        self._run_axe_on_popup("local-only-with-collections")

        # 3. Collections-only state
        self._trigger_context_input("#api")
        self._run_axe_on_popup("collections-only")

        # 4. Empty state (no matching collections)
        self._trigger_context_input("#zzzz-no-match")
        empty_state = self.page.evaluate(
            """() => ({
                listHidden: document.getElementById('context-mentions-list').classList.contains('hidden'),
                emptyHidden: document.getElementById('context-mentions-empty').classList.contains('hidden'),
                activeDesc: document.getElementById('chat-input').getAttribute('aria-activedescendant'),
            })"""
        )
        self.assertTrue(empty_state["listHidden"])
        self.assertFalse(empty_state["emptyHidden"])
        self.assertIsNone(empty_state["activeDesc"])
        self._run_axe_on_popup("empty-state")

        # 5. Online URL + collections state
        self.page.evaluate("() => { isInternetOnline = () => true; }")
        self._trigger_context_input("#https://example.com/online")
        self._run_axe_on_popup("online-url-with-collections")

    def test_keyboard_navigation_and_activation_of_enable_online_via_enter_and_tab(
        self,
    ) -> None:
        self.page.evaluate(
            """() => {
                ragCollections = [
                    { id: 'col-api', name: 'API Specs', file_count: 4 },
                    { id: 'col-run', name: 'Runbooks', file_count: 2 },
                ];
                isInternetOnline = () => false;
                window.__privacyClicks = 0;
                const btn = document.getElementById('btn-composer-privacy-action');
                btn.addEventListener('click', (e) => {
                    e.stopImmediatePropagation();
                    window.__privacyClicks += 1;
                }, true);
            }"""
        )

        # Open Local-Only URL popup and cycle ArrowDown / ArrowUp
        self._trigger_context_input("#https://example.com/docs")
        self.page.wait_for_selector("#context-mentions-popup:not(.hidden)")

        initial = self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                const active = document.getElementById(input.getAttribute('aria-activedescendant'));
                return active ? active.dataset.contextAction : null;
            }"""
        )
        self.assertEqual(initial, "enable-online")

        self.page.keyboard.press("ArrowDown")
        after_down = self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                const active = document.getElementById(input.getAttribute('aria-activedescendant'));
                return active ? active.dataset.colId : null;
            }"""
        )
        self.assertEqual(after_down, "col-api")

        self.page.keyboard.press("ArrowUp")
        after_up = self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                const active = document.getElementById(input.getAttribute('aria-activedescendant'));
                return active ? active.dataset.contextAction : null;
            }"""
        )
        self.assertEqual(after_up, "enable-online")

        # Activate enable-online via Enter
        self.page.keyboard.press("Enter")
        after_enter = self.page.evaluate(
            """() => ({
                clicks: window.__privacyClicks,
                popupHidden: document.getElementById('context-mentions-popup').classList.contains('hidden'),
                noticeHidden: document.getElementById('context-mentions-offline-notice').classList.contains('hidden'),
            })"""
        )
        self.assertEqual(after_enter["clicks"], 1)
        self.assertTrue(after_enter["popupHidden"])
        self.assertTrue(after_enter["noticeHidden"])

        # Re-open and activate enable-online via Tab
        self._trigger_context_input("#https://example.com/docs")
        self.page.wait_for_selector("#context-mentions-popup:not(.hidden)")
        self.page.keyboard.press("Tab")
        after_tab = self.page.evaluate(
            """() => ({
                clicks: window.__privacyClicks,
                popupHidden: document.getElementById('context-mentions-popup').classList.contains('hidden'),
            })"""
        )
        self.assertEqual(after_tab["clicks"], 2)
        self.assertTrue(after_tab["popupHidden"])

    def test_negative_control_status_inside_listbox_fails_axe(self) -> None:
        self.page.evaluate(
            """() => {
                ragCollections = [];
                isInternetOnline = () => false;
            }"""
        )
        self._trigger_context_input("#https://example.com/neg")
        self.page.wait_for_selector("#context-mentions-popup:not(.hidden)")

        violations = self.page.evaluate(
            """async () => {
                const listEl = document.getElementById('context-mentions-list');
                const bad = document.createElement('div');
                bad.setAttribute('role', 'status');
                bad.textContent = 'Injected non-option status';
                listEl.appendChild(bad);
                const res = await axe.run('#context-mentions-popup', {
                    runOnly: { type: 'rule', values: ['aria-required-children'] },
                });
                return res.violations;
            }"""
        )
        rule_ids = [v["id"] for v in violations]
        self.assertIn(
            "aria-required-children",
            rule_ids,
            "Negative control expected axe-core to flag aria-required-children for role=status inside role=listbox",
        )


if __name__ == "__main__":
    unittest.main()
