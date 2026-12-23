"""Automated Playwright browser tests for MCP Studio JSON guardrails & inline server errors (T145).

Verifies:
1. #mcp-json-editor placeholder uses real newlines (hasLiteralBackslashN === false).
2. Clicking Registry Presets or importing an external JSON file while #mcp-json-editor
   contains invalid JSON preserves editor text, focuses the editor, and renders an
   inline guard banner with one-click Restore Last Saved.
3. Validate & Apply displays Validating... and Applying... progress labels while
   disabled, restores Validate & Apply on completion, and persists per-server
   reconnect_results errors across loadMcpServers refreshes.
4. Connect executes directly for saved servers without a blocking jargon modal,
   renders escaped per-server error banners with Retry Connection (including XSS
   negative control) instead of "is not connected yet", and clears errors on retry.
5. Probe Changes executes immediately without a confirmation modal while preserving
   Local Secret Vault plaintext-secret detection guardrails.
6. Bridge offline failures clear "Loading MCP servers..." from
   #mcp-inspector-server-strip and show a concise Bridge offline notice above the
   error card.
7. WCAG 2.2 roving tabindex keyboard navigation in #mcp-inspector-server-strip
   remains intact.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _initial_config() -> dict:
    return {
        "mcpServers": {
            "github": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${VAULT:github_token}"},
            },
            "postgres": {
                "command": "npx",
                "args": [
                    "-y",
                    "@modelcontextprotocol/server-postgres",
                    "postgresql://localhost:5432/app",
                ],
            },
        }
    }


def _initial_servers() -> list[dict]:
    return [
        {
            "name": "github",
            "transport": "stdio",
            "enabled": True,
            "read_only": False,
            "lockdown_mode": True,
            "has_vault_secret": True,
            "live_connected": True,
            "tools_count": 2,
        },
        {
            "name": "postgres",
            "transport": "stdio",
            "enabled": True,
            "read_only": False,
            "lockdown_mode": True,
            "has_vault_secret": False,
            "live_connected": False,
            "tools_count": 0,
        },
    ]


class _McpStudioMockHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static assets and stateful mock MCP bridge routes."""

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
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "bridge_ready": True})
                return
            if path == "/api/status":
                self._send_json(
                    {
                        "success": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "ollama_online": True,
                        "models": ["llama3.2:latest"],
                    }
                )
                return
            if path == "/api/system/preflight":
                self._send_json(
                    {
                        "success": True,
                        "ollama_running": True,
                        "installed_models": ["llama3.2:latest"],
                        "cloud_models": [],
                    }
                )
                return
            if path == "/api/models":
                self._send_json({"success": True, "models": ["llama3.2:latest"]})
                return
            if path == "/api/mcp/config_json":
                if self.state.get("bridge_offline"):
                    self._send_json(
                        {"success": False, "error": "Bridge connection unavailable"},
                        status=503,
                    )
                    return
                self._send_json(
                    {
                        "success": True,
                        "config": self.state["config"],
                        "servers": self.state["servers"],
                        "storage_mode": "local_file_permissions",
                        "storage_summary": "Stored locally with owner-only file permissions.",
                    }
                )
                return
            if path == "/api/mcp/tools":
                if self.state.get("bridge_offline"):
                    self._send_json(
                        {"success": False, "error": "Bridge offline"}, status=503
                    )
                    return
                self._send_json({"success": True, "tools": self.state["tools"]})
                return
            if path == "/api/mcp/registry":
                if self.state.get("bridge_offline"):
                    self._send_json(
                        {"success": False, "error": "Bridge offline"}, status=503
                    )
                    return
                self._send_json({"success": True, "registry": []})
                return
            if path == "/api/mcp/prompts":
                self._send_json({"success": True, "prompts": []})
                return
            if path == "/api/security/status":
                self._send_json(
                    {
                        "success": True,
                        "pending_actions": [],
                        "recent_actions": [],
                        "mcp_servers": self.state["servers"],
                    }
                )
                return
            if path in ("/api/skills", "/api/plugins"):
                self._send_json(
                    {"success": True, "skills": [], "plugins": [], "ecc_skills": []}
                )
                return
            if path == "/api/projects":
                self._send_json({"success": True, "projects": [], "active_project": ""})
                return
            if path == "/api/system/hardware":
                self._send_json({"success": True, "ram_gb": 16, "ram_free_gb": 8})
                return
            self._send_json({"success": True})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        if path == "/api/mcp/probe":
            self.state["probe_calls"].append(body)
            results = self.state.get(
                "probe_results",
                [
                    {
                        "name": "github",
                        "ok": True,
                        "tools_count": 2,
                        "tools": [
                            {
                                "server": "github",
                                "tool": "list_issues",
                                "description": "List repository issues",
                                "risk": "READ",
                            }
                        ],
                    }
                ],
            )
            self._send_json({"success": True, "results": results})
            return
        if path == "/api/mcp/config_json":
            self.state["config_post_calls"].append(body)
            if body.get("dry_run"):
                entered = self.state.get("dry_run_entered")
                release = self.state.get("dry_run_release")
                if entered is not None:
                    entered.set()
                if release is not None:
                    release.wait(timeout=5.0)
                self._send_json(
                    {
                        "success": True,
                        "diff": {
                            "added": [],
                            "modified": ["postgres"],
                            "removed": [],
                            "unchanged": ["github"],
                        },
                    }
                )
                return
            entered = self.state.get("apply_entered")
            release = self.state.get("apply_release")
            if entered is not None:
                entered.set()
            if release is not None:
                release.wait(timeout=5.0)
            self.state["config"] = body.get("config", self.state["config"])
            self._send_json(
                {
                    "success": True,
                    "reconnect_results": self.state.get(
                        "reconnect_results",
                        {
                            "github": {"connected": True},
                            "postgres": {
                                "connected": False,
                                "error": "Connection refused on localhost:5432",
                            },
                        },
                    ),
                }
            )
            return
        if path == "/api/mcp/connect":
            self.state["connect_calls"].append(body)
            srv_name = body.get("name", "")
            if self.state.get("connect_should_fail"):
                self._send_json(
                    {
                        "success": False,
                        "error": self.state.get(
                            "connect_error",
                            "Connection refused on localhost:5432",
                        ),
                    }
                )
                return
            for srv in self.state["servers"]:
                if srv["name"] == srv_name:
                    srv["live_connected"] = True
                    srv["tools_count"] = 2
            self.state["tools"] = [
                t for t in self.state["tools"] if t.get("server") != srv_name
            ] + [
                {
                    "server": srv_name,
                    "tool": "query_tables",
                    "description": "List tables in database",
                    "risk": "READ",
                },
                {
                    "server": srv_name,
                    "tool": "describe_schema",
                    "description": "Inspect table columns",
                    "risk": "READ",
                },
            ]
            self._send_json(
                {
                    "success": True,
                    "live": {"tools_count": 2, "resources_count": 0},
                }
            )
            return
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is required for live MCP Studio browser verification",
)
class TestMcpStudioGuardrails(unittest.TestCase):
    """End-to-end Playwright verification for MCP Studio guardrails & inline errors."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright not installed")
        cls.state = cls._fresh_state()
        _McpStudioMockHandler.state = cls.state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _McpStudioMockHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        launch_kwargs = {"headless": True, "args": ["--no-sandbox", "--disable-gpu"]}
        if Path("/usr/bin/google-chrome").exists():
            launch_kwargs["executable_path"] = "/usr/bin/google-chrome"
        cls.browser = cls.pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "browser"):
            cls.browser.close()
        if hasattr(cls, "pw"):
            cls.pw.stop()
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    @staticmethod
    def _fresh_state() -> dict:
        return {
            "config": _initial_config(),
            "servers": _initial_servers(),
            "tools": [
                {
                    "server": "github",
                    "tool": "list_issues",
                    "description": "List repository issues",
                    "risk": "READ",
                },
                {
                    "server": "github",
                    "tool": "get_pull_request",
                    "description": "Fetch PR metadata",
                    "risk": "READ",
                },
            ],
            "bridge_offline": False,
            "probe_calls": [],
            "config_post_calls": [],
            "connect_calls": [],
            "connect_should_fail": False,
            "connect_error": "Connection refused on localhost:5432",
            "dry_run_entered": None,
            "dry_run_release": None,
            "apply_entered": None,
            "apply_release": None,
        }

    def setUp(self) -> None:
        self.state.clear()
        self.state.update(self._fresh_state())
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        self.page.wait_for_selector("#view-chat", timeout=15000)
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
        # Switch to Plugins & MCPs (MCP Studio) view
        self.page.click('button.nav-item[data-tab="skills"]')
        self.page.wait_for_selector("#view-skills.active", timeout=10000)
        self.page.wait_for_selector(
            "#mcp-inspector-server-strip .mcp-server-pill", timeout=10000
        )

    def tearDown(self) -> None:
        self.context.close()

    def test_placeholder_uses_real_newlines_not_literal_backslash_n(self) -> None:
        info = self.page.evaluate(
            """() => {
                const ed = document.getElementById("mcp-json-editor");
                const ph = ed ? ed.getAttribute("placeholder") || "" : "";
                return {
                    placeholder: ph,
                    hasLiteralBackslashN: ph.includes("\\\\n"),
                    hasRealNewline: ph.includes("\\n"),
                };
            }"""
        )
        self.assertFalse(info["hasLiteralBackslashN"], info)
        self.assertTrue(info["hasRealNewline"], info)

    def test_invalid_json_preset_and_file_import_preserve_editor_and_restore(
        self,
    ) -> None:
        broken_json = '{\n  "mcpServers": {\n    "github": { "command": "npx" },\n    "postgres": { "command": "npx", }\n  }\n}'
        self.page.fill("#mcp-json-editor", broken_json)
        self.page.evaluate(
            'document.getElementById("mcp-json-editor").dispatchEvent(new Event("input"))'
        )

        # 1. Click a Registry Preset while JSON is invalid
        self.page.click('.btn-mcp-preset[data-preset="sqlite"]')
        after_preset = self.page.evaluate(
            """() => ({
                value: document.getElementById("mcp-json-editor").value,
                focusedId: document.activeElement ? document.activeElement.id : "",
                badgeText: document.getElementById("mcp-json-status-badge").textContent.trim(),
                errorBarHidden: document.getElementById("mcp-json-error-bar").classList.contains("hidden"),
                errorBarText: document.getElementById("mcp-json-error-bar").textContent.trim(),
                hasRestoreBtn: Boolean(document.getElementById("btn-mcp-restore-last-saved")),
            })"""
        )
        self.assertEqual(after_preset["value"], broken_json)
        self.assertEqual(after_preset["focusedId"], "mcp-json-editor")
        self.assertEqual(after_preset["badgeText"], "INVALID JSON")
        self.assertFalse(after_preset["errorBarHidden"])
        self.assertIn("inserting a preset", after_preset["errorBarText"])
        self.assertTrue(after_preset["hasRestoreBtn"])

        # 2. Import an external valid JSON file while editor still has invalid JSON
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as tmp:
            json.dump({"mcpServers": {"imported_srv": {"command": "npx"}}}, tmp)
            tmp_path = tmp.name
        try:
            self.page.set_input_files("#mcp-json-file-input", tmp_path)
            after_import = self.page.evaluate(
                """() => ({
                    value: document.getElementById("mcp-json-editor").value,
                    focusedId: document.activeElement ? document.activeElement.id : "",
                    errorBarText: document.getElementById("mcp-json-error-bar").textContent.trim(),
                    hasRestoreBtn: Boolean(document.getElementById("btn-mcp-restore-last-saved")),
                })"""
            )
            self.assertEqual(after_import["value"], broken_json)
            self.assertEqual(after_import["focusedId"], "mcp-json-editor")
            self.assertIn("importing a file", after_import["errorBarText"])
            self.assertTrue(after_import["hasRestoreBtn"])
        finally:
            os.unlink(tmp_path)

        # 3. Clicking Restore Last Saved restores the last valid snapshot cleanly
        self.page.click("#btn-mcp-restore-last-saved")
        after_restore = self.page.evaluate(
            """() => ({
                value: document.getElementById("mcp-json-editor").value,
                badgeText: document.getElementById("mcp-json-status-badge").textContent.trim(),
                errorBarHidden: document.getElementById("mcp-json-error-bar").classList.contains("hidden"),
            })"""
        )
        parsed_restored = json.loads(after_restore["value"])
        self.assertIn("github", parsed_restored["mcpServers"])
        self.assertIn("postgres", parsed_restored["mcpServers"])
        self.assertEqual(after_restore["badgeText"], "VALID")
        self.assertTrue(after_restore["errorBarHidden"])

    def test_validate_apply_progress_labels_and_persisted_reconnect_error(self) -> None:
        dry_entered = threading.Event()
        dry_release = threading.Event()
        apply_entered = threading.Event()
        apply_release = threading.Event()
        self.state["dry_run_entered"] = dry_entered
        self.state["dry_run_release"] = dry_release
        self.state["apply_entered"] = apply_entered
        self.state["apply_release"] = apply_release

        try:
            self.page.click("#btn-mcp-validate-apply")
            self.assertTrue(
                dry_entered.wait(timeout=5.0), "dry_run request never reached mock"
            )
            validating_state = self.page.evaluate(
                """() => {
                    const btn = document.getElementById("btn-mcp-validate-apply");
                    return { text: btn.textContent.trim(), disabled: btn.disabled };
                }"""
            )
            self.assertEqual(validating_state["text"], "Validating...")
            self.assertTrue(validating_state["disabled"])

            dry_release.set()
            # Diff confirmation modal appears; click Approve & Apply
            self.page.wait_for_selector("#pai-dialog-confirm", timeout=5000)
            self.page.click("#pai-dialog-confirm")

            self.assertTrue(
                apply_entered.wait(timeout=5.0), "apply request never reached mock"
            )
            applying_state = self.page.evaluate(
                """() => {
                    const btn = document.getElementById("btn-mcp-validate-apply");
                    return { text: btn.textContent.trim(), disabled: btn.disabled };
                }"""
            )
            self.assertEqual(applying_state["text"], "Applying...")
            self.assertTrue(applying_state["disabled"])
        finally:
            dry_release.set()
            apply_release.set()

        # Wait for Validate & Apply button label to restore and error banner to render
        self.page.wait_for_selector(".mcp-server-error-banner", timeout=5000)
        final_state = self.page.evaluate(
            """() => {
                const btn = document.getElementById("btn-mcp-validate-apply");
                const selectedPill = document.querySelector("#mcp-inspector-server-strip .mcp-server-pill.selected");
                const errBanner = document.querySelector(".mcp-server-error-banner");
                const retryBtn = document.querySelector(".mcp-retry-connect-btn");
                const toolsText = document.getElementById("mcp-inspector-tools-list").textContent || "";
                return {
                    btnText: btn.textContent.trim(),
                    btnDisabled: btn.disabled,
                    selectedServer: selectedPill ? selectedPill.dataset.server : "",
                    pillBadge: selectedPill ? selectedPill.querySelector(".mcp-server-pill-badge").textContent.trim() : "",
                    errText: errBanner ? errBanner.textContent.trim() : "",
                    retryText: retryBtn ? retryBtn.textContent.trim() : "",
                    hasNotConnectedFallback: toolsText.includes("is not connected yet"),
                };
            }"""
        )
        self.assertEqual(final_state["btnText"], "Validate & Apply")
        self.assertFalse(final_state["btnDisabled"])
        self.assertEqual(final_state["selectedServer"], "postgres")
        self.assertEqual(final_state["pillBadge"], "ERROR")
        self.assertIn("Connection refused on localhost:5432", final_state["errText"])
        self.assertEqual(final_state["retryText"], "Retry Connection")
        self.assertFalse(final_state["hasNotConnectedFallback"])

    def test_connect_without_modal_escapes_error_and_retry_recovers(self) -> None:
        self.state["connect_should_fail"] = True
        self.state["connect_error"] = (
            '<img src=x onerror="document.body.dataset.xss=1"> Connection refused on localhost:5432'
        )

        # Select postgres and click Connect
        self.page.click('.mcp-server-pill[data-server="postgres"]')
        self.page.click("#btn-mcp-inspector-connect")
        self.page.wait_for_selector(".mcp-server-error-banner", timeout=5000)

        # Verify no blocking modal appeared, error is shown & escaped (no <img> injected)
        fail_state = self.page.evaluate(
            """() => {
                const modalHidden = !document.querySelector(".modal-backdrop:not(.hidden)");
                const banner = document.querySelector(".mcp-server-error-banner");
                const injectedImgs = banner ? banner.querySelectorAll("img").length : -1;
                const toolsText = document.getElementById("mcp-inspector-tools-list").textContent || "";
                return {
                    modalHidden,
                    bannerText: banner ? banner.textContent.trim() : "",
                    injectedImgs,
                    hasNotConnectedFallback: toolsText.includes("is not connected yet"),
                };
            }"""
        )
        self.assertTrue(fail_state["modalHidden"])
        self.assertEqual(fail_state["injectedImgs"], 0)
        self.assertIn("Connection refused on localhost:5432", fail_state["bannerText"])
        self.assertFalse(fail_state["hasNotConnectedFallback"])
        self.assertEqual(len(self.state["connect_calls"]), 1)
        self.assertTrue(self.state["connect_calls"][0].get("confirm"))

        # Now let Retry Connection succeed and verify error banner clears
        self.state["connect_should_fail"] = False
        self.page.click(".mcp-retry-connect-btn")
        self.page.wait_for_selector(".mcp-tool-card", timeout=5000)
        recovered = self.page.evaluate(
            """() => ({
                hasErrorBanner: Boolean(document.querySelector(".mcp-server-error-banner")),
                pillBadge: document.querySelector('.mcp-server-pill[data-server="postgres"] .mcp-server-pill-badge').textContent.trim(),
                toolCount: document.querySelectorAll("#mcp-inspector-tools-list .mcp-tool-card").length,
            })"""
        )
        self.assertFalse(recovered["hasErrorBanner"])
        self.assertEqual(recovered["pillBadge"], "LIVE · 2 tools")
        self.assertEqual(recovered["toolCount"], 2)

    def test_probe_changes_executes_without_modal_and_secret_guard_still_blocks(
        self,
    ) -> None:
        self.page.click("#btn-mcp-probe-changes")
        self.page.wait_for_selector(
            "#mcp-probe-status-banner:not(.hidden)", timeout=5000
        )
        modal_hidden = self.page.evaluate(
            '!document.querySelector(".modal-backdrop:not(.hidden)")'
        )
        self.assertTrue(modal_hidden)
        self.assertEqual(len(self.state["probe_calls"]), 1)
        self.assertTrue(self.state["probe_calls"][0].get("confirm"))

        # Negative control: plaintext secret must still block Probe Changes
        fake_secret = "".join(["ghp_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])
        secret_cfg = json.dumps(
            {
                "mcpServers": {
                    "github": {
                        "command": "npx",
                        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": fake_secret},
                    }
                }
            },
            indent=2,
        )
        self.page.fill("#mcp-json-editor", secret_cfg)
        self.page.evaluate(
            'document.getElementById("mcp-json-editor").dispatchEvent(new Event("input"))'
        )
        self.page.click("#btn-mcp-probe-changes")
        secret_state = self.page.evaluate(
            """() => ({
                warningVisible: !document.getElementById("mcp-secret-warning-banner").classList.contains("hidden"),
                badgeText: document.getElementById("mcp-json-status-badge").textContent.trim(),
            })"""
        )
        self.assertTrue(secret_state["warningVisible"])
        self.assertEqual(secret_state["badgeText"], "SECRET DETECTED")
        self.assertEqual(len(self.state["probe_calls"]), 1)

    def test_bridge_offline_clears_loading_strip_and_renders_error_card(self) -> None:
        self.state["bridge_offline"] = True
        self.page.evaluate("loadMcpServers(false)")
        self.page.wait_for_selector(".mcp-bridge-offline-note", timeout=5000)
        offline_info = self.page.evaluate(
            """() => {
                const strip = document.getElementById("mcp-inspector-server-strip");
                const summary = document.getElementById("mcp-inspector-summary");
                const bar = document.getElementById("mcp-inspector-server-bar");
                const tools = document.getElementById("mcp-inspector-tools-list");
                return {
                    stripText: strip ? strip.textContent.trim() : "",
                    stripRole: strip ? strip.getAttribute("role") : null,
                    summaryText: summary ? summary.textContent.trim() : "",
                    barHidden: bar ? bar.classList.contains("hidden") : true,
                    hasRetryBtn: Boolean(tools && tools.querySelector("button")),
                    loadingVisible: (strip ? strip.textContent : "").includes("Loading MCP servers..."),
                };
            }"""
        )
        self.assertFalse(offline_info["loadingVisible"])
        self.assertIn("Bridge offline", offline_info["stripText"])
        self.assertIsNone(offline_info["stripRole"])
        self.assertEqual(offline_info["summaryText"], "Bridge offline")
        self.assertTrue(offline_info["barHidden"])
        self.assertTrue(offline_info["hasRetryBtn"])

    def test_roving_tabindex_preserved_in_server_strip(self) -> None:
        self.page.focus('.mcp-server-pill[data-server="github"]')
        self.page.keyboard.press("ArrowRight")
        nav_info = self.page.evaluate(
            """() => {
                const active = document.activeElement;
                return {
                    role: active ? active.getAttribute("role") : "",
                    server: active && active.dataset ? active.dataset.server : "",
                    ariaSelected: active ? active.getAttribute("aria-selected") : "",
                };
            }"""
        )
        self.assertEqual(nav_info["role"], "tab")
        self.assertEqual(nav_info["server"], "postgres")
        self.assertEqual(nav_info["ariaSelected"], "true")


if __name__ == "__main__":
    unittest.main()
