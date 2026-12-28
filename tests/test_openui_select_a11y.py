"""Playwright + axe-core regression tests for OpenUI Select accessible naming and border contrast.

Verifies in headless Chromium across both ``dark`` and ``light`` themes:
1. OpenUI ``FormControl`` + ``Select`` renders a ``<label id="...">`` linked via
   ``aria-labelledby`` (WCAG 2.2 SC 4.1.2 / ARIA16) to ``.openui-select-trigger``.
2. Multiple ``FormControl`` blocks in one OpenUI message produce unique label IDs
   with zero duplicate IDs.
3. Standalone ``Select`` (or ``FormControl`` with empty label) falls back to
   ``aria-label`` (ARIA14) from ``placeholder``, then ``name``, then ``"Select option"``.
4. Zero axe-core ``button-name`` violations on rendered OpenUI Select triggers,
   plus a negative control confirming an unnamed ``role="combobox"`` button is caught.
5. Enabled ``.openui-select-trigger`` computes ``--border-control`` resting borders
   (``rgb(107, 107, 107)`` dark / ``rgb(118, 118, 118)`` light, >= 3:1 WCAG 1.4.11),
   while streaming/disabled ``.openui-select-trigger:disabled`` preserves
   ``--border-subtle`` (``rgb(34, 34, 34)`` dark / ``rgb(229, 229, 229)`` light).
"""

from __future__ import annotations

import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


OPENUI_TEST_DSL = """root = Card([hdr, frm, stand1, stand2, emptyCtrl])
hdr = CardHeader("Deploy Configuration", "Choose environment options")
frm = Form("deploy_cfg", btns, [envCtrl, regionCtrl])
envCtrl = FormControl("Environment", Select("env", [SelectItem("staging", "Staging"), SelectItem("prod", "Production")], "Select environment...", { required: true }))
regionCtrl = FormControl("Deployment Region", Select("env", [SelectItem("us", "US East"), SelectItem("eu", "EU West")], "Select region..."))
stand1 = Select("tier_select", [SelectItem("std", "Standard"), SelectItem("pro", "Pro")], "Choose plan tier")
stand2 = Select("fallback_named_select", [SelectItem("a", "Alpha"), SelectItem("b", "Beta")])
emptyCtrl = FormControl("   ", Select("blank_label_select", [SelectItem("x", "X")], "Fallback placeholder"))
btns = Buttons([Button("Apply Config", @ToAssistant("Apply deployment config"), "primary")])
"""

OPENUI_STREAMING_DSL = """root = Card([ctrl])
ctrl = FormControl("Streaming Select", Select("stream_env", [SelectItem("s", "Staging")], "Loading..."))
"""

HARNESS_HTML = """<!doctype html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8" />
  <title>OpenUI Select A11y Harness</title>
  <link rel="stylesheet" href="/styles/tokens.css" />
  <link rel="stylesheet" href="/openui_theme.css" />
  <style>
    body {
      margin: 0;
      padding: 24px;
      background: var(--bg-base);
      color: var(--text-primary);
      font-family: var(--font-sans);
    }
    .harness-wrap {
      max-width: 720px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 20px;
    }
  </style>
</head>
<body>
  <main class="harness-wrap">
    <h1>OpenUI Select Accessibility &amp; Contrast Harness</h1>
    <div id="slot-ready" class="hugur-openui-slot"></div>
    <div id="slot-streaming" class="hugur-openui-slot"></div>
  </main>
  <script src="/markdown_core.js"></script>
  <script src="/openui_host.js"></script>
</body>
</html>
"""


class _HarnessHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/harness.html"):
            body = HARNESS_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()


def _srgb_channel(c: int) -> float:
    v = c / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = (_srgb_channel(ch) for ch in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


class TestOpenUISelectA11y(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise AssertionError(
                    "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
                )
            raise unittest.SkipTest("Playwright not installed")
        if not AXE_JS.is_file():
            raise AssertionError(f"axe-core bundle missing at {AXE_JS}")

        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _HarnessHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

        cls._pw = sync_playwright().start()
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_bin = Path("/usr/bin/google-chrome")
        if chrome_bin.is_file():
            launch_kwargs["executable_path"] = str(chrome_bin)
        cls._browser = cls._pw.chromium.launch(**launch_kwargs)
        cls._axe_src = AXE_JS.read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_browser"):
            cls._browser.close()
        if hasattr(cls, "_pw"):
            cls._pw.stop()
        if hasattr(cls, "_server"):
            cls._server.shutdown()
            cls._server.server_close()

    def _mount_and_inspect(self, theme: str, screenshot_path: str | None = None):
        page = self._browser.new_page(viewport={"width": 960, "height": 900})
        try:
            page.goto(f"http://127.0.0.1:{self._port}/harness.html", wait_until="load")
            page.evaluate(
                "(theme) => document.documentElement.setAttribute('data-theme', theme)",
                theme,
            )
            page.evaluate(
                """([readyDsl, streamDsl]) => {
                    const readySlot = document.getElementById('slot-ready');
                    const streamSlot = document.getElementById('slot-streaming');
                    window.HugurOpenUIHost.mountOrUpdate(readySlot, {
                        response: readyDsl,
                        isStreaming: false,
                    });
                    window.HugurOpenUIHost.mountOrUpdate(streamSlot, {
                        response: streamDsl,
                        isStreaming: true,
                    });
                }""",
                [OPENUI_TEST_DSL, OPENUI_STREAMING_DSL],
            )
            page.wait_for_selector("#slot-ready .openui-select-trigger", timeout=15000)
            page.wait_for_selector(
                "#slot-streaming .openui-select-trigger:disabled", timeout=15000
            )

            page.add_script_tag(content=self._axe_src)

            if screenshot_path:
                page.screenshot(path=screenshot_path, full_page=True)

            report = page.evaluate(
                """async () => {
                    const readyTriggers = Array.from(
                        document.querySelectorAll('#slot-ready .openui-select-trigger')
                    );
                    const streamTrigger = document.querySelector(
                        '#slot-streaming .openui-select-trigger'
                    );
                    const labelEls = Array.from(
                        document.querySelectorAll('#slot-ready label.openui-label')
                    );
                    const triggerInfo = readyTriggers.map((btn) => {
                        const labelledBy = btn.getAttribute('aria-labelledby');
                        const labelEl = labelledBy ? document.getElementById(labelledBy) : null;
                        const ariaLabel = btn.getAttribute('aria-label');
                        const cs = getComputedStyle(btn);
                        return {
                            role: btn.getAttribute('role'),
                            disabled: btn.disabled,
                            ariaLabelledBy: labelledBy,
                            resolvedLabelText: labelEl ? labelEl.textContent.trim() : null,
                            ariaLabel,
                            borderTopColor: cs.borderTopColor,
                            backgroundColor: cs.backgroundColor,
                            text: btn.textContent.trim(),
                        };
                    });
                    const streamCs = getComputedStyle(streamTrigger);
                    const axeResult = await window.axe.run(
                        document.querySelector('main'),
                        { runOnly: { type: 'rule', values: ['button-name', 'duplicate-id-aria'] } }
                    );

                    // Negative control: inject an unnamed combobox button and confirm axe catches button-name
                    const badBtn = document.createElement('button');
                    badBtn.type = 'button';
                    badBtn.setAttribute('role', 'combobox');
                    badBtn.id = 'neg-unnamed-combobox';
                    document.body.appendChild(badBtn);
                    const negAxe = await window.axe.run(
                        badBtn,
                        { runOnly: { type: 'rule', values: ['button-name'] } }
                    );
                    badBtn.remove();

                    return {
                        labelIds: labelEls.map((el) => el.id),
                        triggers: triggerInfo,
                        streamingDisabled: {
                            disabled: streamTrigger.disabled,
                            borderTopColor: streamCs.borderTopColor,
                            ariaLabelledBy: streamTrigger.getAttribute('aria-labelledby'),
                        },
                        axeViolations: axeResult.violations,
                        negViolations: negAxe.violations,
                    };
                }"""
            )
            return report
        finally:
            page.close()

    def test_select_accessible_names_axe_and_contrast_both_themes(self) -> None:
        expected = {
            "dark": {
                "enabled_border": "rgb(107, 107, 107)",
                "enabled_rgb": (107, 107, 107),
                "bg_rgb": (20, 20, 20),  # #141414 worst-case dark surface
                "disabled_border": "rgb(34, 34, 34)",
            },
            "light": {
                "enabled_border": "rgb(118, 118, 118)",
                "enabled_rgb": (118, 118, 118),
                "bg_rgb": (255, 255, 255),  # #ffffff light surface
                "disabled_border": "rgb(229, 229, 229)",
            },
        }
        screenshot_dir = os.environ.get("OPENUI_SELECT_SCREENSHOT_DIR", "").strip()

        for theme, spec in expected.items():
            with self.subTest(theme=theme):
                shot = (
                    str(Path(screenshot_dir) / f"openui_select_{theme}.png")
                    if screenshot_dir
                    else None
                )
                report = self._mount_and_inspect(theme, screenshot_path=shot)

                # Zero axe button-name / duplicate-id-aria violations
                self.assertEqual(
                    report["axeViolations"],
                    [],
                    f"{theme} theme reported axe violations: {report['axeViolations']}",
                )

                # Negative control: unnamed combobox button must fail button-name
                neg_ids = [v["id"] for v in report["negViolations"]]
                self.assertIn(
                    "button-name",
                    neg_ids,
                    "Negative control unnamed combobox button must trigger axe button-name",
                )

                # Unique label IDs across multiple FormControl blocks
                label_ids = report["labelIds"]
                self.assertEqual(len(label_ids), 3)
                self.assertTrue(all(bool(lid) for lid in label_ids))
                self.assertEqual(len(set(label_ids)), len(label_ids))

                triggers = report["triggers"]
                self.assertEqual(len(triggers), 5)

                # 1 & 2: FormControl("Environment") and FormControl("Deployment Region") use aria-labelledby
                self.assertEqual(triggers[0]["role"], "combobox")
                self.assertTrue(triggers[0]["ariaLabelledBy"])
                self.assertIn("Environment", triggers[0]["resolvedLabelText"])
                self.assertIsNone(triggers[0]["ariaLabel"])

                self.assertEqual(triggers[1]["role"], "combobox")
                self.assertTrue(triggers[1]["ariaLabelledBy"])
                self.assertEqual(triggers[1]["resolvedLabelText"], "Deployment Region")
                self.assertNotEqual(
                    triggers[0]["ariaLabelledBy"], triggers[1]["ariaLabelledBy"]
                )

                # 3: Standalone Select with placeholder falls back to aria-label=placeholder
                self.assertIsNone(triggers[2]["ariaLabelledBy"])
                self.assertEqual(triggers[2]["ariaLabel"], "Choose plan tier")

                # 4: Standalone Select without placeholder falls back to aria-label=name
                self.assertIsNone(triggers[3]["ariaLabelledBy"])
                self.assertEqual(triggers[3]["ariaLabel"], "fallback_named_select")

                # 5: FormControl with whitespace-only label falls back to aria-label=placeholder
                self.assertIsNone(triggers[4]["ariaLabelledBy"])
                self.assertEqual(triggers[4]["ariaLabel"], "Fallback placeholder")

                # Contrast: enabled triggers compute --border-control (>= 3:1)
                ratio = _contrast_ratio(spec["enabled_rgb"], spec["bg_rgb"])
                self.assertGreaterEqual(ratio, 3.0)
                for idx, trig in enumerate(triggers):
                    self.assertFalse(trig["disabled"])
                    self.assertEqual(
                        trig["borderTopColor"],
                        spec["enabled_border"],
                        f"{theme} trigger[{idx}] border mismatch",
                    )

                # Disabled streaming trigger preserves --border-subtle
                self.assertTrue(report["streamingDisabled"]["disabled"])
                self.assertEqual(
                    report["streamingDisabled"]["borderTopColor"],
                    spec["disabled_border"],
                )
                self.assertTrue(report["streamingDisabled"]["ariaLabelledBy"])


if __name__ == "__main__":
    unittest.main()
