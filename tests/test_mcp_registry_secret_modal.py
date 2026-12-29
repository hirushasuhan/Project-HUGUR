"""Automated Playwright browser tests for guided secret-setup modal on Verified MCP Registry installs (T185).

Verifies:
1. Clicking + Add MCP on secret-backed Verified Registry servers (github-mcp, firecrawl-web,
   tavily-search) opens #mcp-secret-modal in guided registry mode with zero console errors
   or ReferenceError, pre-filled server title, trust tier badge, command, guardrail pills,
   readonly vault reference, masked secret env var input with visibility toggle, and local
   vault storage notice.
2. Submitting an empty token shows an inline validation error (role="alert") and retains
   focus on #mcp-secret-value-input without invoking POST /api/mcp/save.
3. Bridge errors (HTTP 500/400) keep the modal open, preserve typed input, re-enable the
   submit button, render an inline recovery message with a working Retry button, and never
   log plaintext tokens to browser console output.
4. Submitting a valid token posts to POST /api/mcp/save with confirm: true, credential_ref,
   secret_value, secret_env_var, toolsets, read_only, and lockdown_mode; on success closes
   the modal, switches the registry card to Added, refreshes mcp.json with ${VAULT:...}
   (no plaintext secret), and shows the server in Live Server & Tool Inspector.
5. Reusing an already-stored vault reference shows the reuse checkbox and submits without
   requiring a new token while keeping the existing vaulted reference.
6. Keyboard accessibility: focus enters the secret input on open, Escape closes the modal
   and restores focus to the triggering + Add MCP button, and the standard Add Secret button
   still opens #mcp-secret-modal in vault mode with Placement controls intact.
7. XSS negative control: untrusted HTML in registry metadata or bridge error text renders
   literally via textContent without executing scripts.
"""

from __future__ import annotations

import json
import os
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


def _registry_catalog() -> list[dict]:
    return [
        {
            "id": "github-mcp-official",
            "name": "github-mcp",
            "title": "GitHub Official MCP Server",
            "source": "github/github-mcp-server",
            "github_url": "https://github.com/github/github-mcp-server",
            "github_stars": 34993,
            "transport": "stdio",
            "command": "github-mcp-server stdio",
            "toolsets": ["context", "repos", "issues", "pull_requests", "actions"],
            "supports_read_only": True,
            "supports_lockdown": True,
            "requires_secret_ref": "github_token",
            "secret_env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
            "trust_tier": "Official",
            "description": "Official GitHub MCP Server with Read-Only & Lockdown guardrails.",
        },
        {
            "id": "firecrawl-mcp",
            "name": "firecrawl-web",
            "title": "Firecrawl Web Context MCP",
            "source": "firecrawl/firecrawl-mcp-server",
            "github_url": "https://github.com/firecrawl/firecrawl-mcp-server",
            "github_stars": 7996,
            "transport": "stdio",
            "command": "npx -y firecrawl-mcp",
            "toolsets": ["scrape", "crawl", "extract"],
            "supports_read_only": True,
            "supports_lockdown": True,
            "requires_secret_ref": "firecrawl_api_key",
            "secret_env_var": "FIRECRAWL_API_KEY",
            "trust_tier": "Verified",
            "description": "Official Firecrawl MCP server for structured web crawling.",
        },
        {
            "id": "tavily-mcp",
            "name": "tavily-search",
            "title": "Tavily Real-Time Search MCP",
            "source": "tavily-ai/tavily-mcp",
            "github_url": "https://github.com/tavily-ai/tavily-mcp",
            "github_stars": 2512,
            "transport": "stdio",
            "command": "npx -y tavily-mcp@latest",
            "toolsets": ["search", "extract"],
            "supports_read_only": True,
            "supports_lockdown": True,
            "requires_secret_ref": "tavily_api_key",
            "secret_env_var": "TAVILY_API_KEY",
            "trust_tier": "Verified",
            "description": "Verified Tavily real-time web search MCP server.",
        },
    ]


class _RegistrySecretMockHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and stateful mock MCP bridge endpoints."""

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
                self._send_json(
                    {
                        "success": True,
                        "config": self.state["config"],
                        "vault_refs": sorted(self.state["vault_refs"]),
                        "servers": self.state["servers"],
                        "storage_mode": "local_file_permissions",
                        "storage_summary": "Stored locally in Local Secret Vault with owner-only permissions. Never written into mcp.json.",
                    }
                )
                return
            if path == "/api/mcp/tools":
                self._send_json({"success": True, "tools": self.state["tools"]})
                return
            if path == "/api/mcp/registry":
                self._send_json(
                    {
                        "success": True,
                        "synced_live": False,
                        "catalog": self.state["catalog"],
                    }
                )
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        if path == "/api/mcp/save":
            self.state["save_calls"].append(body)
            fail_count = self.state.get("save_fail_remaining", 0)
            if fail_count > 0:
                self.state["save_fail_remaining"] = fail_count - 1
                self._send_json(
                    {
                        "success": False,
                        "error": self.state.get(
                            "save_error_msg",
                            "Vault storage unavailable — bridge returned HTTP 500.",
                        ),
                    },
                    status=self.state.get("save_error_status", 500),
                )
                return

            name = str(body.get("name") or "").strip()
            cmd = str(body.get("command") or "").strip()
            cred_ref = str(body.get("credential_ref") or "").strip()
            secret_env_var = str(body.get("secret_env_var") or "").strip()
            secret_val = str(body.get("secret_value") or "").strip()
            if secret_val and cred_ref:
                self.state["vault_refs"].add(cred_ref)
                self.state["vault_values"][cred_ref] = secret_val

            tokens = cmd.split()
            srv_cfg: dict = {"command": tokens[0] if tokens else cmd}
            if len(tokens) > 1:
                srv_cfg["args"] = tokens[1:]
            if secret_env_var and cred_ref:
                srv_cfg["env"] = {secret_env_var: f"${{VAULT:{cred_ref}}}"}
            if body.get("read_only"):
                srv_cfg["readOnly"] = True
            if body.get("lockdown_mode"):
                srv_cfg["lockdownGuard"] = True

            self.state["config"]["mcpServers"][name] = srv_cfg
            self.state["servers"] = [
                s for s in self.state["servers"] if s.get("name") != name
            ] + [
                {
                    "name": name,
                    "transport": body.get("transport", "stdio"),
                    "command": cmd,
                    "enabled": True,
                    "read_only": bool(body.get("read_only", False)),
                    "lockdown_mode": bool(body.get("lockdown_mode", False)),
                    "credential_ref": cred_ref,
                    "secret_env_var": secret_env_var,
                    "has_vault_secret": bool(cred_ref in self.state["vault_refs"]),
                    "live_connected": False,
                    "tools_count": 0,
                }
            ]
            self._send_json({"success": True, "servers": self.state["servers"]})
            return
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is required for live Verified Registry secret modal tests",
)
class TestMcpRegistrySecretModal(unittest.TestCase):
    """End-to-end Playwright verification for guided secret-setup modal on registry installs."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright not installed")
        cls.state = cls._fresh_state()
        _RegistrySecretMockHandler.state = cls.state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _RegistrySecretMockHandler)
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
            "config": {"mcpServers": {}},
            "servers": [],
            "tools": [],
            "vault_refs": set(),
            "vault_values": {},
            "catalog": _registry_catalog(),
            "save_calls": [],
            "save_fail_remaining": 0,
            "save_error_status": 500,
            "save_error_msg": "Vault storage unavailable — bridge returned HTTP 500.",
        }

    def setUp(self) -> None:
        self.state.clear()
        self.state.update(self._fresh_state())
        self.context = self.browser.new_context(
            viewport={"width": 1360, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.console_messages: list[str] = []
        self.page_errors: list[str] = []
        self.page.on("console", lambda m: self.console_messages.append(m.text))
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))

    def tearDown(self) -> None:
        self.context.close()

    def _open_plugins_registry(self) -> None:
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
        self.page.click('button.nav-item[data-tab="skills"]')
        self.page.wait_for_selector("#view-skills.active", timeout=10000)
        self.page.wait_for_selector(
            "#mcp-verified-registry-grid .mcp-registry-card", timeout=10000
        )

    def _click_registry_add(self, title_substring: str) -> None:
        card = self.page.locator(
            "#mcp-verified-registry-grid .mcp-registry-card"
        ).filter(has_text=title_substring)
        card.locator(".btn-install-mcp-reg").click()
        self.page.wait_for_selector("#mcp-secret-modal:not(.hidden)", timeout=5000)

    def test_all_three_secret_backed_registry_cards_open_modal_without_errors(
        self,
    ) -> None:
        self._open_plugins_registry()

        expected_items = [
            (
                "GitHub Official MCP Server",
                "Official",
                "github-mcp-server stdio",
                "github_token",
                "GITHUB_PERSONAL_ACCESS_TOKEN",
            ),
            (
                "Firecrawl Web Context MCP",
                "Verified",
                "npx -y firecrawl-mcp",
                "firecrawl_api_key",
                "FIRECRAWL_API_KEY",
            ),
            (
                "Tavily Real-Time Search MCP",
                "Verified",
                "npx -y tavily-mcp@latest",
                "tavily_api_key",
                "TAVILY_API_KEY",
            ),
        ]

        for title, tier, cmd, ref_name, env_var in expected_items:
            self._click_registry_add(title)
            self.assertEqual(
                self.page.locator("#mcp-secret-modal-title").text_content(),
                f"Connect {title}",
            )
            self.assertEqual(
                self.page.locator("#mcp-secret-modal-tier").text_content(),
                tier,
            )
            self.assertEqual(
                self.page.locator("#mcp-secret-server-cmd").text_content(),
                cmd,
            )
            pills_text = (
                self.page.locator("#mcp-secret-guardrail-pills").text_content() or ""
            )
            self.assertIn("Read-Only", pills_text)
            self.assertIn("Lockdown Guard", pills_text)
            self.assertEqual(
                self.page.locator("#mcp-secret-ref-input").input_value(),
                ref_name,
            )
            self.assertTrue(
                self.page.locator("#mcp-secret-ref-input").evaluate("el => el.readOnly")
            )
            self.assertEqual(
                self.page.locator("#mcp-secret-placeholder-code").text_content(),
                f"${{VAULT:{ref_name}}}",
            )
            self.assertEqual(
                self.page.locator("#mcp-secret-value-label").text_content(),
                env_var,
            )
            self.assertEqual(
                self.page.locator("#mcp-secret-value-input").get_attribute("type"),
                "password",
            )
            self.assertTrue(
                self.page.locator("#mcp-secret-placement-field").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )
            self.assertEqual(
                self.page.locator("#btn-save-mcp-secret-modal").text_content(),
                "Vault & Add Server",
            )

            # Visibility toggle masks/unmasks cleanly
            self.page.click("#btn-toggle-mcp-secret-visibility")
            self.assertEqual(
                self.page.locator("#mcp-secret-value-input").get_attribute("type"),
                "text",
            )
            self.page.click("#btn-toggle-mcp-secret-visibility")
            self.assertEqual(
                self.page.locator("#mcp-secret-value-input").get_attribute("type"),
                "password",
            )

            # Escape closes modal and returns focus to triggering + Add MCP button
            self.page.keyboard.press("Escape")
            self.page.wait_for_selector(
                "#mcp-secret-modal.hidden", state="hidden", timeout=5000
            )
            focused_has_install = self.page.evaluate(
                "() => document.activeElement && document.activeElement.classList.contains('btn-install-mcp-reg')"
            )
            self.assertTrue(focused_has_install)

        self.assertEqual(self.page_errors, [])

    def test_empty_token_validation_bridge_error_retry_and_successful_install(
        self,
    ) -> None:
        self.state["save_fail_remaining"] = 1
        self.state["save_error_status"] = 500
        self.state["save_error_msg"] = "Bridge vault write failed (HTTP 500)."
        fake_token = "".join(["ghp_", "TestToken", "9876543210abcd"])

        self._open_plugins_registry()
        self._click_registry_add("GitHub Official MCP Server")

        # Focus moves into secret input on open
        self.page.wait_for_function(
            "() => document.activeElement && document.activeElement.id === 'mcp-secret-value-input'",
            timeout=3000,
        )

        # 1. Submitting empty token shows inline validation error and keeps focus on input
        self.page.click("#btn-save-mcp-secret-modal")
        err_box = self.page.locator("#mcp-secret-modal-error")
        self.assertFalse(err_box.evaluate("el => el.classList.contains('hidden')"))
        self.assertIn("GITHUB_PERSONAL_ACCESS_TOKEN", err_box.text_content() or "")
        self.assertEqual(len(self.state["save_calls"]), 0)
        self.assertEqual(
            self.page.evaluate(
                "() => document.activeElement && document.activeElement.id"
            ),
            "mcp-secret-value-input",
        )

        # 2. Fill token -> first submit hits HTTP 500 -> inline error + Retry action + input preserved
        self.page.fill("#mcp-secret-value-input", fake_token)
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_selector("#btn-retry-mcp-secret-modal", timeout=5000)
        self.assertIn("HTTP 500", err_box.text_content() or "")
        self.assertEqual(
            self.page.locator("#mcp-secret-value-input").input_value(),
            fake_token,
        )
        self.assertFalse(self.page.locator("#btn-save-mcp-secret-modal").is_disabled())

        # 3. Click Retry -> succeeds, closes modal, marks card Added, updates mcp.json & inspector
        self.page.click("#btn-retry-mcp-secret-modal")
        self.page.wait_for_selector(
            "#mcp-secret-modal.hidden", state="hidden", timeout=5000
        )

        self.assertEqual(len(self.state["save_calls"]), 2)
        payload = self.state["save_calls"][-1]
        self.assertEqual(payload["name"], "github-mcp")
        self.assertEqual(payload["credential_ref"], "github_token")
        self.assertEqual(payload["secret_value"], fake_token)
        self.assertEqual(payload["secret_env_var"], "GITHUB_PERSONAL_ACCESS_TOKEN")
        self.assertEqual(payload["read_only"], True)
        self.assertEqual(payload["lockdown_mode"], True)
        self.assertEqual(payload["confirm"], True)
        self.assertEqual(
            payload["toolsets"],
            ["context", "repos", "issues", "pull_requests", "actions"],
        )

        # Registry card switches to Added ✓
        gh_card = self.page.locator(
            "#mcp-verified-registry-grid .mcp-registry-card"
        ).filter(has_text="GitHub Official MCP Server")
        self.assertIn(
            "Added", gh_card.locator(".btn-install-mcp-reg").text_content() or ""
        )
        self.assertTrue(gh_card.locator(".btn-install-mcp-reg").is_disabled())

        # mcp.json contains ${VAULT:github_token} and NEVER the plaintext secret
        editor_val = self.page.locator("#mcp-json-editor").input_value()
        self.assertIn("${VAULT:github_token}", editor_val)
        self.assertNotIn(fake_token, editor_val)

        # Live Server & Tool Inspector shows github-mcp
        inspector_text = (
            self.page.locator("#mcp-inspector-server-strip").text_content() or ""
        )
        self.assertIn("github-mcp", inspector_text)

        # Plaintext token must never appear in console logs
        joined_logs = "\n".join(self.console_messages + self.page_errors)
        self.assertNotIn(fake_token, joined_logs)
        self.assertEqual(self.page_errors, [])

    def test_existing_vault_ref_reuse_and_vault_mode_non_regression(self) -> None:
        self.state["vault_refs"].add("github_token")
        self._open_plugins_registry()
        self._click_registry_add("GitHub Official MCP Server")

        # Reuse checkbox is visible and checked by default when vault_refs contains github_token
        reuse_row = self.page.locator("#mcp-secret-reuse-row")
        self.assertFalse(reuse_row.evaluate("el => el.classList.contains('hidden')"))
        self.assertTrue(self.page.locator("#mcp-secret-reuse-existing").is_checked())

        # Submitting with empty token succeeds and reuses existing ref (secret_value == "")
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_selector(
            "#mcp-secret-modal.hidden", state="hidden", timeout=5000
        )
        self.assertEqual(len(self.state["save_calls"]), 1)
        self.assertEqual(self.state["save_calls"][0]["credential_ref"], "github_token")
        self.assertEqual(self.state["save_calls"][0]["secret_value"], "")
        self.assertEqual(self.state["save_calls"][0]["confirm"], True)

        # Standard "Add Secret" button in mcp.json still opens modal in vault mode with Placement visible
        self.page.click("#btn-mcp-vault-secret")
        self.page.wait_for_selector("#mcp-secret-modal:not(.hidden)", timeout=5000)
        self.assertEqual(
            self.page.locator("#mcp-secret-modal-title").text_content(),
            "Add Secret to Local Vault",
        )
        self.assertFalse(
            self.page.locator("#mcp-secret-placement-field").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertTrue(
            self.page.locator("#mcp-secret-server-summary").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertFalse(
            self.page.locator("#mcp-secret-ref-input").evaluate("el => el.readOnly")
        )
        self.assertEqual(self.page_errors, [])

    def test_xss_negative_control_in_registry_metadata_and_bridge_error(self) -> None:
        self.state["catalog"][0]["title"] = (
            '<img src=x onerror="window.__xssHit=1">GitHub'
        )
        self.state["save_fail_remaining"] = 1
        self.state["save_error_msg"] = "<script>window.__xssHit=2</script>Bridge error"
        self._open_plugins_registry()
        self._click_registry_add("GitHub")

        self.page.fill("#mcp-secret-value-input", "sample-val-only")
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_selector("#btn-retry-mcp-secret-modal", timeout=5000)

        xss_hit = self.page.evaluate("() => Boolean(window.__xssHit)")
        self.assertFalse(xss_hit)
        self.assertIn(
            "<script>",
            self.page.locator("#mcp-secret-modal-error").text_content() or "",
        )
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
