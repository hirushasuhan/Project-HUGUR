"""Automated DOM and live Chromium keyboard accessibility tests for `#desktop-context-menu`.

Verifies:
1. Static WAI-ARIA menu semantics in `desktop/ui/index.html` (`role="menu"`,
   `aria-label`, `role="menuitem"`, `tabindex="-1"`, `aria-keyshortcuts`,
   `role="separator"`, and `aria-hidden="true"` on decorative icons/shortcuts)
   and `:focus-visible` styling in `desktop/ui/style.css`.
2. Live headless Chromium keyboard behavior:
   - Hidden (`display: none`) and `disabled` menu items are skipped during
     initial focus and `ArrowDown`, `ArrowUp`, `Home`, and `End` navigation
     with wrap-around and roving `tabindex`.
   - `Escape` hides the menu, resets all item `tabindex` to `-1`, stops
     propagation to outer listeners, and restores focus to a connected trigger
     (while safely handling disconnected triggers, `Tab` dismissal, and
     non-restoring `window` click dismissal).
   - Keyboard-triggered `contextmenu` (`Shift+F10` / `(0, 0)` coordinates)
     anchors near `activeTarget.getBoundingClientRect()` and clamps to the
     viewport instead of pinning at `(0, 0)` / `(8, 8)`.
3. Failing negative controls proving that non-editable/unselected targets do
   not open the menu and that the keyboard contract check fails closed against
   unprotected states (disabled/hidden focus, missing Escape focus restoration,
   Escape event leakage, and un-anchored `(0, 0)` coordinates).
"""

from __future__ import annotations

import json
import sys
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _ContextMenuHtmlInspector(HTMLParser):
    """Parses `#desktop-context-menu` and its descendant elements."""

    def __init__(self) -> None:
        super().__init__()
        self.menu_attrs: dict[str, str] | None = None
        self.items: list[dict[str, str]] = []
        self.dividers: list[dict[str, str]] = []
        self.icons: list[dict[str, str]] = []
        self.shortcuts: list[dict[str, str]] = []
        self._in_menu = False
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        if not self._in_menu:
            if attr_map.get("id") == "desktop-context-menu":
                self._in_menu = True
                self._depth = 1
                self.menu_attrs = attr_map
            return

        self._depth += 1
        classes = set(attr_map.get("class", "").split())
        if tag == "button" and "ctx-item" in classes:
            self.items.append(attr_map)
        elif "ctx-divider" in classes:
            self.dividers.append(attr_map)
        elif tag == "svg" and "ctx-icon" in classes:
            self.icons.append(attr_map)
        elif tag == "span" and "ctx-shortcut" in classes:
            self.shortcuts.append(attr_map)

    def handle_endtag(self, tag: str) -> None:
        if self._in_menu:
            self._depth -= 1
            if self._depth == 0:
                self._in_menu = False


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


def assert_context_menu_keyboard_contract(snapshot: dict[str, Any]) -> None:
    """Validate the live keyboard accessibility contract for `#desktop-context-menu`.

    Raises `AssertionError` if any required invariant is violated so that
    negative-control tests can prove this check fails on unprotected states.
    """
    visited = list(snapshot.get("visited_ids", []))
    forbidden = set(snapshot.get("forbidden_ids", []))
    expected_sequence = list(snapshot.get("expected_sequence", []))

    if not visited:
        raise AssertionError(
            "No focusable menu items were visited during keyboard nav."
        )

    leaked_items = [item_id for item_id in visited if item_id in forbidden]
    if leaked_items:
        raise AssertionError(
            f"Hidden or disabled menu item received keyboard focus: {leaked_items}"
        )

    if expected_sequence and visited != expected_sequence:
        raise AssertionError(
            f"Keyboard traversal mismatch: expected {expected_sequence}, got {visited}"
        )

    if not snapshot.get("menu_hidden_after_escape"):
        raise AssertionError("Context menu remained visible after pressing Escape.")

    if snapshot.get("outer_escape_count", 0) != 0:
        raise AssertionError(
            f"Escape leaked to outer document listener (count={snapshot.get('outer_escape_count')})."
        )

    if snapshot.get("active_after_escape") != snapshot.get("target_id"):
        raise AssertionError(
            f"Escape did not restore focus to trigger '{snapshot.get('target_id')}' "
            f"(activeElement='{snapshot.get('active_after_escape')}')."
        )

    if not snapshot.get("all_tabindex_reset_after_escape"):
        raise AssertionError(
            "Menu item tabindex values were not reset to -1 on Escape."
        )

    menu_left = float(snapshot.get("shift_f10_left", 0.0))
    menu_top = float(snapshot.get("shift_f10_top", 0.0))
    expected_left = float(snapshot.get("expected_left", 0.0))
    expected_top = float(snapshot.get("expected_top", 0.0))
    if abs(menu_left - expected_left) > 2.0 or abs(menu_top - expected_top) > 2.0:
        raise AssertionError(
            f"Shift+F10 coordinates ({menu_left}, {menu_top}) did not anchor near "
            f"expected target fallback ({expected_left}, {expected_top})."
        )


class TestDesktopContextMenuStatic(unittest.TestCase):
    """Static DOM and CSS invariants for `#desktop-context-menu`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        css_files = [STYLE_CSS, *sorted((UI_DIR / "styles").glob("*.css"))]
        cls.css_text = "\n".join(p.read_text(encoding="utf-8") for p in css_files)
        cls.inspector = _ContextMenuHtmlInspector()
        cls.inspector.feed(cls.html_text)

    def test_context_menu_aria_roles_shortcuts_and_decorative_hiding(self) -> None:
        self.assertIsNotNone(
            self.inspector.menu_attrs,
            "#desktop-context-menu not found in desktop/ui/index.html",
        )
        assert self.inspector.menu_attrs is not None
        self.assertEqual(self.inspector.menu_attrs.get("role"), "menu")
        self.assertEqual(self.inspector.menu_attrs.get("aria-label"), "Context menu")

        self.assertEqual(len(self.inspector.items), 7)
        expected_shortcuts = {
            "ctx-copy": "Control+C",
            "ctx-cut": "Control+X",
            "ctx-paste": "Control+V",
            "ctx-quote-chat": None,
            "ctx-explain-selection": None,
            "ctx-web-search": None,
            "ctx-select-all": "Control+A",
        }
        seen_ids: set[str] = set()
        for item in self.inspector.items:
            item_id = item.get("id", "")
            seen_ids.add(item_id)
            self.assertEqual(
                item.get("role"),
                "menuitem",
                f"Menu item #{item_id} missing role='menuitem'",
            )
            self.assertEqual(
                item.get("tabindex"),
                "-1",
                f"Menu item #{item_id} must default to tabindex='-1'",
            )
            expected_shortcut = expected_shortcuts.get(item_id)
            if expected_shortcut is not None:
                self.assertEqual(item.get("aria-keyshortcuts"), expected_shortcut)

        self.assertEqual(seen_ids, set(expected_shortcuts))

        self.assertEqual(len(self.inspector.dividers), 2)
        for divider in self.inspector.dividers:
            self.assertEqual(divider.get("role"), "separator")

        self.assertEqual(len(self.inspector.icons), 7)
        for icon in self.inspector.icons:
            self.assertEqual(icon.get("aria-hidden"), "true")

        self.assertEqual(len(self.inspector.shortcuts), 4)
        for shortcut in self.inspector.shortcuts:
            self.assertEqual(shortcut.get("aria-hidden"), "true")

    def test_context_menu_focus_visible_css_rules_present(self) -> None:
        self.assertIn(".ctx-item:focus-visible", self.css_text)
        self.assertIn(".ctx-item:focus-visible .ctx-shortcut", self.css_text)


class TestDesktopContextMenuBehavior(unittest.TestCase):
    """Live headless Chromium keyboard tests and negative controls."""

    server: ThreadingHTTPServer | None
    thread: threading.Thread
    port: int
    pw: Any
    browser: Any
    page: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw = None
        cls.browser = None
        cls.server = None
        cls.pw, cls.browser = start_playwright_chromium()
        try:
            cls.server = ThreadingHTTPServer(
                ("127.0.0.1", 0), _MockDesktopBridgeHandler
            )
            cls.port = cls.server.server_address[1]
            cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
            cls.thread.start()

            cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 860})
            cls.page.add_init_script(
                f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
            )
            cls.page.goto(
                f"http://127.0.0.1:{cls.port}/index.html", wait_until="domcontentloaded"
            )
            cls.page.wait_for_function(
                "() => window._modalA11yInitialized === true || document.querySelector('#api-key-modal')?.getAttribute('tabindex') === '-1'",
                timeout=15000,
            )
            cls.page.evaluate(
                """() => {
                    const ov = document.getElementById('startup-resource-overlay');
                    if (ov) ov.style.display = 'none';
                    window.__HUGUR_API_BASE__ = window.location.origin;
                }"""
            )
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        cls.browser = None
        cls.pw = None
        if getattr(cls, "server", None):
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None

    def setUp(self) -> None:
        # Reset menu state and any test fixtures before each test
        self.page.evaluate(
            """() => {
                const menu = document.getElementById('desktop-context-menu');
                if (menu && !menu.classList.contains('hidden')) {
                    window.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                }
                document.querySelectorAll('.ctx-item').forEach((btn) => {
                    btn.disabled = false;
                    btn.style.display = '';
                });
                const sel = window.getSelection();
                if (sel) sel.removeAllRanges();
                document.querySelectorAll('[data-ctx-test-fixture]').forEach((el) => el.remove());
            }"""
        )

    def test_accessible_dom_helpers_escape_untrusted_labels_and_reject_event_attrs(
        self,
    ) -> None:
        """Negative control for the shared icon-button and form-control builders."""
        attack = '"><img src=x onerror=alert(1)>'
        result = self.page.evaluate(
            """(attack) => {
                const helpers = window.HugurDomHelpers;
                const host = document.createElement('div');
                host.innerHTML = helpers.renderAccessibleIconButtonHtml({
                    label: attack,
                    attrs: { 'data-probe': attack },
                    iconText: '&times;'
                });
                const button = host.querySelector('button');
                const rejected = [];
                for (const attempt of [
                    () => helpers.renderAccessibleIconButtonHtml({ label: 'X', attrs: { onclick: 'alert(1)' } }),
                    () => helpers.createAccessibleIconButton({ label: 'X', attrs: { onfocus: 'alert(1)' } }),
                    () => helpers.createLabeledField({ label: 'X', controlTag: 'img' }),
                    () => helpers.createLabeledField({ label: 'X', attrs: { onerror: 'alert(1)' } }),
                ]) {
                    try { attempt(); rejected.push(false); }
                    catch (_) { rejected.push(true); }
                }
                return {
                    label: button?.getAttribute('aria-label'),
                    data: button?.getAttribute('data-probe'),
                    images: host.querySelectorAll('img').length,
                    eventAttr: button?.hasAttribute('onerror'),
                    rejected,
                };
            }""",
            attack,
        )
        self.assertEqual(result["label"], attack)
        self.assertEqual(result["data"], attack)
        self.assertEqual(result["images"], 0)
        self.assertFalse(result["eventAttr"])
        self.assertEqual(result["rejected"], [True] * 4)

    def test_hidden_and_disabled_items_skipped_during_roving_keyboard_nav(self) -> None:
        # Editable input with empty selection: #ctx-web-search is hidden (display: none).
        # Also disable #ctx-cut to prove disabled items are skipped alongside hidden items.
        self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                input.value = '';
                input.focus();
                document.getElementById('ctx-cut').disabled = true;
                window.__disabledCutClicks = 0;
                window.__hiddenSearchClicks = 0;
                window.__onDisabledCut = () => { window.__disabledCutClicks += 1; };
                window.__onHiddenSearch = () => { window.__hiddenSearchClicks += 1; };
                document.getElementById('ctx-cut').addEventListener('click', window.__onDisabledCut);
                document.getElementById('ctx-web-search').addEventListener('click', window.__onHiddenSearch);

                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 260,
                    clientY: 220,
                }));
            }"""
        )

        def snapshot_active() -> dict[str, Any]:
            return self.page.evaluate(
                """() => {
                    const items = Array.from(document.querySelectorAll('#desktop-context-menu .ctx-item'));
                    return {
                        activeId: document.activeElement ? document.activeElement.id : null,
                        zeroTabIds: items.filter((b) => b.getAttribute('tabindex') === '0').map((b) => b.id),
                        cutDisabled: document.getElementById('ctx-cut').disabled,
                        webSearchDisplay: document.getElementById('ctx-web-search').style.display,
                    };
                }"""
            )

        visited: list[str] = []
        state0 = snapshot_active()
        self.assertTrue(state0["cutDisabled"])
        self.assertEqual(state0["webSearchDisplay"], "none")
        self.assertEqual(state0["activeId"], "ctx-copy")
        self.assertEqual(state0["zeroTabIds"], ["ctx-copy"])
        visited.append(state0["activeId"])

        # ArrowDown: ctx-copy -> ctx-paste (skips disabled ctx-cut) -> ctx-select-all (skips hidden ctx-web-search) -> wraps to ctx-copy
        for expected_id in ("ctx-paste", "ctx-select-all", "ctx-copy"):
            self.page.keyboard.press("ArrowDown")
            st = snapshot_active()
            self.assertEqual(st["activeId"], expected_id)
            self.assertEqual(st["zeroTabIds"], [expected_id])
            visited.append(st["activeId"])

        # ArrowUp from first item wraps to last enabled visible item (ctx-select-all), then ctx-paste
        for expected_id in ("ctx-select-all", "ctx-paste"):
            self.page.keyboard.press("ArrowUp")
            st = snapshot_active()
            self.assertEqual(st["activeId"], expected_id)
            self.assertEqual(st["zeroTabIds"], [expected_id])
            visited.append(st["activeId"])

        # Home and End jump to first and last visible enabled items
        self.page.keyboard.press("Home")
        st_home = snapshot_active()
        self.assertEqual(st_home["activeId"], "ctx-copy")
        self.assertEqual(st_home["zeroTabIds"], ["ctx-copy"])
        visited.append(st_home["activeId"])

        self.page.keyboard.press("End")
        st_end = snapshot_active()
        self.assertEqual(st_end["activeId"], "ctx-select-all")
        self.assertEqual(st_end["zeroTabIds"], ["ctx-select-all"])
        visited.append(st_end["activeId"])

        self.assertNotIn("ctx-cut", visited)
        self.assertNotIn("ctx-web-search", visited)

        # Clean up listeners and verify neither disabled nor hidden item was invoked
        clicks = self.page.evaluate(
            """() => {
                document.getElementById('ctx-cut').removeEventListener('click', window.__onDisabledCut);
                document.getElementById('ctx-web-search').removeEventListener('click', window.__onHiddenSearch);
                return {
                    disabledCutClicks: window.__disabledCutClicks,
                    hiddenSearchClicks: window.__hiddenSearchClicks,
                };
            }"""
        )
        self.assertEqual(clicks["disabledCutClicks"], 0)
        self.assertEqual(clicks["hiddenSearchClicks"], 0)

        # Read-only selected text: #ctx-cut and #ctx-paste are hidden (display: none), #ctx-web-search is visible
        self.page.evaluate(
            """() => {
                document.getElementById('ctx-cut').disabled = false;
                const p = document.createElement('p');
                p.id = 'ctx-readonly-fixture';
                p.setAttribute('data-ctx-test-fixture', '1');
                p.textContent = 'Selected readonly context text';
                p.style.position = 'fixed';
                p.style.left = '200px';
                p.style.top = '200px';
                p.style.userSelect = 'text';
                document.body.appendChild(p);
                const range = document.createRange();
                range.selectNodeContents(p);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                p.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 220,
                    clientY: 220,
                }));
            }"""
        )
        ro_sequence = [snapshot_active()["activeId"]]
        for _ in range(5):
            self.page.keyboard.press("ArrowDown")
            ro_sequence.append(snapshot_active()["activeId"])
        self.assertEqual(
            ro_sequence,
            [
                "ctx-copy",
                "ctx-quote-chat",
                "ctx-explain-selection",
                "ctx-web-search",
                "ctx-select-all",
                "ctx-copy",
            ],
        )

    def test_escape_restores_focus_stops_propagation_and_handles_dismissal_modes(
        self,
    ) -> None:
        # 1. Escape on open menu stops propagation to outer document listener and restores focus
        self.page.evaluate(
            """() => {
                window.__outerEscapeCount = 0;
                window.__onOuterEscape = (e) => {
                    if (e.key === 'Escape') window.__outerEscapeCount += 1;
                };
                document.addEventListener('keydown', window.__onOuterEscape);
                const input = document.getElementById('chat-input');
                input.focus();
                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 300,
                    clientY: 300,
                }));
            }"""
        )
        self.page.keyboard.press("Escape")
        esc_state = self.page.evaluate(
            """() => {
                document.removeEventListener('keydown', window.__onOuterEscape);
                const menu = document.getElementById('desktop-context-menu');
                const items = Array.from(menu.querySelectorAll('.ctx-item'));
                return {
                    hidden: menu.classList.contains('hidden'),
                    activeId: document.activeElement ? document.activeElement.id : null,
                    outerEscapeCount: window.__outerEscapeCount,
                    allTabindexMinusOne: items.every((b) => b.getAttribute('tabindex') === '-1'),
                };
            }"""
        )
        self.assertTrue(esc_state["hidden"])
        self.assertEqual(esc_state["activeId"], "chat-input")
        self.assertEqual(esc_state["outerEscapeCount"], 0)
        self.assertTrue(esc_state["allTabindexMinusOne"])

        # 2. Tab dismisses menu and restores focus to activeTarget
        self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                input.focus();
                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 300,
                    clientY: 300,
                }));
            }"""
        )
        self.page.keyboard.press("Tab")
        tab_state = self.page.evaluate(
            """() => ({
                hidden: document.getElementById('desktop-context-menu').classList.contains('hidden'),
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertTrue(tab_state["hidden"])
        self.assertEqual(tab_state["activeId"], "chat-input")

        # 3. Window click dismisses WITHOUT restoring focus to prior activeTarget
        self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                input.focus();
                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 300,
                    clientY: 300,
                }));
                window.dispatchEvent(new MouseEvent('click', { bubbles: true }));
            }"""
        )
        click_state = self.page.evaluate(
            """() => ({
                hidden: document.getElementById('desktop-context-menu').classList.contains('hidden'),
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertTrue(click_state["hidden"])
        self.assertNotEqual(click_state["activeId"], "chat-input")

        # 4. Disconnected activeTarget on Escape does not throw or leave menu open
        self.page.evaluate(
            """() => {
                const tmp = document.createElement('input');
                tmp.id = 'ctx-detached-input';
                tmp.setAttribute('data-ctx-test-fixture', '1');
                tmp.style.position = 'fixed';
                tmp.style.left = '250px';
                tmp.style.top = '250px';
                document.body.appendChild(tmp);
                tmp.focus();
                tmp.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 260,
                    clientY: 260,
                }));
                tmp.remove();
            }"""
        )
        self.page.keyboard.press("Escape")
        detached_state = self.page.evaluate(
            """() => ({
                hidden: document.getElementById('desktop-context-menu').classList.contains('hidden'),
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertTrue(detached_state["hidden"])
        self.assertNotEqual(detached_state["activeId"], "ctx-detached-input")

    def test_shift_f10_keyboard_coordinates_anchor_to_target_and_clamp_viewport(
        self,
    ) -> None:
        # 1. Trigger keyboard contextmenu (Shift+F10 reports clientX=0, clientY=0) on a positioned input
        mid_coords = self.page.evaluate(
            """() => {
                const input = document.createElement('input');
                input.id = 'ctx-shift-f10-mid';
                input.setAttribute('data-ctx-test-fixture', '1');
                input.style.position = 'fixed';
                input.style.left = '420px';
                input.style.top = '320px';
                input.style.width = '200px';
                input.style.height = '32px';
                document.body.appendChild(input);
                input.focus();

                // Simulate Shift+F10 keyboard trigger -> contextmenu at (0, 0)
                input.dispatchEvent(new KeyboardEvent('keydown', {
                    key: 'F10',
                    shiftKey: true,
                    bubbles: true,
                    cancelable: true,
                }));
                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 0,
                    clientY: 0,
                }));

                const rect = input.getBoundingClientRect();
                const menu = document.getElementById('desktop-context-menu');
                return {
                    hidden: menu.classList.contains('hidden'),
                    left: parseFloat(menu.style.left),
                    top: parseFloat(menu.style.top),
                    expectedLeft: rect.left + Math.min(24, rect.width / 2),
                    expectedTop: rect.bottom + 4,
                    activeId: document.activeElement ? document.activeElement.id : null,
                };
            }"""
        )
        self.assertFalse(mid_coords["hidden"])
        self.assertAlmostEqual(
            mid_coords["left"], mid_coords["expectedLeft"], delta=2.0
        )
        self.assertAlmostEqual(mid_coords["top"], mid_coords["expectedTop"], delta=2.0)
        self.assertGreater(mid_coords["left"], 100.0)
        self.assertGreater(mid_coords["top"], 100.0)
        self.assertEqual(mid_coords["activeId"], "ctx-copy")

        # 2. Near bottom-right viewport edge: Shift+F10 coordinates must clamp inside viewport
        edge_coords = self.page.evaluate(
            """() => {
                const input = document.createElement('input');
                input.id = 'ctx-shift-f10-edge';
                input.setAttribute('data-ctx-test-fixture', '1');
                input.style.position = 'fixed';
                input.style.right = '12px';
                input.style.bottom = '12px';
                input.style.width = '140px';
                input.style.height = '28px';
                document.body.appendChild(input);
                input.focus();

                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 0,
                    clientY: 0,
                }));

                const menu = document.getElementById('desktop-context-menu');
                return {
                    left: parseFloat(menu.style.left),
                    top: parseFloat(menu.style.top),
                    menuWidth: menu.offsetWidth || 200,
                    menuHeight: menu.offsetHeight || 160,
                    innerWidth: window.innerWidth,
                    innerHeight: window.innerHeight,
                };
            }"""
        )
        self.assertGreaterEqual(edge_coords["left"], 8.0)
        self.assertGreaterEqual(edge_coords["top"], 8.0)
        self.assertLessEqual(
            edge_coords["left"] + edge_coords["menuWidth"],
            edge_coords["innerWidth"] - 8.0 + 1.0,
        )
        self.assertLessEqual(
            edge_coords["top"] + edge_coords["menuHeight"],
            edge_coords["innerHeight"] - 8.0 + 1.0,
        )

    def test_negative_controls_reject_unprotected_context_menu_states(self) -> None:
        # 1. Live runtime negative control: non-editable element with no text selection must NOT open menu
        non_editable_res = self.page.evaluate(
            """() => {
                const div = document.createElement('div');
                div.id = 'ctx-non-editable-fixture';
                div.setAttribute('data-ctx-test-fixture', '1');
                div.textContent = 'Static text without selection';
                document.body.appendChild(div);
                const sel = window.getSelection();
                if (sel) sel.removeAllRanges();
                div.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 180,
                    clientY: 180,
                }));
                return {
                    hidden: document.getElementById('desktop-context-menu').classList.contains('hidden'),
                };
            }"""
        )
        self.assertTrue(
            non_editable_res["hidden"],
            "Context menu must stay hidden for non-editable targets with no text selection.",
        )

        # 2. Build a live passing snapshot from the real Chromium UI and verify contract passes
        setup_info = self.page.evaluate(
            """() => {
                window.__negOuterEsc = 0;
                window.__onNegOuterEsc = (e) => {
                    if (e.key === 'Escape') window.__negOuterEsc += 1;
                };
                document.addEventListener('keydown', window.__onNegOuterEsc);

                const input = document.createElement('input');
                input.id = 'ctx-contract-input';
                input.setAttribute('data-ctx-test-fixture', '1');
                input.style.position = 'fixed';
                input.style.left = '380px';
                input.style.top = '280px';
                input.style.width = '180px';
                input.style.height = '30px';
                document.body.appendChild(input);
                input.focus();

                document.getElementById('ctx-cut').disabled = true;
                input.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 0,
                    clientY: 0,
                }));
                const rect = input.getBoundingClientRect();
                const menu = document.getElementById('desktop-context-menu');
                return {
                    initialActive: document.activeElement ? document.activeElement.id : null,
                    left: parseFloat(menu.style.left),
                    top: parseFloat(menu.style.top),
                    expectedLeft: rect.left + Math.min(24, rect.width / 2),
                    expectedTop: rect.bottom + 4,
                };
            }"""
        )
        visited = [setup_info["initialActive"]]
        for _ in range(3):
            self.page.keyboard.press("ArrowDown")
            visited.append(
                self.page.evaluate(
                    "() => document.activeElement ? document.activeElement.id : null"
                )
            )
        self.page.keyboard.press("Escape")
        post_esc = self.page.evaluate(
            """() => {
                document.removeEventListener('keydown', window.__onNegOuterEsc);
                const menu = document.getElementById('desktop-context-menu');
                const items = Array.from(menu.querySelectorAll('.ctx-item'));
                return {
                    hidden: menu.classList.contains('hidden'),
                    activeId: document.activeElement ? document.activeElement.id : null,
                    outerEsc: window.__negOuterEsc,
                    allReset: items.every((b) => b.getAttribute('tabindex') === '-1'),
                };
            }"""
        )

        passing_snapshot = {
            "visited_ids": visited,
            "forbidden_ids": ["ctx-cut", "ctx-web-search"],
            "expected_sequence": [
                "ctx-copy",
                "ctx-paste",
                "ctx-select-all",
                "ctx-copy",
            ],
            "menu_hidden_after_escape": post_esc["hidden"],
            "outer_escape_count": post_esc["outerEsc"],
            "active_after_escape": post_esc["activeId"],
            "target_id": "ctx-contract-input",
            "all_tabindex_reset_after_escape": post_esc["allReset"],
            "shift_f10_left": setup_info["left"],
            "shift_f10_top": setup_info["top"],
            "expected_left": setup_info["expectedLeft"],
            "expected_top": setup_info["expectedTop"],
        }
        # Positive check: real UI passes the contract
        assert_context_menu_keyboard_contract(passing_snapshot)

        # 3. Failing negative controls (per docs/DEFINITION_OF_DONE.md):
        #    Prove the contract check fails closed against each unprotected regression mode.
        unprotected_disabled_focus = dict(
            passing_snapshot,
            visited_ids=["ctx-copy", "ctx-cut", "ctx-paste", "ctx-select-all"],
        )
        with self.assertRaises(AssertionError):
            assert_context_menu_keyboard_contract(unprotected_disabled_focus)

        unprotected_escape_no_restore = dict(
            passing_snapshot,
            active_after_escape="body",
        )
        with self.assertRaises(AssertionError):
            assert_context_menu_keyboard_contract(unprotected_escape_no_restore)

        unprotected_escape_leak = dict(
            passing_snapshot,
            outer_escape_count=1,
        )
        with self.assertRaises(AssertionError):
            assert_context_menu_keyboard_contract(unprotected_escape_leak)

        unprotected_zero_coords = dict(
            passing_snapshot,
            shift_f10_left=8.0,
            shift_f10_top=8.0,
        )
        with self.assertRaises(AssertionError):
            assert_context_menu_keyboard_contract(unprotected_zero_coords)

    def test_context_menu_quote_and_explain_preserve_existing_draft(self) -> None:
        result = self.page.evaluate(
            """() => {
                const input = document.getElementById('chat-input');
                input.value = 'How does this affect latency?';
                const msg = document.createElement('div');
                msg.className = 'message assistant';
                msg.setAttribute('data-ctx-test-fixture', '1');
                msg.style.position = 'fixed';
                msg.style.left = '200px';
                msg.style.top = '200px';
                const body = document.createElement('div');
                body.className = 'msg-body';
                const p = document.createElement('p');
                p.style.whiteSpace = 'pre-wrap';
                p.textContent = 'Line one\\nLine two';
                body.appendChild(p);
                msg.appendChild(body);
                document.body.appendChild(msg);
                const range = document.createRange();
                range.selectNodeContents(p);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                p.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 220,
                    clientY: 220,
                }));
                document.getElementById('ctx-quote-chat').click();
                const afterQuote = input.value;
                const activeAfterQuote = document.activeElement ? document.activeElement.id : null;

                // Now test Explain Selection with empty draft
                input.value = '';
                const range2 = document.createRange();
                range2.selectNodeContents(p);
                sel.removeAllRanges();
                sel.addRange(range2);
                p.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true,
                    cancelable: true,
                    clientX: 220,
                    clientY: 220,
                }));
                document.getElementById('ctx-explain-selection').click();
                return {
                    afterQuote,
                    activeAfterQuote,
                    afterExplain: input.value,
                    activeAfterExplain: document.activeElement ? document.activeElement.id : null,
                };
            }"""
        )
        self.assertIn("> Line one", result["afterQuote"])
        self.assertIn("> Line two", result["afterQuote"])
        self.assertIn("How does this affect latency?", result["afterQuote"])
        self.assertEqual(result["activeAfterQuote"], "chat-input")
        self.assertIn("> Line one", result["afterExplain"])
        self.assertIn("Explain this in detail.", result["afterExplain"])
        self.assertEqual(result["activeAfterExplain"], "chat-input")

    def test_selection_popover_keyboard_dismissal_and_viewport_bounds(self) -> None:
        state = self.page.evaluate(
            """() => {
                const msg = document.createElement('div');
                msg.className = 'message assistant';
                msg.setAttribute('data-ctx-test-fixture', '1');
                msg.style.position = 'fixed';
                msg.style.left = '240px';
                msg.style.top = '220px';
                const body = document.createElement('div');
                body.className = 'msg-body';
                const p = document.createElement('p');
                p.textContent = 'KV cache quantization reduces memory bandwidth';
                body.appendChild(p);
                msg.appendChild(body);
                document.body.appendChild(msg);

                const range = document.createRange();
                range.selectNodeContents(p);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));

                const pop = document.getElementById('msg-selection-popover');
                const visible = !pop.classList.contains('hidden');
                const left = parseFloat(pop.style.left || '0');
                const top = parseFloat(pop.style.top || '0');
                const width = pop.offsetWidth || 0;
                const height = pop.offsetHeight || 0;

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                const hiddenAfterEsc = pop.classList.contains('hidden');

                return {
                    visible,
                    left,
                    top,
                    width,
                    height,
                    innerWidth: window.innerWidth,
                    innerHeight: window.innerHeight,
                    hiddenAfterEsc,
                };
            }"""
        )
        self.assertTrue(state["visible"])
        self.assertGreaterEqual(state["left"], 8.0)
        self.assertGreaterEqual(state["top"], 8.0)
        self.assertLessEqual(state["left"] + state["width"], state["innerWidth"] - 7.0)
        self.assertLessEqual(state["top"] + state["height"], state["innerHeight"] - 7.0)
        self.assertTrue(state["hiddenAfterEsc"])


if __name__ == "__main__":
    unittest.main()
