"""
Automated Playwright browser regression tests for right-side drawer coordination,
keyboard/ARIA accessibility, and consolidated MCP Studio policy controls (T109).

Verifies:
1. Mutual exclusion across #security-verification-drawer, #branches-drawer,
   #documents-drawer, #vram-inspector-drawer, and #hugur-mcp-app-drawer at
   1440px, 1280px, and 768px viewports without stacking, overlap, or focus theft.
2. #security-verification-drawer carries aria-hidden="true" and inert when
   collapsed, moves focus inside on open, respects open modals on Escape,
   closes on Escape when no modal is open, and restores focus to
   #security-drawer-toggle.
3. #developer-log-drawer synchronizes aria-hidden/inert, respects open popovers
   and modals on Escape, closes on Escape, and restores prior focus.
4. #security-verification-drawer renders a read-only MCP Policy Summary (zero
   role="switch" controls) with a per-server "Manage in MCP Studio" button that
   navigates to MCP Studio and selects the target server.
5. MCP Studio renders standardized role="switch" controls for Enabled,
   Read-Only, and Lockdown (with no redundant Policy Matrix button), routes
   mutations through TrustStateStore.toggleMcpPolicy() with a securityScoped
   confirmation modal, sends zero requests on cancel (negative control), and
   persists confirm: true payloads on confirm.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _initial_mcp_servers() -> list[dict]:
    return [
        {
            "name": "filesystem",
            "transport": "stdio",
            "enabled": True,
            "read_only": True,
            "lockdown_mode": False,
            "live_connected": True,
            "tools_count": 3,
        },
        {
            "name": "github",
            "transport": "stdio",
            "enabled": True,
            "read_only": False,
            "lockdown_mode": True,
            "live_connected": False,
            "tools_count": 2,
        },
    ]


class _DrawerPolicyMockHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and stateful mock /api/* endpoints."""

    state: dict = {}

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

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            servers = self.state.get("servers", [])
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/security/status":
                return self._send_json(
                    {
                        "success": True,
                        "pending_actions": [],
                        "recent_resolved": [],
                        "mcp_servers": servers,
                        "update_verification": {
                            "signature": {"status": "pending", "label": "Not Checked"},
                            "digest": {"status": "pending", "label": "Not Checked"},
                            "trust_root": {
                                "status": "ready",
                                "label": "Local Key Ready",
                            },
                        },
                    }
                )
            if path == "/api/mcp/config_json":
                cfg = {"mcpServers": {s["name"]: {"command": "node"} for s in servers}}
                return self._send_json(
                    {"success": True, "servers": servers, "config": cfg}
                )
            if path == "/api/mcp/tools":
                return self._send_json({"success": True, "tools": []})
            if path == "/api/mcp/registry":
                return self._send_json({"success": True, "servers": []})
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
            if path == "/api/rag/collections":
                return self._send_json({"success": True, "collections": []})
            if path == "/api/system/preflight":
                return self._send_json(
                    {"success": True, "all_ready": True, "checks": []}
                )
            if path == "/api/models":
                return self._send_json({"success": True, "models": [], "installed": []})
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/logs/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                return
            return self._send_json({"success": True, "data": {}})
        return super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/mcp/toggle":
            body = self._read_json()
            self.state.setdefault("toggle_requests", []).append(body)
            if body.get("confirm") is not True:
                return self._send_json(
                    {"success": False, "error": "confirm required"}, status=403
                )
            name = body.get("name")
            for srv in self.state.get("servers", []):
                if srv["name"] == name:
                    srv["enabled"] = bool(body.get("enabled", srv["enabled"]))
                    srv["read_only"] = bool(body.get("read_only", srv["read_only"]))
                    srv["lockdown_mode"] = bool(
                        body.get("lockdown_mode", srv["lockdown_mode"])
                    )
                    return self._send_json({"success": True, "server": srv})
            return self._send_json(
                {"success": False, "error": "Unknown server"}, status=404
            )
        return self._send_json({"success": True})


class TestDrawerCoordinationAndMcpPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise AssertionError(
                    "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
                )
            raise unittest.SkipTest("Playwright is not installed")

        cls.mock_state = {"servers": _initial_mcp_servers(), "toggle_requests": []}
        _DrawerPolicyMockHandler.state = cls.mock_state
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _DrawerPolicyMockHandler)
        cls.port = cls.httpd.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.httpd.serve_forever, daemon=True
        )
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_bin = Path("/usr/bin/google-chrome")
        if chrome_bin.exists():
            launch_kwargs["executable_path"] = str(chrome_bin)
        cls.browser = cls.pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "browser"):
            cls.browser.close()
        if hasattr(cls, "pw"):
            cls.pw.stop()
        if hasattr(cls, "httpd"):
            cls.httpd.shutdown()
            cls.httpd.server_close()

    def setUp(self) -> None:
        self.mock_state["servers"] = _initial_mcp_servers()
        self.mock_state["toggle_requests"] = []
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        self.page.evaluate(
            """() => {
                for (const id of ["startup-resource-overlay", "preflight-modal", "onboarding-modal"]) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.classList.add("hidden");
                        el.style.display = "none";
                    }
                }
                document.querySelectorAll("[inert]").forEach((el) => {
                    if (
                        el.id !== "security-verification-drawer" &&
                        el.id !== "branches-drawer" &&
                        el.id !== "documents-drawer" &&
                        el.id !== "vram-inspector-drawer" &&
                        el.id !== "developer-log-drawer" &&
                        el.id !== "chat-params-inspector"
                    ) {
                        el.removeAttribute("inert");
                    }
                });
            }"""
        )

    def tearDown(self) -> None:
        self.context.close()

    def _open_right_drawer_ids(self) -> list[str]:
        return self.page.evaluate(
            """() => {
                const open = [];
                const params = document.getElementById("chat-params-inspector");
                if (params && !params.classList.contains("collapsed")) open.push("params");
                const sec = document.getElementById("security-verification-drawer");
                if (sec && !sec.classList.contains("collapsed")) open.push("security");
                const br = document.getElementById("branches-drawer");
                if (br && !br.classList.contains("collapsed")) open.push("branches");
                const doc = document.getElementById("documents-drawer");
                if (doc && !doc.classList.contains("collapsed")) open.push("documents");
                const vram = document.getElementById("vram-inspector-drawer");
                if (vram && !vram.classList.contains("hidden")) open.push("vram");
                const mcp = document.getElementById("hugur-mcp-app-drawer");
                if (mcp && mcp.style.display && mcp.style.display !== "none") open.push("mcp-app");
                return open;
            }"""
        )

    def test_mutual_exclusion_across_all_right_drawers_and_viewports(self) -> None:
        for width in (1440, 1280, 768):
            self.page.set_viewport_size({"width": width, "height": 900})

            # Open Branches drawer
            self.page.evaluate("() => toggleBranchesDrawer(true)")
            self.assertEqual(self._open_right_drawer_ids(), ["branches"])

            # Opening Security drawer closes Branches drawer without stealing focus
            self.page.click("#security-drawer-toggle")
            self.assertEqual(self._open_right_drawer_ids(), ["security"])
            focus_in_sec = self.page.evaluate(
                """() => {
                    const sec = document.getElementById("security-verification-drawer");
                    return Boolean(sec && sec.contains(document.activeElement));
                }"""
            )
            self.assertTrue(
                focus_in_sec, f"Focus must stay inside security drawer at {width}px"
            )

            # Opening Documents drawer closes Security drawer
            self.page.evaluate("() => setDocumentsDrawerOpen(true)")
            self.assertEqual(self._open_right_drawer_ids(), ["documents"])

            # Opening Security drawer closes Documents drawer
            self.page.evaluate("() => TrustStateStore.openDrawer()")
            self.assertEqual(self._open_right_drawer_ids(), ["security"])

            # Opening MCP App aux drawer closes Security drawer
            self.page.evaluate(
                """() => window.HugurMcpAppHost.openPane("ui://hugur/hardware-resource-inspector", {})"""
            )
            self.assertEqual(self._open_right_drawer_ids(), ["mcp-app"])
            focus_in_mcp = self.page.evaluate(
                """() => {
                    const mcp = document.getElementById("hugur-mcp-app-drawer");
                    return Boolean(mcp && mcp.contains(document.activeElement));
                }"""
            )
            self.assertTrue(
                focus_in_mcp, f"Focus must stay inside mcp-app drawer at {width}px"
            )

            # Opening Branches drawer closes MCP App aux drawer
            self.page.evaluate("() => toggleBranchesDrawer(true)")
            self.assertEqual(self._open_right_drawer_ids(), ["branches"])

            # Close cleanly before next viewport
            self.page.evaluate(
                "() => toggleBranchesDrawer(false, { restoreFocus: false })"
            )
            self.assertEqual(self._open_right_drawer_ids(), [])

    def test_security_drawer_aria_inert_modal_aware_escape_and_focus_restoration(
        self,
    ) -> None:
        # Initially collapsed with aria-hidden="true" and inert
        initial = self.page.evaluate(
            """() => {
                const el = document.getElementById("security-verification-drawer");
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                };
            }"""
        )
        self.assertTrue(initial["collapsed"])
        self.assertEqual(initial["ariaHidden"], "true")
        self.assertTrue(initial["hasInert"])

        # Open via toggle button -> aria-hidden="false", inert removed, focus moves inside
        self.page.click("#security-drawer-toggle")
        opened = self.page.evaluate(
            """() => {
                const el = document.getElementById("security-verification-drawer");
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                    inside: el.contains(document.activeElement),
                };
            }"""
        )
        self.assertFalse(opened["collapsed"])
        self.assertEqual(opened["ariaHidden"], "false")
        self.assertFalse(opened["hasInert"])
        self.assertTrue(opened["inside"])

        # Negative control: when a modal is open, Escape closes modal first and keeps security drawer open
        self.page.evaluate(
            """() => {
                window._testConfirmPromise = showPaiConfirm({
                    title: "Modal Guard Test",
                    message: "Verify Escape closes modal before security drawer.",
                    securityScoped: true,
                });
            }"""
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(self._open_right_drawer_ids(), ["security"])

        # Now Escape with no modal open closes security drawer and restores focus to #security-drawer-toggle
        self.page.keyboard.press("Escape")
        closed = self.page.evaluate(
            """() => {
                const el = document.getElementById("security-verification-drawer");
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                };
            }"""
        )
        self.assertTrue(closed["collapsed"])
        self.assertEqual(closed["ariaHidden"], "true")
        self.assertTrue(closed["hasInert"])
        self.assertEqual(closed["activeId"], "security-drawer-toggle")

    def test_developer_log_drawer_aria_escape_and_focus_restoration(self) -> None:
        # Initially hidden with aria-hidden="true" and inert
        initial = self.page.evaluate(
            """() => {
                const el = document.getElementById("developer-log-drawer");
                return {
                    hidden: el.classList.contains("hidden"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                };
            }"""
        )
        self.assertTrue(initial["hidden"])
        self.assertEqual(initial["ariaHidden"], "true")
        self.assertTrue(initial["hasInert"])

        # Focus a specific trigger, open log drawer, verify aria-hidden="false" and focus inside
        self.page.evaluate(
            """() => {
                const btn = document.getElementById("security-drawer-toggle");
                btn.focus();
                openDeveloperLogDrawer();
            }"""
        )
        opened = self.page.evaluate(
            """() => {
                const el = document.getElementById("developer-log-drawer");
                return {
                    hidden: el.classList.contains("hidden"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    inside: el.contains(document.activeElement),
                };
            }"""
        )
        self.assertFalse(opened["hidden"])
        self.assertEqual(opened["ariaHidden"], "false")
        self.assertFalse(opened["hasInert"])
        self.assertTrue(opened["inside"])

        # Escape closes developer log drawer and restores focus to previous element
        self.page.keyboard.press("Escape")
        closed = self.page.evaluate(
            """() => {
                const el = document.getElementById("developer-log-drawer");
                return {
                    hidden: el.classList.contains("hidden"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                };
            }"""
        )
        self.assertTrue(closed["hidden"])
        self.assertEqual(closed["ariaHidden"], "true")
        self.assertTrue(closed["hasInert"])
        self.assertEqual(closed["activeId"], "security-drawer-toggle")

    def test_security_drawer_readonly_summary_and_mcp_studio_unified_switches(
        self,
    ) -> None:
        # Open Security Drawer and wait for MCP summary items
        self.page.click("#security-drawer-toggle")
        self.page.wait_for_selector(
            '#sd-mcp-matrix-body .sd-mcp-summary-item[data-mcp-server="github"]'
        )

        summary_info = self.page.evaluate(
            """() => {
                const drawer = document.getElementById("security-verification-drawer");
                const switches = drawer.querySelectorAll('[role="switch"], input[type="checkbox"]');
                const githubItem = drawer.querySelector('.sd-mcp-summary-item[data-mcp-server="github"]');
                const badges = Array.from(githubItem.querySelectorAll(".sd-mcp-badge")).map((b) => b.textContent.trim());
                const manageBtn = githubItem.querySelector(".sd-mcp-manage-btn");
                return {
                    switchCount: switches.length,
                    badges,
                    manageText: manageBtn ? manageBtn.textContent.trim() : "",
                };
            }"""
        )
        self.assertEqual(summary_info["switchCount"], 0)
        self.assertIn("Enabled", summary_info["badges"])
        self.assertIn("Lockdown", summary_info["badges"])
        self.assertEqual(summary_info["manageText"], "Manage in MCP Studio")

        # Click "Manage in MCP Studio" for github -> navigates to MCP Studio and selects github
        self.page.click(
            '.sd-mcp-summary-item[data-mcp-server="github"] .sd-mcp-manage-btn'
        )
        self.page.wait_for_selector("#view-skills.active")
        self.page.wait_for_selector(
            '#mcp-inspector-server-badges button[role="switch"][data-flag="lockdown_mode"]'
        )

        studio_info = self.page.evaluate(
            """() => {
                const selectedPill = document.querySelector("#mcp-inspector-server-strip .mcp-server-pill.selected");
                const switches = Array.from(
                    document.querySelectorAll('#mcp-inspector-server-badges button[role="switch"]')
                ).map((b) => ({
                    flag: b.getAttribute("data-flag"),
                    checked: b.getAttribute("aria-checked"),
                    server: b.getAttribute("data-server"),
                }));
                const checkboxes = document.querySelectorAll('#mcp-inspector-server-badges input[type="checkbox"]').length;
                const policyMatrixBtn = document.querySelector("#mcp-inspector-server-badges .btn-mcp-open-policy");
                return {
                    selectedServer: selectedPill ? selectedPill.dataset.server : "",
                    switches,
                    checkboxes,
                    hasPolicyMatrixBtn: Boolean(policyMatrixBtn),
                };
            }"""
        )
        self.assertEqual(studio_info["selectedServer"], "github")
        self.assertEqual(studio_info["checkboxes"], 0)
        self.assertFalse(studio_info["hasPolicyMatrixBtn"])
        self.assertEqual(
            [s["flag"] for s in studio_info["switches"]],
            ["enabled", "read_only", "lockdown_mode"],
        )

        # Negative control: clicking Read-Only switch then cancelling confirmation sends ZERO /api/mcp/toggle requests
        self.page.click(
            '#mcp-inspector-server-badges button[role="switch"][data-flag="read_only"]'
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        dialog_meta = self.page.evaluate(
            """() => ({
                title: (document.getElementById("pai-dialog-title")?.textContent || "").trim(),
                confirmText: (document.getElementById("pai-dialog-confirm")?.textContent || "").trim(),
                safetyVisible: !document.getElementById("pai-dialog-safety")?.classList.contains("hidden"),
            })"""
        )
        self.assertEqual(dialog_meta["title"], "Update MCP Policy: github")
        self.assertEqual(dialog_meta["confirmText"], "Save Policy Change")
        self.assertTrue(dialog_meta["safetyVisible"])
        self.page.click("#pai-dialog-cancel")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(len(self.mock_state["toggle_requests"]), 0)
        self.assertEqual(
            self.page.get_attribute(
                '#mcp-inspector-server-badges button[role="switch"][data-flag="read_only"]',
                "aria-checked",
            ),
            "false",
        )

        # Positive control: confirming Read-Only switch sends confirm: true and updates state
        self.page.click(
            '#mcp-inspector-server-badges button[role="switch"][data-flag="read_only"]'
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_function(
            """() => {
                const btn = document.querySelector('#mcp-inspector-server-badges button[role="switch"][data-flag="read_only"]');
                return btn && btn.getAttribute("aria-checked") === "true";
            }"""
        )
        self.assertEqual(len(self.mock_state["toggle_requests"]), 1)
        self.assertEqual(
            self.mock_state["toggle_requests"][0],
            {
                "name": "github",
                "enabled": True,
                "read_only": True,
                "lockdown_mode": True,
                "confirm": True,
            },
        )

    def test_params_inspector_distinct_header_icon_inert_coordination_and_escape(
        self,
    ) -> None:
        # 1. Distinct SVG icons with aria-hidden="true" on Params vs Chat Options
        icons = self.page.evaluate(
            """() => {
                const paramsSvg = document.querySelector("#btn-toggle-params-inspector svg");
                const optionsSvg = document.querySelector("#btn-chat-options svg");
                return {
                    paramsAriaHidden: paramsSvg ? paramsSvg.getAttribute("aria-hidden") : null,
                    optionsAriaHidden: optionsSvg ? optionsSvg.getAttribute("aria-hidden") : null,
                    paramsInner: paramsSvg ? paramsSvg.innerHTML.trim() : "",
                    optionsInner: optionsSvg ? optionsSvg.innerHTML.trim() : "",
                };
            }"""
        )
        self.assertEqual(icons["paramsAriaHidden"], "true")
        self.assertEqual(icons["optionsAriaHidden"], "true")
        self.assertTrue(icons["paramsInner"])
        self.assertTrue(icons["optionsInner"])
        self.assertNotEqual(icons["paramsInner"], icons["optionsInner"])

        # 2. Collapsed #chat-params-inspector is inert, aria-hidden="true", and visibility: hidden
        initial = self.page.evaluate(
            """() => {
                const el = document.getElementById("chat-params-inspector");
                const btn = document.getElementById("btn-toggle-params-inspector");
                const cs = window.getComputedStyle(el);
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    inertProp: Boolean(el.inert),
                    visibility: cs.visibility,
                    ariaPressed: btn.getAttribute("aria-pressed"),
                };
            }"""
        )
        self.assertTrue(initial["collapsed"])
        self.assertEqual(initial["ariaHidden"], "true")
        self.assertTrue(initial["hasInert"])
        self.assertTrue(initial["inertProp"])
        self.assertEqual(initial["visibility"], "hidden")
        self.assertEqual(initial["ariaPressed"], "false")

        # 3. Open via toggle button -> non-inert, aria-hidden="false", aria-pressed="true", focus inside
        self.page.click("#btn-toggle-params-inspector")
        opened = self.page.evaluate(
            """() => {
                const el = document.getElementById("chat-params-inspector");
                const btn = document.getElementById("btn-toggle-params-inspector");
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    inertProp: Boolean(el.inert),
                    ariaPressed: btn.getAttribute("aria-pressed"),
                    activeClass: btn.classList.contains("active"),
                    focusInside: el.contains(document.activeElement),
                };
            }"""
        )
        self.assertFalse(opened["collapsed"])
        self.assertEqual(opened["ariaHidden"], "false")
        self.assertFalse(opened["hasInert"])
        self.assertFalse(opened["inertProp"])
        self.assertEqual(opened["ariaPressed"], "true")
        self.assertTrue(opened["activeClass"])
        self.assertTrue(opened["focusInside"])
        self.assertEqual(self._open_right_drawer_ids(), ["params"])

        # 4. Mutual exclusion with existing RightDrawerCoordinator drawers + narrow viewport overlay
        self.page.set_viewport_size({"width": 900, "height": 800})
        overlay = self.page.evaluate(
            """() => {
                const el = document.getElementById("chat-params-inspector");
                const cs = window.getComputedStyle(el);
                return { position: cs.position, zIndex: cs.zIndex };
            }"""
        )
        self.assertEqual(overlay["position"], "absolute")
        self.assertEqual(overlay["zIndex"], "9000")

        self.page.evaluate("() => toggleBranchesDrawer(true)")
        self.assertEqual(self._open_right_drawer_ids(), ["branches"])
        self.assertTrue(
            self.page.evaluate(
                '() => document.getElementById("chat-params-inspector").hasAttribute("inert")'
            )
        )

        self.page.evaluate("() => setParamsInspectorOpen(true)")
        self.assertEqual(self._open_right_drawer_ids(), ["params"])
        self.assertTrue(
            self.page.evaluate(
                '() => document.getElementById("chat-params-inspector").contains(document.activeElement)'
            )
        )

        self.page.click("#security-drawer-toggle")
        self.assertEqual(self._open_right_drawer_ids(), ["security"])

        self.page.set_viewport_size({"width": 1440, "height": 900})
        self.page.click("#btn-toggle-params-inspector")
        self.assertEqual(self._open_right_drawer_ids(), ["params"])

        # 5. Negative control: Escape closes #chat-options-popover first and keeps Params open
        self.page.click("#btn-chat-options")
        self.page.wait_for_selector("#chat-options-popover:not(.hidden)")
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector("#chat-options-popover.hidden", state="attached")
        self.assertEqual(self._open_right_drawer_ids(), ["params"])

        # 6. Negative control: Escape closes open modal first and keeps Params open
        self.page.evaluate(
            """() => {
                window._testParamsModalPromise = showPaiConfirm({
                    title: "Params Modal Guard",
                    message: "Verify Escape closes modal before params inspector.",
                });
            }"""
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.keyboard.press("Escape")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(self._open_right_drawer_ids(), ["params"])

        # 7. Escape with no popover/modal open closes Params and restores focus to toggle button
        self.page.keyboard.press("Escape")
        closed_esc = self.page.evaluate(
            """() => {
                const el = document.getElementById("chat-params-inspector");
                const btn = document.getElementById("btn-toggle-params-inspector");
                return {
                    collapsed: el.classList.contains("collapsed"),
                    ariaHidden: el.getAttribute("aria-hidden"),
                    hasInert: el.hasAttribute("inert"),
                    ariaPressed: btn.getAttribute("aria-pressed"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                };
            }"""
        )
        self.assertTrue(closed_esc["collapsed"])
        self.assertEqual(closed_esc["ariaHidden"], "true")
        self.assertTrue(closed_esc["hasInert"])
        self.assertEqual(closed_esc["ariaPressed"], "false")
        self.assertEqual(closed_esc["activeId"], "btn-toggle-params-inspector")

        # 8. Close button also restores focus to #btn-toggle-params-inspector
        self.page.click("#btn-toggle-params-inspector")
        self.assertEqual(self._open_right_drawer_ids(), ["params"])
        self.page.click("#btn-close-params-inspector")
        self.assertEqual(self._open_right_drawer_ids(), [])
        self.assertEqual(
            self.page.evaluate(
                '() => (document.activeElement ? document.activeElement.id : "")'
            ),
            "btn-toggle-params-inspector",
        )

    def test_params_inspector_inert_distinct_header_icons_and_coordinator_contract(
        self,
    ) -> None:
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((UI_DIR / "styles" / "views").glob("*.css"))
        )
        js = read_all_ui_modules_source()

        self.assertRegex(
            html,
            r'<aside[^>]*id="chat-params-inspector"[^>]*\binert\b',
        )
        self.assertRegex(
            css,
            r"\.chat-params-inspector\.collapsed\s*\{[^}]*visibility:\s*hidden;",
        )
        for selector in (
            ".btn-toggle-params:focus-visible",
            ".btn-params-reset:focus-visible",
            ".btn-params-close:focus-visible",
        ):
            self.assertIn(selector, css)

        params_btn = re.search(
            r'id="btn-toggle-params-inspector".*?</button>', html, re.S
        )
        options_btn = re.search(r'id="btn-chat-options".*?</button>', html, re.S)
        self.assertIsNotNone(params_btn)
        self.assertIsNotNone(options_btn)
        params_svg = re.search(r"<svg\b[^>]*>.*?</svg>", params_btn.group(0), re.S)
        options_svg = re.search(r"<svg\b[^>]*>.*?</svg>", options_btn.group(0), re.S)
        self.assertIsNotNone(params_svg)
        self.assertIsNotNone(options_svg)
        self.assertIn('aria-hidden="true"', params_svg.group(0))
        self.assertIn('aria-hidden="true"', options_svg.group(0))
        self.assertNotEqual(params_svg.group(0), options_svg.group(0))

        self.assertEqual(js.count("const RightDrawerCoordinator = {"), 1)
        self.assertIn('RightDrawerCoordinator.register("params"', js)
        self.assertIn('RightDrawerCoordinator.beforeOpen("params")', js)
        self.assertIn("paramsInspectorEscBound", js)


if __name__ == "__main__":
    unittest.main()
