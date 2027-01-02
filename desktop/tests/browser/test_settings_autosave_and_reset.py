"""
Playwright browser regression tests for Settings instant auto-save,
scoped reset confirmation modal, and OS-accurate Integrations storage copy.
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
            """async () => {
                document.querySelectorAll('.tab-view').forEach((v) => v.classList.remove('active'));
                const view = document.getElementById('view-settings');
                if (view) view.classList.add('active');
                if (typeof ensureTabFeatures === 'function') {
                    await ensureTabFeatures('settings');
                }
            }"""
        )
        self.page.wait_for_function(
            "() => Boolean(document.getElementById('settings-category-tabs')?._settingsNavWired)",
            timeout=10000,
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
        self.assertEqual(reset_btn.inner_text().strip(), "Reset Settings...")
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
                titleGeneration: document.getElementById('reset-scope-title-generation').checked,
                audio: document.getElementById('reset-scope-audio').checked,
                lifecycle: document.getElementById('reset-scope-lifecycle').checked,
                activeId: document.activeElement ? document.activeElement.id : null,
            })"""
        )
        self.assertTrue(defaults["appearance"])
        self.assertFalse(defaults["titleGeneration"])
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
        self.page.click("#settings-tab-integrations")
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

    def test_category_tabs_session_persistence_and_keyboard_navigation(self):
        # Default active tab is General & Appearance
        self.assertEqual(
            self.page.locator("#settings-tab-general").get_attribute("aria-selected"),
            "true",
        )
        self.assertTrue(self.page.locator("#settings-appearance-card").is_visible())
        self.assertTrue(
            self.page.locator("#settings-title-generation-card").is_visible()
        )
        self.assertFalse(self.page.locator("#audio-voice-settings-card").is_visible())
        self.assertFalse(self.page.locator("#card-software-update").is_visible())

        # Keyboard navigation: ArrowDown -> voice, End -> updates, Home -> general
        self.page.locator("#settings-tab-general").focus()
        self.page.keyboard.press("ArrowDown")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "settings-tab-voice",
        )
        self.assertTrue(self.page.locator("#audio-voice-settings-card").is_visible())
        self.assertFalse(self.page.locator("#settings-appearance-card").is_visible())

        self.page.keyboard.press("End")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "settings-tab-updates",
        )
        self.assertTrue(self.page.locator("#card-software-update").is_visible())
        self.assertTrue(self.page.locator("#settings-system-health-card").is_visible())
        self.assertTrue(
            self.page.locator("#settings-runtime-diagnostics-card").is_visible()
        )
        self.assertEqual(
            self.page.evaluate(
                "() => sessionStorage.getItem('pai_settings_active_tab')"
            ),
            "updates",
        )

        # Reload preserves active tab via sessionStorage
        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_selector("#view-settings", state="attached", timeout=10000)
        self._open_settings_view()
        self.assertEqual(
            self.page.locator("#settings-tab-updates").get_attribute("aria-selected"),
            "true",
        )
        self.assertTrue(self.page.locator("#card-software-update").is_visible())
        self.assertFalse(self.page.locator("#settings-appearance-card").is_visible())

        # Home returns to general
        self.page.locator("#settings-tab-updates").focus()
        self.page.keyboard.press("Home")
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id"),
            "settings-tab-general",
        )
        self.assertTrue(self.page.locator("#settings-appearance-card").is_visible())

    def test_cross_category_search_filters_cards_and_empty_state(self):
        search = self.page.locator("#settings-search-input")

        # Search 'whisper' -> shows Audio & Voice card across categories
        search.fill("whisper")
        self.assertTrue(self.page.locator("#audio-voice-settings-card").is_visible())
        self.assertFalse(self.page.locator("#settings-appearance-card").is_visible())
        self.assertFalse(self.page.locator("#settings-integrations-card").is_visible())
        self.assertFalse(self.page.locator("#settings-search-empty").is_visible())

        # Search 'github' -> shows Integrations and Software Updates cards
        search.fill("github")
        self.assertTrue(self.page.locator("#settings-integrations-card").is_visible())
        self.assertFalse(self.page.locator("#audio-voice-settings-card").is_visible())

        # Search nonsense -> shows empty state and hides all cards
        search.fill("zzznonexistentsettingzzz")
        self.assertTrue(self.page.locator("#settings-search-empty").is_visible())
        self.assertFalse(self.page.locator("#settings-appearance-card").is_visible())

        # Clear Search button restores active category panel
        self.page.click("#btn-reset-settings-search")
        self.assertEqual(search.input_value(), "")
        self.assertFalse(self.page.locator("#settings-search-empty").is_visible())
        self.assertTrue(self.page.locator("#settings-appearance-card").is_visible())

    def test_lifecycle_reset_preserves_title_generation_and_title_scope_resets_it(self):
        self.page.evaluate(
            """() => {
                setAutoTitleEnabled(false);
                const sel = document.getElementById('setting-title-generation-model');
                if (sel && !Array.from(sel.options).some(o => o.value === 'qwen2.5:3b')) {
                    const opt = document.createElement('option');
                    opt.value = 'qwen2.5:3b';
                    opt.textContent = 'qwen2.5:3b';
                    sel.appendChild(opt);
                }
                setTitleGenerationModel('qwen2.5:3b');
                localStorage.setItem('pai_close_behavior', 'exit');
                localStorage.setItem('pai_notify_complete', 'false');
                localStorage.setItem(TEMP_CHAT_DEFAULT_KEY, 'true');
            }"""
        )

        # Reset ONLY Lifecycle & Chat Privacy -> Title Generation must remain untouched
        self.page.click("#btn-reset-settings")
        self.page.uncheck("#reset-scope-appearance")
        self.page.check("#reset-scope-lifecycle")
        self.page.click("#btn-confirm-settings-reset")

        after_lifecycle = self.page.evaluate(
            """() => ({
                autoTitle: document.getElementById('setting-auto-generate-titles').checked,
                titleModel: document.getElementById('setting-title-generation-model').value,
                closeBehavior: localStorage.getItem('pai_close_behavior'),
                tempChat: localStorage.getItem(TEMP_CHAT_DEFAULT_KEY),
            })"""
        )
        self.assertFalse(after_lifecycle["autoTitle"])
        self.assertEqual(after_lifecycle["titleModel"], "qwen2.5:3b")
        self.assertEqual(after_lifecycle["closeBehavior"], "tray")
        self.assertIsNone(after_lifecycle["tempChat"])

        # Now reset ONLY Title Generation -> Title Generation resets to defaults
        self.page.click("#btn-reset-settings")
        self.page.uncheck("#reset-scope-appearance")
        self.page.check("#reset-scope-title-generation")
        self.page.click("#btn-confirm-settings-reset")

        after_title_reset = self.page.evaluate(
            """() => ({
                autoTitle: document.getElementById('setting-auto-generate-titles').checked,
                titleModel: document.getElementById('setting-title-generation-model').value,
            })"""
        )
        self.assertTrue(after_title_reset["autoTitle"])
        self.assertEqual(after_title_reset["titleModel"], "")

    def test_dev_update_simulator_gated_by_opt_in_flag_and_no_hardcoded_versions(self):
        # Verify static HTML in #card-software-update has zero stale conflicting beta strings
        # while keeping #update-status-title aligned with root VERSION (T148 / check_release_version.py)
        canonical_version = (
            (REPO_ROOT / "VERSION")
            .read_text(encoding="utf-8")
            .splitlines()[0]
            .strip()
            .lstrip("vV")
        )
        html_text = (UI_DIR / "index.html").read_text(encoding="utf-8")
        card_start = html_text.index('id="card-software-update"')
        card_end = html_text.index('id="settings-system-health-card"', card_start)
        card_html = html_text[card_start:card_end]
        for stale in ("v1.5.0-beta.2", "v1.4.0-beta.1", "HUGUR Studio is Up to Date"):
            self.assertNotIn(stale, card_html)
        self.assertIn("Checking version...", card_html)
        self.assertIn("New release available", card_html)
        self.assertIn(f"HUGUR Studio v{canonical_version}", card_html)

        self.page.click("#settings-tab-updates")
        # Switching to Beta channel must NOT expose #btn-simulate-update-dev
        self.page.select_option("#setting-update-channel", "beta")
        self.assertFalse(self.page.locator("#btn-simulate-update-dev").is_visible())

        # Enabling explicit developer opt-in flag reveals #btn-simulate-update-dev
        self.page.evaluate(
            "() => { localStorage.setItem('pai_dev_update_sim', 'true'); }"
        )
        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_selector("#view-settings", state="attached", timeout=10000)
        self._open_settings_view()
        self.page.click("#settings-tab-updates")
        self.assertTrue(self.page.locator("#btn-simulate-update-dev").is_visible())

        # Hydrating version via updateActiveVersionDisplay updates both badge and status title
        self.page.evaluate("() => updateActiveVersionDisplay('1.6.0-rc.1')")
        self.assertEqual(
            self.page.locator("#badge-current-version").inner_text().strip(),
            "v1.6.0-rc.1 (Installed)",
        )
        self.assertEqual(
            self.page.locator("#update-status-title").inner_text().strip(),
            "HUGUR Studio v1.6.0-rc.1",
        )

    def test_github_token_buttons_have_zero_clipping_at_1024_and_1280(self):
        for width, height in ((1024, 768), (1280, 800)):
            self.page.set_viewport_size({"width": width, "height": height})
            self.page.click("#settings-tab-integrations")
            metrics = self.page.evaluate(
                """() => {
                    const card = document.getElementById('settings-integrations-card');
                    const input = document.getElementById('github-token-input');
                    const saveBtn = document.getElementById('btn-save-github-token');
                    const clearBtn = document.getElementById('btn-clear-github-token');
                    const cardRect = card.getBoundingClientRect();
                    const saveRect = saveBtn.getBoundingClientRect();
                    const clearRect = clearBtn.getBoundingClientRect();
                    const inputRect = input.getBoundingClientRect();
                    return {
                        saveClipped: saveBtn.scrollWidth > saveBtn.clientWidth + 1,
                        clearClipped: clearBtn.scrollWidth > clearBtn.clientWidth + 1,
                        saveOverflowRight: saveRect.right > cardRect.right + 1,
                        clearOverflowRight: clearRect.right > cardRect.right + 1,
                        inputWidth: inputRect.width,
                        saveWidth: saveRect.width,
                        clearWidth: clearRect.width,
                    };
                }"""
            )
            self.assertFalse(
                metrics["saveClipped"],
                f"#btn-save-github-token clipped at {width}x{height}: {metrics}",
            )
            self.assertFalse(
                metrics["clearClipped"],
                f"#btn-clear-github-token clipped at {width}x{height}: {metrics}",
            )
            self.assertFalse(
                metrics["saveOverflowRight"],
                f"#btn-save-github-token overflowed card at {width}x{height}: {metrics}",
            )
            self.assertFalse(
                metrics["clearOverflowRight"],
                f"#btn-clear-github-token overflowed card at {width}x{height}: {metrics}",
            )
            self.assertGreater(metrics["inputWidth"], 120)

    def test_lab_toggle_labels_reflect_checked_state(self):
        self.page.click("#settings-tab-integrations")
        hm_label = self.page.locator(
            "label.toggle-pill:has(#setting-lab-humanizer) .toggle-text"
        )
        ft_label = self.page.locator(
            "label.toggle-pill:has(#setting-lab-finetune) .toggle-text"
        )

        # Default unset state -> Off
        self.assertEqual(hm_label.inner_text().strip(), "Off")
        self.assertEqual(ft_label.inner_text().strip(), "Off")

        # Toggle both on -> Enabled
        self.page.locator("label.toggle-pill:has(#setting-lab-humanizer)").click()
        self.page.locator("label.toggle-pill:has(#setting-lab-finetune)").click()
        self.assertEqual(hm_label.inner_text().strip(), "Enabled")
        self.assertEqual(ft_label.inner_text().strip(), "Enabled")

        # Reload preserves Enabled label from localStorage
        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_selector("#view-settings", state="attached", timeout=10000)
        self._open_settings_view()
        self.page.click("#settings-tab-integrations")
        self.assertEqual(hm_label.inner_text().strip(), "Enabled")
        self.assertEqual(ft_label.inner_text().strip(), "Enabled")

        # Toggle back off -> Off
        self.page.locator("label.toggle-pill:has(#setting-lab-humanizer)").click()
        self.page.locator("label.toggle-pill:has(#setting-lab-finetune)").click()
        self.assertEqual(hm_label.inner_text().strip(), "Off")
        self.assertEqual(ft_label.inner_text().strip(), "Off")

    def test_startup_update_checkbox_aligns_horizontally_at_1024(self):
        self.page.set_viewport_size({"width": 1024, "height": 768})
        self.page.click("#settings-tab-updates")
        layout = self.page.evaluate(
            """() => {
                const chk = document.getElementById('setting-auto-check-update');
                const label = chk.closest('label');
                const span = label.querySelector('span');
                const chkRect = chk.getBoundingClientRect();
                const spanRect = span.getBoundingClientRect();
                return {
                    hasWrapClass: label.classList.contains('flex-center-gap'),
                    chkLeft: chkRect.left,
                    chkRight: chkRect.right,
                    chkTop: chkRect.top,
                    chkBottom: chkRect.bottom,
                    spanLeft: spanRect.left,
                    spanTop: spanRect.top,
                };
            }"""
        )
        self.assertFalse(layout["hasWrapClass"])
        self.assertGreaterEqual(layout["spanLeft"], layout["chkRight"] - 1)
        self.assertLess(layout["spanTop"], layout["chkBottom"])

    def test_cross_tab_search_syncs_tabs_match_counts_and_restores_prior_tab(self):
        # Start on Integrations & Labs tab so restoring prior tab is verified
        self.page.click("#settings-tab-integrations")
        self.assertEqual(
            self.page.locator("#settings-tab-integrations").get_attribute(
                "aria-selected"
            ),
            "true",
        )

        search = self.page.locator("#settings-search-input")
        search.fill("github")

        # All category tabs lose .active and aria-selected="true" during active search
        tab_states = self.page.evaluate(
            """() => Array.from(document.querySelectorAll('.settings-category-tab')).map((btn) => ({
                key: btn.getAttribute('data-settings-tab'),
                active: btn.classList.contains('active'),
                ariaSelected: btn.getAttribute('aria-selected'),
                badgeVisible: !btn.querySelector('.settings-tab-match-count').classList.contains('hidden'),
                badgeText: btn.querySelector('.settings-tab-match-count').textContent.trim(),
            }))"""
        )
        by_key = {item["key"]: item for item in tab_states}
        for item in tab_states:
            self.assertFalse(item["active"], f"Stale active tab during search: {item}")
            self.assertEqual(item["ariaSelected"], "false")
            self.assertTrue(item["badgeVisible"])

        # Integrations and Updates each match 'github'; General and Voice match 0
        self.assertEqual(by_key["general"]["badgeText"], "0")
        self.assertEqual(by_key["voice"]["badgeText"], "0")
        self.assertGreaterEqual(int(by_key["integrations"]["badgeText"]), 1)
        self.assertGreaterEqual(int(by_key["updates"]["badgeText"]), 1)

        # Compact search results bar is visible with Clear Search button
        results_bar = self.page.locator("#settings-search-results-bar")
        self.assertTrue(results_bar.is_visible())
        self.assertIn(
            'for "github"',
            self.page.locator("#settings-search-results-summary").inner_text(),
        )

        # Clicking Clear Search in the results bar restores Integrations & Labs tab
        self.page.click("#btn-clear-settings-search-bar")
        self.assertEqual(search.input_value(), "")
        self.assertFalse(results_bar.is_visible())
        self.assertEqual(
            self.page.locator("#settings-tab-integrations").get_attribute(
                "aria-selected"
            ),
            "true",
        )
        self.assertTrue(
            self.page.evaluate(
                "() => document.getElementById('settings-tab-integrations').classList.contains('active')"
            )
        )
        self.assertTrue(self.page.locator("#settings-integrations-card").is_visible())
        self.assertFalse(self.page.locator("#card-software-update").is_visible())

        # Match count badges are hidden again after clearing search
        hidden_badges = self.page.evaluate(
            """() => Array.from(document.querySelectorAll('.settings-tab-match-count')).every(
                (el) => el.classList.contains('hidden')
            )"""
        )
        self.assertTrue(hidden_badges)

    def test_lifecycle_card_in_general_and_header_subtitle_covers_all_categories(self):
        lifecycle_parent = self.page.evaluate(
            """() => {
                const card = document.getElementById('settings-lifecycle-card');
                const panel = card ? card.closest('.settings-tab-panel') : null;
                return {
                    panelId: panel ? panel.id : null,
                    category: card ? card.getAttribute('data-settings-category') : null,
                };
            }"""
        )
        self.assertEqual(lifecycle_parent["panelId"], "settings-panel-general")
        self.assertEqual(lifecycle_parent["category"], "general")
        self.assertTrue(self.page.locator("#settings-lifecycle-card").is_visible())

        subtitle = (
            self.page.locator("#view-settings .settings-panel-header-copy p")
            .inner_text()
            .strip()
            .lower()
        )
        for keyword in ("appearance", "voice", "integrations", "updates"):
            self.assertIn(keyword, subtitle)


if __name__ == "__main__":
    unittest.main()
