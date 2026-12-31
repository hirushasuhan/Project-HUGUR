"""Automated WCAG 2.2 SC 2.1.1 & SC 2.5.3 regression tests for Export submenu and menu labels.

Verifies:
1. Static contracts across ``desktop/ui/keyboard_menu_helper.js``, ``desktop/ui/app.js``,
   and ``desktop/ui/index.html``:
   - ``handleTriggerKeydown`` and ``handleMenuKeydown`` call ``e.stopPropagation()`` on
     handled navigation/activation keys so nested menus do not leak events.
   - ``#btn-export-current-chat`` and ``#chat-header-export-menu`` are wired to
     ``window.HugurKeyboardMenu.createCompositeMenuController`` with ``closeOnTab: true``.
   - ``handleExportMenuKeydown`` isolates ``ArrowDown``, ``ArrowUp``, ``Home``, ``End``,
     and ``Escape``.
   - ``#chat-tools-menu`` keydown handler returns early on ``e.defaultPrevented`` and
     ``#chat-header-export-menu`` targets, querying only ``.chat-tools-menu-item``.
   - ``#branches-count-badge`` has ``aria-hidden="true"`` and ``renderBranchesDrawer()``
     sets ``aria-label`` starting with ``Branches``.
   - ``.chat-export-menu-item`` buttons in ``index.html`` and ``openRowExportMenu()``
     omit truncated ``aria-label`` attributes.
2. Live headless Chromium Playwright + axe-core ``4.14.1`` verification of arrow-key
   navigation, sequential ``Escape`` focus restoration, accessible names across 0-branch
   and active-branch states, zero ``label-content-name-mismatch`` violations, and a
   negative control.
"""

from __future__ import annotations

import json
import re
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"


from tools.playwright_test_helper import (  # noqa: E402
    is_browser_tests_required,
    managed_playwright_chromium,
)


class _ElementIdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements_by_id: dict[str, tuple[str, dict[str, str | None]]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        elem_id = attr_map.get("id")
        if elem_id:
            self.elements_by_id[elem_id] = (tag, attr_map)


class TestExportSubmenuKeyboardAndLabelA11y(unittest.TestCase):
    """Static and Playwright regression tests for Export submenu keys and menu labels."""

    @classmethod
    def setUpClass(cls) -> None:
        from tests._ui_modules import read_all_ui_modules_source

        cls.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        cls.app_js = read_all_ui_modules_source()
        cls.helper_js = (UI_DIR / "keyboard_menu_helper.js").read_text(encoding="utf-8")
        cls.parsed = _ElementIdParser()
        cls.parsed.feed(cls.index_html)

    def test_export_submenu_keyboard_isolation_and_label_in_name_static(self) -> None:
        """WCAG 2.2 SC 2.1.1 & SC 2.5.3: Export submenu key isolation and menu labels."""
        trigger_fn = re.search(
            r"function handleTriggerKeydown\(e\)\s*\{(.*?)\n    \}",
            self.helper_js,
            re.S,
        )
        self.assertIsNotNone(trigger_fn, "handleTriggerKeydown missing")
        assert trigger_fn is not None
        self.assertGreaterEqual(
            trigger_fn.group(1).count("e.stopPropagation()"),
            2,
            "handleTriggerKeydown must call e.stopPropagation() on Arrow and Escape keys",
        )

        menu_fn = re.search(
            r"function handleMenuKeydown\(e\)\s*\{(.*?)\n    \}",
            self.helper_js,
            re.S,
        )
        self.assertIsNotNone(menu_fn, "handleMenuKeydown missing")
        assert menu_fn is not None
        self.assertGreaterEqual(
            menu_fn.group(1).count("e.stopPropagation()"),
            8,
            "handleMenuKeydown must call e.stopPropagation() on handled navigation/activation keys",
        )

        # Header Export submenu wired to HugurKeyboardMenu with closeOnTab: true
        export_block = re.search(
            r"// Header single-chat export dropdown(.*?)// Auto-collapse overlay drawer",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(export_block, "Header export dropdown block missing")
        assert export_block is not None
        self.assertIn(
            "window.HugurKeyboardMenu.createCompositeMenuController",
            export_block.group(1),
        )
        self.assertIn("closeOnTab: true", export_block.group(1))

        # handleExportMenuKeydown isolates ArrowDown, ArrowUp, Home, End, and Escape
        export_kd_fn = re.search(
            r"function handleExportMenuKeydown\(e, menuEl, triggerEl\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(export_kd_fn, "handleExportMenuKeydown missing")
        assert export_kd_fn is not None
        self.assertGreaterEqual(
            export_kd_fn.group(1).count("e.stopPropagation()"),
            5,
            "handleExportMenuKeydown must stop propagation on Escape/ArrowDown/ArrowUp/Home/End",
        )

        # #chat-tools-menu keydown handler ignores prevented events and Export submenu targets
        tools_menu_kd = re.search(
            r'menu\.addEventListener\("keydown",\s*\(e\)\s*=>\s*\{(.*?)\n    \}\);',
            self.app_js[self.app_js.index("function setupChatToolsMenu()") :],
            re.S,
        )
        self.assertIsNotNone(tools_menu_kd, "#chat-tools-menu keydown handler missing")
        assert tools_menu_kd is not None
        tools_kd_body = tools_menu_kd.group(1)
        self.assertIn("if (e.defaultPrevented) return;", tools_kd_body)
        self.assertIn('closest("#chat-header-export-menu")', tools_kd_body)
        self.assertNotIn(".chat-export-menu-item", tools_kd_body)

        # #branches-count-badge has aria-hidden="true"
        self.assertIn("branches-count-badge", self.parsed.elements_by_id)
        _, badge_attrs = self.parsed.elements_by_id["branches-count-badge"]
        self.assertEqual(badge_attrs.get("aria-hidden"), "true")

        # renderBranchesDrawer() sets aria-label starting with "Branches"
        self.assertIn(
            "`Branches ${count} (active: ${activeLabel})`",
            self.app_js,
        )
        self.assertIn('"Branches 0"', self.app_js)
        self.assertNotIn(
            '"Toggle conversation branches drawer (0 branches)"',
            self.app_js,
        )

        # .chat-export-menu-item buttons in index.html and openRowExportMenu omit truncated aria-label
        export_menu_html = re.search(
            r'<div[^>]*id="chat-header-export-menu"[^>]*>(.*?)</div>',
            self.index_html,
            re.S,
        )
        self.assertIsNotNone(export_menu_html, "#chat-header-export-menu missing")
        assert export_menu_html is not None
        self.assertNotIn("aria-label=", export_menu_html.group(1))
        self.assertIn("Export as Markdown (.md)", export_menu_html.group(1))
        self.assertIn("Export as JSON (.json)", export_menu_html.group(1))

        row_export_fn = re.search(
            r"function openRowExportMenu\([^)]*\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(row_export_fn, "openRowExportMenu missing")
        assert row_export_fn is not None
        self.assertNotIn('aria-label="Export as Markdown"', row_export_fn.group(1))
        self.assertNotIn('aria-label="Export as JSON"', row_export_fn.group(1))

    def test_browser_export_submenu_keyboard_navigation_and_label_in_name(self) -> None:
        """Playwright + axe-core verification of Export submenu keys and Label in Name."""

        class _QuietUIHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=str(UI_DIR), **kwargs)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path.startswith("/api/chat/sessions"):
                    return self._send_json(
                        {"success": True, "sessions": [], "folders": []}
                    )
                if self.path.startswith("/api/presets"):
                    return self._send_json({"success": True, "presets": []})
                if self.path.startswith("/api/prompts"):
                    return self._send_json({"success": True, "prompts": []})
                if self.path.startswith("/api/rag/collections"):
                    return self._send_json({"success": True, "collections": []})
                if self.path.startswith("/api/"):
                    return self._send_json({"success": True})
                return super().do_GET()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length > 0:
                    self.rfile.read(length)
                if self.path.startswith("/api/"):
                    return self._send_json({"success": True})
                self.send_response(404)
                self.end_headers()

        with managed_playwright_chromium() as browser:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietUIHandler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                bypass_csp=True,
            )
            try:
                page = context.new_page()
                page.add_init_script(
                    f"""
                    window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{port}';
                    try {{
                        localStorage.setItem('hugur_onboarding_done', '1');
                    }} catch (_) {{}}
                    """
                )
                page.goto(
                    f"http://127.0.0.1:{port}/index.html",
                    wait_until="load",
                    timeout=20000,
                )
                page.wait_for_selector("#btn-chat-tools", timeout=10000)
                page.evaluate(
                    """() => {
                        for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                            const el = document.getElementById(id);
                            if (el) {
                                el.classList.add('hidden');
                                el.style.display = 'none';
                            }
                        }
                    }"""
                )

                # Open #chat-tools-menu and focus #btn-export-current-chat
                page.click("#btn-chat-tools")
                page.wait_for_selector("#chat-tools-menu:not(.hidden)", timeout=5000)
                page.focus("#btn-export-current-chat")

                # ArrowDown on #btn-export-current-chat opens submenu and lands on Markdown (.md)
                page.keyboard.press("ArrowDown")
                page.wait_for_function(
                    "() => !document.getElementById('chat-header-export-menu')?.classList.contains('hidden') && document.activeElement?.getAttribute('data-export-format') === 'md'",
                    timeout=5000,
                )
                first_focus = page.evaluate(
                    """() => ({
                        expanded: document.getElementById('btn-export-current-chat')?.getAttribute('aria-expanded'),
                        submenuHidden: document.getElementById('chat-header-export-menu')?.classList.contains('hidden'),
                        activeFormat: document.activeElement?.getAttribute('data-export-format') || '',
                        activeText: (document.activeElement?.textContent || '').trim(),
                    })"""
                )
                self.assertEqual(first_focus["expanded"], "true", first_focus)
                self.assertFalse(first_focus["submenuHidden"], first_focus)
                self.assertEqual(first_focus["activeFormat"], "md", first_focus)
                self.assertEqual(
                    first_focus["activeText"],
                    "Export as Markdown (.md)",
                    first_focus,
                )

                # Second ArrowDown lands on JSON (.json)
                page.keyboard.press("ArrowDown")
                page.wait_for_function(
                    "() => document.activeElement?.getAttribute('data-export-format') === 'json'",
                    timeout=5000,
                )
                second_focus = page.evaluate(
                    """() => ({
                        activeFormat: document.activeElement?.getAttribute('data-export-format') || '',
                        activeText: (document.activeElement?.textContent || '').trim(),
                    })"""
                )
                self.assertEqual(second_focus["activeFormat"], "json", second_focus)
                self.assertEqual(
                    second_focus["activeText"], "Export as JSON (.json)", second_focus
                )

                # ArrowUp returns to Markdown (.md)
                page.keyboard.press("ArrowUp")
                page.wait_for_function(
                    "() => document.activeElement?.getAttribute('data-export-format') === 'md'",
                    timeout=5000,
                )
                self.assertEqual(
                    page.evaluate(
                        "() => document.activeElement?.getAttribute('data-export-format') || ''"
                    ),
                    "md",
                )

                # Escape closes only the Export submenu and restores focus to #btn-export-current-chat
                page.keyboard.press("Escape")
                page.wait_for_function(
                    "() => Boolean(document.getElementById('chat-header-export-menu')?.classList.contains('hidden')) && document.activeElement?.id === 'btn-export-current-chat'",
                    timeout=5000,
                )
                after_esc = page.evaluate(
                    """() => ({
                        toolsHidden: document.getElementById('chat-tools-menu')?.classList.contains('hidden'),
                        submenuHidden: document.getElementById('chat-header-export-menu')?.classList.contains('hidden'),
                        expanded: document.getElementById('btn-export-current-chat')?.getAttribute('aria-expanded'),
                        activeId: document.activeElement?.id || '',
                    })"""
                )
                self.assertFalse(after_esc["toolsHidden"], after_esc)
                self.assertTrue(after_esc["submenuHidden"], after_esc)
                self.assertEqual(after_esc["expanded"], "false", after_esc)
                self.assertEqual(
                    after_esc["activeId"], "btn-export-current-chat", after_esc
                )

                # Second Escape closes #chat-tools-menu and returns focus to #btn-chat-tools
                page.keyboard.press("Escape")
                page.wait_for_function(
                    "() => Boolean(document.getElementById('chat-tools-menu')?.classList.contains('hidden')) && document.activeElement?.id === 'btn-chat-tools'",
                    timeout=5000,
                )
                self.assertTrue(
                    page.evaluate(
                        "() => document.getElementById('chat-tools-menu')?.classList.contains('hidden')"
                    )
                )
                self.assertEqual(
                    page.evaluate("() => document.activeElement?.id || ''"),
                    "btn-chat-tools",
                )

                # Verify #btn-toggle-branches-drawer aria-label for 0 branches and custom active branch
                page.click("#btn-chat-tools")
                page.wait_for_selector("#chat-tools-menu:not(.hidden)", timeout=5000)
                page.focus("#btn-export-current-chat")
                page.keyboard.press("ArrowDown")
                page.wait_for_selector(
                    "#chat-header-export-menu:not(.hidden)", timeout=5000
                )

                label_states = page.evaluate(
                    """() => {
                        const btn = document.getElementById('btn-toggle-branches-drawer');
                        if (typeof renderBranchesDrawer === 'function') {
                            activeDagState.branches = [];
                            activeDagState.activeTopicId = null;
                            renderBranchesDrawer();
                        }
                        const zeroLabel = btn?.getAttribute('aria-label') || '';
                        if (typeof renderBranchesDrawer === 'function') {
                            activeDagState.branches = [
                                { topic_id: 'b1', label: 'Main Analysis', status: 'active' },
                                { topic_id: 'b2', label: 'Alt Path', status: 'idle' },
                            ];
                            activeDagState.activeTopicId = 'b1';
                            renderBranchesDrawer();
                        }
                        const activeLabel = btn?.getAttribute('aria-label') || '';
                        const exportItems = Array.from(
                            document.querySelectorAll('#chat-header-export-menu .chat-export-menu-item')
                        ).map((el) => ({
                            hasAriaLabel: el.hasAttribute('aria-label'),
                            text: (el.textContent || '').trim(),
                        }));
                        return { zeroLabel, activeLabel, exportItems };
                    }"""
                )
                self.assertEqual(label_states["zeroLabel"], "Branches 0", label_states)
                self.assertEqual(
                    label_states["activeLabel"],
                    "Branches 2 (active: Main Analysis)",
                    label_states,
                )
                self.assertEqual(
                    label_states["exportItems"],
                    [
                        {"hasAriaLabel": False, "text": "Export as Markdown (.md)"},
                        {"hasAriaLabel": False, "text": "Export as JSON (.json)"},
                    ],
                )

                # Run axe-core label-content-name-mismatch on #chat-tools-menu
                if AXE_JS.is_file():
                    page.add_script_tag(path=str(AXE_JS))
                    page.wait_for_function(
                        "() => typeof window.axe === 'object'", timeout=10000
                    )
                    violations_active = page.evaluate(
                        """async () => {
                            const menu = document.getElementById('chat-tools-menu');
                            const res = await window.axe.run(menu, {
                                runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                            });
                            return res.violations;
                        }"""
                    )
                    self.assertEqual(
                        violations_active,
                        [],
                        f"axe-core label-content-name-mismatch violations (active branch) in #chat-tools-menu: {violations_active}",
                    )
                    # Also verify zero-branch state passes axe-core
                    violations_zero = page.evaluate(
                        """async () => {
                            if (typeof renderBranchesDrawer === 'function') {
                                activeDagState.branches = [];
                                activeDagState.activeTopicId = null;
                                renderBranchesDrawer();
                            }
                            const menu = document.getElementById('chat-tools-menu');
                            const res = await window.axe.run(menu, {
                                runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                            });
                            return res.violations;
                        }"""
                    )
                    self.assertEqual(
                        violations_zero,
                        [],
                        f"axe-core label-content-name-mismatch violations (0 branches) in #chat-tools-menu: {violations_zero}",
                    )
                    # Negative control: mismatched aria-label must be caught by axe-core
                    neg_violations = page.evaluate(
                        """async () => {
                            const btn = document.createElement('button');
                            btn.id = 'test-export-neg-control';
                            btn.type = 'button';
                            btn.setAttribute('aria-label', 'Completely Unrelated Name');
                            btn.textContent = 'Visible Button Label';
                            document.getElementById('chat-tools-menu').appendChild(btn);
                            try {
                                const res = await window.axe.run(btn, {
                                    runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                                });
                                return res.violations;
                            } finally {
                                btn.remove();
                            }
                        }"""
                    )
                    self.assertTrue(
                        neg_violations,
                        "Negative control expected axe-core to flag mismatched aria-label",
                    )
                elif is_browser_tests_required():
                    self.fail(
                        f"Locked axe-core bundle not found at {AXE_JS}; run `npm ci --prefix tools/axe`."
                    )
            finally:
                context.close()
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
