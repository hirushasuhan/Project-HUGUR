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
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
A11Y_LIVE_JS = UI_DIR / "a11y_live.js"
HEADER_MEMORY_JS = UI_DIR / "modules" / "models" / "header_memory.js"
TELEMETRY_BAR_JS = UI_DIR / "modules" / "diagnostics" / "telemetry_bar.js"
MARKDOWN_CORE_JS = UI_DIR / "markdown_core.js"
RICH_RENDER_JS = UI_DIR / "rich_render.js"
AXE_DIR = REPO_ROOT / "tools" / "axe"
AXE_JS = AXE_DIR / "node_modules" / "axe-core" / "axe.min.js"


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
        self.assertNotIn(
            'id="btn-toggle-temp-chat"',
            html,
            "Duplicate #btn-toggle-temp-chat should be removed from #chat-options-popover",
        )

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

    def test_shell_model_trigger_and_vram_gauge_use_visible_text_and_describedby(
        self,
    ) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")

        trigger_match = re.search(
            r'<button\b[^>]*\bid="custom-model-trigger"[^>]*>', html
        )
        self.assertIsNotNone(trigger_match, "Missing #custom-model-trigger button")
        assert trigger_match is not None
        self.assertNotIn("aria-label=", trigger_match.group(0))
        self.assertIn(
            'aria-describedby="custom-model-trigger-desc"', trigger_match.group(0)
        )
        self.assertIn('id="custom-model-trigger-desc" class="sr-only"', html)

        vram_match = re.search(r'<button\b[^>]*\bid="rt-vram-gauge-btn"[^>]*>', html)
        self.assertIsNotNone(vram_match, "Missing #rt-vram-gauge-btn button")
        assert vram_match is not None
        self.assertNotIn("aria-label=", vram_match.group(0))
        self.assertIn('aria-describedby="rt-vram-gauge-desc"', vram_match.group(0))
        self.assertIn('id="rt-vram-gauge-desc" class="sr-only"', html)

        a11y_js = A11Y_LIVE_JS.read_text(encoding="utf-8")
        self.assertIn("function setAccessibleDescription(", a11y_js)
        self.assertIn("setAccessibleDescription,", a11y_js)

        header_js = HEADER_MEMORY_JS.read_text(encoding="utf-8")
        self.assertNotIn('trigger.setAttribute("aria-label"', header_js)
        self.assertIn("setAccessibleDescription(trigger", header_js)
        self.assertIn('iconSpan.setAttribute("aria-hidden", "true")', header_js)

        telemetry_js = TELEMETRY_BAR_JS.read_text(encoding="utf-8")
        self.assertNotIn(
            'vramGaugeBtn.setAttribute(\n          "aria-label"', telemetry_js
        )
        self.assertNotIn('vramGaugeBtn.setAttribute("aria-label"', telemetry_js)
        self.assertIn("setAccessibleDescription(vramGaugeBtn", telemetry_js)
        self.assertIn('iconSpan.setAttribute("aria-hidden", "true")', telemetry_js)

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
                const tempBanner = document.getElementById('temporary-chat-banner');
                const newTempBtn = document.getElementById('btn-new-temp-chat');
                if (tempBanner && !tempBanner.classList.contains('hidden') && newTempBtn) {
                    newTempBtn.click();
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
                    self._accessible_name("#btn-distill-chat-session"),
                    "Distill Skill",
                )
                self.assertEqual(
                    self._accessible_name("#btn-chat-options-more-settings"),
                    "More in Settings...",
                )
                self.page.click("#btn-chat-options")

                # Enter Temporary Chat mode via sidebar button
                self.page.click("#btn-new-temp-chat")
                self.page.wait_for_function(
                    "() => !document.getElementById('temporary-chat-banner').classList.contains('hidden')",
                    timeout=5000,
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

    def test_set_accessible_description_helper_contract(self) -> None:
        self._reset_surfaces()
        res = self.page.evaluate(
            """() => {
                const btn = document.createElement('button');
                btn.id = 'a11y-desc-helper-test-btn';
                btn.type = 'button';
                btn.textContent = 'Test Control';
                btn.setAttribute('aria-describedby', 'existing-hint');
                document.body.appendChild(btn);

                const desc1 = window.HugurA11y.setAccessibleDescription(btn, '  First   description  ');
                const afterSet = {
                    id: desc1 ? desc1.id : null,
                    hasSrOnly: desc1 ? desc1.classList.contains('sr-only') : false,
                    text: desc1 ? desc1.textContent : '',
                    describedBy: btn.getAttribute('aria-describedby'),
                };

                const desc2 = window.HugurA11y.setAccessibleDescription(btn, 'Updated description');
                const afterUpdate = {
                    sameNode: desc1 === desc2,
                    text: desc2 ? desc2.textContent : '',
                    describedBy: btn.getAttribute('aria-describedby'),
                };

                window.HugurA11y.setAccessibleDescription(btn, '');
                const afterClear = {
                    text: desc2 ? desc2.textContent : '',
                    describedBy: btn.getAttribute('aria-describedby'),
                };

                if (desc2) desc2.remove();
                btn.remove();
                return { afterSet, afterUpdate, afterClear };
            }"""
        )
        self.assertEqual(res["afterSet"]["id"], "a11y-desc-helper-test-btn-desc")
        self.assertTrue(res["afterSet"]["hasSrOnly"])
        self.assertEqual(res["afterSet"]["text"], "First description")
        self.assertEqual(
            res["afterSet"]["describedBy"],
            "existing-hint a11y-desc-helper-test-btn-desc",
        )
        self.assertTrue(res["afterUpdate"]["sameNode"])
        self.assertEqual(res["afterUpdate"]["text"], "Updated description")
        self.assertEqual(
            res["afterUpdate"]["describedBy"],
            "existing-hint a11y-desc-helper-test-btn-desc",
        )
        self.assertEqual(res["afterClear"]["text"], "")
        self.assertEqual(res["afterClear"]["describedBy"], "existing-hint")

    def test_shell_model_trigger_and_vram_gauge_label_in_name_all_states_and_themes(
        self,
    ) -> None:
        cdp = self.context.new_cdp_session(self.page)

        def ax_info(dom_id: str) -> dict[str, Any]:
            tree = cdp.send("Accessibility.getFullAXTree")["nodes"]
            doc = cdp.send("DOM.getDocument")["root"]["nodeId"]
            nid = cdp.send(
                "DOM.querySelector", {"nodeId": doc, "selector": f"#{dom_id}"}
            )["nodeId"]
            bnid = cdp.send("DOM.describeNode", {"nodeId": nid})["node"][
                "backendNodeId"
            ]
            for node in tree:
                if node.get("backendDOMNodeId") == bnid:
                    return {
                        "name": (node.get("name") or {}).get("value", ""),
                        "description": (node.get("description") or {}).get("value", ""),
                    }
            return {"name": "", "description": ""}

        try:
            self.page.evaluate(
                """() => {
                    if (typeof pauseRuntimeTelemetryStream === 'function') {
                        pauseRuntimeTelemetryStream();
                    }
                    if (typeof stopRuntimePollingFallback === 'function') {
                        stopRuntimePollingFallback();
                    }
                    if (typeof _memoryFallbackPoller !== 'undefined' && _memoryFallbackPoller && typeof _memoryFallbackPoller.stop === 'function') {
                        _memoryFallbackPoller.stop();
                    }
                }"""
            )
            for theme in THEMES:
                with self.subTest(theme=theme):
                    self._reset_surfaces()
                    self._set_theme(theme)
                    self.page.set_viewport_size({"width": 1440, "height": 900})

                    # 1. Reset to clean initial-like VRAM -- and Auto state
                    self.page.evaluate(
                        """() => {
                            activeModel = 'auto';
                            _activeTriggerLabel = 'Auto (Balanced Routing)';
                            compareMode = false;
                            compareModels = [];
                            _latestMemoryStatus = null;
                            document.getElementById('cmd-trigger-mem').textContent = 'RAM --';
                            document.getElementById('cmd-trigger-warn').classList.add('hidden');
                            document.getElementById('cmd-trigger-warn').textContent = '';
                            document.getElementById('custom-model-trigger').classList.remove('mem-low');
                            document.getElementById('header-vram-bar-fill').classList.remove('vram-warn', 'vram-crit');
                            updateUnifiedHeaderTrigger();
                            document.getElementById('rt-vram-text').textContent = 'VRAM --';
                            window.HugurA11y.setAccessibleDescription(
                                document.getElementById('rt-vram-gauge-btn'),
                                'VRAM telemetry pending. Toggle VRAM and Engine Inspector drawer',
                                { id: 'rt-vram-gauge-desc' }
                            );
                        }"""
                    )
                    self.assertIsNone(
                        self.page.get_attribute("#custom-model-trigger", "aria-label")
                    )
                    self.assertIsNone(
                        self.page.get_attribute("#rt-vram-gauge-btn", "aria-label")
                    )
                    self.assertEqual(
                        self._accessible_name("#custom-model-trigger"),
                        "Auto (Balanced Routing) RAM --",
                    )
                    self.assertEqual(
                        self._accessible_name("#rt-vram-gauge-btn"), "VRAM --"
                    )
                    self.assertEqual(ax_info("rt-vram-gauge-btn")["name"], "VRAM --")
                    self.assertIn(
                        "Toggle VRAM and Engine Inspector drawer",
                        ax_info("rt-vram-gauge-btn")["description"],
                    )
                    self.assertEqual(self._run_axe_label_in_name(".top-nav"), [])
                    self.assertEqual(
                        self._run_axe_label_in_name("#runtime-telemetry-bar"), []
                    )

                    # 2. Local model status badge transitions via updateModelTriggerStatusBadge()
                    self.page.evaluate(
                        """() => {
                            activeModel = 'qwen2.5:7b';
                            _activeTriggerLabel = 'qwen2.5:7b';
                            _latestMemoryStatus = {
                                avail_ram_mb: 8192,
                                total_ram_mb: 16384,
                                vram_total_mb: 8192,
                                vram_used_mb: 4096,
                                loading_model: 'qwen2.5:7b',
                                ollama_loaded_models: [],
                            };
                            updateUnifiedHeaderTrigger();
                        }"""
                    )
                    self.assertEqual(
                        self._accessible_name("#custom-model-trigger"),
                        "qwen2.5:7b Loading 8.0G RAM · 4.0/8.0G VRAM",
                    )
                    self.assertIn(
                        "Status: Loading",
                        ax_info("custom-model-trigger")["description"],
                    )

                    # Independent status badge update -> Loaded
                    self.page.evaluate(
                        """() => {
                            _latestMemoryStatus = {
                                ..._latestMemoryStatus,
                                loading_model: null,
                                ollama_loaded_models: ['qwen2.5:7b'],
                            };
                            updateModelTriggerStatusBadge();
                        }"""
                    )
                    self.assertEqual(
                        self._accessible_name("#custom-model-trigger"),
                        "qwen2.5:7b Loaded 8.0G RAM · 4.0/8.0G VRAM",
                    )
                    self.assertIn(
                        "Status: Loaded",
                        ax_info("custom-model-trigger")["description"],
                    )

                    # 3. Compare mode state
                    self.page.evaluate(
                        """() => {
                            compareMode = true;
                            compareModels = ['llama3.2:3b', 'qwen2.5:7b', 'mistral:7b'];
                            updateUnifiedHeaderTrigger();
                        }"""
                    )
                    self.assertIn(
                        "llama3.2:3b + qwen2.5:7b (+1)",
                        self._accessible_name("#custom-model-trigger"),
                    )
                    self.assertEqual(self._run_axe_label_in_name(".top-nav"), [])

                    # 4. Low memory, High VRAM, Critical VRAM + GPU / CPU telemetry states
                    self.page.evaluate(
                        """() => {
                            compareMode = false;
                            compareModels = [];
                            activeModel = 'auto';
                            _activeTriggerLabel = 'Auto (Balanced Routing)';
                            _latestMemoryStatus = {
                                avail_ram_mb: 1024,
                                total_ram_mb: 16384,
                                vram_total_mb: 0,
                                vram_used_mb: 0,
                            };
                            updateUnifiedHeaderTrigger();
                            renderRuntimeTelemetry({
                                state: 'IDLE',
                                avail_ram_mb: 1024,
                                total_ram_mb: 16384,
                                vram_total_mb: 0,
                                vram_used_mb: 0,
                            });
                        }"""
                    )
                    self.assertEqual(
                        self._accessible_name("#custom-model-trigger"),
                        "Auto (Balanced Routing) Low memory 1.0G RAM · CPU",
                    )
                    self.assertEqual(
                        ax_info("custom-model-trigger")["name"],
                        "Auto (Balanced Routing) Low memory 1.0G RAM · CPU",
                    )
                    self.assertIn(
                        "Warning: Low memory",
                        ax_info("custom-model-trigger")["description"],
                    )
                    self.assertEqual(
                        self._accessible_name("#rt-vram-gauge-btn"), "VRAM N/A (CPU)"
                    )
                    self.assertEqual(
                        ax_info("rt-vram-gauge-btn")["name"], "VRAM N/A (CPU)"
                    )
                    self.assertIn(
                        "VRAM not available (CPU mode)",
                        ax_info("rt-vram-gauge-btn")["description"],
                    )
                    self.assertEqual(self._run_axe_label_in_name(".top-nav"), [])
                    self.assertEqual(
                        self._run_axe_label_in_name("#runtime-telemetry-bar"), []
                    )

                    # GPU normal, High, Critical states
                    for used_mb, expected_vram_name, expected_desc_part in (
                        (4096, "VRAM 4.0 / 8.0 GB (50%)", "4.0 of 8.0 GB used (50%)"),
                        (
                            6900,
                            "VRAM 6.7 / 8.0 GB (84%) (High)",
                            "6.7 of 8.0 GB used (84%), High VRAM",
                        ),
                        (
                            7900,
                            "VRAM 7.7 / 8.0 GB (96%) (Critical)",
                            "7.7 of 8.0 GB used (96%), Critical VRAM",
                        ),
                    ):
                        self.page.evaluate(
                            """(usedMb) => {
                                _latestMemoryStatus = {
                                    avail_ram_mb: 8192,
                                    total_ram_mb: 16384,
                                    vram_total_mb: 8192,
                                    vram_used_mb: usedMb,
                                };
                                updateUnifiedHeaderTrigger();
                                renderRuntimeTelemetry({
                                    state: 'RESIDENT',
                                    active_model: 'qwen2.5:7b',
                                    avail_ram_mb: 8192,
                                    total_ram_mb: 16384,
                                    vram_total_mb: 8192,
                                    vram_used_mb: usedMb,
                                });
                            }""",
                            used_mb,
                        )
                        self.assertIsNone(
                            self.page.get_attribute(
                                "#custom-model-trigger", "aria-label"
                            )
                        )
                        self.assertIsNone(
                            self.page.get_attribute("#rt-vram-gauge-btn", "aria-label")
                        )
                        self.assertEqual(
                            self._accessible_name("#rt-vram-gauge-btn"),
                            expected_vram_name,
                        )
                        self.assertEqual(
                            ax_info("rt-vram-gauge-btn")["name"], expected_vram_name
                        )
                        self.assertIn(
                            expected_desc_part,
                            ax_info("rt-vram-gauge-btn")["description"],
                        )
                        self.assertEqual(self._run_axe_label_in_name(".top-nav"), [])
                        self.assertEqual(
                            self._run_axe_label_in_name("#runtime-telemetry-bar"), []
                        )

                    # 5. Narrow / compact viewport hides #cmd-trigger-mem and .cmd-trigger-warn-detail
                    self.page.set_viewport_size({"width": 1024, "height": 768})
                    self.page.wait_for_function(
                        "() => window.innerWidth === 1024", timeout=5000
                    )
                    self.page.evaluate(
                        "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                    )
                    compact_ax = ax_info("custom-model-trigger")
                    self.assertEqual(compact_ax["name"], "Auto (Balanced Routing) Crit")
                    self.assertIn("RAM: 8.0 of 16.0 GB free", compact_ax["description"])
                    self.assertIn("Warning: Critical VRAM", compact_ax["description"])
                    self.assertEqual(self._run_axe_label_in_name(".top-nav"), [])

                    # 6. Check persistent shell controls across all eight desktop views
                    self.page.set_viewport_size({"width": 1440, "height": 900})
                    for view_name in (
                        "chat",
                        "models",
                        "projects",
                        "team",
                        "cowork",
                        "mcp",
                        "developer",
                        "settings",
                    ):
                        self.page.evaluate(
                            """(v) => {
                                if (typeof switchView === 'function') {
                                    switchView(v);
                                }
                            }""",
                            view_name,
                        )
                        self.assertEqual(
                            self._run_axe_label_in_name("#custom-model-trigger"),
                            [],
                            f"View {view_name} ({theme}): #custom-model-trigger mismatch",
                        )
                        self.assertEqual(
                            self._run_axe_label_in_name("#rt-vram-gauge-btn"),
                            [],
                            f"View {view_name} ({theme}): #rt-vram-gauge-btn mismatch",
                        )
        finally:
            self.page.set_viewport_size({"width": 1440, "height": 900})
            cdp.detach()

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
