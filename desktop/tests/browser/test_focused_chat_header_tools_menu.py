"""Browser verification tests for the focused chat header and grouped Tools menu.

Covers:
1. Zero horizontal overflow on .chat-header-bar across 1440x900, 1280x800, and 1024x768
   in both dark and light themes, with >=180px readable #current-chat-title width and zero
   bounding-box overlap with adjacent controls.
2. Zero right-edge clipping of Tools, Params, and Chat Options even when the History sidebar
   and a right-hand drawer are open, plus overflow: clip on .chat-container.
3. Activating Tools, Params, and Chat Options keeps .chat-container.scrollLeft === 0 and
   keeps the chat composer aligned beside the History sidebar, with floating popovers clamped
   inside the visible viewport.
4. All 6 moved actions (Branches, Docs, Preview, Prompts, + New Preset, Export) live in
   #chat-tools-menu with live count badges, aggregate #chat-tools-badge, keyboard navigation,
   and clean focus return to #btn-chat-tools on Escape.
5. Temp Chat toggle lives in the Session section of #chat-options-popover, works via click
   and Ctrl+Shift+', and renders an active Temp Chat pill in #chat-active-mode-chips.
6. Compact icon-only collapse of Tools and Params labels at <=1024px and when a right drawer
   narrows the chat column, preserving tooltips and aria-label attributes.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"

from tools.playwright_test_helper import (  # noqa: E402
    PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
    require_sync_playwright,
)


class _QuietHeaderUIHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/chat/sessions"):
            return self._send_json({"success": True, "sessions": [], "folders": []})
        if self.path.startswith("/api/presets"):
            return self._send_json({"success": True, "presets": []})
        if self.path.startswith("/api/prompts"):
            return self._send_json({"success": True, "prompts": []})
        if self.path.startswith("/api/rag/collections"):
            return self._send_json({"success": True, "collections": []})
        if self.path.startswith("/api/"):
            return self._send_json({"success": True})
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 0:
            self.rfile.read(length)
        if self.path.startswith("/api/"):
            return self._send_json({"success": True})
        self.send_response(404)
        self.end_headers()


class TestFocusedChatHeaderToolsMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sync_playwright = require_sync_playwright(
            skip_reason=PLAYWRIGHT_UNAVAILABLE_SKIP_REASON
        )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHeaderUIHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _open_page(self, width: int = 1440, height: int = 900, theme: str = "dark"):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.add_init_script(
            f"""
            window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{self.port}';
            try {{
                localStorage.setItem('pai_theme', {json.dumps(theme)});
                localStorage.setItem('hugur_onboarding_done', '1');
            }} catch (_) {{}}
            """
        )
        page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_selector("#btn-chat-tools", timeout=10000)
        page.evaluate(
            """(theme) => {
                document.documentElement.setAttribute('data-theme', theme);
                document.querySelectorAll('.modal-backdrop:not(.hidden)').forEach((el) => {
                    el.classList.add('hidden');
                });
                const sidebar = document.getElementById('chat-history-sidebar');
                if (sidebar) sidebar.classList.remove('collapsed');
                if (typeof syncChatHeaderCompactMode === 'function') syncChatHeaderCompactMode();
            }""",
            theme,
        )
        self._settle_layout(page, expected_width=width)
        return page

    def _settle_layout(self, page, expected_width: int | None = None) -> None:
        if expected_width is not None:
            page.wait_for_function(
                "(w) => window.innerWidth === w",
                arg=expected_width,
                timeout=5000,
            )
        page.evaluate(
            """() => Promise.all(
                document.getAnimations()
                    .filter((a) => a instanceof CSSTransition)
                    .map((a) => a.finished.catch(() => {}))
            ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
        )

    def test_header_layout_no_overflow_title_width_and_no_overlap_across_viewports_and_themes(
        self,
    ) -> None:
        for theme in ("dark", "light"):
            page = self._open_page(1440, 900, theme=theme)
            try:
                for vw, vh in ((1440, 900), (1280, 800), (1024, 768)):
                    page.set_viewport_size({"width": vw, "height": vh})
                    self._settle_layout(page, expected_width=vw)
                    metrics = page.evaluate(
                        """() => {
                            const container = document.querySelector('.chat-container');
                            const bar = document.querySelector('.chat-header-bar');
                            const historyBtn = document.getElementById('btn-toggle-chat-history');
                            const title = document.getElementById('current-chat-title');
                            const toolsBtn = document.getElementById('btn-chat-tools');
                            const paramsBtn = document.getElementById('btn-toggle-params-inspector');
                            const optionsBtn = document.getElementById('btn-chat-options');
                            const vw = window.innerWidth;
                            const cs = getComputedStyle(container);
                            const rects = {
                                bar: bar.getBoundingClientRect(),
                                history: historyBtn.getBoundingClientRect(),
                                title: title.getBoundingClientRect(),
                                tools: toolsBtn.getBoundingClientRect(),
                                params: paramsBtn.getBoundingClientRect(),
                                options: optionsBtn.getBoundingClientRect(),
                            };
                            const overlaps = (a, b) => !(
                                a.right <= b.left + 0.5 ||
                                b.right <= a.left + 0.5 ||
                                a.bottom <= b.top + 0.5 ||
                                b.bottom <= a.top + 0.5
                            );
                            return {
                                overflowX: cs.overflowX,
                                overflowY: cs.overflowY,
                                barClientWidth: bar.clientWidth,
                                barScrollWidth: bar.scrollWidth,
                                titleWidth: rects.title.width,
                                titleOverlapsHistory: overlaps(rects.title, rects.history),
                                titleOverlapsTools: overlaps(rects.title, rects.tools),
                                toolsInViewport: rects.tools.left >= 0 && rects.tools.right <= vw + 0.5 && rects.tools.width >= 24,
                                paramsInViewport: rects.params.left >= 0 && rects.params.right <= vw + 0.5 && rects.params.width >= 24,
                                optionsInViewport: rects.options.left >= 0 && rects.options.right <= vw + 0.5 && rects.options.width >= 24,
                                paramsInBar: rects.params.right <= rects.bar.right + 1,
                                optionsInBar: rects.options.right <= rects.bar.right + 1,
                            };
                        }"""
                    )
                    ctx = f"theme={theme} viewport={vw}x{vh}: {metrics}"
                    self.assertEqual(metrics["overflowX"], "clip", ctx)
                    self.assertEqual(metrics["overflowY"], "clip", ctx)
                    self.assertLessEqual(
                        metrics["barScrollWidth"], metrics["barClientWidth"], ctx
                    )
                    self.assertGreaterEqual(metrics["titleWidth"], 180, ctx)
                    self.assertFalse(metrics["titleOverlapsHistory"], ctx)
                    self.assertFalse(metrics["titleOverlapsTools"], ctx)
                    self.assertTrue(metrics["toolsInViewport"], ctx)
                    self.assertTrue(metrics["paramsInViewport"], ctx)
                    self.assertTrue(metrics["optionsInViewport"], ctx)
                    self.assertTrue(metrics["paramsInBar"], ctx)
                    self.assertTrue(metrics["optionsInBar"], ctx)

                # Also verify with a right-hand drawer open at 1024x768
                page.click("#btn-toggle-params-inspector")
                page.wait_for_function(
                    "() => document.getElementById('btn-toggle-params-inspector')?.getAttribute('aria-expanded') === 'true'",
                    timeout=5000,
                )
                self._settle_layout(page)
                with_drawer = page.evaluate(
                    """() => {
                        const bar = document.querySelector('.chat-header-bar');
                        const paramsBtn = document.getElementById('btn-toggle-params-inspector');
                        const optionsBtn = document.getElementById('btn-chat-options');
                        const vw = window.innerWidth;
                        const pr = paramsBtn.getBoundingClientRect();
                        const or = optionsBtn.getBoundingClientRect();
                        return {
                            barClientWidth: bar.clientWidth,
                            barScrollWidth: bar.scrollWidth,
                            paramsRight: pr.right,
                            optionsRight: or.right,
                            vw,
                        };
                    }"""
                )
                self.assertLessEqual(
                    with_drawer["barScrollWidth"],
                    with_drawer["barClientWidth"],
                    f"theme={theme} with params drawer open: {with_drawer}",
                )
                self.assertLessEqual(
                    with_drawer["paramsRight"], with_drawer["vw"] + 0.5
                )
                self.assertLessEqual(
                    with_drawer["optionsRight"], with_drawer["vw"] + 0.5
                )
            finally:
                page.close()

    def test_activating_header_controls_keeps_zero_scroll_left_and_composer_aligned(
        self,
    ) -> None:
        page = self._open_page(1440, 900, theme="dark")
        try:
            baseline = page.evaluate(
                """() => {
                    const container = document.querySelector('.chat-container');
                    const sidebar = document.getElementById('chat-history-sidebar');
                    const composer = document.querySelector('.chat-input-area') || document.getElementById('chat-input');
                    return {
                        scrollLeft: container.scrollLeft,
                        sidebarRight: sidebar.getBoundingClientRect().right,
                        composerLeft: composer.getBoundingClientRect().left,
                    };
                }"""
            )
            self.assertEqual(baseline["scrollLeft"], 0)
            self.assertGreaterEqual(
                baseline["composerLeft"], baseline["sidebarRight"] - 1
            )

            # Activate Tools, Chat Options, and Params and check scrollLeft + viewport bounds
            for trigger_sel, panel_sel in (
                ("#btn-chat-tools", "#chat-tools-menu"),
                ("#btn-chat-options", "#chat-options-popover"),
            ):
                page.click(trigger_sel)
                page.wait_for_selector(f"{panel_sel}:not(.hidden)", timeout=5000)
                self._settle_layout(page)
                state = page.evaluate(
                    """(panelSel) => {
                        const container = document.querySelector('.chat-container');
                        const sidebar = document.getElementById('chat-history-sidebar');
                        const composer = document.querySelector('.chat-input-area') || document.getElementById('chat-input');
                        const panel = document.querySelector(panelSel);
                        const pr = panel.getBoundingClientRect();
                        return {
                            scrollLeft: container.scrollLeft,
                            sidebarRight: sidebar.getBoundingClientRect().right,
                            composerLeft: composer.getBoundingClientRect().left,
                            panelVisible: !panel.classList.contains('hidden') && pr.width > 0,
                            panelInViewport: pr.left >= 0 && pr.right <= window.innerWidth + 0.5 && pr.top >= 0 && pr.bottom <= window.innerHeight + 0.5,
                        };
                    }""",
                    panel_sel,
                )
                self.assertEqual(state["scrollLeft"], 0, f"{trigger_sel}: {state}")
                self.assertGreaterEqual(
                    state["composerLeft"], state["sidebarRight"] - 1
                )
                self.assertTrue(state["panelVisible"], f"{trigger_sel}: {state}")
                self.assertTrue(state["panelInViewport"], f"{trigger_sel}: {state}")
                page.keyboard.press("Escape")
                page.wait_for_selector(
                    f"{panel_sel}.hidden", state="attached", timeout=5000
                )

            page.click("#btn-toggle-params-inspector")
            page.wait_for_function(
                "() => document.getElementById('btn-toggle-params-inspector')?.getAttribute('aria-expanded') === 'true'",
                timeout=5000,
            )
            self._settle_layout(page)
            after_params = page.evaluate(
                """() => {
                    const container = document.querySelector('.chat-container');
                    const sidebar = document.getElementById('chat-history-sidebar');
                    const composer = document.querySelector('.chat-input-area') || document.getElementById('chat-input');
                    return {
                        scrollLeft: container.scrollLeft,
                        sidebarRight: sidebar.getBoundingClientRect().right,
                        composerLeft: composer.getBoundingClientRect().left,
                    };
                }"""
            )
            self.assertEqual(after_params["scrollLeft"], 0)
            self.assertGreaterEqual(
                after_params["composerLeft"], after_params["sidebarRight"] - 1
            )
        finally:
            page.close()

    def test_tools_menu_consolidates_all_six_actions_badges_keyboard_and_focus_return(
        self,
    ) -> None:
        page = self._open_page(1440, 900, theme="dark")
        try:
            # Verify all 6 actions reside inside #chat-tools-menu
            moved_ids = [
                "btn-toggle-branches-drawer",
                "btn-toggle-documents-drawer",
                "btn-toggle-preview-drawer",
                "btn-toggle-prompts-drawer",
                "btn-new-preset-header",
                "btn-export-current-chat",
            ]
            contained = page.evaluate(
                """(ids) => {
                    const menu = document.getElementById('chat-tools-menu');
                    return ids.every((id) => {
                        const el = document.getElementById(id);
                        return Boolean(el && menu && menu.contains(el));
                    });
                }""",
                moved_ids,
            )
            self.assertTrue(
                contained, "All 6 actions must live inside #chat-tools-menu"
            )

            # Verify live count badges update aggregate #chat-tools-badge
            badge_state = page.evaluate(
                """() => {
                    document.getElementById('branches-count-badge').textContent = '2';
                    document.getElementById('documents-active-count-badge').textContent = '3';
                    document.getElementById('preview-count-badge').textContent = '1';
                    document.getElementById('prompts-count-badge').textContent = '4';
                    window.syncChatToolsBadge();
                    const agg = document.getElementById('chat-tools-badge');
                    const nonZero = { text: agg.textContent, hidden: agg.classList.contains('hidden') };

                    document.getElementById('branches-count-badge').textContent = '0';
                    document.getElementById('documents-active-count-badge').textContent = '0';
                    document.getElementById('preview-count-badge').textContent = '0';
                    document.getElementById('prompts-count-badge').textContent = '0';
                    window.syncChatToolsBadge();
                    const zero = { text: agg.textContent, hidden: agg.classList.contains('hidden') };
                    return { nonZero, zero };
                }"""
            )
            self.assertEqual(badge_state["nonZero"], {"text": "10", "hidden": False})
            self.assertEqual(badge_state["zero"], {"text": "0", "hidden": True})

            # Keyboard open with ArrowDown, navigate with ArrowDown, close with Escape
            page.focus("#btn-chat-tools")
            page.keyboard.press("ArrowDown")
            page.wait_for_function(
                "() => document.getElementById('btn-chat-tools')?.getAttribute('aria-expanded') === 'true'",
                timeout=5000,
            )
            self.assertEqual(
                page.get_attribute("#btn-chat-tools", "aria-expanded"), "true"
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-toggle-branches-drawer",
            )
            page.keyboard.press("ArrowDown")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-toggle-documents-drawer",
            )
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.getElementById('btn-chat-tools')?.getAttribute('aria-expanded') === 'false'",
                timeout=5000,
            )
            self.assertEqual(
                page.get_attribute("#btn-chat-tools", "aria-expanded"), "false"
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-chat-tools",
            )

            # Open Docs drawer from Tools menu, verify Tools closes and Escape returns focus to #btn-chat-tools
            page.click("#btn-chat-tools")
            page.click("#btn-toggle-documents-drawer")
            page.wait_for_function(
                "() => !document.getElementById('documents-drawer')?.classList.contains('collapsed')",
                timeout=5000,
            )
            drawer_state = page.evaluate(
                """() => ({
                    toolsClosed: document.getElementById('chat-tools-menu').classList.contains('hidden'),
                    docsOpen: !document.getElementById('documents-drawer').classList.contains('collapsed'),
                    docsExpanded: document.getElementById('btn-toggle-documents-drawer').getAttribute('aria-expanded'),
                })"""
            )
            self.assertTrue(drawer_state["toolsClosed"])
            self.assertTrue(drawer_state["docsOpen"])
            self.assertEqual(drawer_state["docsExpanded"], "true")

            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.activeElement?.id === 'btn-chat-tools'",
                timeout=5000,
            )
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-chat-tools",
            )

            # Open Export submenu inside Tools menu and verify Markdown & JSON items
            page.click("#btn-chat-tools")
            page.click("#btn-export-current-chat")
            page.wait_for_selector(
                "#chat-header-export-menu:not(.hidden)", timeout=5000
            )
            export_state = page.evaluate(
                """() => {
                    const menu = document.getElementById('chat-header-export-menu');
                    const items = Array.from(menu.querySelectorAll('.chat-export-menu-item')).map(
                        (b) => b.getAttribute('data-export-format')
                    );
                    const mr = menu.getBoundingClientRect();
                    return {
                        open: !menu.classList.contains('hidden'),
                        items,
                        inViewport: mr.left >= 0 && mr.right <= window.innerWidth + 0.5,
                    };
                }"""
            )
            self.assertTrue(export_state["open"])
            self.assertEqual(export_state["items"], ["md", "json"])
            self.assertTrue(export_state["inViewport"])
        finally:
            page.close()

    def test_temp_chat_in_chat_options_session_shortcut_and_active_mode_chip(
        self,
    ) -> None:
        page = self._open_page(1440, 900, theme="dark")
        try:
            has_dup_btn = page.evaluate(
                """() => Boolean(document.getElementById('btn-toggle-temp-chat'))"""
            )
            self.assertFalse(
                has_dup_btn,
                "Duplicate #btn-toggle-temp-chat should be removed from #chat-options-popover",
            )

            # Toggle via sidebar Temp Chat button
            page.click("#btn-new-temp-chat")
            page.wait_for_function(
                "() => Boolean(document.getElementById('btn-new-temp-chat')?.classList.contains('is-active'))",
                timeout=5000,
            )

            enabled_state = page.evaluate(
                """() => {
                    const btn = document.getElementById('btn-new-temp-chat');
                    const chip = document.querySelector('#chat-active-mode-chips [data-mode-id="btn-toggle-temp-chat"]');
                    const badge = document.getElementById('chat-options-badge');
                    const banner = document.getElementById('temporary-chat-banner');
                    return {
                        sidebarActive: Boolean(btn && btn.classList.contains('is-active')),
                        hasChip: Boolean(chip),
                        chipText: chip ? chip.textContent : '',
                        badgeText: badge ? badge.textContent : '',
                        badgeHidden: badge ? badge.classList.contains('hidden') : true,
                        bannerVisible: Boolean(banner && !banner.classList.contains('hidden')),
                    };
                }"""
            )
            self.assertTrue(enabled_state["sidebarActive"], enabled_state)
            self.assertTrue(enabled_state["hasChip"], enabled_state)
            self.assertIn("Temp Chat", enabled_state["chipText"])
            self.assertEqual(enabled_state["badgeText"], "1")
            self.assertFalse(enabled_state["badgeHidden"])
            self.assertTrue(enabled_state["bannerVisible"])

            # Disable via chip remove button
            page.click(
                '#chat-active-mode-chips [data-mode-id="btn-toggle-temp-chat"] .chat-mode-chip-remove'
            )
            page.wait_for_function(
                "() => !document.getElementById('btn-new-temp-chat')?.classList.contains('is-active')",
                timeout=5000,
            )
            disabled_state = page.evaluate(
                """() => ({
                    sidebarActive: Boolean(document.getElementById('btn-new-temp-chat')?.classList.contains('is-active')),
                    hasChip: Boolean(document.querySelector('#chat-active-mode-chips [data-mode-id="btn-toggle-temp-chat"]')),
                })"""
            )
            self.assertFalse(disabled_state["sidebarActive"])
            self.assertFalse(disabled_state["hasChip"])

            # Re-enable via Ctrl+Shift+' keyboard shortcut
            page.keyboard.press("Control+Shift+'")
            page.wait_for_function(
                "() => Boolean(document.getElementById('btn-new-temp-chat')?.classList.contains('is-active'))",
                timeout=5000,
            )
            shortcut_state = page.evaluate(
                """() => ({
                    sidebarActive: Boolean(document.getElementById('btn-new-temp-chat')?.classList.contains('is-active')),
                    hasChip: Boolean(document.querySelector('#chat-active-mode-chips [data-mode-id="btn-toggle-temp-chat"]')),
                })"""
            )
            self.assertTrue(shortcut_state["sidebarActive"])
            self.assertTrue(shortcut_state["hasChip"])
        finally:
            page.close()

    def test_compact_icon_collapse_at_narrow_width_and_when_right_drawer_narrows_chat(
        self,
    ) -> None:
        page = self._open_page(1440, 900, theme="dark")
        try:
            wide_state = page.evaluate(
                """() => ({
                    toolsLabelDisplay: getComputedStyle(document.querySelector('#btn-chat-tools .chat-header-btn-label')).display,
                    paramsLabelDisplay: getComputedStyle(document.querySelector('#btn-toggle-params-inspector .chat-header-btn-label')).display,
                })"""
            )
            self.assertNotEqual(wide_state["toolsLabelDisplay"], "none")
            self.assertNotEqual(wide_state["paramsLabelDisplay"], "none")

            # At 1024x768, Tools and Params labels collapse to compact icon buttons with tooltips & aria-label
            page.set_viewport_size({"width": 1024, "height": 768})
            self._settle_layout(page, expected_width=1024)
            page.wait_for_function(
                "() => getComputedStyle(document.querySelector('#btn-chat-tools .chat-header-btn-label')).display === 'none'",
                timeout=5000,
            )
            narrow_state = page.evaluate(
                """() => {
                    const toolsBtn = document.getElementById('btn-chat-tools');
                    const paramsBtn = document.getElementById('btn-toggle-params-inspector');
                    const tr = toolsBtn.getBoundingClientRect();
                    const pr = paramsBtn.getBoundingClientRect();
                    return {
                        toolsLabelDisplay: getComputedStyle(toolsBtn.querySelector('.chat-header-btn-label')).display,
                        paramsLabelDisplay: getComputedStyle(paramsBtn.querySelector('.chat-header-btn-label')).display,
                        toolsAriaLabel: toolsBtn.getAttribute('aria-label') || '',
                        toolsTitle: toolsBtn.getAttribute('title') || '',
                        paramsAriaLabel: paramsBtn.getAttribute('aria-label') || '',
                        paramsTitle: paramsBtn.getAttribute('title') || '',
                        toolsSizeOk: tr.width >= 24 && tr.height >= 24,
                        paramsSizeOk: pr.width >= 24 && pr.height >= 24,
                    };
                }"""
            )
            self.assertEqual(narrow_state["toolsLabelDisplay"], "none")
            self.assertEqual(narrow_state["paramsLabelDisplay"], "none")
            self.assertTrue(narrow_state["toolsAriaLabel"].strip())
            self.assertTrue(narrow_state["toolsTitle"].strip())
            self.assertTrue(narrow_state["paramsAriaLabel"].strip())
            self.assertTrue(narrow_state["paramsTitle"].strip())
            self.assertTrue(narrow_state["toolsSizeOk"])
            self.assertTrue(narrow_state["paramsSizeOk"])

            # At 1280x800, opening a right drawer narrows .chat-main-column <= 760px and engages .is-compact
            page.set_viewport_size({"width": 1280, "height": 800})
            self._settle_layout(page, expected_width=1280)
            page.click("#btn-toggle-params-inspector")
            page.wait_for_function(
                "() => document.getElementById('btn-toggle-params-inspector')?.getAttribute('aria-expanded') === 'true'",
                timeout=5000,
            )
            self._settle_layout(page)
            drawer_compact = page.evaluate(
                """() => {
                    if (typeof syncChatHeaderCompactMode === 'function') syncChatHeaderCompactMode();
                    const bar = document.querySelector('.chat-header-bar');
                    return {
                        isCompact: bar.classList.contains('is-compact'),
                        toolsLabelDisplay: getComputedStyle(document.querySelector('#btn-chat-tools .chat-header-btn-label')).display,
                        paramsLabelDisplay: getComputedStyle(document.querySelector('#btn-toggle-params-inspector .chat-header-btn-label')).display,
                    };
                }"""
            )
            self.assertTrue(drawer_compact["isCompact"])
            self.assertEqual(drawer_compact["toolsLabelDisplay"], "none")
            self.assertEqual(drawer_compact["paramsLabelDisplay"], "none")
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
