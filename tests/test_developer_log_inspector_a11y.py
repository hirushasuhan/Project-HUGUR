"""Static and Playwright browser accessibility tests for Developer Local Server
log table row buttons and Request Inspector drawer focus management.

Verifies:
1. `_devCreateLogRow` preserves native HTML table semantics (`<tr>` has no
   `role="button"`, `tabindex`, or `aria-selected`) and renders a native
   `<button type="button" class="dev-log-inspect-btn">` inside the endpoint
   `<td>` with `aria-label`, `aria-controls="dev-request-inspector"`, and
   `aria-expanded`.
2. `#dev-request-inspector` starts hidden with `aria-hidden="true"` and `inert`,
   is registered with `DisclosureOverlayController`, and has no duplicate manual
   `Escape` keydown listener.
3. `.dev-log-inspect-btn` and `.dev-log-inspect-btn:focus-visible` are styled
   in CSS with >=24px target height.
4. Keyboard navigation (`ArrowDown`/`ArrowUp` between row buttons, `Enter` to
   open with focus moving to `#dev-inspector-close-btn`, `Escape` to close with
   focus restoring to the triggering `.dev-log-inspect-btn`).
5. Full-row pointer clicks open the inspector and restore focus to the row's
   `.dev-log-inspect-btn` on close.
6. Edge cases: evicted/removed triggering row falls back to `.dev-logs-table-wrap`
   on close; clicking `#dev-logs-clear-btn` closes the drawer with
   `restoreFocus: false` so focus stays on `#dev-logs-clear-btn`.
"""

from __future__ import annotations

import json
import re
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
APP_JS = UI_DIR / "app.js"
VIEWS_CSS = UI_DIR / "styles" / "views.css"

SAMPLE_LOGS = [
    {
        "id": 101,
        "time_display": "12:01:05",
        "method": "POST",
        "path": "/v1/chat/completions",
        "model": "qwen2.5-coder:7b",
        "stream": True,
        "status": 200,
        "status_text": "200 OK",
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "total_tokens": 165,
        "latency_ms": 342,
        "finish_reason": "stop",
        "headers": {"Content-Type": "application/json"},
        "request_payload": {
            "model": "qwen2.5-coder:7b",
            "messages": [{"role": "user", "content": "hi"}],
        },
        "response_payload": {
            "choices": [{"message": {"role": "assistant", "content": "hello"}}]
        },
    },
    {
        "id": 102,
        "time_display": "12:01:12",
        "method": "GET",
        "path": "/v1/models",
        "model": "-",
        "stream": False,
        "status": 200,
        "status_text": "200 OK",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "latency_ms": 8,
        "finish_reason": "stop",
        "headers": {"Accept": "application/json"},
        "request_payload": None,
        "response_payload": {"data": [{"id": "qwen2.5-coder:7b"}]},
    },
    {
        "id": 103,
        "time_display": "12:01:19",
        "method": "POST",
        "path": "/v1/chat/completions",
        "model": "qwen2.5-coder:7b",
        "stream": False,
        "status": 500,
        "status_text": "500 Error",
        "error": "Backend timeout",
        "prompt_tokens": 42,
        "completion_tokens": 0,
        "total_tokens": 42,
        "latency_ms": 5012,
        "finish_reason": "error",
        "headers": {"Content-Type": "application/json"},
        "request_payload": {"model": "qwen2.5-coder:7b"},
        "response_payload": {"error": {"message": "Backend timeout"}},
    },
]


class _InspectorMarkupParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        attr_map["_tag"] = tag
        el_id = attr_map.get("id")
        if el_id:
            self.by_id[el_id] = attr_map


class _MockDevDesktopHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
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
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/system/preflight":
                return self._send_json(
                    {"success": True, "all_ready": True, "checks": []}
                )
            if path == "/api/models":
                return self._send_json({"success": True, "models": [], "installed": []})
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/local-server/status":
                return self._send_json(
                    {
                        "success": True,
                        "running": True,
                        "host": "127.0.0.1",
                        "port": 11435,
                        "base_url": "http://127.0.0.1:11435/v1",
                        "require_auth": False,
                    }
                )
            if path == "/api/local-server/logs":
                return self._send_json(
                    {
                        "success": True,
                        "total": len(SAMPLE_LOGS),
                        "latest_id": SAMPLE_LOGS[-1]["id"],
                        "logs": SAMPLE_LOGS,
                    }
                )
            if path.startswith("/api/local-server/logs/"):
                raw_id = path.rsplit("/", 1)[-1]
                for item in SAMPLE_LOGS:
                    if str(item["id"]) == raw_id:
                        return self._send_json({"success": True, "log": item})
                return self._send_json(
                    {"success": False, "error": "Not found"}, status=404
                )
            return self._send_json({"success": True, "data": {}})
        return super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


class TestDeveloperLogInspectorStaticContract(unittest.TestCase):
    """Static markup, JS, and CSS regression checks for Developer log rows & inspector."""

    @classmethod
    def setUpClass(cls) -> None:
        from tests._ui_modules import (
            read_all_ui_modules_source,
            read_all_views_css_source,
        )

        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.app_js_text = read_all_ui_modules_source()
        cls.views_css_text = read_all_views_css_source()
        cls.parser = _InspectorMarkupParser()
        cls.parser.feed(cls.html_text)

    def test_inspector_drawer_markup_starts_hidden_and_inert(self) -> None:
        drawer = self.parser.by_id.get("dev-request-inspector")
        self.assertIsNotNone(drawer, "Missing #dev-request-inspector in index.html")
        assert drawer is not None
        self.assertEqual(drawer.get("role"), "dialog")
        self.assertEqual(drawer.get("aria-modal"), "false")
        self.assertEqual(drawer.get("aria-labelledby"), "dev-inspector-title")
        self.assertEqual(drawer.get("aria-hidden"), "true")
        self.assertIn("inert", drawer)
        self.assertIn("hidden", (drawer.get("class") or "").split())

    def test_dev_create_log_row_uses_native_button_and_preserves_tr_semantics(
        self,
    ) -> None:
        match = re.search(
            r"function _devCreateLogRow\(entry\)\s*\{(?P<body>.*?)\n\}",
            self.app_js_text,
            re.DOTALL,
        )
        self.assertIsNotNone(match, "_devCreateLogRow not found in app.js")
        assert match is not None
        body = match.group("body")

        self.assertNotIn('tr.setAttribute("role", "button")', body)
        self.assertNotIn('tr.setAttribute("aria-selected"', body)
        self.assertNotIn("tr.tabIndex", body)
        self.assertIn('document.createElement("button")', body)
        self.assertIn("dev-log-inspect-btn", body)
        self.assertIn('setAttribute("aria-controls", "dev-request-inspector")', body)
        self.assertIn('setAttribute("aria-expanded"', body)

    def test_dev_sync_selected_log_row_highlight_syncs_aria_expanded_on_button(
        self,
    ) -> None:
        match = re.search(
            r"function _devSyncSelectedLogRowHighlight\(\)\s*\{(?P<body>.*?)\n\}",
            self.app_js_text,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match, "_devSyncSelectedLogRowHighlight not found in app.js"
        )
        assert match is not None
        body = match.group("body")

        self.assertNotIn('row.setAttribute("aria-selected"', body)
        self.assertIn('row.classList.toggle("dev-log-row-selected"', body)
        self.assertIn('row.querySelector(".dev-log-inspect-btn")', body)
        self.assertIn('btn.setAttribute("aria-expanded"', body)

    def test_setup_registers_disclosure_overlay_and_removes_duplicate_escape_listener(
        self,
    ) -> None:
        match = re.search(
            r"function setupDeveloperLocalServer\(\)\s*\{(?P<body>.*?)\n\}",
            self.app_js_text,
            re.DOTALL,
        )
        self.assertIsNotNone(match, "setupDeveloperLocalServer not found in app.js")
        assert match is not None
        body = match.group("body")

        self.assertIn(
            'DisclosureOverlayController.register("dev-request-inspector"', body
        )
        self.assertIn('initialFocus: "#dev-inspector-close-btn"', body)
        self.assertIn('restoreFocusFallback: ".dev-logs-table-wrap"', body)
        self.assertIn("closeOnOutsideClick: false", body)
        self.assertIn("closeOnEscape: true", body)
        self.assertNotIn('ev.key === "Escape"', body)

    def test_views_css_styles_dev_log_inspect_btn_and_focus_visible(self) -> None:
        self.assertIn(".dev-log-inspect-btn {", self.views_css_text)
        self.assertIn(".dev-log-inspect-btn:focus-visible {", self.views_css_text)
        self.assertIn("var(--focus-ring-color)", self.views_css_text)


class TestDeveloperLogInspectorBrowserA11y(unittest.TestCase):
    """End-to-end Playwright browser tests for Developer log rows and Request Inspector."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDevDesktopHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
        if hasattr(cls, "server_thread"):
            cls.server_thread.join(timeout=3)

    def setUp(self) -> None:
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.page = self.context.new_page()
        self.page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        self.page.wait_for_function(
            "() => typeof window.DisclosureOverlayController === 'object' "
            "&& window.DisclosureOverlayController.has('dev-request-inspector')"
        )
        self.page.click('.nav-item[data-tab="developer"]')
        self.page.wait_for_selector(
            "#dev-logs-tbody tr.dev-log-row .dev-log-inspect-btn"
        )

    def tearDown(self) -> None:
        self.context.close()

    def test_table_rows_preserve_native_semantics_and_render_accessible_buttons(
        self,
    ) -> None:
        snapshot = self.page.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('#dev-logs-tbody tr.dev-log-row'));
                return rows.map((tr) => {
                    const btn = tr.querySelector('.dev-log-inspect-btn');
                    const rect = btn ? btn.getBoundingClientRect() : null;
                    return {
                        logId: tr.dataset.logId,
                        trRole: tr.getAttribute('role'),
                        trTabIndex: tr.getAttribute('tabindex'),
                        trAriaSelected: tr.getAttribute('aria-selected'),
                        trAriaLabel: tr.getAttribute('aria-label'),
                        tdCount: tr.querySelectorAll('td').length,
                        btnTag: btn ? btn.tagName : null,
                        btnType: btn ? btn.getAttribute('type') : null,
                        btnAriaLabel: btn ? btn.getAttribute('aria-label') : null,
                        btnAriaControls: btn ? btn.getAttribute('aria-controls') : null,
                        btnAriaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
                        btnText: btn ? btn.textContent.trim() : null,
                        btnHeight: rect ? rect.height : 0,
                    };
                });
            }"""
        )
        self.assertEqual(len(snapshot), 3)
        for row in snapshot:
            self.assertIsNone(row["trRole"])
            self.assertIsNone(row["trTabIndex"])
            self.assertIsNone(row["trAriaSelected"])
            self.assertIsNone(row["trAriaLabel"])
            self.assertEqual(row["tdCount"], 7)
            self.assertEqual(row["btnTag"], "BUTTON")
            self.assertEqual(row["btnType"], "button")
            self.assertTrue(
                row["btnAriaLabel"] and row["btnAriaLabel"].startswith("Inspect ")
            )
            self.assertEqual(row["btnAriaControls"], "dev-request-inspector")
            self.assertEqual(row["btnAriaExpanded"], "false")
            self.assertGreaterEqual(row["btnHeight"], 24)

    def test_keyboard_arrow_navigation_enter_open_and_escape_restore_focus(
        self,
    ) -> None:
        buttons = self.page.locator("#dev-logs-tbody .dev-log-inspect-btn")
        self.assertEqual(buttons.count(), 3)

        # Focus first row button and navigate with ArrowDown / ArrowUp
        buttons.nth(0).focus()
        self.page.keyboard.press("ArrowDown")
        focused_after_down = self.page.evaluate(
            "() => document.activeElement?.closest('tr')?.dataset?.logId"
        )
        self.assertEqual(focused_after_down, "102")

        self.page.keyboard.press("ArrowUp")
        focused_after_up = self.page.evaluate(
            "() => document.activeElement?.closest('tr')?.dataset?.logId"
        )
        self.assertEqual(focused_after_up, "101")

        # Press Enter to open Request Inspector; focus must move to #dev-inspector-close-btn
        self.page.keyboard.press("Enter")
        self.page.wait_for_function(
            "() => !document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        open_state = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('dev-request-inspector');
                const row101 = document.querySelector('tr.dev-log-row[data-log-id="101"]');
                const btn101 = row101?.querySelector('.dev-log-inspect-btn');
                const btn102 = document.querySelector('tr.dev-log-row[data-log-id="102"] .dev-log-inspect-btn');
                return {
                    activeId: document.activeElement?.id || null,
                    ariaHidden: drawer.getAttribute('aria-hidden'),
                    hasInert: drawer.hasAttribute('inert'),
                    rowSelected: row101?.classList.contains('dev-log-row-selected'),
                    btn101Expanded: btn101?.getAttribute('aria-expanded'),
                    btn102Expanded: btn102?.getAttribute('aria-expanded'),
                };
            }"""
        )
        self.assertEqual(open_state["activeId"], "dev-inspector-close-btn")
        self.assertEqual(open_state["ariaHidden"], "false")
        self.assertFalse(open_state["hasInert"])
        self.assertTrue(open_state["rowSelected"])
        self.assertEqual(open_state["btn101Expanded"], "true")
        self.assertEqual(open_state["btn102Expanded"], "false")

        # Press Escape to close; drawer becomes inert/hidden and focus restores to button 101
        self.page.keyboard.press("Escape")
        self.page.wait_for_function(
            "() => document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        closed_state = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('dev-request-inspector');
                const row101 = document.querySelector('tr.dev-log-row[data-log-id="101"]');
                const btn101 = row101?.querySelector('.dev-log-inspect-btn');
                return {
                    activeIsBtn101: document.activeElement === btn101,
                    ariaHidden: drawer.getAttribute('aria-hidden'),
                    hasInert: drawer.hasAttribute('inert'),
                    rowSelected: row101?.classList.contains('dev-log-row-selected'),
                    btn101Expanded: btn101?.getAttribute('aria-expanded'),
                };
            }"""
        )
        self.assertTrue(closed_state["activeIsBtn101"])
        self.assertEqual(closed_state["ariaHidden"], "true")
        self.assertTrue(closed_state["hasInert"])
        self.assertFalse(closed_state["rowSelected"])
        self.assertEqual(closed_state["btn101Expanded"], "false")

    def test_row_cell_click_opens_inspector_and_close_button_restores_row_button_focus(
        self,
    ) -> None:
        # Click the Time cell (outside the Endpoint button) on row 102
        self.page.click('tr.dev-log-row[data-log-id="102"] td.dev-log-time')
        self.page.wait_for_function(
            "() => !document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "dev-inspector-close-btn",
        )

        # Click the inspector close button -> focus must return to row 102's .dev-log-inspect-btn
        self.page.click("#dev-inspector-close-btn")
        self.page.wait_for_function(
            "() => document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        restored = self.page.evaluate(
            """() => {
                const btn = document.querySelector('tr.dev-log-row[data-log-id="102"] .dev-log-inspect-btn');
                return document.activeElement === btn;
            }"""
        )
        self.assertTrue(restored)

    def test_evicted_trigger_row_falls_back_to_logs_table_wrap_and_clear_preserves_focus(
        self,
    ) -> None:
        # Open inspector from row 101
        self.page.click('tr.dev-log-row[data-log-id="101"] .dev-log-inspect-btn')
        self.page.wait_for_function(
            "() => !document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        # Simulate live polling evicting row 101 from the DOM
        self.page.evaluate(
            "() => document.querySelector('tr.dev-log-row[data-log-id=\"101\"]')?.remove()"
        )
        self.page.keyboard.press("Escape")
        self.page.wait_for_function(
            "() => document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        fallback_focused = self.page.evaluate(
            "() => document.activeElement === document.querySelector('.dev-logs-table-wrap')"
        )
        self.assertTrue(fallback_focused)

        # Open inspector from row 102, then activate Clear via keyboard -> focus must remain on #dev-logs-clear-btn
        self.page.click('tr.dev-log-row[data-log-id="102"] .dev-log-inspect-btn')
        self.page.wait_for_function(
            "() => !document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        self.page.locator("#dev-logs-clear-btn").focus()
        self.page.keyboard.press("Enter")
        self.page.wait_for_function(
            "() => document.getElementById('dev-request-inspector').classList.contains('hidden')"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "dev-logs-clear-btn",
        )


if __name__ == "__main__":
    unittest.main()
