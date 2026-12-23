"""
Playwright browser regression tests for Settings instant auto-save,
scoped reset confirmation modal, and OS-accurate Integrations storage copy.
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _SettingsMockBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and minimal mocked /api/* responses."""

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
        if self.path.startswith("/api/system/capabilities"):
            self._send_json(
                {
                    "os_family": "linux",
                    "desktop_environment": "GNOME",
                    "tray_supported": True,
                    "notifications_available": True,
                }
            )
            return
        if self.path.startswith("/api/doctor"):
            self._send_json({"ok": True, "platform_os": "linux"})
            return
        if self.path.startswith("/api/"):
            self._send_json({"ok": True})
            return
        super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        self._send_json({"ok": True})


class TestSettingsAutoSaveAndScopedReset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = None
        cls.browser = None
        cls.server = None
        cls.pw, cls.browser = start_playwright_chromium()
        try:
            cls.server = ThreadingHTTPServer(
                ("127.0.0.1", 0), _SettingsMockBridgeHandler
            )
            cls.port = cls.server.server_address[1]
            cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
            cls.thread.start()
        except Exception:
            if cls.server is not None:
                cls.server.shutdown()
                cls.server.server_close()
            stop_playwright_chromium(cls.pw, cls.browser)
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.server is not None:
            cls.server.shutdown()
            cls.server.server_close()
        stop_playwright_chromium(cls.pw, cls.browser)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 860})
        self.page = self.context.new_page()
        self.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{self.port}';"
        )
        self.page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="domcontentloaded"
        )
        self.page.wait_for_selector("#view-settings", state="attached", timeout=10000)
        self._open_settings_view()

    def tearDown(self):
        self.context.close()

    def _open_settings_view(self):
        self.page.evaluate(
            """() => {
                document.querySelectorAll('.tab-view').forEach((v) => v.classList.remove('active'));
                const view = document.getElementById('view-settings');
                if (view) view.classList.add('active');
            }"""
        )

    def test_auto_save_controls_persist_across_reload_without_save_button(self):
        self.assertEqual(self.page.locator("#btn-save-settings").count(), 0)
        autosave_note = self.page.locator("#settings-autosave-status")
        self.assertTrue(autosave_note.is_visible())
        self.assertEqual(
            autosave_note.inner_text().strip(), "Changes saved automatically"
        )

        self.page.select_option("#setting-font-family", "fira")
        self.page.select_option("#setting-font-size", "16px")
        self.page.uncheck("#setting-notify-complete")

        stored = self.page.evaluate(
            """() => ({
                settings: JSON.parse(localStorage.getItem('pai_settings') || '{}'),
                notify: localStorage.getItem('pai_notify_complete'),
                hasFiraClass: document.body.classList.contains('font-fira'),
                fontSizeVar: document.documentElement.style.getPropertyValue('--font-mono-size'),
            })"""
        )
        self.assertEqual(stored["settings"], {"font": "fira", "size": "16px"})
        self.assertEqual(stored["notify"], "false")
        self.assertTrue(stored["hasFiraClass"])
        self.assertEqual(stored["fontSizeVar"], "16px")

        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_selector("#view-settings", state="attached", timeout=10000)
        self._open_settings_view()

        after_reload = self.page.evaluate(
            """() => ({
                font: document.getElementById('setting-font-family').value,
                size: document.getElementById('setting-font-size').value,
                notifyChecked: document.getElementById('setting-notify-complete').checked,
            })"""
        )
        self.assertEqual(after_reload["font"], "fira")
        self.assertEqual(after_reload["size"], "16px")
        self.assertFalse(after_reload["notifyChecked"])

    def test_reset_appearance_modal_cancel_and_keyboard_a11y(self):
        self.page.evaluate(
            """() => {
                localStorage.setItem('pai_settings', JSON.stringify({ font: 'cascadia', size: '14px' }));
                localStorage.setItem('pai_color_mode', 'light');
                localStorage.setItem('pai_reduced_motion', 'reduce');
                localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify({ sttModel: 'small', ttsVoice: 'system:default', ttsSpeed: 1.5, autoRead: true }));
                localStorage.setItem('pai_close_behavior', 'exit');
                localStorage.setItem('pai_notify_complete', 'false');
                localStorage.setItem(TEMP_CHAT_DEFAULT_KEY, 'true');
            }"""
        )

        reset_btn = self.page.locator("#btn-reset-settings")
        self.assertEqual(reset_btn.inner_text().strip(), "Reset Appearance")
        reset_btn.focus()
        reset_btn.click()

        modal = self.page.locator("#settings-reset-confirm-modal")
        self.assertTrue(modal.is_visible())
        self.assertEqual(modal.get_attribute("role"), "alertdialog")
        self.assertEqual(modal.get_attribute("aria-modal"), "true")

        # Default scope selection: only Appearance checked
        defaults = self.page.evaluate(
            """() => ({
                appearance: document.getElementById('reset-scope-appearance').checked,
                audio: document.getElementById('reset-scope-audio').checked,
                lifecycle: document.getElementById('reset-scope-lifecycle').checked,
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertTrue(defaults["appearance"])
        self.assertFalse(defaults["audio"])
        self.assertFalse(defaults["lifecycle"])
        self.assertEqual(defaults["activeId"], "btn-cancel-settings-reset")

        # Unchecking all scopes disables the confirm button
        self.page.uncheck("#reset-scope-appearance")
        self.assertTrue(self.page.locator("#btn-confirm-settings-reset").is_disabled())

        # Escape cancels without changing localStorage and restores focus to #btn-reset-settings
        self.page.keyboard.press("Escape")
        self.assertFalse(modal.is_visible())
        restored = self.page.evaluate(
            """() => ({
                activeId: document.activeElement ? document.activeElement.id : null,
                settings: localStorage.getItem('pai_settings'),
                audio: localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY),
                temp: localStorage.getItem(TEMP_CHAT_DEFAULT_KEY),
            })"""
        )
        self.assertEqual(restored["activeId"], "btn-reset-settings")
        self.assertIsNotNone(restored["settings"])
        self.assertIsNotNone(restored["audio"])
        self.assertEqual(restored["temp"], "true")

    def test_default_reset_preserves_audio_lifecycle_and_labs(self):
        self.page.evaluate(
            """() => {
                localStorage.setItem('pai_settings', JSON.stringify({ font: 'consolas', size: '16px' }));
                localStorage.setItem('pai_color_mode', 'light');
                localStorage.setItem('pai_reduced_motion', 'reduce');
                localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify({ sttModel: 'medium', ttsVoice: 'system:default', ttsSpeed: 1.5, autoRead: true }));
                localStorage.setItem('pai_close_behavior', 'exit');
                localStorage.setItem('pai_notify_complete', 'false');
                localStorage.setItem(TEMP_CHAT_DEFAULT_KEY, 'true');
                localStorage.setItem('pai_lab_humanizer', 'true');
            }"""
        )

        self.page.click("#btn-reset-settings")
        self.page.click("#btn-confirm-settings-reset")

        state = self.page.evaluate(
            """() => ({
                settings: localStorage.getItem('pai_settings'),
                colorMode: localStorage.getItem('pai_color_mode'),
                motion: localStorage.getItem('pai_reduced_motion'),
                audio: JSON.parse(localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY) || '{}'),
                closeBehavior: localStorage.getItem('pai_close_behavior'),
                notify: localStorage.getItem('pai_notify_complete'),
                tempChat: localStorage.getItem(TEMP_CHAT_DEFAULT_KEY),
                labHumanizer: localStorage.getItem('pai_lab_humanizer'),
                fontValue: document.getElementById('setting-font-family').value,
                sizeValue: document.getElementById('setting-font-size').value,
            })"""
        )
        self.assertIsNone(state["settings"])
        self.assertIsNone(state["colorMode"])
        self.assertIsNone(state["motion"])
        self.assertEqual(state["fontValue"], "jetbrains")
        self.assertEqual(state["sizeValue"], "13px")
        self.assertEqual(state["audio"].get("sttModel"), "medium")
        self.assertEqual(state["closeBehavior"], "exit")
        self.assertEqual(state["notify"], "false")
        self.assertEqual(state["tempChat"], "true")
        self.assertEqual(state["labHumanizer"], "true")

    def test_optional_scopes_reset_audio_and_lifecycle_completely(self):
        self.page.evaluate(
            """() => {
                localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify({ sttModel: 'medium', ttsVoice: 'system:default', ttsSpeed: 2, autoRead: true }));
                localStorage.setItem('pai_close_behavior', 'exit');
                localStorage.setItem('pai_notify_complete', 'false');
                localStorage.setItem(TEMP_CHAT_DEFAULT_KEY, 'true');
                localStorage.setItem('pai_lab_humanizer', 'true');
                const exitRadio = document.querySelector('input[name="setting-close-behavior"][value="exit"]');
                if (exitRadio) exitRadio.checked = true;
                document.getElementById('setting-notify-complete').checked = false;
                document.getElementById('setting-temp-chat-default').checked = true;
            }"""
        )

        self.page.click("#btn-reset-settings")
        self.page.check("#reset-scope-audio")
        self.page.check("#reset-scope-lifecycle")
        self.page.click("#btn-confirm-settings-reset")

        state = self.page.evaluate(
            """() => ({
                audio: localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY),
                closeBehavior: localStorage.getItem('pai_close_behavior'),
                notify: localStorage.getItem('pai_notify_complete'),
                tempChat: localStorage.getItem(TEMP_CHAT_DEFAULT_KEY),
                labHumanizer: localStorage.getItem('pai_lab_humanizer'),
                trayChecked: document.querySelector('input[name="setting-close-behavior"][value="tray"]').checked,
                notifyChecked: document.getElementById('setting-notify-complete').checked,
                tempChecked: document.getElementById('setting-temp-chat-default').checked,
                sttValue: document.getElementById('setting-audio-stt-model').value,
            })"""
        )
        self.assertIsNone(state["audio"])
        self.assertEqual(state["closeBehavior"], "tray")
        self.assertEqual(state["notify"], "true")
        self.assertIsNone(state["tempChat"])
        self.assertTrue(state["trayChecked"])
        self.assertTrue(state["notifyChecked"])
        self.assertFalse(state["tempChecked"])
        self.assertEqual(state["sttValue"], "base")
        self.assertEqual(state["labHumanizer"], "true")

    def test_integrations_storage_copy_matches_host_os(self):
        storage_el = self.page.locator("#github-token-storage-copy")

        self.page.evaluate("() => applyPlatformOsCopy('windows')")
        self.assertEqual(
            storage_el.inner_text().strip(),
            "protected with Windows Credential Protection",
        )

        self.page.evaluate("() => applyPlatformOsCopy('darwin')")
        self.assertEqual(
            storage_el.inner_text().strip(),
            "stored locally with owner-only file permissions",
        )

        self.page.evaluate(
            "() => applySystemCapabilitiesToUI({ os_family: 'windows', desktop_environment: 'Windows' })"
        )
        self.assertEqual(
            storage_el.inner_text().strip(),
            "protected with Windows Credential Protection",
        )

        self.page.evaluate(
            "() => applySystemCapabilitiesToUI({ os_family: 'linux', desktop_environment: 'GNOME' })"
        )
        self.assertEqual(
            storage_el.inner_text().strip(),
            "stored locally with owner-only file permissions",
        )


if __name__ == "__main__":
    unittest.main()
