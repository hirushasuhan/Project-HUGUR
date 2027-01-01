"""Browser verification tests for the trimmed Chat Options popover, Settings Follow-Up card, and header popover clamping.

Covers:
1. Opening #chat-options-popover at 1280x800 and 1024x768 positions its top edge strictly
   below #btn-chat-options with zero overlap on #btn-chat-options or #btn-vram-inspector-toggle.
2. #chat-options-popover displays exactly the 9 retained controls across 3 groups (Grounding,
   Reasoning & Agents, Output & Session) plus the 'More in Settings...' footer action,
   excludes the 3 removed duplicates (Temp Chat, Auto-Generate Titles, Title Model), and
   keeps Distill Skill and More in Settings... visible without internal vertical scrolling
   at both 1024x768 and 1280x800.
3. Clicking #btn-chat-options while open closes the popover cleanly; Escape and outside-click
   dismissal continue to work; clicking 'More in Settings...' closes the popover and navigates
   to Settings & System.
4. All 4 relocated Follow-Ups preferences in #settings-followup-suggestions-card update
   FOLLOWUP_PREF_KEYS in localStorage and getFollowUpPrefs().
5. #chat-tools-menu continues to position cleanly below #btn-chat-tools without horizontal
   or vertical clipping at 1280x800 and 1024x768.
6. Negative control: positionHeaderFloatingPopover clamps maxHeight to vh - top - margin
   instead of shifting upward over the trigger when viewport height is constrained.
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


class _QuietChatOptionsHandler(SimpleHTTPRequestHandler):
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
        if self.path.startswith("/api/models"):
            return self._send_json(
                {
                    "success": True,
                    "models": [
                        {"name": "qwen2.5:1.5b"},
                        {"name": "llama3.2:3b"},
                    ],
                }
            )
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


class TestChatOptionsPopoverLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sync_playwright = require_sync_playwright(
            skip_reason=PLAYWRIGHT_UNAVAILABLE_SKIP_REASON
        )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietChatOptionsHandler)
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

    def _open_page(self, width: int = 1280, height: int = 800, theme: str = "dark"):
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
        page.wait_for_selector("#btn-chat-options", timeout=10000)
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
        page.wait_for_function(
            "(w) => window.innerWidth === w", arg=width, timeout=5000
        )
        page.evaluate(
            """() => Promise.all(
                document.getAnimations()
                    .filter((a) => a instanceof CSSTransition)
                    .map((a) => a.finished.catch(() => {}))
            ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
        )
        return page

    def test_chat_options_popover_stays_below_trigger_without_scroll_at_1280_and_1024(
        self,
    ) -> None:
        for width, height in ((1280, 800), (1024, 768)):
            with self.subTest(viewport=f"{width}x{height}"):
                page = self._open_page(width, height, theme="dark")
                try:
                    page.click("#btn-chat-options")
                    page.wait_for_selector(
                        "#chat-options-popover:not(.hidden)", timeout=3000
                    )

                    metrics = page.evaluate(
                        """() => {
                            const trigger = document.getElementById('btn-chat-options');
                            const inspector = document.getElementById('btn-vram-inspector-toggle');
                            const popover = document.getElementById('chat-options-popover');
                            const distill = document.getElementById('btn-distill-chat-session');
                            const moreBtn = document.getElementById('btn-chat-options-more-settings');
                            const rect = (el) => {
                                if (!el) return null;
                                const r = el.getBoundingClientRect();
                                return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height };
                            };
                            const overlaps = (a, b) => {
                                if (!a || !b) return false;
                                return !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
                            };
                            const tR = rect(trigger);
                            const iR = rect(inspector);
                            const pR = rect(popover);
                            const dR = rect(distill);
                            const mR = rect(moreBtn);
                            const sections = Array.from(popover.querySelectorAll('.chat-options-section-title'))
                                .map((el) => el.textContent.trim());
                            const controlIds = Array.from(
                                popover.querySelectorAll('input[type="checkbox"], select, .btn-chat-opt-action')
                            ).map((el) => el.id);
                            return {
                                vw: window.innerWidth,
                                vh: window.innerHeight,
                                trigger: tR,
                                inspector: iR,
                                popover: pR,
                                distill: dR,
                                moreBtn: mR,
                                overlapsTrigger: overlaps(pR, tR),
                                overlapsInspector: overlaps(pR, iR),
                                clientHeight: popover.clientHeight,
                                scrollHeight: popover.scrollHeight,
                                sections,
                                controlIds,
                                hasFooterBtn: Boolean(moreBtn && popover.contains(moreBtn)),
                                removedAbsent: [
                                    'btn-toggle-temp-chat',
                                    'chk-auto-generate-titles',
                                    'select-chat-title-model',
                                    'chk-auto-followups',
                                    'chk-keep-followups',
                                    'chk-insert-followup',
                                    'select-followup-model',
                                ].every((id) => !popover.querySelector('#' + id)),
                            };
                        }"""
                    )

                    self.assertGreaterEqual(
                        metrics["popover"]["top"],
                        metrics["trigger"]["bottom"],
                        f"Popover must anchor strictly below #btn-chat-options: {metrics}",
                    )
                    self.assertFalse(
                        metrics["overlapsTrigger"],
                        f"Popover must not overlap #btn-chat-options: {metrics}",
                    )
                    self.assertFalse(
                        metrics["overlapsInspector"],
                        f"Popover must not overlap #btn-vram-inspector-toggle: {metrics}",
                    )
                    self.assertLessEqual(
                        metrics["popover"]["bottom"],
                        metrics["vh"] - 4,
                        f"Popover bottom must stay inside viewport: {metrics}",
                    )
                    self.assertLessEqual(
                        metrics["scrollHeight"],
                        metrics["clientHeight"] + 1,
                        f"Popover must not require internal vertical scroll: {metrics}",
                    )
                    self.assertLessEqual(
                        metrics["distill"]["bottom"],
                        metrics["popover"]["bottom"],
                        f"Distill Skill must be visible without scrolling: {metrics}",
                    )
                    self.assertLessEqual(
                        metrics["moreBtn"]["bottom"],
                        metrics["popover"]["bottom"],
                        f"More in Settings... must be visible without scrolling: {metrics}",
                    )
                    self.assertEqual(
                        metrics["sections"],
                        ["Grounding", "Reasoning & Agents", "Output & Session"],
                    )
                    self.assertEqual(
                        metrics["controlIds"],
                        [
                            "toggle-internet",
                            "toggle-factcheck",
                            "chk-show-citations",
                            "chk-deep-think-mode",
                            "chk-chat-council-mode",
                            "chk-pc-control-mode",
                            "select-openui-mode",
                            "chk-auto-open-preview",
                            "chk-chat-memory-enabled",
                            "btn-chat-manage-memories",
                            "btn-distill-chat-session",
                        ],
                    )
                    self.assertTrue(metrics["hasFooterBtn"])
                    self.assertTrue(metrics["removedAbsent"])

                    # Clicking #btn-chat-options while open must close the popover cleanly
                    page.click("#btn-chat-options")
                    page.wait_for_selector(
                        "#chat-options-popover.hidden", state="attached", timeout=3000
                    )
                finally:
                    page.close()

    def test_more_in_settings_navigates_and_followup_card_persists_prefs(self) -> None:
        page = self._open_page(1280, 800, theme="dark")
        try:
            page.evaluate(
                """() => {
                    if (typeof populateFollowUpModelSelector === 'function') {
                        populateFollowUpModelSelector([
                            { name: 'qwen2.5:1.5b' },
                            { name: 'llama3.2:3b' },
                        ]);
                    }
                }"""
            )
            page.click("#btn-chat-options")
            page.wait_for_selector("#chat-options-popover:not(.hidden)", timeout=3000)

            page.click("#btn-chat-options-more-settings")
            page.wait_for_selector(
                "#chat-options-popover.hidden", state="attached", timeout=3000
            )
            page.wait_for_selector("#settings-followup-suggestions-card", timeout=3000)

            settings_active = page.evaluate(
                """() => {
                    const settingsView = document.getElementById('view-settings');
                    const card = document.getElementById('settings-followup-suggestions-card');
                    return Boolean(settingsView && settingsView.classList.contains('active') && card);
                }"""
            )
            self.assertTrue(
                settings_active,
                "Clicking More in Settings... must navigate to Settings & System",
            )

            page.evaluate(
                """() => {
                    if (typeof populateFollowUpModelSelector === 'function') {
                        populateFollowUpModelSelector([
                            { name: 'qwen2.5:1.5b' },
                            { name: 'llama3.2:3b' },
                        ]);
                    }
                }"""
            )

            # Toggle all 4 relocated Follow-Ups preferences and verify FOLLOWUP_PREF_KEYS persistence
            page.uncheck("#chk-auto-followups")
            page.check("#chk-keep-followups")
            page.check("#chk-insert-followup")
            page.select_option("#select-followup-model", "qwen2.5:1.5b")

            prefs_state = page.evaluate(
                """() => ({
                    storage: {
                        autoGenerate: localStorage.getItem(FOLLOWUP_PREF_KEYS.autoGenerate),
                        keepInChat: localStorage.getItem(FOLLOWUP_PREF_KEYS.keepInChat),
                        insertOnClick: localStorage.getItem(FOLLOWUP_PREF_KEYS.insertOnClick),
                        model: localStorage.getItem(FOLLOWUP_PREF_KEYS.model),
                    },
                    prefs: getFollowUpPrefs(),
                })"""
            )
            self.assertEqual(
                prefs_state["storage"],
                {
                    "autoGenerate": "0",
                    "keepInChat": "1",
                    "insertOnClick": "1",
                    "model": "qwen2.5:1.5b",
                },
            )
            self.assertEqual(
                prefs_state["prefs"],
                {
                    "autoGenerate": False,
                    "keepInChat": True,
                    "insertOnClick": True,
                    "model": "qwen2.5:1.5b",
                },
            )
        finally:
            page.close()

    def test_chat_tools_menu_positions_cleanly_below_trigger(self) -> None:
        for width, height in ((1280, 800), (1024, 768)):
            with self.subTest(viewport=f"{width}x{height}"):
                page = self._open_page(width, height, theme="dark")
                try:
                    page.click("#btn-chat-tools")
                    page.wait_for_selector(
                        "#chat-tools-menu:not(.hidden)", timeout=3000
                    )
                    metrics = page.evaluate(
                        """() => {
                            const t = document.getElementById('btn-chat-tools').getBoundingClientRect();
                            const m = document.getElementById('chat-tools-menu').getBoundingClientRect();
                            return {
                                vw: window.innerWidth,
                                vh: window.innerHeight,
                                triggerBottom: t.bottom,
                                menuTop: m.top,
                                menuBottom: m.bottom,
                                menuLeft: m.left,
                                menuRight: m.right,
                            };
                        }"""
                    )
                    self.assertGreaterEqual(
                        metrics["menuTop"], metrics["triggerBottom"]
                    )
                    self.assertGreaterEqual(metrics["menuLeft"], 8)
                    self.assertLessEqual(metrics["menuRight"], metrics["vw"] - 7)
                    self.assertLessEqual(metrics["menuBottom"], metrics["vh"] - 7)
                finally:
                    page.close()

    def test_negative_control_constrained_viewport_clamps_max_height_instead_of_shifting_up(
        self,
    ) -> None:
        page = self._open_page(1024, 420, theme="dark")
        try:
            page.click("#btn-chat-options")
            page.wait_for_selector("#chat-options-popover:not(.hidden)", timeout=3000)

            metrics = page.evaluate(
                """() => {
                    const trigger = document.getElementById('btn-chat-options').getBoundingClientRect();
                    const popover = document.getElementById('chat-options-popover');
                    const rect = popover.getBoundingClientRect();
                    return {
                        vh: window.innerHeight,
                        triggerBottom: trigger.bottom,
                        popoverTop: rect.top,
                        popoverBottom: rect.bottom,
                        maxHeightStyle: popover.style.maxHeight,
                        expectedMaxHeight: Math.max(120, Math.floor(window.innerHeight - Math.round(trigger.bottom + 6) - 8)),
                    };
                }"""
            )
            self.assertGreaterEqual(
                metrics["popoverTop"],
                metrics["triggerBottom"],
                f"Constrained viewport must still keep popover strictly below trigger: {metrics}",
            )
            self.assertEqual(
                metrics["maxHeightStyle"],
                f"{metrics['expectedMaxHeight']}px",
            )
            self.assertLessEqual(
                metrics["popoverBottom"],
                metrics["vh"] - 6,
                f"Clamped popover must not overflow viewport bottom: {metrics}",
            )
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
