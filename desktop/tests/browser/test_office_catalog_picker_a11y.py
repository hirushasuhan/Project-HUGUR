"""Automated DOM, CSS, and live Chromium accessibility tests for the Virtual Office catalog picker.

Verifies WCAG 2.2 compliance for `#office-hire-drawer`, `#btn-office-hire-agent`,
`#hire-catalog-results`, `#hire-catalog-empty`, and `#hire-catalog-meta`:
1. SC 1.3.1 & SC 4.1.2: `#btn-office-hire-agent` exposes `aria-expanded` and
   `aria-controls="office-hire-drawer"`; `#hire-catalog-results` (`role="listbox"`)
   contains only `role="option"` children and stays empty/hidden during loading
   and zero-match states while `#hire-catalog-empty` renders outside the listbox.
2. SC 4.1.3: `#hire-catalog-meta` exposes `role="status"`, `aria-live="polite"`,
   and `aria-atomic="true"`, and filter/empty-search updates announce politely via
   `window.HugurA11y.announceStatus`.
3. SC 2.4.3: Opening, canceling, confirming, and pressing `Escape` sync
   `aria-expanded` and restore focus to `#btn-office-hire-agent` (with `Escape`
   stopping propagation); `ArrowDown`/`ArrowUp`/`Home`/`End` manage roving
   `tabindex`; selecting an option preserves focus on the matching `data-agent-key`;
   clearing moves focus to `#hire-catalog-search` without stealing focus from
   `#hire-role-title` or during background roster polling.
4. SC 1.4.10: At 320px viewport width, `.office-hire-catalog-meta` wraps and
   `#office-hire-drawer` has `scrollWidth <= clientWidth`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


MOCK_CATALOG_AGENTS = [
    {
        "id": "security-auditor",
        "short_alias": "security-auditor",
        "name": "Security Auditor",
        "division": "security",
        "description": "Audits authentication, CSP, and dependency supply-chain risks.",
        "skills": ["security", "audit"],
    },
    {
        "id": "frontend-architect",
        "short_alias": "frontend-architect",
        "name": "Frontend Architect",
        "division": "engineering",
        "description": "Designs accessible component systems and responsive layouts.",
        "skills": ["frontend", "a11y"],
    },
    {
        "id": "qa-automation-lead",
        "short_alias": "qa-automation-lead",
        "name": "QA Automation Lead",
        "division": "quality",
        "description": "Builds end-to-end Playwright regression suites.",
        "skills": ["playwright", "testing"],
    },
]

MOCK_CATALOG_DIVISIONS = [
    {"division": "security", "count": 1},
    {"division": "engineering", "count": 1},
    {"division": "quality", "count": 1},
]


class _OfficeCatalogHtmlInspector(HTMLParser):
    """Parses `#btn-office-hire-agent` and `#office-hire-drawer` catalog markup."""

    def __init__(self) -> None:
        super().__init__()
        self.trigger_attrs: dict[str, str] | None = None
        self.meta_attrs: dict[str, str] | None = None
        self.empty_attrs: dict[str, str] | None = None
        self.listbox_attrs: dict[str, str] | None = None
        self.listbox_children: list[tuple[str, dict[str, str]]] = []
        self.empty_inside_listbox = False
        self._in_listbox = False
        self._listbox_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        el_id = attr_map.get("id", "")
        if el_id == "btn-office-hire-agent":
            self.trigger_attrs = attr_map
        elif el_id == "hire-catalog-meta":
            self.meta_attrs = attr_map
        elif el_id == "hire-catalog-empty":
            self.empty_attrs = attr_map
            if self._in_listbox:
                self.empty_inside_listbox = True
        elif el_id == "hire-catalog-results":
            self.listbox_attrs = attr_map
            self._in_listbox = True
            self._listbox_depth = 1
            return

        if self._in_listbox:
            self._listbox_depth += 1
            self.listbox_children.append((tag, attr_map))

    def handle_endtag(self, tag: str) -> None:
        if self._in_listbox:
            self._listbox_depth -= 1
            if self._listbox_depth == 0:
                self._in_listbox = False


class _MockCatalogBridgeServer:
    """Thread-safe configurable mock bridge server for Office catalog tests."""

    def __init__(self) -> None:
        self.catalog_ready = False
        self.hire_payloads: list[dict[str, Any]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self) -> type[SimpleHTTPRequestHandler]:
        parent = self

        class _Handler(SimpleHTTPRequestHandler):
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
                        self._send_json(
                            {"success": True, "all_ready": True, "checks": []}
                        )
                        return
                    if path == "/api/models":
                        self._send_json(
                            {"success": True, "models": [], "installed": []}
                        )
                        return
                    if path == "/api/cloud/models":
                        self._send_json(
                            {"success": True, "models": [], "providers": {}}
                        )
                        return
                    if path == "/api/agents/catalog":
                        if not parent.catalog_ready:
                            self._send_json(
                                {"success": False, "error": "loading"}, status=503
                            )
                            return
                        self._send_json(
                            {
                                "success": True,
                                "agents": MOCK_CATALOG_AGENTS,
                                "divisions": MOCK_CATALOG_DIVISIONS,
                            }
                        )
                        return
                    self._send_json({"success": True, "data": {}})
                    return
                super().do_GET()

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length) if length > 0 else b""
                if path == "/api/team/hire":
                    try:
                        parent.hire_payloads.append(json.loads(body.decode("utf-8")))
                    except Exception:
                        pass
                    self._send_json({"success": True})
                    return
                self._send_json({"success": True})

        return _Handler


def assert_office_catalog_picker_contract(snapshot: dict[str, Any]) -> None:
    """Validate the live accessibility and reflow contract for the Office catalog picker.

    Raises `AssertionError` on any violation so negative-control tests can prove
    this validator fails closed against unprotected states.
    """
    for state_name in ("loading", "populated", "empty"):
        invalid = snapshot.get(f"{state_name}_invalid_listbox_children", [])
        if invalid:
            raise AssertionError(
                f"role='listbox' had invalid non-option children in {state_name} state: {invalid}"
            )

    if not snapshot.get("loading_listbox_hidden"):
        raise AssertionError(
            "#hire-catalog-results must be hidden during loading state."
        )
    if not snapshot.get("empty_listbox_hidden"):
        raise AssertionError(
            "#hire-catalog-results must be hidden during empty-search state."
        )

    if snapshot.get("expanded_when_open") != "true":
        raise AssertionError(
            f"#btn-office-hire-agent aria-expanded expected 'true' when open, got {snapshot.get('expanded_when_open')!r}"
        )
    if snapshot.get("expanded_when_closed") != "false":
        raise AssertionError(
            f"#btn-office-hire-agent aria-expanded expected 'false' when closed, got {snapshot.get('expanded_when_closed')!r}"
        )

    expected_nav = snapshot.get("expected_nav_keys", [])
    actual_nav = snapshot.get("actual_nav_keys", [])
    if not actual_nav or actual_nav != expected_nav:
        raise AssertionError(
            f"Listbox keyboard navigation mismatch: expected {expected_nav}, got {actual_nav}"
        )

    if snapshot.get("roving_tabzero_count") != 1:
        raise AssertionError(
            f"Expected exactly 1 option with tabindex='0', got {snapshot.get('roving_tabzero_count')}"
        )

    if snapshot.get("active_key_after_select") != snapshot.get("selected_key"):
        raise AssertionError(
            f"Focus was not preserved on selected option '{snapshot.get('selected_key')}' "
            f"(got {snapshot.get('active_key_after_select')!r})."
        )

    if snapshot.get("active_id_after_clear") != "hire-catalog-search":
        raise AssertionError(
            f"Clear button did not move focus to #hire-catalog-search "
            f"(got {snapshot.get('active_id_after_clear')!r})."
        )

    if snapshot.get("active_id_after_custom_title_edit") != "hire-role-title":
        raise AssertionError(
            f"Typing in #hire-role-title lost focus (got {snapshot.get('active_id_after_custom_title_edit')!r})."
        )

    if snapshot.get("active_id_after_polling") != "hire-role-title":
        raise AssertionError(
            f"Background renderHireCatalogResults() stole focus (got {snapshot.get('active_id_after_polling')!r})."
        )

    if snapshot.get("outer_escape_count", 0) != 0:
        raise AssertionError(
            f"Escape leaked to outer listener (count={snapshot.get('outer_escape_count')})."
        )

    if snapshot.get("active_id_after_escape") != "btn-office-hire-agent":
        raise AssertionError(
            f"Escape did not restore focus to #btn-office-hire-agent "
            f"(got {snapshot.get('active_id_after_escape')!r})."
        )

    if not snapshot.get("live_announcement"):
        raise AssertionError(
            "Expected polite live-region announcement for catalog filter update."
        )

    scroll_w = float(snapshot.get("drawer_scroll_width_320", 0))
    client_w = float(snapshot.get("drawer_client_width_320", 0))
    if client_w <= 0 or scroll_w > client_w:
        raise AssertionError(
            f"Horizontal overflow in #office-hire-drawer at 320px: scrollWidth={scroll_w} > clientWidth={client_w}"
        )


class TestOfficeCatalogPickerStatic(unittest.TestCase):
    """Static HTML and CSS invariants for the Virtual Office catalog picker."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.css_text = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((UI_DIR / "styles" / "views").glob("*.css"))
        )
        cls.inspector = _OfficeCatalogHtmlInspector()
        cls.inspector.feed(cls.html_text)

    def test_disclosure_live_region_and_listbox_markup(self) -> None:
        self.assertIsNotNone(self.inspector.trigger_attrs)
        assert self.inspector.trigger_attrs is not None
        self.assertEqual(self.inspector.trigger_attrs.get("aria-expanded"), "false")
        self.assertEqual(
            self.inspector.trigger_attrs.get("aria-controls"), "office-hire-drawer"
        )

        self.assertIsNotNone(self.inspector.meta_attrs)
        assert self.inspector.meta_attrs is not None
        self.assertEqual(self.inspector.meta_attrs.get("role"), "status")
        self.assertEqual(self.inspector.meta_attrs.get("aria-live"), "polite")
        self.assertEqual(self.inspector.meta_attrs.get("aria-atomic"), "true")

        self.assertIsNotNone(self.inspector.empty_attrs)
        self.assertFalse(
            self.inspector.empty_inside_listbox,
            "#hire-catalog-empty must be outside #hire-catalog-results",
        )

        self.assertIsNotNone(self.inspector.listbox_attrs)
        assert self.inspector.listbox_attrs is not None
        self.assertEqual(self.inspector.listbox_attrs.get("role"), "listbox")
        self.assertIn("hidden", self.inspector.listbox_attrs.get("class", "").split())
        self.assertEqual(
            self.inspector.listbox_children,
            [],
            "#hire-catalog-results must not contain non-option children in static HTML",
        )

    def test_reflow_css_rules_present(self) -> None:
        meta_block = re.search(
            r"\.office-hire-catalog-meta\s*\{([^}]*)\}", self.css_text
        )
        self.assertIsNotNone(meta_block, ".office-hire-catalog-meta rule not found")
        assert meta_block is not None
        meta_body = meta_block.group(1)
        self.assertNotIn("white-space: nowrap", meta_body)
        self.assertIn("white-space: normal", meta_body)
        self.assertIn("overflow-wrap: anywhere", meta_body)
        self.assertIn("max-width: 100%", meta_body)

        self.assertIn("minmax(min(230px, 100%), 1fr)", self.css_text)
        self.assertIn("@media (max-width: 480px)", self.css_text)


class TestOfficeCatalogPickerContractNegativeControls(unittest.TestCase):
    """Negative-control tests proving the contract validator fails closed."""

    @staticmethod
    def _valid_snapshot() -> dict[str, Any]:
        return {
            "loading_invalid_listbox_children": [],
            "populated_invalid_listbox_children": [],
            "empty_invalid_listbox_children": [],
            "loading_listbox_hidden": True,
            "empty_listbox_hidden": True,
            "expanded_when_open": "true",
            "expanded_when_closed": "false",
            "expected_nav_keys": [
                "frontend-architect",
                "qa-automation-lead",
                "security-auditor",
                "qa-automation-lead",
                "security-auditor",
            ],
            "actual_nav_keys": [
                "frontend-architect",
                "qa-automation-lead",
                "security-auditor",
                "qa-automation-lead",
                "security-auditor",
            ],
            "roving_tabzero_count": 1,
            "selected_key": "frontend-architect",
            "active_key_after_select": "frontend-architect",
            "active_id_after_clear": "hire-catalog-search",
            "active_id_after_custom_title_edit": "hire-role-title",
            "active_id_after_polling": "hire-role-title",
            "outer_escape_count": 0,
            "active_id_after_escape": "btn-office-hire-agent",
            "live_announcement": "1 catalog role shown",
            "drawer_scroll_width_320": 272,
            "drawer_client_width_320": 272,
        }

    def test_valid_snapshot_passes(self) -> None:
        assert_office_catalog_picker_contract(self._valid_snapshot())

    def test_fails_closed_on_invalid_listbox_child(self) -> None:
        bad = self._valid_snapshot()
        bad["loading_invalid_listbox_children"] = ["DIV(role=None)"]
        with self.assertRaises(AssertionError):
            assert_office_catalog_picker_contract(bad)

    def test_fails_closed_on_focus_drop_and_escape_leak(self) -> None:
        bad_focus = self._valid_snapshot()
        bad_focus["active_key_after_select"] = ""
        with self.assertRaises(AssertionError):
            assert_office_catalog_picker_contract(bad_focus)

        bad_escape = self._valid_snapshot()
        bad_escape["outer_escape_count"] = 1
        with self.assertRaises(AssertionError):
            assert_office_catalog_picker_contract(bad_escape)

    def test_fails_closed_on_320px_overflow(self) -> None:
        bad_reflow = self._valid_snapshot()
        bad_reflow["drawer_scroll_width_320"] = 402
        bad_reflow["drawer_client_width_320"] = 272
        with self.assertRaises(AssertionError):
            assert_office_catalog_picker_contract(bad_reflow)


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser behavioral checks",
)
class TestOfficeCatalogPickerBehavior(unittest.TestCase):
    """Live headless Chromium accessibility and reflow tests."""

    mock_server: _MockCatalogBridgeServer
    pw: Any
    browser: Any
    page: Any

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        cls.mock_server = _MockCatalogBridgeServer()
        cls.mock_server.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 860})
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.mock_server.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.mock_server.port}/index.html",
            wait_until="domcontentloaded",
        )
        cls.page.wait_for_function(
            "() => typeof setOfficeHireDrawerOpen === 'function' && typeof renderHireCatalogResults === 'function'",
            timeout=15000,
        )
        cls.page.evaluate(
            """() => {
                const ov = document.getElementById('startup-resource-overlay');
                if (ov) ov.style.display = 'none';
            }"""
        )
        cls.page.click("#nav-cowork-team")
        cls.page.wait_for_selector(
            "#btn-office-hire-agent", state="visible", timeout=10000
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "browser", None):
            cls.browser.close()
        if getattr(cls, "pw", None):
            cls.pw.stop()
        if getattr(cls, "mock_server", None):
            cls.mock_server.stop()

    def _invalid_listbox_children(self) -> list[str]:
        return self.page.evaluate(
            """() => {
                const listEl = document.getElementById('hire-catalog-results');
                if (!listEl) return ['MISSING_LISTBOX'];
                const bad = [];
                for (const child of Array.from(listEl.children)) {
                    const role = child.getAttribute('role');
                    if (role !== 'option' && role !== 'group') {
                        bad.push(`${child.tagName}(role=${role})`);
                    }
                }
                return bad;
            }"""
        )

    def test_full_office_catalog_picker_a11y_and_reflow_contract(self) -> None:
        self.page.set_viewport_size({"width": 1280, "height": 860})

        # 1. Loading state (catalog not loaded yet)
        self.mock_server.catalog_ready = False
        self.page.evaluate(
            """() => {
                agencyCatalog = [];
                agencyDivisions = [];
                agencyCatalogLoaded = false;
                setOfficeHireDrawerOpen(false, { restoreFocus: false });
            }"""
        )
        self.page.click("#btn-office-hire-agent")
        expanded_when_open = self.page.get_attribute(
            "#btn-office-hire-agent", "aria-expanded"
        )
        loading_invalid = self._invalid_listbox_children()
        loading_listbox_hidden = self.page.evaluate(
            "() => document.getElementById('hire-catalog-results').classList.contains('hidden')"
        )
        loading_empty_visible = self.page.evaluate(
            "() => !document.getElementById('hire-catalog-empty').classList.contains('hidden')"
        )
        self.assertTrue(loading_empty_visible)

        # 2. Populated state
        self.mock_server.catalog_ready = True
        self.page.evaluate(
            """async () => {
                await loadAgencyCatalog(true);
                renderHireCatalogDivisionOptions();
                renderHireCatalogResults();
            }"""
        )
        self.page.wait_for_selector(
            "#hire-catalog-results [role='option']", state="visible", timeout=5000
        )
        populated_invalid = self._invalid_listbox_children()

        # 3. ArrowDown / ArrowUp / Home / End roving tabindex navigation
        rendered_keys = self.page.evaluate(
            """() => Array.from(document.querySelectorAll('#hire-catalog-results [role="option"]'))
                .map((el) => el.getAttribute('data-agent-key') || '')"""
        )
        self.assertEqual(len(rendered_keys), 3)
        self.page.evaluate(
            "() => document.querySelector('#hire-catalog-results [role=\"option\"]').focus()"
        )
        actual_nav_keys: list[str] = []
        for key in ("ArrowDown", "ArrowDown", "ArrowDown", "ArrowUp", "Home", "End"):
            self.page.keyboard.press(key)
            actual_nav_keys.append(
                self.page.evaluate(
                    "() => document.activeElement?.getAttribute('data-agent-key') || ''"
                )
            )
        expected_nav_keys = [
            rendered_keys[1],
            rendered_keys[2],
            rendered_keys[0],
            rendered_keys[2],
            rendered_keys[0],
            rendered_keys[2],
        ]
        roving_tabzero_count = self.page.evaluate(
            """() => Array.from(document.querySelectorAll('#hire-catalog-results [role="option"]'))
                .filter((el) => el.tabIndex === 0).length"""
        )

        # 4. Option selection preserves focus on the matching option button
        self.page.keyboard.press("ArrowDown")
        selected_key = self.page.evaluate(
            "() => document.activeElement?.getAttribute('data-agent-key') || ''"
        )
        self.page.keyboard.press("Enter")
        active_key_after_select = self.page.evaluate(
            "() => document.activeElement?.getAttribute('data-agent-key') || ''"
        )
        meta_text = self.page.text_content("#hire-catalog-meta") or ""
        self.assertIn(f"Selected @{selected_key}", meta_text)

        # 5. Clear button moves focus to #hire-catalog-search
        self.page.focus("#btn-clear-hire-catalog")
        self.page.keyboard.press("Enter")
        active_id_after_clear = self.page.evaluate(
            "() => document.activeElement?.id || ''"
        )

        # 6. Typing custom title clears selection WITHOUT pulling focus from #hire-role-title
        self.page.click("#hire-catalog-results [data-agent-key='security-auditor']")
        self.page.focus("#hire-role-title")
        self.page.fill("#hire-role-title", "Custom Audio Engineer")
        active_id_after_custom_title_edit = self.page.evaluate(
            "() => document.activeElement?.id || ''"
        )

        # 7. Background roster polling does not steal focus from #hire-role-title
        self.page.evaluate("() => renderHireCatalogResults()")
        active_id_after_polling = self.page.evaluate(
            "() => document.activeElement?.id || ''"
        )

        # 8. Filter search announces politely via HugurA11y & empty state hides listbox
        self.page.fill("#hire-catalog-search", "security")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').trim().length > 0",
            timeout=5000,
        )
        live_announcement = self.page.evaluate(
            "() => document.getElementById('hugur-a11y-live-polite')?.textContent?.trim() || ''"
        )

        self.page.fill("#hire-catalog-search", "zzz-nonexistent-specialist-role")
        self.page.wait_for_function(
            "() => Boolean(document.getElementById('hire-catalog-results')?.classList.contains('hidden')) && (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('0 matching catalog roles')",
            timeout=5000,
        )
        empty_invalid = self._invalid_listbox_children()
        empty_listbox_hidden = self.page.evaluate(
            "() => document.getElementById('hire-catalog-results').classList.contains('hidden')"
        )
        empty_live_text = self.page.evaluate(
            "() => document.getElementById('hugur-a11y-live-polite')?.textContent?.trim() || ''"
        )
        self.assertIn("0 matching catalog roles", empty_live_text)

        # 9. 320px viewport reflow check (zero horizontal overflow)
        self.page.fill("#hire-catalog-search", "")
        self.page.set_viewport_size({"width": 320, "height": 640})
        self.page.wait_for_function("() => window.innerWidth === 320", timeout=5000)
        self.page.evaluate(
            "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        reflow_320 = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('office-hire-drawer');
                return {
                    scrollWidth: drawer.scrollWidth,
                    clientWidth: drawer.clientWidth,
                };
            }"""
        )

        # 10. Escape stops propagation, closes drawer, syncs aria-expanded, and restores focus
        self.page.set_viewport_size({"width": 1280, "height": 860})
        self.page.evaluate(
            """() => {
                window.__testOuterEscapeCount = 0;
                window.__testOuterEscapeHandler = (e) => {
                    if (e.key === 'Escape') window.__testOuterEscapeCount += 1;
                };
                document.addEventListener('keydown', window.__testOuterEscapeHandler);
            }"""
        )
        self.page.focus("#hire-catalog-search")
        self.page.keyboard.press("Escape")
        outer_escape_count = self.page.evaluate("() => window.__testOuterEscapeCount")
        self.page.evaluate(
            "() => document.removeEventListener('keydown', window.__testOuterEscapeHandler)"
        )
        expanded_when_closed = self.page.get_attribute(
            "#btn-office-hire-agent", "aria-expanded"
        )
        active_id_after_escape = self.page.evaluate(
            "() => document.activeElement?.id || ''"
        )

        # 11. Confirm hire closes drawer, restores focus, and preserves POST payload
        self.page.click("#btn-office-hire-agent")
        self.page.click("#hire-catalog-results [data-agent-key='frontend-architect']")
        self.page.click("#btn-confirm-hire-agent")
        self.page.wait_for_function(
            "() => document.getElementById('office-hire-drawer').classList.contains('hidden')",
            timeout=5000,
        )
        self.assertEqual(
            self.page.get_attribute("#btn-office-hire-agent", "aria-expanded"), "false"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "btn-office-hire-agent",
        )
        self.assertTrue(self.mock_server.hire_payloads)
        self.assertEqual(self.mock_server.hire_payloads[-1].get("action"), "hire")
        self.assertEqual(
            self.mock_server.hire_payloads[-1].get("title"), "Frontend Architect"
        )

        snapshot = {
            "loading_invalid_listbox_children": loading_invalid,
            "populated_invalid_listbox_children": populated_invalid,
            "empty_invalid_listbox_children": empty_invalid,
            "loading_listbox_hidden": loading_listbox_hidden,
            "empty_listbox_hidden": empty_listbox_hidden,
            "expanded_when_open": expanded_when_open,
            "expanded_when_closed": expanded_when_closed,
            "expected_nav_keys": expected_nav_keys,
            "actual_nav_keys": actual_nav_keys,
            "roving_tabzero_count": roving_tabzero_count,
            "selected_key": selected_key,
            "active_key_after_select": active_key_after_select,
            "active_id_after_clear": active_id_after_clear,
            "active_id_after_custom_title_edit": active_id_after_custom_title_edit,
            "active_id_after_polling": active_id_after_polling,
            "outer_escape_count": outer_escape_count,
            "active_id_after_escape": active_id_after_escape,
            "live_announcement": live_announcement,
            "drawer_scroll_width_320": reflow_320["scrollWidth"],
            "drawer_client_width_320": reflow_320["clientWidth"],
        }
        assert_office_catalog_picker_contract(snapshot)


if __name__ == "__main__":
    unittest.main()
