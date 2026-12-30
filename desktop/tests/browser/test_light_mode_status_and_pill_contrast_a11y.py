"""Automated WCAG 2.2 SC 1.4.3 light-mode status & offline pill contrast tests.

Verifies:
1. Static token & stylesheet contracts:
   - ``:root[data-theme="light"]`` in ``desktop/ui/styles/tokens.css`` defines
     ``--accent-green: #166534``, ``--accent-red: #b91c1c``,
     ``--status-success: #166534``, ``--status-success-fg: #166534``, and
     ``--status-danger-fg: #b91c1c``.
   - Dark-mode status tokens in ``tokens.css`` remain unchanged.
   - ``.dev-port-conflict-text strong`` in ``developer.css`` and
     ``.mcp-server-pill-badge.error`` / ``.mcp-server-error-banner`` in
     ``providers.css`` consume ``--status-danger-fg``.
   - ``.mcp-server-pill-badge.live`` in ``providers.css`` consumes
     ``--status-success-fg``.
   - ``.provider-hub-card.is-offline-card .phub-model-pill`` in
     ``providers.css`` removes ``opacity`` and pairs ``--bg-muted-pill``,
     ``--text-muted``, and ``1px dashed var(--border-control)``.
2. Live Chromium + axe-core ``color-contrast`` checks in both ``light`` and
   ``dark`` themes across Cowork, Cloud, Developer, and MCP status badges,
   port conflict banners, and offline model pills (including keyboard focus
   ring opacity).
3. Negative control confirming that low-contrast ``opacity: 0.72`` offline
   pills and ``#dc2626`` danger text on tinted backgrounds are caught by both
   alpha-composited contrast math and axe-core ``color-contrast``.
"""

from __future__ import annotations

import json
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
STYLES_DIR = UI_DIR / "styles"
TOKENS_CSS = STYLES_DIR / "tokens.css"
DEVELOPER_CSS = STYLES_DIR / "views" / "developer.css"
PROVIDERS_CSS = STYLES_DIR / "views" / "providers.css"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"

MIN_CONTRAST_AA = 4.5


def _extract_css_block(css_text: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{", css_text, re.DOTALL)
    if not match:
        raise AssertionError(f"Could not locate CSS block for {selector_pattern!r}")
    start = match.end()
    depth = 1
    idx = start
    while idx < len(css_text) and depth > 0:
        ch = css_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        idx += 1
    return css_text[start : idx - 1]


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for browser tests."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: object, status: int = 200) -> None:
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


class TestLightModeStatusAndPillContrastStatic(unittest.TestCase):
    """Static verification of light-mode semantic tokens and consumer selectors."""

    def test_light_and_dark_status_tokens_in_tokens_css(self) -> None:
        css = TOKENS_CSS.read_text(encoding="utf-8")
        dark_block = _extract_css_block(css, r':root,\s*:root\[data-theme="dark"\]')
        light_block = _extract_css_block(css, r':root\[data-theme="light"\]')

        expected_light = {
            "--accent-green": "#166534",
            "--accent-red": "#b91c1c",
            "--status-success": "#166534",
            "--status-success-fg": "#166534",
            "--status-danger-fg": "#b91c1c",
        }
        for token, expected_val in expected_light.items():
            m = re.search(
                rf"{re.escape(token)}\s*:\s*(#[0-9a-fA-F]{{6}})\s*;", light_block
            )
            self.assertIsNotNone(m, f"Light theme missing {token} in tokens.css")
            assert m is not None
            self.assertEqual(m.group(1).lower(), expected_val)

        # Dark-mode status tokens must remain unchanged.
        expected_dark = {
            "--accent-green": "#22c55e",
            "--accent-red": "#ef4444",
            "--status-success": "#22c55e",
            "--status-success-fg": "#4ade80",
            "--status-danger-fg": "#f87171",
        }
        for token, expected_val in expected_dark.items():
            m = re.search(
                rf"{re.escape(token)}\s*:\s*(#[0-9a-fA-F]{{6}})\s*;", dark_block
            )
            self.assertIsNotNone(m, f"Dark theme missing {token} in tokens.css")
            assert m is not None
            self.assertEqual(m.group(1).lower(), expected_val)

    def test_developer_and_providers_consume_semantic_status_tokens(self) -> None:
        dev_css = DEVELOPER_CSS.read_text(encoding="utf-8")
        port_title_block = _extract_css_block(
            dev_css, r"\.dev-port-conflict-text\s+strong"
        )
        self.assertRegex(port_title_block, r"color\s*:\s*var\(--status-danger-fg\)\s*;")

        prov_css = PROVIDERS_CSS.read_text(encoding="utf-8")

        live_badge_block = _extract_css_block(
            prov_css, r"\.mcp-server-pill-badge\.live"
        )
        self.assertRegex(
            live_badge_block, r"background\s*:\s*var\(--status-success-bg\)\s*;"
        )
        self.assertRegex(
            live_badge_block, r"color\s*:\s*var\(--status-success-fg\)\s*;"
        )

        err_badge_block = _extract_css_block(
            prov_css, r"\.mcp-server-pill-badge\.error"
        )
        self.assertRegex(
            err_badge_block, r"background\s*:\s*var\(--status-danger-bg\)\s*;"
        )
        self.assertRegex(err_badge_block, r"color\s*:\s*var\(--status-danger-fg\)\s*;")

        err_banner_block = _extract_css_block(prov_css, r"\.mcp-server-error-banner")
        self.assertRegex(
            err_banner_block, r"background\s*:\s*var\(--status-danger-bg\)\s*;"
        )
        self.assertRegex(err_banner_block, r"color\s*:\s*var\(--status-danger-fg\)\s*;")

    def test_offline_model_pill_replaces_opacity_with_explicit_tokens(self) -> None:
        prov_css = PROVIDERS_CSS.read_text(encoding="utf-8")
        offline_pill_block = _extract_css_block(
            prov_css, r"\.provider-hub-card\.is-offline-card\s+\.phub-model-pill"
        )
        self.assertNotIn("opacity", offline_pill_block)
        self.assertRegex(
            offline_pill_block, r"background\s*:\s*var\(--bg-muted-pill\)\s*;"
        )
        self.assertRegex(offline_pill_block, r"color\s*:\s*var\(--text-muted\)\s*;")
        self.assertRegex(
            offline_pill_block,
            r"border\s*:\s*1px\s+dashed\s+var\(--border-control\)\s*;",
        )


class TestLightModeStatusAndPillContrastBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 1.4.3 contrast & axe-core verification."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
        if not AXE_JS.is_file():
            stop_playwright_chromium(cls.pw, cls.browser)
            raise AssertionError(
                f"Locked axe-core bundle not found at {AXE_JS}; run `npm ci --prefix tools/axe`."
            )

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.context = cls.browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        cls.page = cls.context.new_page()
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html",
            wait_until="load",
            timeout=30000,
        )
        cls.page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.classList.add('hidden');
                        el.style.display = 'none';
                    }
                }
                for (const el of document.querySelectorAll('[inert]')) {
                    if (!el.closest('.collapsed') && !el.classList.contains('collapsed')) {
                        el.removeAttribute('inert');
                    }
                }
                window.__HUGUR_API_BASE__ = window.location.origin;
            }"""
        )
        cls.page.add_script_tag(path=str(AXE_JS))
        cls.page.wait_for_function(
            "() => typeof window.axe === 'object'", timeout=10000
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.context.close()
        finally:
            stop_playwright_chromium(cls.pw, cls.browser)
            cls.server.shutdown()
            cls.server.server_close()

    def tearDown(self) -> None:
        self.page.evaluate(
            """() => {
                for (const id of ['test-status-contrast-fixture', 'test-status-contrast-neg']) {
                    const el = document.getElementById(id);
                    if (el) el.remove();
                }
            }"""
        )

    def _set_theme(self, theme: str) -> None:
        self.page.evaluate(
            """(t) => {
                document.documentElement.setAttribute('data-theme', t);
                void document.documentElement.offsetHeight;
                for (const anim of document.getAnimations()) {
                    try {
                        anim.finish();
                    } catch (_) {
                        // Ignore non-finishable infinite animations.
                    }
                }
            }""",
            theme,
        )

    def _mount_fixture(self, surface_bg: str | None = None) -> None:
        self.page.evaluate(
            """(bg) => {
                const existing = document.getElementById('test-status-contrast-fixture');
                if (existing) existing.remove();
                const host = document.createElement('div');
                host.id = 'test-status-contrast-fixture';
                host.style.position = 'fixed';
                host.style.top = '16px';
                host.style.left = '16px';
                host.style.zIndex = '20000';
                host.style.padding = '16px';
                host.style.display = 'flex';
                host.style.flexDirection = 'column';
                host.style.gap = '12px';
                host.style.width = '680px';
                host.style.backgroundColor = bg || 'var(--bg-card)';
                host.innerHTML = `
                    <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
                        <span class="cowork-task-status-badge status-running">RUNNING</span>
                        <span class="cowork-task-status-badge status-completed">COMPLETED</span>
                        <span class="dev-inspector-status-badge ok">200 OK</span>
                        <span class="mcp-server-pill-badge live">LIVE</span>
                        <span class="mcp-secret-tier-pill official">OFFICIAL</span>
                        <span class="mcp-server-pill-badge error">ERROR</span>
                    </div>
                    <div class="dev-port-conflict-banner">
                        <div class="dev-port-conflict-text">
                            <strong id="test-dev-port-conflict-title">Port 11434 already in use</strong>
                            <span>Choose another local server port or stop the conflicting process.</span>
                        </div>
                    </div>
                    <div class="mcp-server-error-banner">
                        MCP server connection failed: ECONNREFUSED on stdio bridge.
                    </div>
                    <div class="provider-hub-card is-offline-card" style="background: var(--bg-card); padding: 12px;">
                        <div class="phub-models-list">
                            <button type="button" class="phub-model-pill" id="test-offline-pill-1">gpt-4o-mini</button>
                            <button type="button" class="phub-model-pill" id="test-offline-pill-2">claude-3-5-sonnet</button>
                        </div>
                    </div>
                `;
                document.body.appendChild(host);
            }""",
            surface_bg,
        )

    def _measure_composited_contrast(self, selector: str) -> list[dict]:
        """Compute alpha-composited WCAG 2.2 contrast ratios for matched elements."""
        return self.page.evaluate(
            """(sel) => {
                const parseRgba = (str) => {
                    const m = (str || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
                    if (!m) return { r: 0, g: 0, b: 0, a: 0 };
                    return {
                        r: Number(m[1]),
                        g: Number(m[2]),
                        b: Number(m[3]),
                        a: m[4] === undefined ? 1 : Number(m[4]),
                    };
                };
                const blend = (top, bottom) => {
                    const a = top.a;
                    return {
                        r: Math.round(a * top.r + (1 - a) * bottom.r),
                        g: Math.round(a * top.g + (1 - a) * bottom.g),
                        b: Math.round(a * top.b + (1 - a) * bottom.b),
                        a: 1,
                    };
                };
                const effectiveBg = (el) => {
                    const layers = [];
                    let cur = el;
                    while (cur) {
                        const c = parseRgba(window.getComputedStyle(cur).backgroundColor);
                        if (c.a > 0) layers.push(c);
                        cur = cur.parentElement;
                    }
                    let acc = { r: 255, g: 255, b: 255, a: 1 };
                    for (let i = layers.length - 1; i >= 0; i--) {
                        acc = blend(layers[i], acc);
                    }
                    return acc;
                };
                const effectiveOpacity = (el) => {
                    let op = 1;
                    let cur = el;
                    while (cur) {
                        op *= Number(window.getComputedStyle(cur).opacity || '1');
                        cur = cur.parentElement;
                    }
                    return op;
                };
                const lum = (c) => {
                    const ch = (v) => {
                        const s = v / 255;
                        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                    };
                    return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
                };
                const ratio = (fg, bg) => {
                    const l1 = lum(fg);
                    const l2 = lum(bg);
                    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                };

                const out = [];
                for (const el of document.querySelectorAll(sel)) {
                    const st = window.getComputedStyle(el);
                    const bg = effectiveBg(el);
                    const rawFg = parseRgba(st.color);
                    const op = effectiveOpacity(el);
                    const fg = blend({ ...rawFg, a: rawFg.a * op }, bg);
                    out.push({
                        text: (el.textContent || '').trim().slice(0, 60),
                        opacity: st.opacity,
                        borderTopStyle: st.borderTopStyle,
                        ratio: Number(ratio(fg, bg).toFixed(2)),
                    });
                }
                return out;
            }""",
            selector,
        )

    def _run_axe_color_contrast(self, selector: str) -> list[dict]:
        return self.page.evaluate(
            """async (sel) => {
                const target = document.querySelector(sel);
                if (!target) throw new Error('Missing selector: ' + sel);
                const results = await window.axe.run(target, {
                    runOnly: { type: 'rule', values: ['color-contrast'] },
                });
                return (results.violations || []).map((v) => ({
                    id: v.id,
                    impact: v.impact,
                    nodes: (v.nodes || []).map((n) => ({
                        target: n.target,
                        failureSummary: n.failureSummary || '',
                    })),
                }));
            }""",
            selector,
        )

    def test_light_mode_badges_meet_contrast_thresholds_on_all_surfaces(self) -> None:
        self._set_theme("light")
        surface_expectations = (
            ("#ffffff", 6.40, 5.54),
            ("#fafafa", 6.12, 5.33),
            ("#f5f5f5", 5.90, 5.09),
        )
        success_selectors = (
            "#test-status-contrast-fixture .cowork-task-status-badge.status-running",
            "#test-status-contrast-fixture .cowork-task-status-badge.status-completed",
            "#test-status-contrast-fixture .dev-inspector-status-badge.ok",
            "#test-status-contrast-fixture .mcp-server-pill-badge.live",
            "#test-status-contrast-fixture .mcp-secret-tier-pill.official",
        )
        danger_selectors = (
            "#test-dev-port-conflict-title",
            "#test-status-contrast-fixture .mcp-server-pill-badge.error",
            "#test-status-contrast-fixture .mcp-server-error-banner",
        )

        for surface_bg, min_success, min_danger in surface_expectations:
            with self.subTest(surface=surface_bg):
                self._mount_fixture(surface_bg)
                for sel in success_selectors:
                    results = self._measure_composited_contrast(sel)
                    self.assertEqual(len(results), 1, f"Expected 1 node for {sel}")
                    self.assertGreaterEqual(
                        results[0]["ratio"],
                        min_success,
                        f"[{surface_bg}] {sel} contrast {results[0]['ratio']} < {min_success}",
                    )
                for sel in danger_selectors:
                    results = self._measure_composited_contrast(sel)
                    self.assertEqual(len(results), 1, f"Expected 1 node for {sel}")
                    self.assertGreaterEqual(
                        results[0]["ratio"],
                        min_danger,
                        f"[{surface_bg}] {sel} contrast {results[0]['ratio']} < {min_danger}",
                    )
                violations = self._run_axe_color_contrast(
                    "#test-status-contrast-fixture"
                )
                self.assertEqual(
                    violations,
                    [],
                    f"[light on {surface_bg}] axe-core color-contrast violations: {violations}",
                )

    def test_offline_model_pill_contrast_and_focus_ring_in_light_and_dark(self) -> None:
        theme_expectations = (
            ("light", 6.86),
            ("dark", 7.43),
        )
        for theme, min_ratio in theme_expectations:
            with self.subTest(theme=theme):
                self._set_theme(theme)
                self._mount_fixture()
                pills = self._measure_composited_contrast(
                    "#test-status-contrast-fixture .provider-hub-card.is-offline-card .phub-model-pill"
                )
                self.assertEqual(len(pills), 2)
                for pill in pills:
                    self.assertEqual(pill["opacity"], "1")
                    self.assertEqual(pill["borderTopStyle"], "dashed")
                    self.assertGreaterEqual(
                        pill["ratio"],
                        min_ratio,
                        f"[{theme}] offline pill contrast {pill['ratio']} < {min_ratio}",
                    )

                # Verify keyboard focus ring renders at full opacity.
                self.page.locator("#test-offline-pill-1").focus()
                self.page.keyboard.press("Tab")
                focus_state = self.page.evaluate(
                    """() => {
                        const el = document.getElementById('test-offline-pill-2');
                        const st = window.getComputedStyle(el);
                        return {
                            isActive: document.activeElement === el,
                            opacity: st.opacity,
                            outlineStyle: st.outlineStyle,
                            outlineWidth: st.outlineWidth,
                        };
                    }"""
                )
                self.assertTrue(focus_state["isActive"])
                self.assertEqual(focus_state["opacity"], "1")
                self.assertNotEqual(focus_state["outlineStyle"], "none")
                self.assertEqual(focus_state["outlineWidth"], "2px")

                violations = self._run_axe_color_contrast(
                    "#test-status-contrast-fixture"
                )
                self.assertEqual(
                    violations,
                    [],
                    f"[{theme}] axe-core color-contrast violations: {violations}",
                )

    def test_negative_control_detects_legacy_opacity_and_low_contrast_danger(
        self,
    ) -> None:
        self._set_theme("light")
        self.page.evaluate(
            """() => {
                const neg = document.createElement('div');
                neg.id = 'test-status-contrast-neg';
                neg.style.position = 'fixed';
                neg.style.top = '16px';
                neg.style.left = '16px';
                neg.style.zIndex = '21000';
                neg.style.backgroundColor = '#fafafa';
                neg.style.padding = '12px';
                neg.innerHTML = `
                    <button type="button" id="neg-offline-pill" style="opacity: 0.72; color: #525252; background: #ffffff; border: 1px solid #e5e5e5;">legacy-offline-pill</button>
                    <span id="neg-danger-badge" style="color: #dc2626; background: rgba(220, 38, 38, 0.1); padding: 2px 6px;">LEGACY ERROR</span>
                `;
                document.body.appendChild(neg);
            }"""
        )
        pill = self._measure_composited_contrast("#neg-offline-pill")[0]
        danger = self._measure_composited_contrast("#neg-danger-badge")[0]
        self.assertLess(pill["ratio"], MIN_CONTRAST_AA)
        self.assertLess(danger["ratio"], MIN_CONTRAST_AA)

        violations = self._run_axe_color_contrast("#test-status-contrast-neg")
        self.assertGreaterEqual(
            len(violations),
            1,
            "Negative control must trigger axe-core color-contrast violation",
        )


if __name__ == "__main__":
    unittest.main()
