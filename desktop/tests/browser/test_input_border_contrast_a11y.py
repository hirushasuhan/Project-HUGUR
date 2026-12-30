"""Automated WCAG 2.2 SC 1.4.11 Chromium border-contrast & focus regression tests.

Verifies in live Chromium across both ``dark`` and ``light`` themes that:
1. All seven standardized form controls across the five major views
   (``#chat-history-search``, ``#mcp-tool-filter-input``, ``#hub-search-input``,
   ``#hub-capability-filter``, ``#dev-port-input``, ``#dev-api-key-input``,
   and ``#settings-search-input``) inherit ``1px solid var(--border-control)``
   from ``desktop/ui/styles/components.css`` and compute at least the required
   WCAG 2.2 SC 1.4.11 contrast ratio (>= 3.82:1 / >= 3.72:1 dark, >= 4.35:1 light)
   against their surrounding view surface.
2. Focusing each control transitions its border color to ``--border-glow`` and
   displays the two-color ``:focus-visible`` indicator without clipping.
3. Negative control: overriding a control border with ``var(--border-subtle)``
   drops contrast below 3:1 and is caught by the runtime contrast check.
"""

from __future__ import annotations

import json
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

THEMES: tuple[str, ...] = ("dark", "light")

# (tab_name, selector, min_dark_contrast, min_light_contrast)
TARGET_CONTROLS: tuple[tuple[str, str, float, float], ...] = (
    ("chat", "#chat-history-search", 3.82, 4.35),
    ("skills", "#mcp-tool-filter-input", 3.72, 4.35),
    ("models", "#hub-search-input", 3.72, 4.35),
    ("models", "#hub-capability-filter", 3.72, 4.35),
    ("developer", "#dev-port-input", 3.72, 4.35),
    ("developer", "#dev-api-key-input", 3.72, 4.35),
    ("settings", "#settings-search-input", 3.72, 4.35),
)


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for browser tests."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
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
            return self._send_json({"success": True, "data": {}})
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


class TestInputBorderContrastBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 1.4.11 dual-theme border contrast & focus gate."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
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

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.context.close()
        finally:
            stop_playwright_chromium(cls.pw, cls.browser)
            cls.server.shutdown()
            cls.server.server_close()

    def _set_theme(self, theme: str) -> None:
        self.page.evaluate(
            """(t) => {
                document.documentElement.setAttribute('data-theme', t);
                void document.documentElement.offsetHeight;
                for (const anim of document.getAnimations()) {
                    try { anim.finish(); } catch (_) {}
                }
            }""",
            theme,
        )

    def _activate_view(self, tab_name: str) -> None:
        self.page.evaluate(
            """(tab) => {
                const btn = document.querySelector(`.nav-item[data-tab="${tab}"]`);
                if (btn) btn.click();
                if (tab === 'chat') {
                    const drawer = document.getElementById('chat-history-drawer');
                    if (drawer) {
                        drawer.classList.remove('collapsed', 'hidden');
                        drawer.removeAttribute('aria-hidden');
                        drawer.removeAttribute('inert');
                    }
                }
                void document.documentElement.offsetHeight;
            }""",
            tab_name,
        )

    def _measure_border_contrast(self, selector: str) -> dict:
        return self.page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                if (!el) throw new Error('Control not found: ' + sel);
                el.blur();
                void el.offsetHeight;
                for (const anim of document.getAnimations()) {
                    try { anim.finish(); } catch (_) {}
                }

                const parseRgb = (str) => {
                    const m = (str || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
                    if (!m) return null;
                    return {
                        r: Number(m[1]),
                        g: Number(m[2]),
                        b: Number(m[3]),
                        a: m[4] === undefined ? 1 : Number(m[4]),
                    };
                };
                const effectiveSurroundingBg = (node) => {
                    let cur = node.parentElement;
                    while (cur) {
                        const c = parseRgb(window.getComputedStyle(cur).backgroundColor);
                        if (c && c.a > 0) return c;
                        cur = cur.parentElement;
                    }
                    return { r: 255, g: 255, b: 255, a: 1 };
                };
                const lum = (c) => {
                    const ch = (v) => {
                        const s = v / 255;
                        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                    };
                    return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
                };
                const ratio = (c1, c2) => {
                    const l1 = lum(c1);
                    const l2 = lum(c2);
                    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                };

                const st = window.getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                const borderRgb = parseRgb(st.borderTopColor);
                const surroundingBg = effectiveSurroundingBg(el);
                const rootSt = window.getComputedStyle(document.documentElement);

                // Resolve expected --border-control via a probe
                const probe = document.createElement('div');
                probe.style.borderColor = 'var(--border-control)';
                probe.style.color = 'var(--border-glow)';
                document.body.appendChild(probe);
                const probeSt = window.getComputedStyle(probe);
                const expectedControlColor = probeSt.borderTopColor;
                const expectedGlowColor = probeSt.color;
                probe.remove();

                return {
                    visible: rect.width > 0 && rect.height > 0 && st.display !== 'none' && st.visibility !== 'hidden',
                    borderWidth: st.borderTopWidth,
                    borderStyle: st.borderTopStyle,
                    borderColor: st.borderTopColor,
                    expectedControlColor,
                    expectedGlowColor,
                    surroundingBg: `rgb(${surroundingBg.r}, ${surroundingBg.g}, ${surroundingBg.b})`,
                    contrast: borderRgb ? ratio(borderRgb, surroundingBg) : 0,
                    theme: document.documentElement.getAttribute('data-theme') || 'dark',
                    rootBg: rootSt.backgroundColor,
                };
            }""",
            selector,
        )

    def _measure_focus_state(self, selector: str) -> dict:
        # Establish keyboard focus modality so :focus-visible matches on focus
        self.page.keyboard.press("Tab")
        return self.page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                if (!el) throw new Error('Control not found: ' + sel);
                el.focus({ focusVisible: true });
                void el.offsetHeight;
                for (const anim of document.getAnimations()) {
                    try { anim.finish(); } catch (_) {}
                }
                const st = window.getComputedStyle(el);
                const probe = document.createElement('div');
                probe.style.borderColor = 'var(--border-glow)';
                probe.style.outlineColor = 'var(--focus-ring-color)';
                document.body.appendChild(probe);
                const probeSt = window.getComputedStyle(probe);
                const expectedGlowColor = probeSt.borderTopColor;
                const expectedRingColor = probeSt.outlineColor;
                probe.remove();

                const rect = el.getBoundingClientRect();
                const outlineWidthPx = parseFloat(st.outlineWidth) || 0;
                const outlineOffsetPx = parseFloat(st.outlineOffset) || 0;
                const ringExtent = outlineWidthPx + Math.max(0, outlineOffsetPx);

                // Check whether any immediate clipping ancestor cuts through the element itself
                let clippedByAncestor = false;
                let cur = el.parentElement;
                while (cur && cur !== document.documentElement) {
                    const cst = window.getComputedStyle(cur);
                    if (cst.overflowX === 'hidden' || cst.overflowY === 'hidden' || cst.overflow === 'clip') {
                        const crect = cur.getBoundingClientRect();
                        if (
                            rect.left < crect.left - 1 ||
                            rect.right > crect.right + 1 ||
                            rect.top < crect.top - 1 ||
                            rect.bottom > crect.bottom + 1
                        ) {
                            clippedByAncestor = true;
                            break;
                        }
                    }
                    cur = cur.parentElement;
                }

                return {
                    isFocused: document.activeElement === el,
                    matchesFocusVisible: el.matches(':focus-visible'),
                    borderColor: st.borderTopColor,
                    expectedGlowColor,
                    outlineStyle: st.outlineStyle,
                    outlineWidthPx,
                    outlineOffsetPx,
                    outlineColor: st.outlineColor,
                    expectedRingColor,
                    boxShadow: st.boxShadow,
                    ringExtent,
                    clippedByAncestor,
                };
            }""",
            selector,
        )

    def test_all_standardized_controls_meet_wcag_border_contrast_in_both_themes(
        self,
    ) -> None:
        for theme in THEMES:
            self._set_theme(theme)
            for tab_name, selector, min_dark, min_light in TARGET_CONTROLS:
                expected_min = min_dark if theme == "dark" else min_light
                with self.subTest(theme=theme, tab=tab_name, selector=selector):
                    self._activate_view(tab_name)
                    metrics = self._measure_border_contrast(selector)
                    self.assertTrue(
                        metrics["visible"],
                        f"{selector} in {tab_name} ({theme}) must be visible",
                    )
                    self.assertEqual(metrics["borderWidth"], "1px")
                    self.assertEqual(metrics["borderStyle"], "solid")
                    self.assertEqual(
                        metrics["borderColor"],
                        metrics["expectedControlColor"],
                        f"{selector} ({theme}) must inherit --border-control",
                    )
                    self.assertGreaterEqual(
                        metrics["contrast"],
                        3.0,
                        f"{selector} ({theme}) border {metrics['borderColor']} on "
                        f"{metrics['surroundingBg']} failed WCAG 1.4.11 3:1 floor "
                        f"({metrics['contrast']:.2f}:1)",
                    )
                    self.assertGreaterEqual(
                        round(metrics["contrast"], 2),
                        expected_min,
                        f"{selector} ({theme}) border {metrics['borderColor']} on "
                        f"{metrics['surroundingBg']} computed {metrics['contrast']:.2f}:1 "
                        f"< {expected_min:.2f}:1",
                    )

    def test_all_standardized_controls_transition_to_border_glow_and_focus_visible(
        self,
    ) -> None:
        for theme in THEMES:
            self._set_theme(theme)
            for tab_name, selector, _min_dark, _min_light in TARGET_CONTROLS:
                with self.subTest(theme=theme, tab=tab_name, selector=selector):
                    self._activate_view(tab_name)
                    focus_state = self._measure_focus_state(selector)
                    self.assertTrue(focus_state["isFocused"])
                    self.assertTrue(focus_state["matchesFocusVisible"])
                    self.assertEqual(
                        focus_state["borderColor"],
                        focus_state["expectedGlowColor"],
                        f"{selector} ({theme}) must transition border-color to --border-glow on :focus",
                    )
                    self.assertEqual(focus_state["outlineStyle"], "solid")
                    self.assertGreaterEqual(focus_state["outlineWidthPx"], 2.0)
                    self.assertEqual(
                        focus_state["outlineColor"],
                        focus_state["expectedRingColor"],
                    )
                    self.assertNotEqual(
                        focus_state["boxShadow"],
                        "none",
                        f"{selector} ({theme}) must preserve two-color focus-visible box-shadow",
                    )
                    self.assertFalse(
                        focus_state["clippedByAncestor"],
                        f"{selector} ({theme}) must not be clipped by an ancestor container",
                    )

    def test_negative_control_low_contrast_border_is_detected(self) -> None:
        self._set_theme("dark")
        self._activate_view("chat")
        try:
            self.page.evaluate(
                """() => {
                    const el = document.getElementById('chat-history-search');
                    if (el) el.style.borderColor = 'var(--border-subtle)';
                }"""
            )
            metrics = self._measure_border_contrast("#chat-history-search")
            self.assertLess(
                metrics["contrast"],
                3.0,
                "Negative control: --border-subtle override must measure below 3:1",
            )
        finally:
            self.page.evaluate(
                """() => {
                    const el = document.getElementById('chat-history-search');
                    if (el) el.style.removeProperty('border-color');
                }"""
            )


if __name__ == "__main__":
    unittest.main()
