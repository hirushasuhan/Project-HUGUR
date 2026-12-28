"""Automated WCAG 2.2 SC 2.5.3 Label in Name & axe-core regression tests for HUGUR Desktop UI.

Verifies:
1. Static accessible-name contracts across ``desktop/ui/index.html``,
   ``desktop/ui/markdown_core.js``, and ``desktop/ui/rich_render.js``:
   - ``#btn-toggle-temp-chat`` and ``#btn-save-temp-chat`` derive their accessible
     names from visible text (W3C Technique ``G211``).
   - ``#rag-dropzone`` uses ``aria-labelledby="rag-dropzone-text"`` (``ARIA16``)
     and ``aria-describedby="rag-dropzone-target"``.
   - ``#btn-preview-svg-zoom-reset`` and ``.mermaid-zoom-reset`` use the visible
     percentage span followed by a visually hidden ``.sr-only`` suffix (``G208``).
   - ``.hugur-math-display`` omits overriding ``aria-label`` and exposes its copy
     hint via ``title`` and ``aria-describedby="hugur-math-copy-hint"``.
2. Live headless Chromium Playwright + axe-core ``4.14.1`` (``wcag21a``, ``wcag253``,
   ``label-content-name-mismatch``) checks in both ``dark`` and ``light`` themes across:
   - Default Chat load
   - Temporary Chat mode (including dynamic ``Saving...`` state)
   - Documents drawer (``#rag-dropzone``)
   - Artifact Preview SVG zoom controls (including dynamic zoom updates and reset)
   - Mermaid diagrams (including dynamic zoom updates and reset)
   - Rendered KaTeX display math
3. Negative control: injecting a button whose ``aria-label`` omits its visible text
   is caught by axe-core ``label-content-name-mismatch``.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
MARKDOWN_CORE_JS = UI_DIR / "markdown_core.js"
RICH_RENDER_JS = UI_DIR / "rich_render.js"
AXE_DIR = REPO_ROOT / "tools" / "axe"
AXE_JS = AXE_DIR / "node_modules" / "axe-core" / "axe.min.js"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)

THEMES: tuple[str, ...] = ("dark", "light")


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for browser tests."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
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
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/system/preflight":
                return self._send_json(
                    {
                        "success": True,
                        "ready": True,
                        "all_ready": True,
                        "ollama_running": True,
                        "checks": [],
                    }
                )
            if path == "/api/models":
                return self._send_json(
                    {"success": True, "models": [], "installed": [], "active": ""}
                )
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/rag/collections":
                return self._send_json({"success": True, "collections": []})
            if path == "/api/chat/sessions":
                return self._send_json({"success": True, "sessions": []})
            return self._send_json({"success": True, "data": {}})
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


class TestDesktopLabelInNameStatic(unittest.TestCase):
    """Static verification of WCAG 2.2 SC 2.5.3 Label in Name HTML/JS contracts."""

    def test_temp_chat_buttons_do_not_override_visible_text_with_aria_label(
        self,
    ) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        toggle_match = re.search(
            r'<button\b[^>]*\bid="btn-toggle-temp-chat"[^>]*>', html
        )
        self.assertIsNotNone(toggle_match, "Missing #btn-toggle-temp-chat button")
        assert toggle_match is not None
        self.assertNotIn("aria-label=", toggle_match.group(0))
        self.assertIn('aria-pressed="false"', toggle_match.group(0))

        save_match = re.search(r'<button\b[^>]*\bid="btn-save-temp-chat"[^>]*>', html)
        self.assertIsNotNone(save_match, "Missing #btn-save-temp-chat button")
        assert save_match is not None
        self.assertNotIn("aria-label=", save_match.group(0))

    def test_rag_dropzone_uses_aria_labelledby_and_describedby(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        dropzone_match = re.search(r'<div\b[^>]*\bid="rag-dropzone"[^>]*>', html)
        self.assertIsNotNone(dropzone_match, "Missing #rag-dropzone container")
        assert dropzone_match is not None
        tag = dropzone_match.group(0)
        self.assertNotIn("aria-label=", tag)
        self.assertIn('aria-labelledby="rag-dropzone-text rag-dropzone-target"', tag)
        self.assertIn('aria-describedby="rag-dropzone-target"', tag)
        self.assertIn(
            '<p class="rag-dropzone-text" id="rag-dropzone-text">'
            "Drop PDF, MD, or TXT files to index locally</p>",
            html,
        )

    def test_svg_and_mermaid_zoom_reset_use_sr_only_suffix_pattern(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        svg_btn_match = re.search(
            r'<button\b[^>]*\bid="btn-preview-svg-zoom-reset"[^>]*>.*?</button>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(svg_btn_match, "Missing #btn-preview-svg-zoom-reset")
        assert svg_btn_match is not None
        svg_btn = svg_btn_match.group(0)
        self.assertNotIn("aria-label=", svg_btn)
        self.assertIn('<span id="preview-svg-zoom-label">100%</span>', svg_btn)
        self.assertIn('<span class="sr-only"> Reset SVG zoom and pan</span>', svg_btn)

        md_js = MARKDOWN_CORE_JS.read_text(encoding="utf-8")
        self.assertNotIn('aria-label="Reset zoom"', md_js)
        self.assertIn(
            '<span class="mermaid-zoom-label">100%</span>'
            '<span class="sr-only"> Reset zoom</span>',
            md_js,
        )

        rich_js = RICH_RENDER_JS.read_text(encoding="utf-8")
        self.assertIn('resetBtn.querySelector(".mermaid-zoom-label")', rich_js)

    def test_display_math_omits_overriding_aria_label_and_exposes_description(
        self,
    ) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn(
            '<span id="hugur-math-copy-hint" class="sr-only">Click to copy LaTeX</span>',
            html,
        )

        md_js = MARKDOWN_CORE_JS.read_text(encoding="utf-8")
        self.assertNotIn('aria-label="Math equation (click to copy LaTeX)"', md_js)
        self.assertIn('aria-describedby="hugur-math-copy-hint"', md_js)
        self.assertIn('title="Click to copy LaTeX"', md_js)

    def test_axe_core_toolchain_pinned(self) -> None:
        pkg = json.loads((AXE_DIR / "package.json").read_text(encoding="utf-8"))
        version = pkg.get("devDependencies", {}).get("axe-core", "")
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")


class TestDesktopLabelInNameBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 2.5.3 Label in Name and axe-core regression suite."""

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
        except Exception:
            pass
        stop_playwright_chromium(cls.pw, cls.browser)
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:
            pass

    def _set_theme(self, theme: str) -> None:
        self.page.evaluate(
            "(t) => document.documentElement.setAttribute('data-theme', t)",
            theme,
        )

    def _reset_surfaces(self) -> None:
        self.page.evaluate(
            """() => {
                if (typeof window.HugurArtifactPreviewHost !== 'undefined' && window.HugurArtifactPreviewHost.closeDrawer) {
                    window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
                }
                const docsDrawer = document.getElementById('documents-drawer');
                if (docsDrawer) {
                    docsDrawer.classList.add('collapsed');
                    docsDrawer.setAttribute('aria-hidden', 'true');
                    docsDrawer.setAttribute('inert', '');
                }
                const toggleBtn = document.getElementById('btn-toggle-temp-chat');
                if (toggleBtn && toggleBtn.getAttribute('aria-pressed') === 'true') {
                    toggleBtn.click();
                }
                const optsPopover = document.getElementById('chat-options-popover');
                const optsBtn = document.getElementById('btn-chat-options');
                if (optsPopover && !optsPopover.classList.contains('hidden') && optsBtn) {
                    optsBtn.click();
                }
                const saveBtn = document.getElementById('btn-save-temp-chat');
                if (saveBtn) {
                    saveBtn.disabled = false;
                    saveBtn.textContent = 'Save Chat';
                }
                const neg = document.getElementById('a11y-label-mismatch-neg-control');
                if (neg) neg.remove();
            }"""
        )

    def _run_axe_label_in_name(self, context_selector: str | None = None) -> list[dict]:
        return self.page.evaluate(
            """async (selector) => {
                const ctx = selector ? document.querySelector(selector) : document;
                const results = await window.axe.run(ctx || document, {
                    runOnly: {
                        type: 'rule',
                        values: ['label-content-name-mismatch'],
                    },
                });
                return results.violations.map((v) => ({
                    id: v.id,
                    impact: v.impact,
                    nodes: v.nodes.map((n) => ({
                        target: n.target,
                        html: n.html,
                        failureSummary: n.failureSummary,
                    })),
                }));
            }""",
            context_selector,
        )

    def _accessible_name(self, selector: str) -> str:
        return self.page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                if (!el) return '';
                if (window.axe && window.axe.commons && window.axe.commons.text) {
                    window.axe.setup(document);
                    try {
                        return window.axe.commons.text.accessibleText(el).trim();
                    } finally {
                        window.axe.teardown();
                    }
                }
                return (el.textContent || '').replace(/\\s+/g, ' ').trim();
            }""",
            selector,
        )

    def test_chat_and_temp_chat_label_in_name_both_themes(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_surfaces()
                self._set_theme(theme)

                # Default Chat load
                violations = self._run_axe_label_in_name("#view-chat")
                self.assertEqual(
                    violations,
                    [],
                    f"Default Chat load ({theme}) reported label-content-name-mismatch: {violations}",
                )
                self.page.click("#btn-chat-options")
                self.page.wait_for_selector(
                    "#chat-options-popover:not(.hidden)", timeout=3000
                )
                self.assertEqual(
                    self._accessible_name("#btn-toggle-temp-chat"),
                    "Temp Chat",
                )

                # Enter Temporary Chat mode
                self.page.click("#btn-toggle-temp-chat")
                self.page.wait_for_function(
                    "() => !document.getElementById('temporary-chat-banner').classList.contains('hidden')",
                    timeout=5000,
                )
                self.assertEqual(
                    self.page.get_attribute("#btn-toggle-temp-chat", "aria-pressed"),
                    "true",
                )
                self.assertEqual(
                    self._accessible_name("#btn-save-temp-chat"),
                    "Save Chat",
                )
                temp_violations = self._run_axe_label_in_name("#view-chat")
                self.assertEqual(
                    temp_violations,
                    [],
                    f"Temporary Chat ({theme}) reported label-content-name-mismatch: {temp_violations}",
                )

                # Dynamic Saving... state matches desktop/ui/app.js:L10377
                self.page.evaluate(
                    """() => {
                        const btn = document.getElementById('btn-save-temp-chat');
                        if (btn) {
                            btn.disabled = true;
                            btn.textContent = 'Saving...';
                        }
                    }"""
                )
                self.assertEqual(
                    self._accessible_name("#btn-save-temp-chat"),
                    "Saving...",
                )
                saving_violations = self._run_axe_label_in_name(
                    "#temporary-chat-banner"
                )
                self.assertEqual(saving_violations, [])

    def test_documents_drawer_dropzone_label_in_name_both_themes(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_surfaces()
                self._set_theme(theme)

                self.page.evaluate(
                    """() => {
                        const drawer = document.getElementById('documents-drawer');
                        if (drawer) {
                            drawer.classList.remove('collapsed');
                            drawer.setAttribute('aria-hidden', 'false');
                            drawer.removeAttribute('inert');
                        }
                    }"""
                )

                dropzone_name = self._accessible_name("#rag-dropzone")
                self.assertTrue(
                    dropzone_name.startswith(
                        "Drop PDF, MD, or TXT files to index locally"
                    ),
                    f"Expected #rag-dropzone accessible name to start with visible label, got {dropzone_name!r}",
                )
                described_by = self.page.evaluate(
                    """() => {
                        const dz = document.getElementById('rag-dropzone');
                        const targetId = dz ? dz.getAttribute('aria-describedby') : '';
                        const target = targetId ? document.getElementById(targetId) : null;
                        return target ? target.textContent.trim() : '';
                    }"""
                )
                self.assertTrue(
                    described_by,
                    "Expected #rag-dropzone aria-describedby to resolve to #rag-dropzone-target",
                )
                violations = self._run_axe_label_in_name("#documents-drawer")
                self.assertEqual(
                    violations,
                    [],
                    f"Documents drawer ({theme}) reported label-content-name-mismatch: {violations}",
                )

    def test_artifact_preview_svg_zoom_reset_label_in_name_both_themes(self) -> None:
        svg_code = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80">'
            '<rect width="120" height="80" fill="#2563eb"/>'
            "</svg>"
        )
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_surfaces()
                self._set_theme(theme)

                self.page.evaluate(
                    """(svgCode) => {
                        const md = 'Icon `preview.svg`:\\n```svg\\n' + svgCode + '\\n```';
                        window.HugurArtifactPreviewHost.registerAssistantMessage(md, {
                            messageId: 'label-in-name-svg-' + Date.now(),
                            autoOpen: true,
                        });
                    }""",
                    svg_code,
                )
                self.page.wait_for_function(
                    "() => !document.getElementById('preview-svg-controls').classList.contains('hidden')",
                    timeout=5000,
                )

                self.assertEqual(
                    self._accessible_name("#btn-preview-svg-zoom-reset"),
                    "100% Reset SVG zoom and pan",
                )
                violations_initial = self._run_axe_label_in_name(
                    "#artifact-preview-drawer"
                )
                self.assertEqual(
                    violations_initial,
                    [],
                    f"Artifact Preview initial ({theme}) violations: {violations_initial}",
                )

                # Zoom in and confirm percentage updates at start of accessible name
                self.page.click("#btn-preview-svg-zoom-in")
                self.page.wait_for_function(
                    "() => document.getElementById('preview-svg-zoom-label').textContent === '125%'",
                    timeout=5000,
                )
                self.assertEqual(
                    self._accessible_name("#btn-preview-svg-zoom-reset"),
                    "125% Reset SVG zoom and pan",
                )
                violations_zoomed = self._run_axe_label_in_name(
                    "#artifact-preview-drawer"
                )
                self.assertEqual(violations_zoomed, [])

                # Reset zoom and confirm accessible name returns to 100% prefix
                self.page.click("#btn-preview-svg-zoom-reset")
                self.page.wait_for_function(
                    "() => document.getElementById('preview-svg-zoom-label').textContent === '100%'",
                    timeout=5000,
                )
                self.assertEqual(
                    self._accessible_name("#btn-preview-svg-zoom-reset"),
                    "100% Reset SVG zoom and pan",
                )

    def test_mermaid_and_display_math_label_in_name_both_themes(self) -> None:
        sample_markdown = (
            "Display equation:\n\n"
            "$$E = mc^2$$\n\n"
            "Mermaid flowchart:\n\n"
            "```mermaid\n"
            "graph LR\n"
            "  A[Start] --> B[End]\n"
            "```\n"
        )
        for theme in THEMES:
            with self.subTest(theme=theme):
                self._reset_surfaces()
                self._set_theme(theme)

                rendered = self.page.evaluate(
                    """async (md) => {
                        const list = document.getElementById('messages-list');
                        if (!list) return false;
                        const existing = document.getElementById('a11y-rich-test-msg');
                        if (existing) existing.remove();
                        const wrap = document.createElement('div');
                        wrap.id = 'a11y-rich-test-msg';
                        wrap.className = 'message-content';
                        wrap.innerHTML = window.HugurMarkdownCore.formatMarkdown(md);
                        list.appendChild(wrap);
                        if (window.HugurRichRender && typeof window.HugurRichRender.hydrate === 'function') {
                            await window.HugurRichRender.hydrate(wrap);
                        }
                        const wrapper = wrap.querySelector('.mermaid-block-wrapper');
                        if (wrapper && wrapper.getAttribute('data-mermaid-view') !== 'diagram') {
                            const diagBtn = wrapper.querySelector("[data-action='mermaid-view-diagram']");
                            if (diagBtn) diagBtn.click();
                        }
                        return {
                            hasMath: !!wrap.querySelector('.hugur-math-display'),
                            hasMermaidReset: !!wrap.querySelector('.mermaid-zoom-reset'),
                            mermaidRendered: wrapper ? wrapper.getAttribute('data-mermaid-rendered') : null,
                            mermaidView: wrapper ? wrapper.getAttribute('data-mermaid-view') : null,
                        };
                    }""",
                    sample_markdown,
                )
                self.assertTrue(rendered["hasMath"], "Expected rendered display math")
                self.assertTrue(
                    rendered["hasMermaidReset"],
                    "Expected rendered Mermaid zoom reset button",
                )

                # Ensure Mermaid zoom group is visible before checking accessible name
                self.page.wait_for_selector(
                    "#a11y-rich-test-msg .mermaid-zoom-group:not(.hidden)",
                    timeout=5000,
                )
                # Mermaid zoom reset initial accessible name
                self.assertEqual(
                    self._accessible_name("#a11y-rich-test-msg .mermaid-zoom-reset"),
                    "100% Reset zoom",
                )

                # Click Mermaid zoom-in twice -> 120% Reset zoom
                self.page.click("#a11y-rich-test-msg [data-action='mermaid-zoom-in']")
                self.page.click("#a11y-rich-test-msg [data-action='mermaid-zoom-in']")
                self.assertEqual(
                    self._accessible_name("#a11y-rich-test-msg .mermaid-zoom-reset"),
                    "120% Reset zoom",
                )

                # Click Mermaid zoom-reset -> 100% Reset zoom
                self.page.click("#a11y-rich-test-msg .mermaid-zoom-reset")
                self.assertEqual(
                    self._accessible_name("#a11y-rich-test-msg .mermaid-zoom-reset"),
                    "100% Reset zoom",
                )

                # Display math omits overriding aria-label, renders KaTeX text, and exposes description
                math_info = self.page.evaluate(
                    """() => {
                        const el = document.querySelector('#a11y-rich-test-msg .hugur-math-display');
                        const descId = el ? el.getAttribute('aria-describedby') : '';
                        const descEl = descId ? document.getElementById(descId) : null;
                        return {
                            ariaLabel: el ? el.getAttribute('aria-label') : null,
                            title: el ? el.getAttribute('title') : null,
                            descText: descEl ? descEl.textContent.trim() : '',
                            katexText: el ? (el.textContent || '').trim() : '',
                        };
                    }"""
                )
                self.assertIsNone(math_info["ariaLabel"])
                self.assertEqual(math_info["title"], "Click to copy LaTeX")
                self.assertEqual(math_info["descText"], "Click to copy LaTeX")
                self.assertIn("E", math_info["katexText"])
                math_acc_name = self._accessible_name(
                    "#a11y-rich-test-msg .hugur-math-display"
                )
                self.assertNotIn("Math equation (click to copy LaTeX)", math_acc_name)

                violations = self._run_axe_label_in_name("#a11y-rich-test-msg")
                self.assertEqual(
                    violations,
                    [],
                    f"Mermaid/Math ({theme}) reported label-content-name-mismatch: {violations}",
                )

    def test_negative_control_detects_mismatched_aria_label(self) -> None:
        self._reset_surfaces()
        self._set_theme("dark")
        self.page.evaluate(
            """() => {
                const btn = document.createElement('button');
                btn.id = 'a11y-label-mismatch-neg-control';
                btn.type = 'button';
                btn.setAttribute('aria-label', 'Completely different name');
                btn.textContent = 'Visible Label';
                document.body.appendChild(btn);
            }"""
        )
        try:
            violations = self._run_axe_label_in_name("#a11y-label-mismatch-neg-control")
            self.assertGreater(
                len(violations),
                0,
                "Negative control failed: axe-core did not flag label-content-name-mismatch",
            )
            self.assertEqual(violations[0]["id"], "label-content-name-mismatch")
        finally:
            self._reset_surfaces()


if __name__ == "__main__":
    unittest.main()
