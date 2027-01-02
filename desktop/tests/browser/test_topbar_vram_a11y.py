"""Automated DOM and live Chromium accessibility tests for top-bar model trigger and VRAM indicators.

Verifies:
1. `.cmd-status-badge.is-loading` maintains >= 4.5:1 contrast in dark and light
   themes (WCAG 2.2 SC 1.4.3 / G18) by keeping text at opacity 1 and moving
   animation to a decorative `::before` dot.
2. `prefers-reduced-motion: reduce` disables badge and telemetry dot animations
   (WCAG 2.2 Technique C39).
3. Non-color text cues, warning glyphs, and ARIA labels are updated for
   `.mem-low`, `.vram-warn`, and `.vram-crit` across `#custom-model-trigger`,
   `#rt-vram-gauge-btn` / `#rt-vram-text`, and `#vram-inspector-drawer`
   (WCAG 2.2 SC 1.4.1 / G14 / G205), while CPU-only systems keep VRAM warnings
   cleared and avoid `aria-live="assertive"`.
4. Redundant inline telemetry is hidden at <= 1380px and no visible child clips
   inside `#custom-model-trigger` at 1280x800, 1024x768, and 320x568.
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

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
COMPONENTS_CSS = UI_DIR / "styles" / "components.css"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static files and mocks `/api/*` endpoints."""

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


class TestTopbarVramA11yStatic(unittest.TestCase):
    """Static CSS and HTML contract checks."""

    def test_loading_badge_does_not_pulse_opacity_045(self) -> None:
        from tests._ui_modules import read_all_components_css_source

        css = read_all_components_css_source()
        match = re.search(r"@keyframes\s+cmd-status-pulse\s*\{[^}]*\}", css, re.DOTALL)
        self.assertIsNotNone(match, "@keyframes cmd-status-pulse should exist")
        self.assertNotIn("0.45", match.group(0))
        self.assertIn(".cmd-status-badge.is-loading::before", css)

    def test_reduced_motion_disables_badge_and_rt_dot_animations(self) -> None:
        from tests._ui_modules import read_all_components_css_source

        css = read_all_components_css_source()
        rm_idx = css.index("@media (prefers-reduced-motion: reduce)")
        rm_block = css[rm_idx:]
        self.assertIn(".cmd-status-badge.is-loading::before", rm_block)
        self.assertIn(".rt-status-badge .rt-status-dot", rm_block)

    def test_vram_drawer_status_note_is_polite_not_assertive(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="vram-drawer-status-note"', html)
        self.assertIn('role="status"', html)
        self.assertIn('aria-describedby="vram-drawer-status-note"', html)
        self.assertIn('id="cmd-trigger-warn"', html)
        note_line = next(
            (
                line
                for line in html.splitlines()
                if 'id="vram-drawer-status-note"' in line
            ),
            "",
        )
        self.assertNotIn('aria-live="assertive"', note_line)


class TestTopbarVramA11yBrowser(unittest.TestCase):
    """Live headless Chromium verification for contrast, cues, reduced motion, and clipping."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise RuntimeError(
                    "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
                )
            raise unittest.SkipTest("Playwright is not installed")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    def _open_page(
        self,
        playwright: Any,
        width: int = 1440,
        height: int = 900,
        reduced_motion: str = "no-preference",
    ):
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": width, "height": height},
            reduced_motion=reduced_motion,
        )
        page = context.new_page()
        page.goto(f"{self.base_url}/index.html", wait_until="networkidle")
        page.wait_for_function(
            "typeof updateUnifiedHeaderTrigger === 'function' && typeof renderRuntimeTelemetry === 'function'"
        )
        page.evaluate(
            """() => {
                if (typeof pauseRuntimeTelemetryStream === 'function') {
                    pauseRuntimeTelemetryStream();
                }
                return new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            }"""
        )
        return browser, context, page

    def test_loading_badge_contrast_dark_and_light_themes(self) -> None:
        with sync_playwright() as p:
            browser, context, page = self._open_page(p)
            try:
                page.evaluate(
                    """() => {
                        const badge = document.getElementById('cmd-model-status-badge');
                        badge.textContent = 'Loading';
                        badge.classList.remove('hidden', 'is-loaded', 'is-standby');
                        badge.classList.add('is-loading');
                    }"""
                )
                for theme in ("dark", "light"):
                    page.evaluate(
                        "(t) => document.documentElement.setAttribute('data-theme', t)",
                        theme,
                    )
                    page.evaluate(
                        """() => Promise.all(
                            document.getAnimations()
                                .filter((a) => a instanceof CSSTransition)
                                .map((a) => a.finished.catch(() => {}))
                        ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
                    )
                    page.evaluate(
                        """() => {
                            const badge = document.getElementById('cmd-model-status-badge');
                            badge.textContent = 'Loading';
                            badge.classList.remove('hidden', 'is-loaded', 'is-standby');
                            badge.classList.add('is-loading');
                        }"""
                    )
                    page.wait_for_function(
                        """() => {
                            const badge = document.getElementById('cmd-model-status-badge');
                            return Boolean(badge) && getComputedStyle(badge, '::before').animationName === 'cmd-status-pulse';
                        }""",
                        timeout=5000,
                    )
                    metrics = page.evaluate(
                        """() => {
                            const parseRgba = (str) => {
                                const m = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
                                if (!m) return [0, 0, 0, 1];
                                return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
                            };
                            const blend = (fg, bg) => {
                                const a = fg[3];
                                return [
                                    fg[0] * a + bg[0] * (1 - a),
                                    fg[1] * a + bg[1] * (1 - a),
                                    fg[2] * a + bg[2] * (1 - a),
                                    1,
                                ];
                            };
                            const relLum = ([r, g, b]) => {
                                const c = [r, g, b].map((v) => {
                                    const s = v / 255;
                                    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                                });
                                return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
                            };
                            const contrast = (c1, c2) => {
                                const l1 = relLum(c1);
                                const l2 = relLum(c2);
                                return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                            };

                            const badge = document.getElementById('cmd-model-status-badge');
                            const trigger = document.getElementById('custom-model-trigger');
                            const cs = getComputedStyle(badge);
                            const tcs = getComputedStyle(trigger);
                            const fg = parseRgba(cs.color);
                            const badgeBg = parseRgba(cs.backgroundColor);
                            const triggerBg = parseRgba(tcs.backgroundColor);
                            const effectiveBg = blend(badgeBg, triggerBg);
                            return {
                                opacity: Number(cs.opacity),
                                animationName: cs.animationName,
                                beforeAnimationName: getComputedStyle(badge, '::before').animationName,
                                ratio: contrast(fg, effectiveBg),
                            };
                        }"""
                    )
                    self.assertEqual(
                        metrics["opacity"], 1.0, f"{theme}: badge opacity must stay 1.0"
                    )
                    self.assertEqual(
                        metrics["animationName"],
                        "none",
                        f"{theme}: badge text must not animate",
                    )
                    self.assertEqual(
                        metrics["beforeAnimationName"],
                        "cmd-status-pulse",
                        f"{theme}: decorative ::before dot should animate",
                    )
                    self.assertGreaterEqual(
                        metrics["ratio"],
                        4.5,
                        f"{theme}: badge contrast {metrics['ratio']:.2f} < 4.5",
                    )
            finally:
                context.close()
                browser.close()

    def test_reduced_motion_disables_badge_and_telemetry_dot_animations(self) -> None:
        with sync_playwright() as p:
            browser, context, page = self._open_page(p, reduced_motion="reduce")
            try:
                page.evaluate(
                    """() => {
                        const badge = document.getElementById('cmd-model-status-badge');
                        badge.textContent = 'Loading';
                        badge.classList.remove('hidden', 'is-loaded', 'is-standby');
                        badge.classList.add('is-loading');
                        renderRuntimeTelemetry({
                            state: 'LOADING',
                            active_model: 'qwen2.5:7b',
                            progress_pct: 40,
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 4096,
                        });
                    }"""
                )
                state = page.evaluate(
                    """() => {
                        const badgeBefore = getComputedStyle(document.getElementById('cmd-model-status-badge'), '::before');
                        const rtDot = getComputedStyle(document.querySelector('#rt-status-badge .rt-status-dot'));
                        return {
                            badgeBeforeAnim: badgeBefore.animationName,
                            badgeBeforeOpacity: badgeBefore.opacity,
                            rtDotAnim: rtDot.animationName,
                            rtDotOpacity: rtDot.opacity,
                        };
                    }"""
                )
                self.assertEqual(state["badgeBeforeAnim"], "none")
                self.assertEqual(state["badgeBeforeOpacity"], "1")
                self.assertEqual(state["rtDotAnim"], "none")
                self.assertEqual(state["rtDotOpacity"], "1")
            finally:
                context.close()
                browser.close()

    def test_warning_text_and_aria_cues_and_cpu_only_edge_case(self) -> None:
        with sync_playwright() as p:
            browser, context, page = self._open_page(p)
            try:
                # 1. Low RAM (.mem-low) with healthy VRAM
                res = page.evaluate(
                    """() => {
                        _latestMemoryStatus = {
                            avail_ram_mb: 1024,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 2048,
                        };
                        updateUnifiedHeaderTrigger();
                        const trigger = document.getElementById('custom-model-trigger');
                        const warn = document.getElementById('cmd-trigger-warn');
                        const desc = document.getElementById('custom-model-trigger-desc');
                        return {
                            memLow: trigger.classList.contains('mem-low'),
                            warnHidden: warn.classList.contains('hidden'),
                            warnText: warn.textContent,
                            ariaLabel: trigger.getAttribute('aria-label'),
                            describedBy: trigger.getAttribute('aria-describedby') || '',
                            descText: desc ? desc.textContent : '',
                        };
                    }"""
                )
                self.assertTrue(res["memLow"])
                self.assertFalse(res["warnHidden"])
                self.assertIn("Low memory", res["warnText"])
                self.assertIsNone(res["ariaLabel"])
                self.assertIn("custom-model-trigger-desc", res["describedBy"])
                self.assertIn("Low memory", res["descText"])

                # 2. High VRAM (.vram-warn) across trigger, telemetry bar, and drawer
                res = page.evaluate(
                    """() => {
                        _latestMemoryStatus = {
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 6900,
                        };
                        updateUnifiedHeaderTrigger();
                        renderRuntimeTelemetry({
                            state: 'RESIDENT',
                            active_model: 'qwen2.5:7b',
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 6900,
                        });
                        const trigger = document.getElementById('custom-model-trigger');
                        const triggerDesc = document.getElementById('custom-model-trigger-desc');
                        const gaugeBtn = document.getElementById('rt-vram-gauge-btn');
                        const gaugeDesc = document.getElementById('rt-vram-gauge-desc');
                        return {
                            headerWarn: document.getElementById('header-vram-bar-fill').classList.contains('vram-warn'),
                            cmdWarnText: document.getElementById('cmd-trigger-warn').textContent,
                            triggerAriaLabel: trigger.getAttribute('aria-label'),
                            triggerDesc: triggerDesc ? triggerDesc.textContent : '',
                            rtVramText: document.getElementById('rt-vram-text').textContent,
                            rtGaugeAriaLabel: gaugeBtn.getAttribute('aria-label'),
                            rtGaugeDesc: gaugeDesc ? gaugeDesc.textContent : '',
                            drawerBreakdown: document.getElementById('vram-drawer-breakdown').textContent,
                            drawerNoteHidden: document.getElementById('vram-drawer-status-note').classList.contains('hidden'),
                            drawerNoteText: document.getElementById('vram-drawer-status-note').textContent,
                        };
                    }"""
                )
                self.assertTrue(res["headerWarn"])
                self.assertIn("High VRAM", res["cmdWarnText"])
                self.assertIsNone(res["triggerAriaLabel"])
                self.assertIn("High VRAM", res["triggerDesc"])
                self.assertIn("(High)", res["rtVramText"])
                self.assertIn("⚠", res["rtVramText"])
                self.assertIsNone(res["rtGaugeAriaLabel"])
                self.assertIn("High VRAM", res["rtGaugeDesc"])
                self.assertIn("(High)", res["drawerBreakdown"])
                self.assertIn("⚠", res["drawerBreakdown"])
                self.assertFalse(res["drawerNoteHidden"])
                self.assertIn("High VRAM", res["drawerNoteText"])

                # 3. Critical VRAM (.vram-crit)
                res = page.evaluate(
                    """() => {
                        _latestMemoryStatus = {
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 7900,
                        };
                        updateUnifiedHeaderTrigger();
                        renderRuntimeTelemetry({
                            state: 'RESIDENT',
                            active_model: 'qwen2.5:14b',
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 7900,
                        });
                        const trigger = document.getElementById('custom-model-trigger');
                        const triggerDesc = document.getElementById('custom-model-trigger-desc');
                        const gaugeBtn = document.getElementById('rt-vram-gauge-btn');
                        const gaugeDesc = document.getElementById('rt-vram-gauge-desc');
                        return {
                            headerCrit: document.getElementById('header-vram-bar-fill').classList.contains('vram-crit'),
                            cmdWarnText: document.getElementById('cmd-trigger-warn').textContent,
                            triggerAriaLabel: trigger.getAttribute('aria-label'),
                            triggerDesc: triggerDesc ? triggerDesc.textContent : '',
                            rtVramText: document.getElementById('rt-vram-text').textContent,
                            rtGaugeAriaLabel: gaugeBtn.getAttribute('aria-label'),
                            rtGaugeDesc: gaugeDesc ? gaugeDesc.textContent : '',
                            drawerBreakdown: document.getElementById('vram-drawer-breakdown').textContent,
                            drawerNoteText: document.getElementById('vram-drawer-status-note').textContent,
                        };
                    }"""
                )
                self.assertTrue(res["headerCrit"])
                self.assertIn("Critical VRAM", res["cmdWarnText"])
                self.assertIsNone(res["triggerAriaLabel"])
                self.assertIn("Critical VRAM", res["triggerDesc"])
                self.assertIn("(Critical)", res["rtVramText"])
                self.assertIsNone(res["rtGaugeAriaLabel"])
                self.assertIn("Critical VRAM", res["rtGaugeDesc"])
                self.assertIn("(Critical)", res["drawerBreakdown"])
                self.assertIn("Critical VRAM", res["drawerNoteText"])

                # 4. CPU-only system (no dedicated GPU) with low RAM: .vram-warn/.vram-crit must stay cleared
                res = page.evaluate(
                    """() => {
                        _latestMemoryStatus = {
                            avail_ram_mb: 900,
                            total_ram_mb: 16384,
                            vram_total_mb: 0,
                            vram_used_mb: 0,
                        };
                        updateUnifiedHeaderTrigger();
                        renderRuntimeTelemetry({
                            state: 'IDLE',
                            avail_ram_mb: 900,
                            total_ram_mb: 16384,
                            vram_total_mb: 0,
                            vram_used_mb: 0,
                        });
                        const fill = document.getElementById('header-vram-bar-fill');
                        const rtFill = document.getElementById('rt-vram-fill');
                        const drawerFill = document.getElementById('vram-drawer-bar-fill');
                        return {
                            memLow: document.getElementById('custom-model-trigger').classList.contains('mem-low'),
                            headerHasVramWarn: fill.classList.contains('vram-warn') || fill.classList.contains('vram-crit'),
                            rtHasVramWarn: rtFill.classList.contains('vram-warn') || rtFill.classList.contains('vram-crit'),
                            drawerHasVramWarn: drawerFill.classList.contains('vram-warn') || drawerFill.classList.contains('vram-crit'),
                            cmdWarnText: document.getElementById('cmd-trigger-warn').textContent,
                            rtVramText: document.getElementById('rt-vram-text').textContent,
                            drawerNoteHidden: document.getElementById('vram-drawer-status-note').classList.contains('hidden'),
                        };
                    }"""
                )
                self.assertTrue(res["memLow"])
                self.assertFalse(res["headerHasVramWarn"])
                self.assertFalse(res["rtHasVramWarn"])
                self.assertFalse(res["drawerHasVramWarn"])
                self.assertIn("Low memory", res["cmdWarnText"])
                self.assertEqual(res["rtVramText"], "VRAM N/A (CPU)")
                self.assertTrue(res["drawerNoteHidden"])
            finally:
                context.close()
                browser.close()

    def test_no_clipping_across_responsive_viewports(self) -> None:
        with sync_playwright() as p:
            for width, height in ((1280, 800), (1024, 768), (320, 568)):
                browser, context, page = self._open_page(p, width=width, height=height)
                try:
                    page.evaluate(
                        """() => {
                            activeModel = 'qwen2.5-coder:14b-instruct-q4_K_M';
                            _activeTriggerLabel = 'qwen2.5-coder:14b-instruct-q4_K_M';
                            _lastRuntimeSnapshot = { state: 'LOADING', active_model: activeModel };
                            _latestMemoryStatus = {
                                avail_ram_mb: 1024,
                                total_ram_mb: 16384,
                                vram_total_mb: 8192,
                                vram_used_mb: 7200,
                            };
                            updateUnifiedHeaderTrigger();
                        }"""
                    )
                    layout = page.evaluate(
                        """() => {
                            const trigger = document.getElementById('custom-model-trigger');
                            const summary = trigger.querySelector('.cmd-trigger-summary');
                            const textEl = document.getElementById('cmd-trigger-text');
                            const badgeEl = document.getElementById('cmd-model-status-badge');
                            const warnEl = document.getElementById('cmd-trigger-warn');
                            const memSep = document.getElementById('cmd-trigger-mem-sep');
                            const memEl = document.getElementById('cmd-trigger-mem');
                            const vramBar = document.getElementById('header-vram-bar');
                            const tRect = trigger.getBoundingClientRect();
                            const sRect = summary.getBoundingClientRect();
                            const box = (el) => {
                                const r = el.getBoundingClientRect();
                                return { left: r.left, right: r.right, width: r.width, height: r.height };
                            };
                            return {
                                memSepDisplay: getComputedStyle(memSep).display,
                                memDisplay: getComputedStyle(memEl).display,
                                vramBarDisplay: getComputedStyle(vramBar).display,
                                triggerRect: { left: tRect.left, right: tRect.right, width: tRect.width, height: tRect.height },
                                summaryRect: { left: sRect.left, right: sRect.right, width: sRect.width },
                                summaryScrollWidth: summary.scrollWidth,
                                summaryClientWidth: summary.clientWidth,
                                text: box(textEl),
                                badge: box(badgeEl),
                                warn: box(warnEl),
                            };
                        }"""
                    )
                    vp = f"{width}x{height}"
                    self.assertEqual(
                        layout["memSepDisplay"], "none", f"{vp}: mem-sep must be hidden"
                    )
                    self.assertEqual(
                        layout["memDisplay"], "none", f"{vp}: mem must be hidden"
                    )
                    self.assertEqual(
                        layout["vramBarDisplay"],
                        "none",
                        f"{vp}: header-vram-bar must be hidden",
                    )
                    self.assertGreater(
                        layout["text"]["width"],
                        20,
                        f"{vp}: model name must remain visible",
                    )
                    self.assertGreater(
                        layout["badge"]["width"],
                        30,
                        f"{vp}: status badge must remain visible",
                    )
                    self.assertGreater(
                        layout["warn"]["width"],
                        40,
                        f"{vp}: warning cue must remain visible",
                    )
                    self.assertLessEqual(
                        layout["summaryScrollWidth"],
                        layout["summaryClientWidth"] + 1,
                        f"{vp}: summary must not clip horizontally ({layout})",
                    )
                    for name in ("text", "badge", "warn"):
                        self.assertGreaterEqual(
                            layout[name]["left"],
                            layout["summaryRect"]["left"] - 1,
                            f"{vp}: {name} clipped on left",
                        )
                        self.assertLessEqual(
                            layout[name]["right"],
                            layout["summaryRect"]["right"] + 1,
                            f"{vp}: {name} clipped on right",
                        )
                finally:
                    context.close()
                    browser.close()


if __name__ == "__main__":
    unittest.main()
