"""Automated DOM and live Chromium tests for status popover isolation and unified Settings diagnostics.

Verifies:
1. Clicking `#engine-ready-btn` from Chat, Projects, or Models toggles `#engine-health-popover`
   in place without switching tabs, while `#popover-open-diagnostics-btn` closes the popover
   and navigates intentionally to Settings (`#settings-system-health-card`).
2. `#settings-system-health-card` renders 3 consolidated header controls on one row at 1280px
   width without wrapping, with keyboard-accessible Export Diagnostics and Tools menus backed
   by `HugurKeyboardMenu` and JSON snapshot export standardized on `/api/diagnostics/bundle?format=json`.
3. `#settings-runtime-diagnostics-card` displays only Sidecars (default) and Recent Traces tabs
   plus `#btn-view-live-logs` ("Open Live Log Drawer") launching `#developer-log-drawer`, with
   the duplicate polling Runtime Logs tab removed.
4. Failed `/api/system/sidecars` and `/api/traces/recent` responses render inline `[role="alert"]`
   error banners via `renderPanelErrorState()` with working Retry buttons (including text-only
   DOM safety for hostile error strings).
5. `desktop/ui/app.js` contains single definitions of `buildDiagnosticsPlainTextSummary` and
   `copyTextToClipboardSafe`, zero references to `#btn-report-diagnostics-issue` or
   `bindStatusIndicatorNavigation`, and fallback timestamp handling in `buildDiagnosticsPlainTextSummary`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
APP_JS = UI_DIR / "app.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _DiagnosticsMockState:
    """Thread-safe mutable state controlling mock diagnostics responses."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.fail_sidecars = False
        self.fail_traces = False
        self.requests: list[str] = []

    def record(self, path: str) -> None:
        with self.lock:
            self.requests.append(path)

    def reset(self) -> None:
        with self.lock:
            self.fail_sidecars = False
            self.fail_traces = False
            self.requests.clear()


def _make_handler(state: _DiagnosticsMockState) -> type[SimpleHTTPRequestHandler]:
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
                state.record(full_path)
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
                if path == "/api/system/preflight":
                    self._send_json(
                        {
                            "success": True,
                            "all_ready": True,
                            "ready": True,
                            "checks": [],
                        }
                    )
                    return
                if path == "/api/system/sidecars":
                    with state.lock:
                        should_fail = state.fail_sidecars
                    if should_fail:
                        self._send_json(
                            {"error": "sidecar offline <img src=x onerror=alert(1)>"},
                            status=503,
                        )
                        return
                    self._send_json(
                        {
                            "llama_cpp_available": True,
                            "llama_cpp_running": True,
                            "sd_cpp_available": True,
                            "installed_gguf": ["qwen2.5-7b.gguf"],
                            "installed_local_image": ["flux-schnell.gguf"],
                            "hardware_fit": {
                                "qwen2.5-7b": {
                                    "can_run": True,
                                    "reason": "Fits in local VRAM headroom",
                                }
                            },
                        }
                    )
                    return
                if path == "/api/traces/recent":
                    with state.lock:
                        should_fail = state.fail_traces
                    if should_fail:
                        self._send_json(
                            {
                                "error": "trace store offline <script>window.__xss=1</script>"
                            },
                            status=503,
                        )
                        return
                    self._send_json(
                        {
                            "spans": [
                                {
                                    "started_at": 1734780000,
                                    "status": "ok",
                                    "capability_id": "chat.local",
                                    "model_id": "qwen2.5:7b",
                                    "name": "agent.run",
                                    "duration_s": 0.42,
                                }
                            ]
                        }
                    )
                    return
                if path == "/api/doctor":
                    self._send_json(
                        {
                            "platform": "Linux x86_64",
                            "python_version": "3.12.0",
                            "active_model": "qwen2.5:7b",
                            "hardware": {
                                "os": "Linux x86_64",
                                "cpu": "AMD Ryzen 9",
                                "gpu": "NVIDIA RTX 4090",
                                "ram_total_gb": 32,
                                "vram_gb": 24,
                                "storage_free_gb": 250,
                            },
                            "ram": {"total_gb": 32, "available_gb": 20},
                        }
                    )
                    return
                if path == "/api/diagnostics/bundle":
                    self._send_json(
                        {
                            "generated_at": "2026-12-21T12:00:00Z",
                            "app_version": "1.5.4-beta.2",
                            "doctor": {
                                "platform": "Linux",
                                "python_version": "3.12.0",
                                "active_model": "qwen2.5:7b",
                                "internet_enabled": False,
                                "hardware": {
                                    "os": "Linux",
                                    "cpu": "Ryzen 9",
                                    "ram_total_gb": 32,
                                },
                                "ram": {"total_gb": 32, "available_gb": 20},
                            },
                            "sidecars": {
                                "llama_cpp_available": True,
                                "llama_cpp_running": True,
                            },
                            "traces": [],
                            "logs": [
                                {
                                    "level": "ERROR",
                                    "ts_iso": "2026-12-21T11:59:00Z",
                                    "source": "bridge",
                                    "message": "sample redacted error",
                                }
                            ],
                        }
                    )
                    return
                if path == "/api/logs":
                    self._send_json(
                        {
                            "entries": [
                                {
                                    "id": 1,
                                    "ts": "12:00:00",
                                    "level": "INFO",
                                    "source": "bridge-server",
                                    "message": "Live log stream ready",
                                }
                            ]
                        }
                    )
                    return
                if path == "/api/logs/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(
                        b'data: {"id":2,"ts":"12:00:01","level":"INFO","source":"bridge","message":"connected"}\n\n'
                    )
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

    return _MockBridgeHandler


class TestDiagnosticsAndPopoverStatic(unittest.TestCase):
    """Static checks for deduplicated helpers and cleaned-up diagnostics markup."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = read_all_ui_modules_source()

    def test_single_helper_definitions_and_no_dead_listeners(self) -> None:
        summary_defs = re.findall(
            r"\bfunction\s+buildDiagnosticsPlainTextSummary\s*\(", self.js
        )
        clipboard_defs = re.findall(
            r"\bfunction\s+copyTextToClipboardSafe\s*\(", self.js
        )
        self.assertEqual(
            len(summary_defs),
            1,
            f"Expected 1 buildDiagnosticsPlainTextSummary, found {len(summary_defs)}",
        )
        self.assertEqual(
            len(clipboard_defs),
            1,
            f"Expected 1 copyTextToClipboardSafe, found {len(clipboard_defs)}",
        )
        self.assertNotIn("btn-report-diagnostics-issue", self.js)
        self.assertNotIn("bindStatusIndicatorNavigation", self.js)

    def test_duplicate_settings_logs_controls_removed_from_markup(self) -> None:
        for removed_id in (
            'id="diag-tab-logs"',
            'id="diag-panel-logs"',
            'id="diag-logs-tbody"',
            'id="diag-log-level"',
            'id="diag-log-search"',
            'id="diag-auto-refresh"',
        ):
            self.assertNotIn(removed_id, self.html)
        self.assertIn('id="popover-open-diagnostics-btn"', self.html)
        self.assertIn('id="btn-export-diagnostics-menu"', self.html)
        self.assertIn('id="btn-health-tools-menu"', self.html)


class TestDiagnosticsAndPopoverBrowser(unittest.TestCase):
    """Live Chromium tests for status popover isolation and unified Settings diagnostics."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    mock_state: _DiagnosticsMockState
    playwright: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise AssertionError(
                    "HUGUR_REQUIRE_BROWSER_TESTS=1 but playwright is not installed."
                )
            raise unittest.SkipTest("playwright is not installed")

        cls.mock_state = _DiagnosticsMockState()
        handler_cls = _make_handler(cls.mock_state)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

        cls.playwright = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_bin = Path("/usr/bin/google-chrome")
        if chrome_bin.exists():
            launch_kwargs["executable_path"] = str(chrome_bin)
        cls.browser = cls.playwright.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "browser", None) is not None:
            cls.browser.close()
        if getattr(cls, "playwright", None) is not None:
            cls.playwright.stop()
        if getattr(cls, "server", None) is not None:
            cls.server.shutdown()
            cls.server.server_close()
        if getattr(cls, "server_thread", None) is not None:
            cls.server_thread.join(timeout=3)

    def _open_studio_page(self) -> Any:
        self.mock_state.reset()
        context = self.browser.new_context(
            viewport={"width": 1280, "height": 800}, bypass_csp=True
        )
        page = context.new_page()
        page.goto(f"{self.base_url}/index.html", wait_until="load")
        # Dismiss startup overlays so workspace controls are immediately interactive.
        page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) el.classList.add('hidden');
                }
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
            }"""
        )
        page.wait_for_function(
            "() => typeof window.switchTab === 'function' || typeof switchTab === 'function'"
        )
        return context, page

    def test_engine_ready_btn_toggles_popover_in_place_and_open_diagnostics_navigates(
        self,
    ) -> None:
        context, page = self._open_studio_page()
        try:
            for tab_id, view_id in (
                ("chat", "view-chat"),
                ("projects", "view-projects"),
                ("models", "view-models"),
            ):
                page.evaluate("(t) => switchTab(t)", tab_id)
                self.assertTrue(
                    page.locator(f"#{view_id}").evaluate(
                        "el => el.classList.contains('active')"
                    )
                )

                # Open popover
                page.click("#engine-ready-btn")
                self.assertFalse(
                    page.locator("#engine-health-popover").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )
                self.assertEqual(
                    page.locator("#engine-ready-btn").get_attribute("aria-expanded"),
                    "true",
                )
                self.assertTrue(
                    page.locator(f"#{view_id}").evaluate(
                        "el => el.classList.contains('active')"
                    ),
                    f"Clicking #engine-ready-btn from {tab_id} unexpectedly switched tabs",
                )
                self.assertFalse(
                    page.locator("#view-settings").evaluate(
                        "el => el.classList.contains('active')"
                    )
                )

                # Close popover
                page.click("#engine-ready-btn")
                self.assertTrue(
                    page.locator("#engine-health-popover").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )
                self.assertEqual(
                    page.locator("#engine-ready-btn").get_attribute("aria-expanded"),
                    "false",
                )
                self.assertTrue(
                    page.locator(f"#{view_id}").evaluate(
                        "el => el.classList.contains('active')"
                    ),
                    f"Closing #engine-ready-btn from {tab_id} unexpectedly switched tabs",
                )

            # Intentional navigation via Open System Diagnostics button
            page.evaluate("() => switchTab('chat')")
            page.click("#engine-ready-btn")
            page.click("#popover-open-diagnostics-btn")
            self.assertTrue(
                page.locator("#engine-health-popover").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertTrue(
                page.locator("#view-settings").evaluate(
                    "el => el.classList.contains('active')"
                )
            )
        finally:
            context.close()

    def test_settings_health_header_has_3_single_row_controls_and_keyboard_menus(
        self,
    ) -> None:
        context, page = self._open_studio_page()
        try:
            page.evaluate("() => switchTab('settings')")
            page.evaluate("() => switchSettingsCategoryTab('updates')")
            page.wait_for_selector("#settings-system-health-card")

            # Verify exactly 3 top-level controls in .settings-health-actions on one row at 1280px
            layout = page.evaluate(
                """() => {
                    const container = document.querySelector('#settings-system-health-card .settings-health-actions');
                    const children = Array.from(container.children);
                    const rects = children.map((el) => {
                        const r = el.getBoundingClientRect();
                        return { top: r.top, bottom: r.bottom, width: r.width, height: r.height };
                    });
                    return { count: children.length, rects };
                }"""
            )
            self.assertEqual(layout["count"], 3)
            tops = [r["top"] for r in layout["rects"]]
            self.assertLessEqual(
                max(tops) - min(tops),
                2.0,
                f"Header controls wrapped onto multiple rows: {layout}",
            )

            # Verify Export Diagnostics menu keyboard navigation and Escape focus restoration
            page.focus("#btn-export-diagnostics-menu")
            page.keyboard.press("ArrowDown")
            self.assertFalse(
                page.locator("#settings-export-diagnostics-menu").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-export-diagnostics",
            )
            page.keyboard.press("ArrowDown")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-export-diagnostics-json",
            )
            page.keyboard.press("ArrowDown")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-copy-diagnostics-summary",
            )
            page.keyboard.press("ArrowDown")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"), "btn-report-issue"
            )
            page.keyboard.press("Escape")
            self.assertTrue(
                page.locator("#settings-export-diagnostics-menu").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-export-diagnostics-menu",
            )

            # Verify Download JSON Snapshot calls /api/diagnostics/bundle?format=json
            self.mock_state.requests.clear()
            page.click("#btn-export-diagnostics-menu")
            with page.expect_response(
                lambda resp: "/api/diagnostics/bundle?format=json" in resp.url,
                timeout=5000,
            ):
                page.click("#btn-export-diagnostics-json")
            with self.mock_state.lock:
                reqs = list(self.mock_state.requests)
            self.assertIn("/api/diagnostics/bundle?format=json", reqs)
            self.assertNotIn("/api/diagnostics/export", reqs)

            # Verify Tools menu exposes System Preflight and Deep Hardware & KV Inspector
            page.focus("#btn-health-tools-menu")
            page.keyboard.press("ArrowDown")
            self.assertFalse(
                page.locator("#settings-health-tools-menu").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-open-preflight-modal",
            )
            page.keyboard.press("ArrowDown")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-open-hw-inspector",
            )
            page.keyboard.press("Escape")
            self.assertTrue(
                page.locator("#settings-health-tools-menu").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id"),
                "btn-health-tools-menu",
            )
        finally:
            context.close()

    def test_settings_health_header_reflows_without_overflow_at_narrow_viewports(
        self,
    ) -> None:
        context, page = self._open_studio_page()
        try:
            page.evaluate("() => switchTab('settings')")
            page.click("#settings-tab-updates")
            page.wait_for_selector("#settings-system-health-card")

            for vw, vh in ((320, 800), (390, 844), (1024, 768), (1280, 768)):
                page.set_viewport_size({"width": vw, "height": vh})
                page.wait_for_function(
                    "(w) => window.innerWidth === w", arg=vw, timeout=5000
                )
                page.evaluate(
                    """() => Promise.all(
                        document.getAnimations()
                            .filter((a) => a instanceof CSSTransition)
                            .map((a) => a.finished.catch(() => {}))
                    ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
                )
                metrics = page.evaluate(
                    """() => {
                        const header = document.querySelector('#settings-system-health-card .settings-health-header');
                        const title = header.querySelector('h3.card-title');
                        const btnIds = [
                            'btn-export-diagnostics-menu',
                            'btn-refresh-diagnostics',
                            'btn-health-tools-menu',
                        ];
                        const hr = header.getBoundingClientRect();
                        const tr = title.getBoundingClientRect();
                        const buttons = btnIds.map(id => {
                            const el = document.getElementById(id);
                            const r = el.getBoundingClientRect();
                            return {
                                id,
                                left: r.left,
                                right: r.right,
                                top: r.top,
                                bottom: r.bottom,
                                width: r.width,
                                height: r.height,
                            };
                        });
                        let buttonsNoOverlap = true;
                        for (let i = 0; i < buttons.length; i++) {
                            for (let j = i + 1; j < buttons.length; j++) {
                                const xOv = buttons[i].left < buttons[j].right - 0.5 && buttons[j].left < buttons[i].right - 0.5;
                                const yOv = buttons[i].top < buttons[j].bottom - 0.5 && buttons[j].top < buttons[i].bottom - 0.5;
                                if (xOv && yOv) buttonsNoOverlap = false;
                            }
                        }
                        return {
                            vw: window.innerWidth,
                            headerW: Math.round(hr.width),
                            headerSW: header.scrollWidth,
                            titleW: tr.width,
                            titleInViewport: tr.left >= -1 && tr.right <= window.innerWidth + 1,
                            buttons,
                            buttonsInViewport: buttons.every(
                                b => b.left >= -1 && b.right <= window.innerWidth + 1 && b.width >= 24 && b.height >= 24
                            ),
                            buttonsNoOverlap,
                        };
                    }"""
                )
                self.assertLessEqual(
                    metrics["headerSW"],
                    metrics["headerW"] + 1,
                    f"vw={vw}: {metrics}",
                )
                self.assertGreater(metrics["titleW"], 0, f"vw={vw}: {metrics}")
                self.assertTrue(metrics["titleInViewport"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["buttonsInViewport"], f"vw={vw}: {metrics}")
                self.assertTrue(metrics["buttonsNoOverlap"], f"vw={vw}: {metrics}")

            # At 320px and 390px, opening both dropdowns keeps them inside viewport width
            for vw, vh in ((320, 800), (390, 844)):
                page.set_viewport_size({"width": vw, "height": vh})
                page.wait_for_function(
                    "(w) => window.innerWidth === w", arg=vw, timeout=5000
                )
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                for trigger_id, menu_id in (
                    ("btn-export-diagnostics-menu", "settings-export-diagnostics-menu"),
                    ("btn-health-tools-menu", "settings-health-tools-menu"),
                ):
                    page.click(f"#{trigger_id}")
                    page.wait_for_selector(f"#{menu_id}:not(.hidden)", timeout=5000)
                    page.evaluate(
                        "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                    )
                    menu_metrics = page.evaluate(
                        """(menuId) => {
                            const menu = document.getElementById(menuId);
                            const r = menu.getBoundingClientRect();
                            return {
                                hidden: menu.classList.contains('hidden'),
                                left: r.left,
                                right: r.right,
                                width: r.width,
                                vw: window.innerWidth,
                            };
                        }""",
                        menu_id,
                    )
                    self.assertFalse(
                        menu_metrics["hidden"], f"vw={vw} {menu_id}: {menu_metrics}"
                    )
                    self.assertGreaterEqual(
                        menu_metrics["left"], -1, f"vw={vw} {menu_id}: {menu_metrics}"
                    )
                    self.assertLessEqual(
                        menu_metrics["right"],
                        menu_metrics["vw"] + 1,
                        f"vw={vw} {menu_id}: {menu_metrics}",
                    )
                    page.keyboard.press("Escape")
                    page.wait_for_selector(
                        f"#{menu_id}.hidden", state="attached", timeout=5000
                    )
        finally:
            context.close()

    def test_runtime_diagnostics_tabs_log_drawer_and_inline_error_retry_recovery(
        self,
    ) -> None:
        context, page = self._open_studio_page()
        try:
            with self.mock_state.lock:
                self.mock_state.fail_sidecars = True
                self.mock_state.fail_traces = True

            page.evaluate("() => switchTab('settings')")
            page.evaluate("() => switchSettingsCategoryTab('updates')")

            # Only Sidecars (default active) and Recent Traces tabs exist
            tab_ids = page.evaluate(
                "() => Array.from(document.querySelectorAll('#settings-runtime-diagnostics-card .runtime-diag-tab')).map(el => el.id)"
            )
            self.assertEqual(tab_ids, ["diag-tab-sidecars", "diag-tab-traces"])
            self.assertTrue(
                page.locator("#diag-tab-sidecars").evaluate(
                    "el => el.classList.contains('active') && el.getAttribute('aria-selected') === 'true' && el.getAttribute('tabindex') === '0'"
                )
            )
            self.assertTrue(
                page.locator("#diag-panel-sidecars").evaluate(
                    "el => !el.classList.contains('hidden')"
                )
            )
            self.assertTrue(
                page.locator("#diag-panel-traces").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )

            # Wait for inline error banner in Sidecars table
            sidecar_alert = page.locator("#diag-sidecars-tbody [role='alert']")
            sidecar_alert.wait_for(state="visible", timeout=3000)
            self.assertEqual(page.locator("#diag-sidecars-tbody img").count(), 0)
            sidecar_retry = sidecar_alert.locator(".bridge-inline-retry-btn")
            self.assertTrue(sidecar_retry.is_visible())

            # Recover sidecars and click Retry
            with self.mock_state.lock:
                self.mock_state.fail_sidecars = False
            sidecar_retry.click()
            page.wait_for_function(
                "() => document.querySelectorAll('#diag-sidecars-tbody [role=\"alert\"]').length === 0 && "
                "document.getElementById('diag-sidecars-tbody').textContent.includes('llama-server')"
            )

            # Switch to Recent Traces tab and verify inline error + Retry recovery
            page.click("#diag-tab-traces")
            trace_alert = page.locator("#diag-traces-tbody [role='alert']")
            trace_alert.wait_for(state="visible", timeout=3000)
            self.assertEqual(page.locator("#diag-traces-tbody script").count(), 0)
            trace_retry = trace_alert.locator(".bridge-inline-retry-btn")
            self.assertTrue(trace_retry.is_visible())

            with self.mock_state.lock:
                self.mock_state.fail_traces = False
            trace_retry.click()
            page.wait_for_function(
                "() => document.querySelectorAll('#diag-traces-tbody [role=\"alert\"]').length === 0 && "
                "document.getElementById('diag-traces-tbody').textContent.includes('chat.local')"
            )

            # Open Live Log Drawer button launches #developer-log-drawer
            self.assertTrue(
                page.locator("#developer-log-drawer").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            page.click("#btn-view-live-logs")
            self.assertFalse(
                page.locator("#developer-log-drawer").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
        finally:
            context.close()

    def test_build_diagnostics_plain_text_summary_timestamp_fallbacks(self) -> None:
        context, page = self._open_studio_page()
        try:
            summaries = page.evaluate(
                """() => {
                    const bundleSummary = buildDiagnosticsPlainTextSummary({
                        generated_at: '2026-12-21T12:00:00Z',
                        app_version: '1.5.4-beta.2',
                        doctor: { platform: 'Linux', python_version: '3.12' },
                        sidecars: { llama_cpp_running: true, llama_cpp_available: true },
                        traces: [{}],
                        logs: [{ level: 'ERROR', ts_iso: '2026-12-21T11:55:00Z', source: 'bridge', message: 'err1' }],
                    });
                    const legacySummary = buildDiagnosticsPlainTextSummary({
                        exported_at: '2026-12-20T09:30:00Z',
                        app_version: '1.5.4-beta.2',
                        doctor: { platform: 'Windows', python_version: '3.12' },
                        sidecars: { llama_cpp_available: true },
                        traces: [],
                        logs: [{ level: 'ERROR', time: '09:29:00', source: 'mcp', message: 'err2' }],
                    });
                    return { bundleSummary, legacySummary };
                }"""
            )
            self.assertIn("Generated: 2026-12-21T12:00:00Z", summaries["bundleSummary"])
            self.assertIn(
                "[2026-12-21T11:55:00Z] (bridge) err1", summaries["bundleSummary"]
            )
            self.assertIn("Generated: 2026-12-20T09:30:00Z", summaries["legacySummary"])
            self.assertIn("[09:29:00] (mcp) err2", summaries["legacySummary"])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
