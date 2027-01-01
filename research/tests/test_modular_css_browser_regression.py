"""Focused browser visual/DOM regression tests for modular CSS architecture.

Verifies against a live loopback ``desktop/bridge_server.py`` instance:
1. Dark & Light theme polarity, pre-paint ``theme_init.js``, and ordered
   ``@layer`` stylesheet loading with zero failed CSS/JS requests or overflow.
2. Overlay stacking order (``--z-*`` tokens from PR #277) across drawers,
   floating widgets, popovers, submenus, modals, ``#pai-dialog-modal``,
   ``#toast-container`` (unoccluded above modals), titlebar, and context menu,
   plus ``@layer utilities`` ``.hidden`` hiding without ``!important``.
3. Native splash screen (``/splash.html``) dark and light monochrome rendering,
   pre-paint theme application, and ``aria-hidden="true"`` on ``.pulse-dot``.
4. Dynamically lazy-loaded OpenUI styles (``assets/openui/openui-styles.css``
   inserted before ``style.css``) with ``openui_theme.css`` overrides winning
   without ``!important`` and live ``data-theme`` polarity synchronization.

Skips cleanly with allowlisted reasons when Playwright or Chromium is absent.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BRIDGE_SCRIPT = REPO_ROOT / "desktop" / "bridge_server.py"

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


def _drain_bridge_stream(stream) -> None:
    for _ in stream:
        pass


def _start_ephemeral_bridge(temp_home: str, token: str) -> tuple[subprocess.Popen, int]:
    env = os.environ.copy()
    env["HOME"] = temp_home
    env["USERPROFILE"] = temp_home
    env["PAI_CONFIG_DIR"] = str(Path(temp_home) / ".pai")
    env["PAI_BRIDGE_TOKEN"] = token
    env["PAI_DISABLE_WINREG"] = "1"
    env["PAI_INTERNET_ENABLED"] = "0"
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{env['PYTHONPATH']}"
        if env.get("PYTHONPATH")
        else str(REPO_ROOT)
    )

    proc = subprocess.Popen(
        [sys.executable, "-u", str(BRIDGE_SCRIPT), "--port", "0"],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 20.0
    port = None
    assert proc.stdout is not None
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(
                0.05
            )  # allow-fixed-wait: bounded polling backoff waiting for bridge subprocess startup
            continue
        if "PAI_BRIDGE_READY" in line:
            payload_str = line.split("PAI_BRIDGE_READY", 1)[1].strip()
            data = json.loads(payload_str)
            port = int(data["port"])
            break
    if port is None:
        stderr_out = ""
        try:
            proc.terminate()
            _, stderr_out = proc.communicate(timeout=5)
        except Exception:
            proc.kill()
        raise RuntimeError(
            f"bridge_server.py failed to emit PAI_BRIDGE_READY: {stderr_out}"
        )
    # The bridge logs every browser request. Drain both pipes after the READY
    # marker so a full browser suite cannot block the server on a full pipe.
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            threading.Thread(
                target=_drain_bridge_stream, args=(stream,), daemon=True
            ).start()
    return proc, port


class TestModularCSSBrowserRegression(unittest.TestCase):
    """Live Chromium DOM & visual regression checks for modular CSS & OpenUI."""

    _pw = None
    _browser = None
    _bridge_proc = None
    _temp_dir = None
    _port = 0
    _token = ""

    @classmethod
    def setUpClass(cls):
        cls._pw, cls._browser = start_playwright_chromium()
        try:
            cls._temp_dir = tempfile.mkdtemp(prefix="hugur_css_qa_")
            cls._token = secrets.token_hex(16)
            cls._bridge_proc, cls._port = _start_ephemeral_bridge(
                cls._temp_dir, cls._token
            )
        except BaseException:
            cls._teardown_resources()
            raise

    @classmethod
    def _teardown_resources(cls):
        stop_playwright_chromium(cls._pw, cls._browser)
        cls._browser = None
        cls._pw = None
        if cls._bridge_proc is not None:
            try:
                cls._bridge_proc.terminate()
                cls._bridge_proc.wait(timeout=5)
            except Exception:
                try:
                    cls._bridge_proc.kill()
                except Exception:
                    pass
            for stream in (cls._bridge_proc.stdout, cls._bridge_proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            cls._bridge_proc = None
        if cls._temp_dir is not None:
            shutil.rmtree(cls._temp_dir, ignore_errors=True)
            cls._temp_dir = None

    @classmethod
    def tearDownClass(cls):
        cls._teardown_resources()

    def _base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def _app_url(self) -> str:
        return f"{self._base_url()}/#token={self._token}&port={self._port}"

    def _maybe_screenshot(self, page, filename: str) -> None:
        out_dir = os.environ.get("HUGUR_SAVE_QA_SCREENSHOTS", "").strip()
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(out_dir) / filename))

    def test_dark_and_light_theme_polarity_and_modular_css_load_order(self):
        context = self._browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            page = context.new_page()
            failed_assets: list[str] = []
            loaded_css: list[str] = []

            def on_response(resp):
                url = resp.url
                if url.startswith(self._base_url()):
                    path = url.split(self._base_url(), 1)[1].split("?", 1)[0]
                    if path.endswith(".css"):
                        loaded_css.append(path)
                    if resp.status >= 400 and (
                        path.endswith(".css") or path.endswith(".js")
                    ):
                        failed_assets.append(f"{resp.status} {path}")

            page.on("response", on_response)
            page.goto(self._app_url(), wait_until="domcontentloaded")
            page.wait_for_selector("#chat-form", state="attached", timeout=15000)

            self.assertEqual(
                failed_assets, [], f"Failed static CSS/JS loads: {failed_assets}"
            )

            expected_links = [
                "style.css",
                "styles/tokens.css",
                "styles/reset.css",
                "styles/layout.css",
                "styles/layout_workspace.css",
                "styles/components_popups.css",
                "styles/components.css",
                "styles/components_overlays.css",
                "styles/components_dock_compare.css",
                "styles/views/chat.css",
                "styles/views/chat_folder_drawer.css",
                "styles/views/chat_menus_banners.css",
                "styles/views/chat_messages.css",
                "styles/views/chat_composer.css",
                "styles/views/chat_overlays.css",
                "styles/views/projects.css",
                "styles/views/models.css",
                "styles/views/providers.css",
                "styles/views/cowork.css",
                "styles/views/tools.css",
                "styles/views/office.css",
                "styles/views/diagnostics_shell.css",
                "styles/views/responsive.css",
                "styles/views/drawers.css",
                "styles/views/drawers_artifacts.css",
                "styles/views/model_hub.css",
                "styles/views/developer.css",
                "styles/views/security_diagnostics.css",
                "styles/views/onboarding.css",
                "styles/views/cowork_composer.css",
                "styles/views/prompts_presets.css",
                "styles/views/presets_drawer.css",
                "styles/views/settings_panel.css",
                "openui_theme.css",
            ]
            actual_links = page.evaluate(
                """() => Array.from(document.head.querySelectorAll('link[rel="stylesheet"]'))
                .map(el => (el.getAttribute('href') || '').split('?')[0])"""
            )
            self.assertEqual(actual_links, expected_links)

            # Dark mode default assertions
            dark_state = page.evaluate(
                """() => {
                const overlay = document.getElementById('startup-resource-overlay');
                if (overlay) { overlay.classList.add('hidden'); overlay.style.display = 'none'; }
                const bodyStyle = getComputedStyle(document.body);
                return {
                    theme: document.documentElement.getAttribute('data-theme'),
                    bodyClasses: Array.from(document.body.classList),
                    bg: bodyStyle.backgroundColor,
                    color: bodyStyle.color,
                    overflow: document.documentElement.scrollWidth > window.innerWidth,
                };
                }"""
            )
            self.assertEqual(dark_state["theme"], "dark")
            self.assertNotIn("dark-theme", dark_state["bodyClasses"])
            self.assertNotIn("light-theme", dark_state["bodyClasses"])
            self.assertEqual(dark_state["bg"], "rgb(0, 0, 0)")
            self.assertEqual(dark_state["color"], "rgb(255, 255, 255)")
            self.assertFalse(dark_state["overflow"])
            self._maybe_screenshot(page, "regression_dark_1280.png")

            # Persist light mode and reload to verify pre-paint theme_init.js
            page.evaluate("() => localStorage.setItem('pai_color_mode', 'light')")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#chat-form", state="attached", timeout=15000)

            light_state = page.evaluate(
                """() => {
                const overlay = document.getElementById('startup-resource-overlay');
                if (overlay) { overlay.classList.add('hidden'); overlay.style.display = 'none'; }
                const bodyStyle = getComputedStyle(document.body);
                return {
                    theme: document.documentElement.getAttribute('data-theme'),
                    bodyClasses: Array.from(document.body.classList),
                    bg: bodyStyle.backgroundColor,
                    color: bodyStyle.color,
                    overflow: document.documentElement.scrollWidth > window.innerWidth,
                };
                }"""
            )
            self.assertEqual(light_state["theme"], "light")
            self.assertNotIn("dark-theme", light_state["bodyClasses"])
            self.assertNotIn("light-theme", light_state["bodyClasses"])
            self.assertEqual(light_state["bg"], "rgb(255, 255, 255)")
            self.assertEqual(light_state["color"], "rgb(0, 0, 0)")
            self.assertFalse(light_state["overflow"])
            self._maybe_screenshot(page, "regression_light_1280.png")
        finally:
            context.close()

    def test_modal_dialog_toast_overlay_stacking_and_hidden_utility(self):
        context = self._browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            page = context.new_page()
            page.goto(self._app_url(), wait_until="domcontentloaded")
            page.wait_for_selector("#pai-dialog-modal", state="attached", timeout=15000)

            stacking = page.evaluate(
                """() => {
                const overlay = document.getElementById('startup-resource-overlay');
                if (overlay) { overlay.classList.add('hidden'); overlay.style.display = 'none'; }

                // Verify .hidden utility hides modal-backdrop without !important
                const dialog = document.getElementById('pai-dialog-modal');
                dialog.classList.add('hidden');
                const hiddenDisplay = getComputedStyle(dialog).display;

                // Reveal a standard modal, #pai-dialog-modal, and a toast simultaneously
                const modals = Array.from(document.querySelectorAll('.modal-backdrop'));
                const stdModal = modals.find(m => m.id !== 'pai-dialog-modal');
                stdModal.classList.remove('hidden');
                dialog.classList.remove('hidden');

                const toastContainer = document.getElementById('toast-container');
                const toastEl = document.createElement('div');
                toastEl.className = 'toast toast-info';
                toastEl.innerHTML = '<div class="toast-body"><div class="toast-title">Stacking Check</div><div class="toast-msg">Toast must appear above modals</div></div>';
                toastContainer.appendChild(toastEl);

                const zOf = (sel, createClass) => {
                    let el = document.querySelector(sel);
                    let created = false;
                    if (!el && createClass) {
                        el = document.createElement('div');
                        el.className = createClass;
                        document.body.appendChild(el);
                        created = true;
                    }
                    const val = el ? parseInt(getComputedStyle(el).zIndex, 10) : null;
                    if (created && el) el.remove();
                    return val;
                };

                const toastRect = toastEl.getBoundingClientRect();
                const cx = toastRect.left + toastRect.width / 2;
                const cy = toastRect.top + toastRect.height / 2;
                const hitStack = document.elementsFromPoint(cx, cy);
                const topHitIsToast = hitStack.length > 0 && (
                    hitStack[0] === toastEl || toastEl.contains(hitStack[0])
                );

                return {
                    hiddenDisplay,
                    drawer: zOf('.hugur-aux-drawer', 'hugur-aux-drawer'),
                    floatingUpdate: zOf('.floating-update-widget', 'floating-update-widget'),
                    floatingDownload: zOf('.floating-download-widget', 'floating-download-widget'),
                    popover: zOf('.custom-model-menu', 'custom-model-menu'),
                    submenu: zOf('.cmd-submenu', 'cmd-submenu'),
                    modal: parseInt(getComputedStyle(stdModal).zIndex, 10),
                    dialog: parseInt(getComputedStyle(dialog).zIndex, 10),
                    toast: parseInt(getComputedStyle(toastContainer).zIndex, 10),
                    titlebar: zOf('.desktop-titlebar'),
                    contextMenu: zOf('.desktop-context-menu', 'desktop-context-menu'),
                    toastWidth: toastRect.width,
                    toastHeight: toastRect.height,
                    topHitIsToast,
                };
                }"""
            )
            self.assertEqual(stacking["hiddenDisplay"], "none")
            self.assertEqual(stacking["drawer"], 9000)
            self.assertEqual(stacking["floatingUpdate"], 9100)
            self.assertEqual(stacking["floatingDownload"], 9110)
            self.assertEqual(stacking["popover"], 9200)
            self.assertEqual(stacking["submenu"], 9210)
            self.assertEqual(stacking["modal"], 10000)
            self.assertEqual(stacking["dialog"], 10050)
            self.assertEqual(stacking["toast"], 10100)
            self.assertEqual(stacking["titlebar"], 10200)
            self.assertEqual(stacking["contextMenu"], 10300)
            self.assertGreater(stacking["toastWidth"], 100)
            self.assertGreater(stacking["toastHeight"], 20)
            self.assertTrue(
                stacking["topHitIsToast"],
                "Toast notification must not be occluded by open modal backdrops",
            )
            self._maybe_screenshot(page, "regression_modal_toast_stacking.png")
        finally:
            context.close()

    def test_splash_screen_dark_and_light_monochrome_prepaint(self):
        context = self._browser.new_context(viewport={"width": 440, "height": 290})
        try:
            page = context.new_page()
            failed_assets: list[str] = []

            def on_response(resp):
                if resp.url.startswith(self._base_url()) and resp.status >= 400:
                    failed_assets.append(f"{resp.status} {resp.url}")

            page.on("response", on_response)
            page.goto(f"{self._base_url()}/splash.html", wait_until="domcontentloaded")
            page.wait_for_selector(".splash-shell", state="visible", timeout=10000)
            self.assertEqual(failed_assets, [])

            dark_splash = page.evaluate(
                """() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                bg: getComputedStyle(document.body).backgroundColor,
                titleColor: getComputedStyle(document.querySelector('.splash-title')).color,
                pulseAriaHidden: document.querySelector('.pulse-dot')?.getAttribute('aria-hidden'),
                overflow: document.documentElement.scrollWidth > window.innerWidth,
                })"""
            )
            self.assertEqual(dark_splash["theme"], "dark")
            self.assertEqual(dark_splash["bg"], "rgb(0, 0, 0)")
            self.assertEqual(dark_splash["titleColor"], "rgb(255, 255, 255)")
            self.assertEqual(dark_splash["pulseAriaHidden"], "true")
            self.assertFalse(dark_splash["overflow"])
            self._maybe_screenshot(page, "regression_splash_dark.png")

            page.evaluate("() => localStorage.setItem('pai_color_mode', 'light')")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector(".splash-shell", state="visible", timeout=10000)

            light_splash = page.evaluate(
                """() => ({
                theme: document.documentElement.getAttribute('data-theme'),
                bg: getComputedStyle(document.body).backgroundColor,
                titleColor: getComputedStyle(document.querySelector('.splash-title')).color,
                overflow: document.documentElement.scrollWidth > window.innerWidth,
                })"""
            )
            self.assertEqual(light_splash["theme"], "light")
            self.assertEqual(light_splash["bg"], "rgb(255, 255, 255)")
            self.assertEqual(light_splash["titleColor"], "rgb(0, 0, 0)")
            self.assertFalse(light_splash["overflow"])
            self._maybe_screenshot(page, "regression_splash_light.png")
        finally:
            context.close()

    def test_dynamically_loaded_openui_styles_and_theme_sync(self):
        context = self._browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            page = context.new_page()
            openui_responses: dict[str, int] = {}

            def on_response(resp):
                if "openui-" in resp.url:
                    path = resp.url.split(self._base_url(), 1)[-1].split("?", 1)[0]
                    openui_responses[path] = resp.status

            page.on("response", on_response)
            page.goto(self._app_url(), wait_until="domcontentloaded")
            page.wait_for_selector("#chat-form", state="attached", timeout=15000)

            # Confirm OpenUI vendor CSS is NOT eagerly loaded at startup
            eager_present = page.evaluate(
                """() => !!document.head.querySelector('link[href*="openui-styles.css"]')"""
            )
            self.assertFalse(
                eager_present,
                "openui-styles.css must be lazy-loaded on demand, not eagerly at startup",
            )

            # Trigger dynamic OpenUI load + mount a real openui-lang Card
            result = page.evaluate(
                """async () => {
                const overlay = document.getElementById('startup-resource-overlay');
                if (overlay) { overlay.classList.add('hidden'); overlay.style.display = 'none'; }

                const loaded = await window.HugurOpenUIHost.ensureLoaded();
                const links = Array.from(document.head.querySelectorAll('link[rel="stylesheet"]'))
                    .map(el => (el.getAttribute('href') || '').split('?')[0]);
                const openuiIdx = links.indexOf('assets/openui/openui-styles.css');
                const styleIdx = links.indexOf('style.css');
                const themeIdx = links.indexOf('openui_theme.css');

                const slot = document.createElement('div');
                slot.id = 'qa-openui-slot';
                slot.style.padding = '16px';
                const chatMessages = document.getElementById('chat-messages') || document.body;
                chatMessages.appendChild(slot);

                window.HugurOpenUIHost.mountOrUpdate(slot, {
                    response: 'root = Card([CardHeader("Modular CSS QA", "OpenUI dynamic load check"), TextContent("Rendered via lazy-loaded OpenUI bundle.")])',
                    isStreaming: false,
                });

                // Wait a frame for React mount
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));

                const openuiRoot = slot.querySelector('.hugur-openui-root');
                const hasFallbackPre = !!slot.querySelector('.hugur-openui-source-pre');
                const renderedText = slot.textContent || '';
                const darkOpenuiBg = openuiRoot
                    ? getComputedStyle(openuiRoot).getPropertyValue('--openui-background').trim()
                    : '';

                // Toggle theme to light and verify MutationObserver + CSS token update
                document.documentElement.setAttribute('data-theme', 'light');
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                const lightOpenuiBg = openuiRoot
                    ? getComputedStyle(openuiRoot).getPropertyValue('--openui-background').trim()
                    : '';

                return {
                    loaded,
                    openuiIdx,
                    styleIdx,
                    themeIdx,
                    hasOpenuiRoot: !!openuiRoot,
                    hasFallbackPre,
                    renderedText,
                    darkOpenuiBg,
                    lightOpenuiBg,
                };
                }"""
            )
            self.assertTrue(result["loaded"])
            self.assertEqual(
                openui_responses.get("/assets/openui/openui-styles.css"), 200
            )
            self.assertEqual(
                openui_responses.get("/assets/openui/openui-bundle.min.js"), 200
            )
            self.assertGreaterEqual(result["openuiIdx"], 0)
            self.assertLess(
                result["openuiIdx"],
                result["styleIdx"],
                "Dynamically loaded openui-styles.css must be inserted before style.css",
            )
            self.assertLess(
                result["styleIdx"],
                result["themeIdx"],
                "openui_theme.css must remain after style.css so overrides win without !important",
            )
            self.assertTrue(result["hasOpenuiRoot"])
            self.assertFalse(result["hasFallbackPre"])
            self.assertIn(
                "Rendered via lazy-loaded OpenUI bundle.", result["renderedText"]
            )
            self.assertEqual(result["darkOpenuiBg"], "#000000")
            self.assertEqual(result["lightOpenuiBg"], "#ffffff")
            self._maybe_screenshot(page, "regression_openui_light.png")
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
