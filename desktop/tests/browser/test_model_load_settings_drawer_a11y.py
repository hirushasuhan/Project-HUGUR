"""Real Chromium accessibility regression tests for #model-load-settings-drawer."""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


class _LoadSettingsMockHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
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
            if path == "/api/models/load_config":
                self._send_json(
                    {
                        "success": True,
                        "model": "qwen2.5-7b.gguf",
                        "has_custom_override": False,
                        "effective": {
                            "native_ctx": 32768,
                            "total_layers": 32,
                            "ctx_size": 8192,
                            "n_gpu_layers": 32,
                            "kv_cache_k": "q8_0",
                            "kv_cache_v": "q8_0",
                            "flash_attention": True,
                            "offload_kv_cache_to_gpu": False,
                            "idle_ttl_minutes": 15,
                            "auto_evict": True,
                        },
                        "fit": {
                            "mode": "GPU_FULL",
                            "vram_required_mb": 4200,
                            "vram_available_mb": 8192,
                            "kv_cache_mb": 512,
                            "ram_required_mb": 0,
                            "ram_available_mb": 16384,
                            "utilization_pct": 51.3,
                        },
                    }
                )
                return
            self._send_json({"success": True, "models": [], "items": [], "data": []})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestModelLoadSettingsDrawerA11yBrowser(unittest.TestCase):
    """Real Chromium regression tests for #model-load-settings-drawer modal a11y & switch contrast."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise AssertionError(
                    "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
                )
            raise unittest.SkipTest("Playwright not installed")
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _LoadSettingsMockHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "_browser", None):
            cls._browser.close()
        if getattr(cls, "_pw", None):
            cls._pw.stop()
        if getattr(cls, "_server", None):
            cls._server.shutdown()
            cls._server.server_close()

    def _open_page(self):
        context = self._browser.new_context(viewport={"width": 1280, "height": 860})
        page = context.new_page()
        page.route(
            "**/api/runtime/stream*",
            lambda route: route.fulfill(
                status=200,
                content_type="text/event-stream",
                body=": ok\n\n",
            ),
        )
        page.goto(
            f"http://127.0.0.1:{self._port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_function(
            "() => typeof window.DisclosureOverlayController === 'object' "
            "&& window.DisclosureOverlayController.has('model-load-settings-drawer') "
            "&& typeof window.openModelLoadSettingsDrawer === 'function'",
            timeout=10000,
        )
        return context, page

    def test_max_context_marks_dirty_and_save_remains_visible(self) -> None:
        context, page = self._open_page()
        saved: list[dict] = []

        def intercept_save(route):
            if route.request.method != "POST":
                route.continue_()
                return
            body = route.request.post_data_json
            saved.append(body)
            effective = {**body["config"], "native_ctx": 32768, "total_layers": 32}
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "success": True,
                        "effective": effective,
                        "has_custom_override": True,
                    }
                ),
            )

        try:
            page.route("**/api/models/load_config*", intercept_save)
            page.evaluate("() => window.openModelLoadSettingsDrawer('qwen2.5-7b.gguf')")
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').dataset.loadState === 'ready'"
            )
            page.locator("#load-settings-ctx-slider").evaluate(
                "el => { el.value = el.max; el.dispatchEvent(new Event('input', { bubbles: true })); }"
            )
            self.assertEqual(
                page.locator("#load-settings-ctx-input").input_value(), "32768"
            )
            self.assertEqual(
                page.locator("#model-load-settings-drawer").get_attribute("data-dirty"),
                "true",
            )
            save = page.locator("#btn-load-settings-save")
            self.assertTrue(save.is_visible())
            self.assertTrue(save.is_enabled())
            save.click()
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').dataset.dirty === 'false'"
            )
            self.assertEqual(saved[-1]["config"]["ctx_size"], 32768)
        finally:
            context.close()

    def test_modal_semantics_focus_trap_escape_shortcuts_and_focus_restoration(
        self,
    ) -> None:
        context, page = self._open_page()
        try:
            initial = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const title = document.getElementById("model-load-settings-title");
                  return {
                    registered: window.DisclosureOverlayController.has("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    role: drawer.getAttribute("role"),
                    ariaModal: drawer.getAttribute("aria-modal"),
                    ariaLabelledby: drawer.getAttribute("aria-labelledby"),
                    ariaLabel: drawer.getAttribute("aria-label"),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    inert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    titleText: title ? title.textContent.trim() : "",
                  };
                }"""
            )
            self.assertTrue(initial["registered"])
            self.assertFalse(initial["hasOpenOverlay"])
            self.assertEqual(initial["role"], "dialog")
            self.assertEqual(initial["ariaModal"], "true")
            self.assertEqual(initial["ariaLabelledby"], "model-load-settings-title")
            self.assertIsNone(initial["ariaLabel"])
            self.assertEqual(initial["ariaHidden"], "true")
            self.assertTrue(initial["inert"])
            self.assertEqual(initial["titleText"], "Load Settings")

            # Open drawer from a focused trigger button
            page.evaluate(
                """async () => {
                  const trig = document.getElementById("btn-vram-inspector-toggle");
                  trig.focus();
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').getAttribute('data-load-state') === 'ready'",
                timeout=5000,
            )

            open_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const header = document.querySelector("header");
                  const active = document.activeElement;
                  return {
                    isOpen: window.DisclosureOverlayController.isOpen("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    hasOpenOverlayForEscape: typeof window.hasOpenOverlayForEscape === "function"
                      ? window.hasOpenOverlayForEscape()
                      : null,
                    shortcutBlocked: typeof window.shouldBlockGlobalShortcutForModal === "function"
                      ? window.shouldBlockGlobalShortcutForModal({ ctrlKey: true, key: "k" })
                      : null,
                    drawerHidden: drawer.classList.contains("hidden"),
                    drawerInert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    activeInsideDrawer: drawer.contains(active),
                    activeId: active ? active.id : "",
                    backgroundInert: header ? Boolean(header.inert || header.hasAttribute("inert") || header.closest("[inert]")) : false,
                  };
                }"""
            )
            self.assertTrue(open_state["isOpen"])
            self.assertTrue(open_state["hasOpenOverlay"])
            self.assertTrue(open_state["hasOpenOverlayForEscape"])
            self.assertTrue(open_state["shortcutBlocked"])
            self.assertFalse(open_state["drawerHidden"])
            self.assertFalse(open_state["drawerInert"])
            self.assertEqual(open_state["ariaHidden"], "false")
            self.assertTrue(open_state["activeInsideDrawer"])
            self.assertEqual(open_state["activeId"], "btn-close-load-settings-drawer")
            self.assertTrue(open_state["backgroundInert"])

            # Tab forward 25 times and Shift+Tab backward 5 times: 0 stops may escape drawer
            escaped_stops = []
            for _ in range(25):
                page.keyboard.press("Tab")
                inside = page.evaluate(
                    "() => document.getElementById('model-load-settings-drawer').contains(document.activeElement)"
                )
                if not inside:
                    escaped_stops.append(
                        page.evaluate(
                            "() => document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : 'null'"
                        )
                    )
            for _ in range(5):
                page.keyboard.press("Shift+Tab")
                inside = page.evaluate(
                    "() => document.getElementById('model-load-settings-drawer').contains(document.activeElement)"
                )
                if not inside:
                    escaped_stops.append(
                        page.evaluate(
                            "() => document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : 'null'"
                        )
                    )
            self.assertEqual(
                escaped_stops,
                [],
                f"Tab focus escaped #model-load-settings-drawer: {escaped_stops}",
            )

            # Escape closes drawer and restores focus to trigger
            page.keyboard.press("Escape")
            closed_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const header = document.querySelector("header");
                  return {
                    isOpen: window.DisclosureOverlayController.isOpen("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    drawerHidden: drawer.classList.contains("hidden"),
                    drawerInert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                    backgroundInert: header ? Boolean(header.inert || header.hasAttribute("inert") || header.closest("[inert]")) : false,
                  };
                }"""
            )
            self.assertFalse(closed_state["isOpen"])
            self.assertFalse(closed_state["hasOpenOverlay"])
            self.assertTrue(closed_state["drawerHidden"])
            self.assertTrue(closed_state["drawerInert"])
            self.assertEqual(closed_state["ariaHidden"], "true")
            self.assertEqual(closed_state["activeId"], "btn-vram-inspector-toggle")
            self.assertFalse(closed_state["backgroundInert"])

            # Detached trigger fallback: focus must recover to a visible control, not BODY
            page.evaluate(
                """async () => {
                  const tempBtn = document.createElement("button");
                  tempBtn.id = "temp-load-settings-trigger";
                  tempBtn.type = "button";
                  tempBtn.textContent = "Temp";
                  document.body.appendChild(tempBtn);
                  tempBtn.focus();
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                  tempBtn.remove();
                }"""
            )
            page.wait_for_function(
                "() => !document.getElementById('model-load-settings-drawer').classList.contains('hidden')",
                timeout=5000,
            )
            page.keyboard.press("Escape")
            fallback_active = page.evaluate(
                """() => ({
                  tag: document.activeElement ? document.activeElement.tagName : "",
                  id: document.activeElement ? document.activeElement.id : "",
                })"""
            )
            self.assertNotEqual(fallback_active["tag"], "BODY")
            self.assertTrue(fallback_active["id"])
        finally:
            context.close()

    def test_switch_computed_contrast_exceeds_3_to_1_in_dark_and_light_themes(
        self,
    ) -> None:
        context, page = self._open_page()
        try:
            page.evaluate(
                """async () => {
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').getAttribute('data-load-state') === 'ready'",
                timeout=5000,
            )

            page.add_style_tag(content="* { transition: none !important; }")
            for theme in ("dark", "light"):
                page.evaluate(
                    "(t) => document.documentElement.setAttribute('data-theme', t)",
                    theme,
                )
                colors = page.evaluate(
                    """() => {
                      const parseRgb = (str) => {
                        const m = String(str).match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                        return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
                      };
                      const drawer = document.getElementById("model-load-settings-drawer");
                      const checkedSw = document.getElementById("load-settings-flash-attn");
                      const uncheckedSw = document.getElementById("load-settings-kv-offload");
                      const checkedKnob = checkedSw.querySelector(".model-load-switch-knob");
                      const uncheckedKnob = uncheckedSw.querySelector(".model-load-switch-knob");
                      return {
                        checkedAttr: checkedSw.getAttribute("aria-checked"),
                        uncheckedAttr: uncheckedSw.getAttribute("aria-checked"),
                        drawerBg: parseRgb(getComputedStyle(drawer).backgroundColor),
                        checkedBg: parseRgb(getComputedStyle(checkedSw).backgroundColor),
                        checkedKnobBg: parseRgb(getComputedStyle(checkedKnob).backgroundColor),
                        uncheckedBg: parseRgb(getComputedStyle(uncheckedSw).backgroundColor),
                        uncheckedBorder: parseRgb(getComputedStyle(uncheckedSw).borderTopColor),
                        uncheckedKnobBg: parseRgb(getComputedStyle(uncheckedKnob).backgroundColor),
                      };
                    }"""
                )
                self.assertEqual(colors["checkedAttr"], "true")
                self.assertEqual(colors["uncheckedAttr"], "false")
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedBorder"]), tuple(colors["drawerBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch border vs drawer bg < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedBorder"]), tuple(colors["uncheckedBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch border vs track < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedKnobBg"]), tuple(colors["uncheckedBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch knob vs track < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["checkedBg"]), tuple(colors["drawerBg"])
                    ),
                    3.0,
                    f"{theme} checked switch track vs drawer bg < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["checkedKnobBg"]), tuple(colors["checkedBg"])
                    ),
                    3.0,
                    f"{theme} checked switch knob vs track < 3:1: {colors}",
                )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
