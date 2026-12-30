"""
Automated DOM and browser accessibility regression tests for HUGUR Desktop UI.

Verifies:
1. Zero duplicate element IDs in desktop/ui/index.html.
2. Required dialog ARIA attributes (role="dialog", aria-modal="true", aria-labelledby)
   on all 12 .modal-backdrop dialogs, with aria-labelledby referencing existing IDs.
3. Descriptive aria-label on all 26 icon-only / symbol-only buttons, and
   aria-hidden="true" on their decorative <svg> icons.
4. Behavioral keyboard navigation & focus management in headless Chromium:
   - Escape closes all 12 modals via their existing close handlers (preserving
     side effects for #online-consent-modal, #pai-dialog-modal, #model-install-modal,
     and #update-modal).
   - Tab and Shift+Tab trap focus within open modals and restore trigger focus on close,
     with safe fallbacks when triggers detach or dialogs have no focusable children.
   - #btn-toggle-modal-key-visibility and #btn-toggle-key-visibility toggle their
     respective inputs independently.
   - #hugur-mcp-app-drawer has dialog ARIA attributes, moves focus on open,
     traps Tab cycling, closes on Escape, and restores trigger focus on close.
"""

import json
import threading
import unittest
from collections import Counter
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _DesktopHtmlInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.elements_by_id = {}
        self.modals = []
        self.buttons = []
        self._cur_btn = None
        self._btn_depth = 0

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        line = self.getpos()[0]
        if "id" in d:
            self.ids.append((d["id"], tag, line))
            self.elements_by_id[d["id"]] = (tag, d, line)
        cls = d.get("class", "")
        if "modal-backdrop" in cls.split():
            self.modals.append((line, d))
        if tag == "button":
            self._cur_btn = {
                "line": line,
                "attrs": d,
                "text": "",
                "svgs": [],
            }
            self._btn_depth = 1
        elif self._cur_btn is not None:
            self._btn_depth += 1
            if tag == "svg":
                self._cur_btn["svgs"].append(d)

    def handle_data(self, data):
        if self._cur_btn is not None:
            self._cur_btn["text"] += data

    def handle_endtag(self, tag):
        if self._cur_btn is not None:
            self._btn_depth -= 1
            if self._btn_depth == 0:
                self.buttons.append(self._cur_btn)
                self._cur_btn = None


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for browser tests."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        # Silence HTTP request logs during tests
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
            if path == "/api/mcp_apps/resource":
                return self._send_json(
                    {
                        "success": True,
                        "resource": {
                            "uri": "ui://hugur/hardware-resource-inspector",
                            "title": "Hardware Resource Inspector",
                            "html": "",
                        },
                    }
                )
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


class TestDesktopHtmlAccessibilityStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.inspector = _DesktopHtmlInspector()
        cls.inspector.feed(cls.html_text)
        cls.all_id_set = {id_ for id_, _, _ in cls.inspector.ids}

    def test_zero_duplicate_ids_and_distinct_key_toggle_ids(self):
        counts = Counter(id_ for id_, _, _ in self.inspector.ids)
        duplicates = {k: v for k, v in counts.items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate element IDs found in desktop/ui/index.html: {duplicates}",
        )
        self.assertIn("btn-toggle-key-visibility", self.all_id_set)
        self.assertIn("btn-toggle-modal-key-visibility", self.all_id_set)

    def test_all_modals_have_required_dialog_aria_attributes(self):
        self.assertEqual(
            len(self.inspector.modals),
            19,
            f"Expected 19 .modal-backdrop dialogs, found {len(self.inspector.modals)}",
        )
        alertdialog_ids = {
            "model-delete-confirm-modal",
            "api-key-remove-modal",
            "settings-reset-confirm-modal",
        }
        expected_describedby = {
            "model-delete-confirm-modal": "model-delete-modal-desc",
            "api-key-remove-modal": "remove-key-modal-desc",
            "settings-reset-confirm-modal": "settings-reset-modal-desc",
            "online-consent-modal": "online-consent-lead",
            "pai-dialog-modal": "pai-dialog-message",
            "mcp-secret-modal": "mcp-secret-storage-notice",
        }
        for line, attrs in self.inspector.modals:
            modal_id = attrs.get("id", f"<line {line}>")
            expected_role = "alertdialog" if modal_id in alertdialog_ids else "dialog"
            self.assertEqual(
                attrs.get("role"),
                expected_role,
                f"Modal {modal_id} (L{line}) expected role='{expected_role}'",
            )
            self.assertEqual(
                attrs.get("aria-modal"),
                "true",
                f"Modal {modal_id} (L{line}) missing aria-modal='true'",
            )
            labelled_by = attrs.get("aria-labelledby")
            self.assertTrue(
                labelled_by and labelled_by.strip(),
                f"Modal {modal_id} (L{line}) missing aria-labelledby",
            )
            self.assertIn(
                labelled_by,
                self.all_id_set,
                f"Modal {modal_id} (L{line}) aria-labelledby='{labelled_by}' does not reference an existing ID",
            )
            if modal_id in expected_describedby:
                described_by = attrs.get("aria-describedby")
                self.assertEqual(
                    described_by,
                    expected_describedby[modal_id],
                    f"Modal {modal_id} (L{line}) aria-describedby mismatch",
                )
                self.assertIn(
                    described_by,
                    self.all_id_set,
                    f"Modal {modal_id} (L{line}) aria-describedby='{described_by}' does not reference an existing ID",
                )

    def test_all_icon_only_buttons_have_aria_label_and_hidden_svg(self):
        icon_only = [
            b
            for b in self.inspector.buttons
            if not any(ch.isalnum() for ch in " ".join(b["text"].split()))
        ]
        self.assertGreaterEqual(
            len(icon_only),
            26,
            f"Expected at least 26 icon-only buttons, found {len(icon_only)}",
        )
        for btn in icon_only:
            btn_id = btn["attrs"].get("id", f"<line {btn['line']}>")
            aria_label = btn["attrs"].get("aria-label", "")
            self.assertTrue(
                aria_label.strip(),
                f"Icon-only button {btn_id} (L{btn['line']}) is missing aria-label",
            )
            for svg_attrs in btn["svgs"]:
                self.assertEqual(
                    svg_attrs.get("aria-hidden"),
                    "true",
                    f"Decorative <svg> inside icon-only button {btn_id} (L{btn['line']}) missing aria-hidden='true'",
                )

    def test_mcp_inspector_server_strip_omits_static_tablist_role(self):
        # Empty/loading placeholder div inside #mcp-inspector-server-strip must not
        # be wrapped in static role="tablist" (WCAG 2.2 SC 1.3.1 / aria-required-children).
        import re

        m = re.search(
            r'<div[^>]*\bid="mcp-inspector-server-strip"[^>]*>',
            self.html_text,
        )
        self.assertIsNotNone(m, "#mcp-inspector-server-strip not found in index.html")
        tag = m.group(0)
        self.assertNotIn('role="tablist"', tag)
        self.assertNotIn('aria-label="Configured MCP Servers"', tag)

    def test_command_palette_combobox_and_listbox_aria_attributes(self):
        self.assertIn("command-palette-input", self.inspector.elements_by_id)
        self.assertIn("command-palette-list", self.inspector.elements_by_id)
        _, input_attrs, _ = self.inspector.elements_by_id["command-palette-input"]
        _, list_attrs, _ = self.inspector.elements_by_id["command-palette-list"]
        self.assertEqual(input_attrs.get("role"), "combobox")
        self.assertEqual(input_attrs.get("aria-autocomplete"), "list")
        self.assertEqual(input_attrs.get("aria-expanded"), "false")
        self.assertEqual(input_attrs.get("aria-controls"), "command-palette-list")
        self.assertTrue((input_attrs.get("aria-label") or "").strip())
        self.assertEqual(list_attrs.get("role"), "listbox")
        self.assertTrue((list_attrs.get("aria-label") or "").strip())


class TestDesktopModalAndDrawerBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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
            # Wait for DOMContentLoaded startup handlers to wire modals and controller
            cls.page.wait_for_function(
                "() => window._modalA11yInitialized === true || document.querySelector('#api-key-modal')?.getAttribute('tabindex') === '-1'",
                timeout=15000,
            )
            # Hide startup overlay if still visible and pin mock API base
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
    def tearDownClass(cls):
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        cls.browser = None
        cls.pw = None
        if getattr(cls, "server", None):
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None

    def _is_hidden(self, modal_id):
        return self.page.evaluate(
            """(id) => {
                const m = document.getElementById(id);
                return !m || m.classList.contains('hidden') || m.style.display === 'none';
            }""",
            modal_id,
        )

    def test_modal_and_cloud_key_visibility_toggles_are_independent(self):
        # Open #api-key-modal
        self.page.evaluate(
            """() => {
                const m = document.getElementById('api-key-modal');
                m.classList.remove('hidden');
                m.style.display = 'flex';
                document.getElementById('cfg-api-key').type = 'password';
                document.getElementById('key-modal-input').type = 'password';
            }"""
        )
        # Click modal toggle button
        self.page.click("#btn-toggle-modal-key-visibility")
        types = self.page.evaluate(
            """() => ({
                modal: document.getElementById('key-modal-input').type,
                cloud: document.getElementById('cfg-api-key').type,
            })"""
        )
        self.assertEqual(types["modal"], "text")
        self.assertEqual(types["cloud"], "password")

        # Click modal toggle button again -> back to password
        self.page.click("#btn-toggle-modal-key-visibility")
        self.assertEqual(
            self.page.evaluate("() => document.getElementById('key-modal-input').type"),
            "password",
        )

        # Close modal via Escape
        self.page.keyboard.press("Escape")
        self.assertTrue(self._is_hidden("api-key-modal"))

        # Click Cloud form toggle button directly -> toggles cfg-api-key only
        self.page.evaluate(
            "() => document.getElementById('btn-toggle-key-visibility').click()"
        )
        types_after_cloud = self.page.evaluate(
            """() => ({
                modal: document.getElementById('key-modal-input').type,
                cloud: document.getElementById('cfg-api-key').type,
            })"""
        )
        self.assertEqual(types_after_cloud["cloud"], "text")
        self.assertEqual(types_after_cloud["modal"], "password")

    def test_tab_focus_trap_and_focus_restoration(self):
        # Focus a trigger button outside the modal
        self.page.evaluate("() => document.getElementById('btn-send').focus()")
        self.page.evaluate(
            """() => {
                const m = document.getElementById('api-key-remove-modal');
                m.classList.remove('hidden');
                m.style.display = 'flex';
            }"""
        )
        # Focus should move inside #api-key-remove-modal onto the safe cancel button
        self.page.wait_for_function(
            "() => document.getElementById('api-key-remove-modal').contains(document.activeElement)"
        )
        initial_id = self.page.evaluate("() => document.activeElement.id")
        self.assertEqual(initial_id, "btn-cancel-remove-key-modal")

        # Shift+Tab from cancel reaches first focusable element (#btn-close-remove-key-modal)
        self.page.keyboard.press("Shift+Tab")
        first_id = self.page.evaluate("() => document.activeElement.id")
        self.assertEqual(first_id, "btn-close-remove-key-modal")

        # Shift+Tab from first focusable element wraps to last focusable element
        self.page.keyboard.press("Shift+Tab")
        wrapped_last_id = self.page.evaluate("() => document.activeElement.id")
        self.assertEqual(wrapped_last_id, "btn-confirm-remove-key-modal")

        # Tab from last focusable element wraps back to first focusable element
        self.page.keyboard.press("Tab")
        wrapped_first_id = self.page.evaluate("() => document.activeElement.id")
        self.assertEqual(wrapped_first_id, "btn-close-remove-key-modal")

        # Escape closes modal and restores focus to trigger (#btn-send)
        self.page.keyboard.press("Escape")
        self.assertTrue(self._is_hidden("api-key-remove-modal"))
        restored_id = self.page.evaluate("() => document.activeElement.id")
        self.assertEqual(restored_id, "btn-send")

    def test_escape_closes_all_11_modals_and_preserves_custom_side_effects(self):
        # 1. #online-consent-modal resets toggle-internet.checked = false when dismissed
        self.page.evaluate(
            """() => {
                const tog = document.getElementById('toggle-internet');
                tog.checked = true;
                tog.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
        self.assertFalse(self._is_hidden("online-consent-modal"))
        self.page.keyboard.press("Escape")
        self.assertTrue(self._is_hidden("online-consent-modal"))
        self.assertFalse(
            self.page.evaluate(
                "() => document.getElementById('toggle-internet').checked"
            )
        )

        # 2. #pai-dialog-modal resolves confirm promise with false and prompt promise with null
        confirm_res = self.page.evaluate(
            """async () => {
                const p = showPaiConfirm({ title: 'Test Confirm', message: 'Proceed?' });
                await new Promise(r => setTimeout(r, 30));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                return await p;
            }"""
        )
        self.assertIs(confirm_res, False)
        self.assertTrue(self._is_hidden("pai-dialog-modal"))

        prompt_res = self.page.evaluate(
            """async () => {
                const p = showPaiPrompt({ title: 'Test Prompt', message: 'Enter text' });
                await new Promise(r => setTimeout(r, 30));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                return await p;
            }"""
        )
        self.assertIsNone(prompt_res)
        self.assertTrue(self._is_hidden("pai-dialog-modal"))

        # 3. #model-install-modal hides without cancelling active background downloads
        install_state = self.page.evaluate(
            """() => {
                isModelDownloading = true;
                const m = document.getElementById('model-install-modal');
                m.classList.remove('hidden');
                m.style.display = 'flex';
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                const hidden = m.classList.contains('hidden') || m.style.display === 'none';
                const stillDownloading = isModelDownloading;
                isModelDownloading = false;
                return { hidden, stillDownloading };
            }"""
        )
        self.assertTrue(install_state["hidden"])
        self.assertTrue(install_state["stillDownloading"])

        # 4. #update-modal hides without cancelling active downloads
        self.page.evaluate(
            "() => document.getElementById('update-modal').classList.remove('hidden')"
        )
        self.page.keyboard.press("Escape")
        self.assertTrue(self._is_hidden("update-modal"))

        # 5. All remaining modals close on Escape
        remaining = [
            "preflight-modal",
            "model-delete-confirm-modal",
            "settings-reset-confirm-modal",
            "writing-style-modal",
            "api-key-modal",
            "api-key-remove-modal",
            "skill-distill-modal",
        ]
        for modal_id in remaining:
            self.page.evaluate(
                """(id) => {
                    const m = document.getElementById(id);
                    m.classList.remove('hidden');
                    m.style.display = 'flex';
                }""",
                modal_id,
            )
            self.page.keyboard.press("Escape")
            self.assertTrue(
                self._is_hidden(modal_id),
                f"Modal #{modal_id} did not close on Escape",
            )

    def test_focus_fallbacks_for_detached_trigger_and_no_focusable_children(self):
        # Detached trigger fallback -> document.body without throwing
        result = self.page.evaluate(
            """async () => {
                const tempBtn = document.createElement('button');
                tempBtn.id = 'temp-detached-trigger';
                tempBtn.textContent = 'Temp';
                document.body.appendChild(tempBtn);
                tempBtn.focus();

                const m = document.getElementById('writing-style-modal');
                m.classList.remove('hidden');
                await new Promise(r => setTimeout(r, 20));
                tempBtn.remove();

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));
                return {
                    hidden: m.classList.contains('hidden'),
                    activeTag: document.activeElement ? document.activeElement.tagName : null,
                };
            }"""
        )
        self.assertTrue(result["hidden"])
        self.assertEqual(result["activeTag"], "BODY")

        # Dialog with no focusable children -> falls back to modal container (tabindex="-1")
        no_focus_res = self.page.evaluate(
            """async () => {
                const m = document.getElementById('preflight-modal');
                const buttons = Array.from(m.querySelectorAll('button'));
                buttons.forEach(b => { b.disabled = true; });
                m.classList.remove('hidden');
                await new Promise(r => setTimeout(r, 20));
                const activeOnOpen = document.activeElement ? document.activeElement.id : null;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
                const activeOnTab = document.activeElement ? document.activeElement.id : null;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                buttons.forEach(b => { b.disabled = false; });
                return { activeOnOpen, activeOnTab, hidden: m.classList.contains('hidden') };
            }"""
        )
        self.assertEqual(no_focus_res["activeOnOpen"], "preflight-modal")
        self.assertEqual(no_focus_res["activeOnTab"], "preflight-modal")
        self.assertTrue(no_focus_res["hidden"])

    def test_escape_cannot_bypass_confirmation_close_handler_or_leave_stale_state(self):
        # 1. Negative control on #online-consent-modal: when close/cancel handlers are
        #    disabled, Escape must NOT raw-hide the confirmation modal or bypass the
        #    handler; once enabled, Escape must close via the handler and clear state.
        online_res = self.page.evaluate(
            """async () => {
                const tog = document.getElementById('toggle-internet');
                const modal = document.getElementById('online-consent-modal');
                const btnClose = document.getElementById('btn-close-online-consent-modal');
                const btnCancel = document.getElementById('btn-cancel-online-consent-modal');
                const btnConfirm = document.getElementById('btn-confirm-online-consent-modal');

                tog.checked = true;
                tog.dispatchEvent(new Event('change', { bubbles: true }));
                await new Promise(r => setTimeout(r, 20));

                btnClose.disabled = true;
                btnCancel.disabled = true;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));

                const blockedStillVisible = !modal.classList.contains('hidden') && modal.style.display !== 'none';
                const blockedFocusInside = modal.contains(document.activeElement);

                btnClose.disabled = false;
                btnCancel.disabled = false;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));

                const closedAfterEnable = modal.classList.contains('hidden') || modal.style.display === 'none';
                const toggleReset = tog.checked === false;

                // Clicking confirm after Escape must not apply stale pendingOnlineConsentMode
                btnConfirm.click();
                await new Promise(r => setTimeout(r, 20));
                const staleConfirmApplied = tog.checked === true;

                return {
                    blockedStillVisible,
                    blockedFocusInside,
                    closedAfterEnable,
                    toggleReset,
                    staleConfirmApplied,
                };
            }"""
        )
        self.assertTrue(online_res["blockedStillVisible"])
        self.assertTrue(online_res["blockedFocusInside"])
        self.assertTrue(online_res["closedAfterEnable"])
        self.assertTrue(online_res["toggleReset"])
        self.assertFalse(online_res["staleConfirmApplied"])

        # 2. Negative control on #pai-dialog-modal: when close/cancel buttons are
        #    disabled, Escape must NOT raw-hide the dialog or orphan _paiModalActiveClose;
        #    once enabled, Escape must resolve the confirm promise with false and clear state.
        pai_res = self.page.evaluate(
            """async () => {
                const modal = document.getElementById('pai-dialog-modal');
                const btnClose = document.getElementById('pai-dialog-close');
                const btnCancel = document.getElementById('pai-dialog-cancel');
                let settled = false;
                let resolvedValue = 'UNSET';
                const p = showPaiConfirm({
                    title: 'Confirm Security Action',
                    message: 'Proceed with protected action?',
                }).then((val) => {
                    settled = true;
                    resolvedValue = val;
                    return val;
                });
                await new Promise(r => setTimeout(r, 20));

                btnClose.disabled = true;
                btnCancel.disabled = true;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));

                const blockedStillVisible = !modal.classList.contains('hidden') && modal.style.display !== 'none';
                const blockedSettled = settled;
                const blockedHasActiveClose = typeof _paiModalActiveClose === 'function';

                btnClose.disabled = false;
                btnCancel.disabled = false;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await p;
                await new Promise(r => setTimeout(r, 20));

                return {
                    blockedStillVisible,
                    blockedSettled,
                    blockedHasActiveClose,
                    resolvedValue,
                    activeCloseAfterEscape: _paiModalActiveClose,
                    hiddenAfterEscape: modal.classList.contains('hidden') || modal.style.display === 'none',
                };
            }"""
        )
        self.assertTrue(pai_res["blockedStillVisible"])
        self.assertFalse(pai_res["blockedSettled"])
        self.assertTrue(pai_res["blockedHasActiveClose"])
        self.assertIs(pai_res["resolvedValue"], False)
        self.assertIsNone(pai_res["activeCloseAfterEscape"])
        self.assertTrue(pai_res["hiddenAfterEscape"])

        # 3. Stale confirmation state check on #model-delete-confirm-modal and #api-key-remove-modal
        stale_res = self.page.evaluate(
            """async () => {
                pendingDeleteModel = 'llama3:latest';
                pendingDeleteBtn = document.getElementById('btn-send');
                const delModal = document.getElementById('model-delete-confirm-modal');
                delModal.classList.remove('hidden');
                delModal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 20));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));
                const delHidden = delModal.classList.contains('hidden') || delModal.style.display === 'none';
                const delModelCleared = pendingDeleteModel === null;
                const delBtnCleared = pendingDeleteBtn === null;

                pendingRemoveProviderId = 'openai';
                pendingRemoveProviderName = 'OpenAI';
                const remModal = document.getElementById('api-key-remove-modal');
                remModal.classList.remove('hidden');
                remModal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 20));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));
                const remHidden = remModal.classList.contains('hidden') || remModal.style.display === 'none';
                const remIdCleared = pendingRemoveProviderId === null;
                const remNameCleared = pendingRemoveProviderName === null;

                return {
                    delHidden,
                    delModelCleared,
                    delBtnCleared,
                    remHidden,
                    remIdCleared,
                    remNameCleared,
                };
            }"""
        )
        self.assertTrue(stale_res["delHidden"])
        self.assertTrue(stale_res["delModelCleared"])
        self.assertTrue(stale_res["delBtnCleared"])
        self.assertTrue(stale_res["remHidden"])
        self.assertTrue(stale_res["remIdCleared"])
        self.assertTrue(stale_res["remNameCleared"])

    def test_mcp_app_drawer_aria_focus_trap_and_escape(self):
        self.page.evaluate("() => document.getElementById('btn-send').focus()")
        drawer_info = self.page.evaluate(
            """async () => {
                await window.HugurMcpAppHost.openPane('ui://hugur/hardware-resource-inspector', {
                    cpu: { physical_cores: 8, logical_cores: 16, load_pct: 12 },
                    memory: { avail_phys_mb: 16384, total_phys_mb: 32768, memory_load_pct: 50 },
                });
                const d = document.getElementById('hugur-mcp-app-drawer');
                return {
                    role: d.getAttribute('role'),
                    ariaModal: d.getAttribute('aria-modal'),
                    ariaLabelledBy: d.getAttribute('aria-labelledby'),
                    display: d.style.display,
                    focusInside: d.contains(document.activeElement),
                };
            }"""
        )
        self.assertEqual(drawer_info["role"], "dialog")
        self.assertEqual(drawer_info["ariaModal"], "true")
        self.assertEqual(drawer_info["ariaLabelledBy"], "hugur-mcp-app-title")
        self.assertEqual(drawer_info["display"], "flex")
        self.assertTrue(drawer_info["focusInside"])

        # Shift+Tab from first focusable element inside drawer wraps to last inside drawer
        self.page.keyboard.press("Shift+Tab")
        still_inside = self.page.evaluate(
            "() => document.getElementById('hugur-mcp-app-drawer').contains(document.activeElement)"
        )
        self.assertTrue(still_inside)

        # Escape closes drawer and restores focus to trigger (#btn-send)
        self.page.keyboard.press("Escape")
        closed_info = self.page.evaluate(
            """() => ({
                display: document.getElementById('hugur-mcp-app-drawer').style.display,
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertEqual(closed_info["display"], "none")
        self.assertEqual(closed_info["activeId"], "btn-send")

    def test_inert_background_isolation_blocks_background_interaction_and_preserves_toast(
        self,
    ):
        # Confirm pre-existing inert on #branches-drawer before opening any modal
        pre_branches_inert = self.page.evaluate(
            "() => Boolean(document.getElementById('branches-drawer')?.inert)"
        )
        self.assertTrue(pre_branches_inert)

        # Open #api-key-modal and check ancestor-aware inert isolation
        state = self.page.evaluate(
            """async () => {
                const bgBtn = document.getElementById('btn-send');
                let bgClicks = 0;
                const onBgClick = () => { bgClicks += 1; };
                bgBtn.addEventListener('click', onBgClick);

                const m1 = document.getElementById('api-key-modal');
                m1.classList.remove('hidden');
                m1.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));

                const titlebar = document.getElementById('desktop-titlebar');
                const appContainer = document.querySelector('.app-container');
                const toastContainer = document.getElementById('toast-container');
                const politeLive = document.getElementById('hugur-a11y-live-polite');
                const assertiveLive = document.getElementById('hugur-a11y-live-assertive');

                const titlebarInertOnOpen = Boolean(titlebar && titlebar.inert && titlebar.hasAttribute('inert'));
                const appInertOnOpen = Boolean(appContainer && appContainer.inert && appContainer.hasAttribute('inert'));
                const toastNonInertOnOpen = Boolean(toastContainer && !toastContainer.inert && !toastContainer.hasAttribute('inert'));
                const politeNonInertOnOpen = Boolean(politeLive && !politeLive.inert && !politeLive.hasAttribute('inert'));
                const assertiveNonInertOnOpen = Boolean(assertiveLive && !assertiveLive.inert && !assertiveLive.hasAttribute('inert'));
                const exemptAttrsValid = Boolean(
                    toastContainer?.getAttribute('data-a11y-inert-exempt') === 'true' &&
                    politeLive?.getAttribute('data-a11y-inert-exempt') === 'true' &&
                    assertiveLive?.getAttribute('data-a11y-inert-exempt') === 'true'
                );

                // Negative control: attempting to focus background control while modal is open
                bgBtn.focus();
                await new Promise(r => setTimeout(r, 10));
                const activeStayedInModal = m1.contains(document.activeElement);
                const bgHasFocus = document.activeElement === bgBtn;

                // Show a toast while modal is open; toast container must stay non-inert & interactive
                showToast('Background inert check notice', 'info', 'Test', 10000);
                await new Promise(r => setTimeout(r, 10));
                const toastCloseBtn = toastContainer.querySelector('.toast-close');
                const toastInteractive = Boolean(toastCloseBtn && !toastCloseBtn.closest('[inert]'));
                if (toastCloseBtn) toastCloseBtn.click();

                // Stack #pai-dialog-modal over #api-key-modal -> lower modal becomes inert
                const m2Promise = showPaiConfirm({
                    title: 'Stacked Confirm',
                    message: 'Confirm stacked dialog?',
                });
                await new Promise(r => setTimeout(r, 30));
                const m2 = document.getElementById('pai-dialog-modal');
                const lowerModalInertWhenStacked = Boolean(m1.inert && m1.hasAttribute('inert'));
                const toastStillNonInertStacked = Boolean(!toastContainer.inert && !toastContainer.hasAttribute('inert'));
                const politeStillNonInertStacked = Boolean(politeLive && !politeLive.inert && !politeLive.hasAttribute('inert'));
                const assertiveStillNonInertStacked = Boolean(assertiveLive && !assertiveLive.inert && !assertiveLive.hasAttribute('inert'));

                // Close stacked #pai-dialog-modal -> #api-key-modal un-inerted, .app-container still inert
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await m2Promise;
                await new Promise(r => setTimeout(r, 30));
                const lowerModalUninertAfterPop = Boolean(!m1.inert && !m1.hasAttribute('inert'));
                const appStillInertAfterPop = Boolean(appContainer.inert && appContainer.hasAttribute('inert'));

                // Close #api-key-modal -> background restored, pre-existing #branches-drawer inert preserved
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 30));

                const titlebarInertAfterClose = Boolean(titlebar.inert || titlebar.hasAttribute('inert'));
                const appInertAfterClose = Boolean(appContainer.inert || appContainer.hasAttribute('inert'));
                const branchesInertPreserved = Boolean(
                    document.getElementById('branches-drawer')?.inert &&
                    document.getElementById('branches-drawer')?.hasAttribute('inert')
                );

                bgBtn.removeEventListener('click', onBgClick);
                return {
                    titlebarInertOnOpen,
                    appInertOnOpen,
                    toastNonInertOnOpen,
                    politeNonInertOnOpen,
                    assertiveNonInertOnOpen,
                    exemptAttrsValid,
                    activeStayedInModal,
                    bgHasFocus,
                    bgClicks,
                    toastInteractive,
                    lowerModalInertWhenStacked,
                    toastStillNonInertStacked,
                    politeStillNonInertStacked,
                    assertiveStillNonInertStacked,
                    lowerModalUninertAfterPop,
                    appStillInertAfterPop,
                    titlebarInertAfterClose,
                    appInertAfterClose,
                    branchesInertPreserved,
                    m2Hidden: m2.classList.contains('hidden'),
                    m1Hidden: m1.classList.contains('hidden') || m1.style.display === 'none',
                };
            }"""
        )

        # Negative control: real pointer click on background #btn-send while modal is open is blocked
        self.page.evaluate(
            """() => {
                window.__bgPointerClickCount = 0;
                const btn = document.getElementById('btn-send');
                window.__bgPointerListener = () => { window.__bgPointerClickCount += 1; };
                btn.addEventListener('click', window.__bgPointerListener);
                const m = document.getElementById('api-key-modal');
                m.classList.remove('hidden');
                m.style.display = 'flex';
            }"""
        )
        self.page.wait_for_function(
            "() => Boolean(document.querySelector('.app-container')?.inert)"
        )
        # Dispatch real mouse click at #btn-send coordinates; inert ancestor + modal backdrop block it
        box = self.page.locator("#btn-send").bounding_box()
        if box:
            self.page.mouse.click(
                box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            )
        bg_pointer_clicks = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-send');
                btn.removeEventListener('click', window.__bgPointerListener);
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                return window.__bgPointerClickCount;
            }"""
        )

        self.assertEqual(bg_pointer_clicks, 0)
        self.assertTrue(state["titlebarInertOnOpen"])
        self.assertTrue(state["appInertOnOpen"])
        self.assertTrue(state["toastNonInertOnOpen"])
        self.assertTrue(state["politeNonInertOnOpen"])
        self.assertTrue(state["assertiveNonInertOnOpen"])
        self.assertTrue(state["exemptAttrsValid"])
        self.assertTrue(state["activeStayedInModal"])
        self.assertFalse(state["bgHasFocus"])
        self.assertEqual(state["bgClicks"], 0)
        self.assertTrue(state["toastInteractive"])
        self.assertTrue(state["lowerModalInertWhenStacked"])
        self.assertTrue(state["toastStillNonInertStacked"])
        self.assertTrue(state["politeStillNonInertStacked"])
        self.assertTrue(state["assertiveStillNonInertStacked"])
        self.assertTrue(state["lowerModalUninertAfterPop"])
        self.assertTrue(state["appStillInertAfterPop"])
        self.assertFalse(state["titlebarInertAfterClose"])
        self.assertFalse(state["appInertAfterClose"])
        self.assertTrue(state["branchesInertPreserved"])
        self.assertTrue(state["m2Hidden"])
        self.assertTrue(state["m1Hidden"])

    def test_live_regions_stay_non_inert_and_exposed_in_cdp_ax_tree_during_modals(
        self,
    ):
        def _find_non_ignored_static_text(cdp_session, expected_text):
            tree = cdp_session.send("Accessibility.getFullAXTree")
            matches = []
            for node in tree.get("nodes", []):
                if node.get("ignored"):
                    continue
                role = (node.get("role") or {}).get("value")
                name = (node.get("name") or {}).get("value")
                if role == "StaticText" and name == expected_text:
                    matches.append(node)
            return matches

        # 1. Verify inert-exemption contract across single managed dialogs and #chat-interactive-dock
        dialog_checks = self.page.evaluate(
            """async () => {
                const results = [];
                const checkLiveSurfaces = () => {
                    const polite = document.getElementById('hugur-a11y-live-polite');
                    const assertive = document.getElementById('hugur-a11y-live-assertive');
                    const toast = document.getElementById('toast-container');
                    return {
                        exemptAttr: window.HugurA11y?.INERT_EXEMPT_ATTR || null,
                        politeNonInert: Boolean(polite && !polite.inert && !polite.hasAttribute('inert')),
                        assertiveNonInert: Boolean(assertive && !assertive.inert && !assertive.hasAttribute('inert')),
                        toastNonInert: Boolean(toast && !toast.inert && !toast.hasAttribute('inert')),
                        politeRole: polite?.getAttribute('role') || null,
                        politeLive: polite?.getAttribute('aria-live') || null,
                        assertiveRole: assertive?.getAttribute('role') || null,
                        assertiveLive: assertive?.getAttribute('aria-live') || null,
                    };
                };

                for (const modalId of [
                    'command-palette-modal',
                    'model-install-modal',
                    'update-modal',
                    'api-key-modal',
                ]) {
                    const m = document.getElementById(modalId);
                    m.classList.remove('hidden');
                    m.style.display = 'flex';
                    await new Promise(r => setTimeout(r, 30));
                    const appInert = Boolean(document.querySelector('.app-container')?.inert);
                    results.push({ id: modalId, bgInert: appInert, ...checkLiveSurfaces() });
                    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                    await new Promise(r => setTimeout(r, 30));
                }

                const dock = document.getElementById('chat-interactive-dock');
                dock.classList.remove('hidden');
                await new Promise(r => setTimeout(r, 30));
                const titlebarInert = Boolean(document.getElementById('desktop-titlebar')?.inert);
                results.push({ id: 'chat-interactive-dock', bgInert: titlebarInert, ...checkLiveSurfaces() });
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 30));

                return results;
            }"""
        )

        for entry in dialog_checks:
            self.assertEqual(
                entry["exemptAttr"],
                "data-a11y-inert-exempt",
                f"Unexpected INERT_EXEMPT_ATTR for {entry['id']}",
            )
            self.assertTrue(entry["bgInert"], f"Background not inert for {entry['id']}")
            self.assertTrue(
                entry["politeNonInert"], f"Polite region marked inert for {entry['id']}"
            )
            self.assertTrue(
                entry["assertiveNonInert"],
                f"Assertive region marked inert for {entry['id']}",
            )
            self.assertTrue(
                entry["toastNonInert"],
                f"Toast container marked inert for {entry['id']}",
            )
            self.assertEqual(entry["politeRole"], "status")
            self.assertEqual(entry["politeLive"], "polite")
            self.assertEqual(entry["assertiveRole"], "alert")
            self.assertEqual(entry["assertiveLive"], "assertive")

        # 2. Verify Chromium CDP Accessibility.getFullAXTree exposes non-ignored StaticText
        #    for progress milestones, polite status, and assertive alerts during single and stacked modals
        cdp = self.page.context.new_cdp_session(self.page)
        try:
            cdp.send("Accessibility.enable")

            # Single modal: #model-install-modal + announceProgressMilestone()
            self.page.evaluate(
                """() => {
                    const m = document.getElementById('model-install-modal');
                    m.classList.remove('hidden');
                    m.style.display = 'flex';
                }"""
            )
            self.page.wait_for_function(
                "() => Boolean(document.querySelector('.app-container')?.inert)"
            )
            self.page.evaluate(
                """() => {
                    window.HugurA11y.resetProgressMilestones('cdp-test-model');
                    window.HugurA11y.announceProgressMilestone('cdp-test-model', {
                        label: 'Llama3',
                        status: 'progress',
                        pct: 50,
                    });
                }"""
            )
            self.page.wait_for_function(
                "() => document.getElementById('hugur-a11y-live-polite')?.textContent === 'Llama3: 50% complete.'"
            )
            milestone_nodes = _find_non_ignored_static_text(
                cdp, "Llama3: 50% complete."
            )
            self.assertGreater(
                len(milestone_nodes),
                0,
                "Expected non-ignored StaticText node in AXTree for progress milestone while #model-install-modal is open",
            )
            focus_in_install_modal = self.page.evaluate(
                "() => document.getElementById('model-install-modal').contains(document.activeElement)"
            )
            self.assertTrue(focus_in_install_modal)

            self.page.evaluate(
                "() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"
            )
            self.page.wait_for_function(
                "() => !document.querySelector('.app-container')?.inert"
            )

            # Stacked modals: #pai-dialog-modal over #api-key-modal + announceStatus() & announceAlert()
            self.page.evaluate(
                """() => {
                    const m1 = document.getElementById('api-key-modal');
                    m1.classList.remove('hidden');
                    m1.style.display = 'flex';
                    window.__stackedLivePromise = showPaiConfirm({
                        title: 'Confirm Key Update',
                        message: 'Proceed with stacked modal live-region verification?',
                    });
                }"""
            )
            self.page.wait_for_function(
                """() => Boolean(
                    document.getElementById('api-key-modal')?.inert &&
                    !document.getElementById('pai-dialog-modal')?.classList.contains('hidden')
                )"""
            )
            self.page.evaluate(
                """() => {
                    window.HugurA11y.announceStatus('Stacked status confirmation', {
                        force: true,
                        throttleMs: 0,
                    });
                    window.HugurA11y.announceAlert('Stacked error alert message', {
                        force: true,
                    });
                }"""
            )
            self.page.wait_for_function(
                """() => (
                    document.getElementById('hugur-a11y-live-polite')?.textContent === 'Stacked status confirmation' &&
                    document.getElementById('hugur-a11y-live-assertive')?.textContent === 'Stacked error alert message'
                )"""
            )
            status_nodes = _find_non_ignored_static_text(
                cdp, "Stacked status confirmation"
            )
            alert_nodes = _find_non_ignored_static_text(
                cdp, "Stacked error alert message"
            )
            self.assertGreater(
                len(status_nodes),
                0,
                "Expected non-ignored StaticText node for announceStatus() during stacked modals",
            )
            self.assertGreater(
                len(alert_nodes),
                0,
                "Expected non-ignored StaticText node for announceAlert() during stacked modals",
            )
            focus_in_stacked_modal = self.page.evaluate(
                "() => document.getElementById('pai-dialog-modal').contains(document.activeElement)"
            )
            self.assertTrue(focus_in_stacked_modal)

            # Negative control: forcing inert=true on #hugur-a11y-live-polite removes its StaticText from non-ignored AXTree nodes
            self.page.evaluate(
                """() => {
                    const polite = document.getElementById('hugur-a11y-live-polite');
                    polite.inert = true;
                    polite.setAttribute('inert', '');
                }"""
            )
            inert_status_nodes = _find_non_ignored_static_text(
                cdp, "Stacked status confirmation"
            )
            self.assertEqual(
                len(inert_status_nodes),
                0,
                "Negative control failed: inert live region must not expose non-ignored StaticText in AXTree",
            )
            self.page.evaluate(
                """() => {
                    const polite = document.getElementById('hugur-a11y-live-polite');
                    polite.inert = false;
                    polite.removeAttribute('inert');
                }"""
            )

            # Cleanly close both stacked modals
            self.page.evaluate(
                """async () => {
                    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                    if (window.__stackedLivePromise) await window.__stackedLivePromise;
                    await new Promise(r => setTimeout(r, 20));
                    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                }"""
            )
            self.page.wait_for_function(
                "() => !document.querySelector('.app-container')?.inert"
            )
        finally:
            cdp.detach()

    def test_destructive_modals_never_default_focus_destructive_confirm_button(self):
        # 1. Static destructive modals (#model-delete-confirm-modal and #api-key-remove-modal)
        static_res = self.page.evaluate(
            """async () => {
                const delModal = document.getElementById('model-delete-confirm-modal');
                delModal.classList.remove('hidden');
                delModal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));
                const delActiveId = document.activeElement ? document.activeElement.id : null;
                const delIsDanger = Boolean(document.activeElement?.matches('.btn-danger, .btn-danger-solid'));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));

                const remModal = document.getElementById('api-key-remove-modal');
                remModal.classList.remove('hidden');
                remModal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));
                const remActiveId = document.activeElement ? document.activeElement.id : null;
                const remIsDanger = Boolean(document.activeElement?.matches('.btn-danger, .btn-danger-solid'));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));

                return { delActiveId, delIsDanger, remActiveId, remIsDanger };
            }"""
        )
        self.assertEqual(static_res["delActiveId"], "btn-cancel-delete-modal")
        self.assertFalse(static_res["delIsDanger"])
        self.assertEqual(static_res["remActiveId"], "btn-cancel-remove-key-modal")
        self.assertFalse(static_res["remIsDanger"])

        # 2. Dynamic destructive showPaiConfirm({ danger: true }): wait past 10ms focus timer,
        #    verify alertdialog role, safe cancel focus, and negative control that pressing Enter
        #    immediately cancels (resolves false) rather than triggering destructive confirm.
        pai_danger_res = self.page.evaluate(
            """async () => {
                const p = showPaiConfirm({
                    title: 'Purge Sensitive Data',
                    message: 'This action cannot be undone.',
                    confirmText: 'Purge Now',
                    cancelText: 'Cancel',
                    danger: true,
                });
                await new Promise(r => setTimeout(r, 40));
                const modal = document.getElementById('pai-dialog-modal');
                const activeId = document.activeElement ? document.activeElement.id : null;
                const isDangerFocused = Boolean(document.activeElement?.matches('.btn-danger, .btn-danger-solid'));
                const roleWhileOpen = modal.getAttribute('role');
                return { activeId, isDangerFocused, roleWhileOpen, pending: Boolean(p) };
            }"""
        )
        self.assertEqual(pai_danger_res["roleWhileOpen"], "alertdialog")
        self.assertEqual(pai_danger_res["activeId"], "pai-dialog-cancel")
        self.assertFalse(pai_danger_res["isDangerFocused"])

        # Pressing Enter immediately must activate Cancel (closing modal, NOT confirming)
        self.page.keyboard.press("Enter")
        self.page.wait_for_function(
            "() => document.getElementById('pai-dialog-modal').classList.contains('hidden')"
        )

        # Verify promise resolves false when Enter is pressed on default-focused cancel button
        enter_resolved = self.page.evaluate(
            """async () => {
                const p = showPaiConfirm({
                    title: 'Delete All Keys',
                    message: 'Remove all stored keys?',
                    danger: true,
                });
                await new Promise(r => setTimeout(r, 40));
                const focusedEl = document.activeElement;
                if (focusedEl) focusedEl.click();
                return await p;
            }"""
        )
        self.assertIs(enter_resolved, False)

        # 3. Negative control: when only the destructive button is enabled in a destructive modal,
        #    focus must fall back to the modal container (tabindex="-1"), NEVER the .btn-danger button.
        fallback_res = self.page.evaluate(
            """async () => {
                const remModal = document.getElementById('api-key-remove-modal');
                const closeBtn = document.getElementById('btn-close-remove-key-modal');
                const cancelBtn = document.getElementById('btn-cancel-remove-key-modal');
                closeBtn.disabled = true;
                cancelBtn.disabled = true;

                remModal.classList.remove('hidden');
                remModal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));

                const activeId = document.activeElement ? document.activeElement.id : null;
                const isDangerFocused = Boolean(document.activeElement?.matches('.btn-danger, .btn-danger-solid'));

                closeBtn.disabled = false;
                cancelBtn.disabled = false;
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));
                return { activeId, isDangerFocused };
            }"""
        )
        self.assertEqual(fallback_res["activeId"], "api-key-remove-modal")
        self.assertFalse(fallback_res["isDangerFocused"])

    def test_chat_interactive_dock_focus_trap_inert_isolation_and_escape_restoration(
        self,
    ):
        # #chat-interactive-dock (role="dialog") hosts agent clarification questions;
        # it must be managed by setupModalAccessibilityController().
        res = self.page.evaluate(
            """async () => {
                const trigger = document.getElementById('chat-input');
                trigger.focus();

                showChatQuestionDock({
                    question: 'Which workspace target should be audited?',
                    options: ['Current workspace', 'Cancel'],
                });
                await new Promise(r => setTimeout(r, 30));

                const dock = document.getElementById('chat-interactive-dock');
                const titlebar = document.getElementById('desktop-titlebar');
                const toastContainer = document.getElementById('toast-container');

                const dockVisible = !dock.classList.contains('hidden');
                const focusInsideOnOpen = dock.contains(document.activeElement);
                const titlebarInertOnOpen = Boolean(titlebar && titlebar.inert);
                const toastNonInertOnOpen = Boolean(toastContainer && !toastContainer.inert);

                // Focus first focusable control inside dock (#cid-dismiss-btn), press Shift+Tab -> wraps inside dock
                const dismissBtn = document.getElementById('cid-dismiss-btn');
                dismissBtn.focus();
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 10));
                const activeAfterShiftTab = document.activeElement ? document.activeElement.id : null;
                const stayedInsideOnShiftTab = dock.contains(document.activeElement);

                // Press Escape -> hides dock, restores background inert state, restores trigger focus
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 30));

                const dockHiddenAfterEsc = dock.classList.contains('hidden');
                const titlebarInertAfterEsc = Boolean(titlebar && titlebar.inert);
                const restoredFocusId = document.activeElement ? document.activeElement.id : null;

                return {
                    dockVisible,
                    focusInsideOnOpen,
                    titlebarInertOnOpen,
                    toastNonInertOnOpen,
                    activeAfterShiftTab,
                    stayedInsideOnShiftTab,
                    dockHiddenAfterEsc,
                    titlebarInertAfterEsc,
                    restoredFocusId,
                };
            }"""
        )
        self.assertTrue(res["dockVisible"])
        self.assertTrue(res["focusInsideOnOpen"])
        self.assertTrue(res["titlebarInertOnOpen"])
        self.assertTrue(res["toastNonInertOnOpen"])
        self.assertTrue(res["stayedInsideOnShiftTab"])
        self.assertEqual(res["activeAfterShiftTab"], "cid-custom-submit")
        self.assertTrue(res["dockHiddenAfterEsc"])
        self.assertFalse(res["titlebarInertAfterEsc"])
        self.assertEqual(res["restoredFocusId"], "chat-input")

    def test_focus_trap_skips_unchecked_radios_and_hidden_ancestor_controls(self):
        # 1. Hidden ancestor using inline style="display: none" (without .hidden class)
        #    must not pollute focusable list and break Tab wrapping.
        hidden_ancestor_res = self.page.evaluate(
            """async () => {
                const modal = document.getElementById('writing-style-modal');
                const wrapper = document.createElement('div');
                wrapper.id = 'tmp-display-none-wrapper';
                wrapper.style.display = 'none';
                const hiddenBtn = document.createElement('button');
                hiddenBtn.id = 'tmp-hidden-ancestor-btn';
                hiddenBtn.textContent = 'Invisible';
                wrapper.appendChild(hiddenBtn);
                modal.querySelector('.modal-card').appendChild(wrapper);

                modal.classList.remove('hidden');
                modal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));

                // Focus the actual last visible button in #writing-style-modal
                const saveBtn = document.getElementById('btn-submit-style-modal');
                saveBtn.focus();
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 10));
                const activeAfterTab = document.activeElement ? document.activeElement.id : null;

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                wrapper.remove();
                await new Promise(r => setTimeout(r, 20));
                return { activeAfterTab };
            }"""
        )
        self.assertEqual(hidden_ancestor_res["activeAfterTab"], "btn-close-style-modal")

        # 2. Named radio group inside an active modal: when the checked radio is the last
        #    tabbable control (followed only by an unchecked radio in the same group),
        #    Tab must wrap to the first focusable control instead of leaking out.
        radio_res = self.page.evaluate(
            """async () => {
                const modal = document.getElementById('writing-style-modal');
                const content = modal.querySelector('.modal-content') || modal;
                const radioGroup = document.createElement('div');
                radioGroup.id = 'test-radio-group-wrapper';
                const radioA = document.createElement('input');
                radioA.type = 'radio';
                radioA.name = 'test-trap-exec-mode';
                radioA.value = 'team';
                radioA.checked = true;
                const radioB = document.createElement('input');
                radioB.type = 'radio';
                radioB.name = 'test-trap-exec-mode';
                radioB.value = 'solo';
                radioB.checked = false;
                radioGroup.appendChild(radioA);
                radioGroup.appendChild(radioB);
                content.appendChild(radioGroup);

                modal.classList.remove('hidden');
                modal.style.display = 'flex';
                await new Promise(r => setTimeout(r, 30));

                radioA.focus();
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 10));
                const activeAfterTab = document.activeElement ? document.activeElement.id : null;

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                radioGroup.remove();
                await new Promise(r => setTimeout(r, 20));
                return { activeAfterTab };
            }"""
        )
        self.assertEqual(radio_res["activeAfterTab"], "btn-close-style-modal")

    def test_update_modal_release_notes_keyboard_focusable_and_semantic_list(self):
        res = self.page.evaluate(
            """async () => {
                openSoftwareUpdateModal();
                await new Promise(r => setTimeout(r, 30));

                const notesEl = document.getElementById('modal-release-notes-content');
                const tabindex = notesEl ? notesEl.getAttribute('tabindex') : null;
                const ariaLabel = notesEl ? (notesEl.getAttribute('aria-label') || '').trim() : '';
                const listItems = notesEl ? Array.from(notesEl.querySelectorAll('li')) : [];
                const bareListItems = listItems.filter(
                    li => !li.parentElement || (li.parentElement.tagName !== 'UL' && li.parentElement.tagName !== 'OL')
                ).length;

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 20));
                return {
                    tabindex,
                    ariaLabel,
                    listItemCount: listItems.length,
                    bareListItems,
                };
            }"""
        )
        self.assertEqual(res["tabindex"], "0")
        self.assertTrue(len(res["ariaLabel"]) > 0)
        self.assertGreater(res["listItemCount"], 0)
        self.assertEqual(res["bareListItems"], 0)

    def test_mcp_inspector_tablist_aria_keyboard_and_focus_preservation(self):
        # Make the Skills view visible so MCP inspector controls are focusable in Chromium
        res = self.page.evaluate(
            """async () => {
                // Switch to skills view so #mcp-inspector-server-strip is rendered and focusable
                const prevViews = Array.from(document.querySelectorAll('.view-panel')).map(v => ({
                    el: v,
                    wasActive: v.classList.contains('active'),
                    prevDisplay: v.style.display,
                }));
                const skillsView = document.getElementById('view-skills');
                if (skillsView) {
                    skillsView.classList.add('active');
                    skillsView.style.display = 'flex';
                }

                const strip = document.getElementById('mcp-inspector-server-strip');
                const toolsList = document.getElementById('mcp-inspector-tools-list');
                const filterInput = document.getElementById('mcp-tool-filter-input');

                // Save original state
                const origServers = _mcpStudioServers;
                const origLiveTools = _mcpStudioLiveTools;
                const origProbeCache = _mcpStudioProbeCache;
                const origSelected = _mcpSelectedServerName;
                const origExpanded = new Set(_mcpExpandedToolKeys);

                try {
                    // 1. Empty state: must omit role="tablist" and role="tabpanel"
                    _mcpStudioServers = [];
                    _mcpStudioLiveTools = [];
                    _mcpStudioProbeCache = {};
                    _mcpSelectedServerName = "";
                    _mcpExpandedToolKeys.clear();
                    renderMcpInspector();

                    const emptyState = {
                        stripRole: strip.getAttribute('role'),
                        stripLabel: strip.getAttribute('aria-label'),
                        toolsRole: toolsList.getAttribute('role'),
                        toolsLabelledBy: toolsList.getAttribute('aria-labelledby'),
                    };

                    // 2. Populated state: 3 servers (alpha + beta have tools, gamma has 0 tools)
                    _mcpStudioServers = [
                        { name: 'alpha-srv', transport: 'stdio', live_connected: true, enabled: true, tools_count: 2 },
                        { name: 'beta-srv', transport: 'sse', live_connected: true, enabled: true, tools_count: 1 },
                        { name: 'gamma-srv', transport: 'stdio', live_connected: false, enabled: true, tools_count: 0 },
                    ];
                    _mcpStudioLiveTools = [
                        { server: 'alpha-srv', tool: 'read_file', description: 'Read a file', risk: 'READ', input_schema: { type: 'object', properties: {} } },
                        { server: 'alpha-srv', tool: 'list_files', description: 'List files', risk: 'READ', input_schema: { type: 'object', properties: {} } },
                        { server: 'beta-srv', tool: 'query_db', description: 'Query DB', risk: 'WRITE', input_schema: { type: 'object', properties: {} } },
                    ];
                    _mcpSelectedServerName = 'alpha-srv';
                    _mcpExpandedToolKeys.clear();
                    renderMcpInspector();

                    const tabs0 = Array.from(strip.querySelectorAll('.mcp-server-pill'));
                    const populatedState = {
                        stripRole: strip.getAttribute('role'),
                        stripLabel: strip.getAttribute('aria-label'),
                        toolsRole: toolsList.getAttribute('role'),
                        toolsLabelledBy: toolsList.getAttribute('aria-labelledby'),
                        tabIds: tabs0.map(t => t.id),
                        tabRoles: tabs0.map(t => t.getAttribute('role')),
                        tabControls: tabs0.map(t => t.getAttribute('aria-controls')),
                        tabIndexes: tabs0.map(t => t.getAttribute('tabindex')),
                        tabSelected: tabs0.map(t => t.getAttribute('aria-selected')),
                    };

                    // 3. Keyboard navigation: ArrowRight, End (to 0-tool server), ArrowRight (wrap), ArrowLeft (wrap), Home
                    tabs0[0].focus();
                    strip.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
                    const afterArrowRight = {
                        selected: _mcpSelectedServerName,
                        activeId: document.activeElement ? document.activeElement.id : null,
                        toolsLabelledBy: toolsList.getAttribute('aria-labelledby'),
                        tabIndexes: Array.from(strip.querySelectorAll('.mcp-server-pill')).map(t => t.getAttribute('tabindex')),
                    };

                    strip.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true }));
                    const afterEnd = {
                        selected: _mcpSelectedServerName,
                        activeId: document.activeElement ? document.activeElement.id : null,
                        toolsLabelledBy: toolsList.getAttribute('aria-labelledby'),
                    };

                    strip.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
                    const afterWrapRight = {
                        selected: _mcpSelectedServerName,
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };

                    strip.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
                    const afterWrapLeft = {
                        selected: _mcpSelectedServerName,
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };

                    strip.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
                    const afterHome = {
                        selected: _mcpSelectedServerName,
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };

                    // 4. Tool card disclosure toggle in place (no DOM replacement, focus preserved)
                    const firstHeader = toolsList.querySelector('.mcp-tool-card-header');
                    const firstBodyId = firstHeader.getAttribute('aria-controls');
                    const firstBody = document.getElementById(firstBodyId);
                    const chevronAriaHidden = firstHeader.querySelector('.mcp-tool-chevron')?.getAttribute('aria-hidden');

                    firstHeader.focus();
                    firstHeader.click();
                    const afterCollapse = {
                        sameNodeFocused: document.activeElement === firstHeader,
                        ariaExpanded: firstHeader.getAttribute('aria-expanded'),
                        bodyHidden: firstBody ? firstBody.classList.contains('hidden') : null,
                    };

                    firstHeader.click();
                    const afterExpand = {
                        sameNodeFocused: document.activeElement === firstHeader,
                        ariaExpanded: firstHeader.getAttribute('aria-expanded'),
                        bodyHidden: firstBody ? firstBody.classList.contains('hidden') : null,
                    };

                    // 5. Focus restoration when tools list rebuilds during refresh
                    const secondHeader = toolsList.querySelectorAll('.mcp-tool-card-header')[1];
                    secondHeader.focus();
                    renderMcpInspector();
                    const afterRefreshSameTool = {
                        activeToolKey: document.activeElement?.dataset?.toolKey || null,
                    };

                    // When focused tool disappears on refresh, fall back to active server tab
                    _mcpStudioLiveTools = _mcpStudioLiveTools.filter(t => t.tool !== 'list_files');
                    renderMcpInspector();
                    const afterFocusedToolRemoved = {
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };

                    // 6. Do not steal focus when typing in filter input
                    filterInput.focus();
                    filterInput.value = 'read';
                    renderMcpInspector();
                    const afterFilterInput = {
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };
                    filterInput.value = '';

                    // 7. Returning to empty state removes tablist/tabpanel roles again
                    _mcpStudioServers = [];
                    _mcpStudioLiveTools = [];
                    renderMcpInspector();
                    const afterReturnEmpty = {
                        stripRole: strip.getAttribute('role'),
                        toolsRole: toolsList.getAttribute('role'),
                        toolsLabelledBy: toolsList.getAttribute('aria-labelledby'),
                    };

                    return {
                        emptyState,
                        populatedState,
                        afterArrowRight,
                        afterEnd,
                        afterWrapRight,
                        afterWrapLeft,
                        afterHome,
                        firstBodyId,
                        chevronAriaHidden,
                        afterCollapse,
                        afterExpand,
                        afterRefreshSameTool,
                        afterFocusedToolRemoved,
                        afterFilterInput,
                        afterReturnEmpty,
                    };
                } finally {
                    _mcpStudioServers = origServers;
                    _mcpStudioLiveTools = origLiveTools;
                    _mcpStudioProbeCache = origProbeCache;
                    _mcpSelectedServerName = origSelected;
                    _mcpExpandedToolKeys.clear();
                    origExpanded.forEach(k => _mcpExpandedToolKeys.add(k));
                    renderMcpInspector();
                    prevViews.forEach(({ el, wasActive, prevDisplay }) => {
                        el.classList.toggle('active', wasActive);
                        el.style.display = prevDisplay;
                    });
                }
            }"""
        )

        # 1. Empty state
        self.assertIsNone(res["emptyState"]["stripRole"])
        self.assertIsNone(res["emptyState"]["stripLabel"])
        self.assertIsNone(res["emptyState"]["toolsRole"])
        self.assertIsNone(res["emptyState"]["toolsLabelledBy"])

        # 2. Populated state
        self.assertEqual(res["populatedState"]["stripRole"], "tablist")
        self.assertEqual(res["populatedState"]["stripLabel"], "Configured MCP Servers")
        self.assertEqual(res["populatedState"]["toolsRole"], "tabpanel")
        self.assertEqual(res["populatedState"]["toolsLabelledBy"], "mcp-server-tab-0")
        self.assertEqual(
            res["populatedState"]["tabIds"],
            ["mcp-server-tab-0", "mcp-server-tab-1", "mcp-server-tab-2"],
        )
        self.assertEqual(res["populatedState"]["tabRoles"], ["tab", "tab", "tab"])
        self.assertEqual(
            res["populatedState"]["tabControls"],
            [
                "mcp-inspector-tools-list",
                "mcp-inspector-tools-list",
                "mcp-inspector-tools-list",
            ],
        )
        self.assertEqual(res["populatedState"]["tabIndexes"], ["0", "-1", "-1"])
        self.assertEqual(
            res["populatedState"]["tabSelected"], ["true", "false", "false"]
        )

        # 3. Keyboard navigation & focus preservation across server switches
        self.assertEqual(res["afterArrowRight"]["selected"], "beta-srv")
        self.assertEqual(res["afterArrowRight"]["activeId"], "mcp-server-tab-1")
        self.assertEqual(res["afterArrowRight"]["toolsLabelledBy"], "mcp-server-tab-1")
        self.assertEqual(res["afterArrowRight"]["tabIndexes"], ["-1", "0", "-1"])

        self.assertEqual(res["afterEnd"]["selected"], "gamma-srv")
        self.assertEqual(res["afterEnd"]["activeId"], "mcp-server-tab-2")
        self.assertEqual(res["afterEnd"]["toolsLabelledBy"], "mcp-server-tab-2")

        self.assertEqual(res["afterWrapRight"]["selected"], "alpha-srv")
        self.assertEqual(res["afterWrapRight"]["activeId"], "mcp-server-tab-0")

        self.assertEqual(res["afterWrapLeft"]["selected"], "gamma-srv")
        self.assertEqual(res["afterWrapLeft"]["activeId"], "mcp-server-tab-2")

        self.assertEqual(res["afterHome"]["selected"], "alpha-srv")
        self.assertEqual(res["afterHome"]["activeId"], "mcp-server-tab-0")

        # 4. In-place tool card disclosure toggle
        self.assertEqual(res["firstBodyId"], "mcp-tool-card-body-0")
        self.assertEqual(res["chevronAriaHidden"], "true")
        self.assertTrue(res["afterCollapse"]["sameNodeFocused"])
        self.assertEqual(res["afterCollapse"]["ariaExpanded"], "false")
        self.assertTrue(res["afterCollapse"]["bodyHidden"])
        self.assertTrue(res["afterExpand"]["sameNodeFocused"])
        self.assertEqual(res["afterExpand"]["ariaExpanded"], "true")
        self.assertFalse(res["afterExpand"]["bodyHidden"])

        # 5. Refresh focus restoration and fallback
        self.assertEqual(
            res["afterRefreshSameTool"]["activeToolKey"], "alpha-srv::list_files"
        )
        self.assertEqual(res["afterFocusedToolRemoved"]["activeId"], "mcp-server-tab-0")

        # 6. No focus theft when filtering
        self.assertEqual(res["afterFilterInput"]["activeId"], "mcp-tool-filter-input")

        # 7. Returning to empty state clears roles
        self.assertIsNone(res["afterReturnEmpty"]["stripRole"])
        self.assertIsNone(res["afterReturnEmpty"]["toolsRole"])
        self.assertIsNone(res["afterReturnEmpty"]["toolsLabelledBy"])

    def test_mcp_tool_switch_focus_preservation_and_enabled_count_announcement(self):
        res = self.page.evaluate(
            """async () => {
                const prevViews = Array.from(document.querySelectorAll('.view-panel')).map(v => ({
                    el: v,
                    wasActive: v.classList.contains('active'),
                    prevDisplay: v.style.display,
                }));
                const skillsView = document.getElementById('view-skills');
                if (skillsView) {
                    skillsView.classList.add('active');
                    skillsView.style.display = 'flex';
                }

                const toolsList = document.getElementById('mcp-inspector-tools-list');
                const origServers = _mcpStudioServers;
                const origLiveTools = _mcpStudioLiveTools;
                const origProbeCache = _mcpStudioProbeCache;
                const origSelected = _mcpSelectedServerName;
                const origExpanded = new Set(_mcpExpandedToolKeys);
                const origToggleMcpTool = TrustStateStore.toggleMcpTool;
                const origAnnounceStatus = window.HugurA11y && window.HugurA11y.announceStatus;
                const announcements = [];

                try {
                    if (window.HugurA11y && typeof origAnnounceStatus === 'function') {
                        window.HugurA11y.announceStatus = (msg, opts) => {
                            announcements.push({ msg, opts });
                            return origAnnounceStatus.call(window.HugurA11y, msg, opts);
                        };
                    }

                    _mcpStudioServers = [
                        { name: 'alpha-srv', transport: 'stdio', live_connected: true, enabled: true, tools_count: 2, excluded_tools: [] },
                    ];
                    _mcpStudioLiveTools = [
                        { server: 'alpha-srv', tool: 'read_file', description: 'Read a file', risk: 'READ', input_schema: { type: 'object', properties: {} } },
                        { server: 'alpha-srv', tool: 'write_file', description: 'Write a file', risk: 'WRITE', input_schema: { type: 'object', properties: {} } },
                    ];
                    _mcpStudioProbeCache = {};
                    _mcpSelectedServerName = 'alpha-srv';
                    _mcpExpandedToolKeys.clear();
                    renderMcpInspector();

                    const counterEl = document.getElementById('mcp-inspector-tools-counter');
                    const counterAttrs = counterEl ? {
                        role: counterEl.getAttribute('role'),
                        ariaLive: counterEl.getAttribute('aria-live'),
                        ariaAtomic: counterEl.getAttribute('aria-atomic'),
                        text: counterEl.textContent.trim(),
                    } : null;

                    // 1. Async toggle: focus stays on switch while busy, duplicate clicks ignored,
                    //    focus restores after re-render, and announcement is emitted.
                    let resolveToggle;
                    let toggleCalls = 0;
                    TrustStateStore.toggleMcpTool = (serverName, toolName, nextEnabled) => {
                        toggleCalls += 1;
                        return new Promise((resolve) => {
                            resolveToggle = () => {
                                const srv = _mcpStudioServers.find(s => s.name === serverName);
                                if (srv) {
                                    srv.excluded_tools = nextEnabled ? [] : [toolName];
                                }
                                renderMcpInspector();
                                resolve(true);
                            };
                        });
                    };

                    const initialSwitch = toolsList.querySelector('.mcp-tool-switch[data-tool="read_file"]');
                    const initialToolKey = initialSwitch ? initialSwitch.dataset.toolKey : null;
                    initialSwitch.focus();
                    initialSwitch.click();

                    const whileBusy = {
                        sameNodeFocused: document.activeElement === initialSwitch,
                        nativeDisabled: initialSwitch.disabled,
                        ariaDisabled: initialSwitch.getAttribute('aria-disabled'),
                        ariaBusy: initialSwitch.getAttribute('aria-busy'),
                        ariaChecked: initialSwitch.getAttribute('aria-checked'),
                        computedCursor: getComputedStyle(initialSwitch).cursor,
                        toggleCallsAfterFirstClick: toggleCalls,
                    };

                    // Duplicate click while busy must be ignored
                    initialSwitch.click();
                    const toggleCallsAfterDuplicateClick = toggleCalls;

                    // Resolve async toggle and re-render
                    resolveToggle();
                    await new Promise(r => setTimeout(r, 20));

                    const rerenderedSwitch = toolsList.querySelector('.mcp-tool-switch[data-tool="read_file"]');
                    const afterResolve = {
                        isNewNode: rerenderedSwitch !== initialSwitch,
                        focusRestoredToSwitch: document.activeElement === rerenderedSwitch,
                        activeToolKey: document.activeElement?.dataset?.toolKey || null,
                        ariaDisabled: rerenderedSwitch ? rerenderedSwitch.getAttribute('aria-disabled') : 'missing',
                        ariaBusy: rerenderedSwitch ? rerenderedSwitch.getAttribute('aria-busy') : 'missing',
                        ariaChecked: rerenderedSwitch ? rerenderedSwitch.getAttribute('aria-checked') : 'missing',
                        counterText: document.getElementById('mcp-inspector-tools-counter')?.textContent?.trim() || null,
                        announcements: announcements.slice(),
                    };

                    // 2. Early return / failure without re-render clears aria-disabled & aria-busy in finally
                    TrustStateStore.toggleMcpTool = async () => false;
                    const announcementsBeforeFailure = announcements.length;
                    rerenderedSwitch.focus();
                    rerenderedSwitch.click();
                    await new Promise(r => setTimeout(r, 20));
                    const afterFailedNoRerender = {
                        sameNodeFocused: document.activeElement === rerenderedSwitch,
                        ariaDisabled: rerenderedSwitch.getAttribute('aria-disabled'),
                        ariaBusy: rerenderedSwitch.getAttribute('aria-busy'),
                        announcementsAdded: announcements.length - announcementsBeforeFailure,
                    };

                    // 3. Fallback to .mcp-tool-card-header when switch becomes disabled (Read-Only)
                    const writeSwitch = toolsList.querySelector('.mcp-tool-switch[data-tool="write_file"]');
                    writeSwitch.focus();
                    _mcpStudioServers[0].read_only = true;
                    renderMcpInspector();
                    const afterReadOnlyFallback = {
                        activeIsHeader: document.activeElement?.classList?.contains('mcp-tool-card-header') || false,
                        activeToolKey: document.activeElement?.dataset?.toolKey || null,
                        writeSwitchDisabled: Boolean(toolsList.querySelector('.mcp-tool-switch[data-tool="write_file"]')?.disabled),
                    };

                    // 4. Fallback to active server tab when focused tool switch disappears on re-render
                    _mcpStudioServers[0].read_only = false;
                    renderMcpInspector();
                    const readSwitchAgain = toolsList.querySelector('.mcp-tool-switch[data-tool="read_file"]');
                    readSwitchAgain.focus();
                    _mcpStudioLiveTools = _mcpStudioLiveTools.filter(t => t.tool !== 'read_file');
                    renderMcpInspector();
                    const afterSwitchToolRemoved = {
                        activeId: document.activeElement ? document.activeElement.id : null,
                    };

                    return {
                        counterAttrs,
                        initialToolKey,
                        whileBusy,
                        toggleCallsAfterDuplicateClick,
                        afterResolve,
                        afterFailedNoRerender,
                        afterReadOnlyFallback,
                        afterSwitchToolRemoved,
                    };
                } finally {
                    TrustStateStore.toggleMcpTool = origToggleMcpTool;
                    if (window.HugurA11y && typeof origAnnounceStatus === 'function') {
                        window.HugurA11y.announceStatus = origAnnounceStatus;
                    }
                    _mcpStudioServers = origServers;
                    _mcpStudioLiveTools = origLiveTools;
                    _mcpStudioProbeCache = origProbeCache;
                    _mcpSelectedServerName = origSelected;
                    _mcpExpandedToolKeys.clear();
                    origExpanded.forEach(k => _mcpExpandedToolKeys.add(k));
                    renderMcpInspector();
                    prevViews.forEach(({ el, wasActive, prevDisplay }) => {
                        el.classList.toggle('active', wasActive);
                        el.style.display = prevDisplay;
                    });
                }
            }"""
        )

        # Counter live-region semantics (WCAG 2.2 SC 4.1.3 / ARIA22)
        self.assertIsNotNone(res["counterAttrs"])
        self.assertEqual(res["counterAttrs"]["role"], "status")
        self.assertEqual(res["counterAttrs"]["ariaLive"], "polite")
        self.assertEqual(res["counterAttrs"]["ariaAtomic"], "true")
        self.assertEqual(res["counterAttrs"]["text"], "2 of 2 tools enabled")
        self.assertEqual(res["initialToolKey"], "alpha-srv::read_file")

        # While async toggle is in flight
        self.assertTrue(res["whileBusy"]["sameNodeFocused"])
        self.assertFalse(res["whileBusy"]["nativeDisabled"])
        self.assertEqual(res["whileBusy"]["ariaDisabled"], "true")
        self.assertEqual(res["whileBusy"]["ariaBusy"], "true")
        self.assertEqual(res["whileBusy"]["ariaChecked"], "false")
        self.assertEqual(res["whileBusy"]["computedCursor"], "not-allowed")
        self.assertEqual(res["whileBusy"]["toggleCallsAfterFirstClick"], 1)
        self.assertEqual(res["toggleCallsAfterDuplicateClick"], 1)

        # After async toggle resolves and re-renders
        self.assertTrue(res["afterResolve"]["isNewNode"])
        self.assertTrue(res["afterResolve"]["focusRestoredToSwitch"])
        self.assertEqual(res["afterResolve"]["activeToolKey"], "alpha-srv::read_file")
        self.assertIsNone(res["afterResolve"]["ariaDisabled"])
        self.assertIsNone(res["afterResolve"]["ariaBusy"])
        self.assertEqual(res["afterResolve"]["ariaChecked"], "false")
        self.assertEqual(res["afterResolve"]["counterText"], "1 of 2 tools enabled")
        self.assertEqual(len(res["afterResolve"]["announcements"]), 1)
        self.assertIn(
            "read_file disabled", res["afterResolve"]["announcements"][0]["msg"]
        )
        self.assertIn(
            "1 of 2 tools enabled", res["afterResolve"]["announcements"][0]["msg"]
        )

        # Early return / failure without re-render clears busy/disabled state
        self.assertTrue(res["afterFailedNoRerender"]["sameNodeFocused"])
        self.assertIsNone(res["afterFailedNoRerender"]["ariaDisabled"])
        self.assertIsNone(res["afterFailedNoRerender"]["ariaBusy"])
        self.assertEqual(res["afterFailedNoRerender"]["announcementsAdded"], 0)

        # Read-Only fallback to card header & native disabled preserved
        self.assertTrue(res["afterReadOnlyFallback"]["activeIsHeader"])
        self.assertEqual(
            res["afterReadOnlyFallback"]["activeToolKey"], "alpha-srv::write_file"
        )
        self.assertTrue(res["afterReadOnlyFallback"]["writeSwitchDisabled"])

        # Tool removal fallback to active server tab
        self.assertEqual(res["afterSwitchToolRemoved"]["activeId"], "mcp-server-tab-0")

    def test_command_palette_combobox_aria_keyboard_live_region_and_focus_handoff(self):
        # 1. Open Command Palette from a known trigger (#btn-new-chat) and inspect
        #    combobox/listbox ARIA, groups, option IDs/tabindex, and live-region inert exemption.
        open_state = self.page.evaluate(
            """async () => {
                const trigger = document.getElementById('btn-new-chat');
                trigger.focus();
                openCommandPalette();
                await new Promise(r => setTimeout(r, 40));

                const input = document.getElementById('command-palette-input');
                const list = document.getElementById('command-palette-list');
                const groups = Array.from(list.querySelectorAll('.command-palette-group'));
                const options = Array.from(list.querySelectorAll('[role="option"]'));
                const livePolite = document.getElementById('hugur-a11y-live-polite');
                const liveAssertive = document.getElementById('hugur-a11y-live-assertive');
                const appContainer = document.querySelector('.app-container');

                const groupChecks = groups.map((g) => {
                    const labelledBy = g.getAttribute('aria-labelledby');
                    const titleEl = labelledBy ? document.getElementById(labelledBy) : null;
                    return {
                        role: g.getAttribute('role'),
                        labelledBy,
                        titleExists: Boolean(titleEl && titleEl.classList.contains('command-palette-group-title')),
                    };
                });
                const optionIds = options.map((o) => o.id);
                const uniqueOptionIds = new Set(optionIds.filter(Boolean));
                const allTabindexNegOne = options.every((o) => o.getAttribute('tabindex') === '-1');

                return {
                    activeId: document.activeElement ? document.activeElement.id : null,
                    role: input.getAttribute('role'),
                    ariaAutocomplete: input.getAttribute('aria-autocomplete'),
                    ariaExpanded: input.getAttribute('aria-expanded'),
                    ariaControls: input.getAttribute('aria-controls'),
                    ariaActiveDescendant: input.getAttribute('aria-activedescendant'),
                    listRole: list.getAttribute('role'),
                    groupCount: groups.length,
                    groupChecks,
                    optionCount: options.length,
                    uniqueOptionIdCount: uniqueOptionIds.size,
                    firstOptionId: optionIds[0] || null,
                    lastOptionId: optionIds[optionIds.length - 1] || null,
                    firstSelected: options[0]?.getAttribute('aria-selected'),
                    allTabindexNegOne,
                    appInert: Boolean(appContainer && appContainer.inert),
                    livePoliteInert: Boolean(livePolite && (livePolite.inert || livePolite.hasAttribute('inert'))),
                    liveAssertiveInert: Boolean(liveAssertive && (liveAssertive.inert || liveAssertive.hasAttribute('inert'))),
                };
            }"""
        )
        self.assertEqual(open_state["activeId"], "command-palette-input")
        self.assertEqual(open_state["role"], "combobox")
        self.assertEqual(open_state["ariaAutocomplete"], "list")
        self.assertEqual(open_state["ariaExpanded"], "true")
        self.assertEqual(open_state["ariaControls"], "command-palette-list")
        self.assertEqual(open_state["listRole"], "listbox")
        self.assertGreater(open_state["groupCount"], 0)
        for grp in open_state["groupChecks"]:
            self.assertEqual(grp["role"], "group")
            self.assertTrue(grp["titleExists"])
        self.assertGreater(open_state["optionCount"], 2)
        self.assertEqual(open_state["uniqueOptionIdCount"], open_state["optionCount"])
        self.assertEqual(
            open_state["ariaActiveDescendant"], open_state["firstOptionId"]
        )
        self.assertEqual(open_state["firstSelected"], "true")
        self.assertTrue(open_state["allTabindexNegOne"])
        self.assertTrue(open_state["appInert"])
        self.assertFalse(open_state["livePoliteInert"])
        self.assertFalse(open_state["liveAssertiveInert"])

        # 2. Keyboard navigation: ArrowDown, End, Home, and Tab skipping options to shortcuts button
        self.page.keyboard.press("ArrowDown")
        after_down = self.page.evaluate(
            "() => document.getElementById('command-palette-input').getAttribute('aria-activedescendant')"
        )
        self.assertEqual(after_down, "command-palette-option-1")

        self.page.keyboard.press("End")
        after_end = self.page.evaluate(
            "() => document.getElementById('command-palette-input').getAttribute('aria-activedescendant')"
        )
        self.assertEqual(after_end, open_state["lastOptionId"])

        self.page.keyboard.press("Home")
        after_home = self.page.evaluate(
            "() => document.getElementById('command-palette-input').getAttribute('aria-activedescendant')"
        )
        self.assertEqual(after_home, open_state["firstOptionId"])

        self.page.keyboard.press("Tab")
        tab_target = self.page.evaluate(
            "() => document.activeElement ? document.activeElement.id : null"
        )
        self.assertEqual(tab_target, "btn-palette-open-shortcuts")

        self.page.keyboard.press("Shift+Tab")
        shift_tab_target = self.page.evaluate(
            "() => document.activeElement ? document.activeElement.id : null"
        )
        self.assertEqual(shift_tab_target, "command-palette-input")

        # 3. Filtering announces result count and empty state via #hugur-a11y-live-polite,
        #    clears aria-activedescendant when empty, and keeps Enter a no-op on empty list.
        self.page.fill("#command-palette-input", "Toggle Dark / Light Theme")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('1 matching command')",
            timeout=3000,
        )
        self.page.fill("#command-palette-input", "zzzz-no-match-999")
        self.page.wait_for_function(
            "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('No matching commands')",
            timeout=3000,
        )
        empty_state = self.page.evaluate(
            """() => {
                const input = document.getElementById('command-palette-input');
                return {
                    hasActiveDescendant: input.hasAttribute('aria-activedescendant'),
                    liveText: document.getElementById('hugur-a11y-live-polite')?.textContent || '',
                };
            }"""
        )
        self.assertFalse(empty_state["hasActiveDescendant"])
        self.assertIn("No matching commands", empty_state["liveText"])

        self.page.keyboard.press("Enter")
        self.assertFalse(self._is_hidden("command-palette-modal"))

        # 4. Escape closes palette, resets combobox ARIA, and restores trigger focus (#btn-new-chat)
        self.page.keyboard.press("Escape")
        esc_state = self.page.evaluate(
            """async () => {
                await new Promise(r => setTimeout(r, 40));
                const input = document.getElementById('command-palette-input');
                return {
                    hidden: document.getElementById('command-palette-modal').classList.contains('hidden'),
                    ariaExpanded: input.getAttribute('aria-expanded'),
                    hasActiveDescendant: input.hasAttribute('aria-activedescendant'),
                    activeId: document.activeElement ? document.activeElement.id : null,
                };
            }"""
        )
        self.assertTrue(esc_state["hidden"])
        self.assertEqual(esc_state["ariaExpanded"], "false")
        self.assertFalse(esc_state["hasActiveDescendant"])
        self.assertEqual(esc_state["activeId"], "btn-new-chat")

        # 5. Executing a slash command preserves focus on #chat-input (not stolen back to #btn-new-chat)
        self.page.evaluate(
            """async () => {
                document.getElementById('btn-new-chat').focus();
                openCommandPalette();
                await new Promise(r => setTimeout(r, 40));
            }"""
        )
        self.page.fill("#command-palette-input", "/help")
        self.page.keyboard.press("Enter")
        slash_focus = self.page.evaluate(
            """async () => {
                await new Promise(r => setTimeout(r, 60));
                return {
                    hidden: document.getElementById('command-palette-modal').classList.contains('hidden'),
                    appInert: Boolean(document.querySelector('.app-container')?.inert),
                    activeId: document.activeElement ? document.activeElement.id : null,
                };
            }"""
        )
        self.assertTrue(slash_focus["hidden"])
        self.assertFalse(slash_focus["appInert"])
        self.assertEqual(slash_focus["activeId"], "chat-input")

        # 6. Executing a non-focusing command restores trigger focus instead of dropping to BODY
        self.page.evaluate(
            """async () => {
                document.getElementById('btn-new-chat').focus();
                openCommandPalette();
                await new Promise(r => setTimeout(r, 40));
            }"""
        )
        self.page.fill("#command-palette-input", "Toggle Dark / Light Theme")
        self.page.keyboard.press("Enter")
        theme_focus = self.page.evaluate(
            """async () => {
                await new Promise(r => setTimeout(r, 60));
                return {
                    hidden: document.getElementById('command-palette-modal').classList.contains('hidden'),
                    activeId: document.activeElement ? document.activeElement.id : null,
                };
            }"""
        )
        self.assertTrue(theme_focus["hidden"])
        self.assertEqual(theme_focus["activeId"], "btn-new-chat")

        # 7. Modal-to-modal handoff to #shortcuts-help-modal focuses inside shortcuts modal cleanly
        self.page.evaluate(
            """async () => {
                document.getElementById('btn-new-chat').focus();
                openCommandPalette();
                await new Promise(r => setTimeout(r, 40));
            }"""
        )
        self.page.click("#btn-palette-open-shortcuts")
        handoff_state = self.page.evaluate(
            """async () => {
                await new Promise(r => setTimeout(r, 60));
                const shortcuts = document.getElementById('shortcuts-help-modal');
                return {
                    paletteHidden: document.getElementById('command-palette-modal').classList.contains('hidden'),
                    shortcutsVisible: !shortcuts.classList.contains('hidden'),
                    focusInShortcuts: shortcuts.contains(document.activeElement),
                };
            }"""
        )
        self.assertTrue(handoff_state["paletteHidden"])
        self.assertTrue(handoff_state["shortcutsVisible"])
        self.assertTrue(handoff_state["focusInShortcuts"])
        self.page.keyboard.press("Escape")
        self.assertTrue(self._is_hidden("shortcuts-help-modal"))

    def test_mcp_secret_modal_masking_dom_clearing_and_json_safe_insert(self):
        # 1. Verify #mcp-secret-modal opens on click, masks input, toggles visibility,
        #    and clears secret from DOM on Escape without mutating mcp.json.
        escape_res = self.page.evaluate(
            """async () => {
                const editor = document.getElementById('mcp-json-editor');
                const initialJson = JSON.stringify({
                    mcpServers: {
                        github: {
                            command: "npx",
                            args: ["-y", "@modelcontextprotocol/server-github"],
                            env: { GITHUB_PERSONAL_ACCESS_TOKEN: "" }
                        }
                    }
                }, null, 2);
                editor.value = initialJson;
                const pos = initialJson.indexOf('""') + 1;
                editor.selectionStart = pos;
                editor.selectionEnd = pos;

                document.getElementById('btn-mcp-vault-secret').click();
                await new Promise(r => setTimeout(r, 30));

                const modal = document.getElementById('mcp-secret-modal');
                const paiDialog = document.getElementById('pai-dialog-modal');
                const refInput = document.getElementById('mcp-secret-ref-input');
                const valInput = document.getElementById('mcp-secret-value-input');
                const toggleBtn = document.getElementById('btn-toggle-mcp-secret-visibility');
                const noticeText = (document.getElementById('mcp-secret-storage-notice')?.textContent || '').trim();

                const initialType = valInput.type;
                refInput.value = 'github_token';
                refInput.dispatchEvent(new Event('input', { bubbles: true }));
                valInput.value = 'ghp_' + 'EscapeClearTest123456';

                toggleBtn.click();
                const revealedType = valInput.type;
                const pressedAfterReveal = toggleBtn.getAttribute('aria-pressed');

                toggleBtn.click();
                const reMaskedType = valInput.type;

                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 30));

                return {
                    modalOpened: !modal.classList.contains('hidden') ? false : true,
                    paiDialogRemainedHidden: paiDialog.classList.contains('hidden'),
                    initialType,
                    revealedType,
                    pressedAfterReveal,
                    reMaskedType,
                    clearedAfterEscape: valInput.value === '',
                    resetTypeAfterEscape: valInput.type === 'password',
                    editorUnchanged: editor.value === initialJson,
                    noticeText,
                };
            }"""
        )
        self.assertTrue(escape_res["modalOpened"])
        self.assertTrue(escape_res["paiDialogRemainedHidden"])
        self.assertEqual(escape_res["initialType"], "password")
        self.assertEqual(escape_res["revealedType"], "text")
        self.assertEqual(escape_res["pressedAfterReveal"], "true")
        self.assertEqual(escape_res["reMaskedType"], "password")
        self.assertTrue(escape_res["clearedAfterEscape"])
        self.assertTrue(escape_res["resetTypeAfterEscape"])
        self.assertTrue(escape_res["editorUnchanged"])
        self.assertNotIn("DPAPI", escape_res["noticeText"])
        self.assertNotIn("mcp_vault.json", escape_res["noticeText"])

        # 2. Verify submitting #mcp-secret-modal stores via bridge, inserts valid JSON,
        #    and clears the secret input value immediately from the DOM.
        submit_res = self.page.evaluate(
            """async () => {
                const editor = document.getElementById('mcp-json-editor');
                const pos = editor.value.indexOf('""') + 1;
                editor.selectionStart = pos;
                editor.selectionEnd = pos;

                document.getElementById('btn-mcp-vault-secret').click();
                await new Promise(r => setTimeout(r, 30));

                const refInput = document.getElementById('mcp-secret-ref-input');
                const valInput = document.getElementById('mcp-secret-value-input');
                refInput.value = 'github_token';
                valInput.value = 'ghp_' + 'SubmitInsertTest98765';

                document.getElementById('btn-save-mcp-secret-modal').click();
                await new Promise(r => setTimeout(r, 150));

                const modalHidden = document.getElementById('mcp-secret-modal').classList.contains('hidden');
                let parsed = null;
                try { parsed = JSON.parse(editor.value); } catch (_) {}
                return {
                    modalHidden,
                    valCleared: valInput.value === '',
                    insertedTokenRef: parsed?.mcpServers?.github?.env?.GITHUB_PERSONAL_ACCESS_TOKEN || null,
                };
            }"""
        )
        self.assertTrue(submit_res["modalHidden"])
        self.assertTrue(submit_res["valCleared"])
        self.assertEqual(submit_res["insertedTokenRef"], "${VAULT:github_token}")

        # 3. Verify showPaiPrompt({ secret: true }) masks #pai-dialog-input and clears on close.
        prompt_res = self.page.evaluate(
            """async () => {
                const p = showPaiPrompt({
                    title: 'Sensitive Prompt',
                    message: 'Enter token',
                    secret: true,
                });
                await new Promise(r => setTimeout(r, 30));
                const input = document.getElementById('pai-dialog-input');
                const toggle = document.getElementById('pai-dialog-input-toggle');
                const maskedType = input.type;
                const toggleVisible = !toggle.classList.contains('hidden');
                input.value = 'tok_' + 'PaiPromptMasked12345';
                toggle.click();
                const revealedType = input.type;
                document.getElementById('pai-dialog-cancel').click();
                const resolved = await p;
                return {
                    maskedType,
                    toggleVisible,
                    revealedType,
                    resolved,
                    clearedAfterClose: input.value === '',
                    resetTypeAfterClose: input.type === 'text',
                    toggleHiddenAfterClose: toggle.classList.contains('hidden'),
                };
            }"""
        )
        self.assertEqual(prompt_res["maskedType"], "password")
        self.assertTrue(prompt_res["toggleVisible"])
        self.assertEqual(prompt_res["revealedType"], "text")
        self.assertIsNone(prompt_res["resolved"])
        self.assertTrue(prompt_res["clearedAfterClose"])
        self.assertTrue(prompt_res["resetTypeAfterClose"])
        self.assertTrue(prompt_res["toggleHiddenAfterClose"])


if __name__ == "__main__":
    unittest.main()
