"""Regression and live Chromium axe-core accessibility tests for MCP App raw JSON disclosures.

Verifies WCAG 2.2 SC 2.1.1 Keyboard (Level A) and W3C Techniques G202 / ARIA14
across all raw JSON disclosure paths in `desktop/ui/mcp_app_host.js`:
1. `_ensureHardwareInspectorView` (`ui://hugur/hardware-resource-inspector` active runtime slots)
2. `_buildRawJsonDisclosure`
3. `_renderBuiltinJsonPane` (`ui://hugur/mcp-status` and other built-in JSON panes)
4. `_createRawJsonSection` default / blank-label fallbacks

Runs both static source-contract checks and live headless Chromium + axe-core
verification in dark and light themes, including keyboard focus/scrolling and
a failing negative control when `tabindex` is removed from an overflowing `<pre>`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
MCP_HOST_JS = UI_DIR / "mcp_app_host.js"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
AXE_MIN_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _MockMcpUiHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static assets and minimal mock `/api/*` endpoints."""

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


def _launch_chromium(playwright: Any) -> Any:
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-gpu"],
    }
    chrome_path = Path("/usr/bin/google-chrome")
    if chrome_path.is_file():
        launch_kwargs["executable_path"] = str(chrome_path)
    return playwright.chromium.launch(**launch_kwargs)


def _skip_or_fail_browser(test_case: unittest.TestCase, reason: str) -> None:
    if REQUIRE_BROWSER_TESTS:
        test_case.fail(f"Browser test requirement failed: {reason}")
    test_case.skipTest(reason)


def _build_overflowing_hardware_payload() -> dict[str, Any]:
    slots = [
        {
            "id": idx,
            "is_processing": idx % 2 == 0,
            "n_ctx": 8192,
            "model": f"qwen2.5-coder-{idx}-instruct-q4_k_m.gguf",
            "kv_cache_mb": 512 + idx * 32,
            "tokens_evaluated": 1024 + idx * 128,
            "details": f"Slot {idx} active allocation telemetry record for keyboard scroll test",
        }
        for idx in range(18)
    ]
    return {
        "profile": "auto_balanced",
        "cpu": {
            "physical_cores": 8,
            "logical_cores": 16,
            "load_pct": 24,
            "isa": {"avx2": True},
        },
        "memory": {
            "total_phys_mb": 32768,
            "avail_phys_mb": 18432,
            "memory_load_pct": 44,
            "commit_pct": 48,
        },
        "gpu": {
            "gpus": [
                {
                    "name": "Test GPU 16GB",
                    "vram_total_mb": 16384,
                    "vram_used_mb": 4096,
                    "vram_free_mb": 12288,
                    "temp_c": 52,
                }
            ]
        },
        "budget": {"compute_tier": "BALANCED"},
        "advisories": [],
        "fit_matrix": [],
        "sidecar_slots": slots,
    }


def _build_overflowing_mcp_status_payload() -> dict[str, Any]:
    servers = [
        {
            "name": f"mcp-server-{idx:02d}",
            "transport": "stdio",
            "status": "connected",
            "tools_count": 4 + idx,
            "resources_count": 2,
            "endpoint": f"local://mcp-server-{idx:02d}",
            "policy": "confirmed-read-only",
        }
        for idx in range(20)
    ]
    return {
        "status": "healthy",
        "connected_servers": len(servers),
        "lockdown_enabled": False,
        "servers": servers,
    }


class TestMcpRawJsonAccessibilityContracts(unittest.TestCase):
    """Static contract tests verifying all MCP raw JSON disclosures reuse _createRawJsonSection."""

    def test_only_create_raw_json_section_builds_aux_raw_json_details(self) -> None:
        src = MCP_HOST_JS.read_text(encoding="utf-8")
        occurrences = re.findall(
            r'_el\(\s*"details"\s*,\s*"aux-raw-json-details"\s*\)', src
        )
        self.assertEqual(
            len(occurrences),
            1,
            "Only _createRawJsonSection should construct .aux-raw-json-details <details> elements",
        )
        self.assertIn("a11y-scroll-region", src)
        self.assertIn('pre.setAttribute("tabindex", "0")', src)
        self.assertIn('pre.setAttribute("role", "region")', src)
        self.assertIn('pre.setAttribute("aria-label", resolvedAriaLabel)', src)

    def test_views_css_defines_scroll_and_focus_visible_rules(self) -> None:
        css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((UI_DIR / "styles" / "views").glob("*.css"))
        )
        self.assertIn(".aux-raw-json-details > pre", css)
        self.assertIn(".a11y-scroll-region:focus-visible", css)


class TestMcpRawJsonBrowserAccessibility(unittest.TestCase):
    """Live headless Chromium + axe-core tests for MCP App raw JSON scroll regions."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockMcpUiHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _assert_axe_scrollable_region_clean(self, page: Any, selector: str) -> None:
        result = page.evaluate(
            """async (sel) => {
                const res = await window.axe.run(sel, {
                    runOnly: { type: "rule", values: ["scrollable-region-focusable"] }
                });
                return res.violations;
            }""",
            selector,
        )
        self.assertEqual(
            result,
            [],
            f"Expected zero scrollable-region-focusable violations in {selector}, got: {result}",
        )

    def test_mcp_raw_json_disclosures_pass_axe_and_keyboard_scroll_in_dark_and_light_themes(
        self,
    ) -> None:
        if not HAS_PLAYWRIGHT:
            _skip_or_fail_browser(
                self, "playwright is not installed in this environment"
            )
        if not AXE_MIN_JS.is_file():
            _skip_or_fail_browser(self, f"axe-core not installed at {AXE_MIN_JS}")

        axe_source = AXE_MIN_JS.read_text(encoding="utf-8")
        hw_payload = _build_overflowing_hardware_payload()
        mcp_payload = _build_overflowing_mcp_status_payload()

        with sync_playwright() as p:
            browser = _launch_chromium(p)
            try:
                context = browser.new_context(
                    viewport={"width": 1280, "height": 900},
                    bypass_csp=True,
                )
                page = context.new_page()
                page.goto(f"{self.base_url}/index.html", wait_until="load")
                page.wait_for_function("() => Boolean(window.HugurMcpAppHost)")
                page.add_script_tag(content=axe_source)

                for theme in ("dark", "light"):
                    page.evaluate(
                        "(t) => document.documentElement.setAttribute('data-theme', t)",
                        theme,
                    )

                    # 1. Hardware Resource Inspector active runtime slots raw JSON
                    hw_info = page.evaluate(
                        """(payload) => {
                            let hostRoot = document.getElementById("test-mcp-raw-json-root");
                            if (!hostRoot) {
                                hostRoot = document.createElement("div");
                                hostRoot.id = "test-mcp-raw-json-root";
                                hostRoot.style.position = "fixed";
                                hostRoot.style.inset = "16px";
                                hostRoot.style.zIndex = "99999";
                                hostRoot.style.overflow = "auto";
                                hostRoot.style.background = "var(--bg-panel)";
                                hostRoot.style.padding = "16px";
                                document.body.appendChild(hostRoot);
                            }
                            hostRoot.replaceChildren();
                            window.HugurMcpAppHost._viewCache = null;
                            window.HugurMcpAppHost._renderHardwareInspector(hostRoot, payload);
                            const details = hostRoot.querySelector(".hw-slots-wrap details.aux-raw-json-details");
                            if (!details) return { found: false };
                            details.open = true;
                            const pre = details.querySelector("pre");
                            if (!pre) return { found: false };
                            return {
                                found: true,
                                className: pre.className,
                                tabindex: pre.getAttribute("tabindex"),
                                role: pre.getAttribute("role"),
                                ariaLabel: pre.getAttribute("aria-label"),
                                scrollHeight: pre.scrollHeight,
                                clientHeight: pre.clientHeight,
                            };
                        }""",
                        hw_payload,
                    )
                    self.assertTrue(
                        hw_info["found"], f"[{theme}] hardware slots raw JSON not found"
                    )
                    self.assertIn("a11y-scroll-region", hw_info["className"].split())
                    self.assertEqual(hw_info["tabindex"], "0")
                    self.assertEqual(hw_info["role"], "region")
                    self.assertEqual(
                        hw_info["ariaLabel"], "Active model runtime slots raw JSON"
                    )
                    self.assertGreater(
                        hw_info["scrollHeight"],
                        hw_info["clientHeight"],
                        f"[{theme}] hardware slots <pre> must overflow vertically to exercise scrollability",
                    )
                    self._assert_axe_scrollable_region_clean(
                        page, "#test-mcp-raw-json-root"
                    )

                    # Verify keyboard focus & scrolling on slots <pre>
                    slots_pre_sel = (
                        "#test-mcp-raw-json-root .hw-slots-wrap pre.a11y-scroll-region"
                    )
                    slots_pre = page.locator(slots_pre_sel)
                    slots_pre.scroll_into_view_if_needed()
                    slots_pre.evaluate("(el) => { el.scrollTop = 0; el.focus(); }")
                    page.keyboard.press("PageDown")
                    page.keyboard.press("ArrowDown")
                    page.wait_for_function(
                        "(sel) => (document.querySelector(sel)?.scrollTop || 0) > 0",
                        arg=slots_pre_sel,
                        timeout=3000,
                    )
                    hw_scroll_top = slots_pre.evaluate(
                        """(el) => ({
                            isFocused: document.activeElement === el,
                            scrollTop: el.scrollTop,
                        })"""
                    )
                    self.assertTrue(
                        hw_scroll_top["isFocused"],
                        f"[{theme}] slots <pre> must accept keyboard focus",
                    )
                    self.assertGreater(
                        hw_scroll_top["scrollTop"],
                        0,
                        f"[{theme}] slots <pre> must scroll via keyboard",
                    )

                    # 2. Built-in JSON pane (ui://hugur/mcp-status) + _buildRawJsonDisclosure
                    mcp_info = page.evaluate(
                        """(payload) => {
                            const hostRoot = document.getElementById("test-mcp-raw-json-root");
                            hostRoot.replaceChildren();
                            window.HugurMcpAppHost._viewCache = null;
                            window.HugurMcpAppHost._renderBuiltinJsonPane(
                                hostRoot,
                                "ui://hugur/mcp-status",
                                payload
                            );
                            const builtDetails = window.HugurMcpAppHost._buildRawJsonDisclosure(
                                payload,
                                "View raw JSON",
                                "Helper disclosure raw JSON"
                            );
                            builtDetails.setAttribute("data-test-helper-disclosure", "1");
                            hostRoot.appendChild(builtDetails);

                            const allDetails = Array.from(hostRoot.querySelectorAll("details.aux-raw-json-details"));
                            for (const d of allDetails) d.open = true;

                            const panePre = allDetails[0] && allDetails[0].querySelector("pre");
                            const helperPre = builtDetails.querySelector("pre");
                            return {
                                pane: panePre ? {
                                    className: panePre.className,
                                    tabindex: panePre.getAttribute("tabindex"),
                                    role: panePre.getAttribute("role"),
                                    ariaLabel: panePre.getAttribute("aria-label"),
                                    scrollHeight: panePre.scrollHeight,
                                    clientHeight: panePre.clientHeight,
                                } : null,
                                helper: helperPre ? {
                                    className: helperPre.className,
                                    tabindex: helperPre.getAttribute("tabindex"),
                                    role: helperPre.getAttribute("role"),
                                    ariaLabel: helperPre.getAttribute("aria-label"),
                                    scrollHeight: helperPre.scrollHeight,
                                    clientHeight: helperPre.clientHeight,
                                } : null,
                            };
                        }""",
                        mcp_payload,
                    )
                    self.assertIsNotNone(mcp_info["pane"])
                    self.assertIn(
                        "a11y-scroll-region", mcp_info["pane"]["className"].split()
                    )
                    self.assertEqual(mcp_info["pane"]["tabindex"], "0")
                    self.assertEqual(mcp_info["pane"]["role"], "region")
                    self.assertEqual(
                        mcp_info["pane"]["ariaLabel"],
                        "Connected Tool Server Status raw JSON",
                    )
                    self.assertGreater(
                        mcp_info["pane"]["scrollHeight"],
                        mcp_info["pane"]["clientHeight"],
                    )

                    self.assertIsNotNone(mcp_info["helper"])
                    self.assertIn(
                        "a11y-scroll-region", mcp_info["helper"]["className"].split()
                    )
                    self.assertEqual(mcp_info["helper"]["tabindex"], "0")
                    self.assertEqual(mcp_info["helper"]["role"], "region")
                    self.assertEqual(
                        mcp_info["helper"]["ariaLabel"], "Helper disclosure raw JSON"
                    )
                    self.assertGreater(
                        mcp_info["helper"]["scrollHeight"],
                        mcp_info["helper"]["clientHeight"],
                    )

                    self._assert_axe_scrollable_region_clean(
                        page, "#test-mcp-raw-json-root"
                    )

                    # Keyboard scroll check on built-in JSON pane <pre>
                    pane_pre_sel = "#test-mcp-raw-json-root details.aux-raw-json-details pre.a11y-scroll-region"
                    pane_pre = page.locator(pane_pre_sel).first
                    pane_pre.scroll_into_view_if_needed()
                    pane_pre.evaluate("(el) => { el.scrollTop = 0; el.focus(); }")
                    page.keyboard.press("PageDown")
                    page.keyboard.press("ArrowDown")
                    page.wait_for_function(
                        "(sel) => (document.querySelector(sel)?.scrollTop || 0) > 0",
                        arg=pane_pre_sel,
                        timeout=3000,
                    )
                    pane_scroll = pane_pre.evaluate(
                        """(el) => ({
                            isFocused: document.activeElement === el,
                            scrollTop: el.scrollTop,
                        })"""
                    )
                    self.assertTrue(pane_scroll["isFocused"])
                    self.assertGreater(pane_scroll["scrollTop"], 0)

                # Negative control: stripping tabindex from an overflowing <pre> must fail axe-core
                neg_violations = page.evaluate(
                    """async () => {
                        const pre = document.querySelector("#test-mcp-raw-json-root details.aux-raw-json-details pre");
                        pre.removeAttribute("tabindex");
                        const res = await window.axe.run("#test-mcp-raw-json-root", {
                            runOnly: { type: "rule", values: ["scrollable-region-focusable"] }
                        });
                        return res.violations.map((v) => v.id);
                    }"""
                )
                self.assertIn(
                    "scrollable-region-focusable",
                    neg_violations,
                    "Negative control must fail scrollable-region-focusable when tabindex is removed",
                )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
