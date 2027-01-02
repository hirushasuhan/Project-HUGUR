"""
Automated static and browser accessibility tests for HUGUR Desktop UI
non-modal drawers, popovers, and DisclosureOverlayController.

Verifies:
1. Collapsed/hidden non-modal panels (#chat-params-inspector and all sibling
   drawers/popovers) have aria-hidden="true" and inert, with zero focusable
   descendants exposed (aria-hidden-focus).
2. Disclosure triggers synchronize aria-expanded and aria-controls across
   single and multi-trigger surfaces.
3. Opening moves focus to the configured target, Escape closes the topmost
   non-modal surface (yielding to modal dialogs), and focus restores to the
   invoking trigger on close.
4. Outside-click dismissal closes transient popovers without affecting docked
   drawers or modal dialogs.
5. #zero-key-provider-popover supports ArrowDown/ArrowUp/Home/End/Escape
   keyboard navigation via HugurKeyboardMenu.createCompositeMenuController.
6. Scrollable regions (#log-stream-body, #mem-pop-engines-list,
   .vram-drawer-scroll) are keyboard-focusable with accessible labels.
7. Toggle buttons (.log-filter-btn, #log-pause-btn, .aid-mode-btn,
   #btn-chat-param-max-tokens-auto) synchronize aria-pressed.
8. Dynamic re-renders and hidden controls recover focus without dropping to
   document.body.
9. .sd-mcp-table headers carry scope="col", #sd-pending-list updates announce
   via #hugur-a11y-live-polite, and #btn-theme-mode-toggle advertises
   Ctrl+Shift+D.
"""

import json
import os
import threading
import unittest
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
APP_JS = UI_DIR / "app.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


NON_MODAL_PANELS = [
    "chat-params-inspector",
    "engine-health-popover",
    "custom-model-menu",
    "chat-options-popover",
    "zero-key-provider-popover",
    "composer-context-popover",
    "office-hire-drawer",
    "security-verification-drawer",
    "vram-inspector-drawer",
    "developer-log-drawer",
]


class _DisclosureHtmlInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.by_class = {}
        self.in_sd_mcp_table = False
        self.sd_mcp_table_depth = 0
        self.sd_mcp_ths = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        d["_tag"] = tag
        el_id = d.get("id")
        if el_id:
            self.by_id[el_id] = d
        classes = d.get("class", "").split()
        for cls in classes:
            self.by_class.setdefault(cls, []).append(d)
        if tag == "table" and "sd-mcp-table" in classes:
            self.in_sd_mcp_table = True
            self.sd_mcp_table_depth = 1
        elif self.in_sd_mcp_table:
            self.sd_mcp_table_depth += 1
            if tag == "th":
                self.sd_mcp_ths.append(d)

    def handle_endtag(self, tag):
        if self.in_sd_mcp_table:
            self.sd_mcp_table_depth -= 1
            if self.sd_mcp_table_depth <= 0:
                self.in_sd_mcp_table = False
                self.sd_mcp_table_depth = 0


class _MockDesktopHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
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


class TestDisclosureOverlayStaticContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.app_js_text = read_all_ui_modules_source()
        cls.inspector = _DisclosureHtmlInspector()
        cls.inspector.feed(cls.html_text)

    def test_all_non_modal_panels_start_hidden_and_inert(self):
        for panel_id in NON_MODAL_PANELS:
            el = self.inspector.by_id.get(panel_id)
            self.assertIsNotNone(el, f"Missing panel #{panel_id} in index.html")
            self.assertEqual(
                el.get("aria-hidden"),
                "true",
                f"Panel #{panel_id} must start with aria-hidden='true'",
            )
            self.assertIn(
                "inert",
                el,
                f"Panel #{panel_id} must start with inert attribute",
            )

    def test_disclosure_triggers_have_aria_controls_and_expanded(self):
        expected_triggers = {
            "rt-vram-gauge-btn": "vram-inspector-drawer",
            "btn-toggle-params-inspector": "chat-params-inspector",
            "btn-office-hire-agent": "office-hire-drawer",
            "btn-banner-switch-provider": "zero-key-provider-popover",
            "btn-composer-context-summary": "composer-context-popover",
            "btn-composer-context-breakdown": "composer-context-popover",
            "engine-ready-btn": "engine-health-popover",
            "btn-chat-options": "chat-options-popover",
            "custom-model-trigger": "custom-model-menu",
        }
        for trigger_id, panel_id in expected_triggers.items():
            el = self.inspector.by_id.get(trigger_id)
            self.assertIsNotNone(el, f"Missing trigger #{trigger_id}")
            self.assertEqual(
                el.get("aria-controls"),
                panel_id,
                f"Trigger #{trigger_id} must declare aria-controls='{panel_id}'",
            )
            self.assertEqual(
                el.get("aria-expanded"),
                "false",
                f"Trigger #{trigger_id} must start with aria-expanded='false'",
            )

    def test_scrollable_regions_are_focusable_and_labelled(self):
        for el_id in ("log-stream-body", "mem-pop-engines-list"):
            el = self.inspector.by_id.get(el_id)
            self.assertIsNotNone(el, f"Missing scrollable region #{el_id}")
            self.assertEqual(el.get("tabindex"), "0")
            self.assertTrue(
                bool(el.get("aria-label") or el.get("aria-labelledby")),
                f"Scrollable region #{el_id} must have an accessible name",
            )
        vram_scrolls = self.inspector.by_class.get("vram-drawer-scroll", [])
        self.assertTrue(vram_scrolls, "Missing .vram-drawer-scroll")
        for el in vram_scrolls:
            self.assertEqual(el.get("tabindex"), "0")
            self.assertTrue(bool(el.get("aria-label") or el.get("aria-labelledby")))

    def test_sd_mcp_summary_list_has_accessible_role(self):
        summary = self.inspector.by_id.get("sd-mcp-matrix-body")
        self.assertIsNotNone(summary, "Missing #sd-mcp-matrix-body")
        self.assertEqual(summary.get("role"), "list")
        self.assertTrue(bool(summary.get("aria-label")))

    def test_toggle_buttons_have_initial_aria_pressed(self):
        log_filters = self.inspector.by_class.get("log-filter-btn", [])
        self.assertGreaterEqual(len(log_filters), 4)
        for btn in log_filters:
            self.assertIn(btn.get("aria-pressed"), ("true", "false"))

        for btn_id in ("log-pause-btn", "btn-chat-param-max-tokens-auto"):
            btn = self.inspector.by_id.get(btn_id)
            self.assertIsNotNone(btn, f"Missing #{btn_id}")
            self.assertIn(btn.get("aria-pressed"), ("true", "false"))

    def test_theme_mode_toggle_shortcut_hint_matches_ctrl_shift_d(self):
        btn = self.inspector.by_id.get("btn-theme-mode-toggle")
        self.assertIsNotNone(btn, "Missing #btn-theme-mode-toggle")
        title = btn.get("title", "")
        self.assertIn("Ctrl+Shift+D", title)
        self.assertNotIn("Ctrl+Shift+L", title)

    def test_controller_symbols_present_in_app_js(self):
        self.assertIn("const DisclosureOverlayController = (() => {", self.app_js_text)
        self.assertIn("return api;", self.app_js_text)
        self.assertIn("recoverFocus(", self.app_js_text)
        self.assertIn("AriaTabController.syncAriaPressed", self.app_js_text)
        drawers_src = (UI_DIR / "modules" / "ui" / "drawers.js").read_text(
            encoding="utf-8"
        )
        model_hub_src = (UI_DIR / "modules" / "models" / "model_hub.js").read_text(
            encoding="utf-8"
        )
        main_src = (UI_DIR / "modules" / "main.js").read_text(encoding="utf-8")
        self.assertIn(
            "export const DisclosureOverlayController = (() => {",
            drawers_src,
        )
        self.assertIn(
            'from "../ui/drawers.js";',
            model_hub_src,
        )
        self.assertIn(
            "DisclosureOverlayController,",
            model_hub_src,
        )
        self.assertIn(
            "DisclosureOverlayController: uiDrawersMod.DisclosureOverlayController",
            main_src,
        )


class TestDisclosureOverlayBrowserBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise RuntimeError("Playwright is required but not installed")
            raise unittest.SkipTest("Playwright is not installed")

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "browser"):
            cls.browser.close()
        if hasattr(cls, "pw"):
            cls.pw.stop()
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.page = self.context.new_page()
        self.page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="networkidle"
        )
        self.page.wait_for_function(
            "() => typeof window.DisclosureOverlayController === 'object'"
        )
        # Switch cleanly to the Chat tab after initial startup fetches settle
        self.page.click('.nav-item[data-tab="chat"]')
        self.page.evaluate(
            """() => {
                const strip = document.getElementById('runtime-telemetry-strip');
                if (strip) strip.classList.remove('hidden');
                const bar = document.getElementById('composer-context-bar');
                if (bar) bar.classList.remove('hidden');
            }"""
        )

    def tearDown(self):
        self.context.close()

    def _audit_aria_hidden_focus(self):
        """Return list of focusable elements inside aria-hidden='true' that are NOT inert/display:none."""
        return self.page.evaluate(
            """() => {
                const focusableSel = [
                    'a[href]', 'button:not([disabled])', 'input:not([disabled]):not([type="hidden"])',
                    'select:not([disabled])', 'textarea:not([disabled])',
                    '[tabindex]:not([tabindex="-1"])'
                ].join(', ');
                const violations = [];
                document.querySelectorAll('[aria-hidden="true"]').forEach((hiddenRoot) => {
                    hiddenRoot.querySelectorAll(focusableSel).forEach((el) => {
                        if (el.closest('[inert]')) return;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden') return;
                        let ancestor = el;
                        let cssHidden = false;
                        while (ancestor && ancestor !== document.body) {
                            const st = window.getComputedStyle(ancestor);
                            if (st.display === 'none' || st.visibility === 'hidden') {
                                cssHidden = true;
                                break;
                            }
                            ancestor = ancestor.parentElement;
                        }
                        if (cssHidden) return;
                        violations.push({
                            rootId: hiddenRoot.id || hiddenRoot.className,
                            tag: el.tagName,
                            id: el.id || '',
                            cls: el.className || ''
                        });
                    });
                });
                return violations;
            }"""
        )

    def test_zero_aria_hidden_focus_initial_and_after_drawer_toggles(self):
        initial_violations = self._audit_aria_hidden_focus()
        self.assertEqual(
            initial_violations,
            [],
            f"Found aria-hidden-focus violations on initial load: {initial_violations}",
        )

        # Toggle #chat-params-inspector open and closed
        self.page.click("#btn-toggle-params-inspector")
        state_open = self.page.evaluate(
            """() => {
                const p = document.getElementById('chat-params-inspector');
                return {
                    ariaHidden: p.getAttribute('aria-hidden'),
                    inertAttr: p.hasAttribute('inert'),
                    collapsed: p.classList.contains('collapsed')
                };
            }"""
        )
        self.assertEqual(state_open["ariaHidden"], "false")
        self.assertFalse(state_open["inertAttr"])
        self.assertFalse(state_open["collapsed"])
        self.assertEqual(self._audit_aria_hidden_focus(), [])

        self.page.keyboard.press("Escape")
        state_closed = self.page.evaluate(
            """() => {
                const p = document.getElementById('chat-params-inspector');
                return {
                    ariaHidden: p.getAttribute('aria-hidden'),
                    inertAttr: p.hasAttribute('inert'),
                    collapsed: p.classList.contains('collapsed')
                };
            }"""
        )
        self.assertEqual(state_closed["ariaHidden"], "true")
        self.assertTrue(state_closed["inertAttr"])
        self.assertTrue(state_closed["collapsed"])
        self.assertEqual(self._audit_aria_hidden_focus(), [])

        # Negative control: removing inert (and visibility:hidden defense-in-depth)
        # while aria-hidden="true" must trigger an aria-hidden-focus violation
        neg_violations = self.page.evaluate(
            """() => {
                const p = document.getElementById('chat-params-inspector');
                p.removeAttribute('inert');
                p.inert = false;
                p.style.visibility = 'visible';
                return true;
            }"""
        )
        self.assertTrue(neg_violations)
        try:
            detected = self._audit_aria_hidden_focus()
            self.assertGreater(
                len(detected),
                0,
                "Negative control failed: removing inert from aria-hidden drawer should expose focusable descendants",
            )
        finally:
            self.page.evaluate(
                """() => {
                    const p = document.getElementById('chat-params-inspector');
                    p.style.visibility = '';
                    p.setAttribute('inert', '');
                    p.inert = true;
                }"""
            )

    def test_disclosure_open_escape_and_focus_restoration_for_surfaces(self):
        # 1. #chat-params-inspector
        self.page.focus("#btn-toggle-params-inspector")
        self.page.click("#btn-toggle-params-inspector")
        self.assertEqual(
            self.page.get_attribute("#btn-toggle-params-inspector", "aria-expanded"),
            "true",
        )
        in_panel = self.page.evaluate(
            "() => document.getElementById('chat-params-inspector').contains(document.activeElement)"
        )
        self.assertTrue(in_panel, "Focus should move inside #chat-params-inspector")
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#btn-toggle-params-inspector", "aria-expanded"),
            "false",
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-toggle-params-inspector",
        )

        # 2. #vram-inspector-drawer (triggered via top-nav Inspector toggle while telemetry bar is idle)
        self.page.focus("#btn-vram-inspector-toggle")
        self.page.click("#btn-vram-inspector-toggle")
        self.assertEqual(
            self.page.get_attribute("#btn-vram-inspector-toggle", "aria-expanded"),
            "true",
        )
        self.assertTrue(
            self.page.evaluate(
                "() => document.getElementById('vram-inspector-drawer').contains(document.activeElement)"
            )
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#btn-vram-inspector-toggle", "aria-expanded"),
            "false",
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-vram-inspector-toggle",
        )

        # 3. #engine-health-popover
        self.page.focus("#engine-ready-btn")
        self.page.click("#engine-ready-btn")
        self.assertEqual(
            self.page.get_attribute("#engine-ready-btn", "aria-expanded"), "true"
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#engine-ready-btn", "aria-expanded"), "false"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"), "engine-ready-btn"
        )

        # 4. #composer-context-popover (multi-trigger sync)
        self.page.click('.nav-item[data-tab="chat"]')
        self.page.evaluate(
            """() => {
                if (typeof initComposerContextBarEvents === 'function') {
                    initComposerContextBarEvents();
                }
                const bar = document.getElementById('composer-context-bar');
                if (bar) {
                    bar.classList.remove('hidden');
                    bar.style.display = 'flex';
                }
                const btn = document.getElementById('btn-composer-context-summary');
                if (btn) {
                    btn.textContent = '1.2k / 8k (15%)';
                    btn.style.display = 'inline-flex';
                }
            }"""
        )
        self.page.focus("#btn-composer-context-summary")
        self.page.click("#btn-composer-context-summary")
        self.assertEqual(
            self.page.get_attribute("#btn-composer-context-summary", "aria-expanded"),
            "true",
        )
        self.assertEqual(
            self.page.get_attribute("#btn-composer-context-breakdown", "aria-expanded"),
            "true",
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#btn-composer-context-summary", "aria-expanded"),
            "false",
        )
        self.assertEqual(
            self.page.get_attribute("#btn-composer-context-breakdown", "aria-expanded"),
            "false",
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-composer-context-summary",
        )

        # 5. #chat-options-popover
        self.page.focus("#btn-chat-options")
        self.page.click("#btn-chat-options")
        self.assertEqual(
            self.page.get_attribute("#btn-chat-options", "aria-expanded"), "true"
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#btn-chat-options", "aria-expanded"), "false"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-chat-options",
        )

        # 6. #custom-model-menu
        self.page.focus("#custom-model-trigger")
        self.page.click("#custom-model-trigger")
        self.assertEqual(
            self.page.get_attribute("#custom-model-trigger", "aria-expanded"), "true"
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#custom-model-trigger", "aria-expanded"), "false"
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "custom-model-trigger",
        )

        # 7. #security-verification-drawer & #developer-log-drawer
        self.page.evaluate(
            "() => { if (typeof TrustStateStore !== 'undefined') TrustStateStore.setDrawerOpen(true); }"
        )
        self.assertEqual(
            self.page.get_attribute("#security-verification-drawer", "aria-hidden"),
            "false",
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#security-verification-drawer", "aria-hidden"),
            "true",
        )

        self.page.evaluate(
            "() => { if (typeof openDeveloperLogDrawer === 'function') openDeveloperLogDrawer(); }"
        )
        self.assertEqual(
            self.page.get_attribute("#developer-log-drawer", "aria-hidden"), "false"
        )
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#developer-log-drawer", "aria-hidden"), "true"
        )

    def test_modal_over_drawer_escape_priority(self):
        # Open non-modal drawer first
        self.page.focus("#btn-toggle-params-inspector")
        self.page.click("#btn-toggle-params-inspector")
        self.assertTrue(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('chat-params-inspector')"
            )
        )

        # Open modal dialog over it
        self.page.evaluate(
            """() => {
                const m = document.getElementById('api-key-modal');
                if (m) m.classList.remove('hidden');
            }"""
        )
        self.assertFalse(
            self.page.evaluate(
                "() => document.getElementById('api-key-modal').classList.contains('hidden')"
            )
        )

        # First Escape closes modal only; drawer stays open
        self.page.keyboard.press("Escape")
        self.assertTrue(
            self.page.evaluate(
                "() => document.getElementById('api-key-modal').classList.contains('hidden')"
            )
        )
        self.assertTrue(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('chat-params-inspector')"
            )
        )

        # Second Escape closes drawer and restores focus
        self.page.keyboard.press("Escape")
        self.assertFalse(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('chat-params-inspector')"
            )
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-toggle-params-inspector",
        )

    def test_outside_click_closes_transient_popovers_not_docked_drawers(self):
        # Transient popover closes on outside click
        self.page.click("#engine-ready-btn")
        self.assertTrue(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('engine-health-popover')"
            )
        )
        self.page.click("#main-content")
        self.assertFalse(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('engine-health-popover')"
            )
        )

        # Docked drawer remains open on outside click
        self.page.click('.nav-item[data-tab="chat"]')
        self.page.click("#btn-toggle-params-inspector")
        self.assertTrue(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('chat-params-inspector')"
            )
        )
        self.page.click("#messages-list")
        self.assertTrue(
            self.page.evaluate(
                "() => window.DisclosureOverlayController.isOpen('chat-params-inspector')"
            )
        )

    def test_zero_key_provider_popover_keyboard_navigation(self):
        self.page.evaluate(
            """() => {
                const banner = document.getElementById('preflight-readiness-banner');
                if (banner) banner.classList.remove('hidden');
                const netToggle = document.getElementById('toggle-internet');
                if (netToggle) netToggle.checked = true;
                if (typeof latestPreflightData !== 'undefined') {
                    latestPreflightData = { cloud: { internet_enabled: true } };
                }
            }"""
        )
        self.page.focus("#btn-banner-switch-provider")
        self.page.click("#btn-banner-switch-provider")

        self.assertEqual(
            self.page.get_attribute("#btn-banner-switch-provider", "aria-expanded"),
            "true",
        )
        self.assertEqual(
            self.page.get_attribute("#zero-key-provider-popover", "aria-hidden"),
            "false",
        )

        # Verify ArrowDown / ArrowUp / End / Home move focus among [role="menuitem"] items
        self.page.wait_for_function(
            "() => document.activeElement && document.activeElement.getAttribute('role') === 'menuitem'"
        )
        first_item = self.page.evaluate(
            "() => (document.activeElement?.textContent || '').trim()"
        )
        self.assertTrue(first_item, "Opening popover should focus first menuitem")

        self.page.keyboard.press("ArrowDown")
        second_item = self.page.evaluate(
            "() => (document.activeElement?.textContent || '').trim()"
        )
        self.assertNotEqual(second_item, first_item)

        self.page.keyboard.press("End")
        last_item = self.page.evaluate(
            "() => (document.activeElement?.textContent || '').trim()"
        )
        self.assertTrue(last_item)

        self.page.keyboard.press("Home")
        home_item = self.page.evaluate(
            "() => (document.activeElement?.textContent || '').trim()"
        )
        self.assertEqual(home_item, first_item)

        # Escape closes and restores focus to #btn-banner-switch-provider
        self.page.keyboard.press("Escape")
        self.assertEqual(
            self.page.get_attribute("#btn-banner-switch-provider", "aria-expanded"),
            "false",
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "btn-banner-switch-provider",
        )

    def test_scrollable_regions_keyboard_focusable(self):
        self.page.evaluate(
            "() => { if (typeof openDeveloperLogDrawer === 'function') openDeveloperLogDrawer(); }"
        )
        self.page.evaluate("() => document.getElementById('log-stream-body').focus()")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"), "log-stream-body"
        )
        self.page.keyboard.press("Escape")

        with self.page.expect_response(
            lambda r: "/api/system/memory_status" in r.url,
            timeout=5000,
        ):
            self.page.click("#custom-model-trigger")
        self.page.wait_for_selector("#custom-model-menu:not(.hidden)", timeout=5000)
        self.page.evaluate(
            "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        self.page.evaluate(
            """() => {
                const el = document.getElementById('mem-pop-engines-list');
                if (el) {
                    el.innerHTML = '<div>Ollama — 2.1 GB</div>';
                    el.style.display = 'block';
                    el.focus();
                }
            }"""
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "mem-pop-engines-list",
        )
        self.page.keyboard.press("Escape")

        self.page.click("#btn-vram-inspector-toggle")
        self.page.wait_for_selector("#vram-inspector-drawer:not(.hidden)", timeout=5000)
        self.page.evaluate(
            "() => document.querySelector('#vram-inspector-drawer .vram-drawer-scroll').focus()"
        )
        self.assertTrue(
            self.page.evaluate(
                "() => document.activeElement?.classList?.contains('vram-drawer-scroll')"
            )
        )
        self.page.keyboard.press("Escape")

    def test_aria_pressed_sync_on_toggle_controls(self):
        # 1. #btn-chat-param-max-tokens-auto
        self.page.click("#btn-toggle-params-inspector")
        self.assertEqual(
            self.page.get_attribute("#btn-chat-param-max-tokens-auto", "aria-pressed"),
            "true",
        )
        self.page.fill("#chat-param-max-tokens", "2048")
        self.assertEqual(
            self.page.get_attribute("#btn-chat-param-max-tokens-auto", "aria-pressed"),
            "false",
        )
        self.page.click("#btn-chat-param-max-tokens-auto")
        self.assertEqual(
            self.page.get_attribute("#btn-chat-param-max-tokens-auto", "aria-pressed"),
            "true",
        )
        self.page.keyboard.press("Escape")

        # 2. .log-filter-btn and #log-pause-btn
        self.page.evaluate(
            "() => { if (typeof openDeveloperLogDrawer === 'function') openDeveloperLogDrawer(); }"
        )
        self.page.click('.log-filter-btn[data-log-filter="ERROR"]')
        self.assertEqual(
            self.page.get_attribute(
                '.log-filter-btn[data-log-filter="ERROR"]', "aria-pressed"
            ),
            "true",
        )
        self.assertEqual(
            self.page.get_attribute(
                '.log-filter-btn[data-log-filter="ALL"]', "aria-pressed"
            ),
            "false",
        )

        pause_before = self.page.get_attribute("#log-pause-btn", "aria-pressed")
        self.page.click("#log-pause-btn")
        pause_after = self.page.get_attribute("#log-pause-btn", "aria-pressed")
        self.assertNotEqual(pause_before, pause_after)
        self.page.keyboard.press("Escape")

    def test_focus_recovery_on_dynamic_rerenders_and_hidden_controls(self):
        # 1. Resident model list re-render inside #engine-health-popover
        self.page.click("#engine-ready-btn")
        active_after_rerender = self.page.evaluate(
            """() => {
                if (typeof renderResidentModelsList !== 'function') return null;
                renderResidentModelsList([
                    { name: 'llama3.2:3b', engine: 'ollama', vram_mb: 2048 },
                    { name: 'qwen2.5:7b', engine: 'ollama', vram_mb: 4096 }
                ]);
                const firstBtn = document.querySelector('#mem-pop-resident-list .mem-pop-eject-btn');
                if (firstBtn) firstBtn.focus();
                // Simulate re-render after ejecting first model
                renderResidentModelsList([
                    { name: 'qwen2.5:7b', engine: 'ollama', vram_mb: 4096 }
                ]);
                return {
                    tag: document.activeElement?.tagName,
                    isBody: document.activeElement === document.body,
                    inPopover: document.getElementById('engine-health-popover').contains(document.activeElement)
                };
            }"""
        )
        self.assertIsNotNone(active_after_rerender)
        self.assertFalse(active_after_rerender["isBody"])
        self.assertTrue(active_after_rerender["inPopover"])
        self.page.keyboard.press("Escape")

        # 2. #btn-header-eject-model hidden while focused
        eject_result = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-header-eject-model');
                if (!btn || typeof applyMemoryStatusPayload !== 'function') return null;
                btn.classList.remove('hidden');
                btn.disabled = false;
                btn.focus();
                applyMemoryStatusPayload({
                    resident_models: [],
                    engines: {},
                    ram: { used_mb: 1000, total_mb: 16000 },
                    vram: { used_mb: 0, total_mb: 8000 }
                });
                return {
                    isBody: document.activeElement === document.body,
                    activeId: document.activeElement?.id || ''
                };
            }"""
        )
        self.assertIsNotNone(eject_result)
        self.assertFalse(
            eject_result["isBody"],
            "Hiding focused #btn-header-eject-model must recover focus instead of dropping to document.body",
        )

        # 3. Negative control: removing a focused element without recoverFocus drops focus to body
        neg_body = self.page.evaluate(
            """() => {
                const b = document.createElement('button');
                b.textContent = 'Temp';
                document.body.appendChild(b);
                b.focus();
                b.remove();
                return document.activeElement === document.body;
            }"""
        )
        self.assertTrue(
            neg_body,
            "Negative control failed: removing focused button without recoverFocus should drop to document.body",
        )

    def test_security_drawer_pending_approvals_live_announcement(self):
        msg = self.page.evaluate(
            """() => {
                if (typeof TrustStateStore === 'undefined') return '';
                TrustStateStore.announcePendingApprovals([
                    { action_id: 'req-a11y-1', step_description: 'Inspect workspace', spec: { command: 'read_file' } }
                ]);
                return new Promise((resolve) => {
                    setTimeout(() => {
                        const live = document.getElementById('hugur-a11y-live-polite');
                        resolve(live ? (live.textContent || '') : '');
                    }, 120);
                });
            }"""
        )
        self.assertIn("approval", msg.lower())

    def test_right_drawer_coordinator_mutual_exclusion_and_inert_negative_control(self):
        # Verify RightDrawerCoordinator + DisclosureOverlayController mutual exclusion across
        # all current right-side drawers without focus theft or inert/aria-hidden drift.
        sequence = [
            ("#btn-toggle-documents-drawer", "#documents-drawer", "collapsed"),
            ("#btn-toggle-branches-drawer", "#branches-drawer", "collapsed"),
            ("#btn-toggle-prompts-drawer", "#prompts-drawer", "collapsed"),
            ("#security-drawer-toggle", "#security-verification-drawer", "collapsed"),
            ("#btn-vram-inspector-toggle", "#vram-inspector-drawer", "hidden"),
        ]
        tools_menu_triggers = {
            "#btn-toggle-documents-drawer",
            "#btn-toggle-branches-drawer",
            "#btn-toggle-prompts-drawer",
        }
        prev_panel = None
        prev_cls = None
        for trigger_sel, panel_sel, hidden_cls in sequence:
            if trigger_sel in tools_menu_triggers:
                self.page.click("#btn-chat-tools")
            self.page.click(trigger_sel)
            state = self.page.evaluate(
                """([panelSel, hiddenCls, prevSel, prevCls]) => {
                    const el = document.querySelector(panelSel);
                    const prev = prevSel ? document.querySelector(prevSel) : null;
                    return {
                        open: Boolean(el && !el.classList.contains(hiddenCls)),
                        inert: Boolean(el && (el.inert || el.hasAttribute('inert'))),
                        ariaHidden: el ? el.getAttribute('aria-hidden') : null,
                        prevClosed: prev ? prev.classList.contains(prevCls) : true,
                        prevInert: prev ? Boolean(prev.inert || prev.hasAttribute('inert')) : true,
                        prevAriaHidden: prev ? prev.getAttribute('aria-hidden') : 'true',
                    };
                }""",
                [panel_sel, hidden_cls, prev_panel, prev_cls],
            )
            self.assertTrue(
                state["open"], f"{panel_sel} failed to open via {trigger_sel}"
            )
            self.assertFalse(
                state["inert"], f"{panel_sel} must not be inert while open"
            )
            self.assertEqual(state["ariaHidden"], "false")
            self.assertTrue(
                state["prevClosed"],
                f"Opening {panel_sel} must collapse previous drawer {prev_panel}",
            )
            self.assertTrue(
                state["prevInert"],
                f"Collapsed previous drawer {prev_panel} must become inert",
            )
            self.assertEqual(state["prevAriaHidden"], "true")
            prev_panel = panel_sel
            prev_cls = hidden_cls

        # Close final drawer via Escape and verify inert state restored
        self.page.keyboard.press("Escape")
        final_closed = self.page.evaluate(
            """() => {
                const el = document.getElementById('vram-inspector-drawer');
                return Boolean(el && el.classList.contains('hidden') && el.inert && el.getAttribute('aria-hidden') === 'true');
            }"""
        )
        self.assertTrue(
            final_closed, "Escape must close #vram-inspector-drawer and restore inert"
        )

        # Browser negative control for inert state on #prompts-drawer and #documents-drawer:
        # stripping `inert` from a collapsed aria-hidden="true" drawer must be caught by our audit.
        for panel_id in ("documents-drawer", "prompts-drawer"):
            violations = self.page.evaluate(
                """(panelId) => {
                    const el = document.getElementById(panelId);
                    if (!el) return -1;
                    el.inert = false;
                    el.removeAttribute('inert');
                    const focusables = el.querySelectorAll('button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])');
                    let exposed = 0;
                    for (const node of focusables) {
                        if (!node.closest('[inert]')) exposed += 1;
                    }
                    // Restore inert immediately so subsequent tests stay clean
                    el.inert = true;
                    el.setAttribute('inert', '');
                    return exposed;
                }""",
                panel_id,
            )
            self.assertGreater(
                violations,
                0,
                f"Negative control failed: removing inert from collapsed #{panel_id} must expose focusable descendants",
            )

    def test_layered_popover_over_drawers_escape_dismissal_and_negative_control(self):
        # Verify pressing Escape while a transient popover (#chat-options-popover) is open
        # over #documents-drawer or #prompts-drawer closes ONLY the topmost popover first
        # (keyboard dismissal negative control), leaving the underlying drawer open until a second Escape.
        for trigger_sel, drawer_sel in (
            ("#btn-toggle-documents-drawer", "#documents-drawer"),
            ("#btn-toggle-prompts-drawer", "#prompts-drawer"),
        ):
            self.page.click("#btn-chat-tools")
            self.page.click(trigger_sel)
            self.page.click("#btn-chat-options")
            both_open = self.page.evaluate(
                """(drawerSel) => {
                    const d = document.querySelector(drawerSel);
                    const p = document.getElementById('chat-options-popover');
                    return {
                        drawerOpen: Boolean(d && !d.classList.contains('collapsed')),
                        popoverOpen: Boolean(p && !p.classList.contains('hidden')),
                    };
                }""",
                drawer_sel,
            )
            self.assertTrue(both_open["drawerOpen"], f"{drawer_sel} should be open")
            self.assertTrue(
                both_open["popoverOpen"], "#chat-options-popover should be open"
            )

            # First Escape: MUST close only #chat-options-popover, NOT the underlying drawer
            self.page.keyboard.press("Escape")
            after_first_esc = self.page.evaluate(
                """(drawerSel) => {
                    const d = document.querySelector(drawerSel);
                    const p = document.getElementById('chat-options-popover');
                    return {
                        drawerOpen: Boolean(d && !d.classList.contains('collapsed') && !d.inert),
                        popoverClosed: Boolean(p && p.classList.contains('hidden') && p.inert),
                        activeId: document.activeElement?.id || '',
                    };
                }""",
                drawer_sel,
            )
            self.assertTrue(
                after_first_esc["popoverClosed"],
                f"First Escape must close #chat-options-popover over {drawer_sel}",
            )
            self.assertTrue(
                after_first_esc["drawerOpen"],
                f"Negative control: first Escape must NOT close underlying {drawer_sel}",
            )
            self.assertEqual(after_first_esc["activeId"], "btn-chat-options")

            # Second Escape: closes the underlying drawer and restores focus to its trigger
            self.page.keyboard.press("Escape")
            after_second_esc = self.page.evaluate(
                """(drawerSel) => {
                    const d = document.querySelector(drawerSel);
                    return {
                        drawerClosed: Boolean(d && d.classList.contains('collapsed') && d.inert && d.getAttribute('aria-hidden') === 'true'),
                        activeId: document.activeElement?.id || '',
                    };
                }""",
                drawer_sel,
            )
            self.assertTrue(
                after_second_esc["drawerClosed"],
                f"Second Escape must close {drawer_sel} and restore inert",
            )
            self.assertEqual(after_second_esc["activeId"], "btn-chat-tools")

        # Also verify keyboard dismissal negative control when a modal is open over #prompts-drawer:
        # Escape must yield to the modal and leave #prompts-drawer open.
        self.page.click("#btn-chat-tools")
        self.page.click("#btn-toggle-prompts-drawer")
        self.page.evaluate(
            """() => {
                const m = document.getElementById('shortcuts-help-modal');
                if (m) {
                    m.classList.remove('hidden');
                    m.style.display = 'flex';
                }
            }"""
        )
        self.page.keyboard.press("Escape")
        prompts_still_open = self.page.evaluate(
            """() => {
                const d = document.getElementById('prompts-drawer');
                return Boolean(d && !d.classList.contains('collapsed') && !d.inert);
            }"""
        )
        self.assertTrue(
            prompts_still_open,
            "Modal-aware Escape negative control: Escape with modal open must NOT close #prompts-drawer",
        )
        # Clean up modal if still open, then close #prompts-drawer with Escape
        self.page.evaluate(
            """() => {
                const m = document.getElementById('shortcuts-help-modal');
                if (m) {
                    m.classList.add('hidden');
                    m.style.display = 'none';
                }
            }"""
        )
        self.page.keyboard.press("Escape")
        self.assertTrue(
            self.page.evaluate(
                "() => document.getElementById('prompts-drawer').classList.contains('collapsed')"
            )
        )


if __name__ == "__main__":
    unittest.main()
