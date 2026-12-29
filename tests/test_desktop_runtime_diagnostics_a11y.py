"""Automated DOM and live Chromium accessibility regression tests for Settings Runtime Diagnostics.

Verifies:
1. Static WAI-ARIA tablist/tab/tabpanel markup in `desktop/ui/index.html`
   (`aria-controls`, roving `tabindex`, `.hidden` inactive panels) for the
   surviving Sidecars and Recent Traces tabs, focusable labeled scroll regions
   (`tabindex="0"`, `role="region"`, `aria-label`) on both
   `.runtime-diag-table-wrap` containers, and the accessible
   `#btn-view-live-logs` entry point for `#developer-log-drawer`.
2. CSS panel visibility (`.runtime-diag-panel` / `.runtime-diag-panel.hidden`)
   and `:focus-visible` outline rules for `.runtime-diag-tab` and
   `.runtime-diag-table-wrap` in `desktop/ui/styles/views.css`.
3. `AriaTabController.createTablist` wiring and programmatic `.sync()` in
   `desktop/ui/app.js`.
4. Live headless Chromium behavior with overflowing `/api/system/sidecars`
   and `/api/traces/recent` rows:
   - Zero `scrollable-region-focusable` violations across both panels in
     both dark and light themes (plus failing negative control).
   - `ArrowRight`, `ArrowLeft`, `Home`, and `End` tab switching with roving
     `tabindex`, `aria-selected`, `aria-controls`, and panel visibility
     (plus failing keyboard/focus regression negative control).
   - Keyboard focus and scrolling (`PageDown`/`ArrowDown`) on each
     `.runtime-diag-table-wrap`.
   - Programmatic `switchRuntimeDiagSubTab()` calls sync ARIA state and panel
     visibility via `_diagTabsController.sync()` without stealing focus.
   - Accessible `#btn-view-live-logs` entry point opens `#developer-log-drawer`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
APP_JS = UI_DIR / "app.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _RuntimeDiagHtmlInspector(HTMLParser):
    """Extracts tabs, panels, and table wrappers inside `#settings-runtime-diagnostics-card`."""

    def __init__(self) -> None:
        super().__init__()
        self._in_card = False
        self._depth = 0
        self.tablist: dict[str, str] | None = None
        self.tabs: list[dict[str, str]] = []
        self.panels: list[dict[str, str]] = []
        self.table_wraps: list[dict[str, str]] = []
        self.live_logs_btn: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        if not self._in_card:
            if attr_map.get("id") == "settings-runtime-diagnostics-card":
                self._in_card = True
                self._depth = 1
            return

        self._depth += 1
        classes = set(attr_map.get("class", "").split())
        if "runtime-diag-tabs" in classes:
            self.tablist = attr_map
        elif tag == "button" and "runtime-diag-tab" in classes:
            self.tabs.append(attr_map)
        elif tag == "button" and attr_map.get("id") == "btn-view-live-logs":
            self.live_logs_btn = attr_map
        elif "runtime-diag-panel" in classes:
            self.panels.append(attr_map)
        elif "runtime-diag-table-wrap" in classes:
            self.table_wraps.append(attr_map)

    def handle_endtag(self, tag: str) -> None:
        if self._in_card:
            self._depth -= 1
            if self._depth == 0:
                self._in_card = False


def _build_overflowing_logs(count: int = 60) -> list[dict[str, Any]]:
    levels = ("INFO", "WARN", "ERROR", "DEBUG")
    return [
        {
            "seq": i + 1,
            "time": f"12:00:{i % 60:02d}",
            "level": levels[i % len(levels)],
            "source": "bridge",
            "message": (
                f"Runtime diagnostic log entry #{i + 1}: "
                + "overflow-padding-segment-" * 6
            ),
        }
        for i in range(count)
    ]


def _build_overflowing_sidecars(count: int = 40) -> dict[str, Any]:
    hardware_fit = {
        f"local-gguf-model-{i:02d}": {
            "can_run": i % 2 == 0,
            "required_gb": 4 + (i % 8),
            "summary": (
                f"Estimated memory footprint for model #{i:02d} with extended "
                "telemetry details to ensure horizontal and vertical scroll overflow."
            ),
        }
        for i in range(count)
    }
    return {
        "llama_cpp_available": True,
        "llama_cpp_running": True,
        "sd_cpp_available": True,
        "installed_gguf": ["qwen2.5-7b.gguf"],
        "installed_local_image": ["sd-turbo.gguf"],
        "hardware_fit": hardware_fit,
    }


def _build_overflowing_traces(count: int = 50) -> list[dict[str, Any]]:
    return [
        {
            "started_at": 1766300000 + i * 3,
            "status": "ERROR" if i % 9 == 0 else "OK",
            "capability_id": f"cap.diagnostics.{i % 5}",
            "model_id": "llama3.2:3b",
            "name": f"agent.turn.{i + 1}",
            "duration_s": 0.125 + (i % 7) * 0.05,
            "tool_name": f"diagnostics_probe_{i % 4}",
        }
        for i in range(count)
    ]


class _MockDiagnosticsBridgeHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static assets and mocks diagnostics API endpoints."""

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
            if path == "/api/logs":
                self._send_json(
                    {
                        "success": True,
                        "log_file": "~/.pai/logs/bridge.log",
                        "logs": _build_overflowing_logs(),
                    }
                )
                return
            if path == "/api/system/sidecars":
                self._send_json(_build_overflowing_sidecars())
                return
            if path == "/api/traces/recent":
                self._send_json({"success": True, "spans": _build_overflowing_traces()})
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


def _audit_scrollable_regions_in_page(
    page: Any, root_selector: str
) -> list[dict[str, Any]]:
    """Checks WCAG 2.1.1 / axe `scrollable-region-focusable` on visible overflowing elements."""
    return page.evaluate(
        """(rootSel) => {
            const root = document.querySelector(rootSel);
            if (!root) return [{ selector: rootSel, reason: "root-not-found" }];
            const violations = [];
            const elements = root.querySelectorAll("*");
            for (const el of elements) {
                const style = window.getComputedStyle(el);
                if (style.display === "none" || style.visibility === "hidden") continue;
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) continue;

                const overflowY = style.overflowY;
                const overflowX = style.overflowX;
                const scrollsY = (overflowY === "auto" || overflowY === "scroll") && el.scrollHeight > el.clientHeight + 1;
                const scrollsX = (overflowX === "auto" || overflowX === "scroll") && el.scrollWidth > el.clientWidth + 1;
                if (!scrollsY && !scrollsX) continue;

                const hasFocusableSelf = el.tabIndex >= 0;
                const hasFocusableChild = Boolean(
                    el.querySelector(
                        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
                    )
                );
                if (!hasFocusableSelf && !hasFocusableChild) {
                    violations.push({
                        tag: el.tagName.toLowerCase(),
                        id: el.id || "",
                        className: el.className || "",
                        reason: "scrollable-region-focusable",
                    });
                }
            }
            return violations;
        }""",
        root_selector,
    )


class TestRuntimeDiagnosticsAccessibilityStatic(unittest.TestCase):
    """Static markup, CSS, and JS wiring checks for Settings Runtime Diagnostics."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.views_css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((UI_DIR / "styles" / "views").glob("*.css"))
        )
        cls.app_js = read_all_ui_modules_source()
        cls.inspector = _RuntimeDiagHtmlInspector()
        cls.inspector.feed(cls.html_text)

    def test_tablist_tabs_and_panels_have_aria_controls_roving_tabindex_and_hidden(
        self,
    ) -> None:
        self.assertIsNotNone(self.inspector.tablist)
        assert self.inspector.tablist is not None
        self.assertEqual(self.inspector.tablist.get("role"), "tablist")
        self.assertEqual(
            self.inspector.tablist.get("aria-label"), "Runtime Diagnostics Views"
        )

        expected_tabs = [
            ("diag-tab-sidecars", "sidecars", "diag-panel-sidecars", "true", "0"),
            ("diag-tab-traces", "traces", "diag-panel-traces", "false", "-1"),
        ]
        self.assertEqual(len(self.inspector.tabs), 2)
        for tab, (tab_id, key, panel_id, selected, tabindex) in zip(
            self.inspector.tabs, expected_tabs, strict=True
        ):
            self.assertEqual(tab.get("id"), tab_id)
            self.assertEqual(tab.get("role"), "tab")
            self.assertEqual(tab.get("data-diag-tab"), key)
            self.assertEqual(tab.get("aria-controls"), panel_id)
            self.assertEqual(tab.get("aria-selected"), selected)
            self.assertEqual(tab.get("tabindex"), tabindex)

        expected_panels = [
            ("diag-panel-sidecars", "diag-tab-sidecars", False),
            ("diag-panel-traces", "diag-tab-traces", True),
        ]
        self.assertEqual(len(self.inspector.panels), 2)
        for panel, (panel_id, labelledby, should_be_hidden) in zip(
            self.inspector.panels, expected_panels, strict=True
        ):
            self.assertEqual(panel.get("id"), panel_id)
            self.assertEqual(panel.get("role"), "tabpanel")
            self.assertEqual(panel.get("aria-labelledby"), labelledby)
            classes = set(panel.get("class", "").split())
            self.assertNotIn("active", classes)
            if should_be_hidden:
                self.assertIn("hidden", classes)
            else:
                self.assertNotIn("hidden", classes)

        # Single clear accessible runtime logs entry point in card header
        self.assertIsNotNone(self.inspector.live_logs_btn)
        assert self.inspector.live_logs_btn is not None
        self.assertEqual(self.inspector.live_logs_btn.get("type"), "button")
        self.assertEqual(
            self.inspector.live_logs_btn.get("aria-controls"), "developer-log-drawer"
        )
        self.assertNotIn('id="diag-tab-logs"', self.html_text)
        self.assertNotIn('id="diag-panel-logs"', self.html_text)

    def test_surviving_table_wraps_are_focusable_labeled_regions(self) -> None:
        expected_labels = [
            "Local sidecars table",
            "Recent execution traces table",
        ]
        self.assertEqual(len(self.inspector.table_wraps), 2)
        for wrap, label in zip(
            self.inspector.table_wraps, expected_labels, strict=True
        ):
            self.assertEqual(wrap.get("tabindex"), "0")
            self.assertEqual(wrap.get("role"), "region")
            self.assertEqual(wrap.get("aria-label"), label)

    def test_views_css_uses_hidden_panel_visibility_and_focus_visible_rings(
        self,
    ) -> None:
        self.assertIn(".runtime-diag-panel.hidden", self.views_css)
        self.assertNotIn(".runtime-diag-panel.active", self.views_css)
        self.assertIn(".runtime-diag-tab:focus-visible", self.views_css)
        self.assertIn(".runtime-diag-table-wrap:focus-visible", self.views_css)
        match = re.search(
            r"\.runtime-diag-table-wrap:focus-visible\s*\{(?P<body>[^}]*)\}",
            self.views_css,
        )
        self.assertIsNotNone(match)
        assert match is not None
        self.assertIn("outline: 2px solid var(--text-main)", match.group("body"))
        self.assertIn("outline-offset: -2px", match.group("body"))

    def test_app_js_wires_diagnostics_tabs_through_aria_tab_controller(self) -> None:
        self.assertIn("AriaTabController.createTablist(", self.app_js)
        self.assertIn('container: ".runtime-diag-tabs"', self.app_js)
        self.assertIn('tabSelector: ".runtime-diag-tab"', self.app_js)
        self.assertIn("_diagTabsController.sync(_diagActiveSubTab)", self.app_js)


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser accessibility tests",
)
class TestRuntimeDiagnosticsAccessibilityBrowser(unittest.TestCase):
    """Live headless Chromium verification for runtime diagnostics tabs and tables."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _MockDiagnosticsBridgeHandler
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_path = Path("/usr/bin/google-chrome")
        if chrome_path.is_file():
            launch_kwargs["executable_path"] = str(chrome_path)
        cls.browser = cls.pw.chromium.launch(**launch_kwargs)
        cls.context = cls.browser.new_context(
            viewport={"width": 1280, "height": 900}, bypass_csp=True
        )
        cls.page = cls.context.new_page()
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html#port={cls.port}", wait_until="load"
        )
        cls.page.wait_for_function(
            "() => typeof switchTab === 'function' && typeof refreshRuntimeDiagnostics === 'function'",
            timeout=15000,
        )
        cls.page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) el.style.display = 'none';
                }
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
                switchTab('settings');
                if (typeof switchSettingsCategoryTab === 'function') {
                    switchSettingsCategoryTab('updates');
                }
            }"""
        )
        cls.page.wait_for_function(
            "() => Boolean(document.querySelector('.runtime-diag-tabs')?._ariaTablistBound) && document.querySelectorAll('#diag-sidecars-tbody tr').length >= 30 && document.querySelectorAll('#diag-traces-tbody tr').length >= 40",
            timeout=15000,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def setUp(self) -> None:
        self.page.evaluate(
            """() => {
                document.documentElement.setAttribute('data-theme', 'dark');
                const drawer = document.getElementById('developer-log-drawer');
                if (drawer) drawer.classList.add('hidden');
                if (typeof switchRuntimeDiagSubTab === 'function') {
                    switchRuntimeDiagSubTab('sidecars');
                }
            }"""
        )

    def _get_tab_state(self) -> dict[str, Any]:
        return self.page.evaluate(
            """() => {
                const tabs = Array.from(document.querySelectorAll('.runtime-diag-tab')).map((t) => ({
                    id: t.id,
                    key: t.getAttribute('data-diag-tab'),
                    selected: t.getAttribute('aria-selected'),
                    controls: t.getAttribute('aria-controls'),
                    tabindex: t.getAttribute('tabindex'),
                    active: t.classList.contains('active'),
                }));
                const panels = ['sidecars', 'traces'].map((k) => {
                    const p = document.getElementById(`diag-panel-${k}`);
                    return {
                        id: p.id,
                        hidden: p.classList.contains('hidden'),
                        display: window.getComputedStyle(p).display,
                    };
                });
                return {
                    activeId: document.activeElement ? document.activeElement.id : null,
                    tabs,
                    panels,
                };
            }"""
        )

    def _assert_arrow_right_from_sidecars_to_traces(self) -> None:
        self.page.locator("#diag-tab-sidecars").focus()
        self.page.keyboard.press("ArrowRight")
        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "diag-tab-traces")
        self.assertEqual([t["selected"] for t in st["tabs"]], ["false", "true"])
        self.assertEqual([t["tabindex"] for t in st["tabs"]], ["-1", "0"])
        self.assertEqual([p["hidden"] for p in st["panels"]], [True, False])
        self.assertEqual([p["display"] for p in st["panels"]], ["none", "block"])

    def test_arrow_home_end_keyboard_navigation_and_roving_tabindex(self) -> None:
        # ArrowRight -> traces
        self._assert_arrow_right_from_sidecars_to_traces()

        # ArrowRight wraps -> sidecars
        self.page.keyboard.press("ArrowRight")
        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "diag-tab-sidecars")
        self.assertEqual([t["selected"] for t in st["tabs"]], ["true", "false"])
        self.assertEqual([t["tabindex"] for t in st["tabs"]], ["0", "-1"])
        self.assertEqual([p["hidden"] for p in st["panels"]], [False, True])
        self.assertEqual([p["display"] for p in st["panels"]], ["block", "none"])

        # End -> traces
        self.page.keyboard.press("End")
        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "diag-tab-traces")
        self.assertEqual([t["tabindex"] for t in st["tabs"]], ["-1", "0"])

        # Home -> sidecars
        self.page.keyboard.press("Home")
        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "diag-tab-sidecars")
        self.assertEqual([t["tabindex"] for t in st["tabs"]], ["0", "-1"])

        # ArrowLeft wraps -> traces
        self.page.keyboard.press("ArrowLeft")
        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "diag-tab-traces")
        self.assertEqual([p["display"] for p in st["panels"]], ["none", "block"])

    def test_keyboard_focus_regression_negative_control(self) -> None:
        """Negative control: breaking AriaTabController keydown/focus handling must fail."""
        self.page.evaluate(
            """() => {
                const tablist = document.querySelector('.runtime-diag-tabs');
                window.__diagKeyboardRegressionBlocker = (ev) => {
                    if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft' || ev.key === 'Home' || ev.key === 'End') {
                        ev.stopImmediatePropagation();
                    }
                };
                tablist.addEventListener('keydown', window.__diagKeyboardRegressionBlocker, true);
            }"""
        )
        try:
            with self.assertRaises(AssertionError):
                self._assert_arrow_right_from_sidecars_to_traces()
        finally:
            self.page.evaluate(
                """() => {
                    const tablist = document.querySelector('.runtime-diag-tabs');
                    if (tablist && window.__diagKeyboardRegressionBlocker) {
                        tablist.removeEventListener('keydown', window.__diagKeyboardRegressionBlocker, true);
                        delete window.__diagKeyboardRegressionBlocker;
                    }
                }"""
            )

        # Confirm healthy behavior immediately after restoring listener
        self._assert_arrow_right_from_sidecars_to_traces()

    def test_scrollable_regions_focusable_in_dark_and_light_themes_and_keyboard_scroll(
        self,
    ) -> None:
        axe_path = os.environ.get("AXE_CORE_PATH", "").strip()
        axe_source = (
            Path(axe_path).read_text(encoding="utf-8")
            if axe_path and Path(axe_path).is_file()
            else None
        )
        if axe_source:
            self.page.add_script_tag(content=axe_source)

        for theme in ("dark", "light"):
            self.page.evaluate(
                "(t) => document.documentElement.setAttribute('data-theme', t)", theme
            )
            for tab_id, panel_id, expected_label in (
                ("diag-tab-sidecars", "diag-panel-sidecars", "Local sidecars table"),
                (
                    "diag-tab-traces",
                    "diag-panel-traces",
                    "Recent execution traces table",
                ),
            ):
                self.page.locator(f"#{tab_id}").click()
                wrap = self.page.locator(f"#{panel_id} .runtime-diag-table-wrap")

                metrics = wrap.evaluate(
                    """(el) => ({
                        scrollHeight: el.scrollHeight,
                        clientHeight: el.clientHeight,
                        tabIndex: el.tabIndex,
                        role: el.getAttribute('role'),
                        ariaLabel: el.getAttribute('aria-label'),
                    })"""
                )
                self.assertGreater(
                    metrics["scrollHeight"],
                    metrics["clientHeight"],
                    f"{panel_id} ({theme}) should overflow vertically to test scrolling",
                )
                self.assertEqual(metrics["tabIndex"], 0)
                self.assertEqual(metrics["role"], "region")
                self.assertEqual(metrics["ariaLabel"], expected_label)

                # Deterministic scrollable-region-focusable audit
                violations = _audit_scrollable_regions_in_page(
                    self.page, "#settings-runtime-diagnostics-card"
                )
                self.assertEqual(
                    violations,
                    [],
                    f"Scrollable region violations in {theme}/{panel_id}: {violations}",
                )

                # Optional axe-core verification when axe.min.js is provided
                if axe_source:
                    axe_violations = self.page.evaluate(
                        """async () => {
                            const res = await window.axe.run('#settings-runtime-diagnostics-card', {
                                runOnly: { type: 'rule', values: ['scrollable-region-focusable'] }
                            });
                            return res.violations;
                        }"""
                    )
                    self.assertEqual(
                        axe_violations,
                        [],
                        f"axe-core violations in {theme}/{panel_id}: {axe_violations}",
                    )

                # Verify keyboard scrolling on the focused table wrapper
                wrap.scroll_into_view_if_needed()
                wrap.evaluate("(el) => { el.scrollTop = 0; el.focus(); }")
                self.page.keyboard.press("PageDown")
                self.page.keyboard.press("ArrowDown")
                self.page.wait_for_function(
                    "(sel) => (document.querySelector(sel)?.scrollTop || 0) > 0",
                    arg=f"#{panel_id} .runtime-diag-table-wrap",
                    timeout=3000,
                )
                scrolled = wrap.evaluate(
                    """(el) => ({
                        isFocused: document.activeElement === el,
                        scrollTop: el.scrollTop,
                    })"""
                )
                self.assertTrue(scrolled["isFocused"])
                self.assertGreater(
                    scrolled["scrollTop"],
                    0,
                    f"Expected keyboard scroll to advance scrollTop on {panel_id} ({theme})",
                )

    def test_scrollable_region_audit_negative_control_fails_without_tabindex(
        self,
    ) -> None:
        self.page.locator("#diag-tab-sidecars").click()
        try:
            self.page.evaluate(
                "() => document.querySelector('#diag-panel-sidecars .runtime-diag-table-wrap').removeAttribute('tabindex')"
            )
            violations = _audit_scrollable_regions_in_page(
                self.page, "#settings-runtime-diagnostics-card"
            )
            self.assertTrue(
                any(v["reason"] == "scrollable-region-focusable" for v in violations),
                "Negative control must fail when tabindex is removed from overflowing wrapper",
            )
        finally:
            self.page.evaluate(
                "() => document.querySelector('#diag-panel-sidecars .runtime-diag-table-wrap').setAttribute('tabindex', '0')"
            )

    def test_programmatic_sync_preserves_focus_and_live_logs_entry_point_opens_drawer(
        self,
    ) -> None:
        # Programmatic switchRuntimeDiagSubTab('traces') syncs ARIA state without stealing focus
        refresh_btn = self.page.locator("#btn-diag-refresh")
        refresh_btn.focus()
        self.page.evaluate("() => switchRuntimeDiagSubTab('traces')")

        st = self._get_tab_state()
        self.assertEqual(st["activeId"], "btn-diag-refresh")
        self.assertEqual([t["selected"] for t in st["tabs"]], ["false", "true"])
        self.assertEqual([t["tabindex"] for t in st["tabs"]], ["-1", "0"])
        self.assertEqual([p["hidden"] for p in st["panels"]], [True, False])

        # Accessible runtime logs entry point opens #developer-log-drawer via keyboard Enter
        live_logs_btn = self.page.locator("#btn-view-live-logs")
        live_logs_btn.focus()
        self.page.keyboard.press("Enter")
        self.assertFalse(
            self.page.locator("#developer-log-drawer").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )


if __name__ == "__main__":
    unittest.main()
