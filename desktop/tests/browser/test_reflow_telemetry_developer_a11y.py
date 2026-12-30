"""Automated WCAG 2.2 SC 1.4.10 Reflow tests for telemetry bar and Developer controls.

Verifies:
1. Static CSS contracts in ``desktop/ui/styles/views/responsive.css`` and
   ``desktop/ui/styles/views/developer.css``.
2. At 320x568 viewport (400% zoom) across all 8 views:
   - ``.runtime-telemetry-bar`` and ``.rt-bar-left`` report ``scrollWidth <= clientWidth``.
   - ``#rt-vram-gauge-btn`` and ``#btn-vram-inspector-toggle`` stay within 320px right edge.
3. In ``#view-developer`` at 320x568 viewport:
   - ``#view-developer`` and both ``.dev-seg-group`` elements report ``scrollWidth <= clientWidth``.
   - ``#dev-tab-claude-code`` and all ``.dev-seg-btn`` controls stay within 320px right edge.
4. All interactive controls in ``.runtime-telemetry-bar`` and ``.dev-seg-group`` are keyboard
   focusable with visible ``:focus-visible`` outlines and meet ``--target-min-size`` (>= 24px).
5. At 1280x800 desktop viewport:
   - ``.runtime-telemetry-bar`` remains a single 36px row.
   - Both ``.dev-seg-group`` controls render on a single horizontal line.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
RESPONSIVE_CSS = UI_DIR / "styles" / "views" / "responsive.css"
DEVELOPER_CSS = UI_DIR / "styles" / "views" / "developer.css"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

DESKTOP_TABS: tuple[str, ...] = (
    "chat",
    "cowork",
    "projects",
    "skills",
    "models",
    "cloud",
    "developer",
    "settings",
)

MIN_TARGET_PX = 24.0
SUBPIXEL_TOLERANCE = 0.5

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves ``desktop/ui`` static files and mocks ``/api/*`` endpoints."""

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
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestReflowTelemetryDeveloperStatic(unittest.TestCase):
    """Static CSS contract checks for narrow-viewport reflow rules."""

    def test_responsive_css_defines_telemetry_reflow_rules(self) -> None:
        css = RESPONSIVE_CSS.read_text(encoding="utf-8")
        idx = css.index("@media (max-width: 540px)")
        narrow_block = css[idx:]
        for expected in (
            ".runtime-telemetry-bar",
            "height: auto;",
            "max-height: none;",
            "overflow: visible;",
            "flex-wrap: wrap;",
            ".rt-bar-left",
            ".rt-active-model",
            ".rt-vram-track",
            ".rt-ram-text",
            "border-left: none;",
        ):
            self.assertIn(expected, narrow_block)

    def test_developer_css_defines_seg_group_wrap_and_narrow_rules(self) -> None:
        css = DEVELOPER_CSS.read_text(encoding="utf-8")
        self.assertIn(".dev-seg-group", css)
        self.assertIn("flex-wrap: wrap;", css)
        self.assertIn("max-width: 100%;", css)
        idx = css.index("@media (max-width: 540px)")
        narrow_block = css[idx:]
        for expected in (
            ".dev-card",
            "padding: 12px;",
            ".dev-seg-btn",
            "min-height: var(--target-min-size);",
        ):
            self.assertIn(expected, narrow_block)


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail).",
)
class TestReflowTelemetryDeveloperBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 1.4.10 reflow verification."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
            )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _open_page(self, playwright: Any, width: int, height: int) -> tuple[Any, Any]:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(f"{self.base_url}/index.html", wait_until="domcontentloaded")
        page.wait_for_selector(
            "#runtime-telemetry-bar", state="attached", timeout=15000
        )
        page.evaluate(
            """() => {
                const overlay = document.getElementById('startup-resource-overlay');
                if (overlay) overlay.style.display = 'none';
            }"""
        )
        return browser, page

    def _switch_tab(self, page: Any, tab: str) -> None:
        page.evaluate(
            """(tabName) => {
                const btn = document.querySelector(`.nav-item[data-tab="${tabName}"]`);
                if (btn) btn.click();
                document.querySelectorAll('.tab-view').forEach(el => {
                    el.classList.toggle('active', el.id === `view-${tabName}`);
                });
            }""",
            tab,
        )

    def test_telemetry_bar_reflows_at_320x568_across_all_views(self) -> None:
        with sync_playwright() as p:
            browser, page = self._open_page(p, 320, 568)
            try:
                for state_name in ("idle", "resident"):
                    if state_name == "resident":
                        page.evaluate(
                            """() => {
                                const bar = document.getElementById('runtime-telemetry-bar');
                                bar.classList.remove('state-idle');
                                document.getElementById('rt-status-text').textContent = 'RESIDENT';
                                document.getElementById('rt-active-model').textContent = 'qwen2.5-coder:32b-instruct-q4_K_M';
                                document.getElementById('rt-vram-text').textContent = 'VRAM 12.4 / 16.0 GB';
                                document.getElementById('rt-ram-text').textContent = 'RAM 18.2 GB Free';
                                document.getElementById('btn-rt-eject').classList.remove('hidden');
                            }"""
                        )
                    for tab in DESKTOP_TABS:
                        self._switch_tab(page, tab)
                        metrics = page.evaluate(
                            """() => {
                                const bar = document.getElementById('runtime-telemetry-bar');
                                const left = bar.querySelector('.rt-bar-left');
                                const vramBtn = document.getElementById('rt-vram-gauge-btn');
                                const inspBtn = document.getElementById('btn-vram-inspector-toggle');
                                const ejectBtn = document.getElementById('btn-rt-eject');
                                return {
                                    barScrollW: bar.scrollWidth,
                                    barClientW: bar.clientWidth,
                                    leftScrollW: left.scrollWidth,
                                    leftClientW: left.clientWidth,
                                    vramRect: vramBtn.getBoundingClientRect().toJSON(),
                                    inspRect: inspBtn.getBoundingClientRect().toJSON(),
                                    ejectHidden: ejectBtn.classList.contains('hidden'),
                                    ejectRect: ejectBtn.getBoundingClientRect().toJSON(),
                                };
                            }"""
                        )
                        self.assertLessEqual(
                            metrics["barScrollW"],
                            metrics["barClientW"] + 1,
                            f"[{state_name}][{tab}] .runtime-telemetry-bar overflows: {metrics}",
                        )
                        self.assertLessEqual(
                            metrics["leftScrollW"],
                            metrics["leftClientW"] + 1,
                            f"[{state_name}][{tab}] .rt-bar-left overflows: {metrics}",
                        )
                        self.assertLessEqual(
                            metrics["vramRect"]["right"],
                            320.0 + SUBPIXEL_TOLERANCE,
                            f"[{state_name}][{tab}] #rt-vram-gauge-btn clipped: {metrics['vramRect']}",
                        )
                        self.assertGreaterEqual(
                            metrics["vramRect"]["height"],
                            MIN_TARGET_PX - SUBPIXEL_TOLERANCE,
                            f"[{state_name}][{tab}] #rt-vram-gauge-btn height < 24px: {metrics['vramRect']}",
                        )
                        self.assertLessEqual(
                            metrics["inspRect"]["right"],
                            320.0 + SUBPIXEL_TOLERANCE,
                            f"[{state_name}][{tab}] #btn-vram-inspector-toggle clipped: {metrics['inspRect']}",
                        )
                        if not metrics["ejectHidden"]:
                            self.assertLessEqual(
                                metrics["ejectRect"]["right"],
                                320.0 + SUBPIXEL_TOLERANCE,
                                f"[{state_name}][{tab}] #btn-rt-eject clipped: {metrics['ejectRect']}",
                            )
            finally:
                browser.close()

    def test_developer_view_and_seg_groups_reflow_at_320x568(self) -> None:
        with sync_playwright() as p:
            browser, page = self._open_page(p, 320, 568)
            try:
                self._switch_tab(page, "developer")
                metrics = page.evaluate(
                    """() => {
                        const view = document.getElementById('view-developer');
                        const groups = Array.from(view.querySelectorAll('.dev-seg-group')).map(g => ({
                            label: g.getAttribute('aria-label') || '',
                            scrollWidth: g.scrollWidth,
                            clientWidth: g.clientWidth,
                            right: g.getBoundingClientRect().right,
                            buttons: Array.from(g.querySelectorAll('.dev-seg-btn')).map(b => ({
                                id: b.id || b.textContent.trim(),
                                rect: b.getBoundingClientRect().toJSON(),
                            })),
                        }));
                        const claudeTab = document.getElementById('dev-tab-claude-code');
                        return {
                            viewScrollW: view.scrollWidth,
                            viewClientW: view.clientWidth,
                            claudeRect: claudeTab.getBoundingClientRect().toJSON(),
                            groups,
                        };
                    }"""
                )
                self.assertLessEqual(
                    metrics["viewScrollW"],
                    metrics["viewClientW"] + 1,
                    f"#view-developer overflows horizontally at 320px: {metrics}",
                )
                self.assertEqual(len(metrics["groups"]), 2)
                self.assertLessEqual(
                    metrics["claudeRect"]["right"],
                    320.0 + SUBPIXEL_TOLERANCE,
                    f"#dev-tab-claude-code clipped: {metrics['claudeRect']}",
                )
                for grp in metrics["groups"]:
                    self.assertLessEqual(
                        grp["scrollWidth"],
                        grp["clientWidth"] + 1,
                        f".dev-seg-group ({grp['label']}) overflows: {grp}",
                    )
                    self.assertLessEqual(
                        grp["right"],
                        320.0 + SUBPIXEL_TOLERANCE,
                        f".dev-seg-group ({grp['label']}) right > 320: {grp}",
                    )
                    for btn in grp["buttons"]:
                        self.assertLessEqual(
                            btn["rect"]["right"],
                            320.0 + SUBPIXEL_TOLERANCE,
                            f".dev-seg-btn ({btn['id']}) clipped: {btn['rect']}",
                        )
                        self.assertGreaterEqual(
                            btn["rect"]["height"],
                            MIN_TARGET_PX - SUBPIXEL_TOLERANCE,
                            f".dev-seg-btn ({btn['id']}) height < 24px: {btn['rect']}",
                        )
            finally:
                browser.close()

    def test_controls_focus_visible_and_target_size_at_320x568(self) -> None:
        with sync_playwright() as p:
            browser, page = self._open_page(p, 320, 568)
            try:
                self._switch_tab(page, "developer")
                # Trigger keyboard modality in Chromium so programmatic focus matches :focus-visible
                page.keyboard.press("Tab")
                selectors = [
                    "#rt-vram-gauge-btn",
                    "#btn-vram-inspector-toggle",
                    "#dev-tab-cursor",
                    "#dev-tab-claude-code",
                    '[data-dev-log-filter="all"]',
                    '[data-dev-log-filter="err"]',
                ]
                for sel in selectors:
                    info = page.evaluate(
                        """(selector) => {
                            const el = document.querySelector(selector);
                            if (!el) return null;
                            if (el.getAttribute('tabindex') === '-1') {
                                el.setAttribute('tabindex', '0');
                            }
                            el.focus();
                            const cs = getComputedStyle(el);
                            const rect = el.getBoundingClientRect();
                            return {
                                focused: document.activeElement === el,
                                matchesFocusVisible: el.matches(':focus-visible'),
                                outlineStyle: cs.outlineStyle,
                                outlineWidth: parseFloat(cs.outlineWidth) || 0,
                                boxShadow: cs.boxShadow,
                                width: rect.width,
                                height: rect.height,
                            };
                        }""",
                        sel,
                    )
                    self.assertIsNotNone(info, f"Missing element {sel}")
                    self.assertTrue(info["focused"], f"{sel} could not receive focus")
                    self.assertTrue(
                        info["matchesFocusVisible"],
                        f"{sel} did not match :focus-visible",
                    )
                    has_outline = (
                        info["outlineStyle"] != "none" and info["outlineWidth"] > 0
                    )
                    has_shadow = info["boxShadow"] not in ("", "none")
                    self.assertTrue(
                        has_outline or has_shadow,
                        f"{sel} has no visible :focus-visible indicator: {info}",
                    )
                    self.assertGreaterEqual(
                        info["height"],
                        MIN_TARGET_PX - SUBPIXEL_TOLERANCE,
                        f"{sel} height < 24px: {info}",
                    )
            finally:
                browser.close()

    def test_desktop_1280x800_preserves_single_row_telemetry_and_seg_groups(
        self,
    ) -> None:
        with sync_playwright() as p:
            browser, page = self._open_page(p, 1280, 800)
            try:
                self._switch_tab(page, "developer")
                metrics = page.evaluate(
                    """() => {
                        const bar = document.getElementById('runtime-telemetry-bar');
                        const barRect = bar.getBoundingClientRect();
                        const view = document.getElementById('view-developer');
                        const groups = Array.from(view.querySelectorAll('.dev-seg-group')).map(g => ({
                            label: g.getAttribute('aria-label') || '',
                            tops: Array.from(g.querySelectorAll('.dev-seg-btn')).map(
                                b => Math.round(b.getBoundingClientRect().top)
                            ),
                        }));
                        return {
                            barHeight: Math.round(barRect.height),
                            groups,
                        };
                    }"""
                )
                self.assertEqual(
                    metrics["barHeight"],
                    36,
                    f"Desktop telemetry bar height should remain 36px, got {metrics['barHeight']}",
                )
                self.assertEqual(len(metrics["groups"]), 2)
                for grp in metrics["groups"]:
                    self.assertEqual(
                        len(set(grp["tops"])),
                        1,
                        f"Desktop .dev-seg-group ({grp['label']}) wrapped onto multiple lines: {grp['tops']}",
                    )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
