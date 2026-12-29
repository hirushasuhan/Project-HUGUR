"""Automated WCAG 2.2 SC 1.4.3 inline-code & dual-theme contrast regression tests.

Verifies:
1. Static token & stylesheet contracts:
   - ``--bg-inline-code``, ``--text-inline-code``, and ``--border-inline-code``
     are defined inside ``@layer tokens`` in ``desktop/ui/styles/tokens.css`` for
     both ``:root[data-theme="dark"]`` and ``:root[data-theme="light"]``.
   - Light theme maps ``--text-inline-code: #000000`` on ``--bg-inline-code: #f3f3f3``
     (>= 4.5:1, expected ~18.9:1) and dark theme maps ``--text-inline-code: #ffffff``
     on ``--bg-inline-code: #141414`` (>= 4.5:1, expected ~18.5:1).
   - ``desktop/ui/styles/views.css`` consumes the semantic inline-code tokens on
     the base inline-code selector, removes the conflicting light-theme override,
     and does not pair ``--bg-active`` with ``--text-inverse`` on
     ``[data-theme="light"] .message.user``.
   - ``tools/axe`` pins ``axe-core`` to an exact locked version.
2. Live Chromium + axe-core ``color-contrast`` (``wcag143``) checks in both
   ``dark`` and ``light`` themes across:
   - Artifact Preview empty hint (``#artifact-preview-empty``).
   - Model Hub Pull Remote Tag card (``#panel-custom-pull``) and Watch Folder
     drawer panel (``#panel-import-watch-folder``).
   - MCP Secret Modal (``#mcp-secret-modal``).
   - Rendered Chat assistant & user messages (including inline ``<code>`` and
     fenced ``<pre><code>`` preservation).
3. Negative control: injecting a ``#ffffff`` on ``#f3f3f3`` inline ``<code>``
   span is caught by both the computed contrast check and axe-core
   ``color-contrast``.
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

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
STYLES_DIR = UI_DIR / "styles"
TOKENS_CSS = STYLES_DIR / "tokens.css"
VIEWS_CSS = STYLES_DIR / "views.css"
LAYOUT_CSS = STYLES_DIR / "layout.css"
AXE_DIR = REPO_ROOT / "tools" / "axe"
AXE_JS = AXE_DIR / "node_modules" / "axe-core" / "axe.min.js"

THEMES: tuple[str, ...] = ("dark", "light")
MIN_CONTRAST_AA = 4.5


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _channel(c: int) -> float:
        srgb = c / 255.0
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    r, g, b = (_channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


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


class TestDesktopInlineCodeContrastStatic(unittest.TestCase):
    """Static verification of semantic inline-code tokens and light-theme pairings."""

    def test_inline_code_tokens_defined_for_dark_and_light_themes(self) -> None:
        css = TOKENS_CSS.read_text(encoding="utf-8")
        self.assertIn("@layer tokens", css)

        dark_block = _extract_css_block(css, r':root,\s*:root\[data-theme="dark"\]')
        light_block = _extract_css_block(css, r':root\[data-theme="light"\]')

        expected_dark = {
            "--bg-inline-code": "#141414",
            "--text-inline-code": "#ffffff",
            "--border-inline-code": "#222222",
        }
        expected_light = {
            "--bg-inline-code": "#f3f3f3",
            "--text-inline-code": "#000000",
            "--border-inline-code": "#e5e5e5",
        }

        for token, expected_val in expected_dark.items():
            m = re.search(
                rf"{re.escape(token)}\s*:\s*(#[0-9a-fA-F]{{6}})\s*;", dark_block
            )
            self.assertIsNotNone(m, f"Dark theme missing {token} in tokens.css")
            assert m is not None
            self.assertEqual(m.group(1).lower(), expected_val)

        for token, expected_val in expected_light.items():
            m = re.search(
                rf"{re.escape(token)}\s*:\s*(#[0-9a-fA-F]{{6}})\s*;", light_block
            )
            self.assertIsNotNone(m, f"Light theme missing {token} in tokens.css")
            assert m is not None
            self.assertEqual(m.group(1).lower(), expected_val)

        dark_ratio = _contrast_ratio(
            _hex_to_rgb(expected_dark["--text-inline-code"]),
            _hex_to_rgb(expected_dark["--bg-inline-code"]),
        )
        light_ratio = _contrast_ratio(
            _hex_to_rgb(expected_light["--text-inline-code"]),
            _hex_to_rgb(expected_light["--bg-inline-code"]),
        )
        self.assertGreaterEqual(dark_ratio, MIN_CONTRAST_AA)
        self.assertGreaterEqual(light_ratio, MIN_CONTRAST_AA)

    def test_views_css_uses_semantic_inline_code_tokens_without_inverse_override(
        self,
    ) -> None:
        css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((STYLES_DIR / "views").glob("*.css"))
        )
        base_block = _extract_css_block(
            css,
            r"p code,\s*li code,\s*\.msg-body code:not\(pre code\),\s*\.assistant-text code:not\(pre code\)",
        )
        self.assertRegex(base_block, r"background\s*:\s*var\(--bg-inline-code\)\s*;")
        self.assertRegex(base_block, r"color\s*:\s*var\(--text-inline-code\)\s*;")
        self.assertRegex(
            base_block, r"border\s*:\s*1px\s+solid\s+var\(--border-inline-code\)\s*;"
        )

        # Ensure conflicting light-theme inline-code override is removed.
        self.assertNotRegex(
            css,
            r'\[data-theme="light"\]\s+p\s+code',
            "Conflicting [data-theme='light'] p code override must be removed",
        )

    def test_light_theme_user_message_and_active_nav_do_not_use_text_inverse_on_bg_active(
        self,
    ) -> None:
        views_css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((STYLES_DIR / "views").glob("*.css"))
        )
        user_block = _extract_css_block(
            views_css, r'\[data-theme="light"\]\s+\.message\.user'
        )
        self.assertNotIn(
            "var(--text-inverse)",
            user_block,
            "[data-theme='light'] .message.user must not pair --bg-active with --text-inverse",
        )
        self.assertRegex(user_block, r"color\s*:\s*var\(--text-main\)\s*;")

        layout_css = LAYOUT_CSS.read_text(encoding="utf-8")
        nav_block = _extract_css_block(
            layout_css, r'\[data-theme="light"\]\s+\.nav-item\.active'
        )
        self.assertNotIn(
            "var(--text-inverse)",
            nav_block,
            "[data-theme='light'] .nav-item.active must not pair --bg-active with --text-inverse",
        )

    def test_axe_core_toolchain_is_exact_pinned(self) -> None:
        pkg_path = AXE_DIR / "package.json"
        lock_path = AXE_DIR / "package-lock.json"
        self.assertTrue(pkg_path.is_file(), "Missing tools/axe/package.json")
        self.assertTrue(lock_path.is_file(), "Missing tools/axe/package-lock.json")
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        version = pkg.get("devDependencies", {}).get("axe-core", "")
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")


class TestDesktopInlineCodeContrastBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 1.4.3 dual-theme contrast and axe-core gate."""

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

    def _switch_tab(self, tab_name: str) -> None:
        self.page.evaluate(
            """(tab) => {
                const btn = document.querySelector(`.nav-item[data-tab="${tab}"]`);
                if (btn) btn.click();
            }""",
            tab_name,
        )

    def _reset_overlays(self) -> None:
        self.page.evaluate(
            """() => {
                const preview = document.getElementById('artifact-preview-drawer');
                if (preview) {
                    preview.classList.add('collapsed');
                    preview.setAttribute('aria-hidden', 'true');
                    preview.setAttribute('inert', '');
                }
                const hubDrawer = document.getElementById('hub-import-drawer');
                if (hubDrawer) hubDrawer.classList.add('hidden');
                const hubBackdrop = document.getElementById('hub-import-drawer-backdrop');
                if (hubBackdrop) hubBackdrop.classList.add('hidden');
                const mcpModal = document.getElementById('mcp-secret-modal');
                if (mcpModal) mcpModal.classList.add('hidden');
                for (const id of ['test-contrast-chat-fixture', 'test-contrast-neg-control']) {
                    const el = document.getElementById(id);
                    if (el) el.remove();
                }
            }"""
        )

    def _run_axe_color_contrast(self, selector: str) -> list[dict]:
        return self.page.evaluate(
            """async (sel) => {
                const target = document.querySelector(sel);
                if (!target) {
                    throw new Error('Target element not found for axe color-contrast: ' + sel);
                }
                const results = await window.axe.run(target, {
                    runOnly: { type: 'rule', values: ['color-contrast'] },
                });
                return (results.violations || []).map((v) => ({
                    id: v.id,
                    impact: v.impact,
                    nodes: (v.nodes || []).map((n) => ({
                        target: n.target,
                        html: (n.html || '').slice(0, 180),
                        failureSummary: n.failureSummary || '',
                    })),
                }));
            }""",
            selector,
        )

    def _measure_elements_contrast(self, selector: str) -> list[dict]:
        """Compute WCAG 2.2 contrast ratios for all matched visible elements."""
        return self.page.evaluate(
            """(sel) => {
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
                const effectiveBg = (el) => {
                    let cur = el;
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
                const ratio = (fg, bg) => {
                    const l1 = lum(fg);
                    const l2 = lum(bg);
                    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                };

                const out = [];
                for (const el of document.querySelectorAll(sel)) {
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 || rect.height === 0) continue;
                    const fg = parseRgb(st.color);
                    const bg = effectiveBg(el);
                    out.push({
                        text: (el.textContent || '').trim().slice(0, 60),
                        color: st.color,
                        backgroundColor: st.backgroundColor,
                        ratio: Number(ratio(fg, bg).toFixed(2)),
                    });
                }
                return out;
            }""",
            selector,
        )

    def _assert_inline_code_surface(
        self,
        *,
        theme: str,
        container_selector: str,
        code_selector: str,
        min_expected_nodes: int = 1,
    ) -> None:
        violations = self._run_axe_color_contrast(container_selector)
        self.assertEqual(
            violations,
            [],
            f"[{theme}] axe-core color-contrast failed on {container_selector}: {violations}",
        )

        measured = self._measure_elements_contrast(code_selector)
        self.assertGreaterEqual(
            len(measured),
            min_expected_nodes,
            f"[{theme}] Expected >= {min_expected_nodes} visible inline <code> nodes for {code_selector}",
        )
        expected_fg = "rgb(255, 255, 255)" if theme == "dark" else "rgb(0, 0, 0)"
        expected_bg = "rgb(20, 20, 20)" if theme == "dark" else "rgb(243, 243, 243)"
        for item in measured:
            self.assertEqual(
                item["color"],
                expected_fg,
                f"[{theme}] Unexpected inline <code> color on {code_selector}: {item}",
            )
            self.assertEqual(
                item["backgroundColor"],
                expected_bg,
                f"[{theme}] Unexpected inline <code> background on {code_selector}: {item}",
            )
            self.assertGreaterEqual(
                item["ratio"],
                MIN_CONTRAST_AA,
                f"[{theme}] Inline <code> contrast below {MIN_CONTRAST_AA}:1 on {code_selector}: {item}",
            )

    def test_artifact_preview_inline_code_contrast_both_themes(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_overlays()
                self._set_theme(theme)
                self._switch_tab("chat")
                self.page.evaluate(
                    """() => {
                        const drawer = document.getElementById('artifact-preview-drawer');
                        drawer.classList.remove('collapsed');
                        drawer.removeAttribute('aria-hidden');
                        drawer.removeAttribute('inert');
                        const empty = document.getElementById('artifact-preview-empty');
                        empty.classList.remove('hidden');
                    }"""
                )
                self._assert_inline_code_surface(
                    theme=theme,
                    container_selector="#artifact-preview-empty",
                    code_selector="#artifact-preview-empty code",
                    min_expected_nodes=2,
                )

    def test_model_hub_inline_code_contrast_both_themes(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_overlays()
                self._set_theme(theme)
                self._switch_tab("models")

                # Activate Download Queue sub-tab containing Pull Remote Tag card (index.html:L2004)
                self.page.evaluate(
                    """() => {
                        const queueTab = document.getElementById('hub-tab-queue');
                        if (queueTab) queueTab.click();
                        const queuePanel = document.getElementById('hub-panel-queue');
                        if (queuePanel) queuePanel.classList.add('active');
                    }"""
                )
                self._assert_inline_code_surface(
                    theme=theme,
                    container_selector="#panel-custom-pull",
                    code_selector="#panel-custom-pull p code",
                    min_expected_nodes=4,
                )

                # Import Local Model drawer -> Watch Folder panel (index.html:L2106)
                self.page.evaluate(
                    """() => {
                        document.getElementById('hub-import-drawer-backdrop').classList.remove('hidden');
                        document.getElementById('hub-import-drawer').classList.remove('hidden');
                        document.getElementById('panel-import-single-gguf').classList.add('hidden');
                        document.getElementById('panel-import-watch-folder').classList.remove('hidden');
                    }"""
                )
                self._assert_inline_code_surface(
                    theme=theme,
                    container_selector="#panel-import-watch-folder .hub-import-info-box",
                    code_selector="#panel-import-watch-folder .hub-import-info-box p code",
                    min_expected_nodes=1,
                )

    def test_mcp_secret_modal_inline_code_contrast_both_themes(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_overlays()
                self._set_theme(theme)
                self.page.evaluate(
                    """() => {
                        const modal = document.getElementById('mcp-secret-modal');
                        modal.classList.remove('hidden');
                    }"""
                )
                self._assert_inline_code_surface(
                    theme=theme,
                    container_selector="#mcp-secret-placeholder-preview",
                    code_selector="#mcp-secret-placeholder-code",
                    min_expected_nodes=1,
                )

    def test_rendered_chat_messages_inline_code_and_user_bubble_both_themes(
        self,
    ) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_overlays()
                self._set_theme(theme)
                self._switch_tab("chat")
                self.page.evaluate(
                    """() => {
                        const scroll = document.getElementById('messages-scroll') || document.querySelector('.messages-scroll');
                        const wrap = document.createElement('div');
                        wrap.id = 'test-contrast-chat-fixture';
                        wrap.style.display = 'flex';
                        wrap.style.flexDirection = 'column';
                        wrap.style.gap = '12px';
                        wrap.innerHTML = `
                            <div class="message user" id="test-contrast-user-msg">
                                <div class="msg-body">
                                    <p>Inspect <code>desktop/ui/styles/tokens.css</code> and switch themes.</p>
                                </div>
                            </div>
                            <div class="message assistant" id="test-contrast-assistant-msg">
                                <div class="msg-body">
                                    <p>Use <code>--bg-inline-code</code> with <code>--text-inline-code</code>.</p>
                                    <ul>
                                        <li>Verify <code>html</code> and <code>svg</code> preview chips.</li>
                                    </ul>
                                    <div class="code-block-wrapper">
                                        <pre><code class="hljs" id="test-contrast-fenced-code">const ok = true;</code></pre>
                                    </div>
                                </div>
                            </div>
                        `;
                        scroll.appendChild(wrap);
                    }"""
                )

                self._assert_inline_code_surface(
                    theme=theme,
                    container_selector="#test-contrast-chat-fixture",
                    code_selector="#test-contrast-chat-fixture .msg-body code:not(pre code)",
                    min_expected_nodes=5,
                )

                # Verify user message bubble text contrast in both themes
                user_text = self._measure_elements_contrast(
                    "#test-contrast-user-msg .msg-body p"
                )
                self.assertEqual(len(user_text), 1)
                self.assertGreaterEqual(
                    user_text[0]["ratio"],
                    MIN_CONTRAST_AA,
                    f"[{theme}] .message.user text contrast failed: {user_text[0]}",
                )

                # Verify fenced code block stays on --bg-code, not --bg-inline-code
                fenced_bg = self.page.evaluate(
                    """() => {
                        const wrapper = document.querySelector('#test-contrast-chat-fixture .code-block-wrapper');
                        return window.getComputedStyle(wrapper).backgroundColor;
                    }"""
                )
                expected_fenced_bg = (
                    "rgb(6, 6, 6)" if theme == "dark" else "rgb(250, 250, 250)"
                )
                self.assertEqual(
                    fenced_bg,
                    expected_fenced_bg,
                    f"[{theme}] Fenced code block background changed unexpectedly",
                )

    def test_negative_control_low_contrast_inline_code_is_caught(self) -> None:
        self._reset_overlays()
        self._set_theme("light")
        self._switch_tab("chat")
        self.page.evaluate(
            """() => {
                const host = document.createElement('div');
                host.id = 'test-contrast-neg-control';
                host.style.padding = '12px';
                host.style.background = '#ffffff';
                host.innerHTML = '<p>Broken chip: <code id="test-neg-code" style="color: #ffffff; background: #f3f3f3;">low-contrast</code></p>';
                document.body.appendChild(host);
            }"""
        )

        violations = self._run_axe_color_contrast("#test-contrast-neg-control")
        self.assertGreater(
            len(violations),
            0,
            "Negative control expected axe-core color-contrast to flag #ffffff on #f3f3f3",
        )
        measured = self._measure_elements_contrast("#test-neg-code")
        self.assertEqual(len(measured), 1)
        self.assertLess(
            measured[0]["ratio"],
            MIN_CONTRAST_AA,
            f"Negative control expected contrast < {MIN_CONTRAST_AA}:1, got {measured[0]}",
        )


if __name__ == "__main__":
    unittest.main()
