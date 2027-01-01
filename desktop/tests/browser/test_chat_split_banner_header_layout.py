"""Browser regression tests for container-aware banner/header and split-view history auto-collapse.

Covers:
1. Opening #artifact-preview-drawer or #preset-editor-drawer at 1280x800 auto-collapses
   #chat-history-sidebar, keeps .chat-main-column >= 540px wide, keeps .zero-key-setup-banner
   under 180px tall with zero horizontal overflow, and produces zero bounding-box overlaps in
   .chat-header-bar and .zero-key-setup-banner.
2. Manually re-opening #chat-history-sidebar while #artifact-preview-drawer is open at 1280x800
   triggers @container (max-width: 640px) vertical stacking on .zero-key-setup-banner with
   wrapped action buttons, top-right pinned dismiss button inside the banner padding box,
   zero text/button overlap, zero dismiss overflow, and height < 180px; closing the drawer
   preserves the user's manual override.
3. At 1024x768 with no right drawer open, #btn-chat-header-tags switches to icon-only mode
   with preserved aria-label and title, >= 24px target size, and positive horizontal spacing
   (zero overlap) from #btn-chat-tools.
4. Closing the right drawer restores #chat-history-sidebar ONLY when RightDrawerCoordinator
   auto-collapsed it (negative control: if the user had collapsed History beforehand, closing
   the drawer leaves History collapsed).
5. Switching directly from #artifact-preview-drawer to #preset-editor-drawer preserves
   auto-collapse state and restores History once #preset-editor-drawer closes.
6. Fullscreen preview mode (.artifact-preview-drawer.fullscreen) and keyboard focus
   restoration remain intact.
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


class _SplitLayoutMockHandler(SimpleHTTPRequestHandler):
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
        path = self.path.split("?", 1)[0]
        if path == "/api/chat/sessions":
            return self._send_json({"success": True, "sessions": [], "folders": []})
        if path == "/api/presets":
            return self._send_json({"success": True, "presets": []})
        if path == "/api/prompts":
            return self._send_json({"success": True, "prompts": []})
        if path == "/api/rag/collections":
            return self._send_json({"success": True, "collections": []})
        if path == "/api/mcp/config_json":
            return self._send_json({"success": True, "servers": [], "config": {}})
        if path == "/api/models":
            return self._send_json({"success": True, "models": [], "installed": []})
        if path == "/api/system/preflight":
            return self._send_json(
                {
                    "success": True,
                    "ready": False,
                    "ollama_running": False,
                    "ollama_installed": False,
                    "internet_enabled": False,
                    "platform": "linux",
                }
            )
        if path.startswith("/api/"):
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


class TestChatSplitBannerHeaderLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sync_playwright = require_sync_playwright(
            skip_reason=PLAYWRIGHT_UNAVAILABLE_SKIP_REASON
        )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SplitLayoutMockHandler)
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

    def _open_page(
        self,
        width: int = 1280,
        height: int = 800,
        history_collapsed: bool = False,
        show_offline_banner: bool = True,
    ):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.add_init_script(
            f"""
            window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{self.port}';
            try {{
                localStorage.setItem('pai_theme', 'dark');
                localStorage.setItem('hugur_onboarding_done', '1');
                localStorage.setItem('pai_history_collapsed', {json.dumps("true" if history_collapsed else "false")});
            }} catch (_) {{}}
            """
        )
        page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_selector("#btn-chat-tools", timeout=10000)
        page.evaluate(
            """({ historyCollapsed, showBanner }) => {
                document.querySelectorAll('.modal-backdrop:not(.hidden)').forEach((el) => {
                    el.classList.add('hidden');
                });
                if (typeof window.setChatHistoryCollapsed === 'function') {
                    window.setChatHistoryCollapsed(historyCollapsed, { persist: false, restoreFocus: false });
                }
                if (showBanner) {
                    const banner = document.getElementById('zero-key-setup-banner');
                    const title = document.getElementById('zero-key-banner-title');
                    const sub = document.getElementById('zero-key-banner-subtitle');
                    const primary = document.getElementById('btn-banner-setup-local');
                    const secondary = document.getElementById('btn-banner-switch-provider');
                    if (banner) {
                        banner.classList.remove('hidden');
                        banner.classList.add('is-offline');
                    }
                    if (title) title.textContent = 'Offline Mode - Local Ollama Required (Linux)';
                    if (sub) sub.textContent = 'Local-only default is active. Install Ollama for Linux to chat privately offline, or opt in to Online Mode to use zero-key cloud providers.';
                    if (primary) primary.textContent = 'Install Ollama (Linux)';
                    if (secondary) secondary.textContent = 'Enable Online Cloud...';
                }
                const tagsBtn = document.getElementById('btn-chat-header-tags');
                if (tagsBtn) tagsBtn.classList.remove('hidden');
                if (typeof syncChatHeaderCompactMode === 'function') syncChatHeaderCompactMode();
            }""",
            {"historyCollapsed": history_collapsed, "showBanner": show_offline_banner},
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

    def _measure_layout(self, page) -> dict:
        return page.evaluate(
            """() => {
                const overlaps = (a, b) => !(
                    a.right <= b.left + 0.5 ||
                    b.right <= a.left + 0.5 ||
                    a.bottom <= b.top + 0.5 ||
                    b.bottom <= a.top + 0.5
                );
                const sidebar = document.getElementById('chat-history-sidebar');
                const mainCol = document.querySelector('.chat-main-column');
                const headerBar = document.querySelector('.chat-header-bar');
                const headerLeft = document.querySelector('.chat-header-left');
                const historyBtn = document.getElementById('btn-toggle-chat-history');
                const title = document.getElementById('current-chat-title');
                const tagsBtn = document.getElementById('btn-chat-header-tags');
                const tagsLabel = document.getElementById('chat-header-tags-label');
                const toolsBtn = document.getElementById('btn-chat-tools');
                const paramsBtn = document.getElementById('btn-toggle-params-inspector');
                const optionsBtn = document.getElementById('btn-chat-options');
                const banner = document.getElementById('zero-key-setup-banner');
                const bannerMain = banner ? banner.querySelector('.zero-key-banner-main') : null;
                const bannerCopy = banner ? banner.querySelector('.zero-key-banner-copy') : null;
                const bannerPrimary = document.getElementById('btn-banner-setup-local');
                const bannerSecondary = document.getElementById('btn-banner-switch-provider');
                const bannerDismiss = document.getElementById('btn-banner-dismiss');

                const r = (el) => (el ? el.getBoundingClientRect() : null);
                const bRect = r(banner);
                const copyRect = r(bannerCopy);
                const priRect = r(bannerPrimary);
                const secRect = r(bannerSecondary);
                const disRect = r(bannerDismiss);
                const leftRect = r(headerLeft);
                const tagsRect = r(tagsBtn);
                const toolsRect = r(toolsBtn);
                const histRect = r(historyBtn);
                const titleRect = r(title);
                const paramsRect = r(paramsBtn);
                const optsRect = r(optionsBtn);

                return {
                    historyCollapsed: Boolean(sidebar && sidebar.classList.contains('collapsed')),
                    historyAriaHidden: sidebar ? sidebar.getAttribute('aria-hidden') : '',
                    historyToggleExpanded: historyBtn ? historyBtn.getAttribute('aria-expanded') : '',
                    mainColWidth: mainCol ? mainCol.getBoundingClientRect().width : 0,
                    mainColContainerType: mainCol ? getComputedStyle(mainCol).containerType : '',
                    headerCompact: Boolean(headerBar && headerBar.classList.contains('is-compact')),
                    headerScrollOverflow: headerBar ? headerBar.scrollWidth - headerBar.clientWidth : 0,
                    headerLeftOverlapsTools: leftRect && toolsRect ? overlaps(leftRect, toolsRect) : false,
                    tagsOverlapsTools: tagsRect && toolsRect ? overlaps(tagsRect, toolsRect) : false,
                    tagsToToolsGap: tagsRect && toolsRect ? toolsRect.left - tagsRect.right : null,
                    titleOverlapsHistory: titleRect && histRect ? overlaps(titleRect, histRect) : false,
                    toolsOverlapsParams: toolsRect && paramsRect ? overlaps(toolsRect, paramsRect) : false,
                    paramsOverlapsOptions: paramsRect && optsRect ? overlaps(paramsRect, optsRect) : false,
                    tagsLabelDisplay: tagsLabel ? getComputedStyle(tagsLabel).display : '',
                    tagsAriaLabel: tagsBtn ? tagsBtn.getAttribute('aria-label') || '' : '',
                    tagsTitle: tagsBtn ? tagsBtn.getAttribute('title') || '' : '',
                    tagsWidth: tagsRect ? tagsRect.width : 0,
                    tagsHeight: tagsRect ? tagsRect.height : 0,
                    bannerHeight: bRect ? bRect.height : 0,
                    bannerScrollOverflow: banner ? banner.scrollWidth - banner.clientWidth : 0,
                    bannerFlexDirection: bannerMain ? getComputedStyle(bannerMain).flexDirection : '',
                    dismissPosition: bannerDismiss ? getComputedStyle(bannerDismiss).position : '',
                    dismissInsideBanner: Boolean(
                        bRect && disRect &&
                        disRect.left >= bRect.left - 0.5 &&
                        disRect.right <= bRect.right + 0.5 &&
                        disRect.top >= bRect.top - 0.5 &&
                        disRect.bottom <= bRect.bottom + 0.5
                    ),
                    primaryOverlapsSecondary: priRect && secRect ? overlaps(priRect, secRect) : false,
                    primaryOverlapsDismiss: priRect && disRect ? overlaps(priRect, disRect) : false,
                    secondaryOverlapsDismiss: secRect && disRect ? overlaps(secRect, disRect) : false,
                    copyOverlapsPrimary: copyRect && priRect ? overlaps(copyRect, priRect) : false,
                    copyOverlapsSecondary: copyRect && secRect ? overlaps(copyRect, secRect) : false,
                };
            }"""
        )

    def test_artifact_preview_and_preset_editor_auto_collapse_history_at_1280x800(
        self,
    ) -> None:
        page = self._open_page(1280, 800, history_collapsed=False)
        try:
            # Open Artifact Preview drawer
            page.evaluate("() => window.HugurArtifactPreviewHost.openDrawer()")
            page.wait_for_function(
                "() => document.getElementById('chat-history-sidebar')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            m = self._measure_layout(page)
            self.assertTrue(m["historyCollapsed"], m)
            self.assertEqual(m["historyAriaHidden"], "true", m)
            self.assertEqual(m["historyToggleExpanded"], "false", m)
            self.assertGreaterEqual(m["mainColWidth"], 540, m)
            self.assertEqual(m["mainColContainerType"], "inline-size", m)
            self.assertTrue(m["headerCompact"], m)
            self.assertLessEqual(m["headerScrollOverflow"], 0, m)
            self.assertFalse(m["headerLeftOverlapsTools"], m)
            self.assertFalse(m["tagsOverlapsTools"], m)
            self.assertFalse(m["titleOverlapsHistory"], m)
            self.assertFalse(m["toolsOverlapsParams"], m)
            self.assertFalse(m["paramsOverlapsOptions"], m)
            self.assertLess(m["bannerHeight"], 180, m)
            self.assertLessEqual(m["bannerScrollOverflow"], 0, m)
            self.assertTrue(m["dismissInsideBanner"], m)
            self.assertFalse(m["primaryOverlapsSecondary"], m)
            self.assertFalse(m["primaryOverlapsDismiss"], m)
            self.assertFalse(m["secondaryOverlapsDismiss"], m)
            self.assertFalse(m["copyOverlapsPrimary"], m)

            # Switch directly to Preset Editor drawer: History stays collapsed
            page.evaluate("() => openPresetEditorDrawer(null)")
            page.wait_for_function(
                "() => !document.getElementById('preset-editor-drawer')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            m_preset = self._measure_layout(page)
            self.assertTrue(m_preset["historyCollapsed"], m_preset)
            self.assertGreaterEqual(m_preset["mainColWidth"], 540, m_preset)
            self.assertLessEqual(m_preset["headerScrollOverflow"], 0, m_preset)
            self.assertFalse(m_preset["headerLeftOverlapsTools"], m_preset)
            self.assertLess(m_preset["bannerHeight"], 180, m_preset)
            self.assertTrue(m_preset["dismissInsideBanner"], m_preset)

            # Close Preset Editor drawer: History is restored because coordinator auto-collapsed it
            page.evaluate("() => closePresetEditorDrawer({ restoreFocus: true })")
            page.wait_for_function(
                "() => !document.getElementById('chat-history-sidebar')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            m_after = self._measure_layout(page)
            self.assertFalse(m_after["historyCollapsed"], m_after)
            self.assertEqual(m_after["historyToggleExpanded"], "true", m_after)
        finally:
            page.close()

    def test_manual_history_reopen_during_split_triggers_container_query_and_preserves_override(
        self,
    ) -> None:
        page = self._open_page(1280, 800, history_collapsed=False)
        try:
            page.evaluate("() => window.HugurArtifactPreviewHost.openDrawer()")
            page.wait_for_function(
                "() => document.getElementById('chat-history-sidebar')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            self.assertTrue(self._measure_layout(page)["historyCollapsed"])

            # User manually clicks History toggle to re-open History during split view
            page.click("#btn-toggle-chat-history")
            page.wait_for_function(
                "() => !document.getElementById('chat-history-sidebar')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            m = self._measure_layout(page)
            self.assertFalse(m["historyCollapsed"], m)
            self.assertEqual(m["bannerFlexDirection"], "column", m)
            self.assertEqual(m["dismissPosition"], "absolute", m)
            self.assertTrue(m["dismissInsideBanner"], m)
            self.assertLess(m["bannerHeight"], 180, m)
            self.assertLessEqual(m["bannerScrollOverflow"], 0, m)
            self.assertFalse(m["primaryOverlapsSecondary"], m)
            self.assertFalse(m["primaryOverlapsDismiss"], m)
            self.assertFalse(m["secondaryOverlapsDismiss"], m)
            self.assertFalse(m["copyOverlapsPrimary"], m)
            self.assertFalse(m["copyOverlapsSecondary"], m)
            self.assertFalse(m["headerLeftOverlapsTools"], m)

            # Closing Artifact Preview preserves the user's manual override (stays open)
            page.evaluate(
                "() => window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: true })"
            )
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            self.assertFalse(self._measure_layout(page)["historyCollapsed"])
        finally:
            page.close()

    def test_closing_drawer_does_not_force_open_precollapsed_history_negative_control(
        self,
    ) -> None:
        page = self._open_page(1280, 800, history_collapsed=True)
        try:
            self.assertTrue(self._measure_layout(page)["historyCollapsed"])

            page.evaluate("() => window.HugurArtifactPreviewHost.openDrawer()")
            page.wait_for_function(
                "() => !document.getElementById('artifact-preview-drawer')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            self.assertTrue(self._measure_layout(page)["historyCollapsed"])

            page.evaluate(
                "() => window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: true })"
            )
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            # Negative control: History was already collapsed beforehand so it MUST stay collapsed
            self.assertTrue(self._measure_layout(page)["historyCollapsed"])
        finally:
            page.close()

    def test_1024x768_compact_tags_button_has_positive_gap_and_accessible_name(
        self,
    ) -> None:
        page = self._open_page(1024, 768, history_collapsed=False)
        try:
            m = self._measure_layout(page)
            self.assertFalse(m["historyCollapsed"], m)
            self.assertTrue(m["headerCompact"], m)
            self.assertEqual(m["tagsLabelDisplay"], "none", m)
            self.assertTrue(m["tagsAriaLabel"].strip(), m)
            self.assertTrue(m["tagsTitle"].strip(), m)
            self.assertGreaterEqual(m["tagsWidth"], 24, m)
            self.assertGreaterEqual(m["tagsHeight"], 24, m)
            self.assertFalse(m["tagsOverlapsTools"], m)
            self.assertGreater(m["tagsToToolsGap"], 0, m)
            self.assertFalse(m["headerLeftOverlapsTools"], m)
            self.assertLessEqual(m["headerScrollOverflow"], 0, m)
        finally:
            page.close()

    def test_fullscreen_preview_and_focus_restoration_unchanged(self) -> None:
        page = self._open_page(1280, 800, history_collapsed=False)
        try:
            page.evaluate(
                """() => {
                    const trigger = document.getElementById('btn-chat-tools');
                    window.HugurArtifactPreviewHost.toggleDrawer(true, trigger);
                    window.HugurArtifactPreviewHost.setFullscreen(true);
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer')?.classList.contains('fullscreen')",
                timeout=5000,
            )
            self._settle_layout(page)
            is_fs = page.evaluate(
                "() => document.getElementById('artifact-preview-drawer').classList.contains('fullscreen')"
            )
            self.assertTrue(is_fs)

            page.evaluate("() => window.HugurArtifactPreviewHost.setFullscreen(false)")
            page.evaluate(
                "() => window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: true })"
            )
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer')?.classList.contains('collapsed') && !document.getElementById('chat-history-sidebar')?.classList.contains('collapsed')",
                timeout=5000,
            )
            self._settle_layout(page)
            state = page.evaluate(
                """() => ({
                    activeId: document.activeElement ? document.activeElement.id : '',
                    drawerCollapsed: document.getElementById('artifact-preview-drawer').classList.contains('collapsed'),
                    historyCollapsed: document.getElementById('chat-history-sidebar').classList.contains('collapsed'),
                })"""
            )
            self.assertTrue(state["drawerCollapsed"], state)
            self.assertFalse(state["historyCollapsed"], state)
            self.assertEqual(state["activeId"], "btn-chat-tools", state)
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
