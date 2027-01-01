"""Playwright + axe-core WCAG 2.2 accessibility tests for the preset JSON import drawer.

Verifies:
1. SC 2.5.3 Label in Name: ``#btn-preset-import-json`` accessible name begins with
   the visible label ``Import JSON`` (``Import JSON for assistant presets``) and
   passes axe-core ``label-content-name-mismatch``.
2. SC 1.4.3 Contrast (Minimum): ``#preset-editor-form`` becomes ``inert`` and
   ``aria-hidden="true"`` with ``pointer-events: none`` (without ``opacity: 0.55``)
   while ``#preset-import-preview-panel`` is open, preserving >= 4.5:1 contrast
   on ``.preset-field-label`` in both dark and light themes.
3. SC 2.1.1 / SC 4.1.2: ``#preset-conflict-mode-group`` uses roving ``tabindex``
   and ArrowRight/ArrowLeft/Home/End keyboard selection via
   ``HugurKeyboardMenu.createRovingRadiogroupController``.
4. SC 4.1.3 Status Messages: ``#preset-import-summary`` exposes ``role="status"``,
   ``aria-live="polite"``, and ``aria-atomic="true"`` synchronized through
   ``HugurA11y.setStatusBanner``.
5. SC 2.4.3 Focus Order: Opening the preview moves focus into
   ``#preset-import-preview-panel`` (falling back to the active conflict radio when
   ``#btn-preset-import-confirm`` is disabled), and closing via ``Escape``, Cancel,
   or Confirm restores focus to ``#btn-preset-import-json`` without leaking focus
   on drawer open/close.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"


from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)

THEMES: tuple[str, ...] = ("dark", "light")


class _PresetImportMockHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for preset import tests."""

    existing_presets: list[dict[str, Any]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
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
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/system/preflight":
                return self._send_json(
                    {
                        "success": True,
                        "ready": True,
                        "all_ready": True,
                        "ollama_running": True,
                        "checks": [],
                    }
                )
            if path == "/api/models":
                return self._send_json(
                    {"success": True, "models": [], "installed": [], "active": ""}
                )
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/rag/collections":
                return self._send_json({"success": True, "collections": []})
            if path == "/api/mcp/servers":
                return self._send_json({"success": True, "servers": []})
            if path == "/api/presets":
                return self._send_json(
                    {"success": True, "presets": list(self.existing_presets)}
                )
            if path == "/api/chat/sessions":
                return self._send_json({"success": True, "sessions": []})
            return self._send_json({"success": True, "data": {}})
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        if path == "/api/presets/import":
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                body = {}
            items = body.get("presets") or []
            return self._send_json(
                {
                    "success": True,
                    "created": len(items),
                    "overwritten": 0,
                    "renamed": 0,
                    "skipped": 0,
                    "imported": len(items),
                }
            )
        return self._send_json({"success": True})


class TestPresetImportDrawerA11yStatic(unittest.TestCase):
    """Static markup and CSS invariants for the preset JSON import drawer."""

    def test_import_json_button_aria_label_starts_with_visible_text(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        match = re.search(
            r'<button\b[^>]*\bid="btn-preset-import-json"[^>]*>',
            html,
        )
        self.assertIsNotNone(match, "Missing #btn-preset-import-json button")
        assert match is not None
        self.assertIn('aria-label="Import JSON for assistant presets"', match.group(0))

    def test_import_summary_has_polite_status_live_region(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        match = re.search(
            r'<span\b[^>]*\bid="preset-import-summary"[^>]*>',
            html,
        )
        self.assertIsNotNone(match, "Missing #preset-import-summary element")
        assert match is not None
        tag = match.group(0)
        self.assertIn('role="status"', tag)
        self.assertIn('aria-live="polite"', tag)
        self.assertIn('aria-atomic="true"', tag)

    def test_conflict_radiogroup_initial_roving_tabindex(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        group_match = re.search(
            r'<div\b[^>]*\bid="preset-conflict-mode-group"[^>]*>(.*?)</div>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(group_match, "Missing #preset-conflict-mode-group")
        assert group_match is not None
        group_html = group_match.group(1)
        self.assertRegex(
            group_html,
            r'role="radio"[^>]*aria-checked="true"[^>]*tabindex="0"[^>]*data-conflict-mode="skip"',
        )
        self.assertRegex(
            group_html,
            r'role="radio"[^>]*aria-checked="false"[^>]*tabindex="-1"[^>]*data-conflict-mode="overwrite"',
        )
        self.assertRegex(
            group_html,
            r'role="radio"[^>]*aria-checked="false"[^>]*tabindex="-1"[^>]*data-conflict-mode="rename"',
        )

    def test_preview_open_css_avoids_opacity_dimming_and_disables_pointer_events(
        self,
    ) -> None:
        from tests._ui_modules import read_all_views_css_source

        css = read_all_views_css_source()
        match = re.search(
            r"\.preset-drawer-body\.is-import-preview-open\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match, "Missing .preset-drawer-body.is-import-preview-open rule"
        )
        assert match is not None
        body = match.group(1)
        self.assertNotIn("opacity", body)
        self.assertIn("pointer-events: none", body)


class TestPresetImportDrawerA11yBrowser(unittest.TestCase):
    """Live Playwright Chromium + axe-core verification of preset import drawer a11y."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    pw: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        _PresetImportMockHandler.existing_presets = [
            {
                "id": "preset-existing-1",
                "name": "Existing Architect",
                "description": "Existing preset for conflict testing",
                "base_model": "auto",
                "system_prompt": "You are an architect.",
                "temperature": 0.3,
                "top_p": 0.9,
            }
        ]
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _PresetImportMockHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()
        cls.pw, cls.browser = start_playwright_chromium()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls.pw, cls.browser)
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=5)

    def _open_page(self, theme: str) -> tuple[Any, Any]:
        context = self.browser.new_context(
            viewport={"width": 1280, "height": 860},
            bypass_csp=True,
        )
        page = context.new_page()
        page.add_init_script(
            f"""
            try {{
              localStorage.setItem("hugur_theme", {json.dumps(theme)});
              localStorage.setItem("hugur_onboarding_done", "1");
            }} catch (_) {{}}
            """
        )
        page.goto(f"{self.base_url}/index.html", wait_until="load")
        page.wait_for_function(
            "() => typeof openPresetEditorDrawer === 'function' && "
            "document.getElementById('preset-editor-drawer') !== null",
            timeout=10000,
        )
        page.evaluate(
            f"""() => {{
              document.documentElement.setAttribute("data-theme", {json.dumps(theme)});
              if (document.body) document.body.setAttribute("data-theme", {json.dumps(theme)});
              document.querySelectorAll('.modal-backdrop').forEach((m) => m.classList.add('hidden'));
              const shell = document.querySelector('.app-shell');
              if (shell) {{
                shell.removeAttribute('inert');
                shell.removeAttribute('aria-hidden');
              }}
              document.getAnimations().forEach((a) => a.finish());
            }}"""
        )
        if AXE_JS.is_file():
            page.add_script_tag(path=str(AXE_JS))
        return context, page

    def test_preset_import_drawer_accessibility_in_dark_and_light_themes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mixed_file = Path(tmpdir) / "mixed_presets.json"
            mixed_file.write_text(
                json.dumps(
                    [
                        {
                            "name": "Security Auditor",
                            "description": "Audit code for vulnerabilities",
                            "base_model": "auto",
                            "system_prompt": "Audit security carefully.",
                        },
                        {
                            "name": "Python Refactor",
                            "description": "Clean up Python modules",
                            "base_model": "auto",
                            "system_prompt": "Refactor Python cleanly.",
                        },
                        {
                            "name": "Existing Architect",
                            "description": "Conflicting preset",
                            "base_model": "auto",
                            "system_prompt": "Updated architect.",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            conflict_only_file = Path(tmpdir) / "conflict_only.json"
            conflict_only_file.write_text(
                json.dumps(
                    [
                        {
                            "name": "Existing Architect",
                            "description": "Conflicting preset only",
                            "base_model": "auto",
                            "system_prompt": "Conflicting prompt.",
                        }
                    ]
                ),
                encoding="utf-8",
            )

            for theme in THEMES:
                with self.subTest(theme=theme):
                    context, page = self._open_page(theme)
                    try:
                        # Open the preset editor drawer and ensure presets are hydrated
                        page.evaluate(
                            "async () => { await fetchAssistantPresets(); openPresetEditorDrawer(null); }"
                        )
                        page.wait_for_function(
                            "() => !document.getElementById('preset-editor-drawer').classList.contains('collapsed')",
                            timeout=5000,
                        )
                        page.wait_for_function(
                            "() => document.activeElement?.id === 'preset-field-name'",
                            timeout=5000,
                        )

                        # Drawer open must NOT steal focus to #btn-preset-import-json
                        active_on_open = page.evaluate(
                            "() => document.activeElement?.id || document.activeElement?.tagName"
                        )
                        self.assertEqual(
                            active_on_open,
                            "preset-field-name",
                            "Opening drawer should focus preset name field, not import button",
                        )

                        # Verify #btn-preset-import-json accessible name begins with visible text
                        btn_info = page.evaluate(
                            """() => {
                              const btn = document.getElementById("btn-preset-import-json");
                              return {
                                ariaLabel: btn?.getAttribute("aria-label") || "",
                                visibleText: (btn?.textContent || "").trim(),
                              };
                            }"""
                        )
                        self.assertEqual(btn_info["visibleText"], "Import JSON")
                        self.assertTrue(
                            btn_info["ariaLabel"]
                            .lower()
                            .startswith(btn_info["visibleText"].lower()),
                            f"Accessible name {btn_info['ariaLabel']!r} must start with {btn_info['visibleText']!r}",
                        )

                        # Trigger file upload to open preview panel
                        page.set_input_files(
                            "#preset-import-file-input", str(mixed_file)
                        )
                        page.wait_for_selector(
                            "#preset-import-preview-panel:not(.hidden)", timeout=5000
                        )
                        page.evaluate(
                            "() => document.getAnimations().forEach((a) => a.finish())"
                        )

                        # Verify #preset-import-summary status live region
                        summary_info = page.evaluate(
                            """() => {
                              const el = document.getElementById("preset-import-summary");
                              return {
                                role: el?.getAttribute("role"),
                                ariaLive: el?.getAttribute("aria-live"),
                                ariaAtomic: el?.getAttribute("aria-atomic"),
                                text: (el?.textContent || "").trim(),
                              };
                            }"""
                        )
                        self.assertEqual(summary_info["role"], "status")
                        self.assertEqual(summary_info["ariaLive"], "polite")
                        self.assertEqual(summary_info["ariaAtomic"], "true")
                        self.assertEqual(summary_info["text"], "2 new · 1 existing")

                        # Verify #preset-editor-form is inert, aria-hidden, and full opacity
                        form_state = page.evaluate(
                            """() => {
                              const form = document.getElementById("preset-editor-form");
                              const style = form ? getComputedStyle(form) : null;
                              return {
                                inert: Boolean(form?.hasAttribute("inert")),
                                ariaHidden: form?.getAttribute("aria-hidden"),
                                hasClass: Boolean(form?.classList.contains("is-import-preview-open")),
                                opacity: style?.opacity,
                                pointerEvents: style?.pointerEvents,
                              };
                            }"""
                        )
                        self.assertTrue(form_state["inert"])
                        self.assertEqual(form_state["ariaHidden"], "true")
                        self.assertTrue(form_state["hasClass"])
                        self.assertEqual(form_state["opacity"], "1")
                        self.assertEqual(form_state["pointerEvents"], "none")

                        # Run axe-core color-contrast + label-content-name-mismatch on drawer
                        if AXE_JS.is_file():
                            axe_violations = page.evaluate(
                                """async () => {
                                  const res = await window.axe.run("#preset-editor-drawer", {
                                    runOnly: {
                                      type: "rule",
                                      values: ["label-content-name-mismatch", "color-contrast"],
                                    },
                                  });
                                  return res.violations.map((v) => ({
                                    id: v.id,
                                    nodes: v.nodes.map((n) => ({
                                      target: n.target,
                                      summary: n.failureSummary,
                                    })),
                                  }));
                                }"""
                            )
                            self.assertEqual(
                                axe_violations,
                                [],
                                f"Unexpected axe violations in {theme} theme: {axe_violations}",
                            )

                        # Verify initial focus landed inside preview panel on enabled confirm button
                        focused_on_preview = page.evaluate(
                            """() => ({
                              id: document.activeElement?.id || "",
                              insidePanel: Boolean(
                                document.getElementById("preset-import-preview-panel")
                                  ?.contains(document.activeElement)
                              ),
                            })"""
                        )
                        self.assertTrue(focused_on_preview["insidePanel"])
                        self.assertEqual(
                            focused_on_preview["id"], "btn-preset-import-confirm"
                        )

                        # Verify roving tabindex and Arrow-key navigation on conflict radiogroup
                        page.locator(
                            '#preset-conflict-mode-group [data-conflict-mode="skip"]'
                        ).focus()
                        page.keyboard.press("ArrowRight")
                        radio_after_right = page.evaluate(
                            """() => ({
                              activeMode: document.activeElement?.getAttribute("data-conflict-mode"),
                              confirmText: (document.getElementById("btn-preset-import-confirm")?.textContent || "").trim(),
                              radios: Array.from(
                                document.querySelectorAll("#preset-conflict-mode-group .preset-conflict-option")
                              ).map((el) => ({
                                mode: el.getAttribute("data-conflict-mode"),
                                checked: el.getAttribute("aria-checked"),
                                tabindex: el.getAttribute("tabindex"),
                              })),
                            })"""
                        )
                        self.assertEqual(radio_after_right["activeMode"], "overwrite")
                        self.assertEqual(
                            radio_after_right["confirmText"], "Import 3 Presets"
                        )
                        self.assertEqual(
                            radio_after_right["radios"],
                            [
                                {"mode": "skip", "checked": "false", "tabindex": "-1"},
                                {
                                    "mode": "overwrite",
                                    "checked": "true",
                                    "tabindex": "0",
                                },
                                {
                                    "mode": "rename",
                                    "checked": "false",
                                    "tabindex": "-1",
                                },
                            ],
                        )

                        page.keyboard.press("End")
                        self.assertEqual(
                            page.evaluate(
                                "() => document.activeElement?.getAttribute('data-conflict-mode')"
                            ),
                            "rename",
                        )
                        page.keyboard.press("Home")
                        self.assertEqual(
                            page.evaluate(
                                "() => document.activeElement?.getAttribute('data-conflict-mode')"
                            ),
                            "skip",
                        )
                        self.assertEqual(
                            page.evaluate(
                                "() => (document.getElementById('btn-preset-import-confirm')?.textContent || '').trim()"
                            ),
                            "Import 2 Presets",
                        )

                        # Press Escape -> preview closes, form un-inerts, focus returns to #btn-preset-import-json
                        page.keyboard.press("Escape")
                        after_esc = page.evaluate(
                            """() => ({
                              previewHidden: document.getElementById("preset-import-preview-panel")?.classList.contains("hidden"),
                              drawerOpen: !document.getElementById("preset-editor-drawer")?.classList.contains("collapsed"),
                              formInert: document.getElementById("preset-editor-form")?.hasAttribute("inert"),
                              formAriaHidden: document.getElementById("preset-editor-form")?.getAttribute("aria-hidden"),
                              activeId: document.activeElement?.id || document.activeElement?.tagName,
                            })"""
                        )
                        self.assertTrue(after_esc["previewHidden"])
                        self.assertTrue(after_esc["drawerOpen"])
                        self.assertFalse(after_esc["formInert"])
                        self.assertIsNone(after_esc["formAriaHidden"])
                        self.assertEqual(
                            after_esc["activeId"], "btn-preset-import-json"
                        )

                        # Edge case: 0 actionable presets disables confirm -> focus lands on active radio
                        page.set_input_files(
                            "#preset-import-file-input", str(conflict_only_file)
                        )
                        page.wait_for_selector(
                            "#preset-import-preview-panel:not(.hidden)", timeout=5000
                        )
                        zero_actionable = page.evaluate(
                            """() => ({
                              confirmDisabled: Boolean(document.getElementById("btn-preset-import-confirm")?.disabled),
                              activeMode: document.activeElement?.getAttribute("data-conflict-mode"),
                              insidePanel: Boolean(
                                document.getElementById("preset-import-preview-panel")
                                  ?.contains(document.activeElement)
                              ),
                            })"""
                        )
                        self.assertTrue(zero_actionable["confirmDisabled"])
                        self.assertTrue(zero_actionable["insidePanel"])
                        self.assertEqual(zero_actionable["activeMode"], "skip")

                        # Cancel button restores focus to #btn-preset-import-json
                        page.click("#btn-preset-import-cancel")
                        self.assertEqual(
                            page.evaluate(
                                "() => document.activeElement?.id || document.activeElement?.tagName"
                            ),
                            "btn-preset-import-json",
                        )

                        # Confirm import restores focus to #btn-preset-import-json
                        page.set_input_files(
                            "#preset-import-file-input", str(mixed_file)
                        )
                        page.wait_for_selector(
                            "#preset-import-preview-panel:not(.hidden)", timeout=5000
                        )
                        page.click("#btn-preset-import-confirm")
                        page.wait_for_function(
                            "() => document.getElementById('preset-import-preview-panel')?.classList.contains('hidden')",
                            timeout=5000,
                        )
                        self.assertEqual(
                            page.evaluate(
                                "() => document.activeElement?.id || document.activeElement?.tagName"
                            ),
                            "btn-preset-import-json",
                        )
                    finally:
                        context.close()


if __name__ == "__main__":
    unittest.main()
