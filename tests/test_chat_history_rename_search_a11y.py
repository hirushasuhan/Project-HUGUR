"""Automated DOM and live Chromium accessibility tests for chat title, rename focus, and search status.

Verifies:
1. WCAG 2.2 SC 2.5.3 (Label in Name):
   - `#current-chat-title` has no static `aria-label` overriding its visible title text.
   - `#current-chat-title` references `#current-chat-title-hint` via `aria-describedby`,
     where `#current-chat-title-hint` uses `.sr-only`.
2. WCAG 2.2 SC 2.4.3 (Focus Order):
   - Header title inline rename restores focus to `#current-chat-title` on `Enter` and
     `Escape`, and does not steal focus on `blur`.
   - Sidebar inline rename restores focus to the originating control (`.btn-rename-session`
     or `.chat-history-select-btn`) on the re-rendered `.chat-history-item[data-session-id]`
     on `Enter` and `Escape`, does not steal focus on `blur`, and falls back to
     `#chat-history-search` or `#btn-new-chat` when the renamed item is filtered out.
3. WCAG 2.2 SC 4.1.3 (Status Messages):
   - `#chat-history-search` input and clearing announce filtered counts and empty states
     via `window.HugurA11y.announceStatus` into the polite `role="status"` live region,
     while background `renderChatHistorySidebar()` calls remain silent.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
STYLE_CSS = UI_DIR / "style.css"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _ChatTitleHtmlInspector(HTMLParser):
    """Parses `#chat-session-indicator`, `#current-chat-title`, and `#current-chat-title-hint`."""

    def __init__(self) -> None:
        super().__init__()
        self.title_attrs: dict[str, str] | None = None
        self.hint_attrs: dict[str, str] | None = None
        self.hint_text: str = ""
        self._in_indicator = False
        self._indicator_depth = 0
        self._in_hint = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        if not self._in_indicator:
            if attr_map.get("id") == "chat-session-indicator":
                self._in_indicator = True
                self._indicator_depth = 1
            return

        self._indicator_depth += 1
        elem_id = attr_map.get("id")
        if elem_id == "current-chat-title":
            self.title_attrs = attr_map
        elif elem_id == "current-chat-title-hint":
            self.hint_attrs = attr_map
            self._in_hint = True

    def handle_data(self, data: str) -> None:
        if self._in_hint:
            self.hint_text += data

    def handle_endtag(self, tag: str) -> None:
        if self._in_hint:
            self._in_hint = False
        if self._in_indicator:
            self._indicator_depth -= 1
            if self._indicator_depth == 0:
                self._in_indicator = False


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static assets and mocks `/api/*` endpoints."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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


def assert_chat_rename_search_a11y_contract(snapshot: dict[str, Any]) -> None:
    """Validate accessibility invariants for chat title, rename focus, and search status.

    Raises `AssertionError` if any required invariant is violated so negative-control
    tests can prove this check fails closed on unprotected states.
    """
    if snapshot.get("title_has_aria_label"):
        raise AssertionError(
            "#current-chat-title must not set static aria-label overriding visible text."
        )
    if snapshot.get("title_described_by") != "current-chat-title-hint":
        raise AssertionError(
            f"#current-chat-title aria-describedby mismatch: {snapshot.get('title_described_by')!r}"
        )
    if snapshot.get("header_enter_active_id") != "current-chat-title":
        raise AssertionError(
            f"Header rename Enter dropped focus to {snapshot.get('header_enter_active_id')!r}."
        )
    if snapshot.get("header_blur_active_id") == "current-chat-title":
        raise AssertionError(
            "Header rename blur unexpectedly stole focus back to #current-chat-title."
        )
    if snapshot.get("sidebar_enter_active_tag") == "BODY":
        raise AssertionError("Sidebar rename Enter dropped focus to document.body.")
    if snapshot.get("sidebar_escape_active_tag") == "BODY":
        raise AssertionError("Sidebar rename Escape dropped focus to document.body.")
    if not snapshot.get("search_status_announced"):
        raise AssertionError(
            "Chat history search did not announce status via live region."
        )


class TestChatTitleRenameSearchStatic(unittest.TestCase):
    """Static HTML and CSS invariants for `#current-chat-title` and `.sr-only`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        css_files = [STYLE_CSS, *sorted((UI_DIR / "styles").glob("*.css"))]
        cls.css_text = "\n".join(p.read_text(encoding="utf-8") for p in css_files)
        cls.inspector = _ChatTitleHtmlInspector()
        cls.inspector.feed(cls.html_text)

    def test_current_chat_title_uses_visible_text_and_sr_only_describedby(self) -> None:
        self.assertIsNotNone(
            self.inspector.title_attrs,
            "#current-chat-title not found inside #chat-session-indicator",
        )
        assert self.inspector.title_attrs is not None
        self.assertEqual(self.inspector.title_attrs.get("role"), "button")
        self.assertEqual(self.inspector.title_attrs.get("tabindex"), "0")
        self.assertNotIn(
            "aria-label",
            self.inspector.title_attrs,
            "#current-chat-title must not override visible text with static aria-label",
        )
        self.assertEqual(
            self.inspector.title_attrs.get("aria-describedby"),
            "current-chat-title-hint",
        )

        self.assertIsNotNone(
            self.inspector.hint_attrs,
            "#current-chat-title-hint not found inside #chat-session-indicator",
        )
        assert self.inspector.hint_attrs is not None
        classes = set(self.inspector.hint_attrs.get("class", "").split())
        self.assertIn("sr-only", classes)
        self.assertTrue(
            self.inspector.hint_text.strip(),
            "#current-chat-title-hint must contain descriptive text",
        )

    def test_sr_only_utility_class_present_in_css(self) -> None:
        self.assertIn(".sr-only", self.css_text)

    def test_contract_helper_negative_controls(self) -> None:
        valid = {
            "title_has_aria_label": False,
            "title_described_by": "current-chat-title-hint",
            "header_enter_active_id": "current-chat-title",
            "header_blur_active_id": "btn-new-chat",
            "sidebar_enter_active_tag": "BUTTON",
            "sidebar_escape_active_tag": "BUTTON",
            "search_status_announced": True,
        }
        assert_chat_rename_search_a11y_contract(valid)

        for key, bad_value in (
            ("title_has_aria_label", True),
            ("title_described_by", None),
            ("header_enter_active_id", "BODY"),
            ("header_blur_active_id", "current-chat-title"),
            ("sidebar_enter_active_tag", "BODY"),
            ("sidebar_escape_active_tag", "BODY"),
            ("search_status_announced", False),
        ):
            broken = dict(valid)
            broken[key] = bad_value
            with self.assertRaises(AssertionError):
                assert_chat_rename_search_a11y_contract(broken)


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser behavioral checks",
)
class TestChatTitleRenameSearchBehavior(unittest.TestCase):
    """Live headless Chromium accessibility tests for chat title, rename focus, and search status."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    port: int
    pw: Any
    browser: Any
    page: Any

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 860})
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html", wait_until="domcontentloaded"
        )
        cls.page.wait_for_function(
            "() => typeof renderChatHistorySidebar === 'function' && Boolean(window.HugurA11y)",
            timeout=15000,
        )
        cls.page.evaluate(
            """() => {
                const ov = document.getElementById('startup-resource-overlay');
                if (ov) ov.style.display = 'none';
                window.__HUGUR_API_BASE__ = window.location.origin;
            }"""
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "browser", None):
            cls.browser.close()
        if getattr(cls, "pw", None):
            cls.pw.stop()
        if getattr(cls, "server", None):
            cls.server.shutdown()
            cls.server.server_close()

    def _seed_sessions(
        self,
        sessions: list[dict[str, Any]] | None = None,
        active_id: str = "sess_alpha",
    ) -> None:
        if sessions is None:
            sessions = [
                {
                    "id": "sess_alpha",
                    "title": "Alpha Architecture",
                    "createdAt": "2026-12-20T10:00:00.000Z",
                    "updatedAt": "2026-12-20T12:00:00.000Z",
                    "pinned": False,
                    "titleEdited": True,
                    "messages": [],
                    "_messagesLoaded": True,
                },
                {
                    "id": "sess_plan_one",
                    "title": "Release Plan Q1",
                    "createdAt": "2026-12-20T09:00:00.000Z",
                    "updatedAt": "2026-12-20T11:00:00.000Z",
                    "pinned": False,
                    "titleEdited": True,
                    "messages": [],
                    "_messagesLoaded": True,
                },
                {
                    "id": "sess_plan_two",
                    "title": "Migration Plan Q2",
                    "createdAt": "2026-12-20T08:00:00.000Z",
                    "updatedAt": "2026-12-20T10:00:00.000Z",
                    "pinned": False,
                    "titleEdited": True,
                    "messages": [],
                    "_messagesLoaded": True,
                },
            ]
        self.page.evaluate(
            """([sessions, activeId]) => {
                editingSessionId = null;
                if (typeof editingSessionReturnSelector !== 'undefined') {
                    editingSessionReturnSelector = null;
                }
                chatHistorySearchQuery = '';
                const search = document.getElementById('chat-history-search');
                if (search) search.value = '';
                const clearBtn = document.getElementById('btn-clear-chat-search');
                if (clearBtn) clearBtn.classList.add('hidden');
                const sidebar = document.getElementById('chat-history-sidebar');
                if (sidebar) sidebar.classList.remove('collapsed');

                chatSessions = sessions;
                activeSessionId = activeId;
                const active = chatSessions.find((s) => s.id === activeId) || chatSessions[0];
                const titleEl = document.getElementById('current-chat-title');
                if (titleEl && active) {
                    titleEl.classList.remove('hidden');
                    titleEl.textContent = active.title;
                }
                const strayInput = document.querySelector('.current-chat-title-input');
                if (strayInput) strayInput.remove();
                renderChatHistorySidebar();
            }""",
            [sessions, active_id],
        )

    def test_temporary_chat_stays_out_of_saved_sidebar_drafts_and_indexeddb(
        self,
    ) -> None:
        """An explicit save attempt must not persist an ephemeral session."""
        self._seed_sessions()
        result = self.page.evaluate(
            """async () => {
                createNewChatSession(true, { ephemeral: true });
                const tempId = activeSessionId;
                const temp = chatSessions.find((session) => session.id === tempId);
                setChatDraft(tempId, 'temporary negative-control text');
                await saveChatSessions(tempId, { immediate: true });
                await chatHistoryStore.flushDirty();
                const db = await chatHistoryStore.openDb();
                const stored = await new Promise((resolve, reject) => {
                    const tx = db.transaction(['session_meta', 'session_messages'], 'readonly');
                    const meta = tx.objectStore('session_meta').get(tempId);
                    const messages = tx.objectStore('session_messages').get(tempId);
                    tx.oncomplete = () => resolve({ meta: meta.result, messages: messages.result });
                    tx.onerror = () => reject(tx.error);
                });
                renderChatHistorySidebar();
                return {
                    ephemeral: Boolean(temp && temp.ephemeral),
                    bannerVisible: !document.getElementById('temporary-chat-banner').classList.contains('hidden'),
                    sidebarHasTemp: Boolean(document.querySelector('.chat-history-item[data-id="' + tempId + '"]')),
                    draftHasTemp: Object.prototype.hasOwnProperty.call(chatDrafts, tempId),
                    localStorageHasTemp: Object.values(localStorage).some((value) => String(value).includes(tempId)),
                    metaStored: Boolean(stored.meta),
                    messagesStored: Boolean(stored.messages),
                };
            }"""
        )
        self.assertTrue(result["ephemeral"])
        self.assertTrue(result["bannerVisible"])
        self.assertFalse(result["sidebarHasTemp"])
        self.assertFalse(result["draftHasTemp"])
        self.assertFalse(result["localStorageHasTemp"])
        self.assertFalse(result["metaStored"])
        self.assertFalse(result["messagesStored"])

    def test_current_chat_title_accessible_name_matches_visible_text(self) -> None:
        self._seed_sessions()
        info = self.page.evaluate(
            """() => {
                const el = document.getElementById('current-chat-title');
                const hintId = el?.getAttribute('aria-describedby') || '';
                const hintEl = hintId ? document.getElementById(hintId) : null;
                const hintRect = hintEl ? hintEl.getBoundingClientRect() : null;
                return {
                    hasAriaLabel: el?.hasAttribute('aria-label'),
                    text: el?.textContent?.trim(),
                    describedBy: hintId,
                    hintText: hintEl?.textContent?.trim(),
                    hintWidth: hintRect ? hintRect.width : null,
                    hintHeight: hintRect ? hintRect.height : null,
                };
            }"""
        )
        self.assertFalse(info["hasAriaLabel"])
        self.assertEqual(info["text"], "Alpha Architecture")
        self.assertEqual(info["describedBy"], "current-chat-title-hint")
        self.assertTrue(info["hintText"])
        self.assertLessEqual(info["hintWidth"], 1.5)
        self.assertLessEqual(info["hintHeight"], 1.5)

        # Rename via header and confirm visible text stays aligned without aria-label
        self.page.focus("#current-chat-title")
        self.page.keyboard.press("Enter")
        self.page.keyboard.type("Beta Roadmap")
        self.page.keyboard.press("Enter")

        after = self.page.evaluate(
            """() => {
                const el = document.getElementById('current-chat-title');
                return {
                    hasAriaLabel: el?.hasAttribute('aria-label'),
                    text: el?.textContent?.trim(),
                    activeId: document.activeElement?.id || null,
                };
            }"""
        )
        self.assertFalse(after["hasAriaLabel"])
        self.assertEqual(after["text"], "Beta Roadmap")
        self.assertEqual(after["activeId"], "current-chat-title")

    def test_header_inline_rename_focus_enter_escape_and_blur(self) -> None:
        self._seed_sessions()

        # 1. Enter commits and restores focus to #current-chat-title
        self.page.focus("#current-chat-title")
        self.page.keyboard.press("Enter")
        self.page.keyboard.type("Header Enter Title")
        self.page.keyboard.press("Enter")
        after_enter = self.page.evaluate(
            """() => ({
                title: document.getElementById('current-chat-title')?.textContent?.trim(),
                activeId: document.activeElement?.id || null,
                activeTag: document.activeElement?.tagName || null,
            })"""
        )
        self.assertEqual(after_enter["title"], "Header Enter Title")
        self.assertEqual(after_enter["activeId"], "current-chat-title")

        # 2. Escape cancels and restores focus to #current-chat-title
        self.page.keyboard.press("Enter")
        self.page.keyboard.type("Discarded Draft")
        self.page.keyboard.press("Escape")
        after_escape = self.page.evaluate(
            """() => ({
                title: document.getElementById('current-chat-title')?.textContent?.trim(),
                activeId: document.activeElement?.id || null,
            })"""
        )
        self.assertEqual(after_escape["title"], "Header Enter Title")
        self.assertEqual(after_escape["activeId"], "current-chat-title")

        # 3. Blur commits without stealing focus from the newly focused control
        self.page.keyboard.press("Enter")
        self.page.keyboard.type("Header Blur Title")
        self.page.evaluate("() => document.getElementById('btn-new-chat').focus()")
        after_blur = self.page.evaluate(
            """() => ({
                title: document.getElementById('current-chat-title')?.textContent?.trim(),
                activeId: document.activeElement?.id || null,
            })"""
        )
        self.assertEqual(after_blur["title"], "Header Blur Title")
        self.assertEqual(after_blur["activeId"], "btn-new-chat")

    def test_sidebar_inline_rename_focus_enter_escape_blur_and_filter_fallback(
        self,
    ) -> None:
        self._seed_sessions()

        # 1. Trigger via .btn-rename-session -> Enter restores focus to .btn-rename-session
        self.page.evaluate(
            """() => {
                const btn = document.querySelector('.chat-history-item[data-session-id="sess_alpha"] .btn-rename-session');
                btn.focus();
                btn.click();
            }"""
        )
        self.page.keyboard.type("Alpha Renamed")
        self.page.keyboard.press("Enter")
        after_btn_enter = self.page.evaluate(
            """() => {
                const el = document.activeElement;
                const row = el?.closest?.('.chat-history-item');
                return {
                    tag: el?.tagName || null,
                    isRenameBtn: Boolean(el?.classList?.contains('btn-rename-session')),
                    sessionId: row?.dataset?.sessionId || null,
                    title: row?.querySelector('.chat-history-item-title')?.textContent?.trim() || null,
                };
            }"""
        )
        self.assertEqual(after_btn_enter["tag"], "BUTTON")
        self.assertTrue(after_btn_enter["isRenameBtn"])
        self.assertEqual(after_btn_enter["sessionId"], "sess_alpha")
        self.assertEqual(after_btn_enter["title"], "Alpha Renamed")

        # 2. Trigger via .btn-rename-session -> Escape restores focus to .btn-rename-session
        self.page.evaluate(
            """() => {
                const btn = document.querySelector('.chat-history-item[data-session-id="sess_alpha"] .btn-rename-session');
                btn.click();
            }"""
        )
        self.page.keyboard.type("Should Cancel")
        self.page.keyboard.press("Escape")
        after_btn_escape = self.page.evaluate(
            """() => {
                const el = document.activeElement;
                const row = el?.closest?.('.chat-history-item');
                return {
                    isRenameBtn: Boolean(el?.classList?.contains('btn-rename-session')),
                    sessionId: row?.dataset?.sessionId || null,
                    title: row?.querySelector('.chat-history-item-title')?.textContent?.trim() || null,
                };
            }"""
        )
        self.assertTrue(after_btn_escape["isRenameBtn"])
        self.assertEqual(after_btn_escape["sessionId"], "sess_alpha")
        self.assertEqual(after_btn_escape["title"], "Alpha Renamed")

        # 3. Trigger via F2 on .chat-history-select-btn -> Enter & Escape restore to .chat-history-select-btn
        self.page.evaluate(
            """() => {
                const sel = document.querySelector('.chat-history-item[data-session-id="sess_plan_one"] .chat-history-select-btn');
                sel.focus();
            }"""
        )
        self.page.keyboard.press("F2")
        self.page.keyboard.type("Release Plan Updated")
        self.page.keyboard.press("Enter")
        after_f2_enter = self.page.evaluate(
            """() => {
                const el = document.activeElement;
                const row = el?.closest?.('.chat-history-item');
                return {
                    isSelectBtn: Boolean(el?.classList?.contains('chat-history-select-btn')),
                    sessionId: row?.dataset?.sessionId || null,
                    title: row?.querySelector('.chat-history-item-title')?.textContent?.trim() || null,
                };
            }"""
        )
        self.assertTrue(after_f2_enter["isSelectBtn"])
        self.assertEqual(after_f2_enter["sessionId"], "sess_plan_one")
        self.assertEqual(after_f2_enter["title"], "Release Plan Updated")

        self.page.keyboard.press("F2")
        self.page.keyboard.press("Escape")
        after_f2_escape = self.page.evaluate(
            """() => {
                const el = document.activeElement;
                const row = el?.closest?.('.chat-history-item');
                return {
                    isSelectBtn: Boolean(el?.classList?.contains('chat-history-select-btn')),
                    sessionId: row?.dataset?.sessionId || null,
                };
            }"""
        )
        self.assertTrue(after_f2_escape["isSelectBtn"])
        self.assertEqual(after_f2_escape["sessionId"], "sess_plan_one")

        # 4. Blur commits without stealing focus
        self.page.evaluate(
            """() => {
                const btn = document.querySelector('.chat-history-item[data-session-id="sess_alpha"] .btn-rename-session');
                btn.click();
            }"""
        )
        self.page.keyboard.type("Alpha Blur Save")
        self.page.evaluate("() => document.getElementById('chat-input').focus()")
        after_blur = self.page.evaluate(
            """() => ({
                activeId: document.activeElement?.id || null,
                title: document.querySelector('.chat-history-item[data-session-id="sess_alpha"] .chat-history-item-title')?.textContent?.trim() || null,
            })"""
        )
        self.assertEqual(after_blur["activeId"], "chat-input")
        self.assertEqual(after_blur["title"], "Alpha Blur Save")

        # 5. Edge case: renaming a session so it no longer matches active search query falls back to #chat-history-search
        self.page.fill("#chat-history-search", "Alpha")
        self.page.evaluate(
            """() => {
                const btn = document.querySelector('.chat-history-item[data-session-id="sess_alpha"] .btn-rename-session');
                btn.focus();
                btn.click();
            }"""
        )
        self.page.keyboard.type("Zeta Unmatched")
        self.page.keyboard.press("Enter")
        after_filtered_out = self.page.evaluate(
            """() => ({
                activeId: document.activeElement?.id || null,
                activeTag: document.activeElement?.tagName || null,
                emptyText: document.querySelector('#chat-history-list .chat-history-empty')?.textContent?.trim() || null,
            })"""
        )
        self.assertEqual(after_filtered_out["activeId"], "chat-history-search")
        self.assertEqual(after_filtered_out["emptyText"], "No matching conversations")

    def test_search_filter_announces_status_and_background_renders_stay_silent(
        self,
    ) -> None:
        self._seed_sessions()

        # Spy on HugurA11y.announceStatus while still invoking the real implementation
        self.page.evaluate(
            """() => {
                window.__recordedStatusAnnouncements = [];
                if (!window.__origAnnounceStatus) {
                    window.__origAnnounceStatus = window.HugurA11y.announceStatus.bind(window.HugurA11y);
                }
                window.HugurA11y.announceStatus = (msg, opts) => {
                    window.__recordedStatusAnnouncements.push(String(msg));
                    return window.__origAnnounceStatus(msg, opts);
                };
            }"""
        )

        # Background renderChatHistorySidebar() must remain silent
        self.page.evaluate("() => renderChatHistorySidebar()")
        bg_calls = self.page.evaluate(
            "() => window.__recordedStatusAnnouncements.slice()"
        )
        self.assertEqual(bg_calls, [])

        # 1 match -> "1 matching conversation"
        self.page.fill("#chat-history-search", "Alpha")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').trim() === '1 matching conversation'",
            timeout=3000,
        )

        # 2 matches -> "2 matching conversations" (respects 400ms trailing throttle)
        self.page.fill("#chat-history-search", "Plan")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').trim() === '2 matching conversations'",
            timeout=3000,
        )

        # 0 matches -> "No matching conversations"
        self.page.fill("#chat-history-search", "NonexistentQueryXYZ")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').trim() === 'No matching conversations'",
            timeout=3000,
        )

        # Clear search -> "Search cleared. Showing 3 saved conversations"
        self.page.click("#btn-clear-chat-search")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').trim() === 'Search cleared. Showing 3 saved conversations'",
            timeout=3000,
        )

        # Verify polite live region semantics and recorded calls
        live_info = self.page.evaluate(
            """() => {
                const region = document.getElementById('hugur-a11y-live-polite');
                return {
                    role: region?.getAttribute('role'),
                    ariaLive: region?.getAttribute('aria-live'),
                    calls: window.__recordedStatusAnnouncements.slice(),
                };
            }"""
        )
        self.assertEqual(live_info["role"], "status")
        self.assertEqual(live_info["ariaLive"], "polite")
        self.assertEqual(
            live_info["calls"],
            [
                "1 matching conversation",
                "2 matching conversations",
                "No matching conversations",
                "Search cleared. Showing 3 saved conversations",
            ],
        )


if __name__ == "__main__":
    unittest.main()
