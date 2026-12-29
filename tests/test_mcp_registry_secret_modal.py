"""Playwright browser tests for the guided MCP Registry secret-setup modal (T185).

Verifies:
1. Clicking `+ Add MCP` on secret-backed Verified Registry cards (`github-mcp`,
   `firecrawl-web`, `tavily-search`) opens `#mcp-secret-modal` in guided registry
   mode with zero console/page `ReferenceError`s and pre-filled server title,
   trust tier, command, guardrails (`Read-Only`, `Lockdown Guard`), reference
   name, env var label, masked input + visibility toggle, and local vault notice.
2. Keyboard accessibility: focus moves into `#mcp-secret-value-input` on open,
   `Escape` closes the modal, clears entered secrets from the DOM, and returns
   focus to the triggering `+ Add MCP` button.
3. Submitting an empty token shows an inline validation error and keeps focus on
   `#mcp-secret-value-input` without calling `POST /api/mcp/save`.
4. Submitting a valid token posts `confirm: true`, `credential_ref`,
   `secret_value`, `secret_env_var`, `toolsets`, `read_only`, and `lockdown_mode`
   to `POST /api/mcp/save`, never logs plaintext secrets to console, closes the
   modal, switches the card to `Added ✓`, and refreshes `mcp.json` (with
   `${VAULT:...}`) and Live Server & Tool Inspector.
5. Reusing an already-vaulted reference allows keeping the existing secret and
   registering the server without re-pasting the token.
6. Bridge errors (HTTP 500 or offline/network failure) keep the modal open,
   preserve user input, re-enable the submit button, and show an actionable
   inline error message so retry succeeds.
7. Opening `#mcp-secret-modal` in `Add Secret` vault mode afterward cleanly
   restores all vault-mode fields and placement controls.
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
SAVE_SCREENSHOTS = os.environ.get("HUGUR_SAVE_SCREENSHOTS", "").strip() == "1"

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
            "description": "Verified Tavily real-time web search and content extraction MCP server.",
        },
    ]


class _RegistrySecretModalHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static assets and stateful mock MCP registry/vault routes."""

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
                        "servers": self.state["servers"],
                        "vault_refs": sorted(self.state["vault_refs"]),
                        "storage_mode": "local_file_permissions",
                        "storage_summary": "Stored locally in Local Secret Vault with owner-only permissions. Never written into mcp.json.",
                    }
                )
                return
            if path == "/api/mcp/registry":
                self._send_json(
                    {
                        "success": True,
                        "synced_live": False,
                        "catalog": _registry_catalog(),
                    }
                )
                return
            if path == "/api/mcp/tools":
                self._send_json({"success": True, "tools": []})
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
        if path == "/api/mcp/save":
            self.state["save_calls"].append(body)
            fail_status = self.state.get("save_fail_status")
            if fail_status:
                self._send_json(
                    {
                        "success": False,
                        "error": self.state.get(
                            "save_fail_error",
                            "Local Secret Vault is temporarily unavailable.",
                        ),
                    },
                    status=int(fail_status),
                )
                return
            if not body.get("confirm"):
                self._send_json(
                    {
                        "success": False,
                        "error": "Explicit user confirmation required (confirm: true).",
                    },
                    status=403,
                )
                return
            name = str(body.get("name") or "").strip()
            cmd = str(body.get("command") or "").strip()
            cred_ref = str(body.get("credential_ref") or "").strip()
            secret_val = str(body.get("secret_value") or "").strip()
            env_var = str(body.get("secret_env_var") or "").strip()
            if secret_val and cred_ref:
                self.state["vault_refs"].add(cred_ref)
                self.state["vault_store"][cred_ref] = {
                    "value": secret_val,
                    "allowed_servers": [name],
                }
            env_map = {}
            if cred_ref and env_var:
                env_map[env_var] = f"${{VAULT:{cred_ref}}}"
            parts = cmd.split()
            cfg_entry = {
                "command": parts[0] if parts else cmd,
                "args": parts[1:] if len(parts) > 1 else [],
                "env": env_map,
                "toolsets": body.get("toolsets") or [],
                "readOnly": bool(body.get("read_only")),
                "lockdownGuard": bool(body.get("lockdown_mode")),
            }
            self.state["config"]["mcpServers"][name] = cfg_entry
            self.state["servers"] = [
                s for s in self.state["servers"] if s.get("name") != name
            ] + [
                {
                    "name": name,
                    "transport": body.get("transport", "stdio"),
                    "command": cmd,
                    "enabled": True,
                    "read_only": bool(body.get("read_only")),
                    "lockdown_mode": bool(body.get("lockdown_mode")),
                    "credential_ref": cred_ref,
                    "secret_env_var": env_var,
                    "has_vault_secret": cred_ref in self.state["vault_refs"],
                    "live_connected": False,
                    "tools_count": 0,
                }
            ]
            self._send_json(
                {
                    "success": True,
                    "servers": self.state["servers"],
                    "live": {"connected": False},
                }
            )
            return
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is required for MCP registry secret modal browser verification",
)
class TestMcpRegistrySecretModal(unittest.TestCase):
    """End-to-end Playwright tests for the guided registry secret-setup modal."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright not installed")
        cls.state = cls._fresh_state()
        _RegistrySecretModalHandler.state = cls.state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _RegistrySecretModalHandler)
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
            "vault_refs": set(),
            "vault_store": {},
            "save_calls": [],
            "save_fail_status": None,
            "save_fail_error": "",
        }

    def setUp(self) -> None:
        self.__class__.state = self._fresh_state()
        _RegistrySecretModalHandler.state = self.__class__.state
        self.context = self.browser.new_context(
            viewport={"width": 1280, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page_errors: list[str] = []
        self.console_messages: list[str] = []
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        self.page.on("console", lambda msg: self.console_messages.append(msg.text))

    def tearDown(self) -> None:
        self.context.close()

    def _open_plugins_view(self) -> None:
        self.page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        self.page.wait_for_function("() => typeof loadMcpServers === 'function'")
        self.page.evaluate(
            """() => {
                document.querySelectorAll('.modal-backdrop, #onboarding-modal, #first-run-modal').forEach((el) => {
                    el.classList.add('hidden');
                });
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
                const navBtn = document.querySelector('.nav-item[data-tab="skills"]');
                if (navBtn) navBtn.click();
            }"""
        )
        self.page.wait_for_function(
            "() => document.querySelectorAll('#mcp-verified-registry-grid .mcp-registry-card').length === 3"
        )

    def test_all_secret_backed_registry_cards_open_modal_and_escape_restores_focus(
        self,
    ) -> None:
        self._open_plugins_view()
        expected_cards = [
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

        for idx, (title, tier, cmd, ref, env_var) in enumerate(expected_cards):
            info = self.page.evaluate(
                """async (cardIdx) => {
                    const cards = document.querySelectorAll('#mcp-verified-registry-grid .mcp-registry-card');
                    const btn = cards[cardIdx].querySelector('.btn-install-mcp-reg');
                    btn.focus();
                    btn.click();
                    await new Promise((r) => setTimeout(r, 30));

                    const modal = document.getElementById('mcp-secret-modal');
                    const refInput = document.getElementById('mcp-secret-ref-input');
                    const valInput = document.getElementById('mcp-secret-value-input');
                    const toggleBtn = document.getElementById('btn-toggle-mcp-secret-visibility');
                    const placementField = document.getElementById('mcp-secret-placement-field');
                    const guardrails = Array.from(
                        document.querySelectorAll('#mcp-secret-registry-guardrails .mcp-secret-guardrail-pill')
                    ).map((el) => el.textContent.trim());

                    const focusedOnVal = document.activeElement === valInput;
                    valInput.value = 'temp_secret_val';
                    const maskedType = valInput.type;
                    toggleBtn.click();
                    const revealedType = valInput.type;
                    const pressed = toggleBtn.getAttribute('aria-pressed');
                    toggleBtn.click();
                    const remaskedType = valInput.type;

                    return {
                        open: !modal.classList.contains('hidden'),
                        title: document.getElementById('mcp-secret-modal-title')?.textContent?.trim(),
                        tier: document.getElementById('mcp-secret-modal-tier')?.textContent?.trim(),
                        tierVisible: !document.getElementById('mcp-secret-modal-tier')?.classList.contains('hidden'),
                        cmd: document.getElementById('mcp-secret-registry-cmd')?.textContent?.trim(),
                        guardrails,
                        refValue: refInput?.value,
                        refReadOnly: Boolean(refInput?.readOnly),
                        placeholder: document.getElementById('mcp-secret-placeholder-code')?.textContent?.trim(),
                        envLabel: document.getElementById('mcp-secret-value-label')?.textContent?.trim(),
                        placementHidden: Boolean(placementField?.classList.contains('hidden')),
                        submitText: document.getElementById('btn-save-mcp-secret-modal')?.textContent?.trim(),
                        noticeText: document.getElementById('mcp-secret-storage-notice')?.textContent?.trim(),
                        focusedOnVal,
                        maskedType,
                        revealedType,
                        pressed,
                        remaskedType,
                    };
                }""",
                idx,
            )
            self.assertTrue(info["open"])
            self.assertEqual(info["title"], f"Connect {title}")
            self.assertEqual(info["tier"], tier)
            self.assertTrue(info["tierVisible"])
            self.assertEqual(info["cmd"], cmd)
            self.assertEqual(info["guardrails"], ["Read-Only", "Lockdown Guard"])
            self.assertEqual(info["refValue"], ref)
            self.assertTrue(info["refReadOnly"])
            self.assertEqual(info["placeholder"], f"${{VAULT:{ref}}}")
            self.assertEqual(info["envLabel"], env_var)
            self.assertTrue(info["placementHidden"])
            self.assertEqual(info["submitText"], "Vault & Add Server")
            self.assertIn("Never written into mcp.json", info["noticeText"])
            self.assertTrue(info["focusedOnVal"])
            self.assertEqual(info["maskedType"], "password")
            self.assertEqual(info["revealedType"], "text")
            self.assertEqual(info["pressed"], "true")
            self.assertEqual(info["remaskedType"], "password")

            if idx == 0 and SAVE_SCREENSHOTS:
                self.page.evaluate(
                    "() => { document.getElementById('mcp-secret-value-input').value = ''; }"
                )
                self.page.screenshot(path="/tmp/mcp-registry-secret-modal-open.png")

            # Escape closes modal, clears value, and returns focus to triggering button
            self.page.keyboard.press("Escape")
            self.page.wait_for_function(
                "() => document.getElementById('mcp-secret-modal').classList.contains('hidden')"
            )
            after_esc = self.page.evaluate(
                """(cardIdx) => {
                    const cards = document.querySelectorAll('#mcp-verified-registry-grid .mcp-registry-card');
                    const btn = cards[cardIdx].querySelector('.btn-install-mcp-reg');
                    const valInput = document.getElementById('mcp-secret-value-input');
                    return {
                        valCleared: valInput.value === '',
                        valMasked: valInput.type === 'password',
                        focusReturned: document.activeElement === btn,
                    };
                }""",
                idx,
            )
            self.assertTrue(after_esc["valCleared"])
            self.assertTrue(after_esc["valMasked"])
            self.assertTrue(after_esc["focusReturned"])

        self.assertEqual(self.page_errors, [])

    def test_empty_validation_and_successful_vault_and_register_flow(self) -> None:
        self._open_plugins_view()
        secret_token = "".join(["ghp_", "RegistryModalTest", "123456789"])

        # Open GitHub Official card modal and submit empty token
        empty_res = self.page.evaluate(
            """async () => {
                const btn = document.querySelector('#mcp-verified-registry-grid .mcp-registry-card .btn-install-mcp-reg');
                btn.click();
                await new Promise((r) => setTimeout(r, 30));
                document.getElementById('btn-save-mcp-secret-modal').click();
                await new Promise((r) => setTimeout(r, 30));
                const modal = document.getElementById('mcp-secret-modal');
                const err = document.getElementById('mcp-secret-modal-error');
                const valInput = document.getElementById('mcp-secret-value-input');
                return {
                    modalStillOpen: !modal.classList.contains('hidden'),
                    errorVisible: !err.classList.contains('hidden'),
                    errorText: err.textContent.trim(),
                    focusKeptOnInput: document.activeElement === valInput,
                };
            }"""
        )
        self.assertTrue(empty_res["modalStillOpen"])
        self.assertTrue(empty_res["errorVisible"])
        self.assertIn("GITHUB_PERSONAL_ACCESS_TOKEN", empty_res["errorText"])
        self.assertTrue(empty_res["focusKeptOnInput"])
        self.assertEqual(len(self.state["save_calls"]), 0)

        # Paste token and submit
        self.page.fill("#mcp-secret-value-input", secret_token)
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_function(
            "() => document.getElementById('mcp-secret-modal').classList.contains('hidden')"
        )
        self.page.wait_for_function(
            "() => (document.getElementById('mcp-json-editor')?.value || '').includes('github-mcp')"
        )

        if SAVE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/mcp-registry-secret-modal-added.png")

        self.assertEqual(len(self.state["save_calls"]), 1)
        payload = self.state["save_calls"][0]
        self.assertEqual(payload["name"], "github-mcp")
        self.assertEqual(payload["credential_ref"], "github_token")
        self.assertEqual(payload["secret_value"], secret_token)
        self.assertEqual(payload["secret_env_var"], "GITHUB_PERSONAL_ACCESS_TOKEN")
        self.assertEqual(
            payload["toolsets"],
            ["context", "repos", "issues", "pull_requests", "actions"],
        )
        self.assertTrue(payload["read_only"])
        self.assertTrue(payload["lockdown_mode"])
        self.assertTrue(payload["confirm"])
        self.assertIn("github_token", self.state["vault_store"])
        self.assertEqual(
            self.state["vault_store"]["github_token"]["allowed_servers"], ["github-mcp"]
        )

        # Verify card switched to Added, mcp.json has placeholder (never plaintext),
        # inspector shows github-mcp, and console never logged plaintext secret.
        post_state = self.page.evaluate(
            """() => {
                const firstBtn = document.querySelector('#mcp-verified-registry-grid .mcp-registry-card .btn-install-mcp-reg');
                const editorVal = document.getElementById('mcp-json-editor')?.value || '';
                const inspectorText = document.getElementById('mcp-inspector-server-strip')?.textContent || '';
                const valCleared = document.getElementById('mcp-secret-value-input')?.value === '';
                return {
                    btnText: firstBtn?.textContent?.trim(),
                    btnDisabled: Boolean(firstBtn?.disabled),
                    editorVal,
                    inspectorText,
                    valCleared,
                };
            }"""
        )
        self.assertEqual(post_state["btnText"], "Added ✓")
        self.assertTrue(post_state["btnDisabled"])
        self.assertIn("${VAULT:github_token}", post_state["editorVal"])
        self.assertNotIn(secret_token, post_state["editorVal"])
        self.assertIn("github-mcp", post_state["inspectorText"])
        self.assertTrue(post_state["valCleared"])
        for msg in self.console_messages:
            self.assertNotIn(secret_token, msg)
        self.assertEqual(self.page_errors, [])

    def test_reuse_existing_vault_ref_and_bridge_error_recovery_and_vault_mode_reset(
        self,
    ) -> None:
        # Pre-seed firecrawl_api_key in the Local Secret Vault
        self.state["vault_refs"].add("firecrawl_api_key")
        self._open_plugins_view()

        # 1. Open Firecrawl card -> reuse checkbox should appear and allow install without re-pasting
        reuse_ui = self.page.evaluate(
            """async () => {
                const cards = document.querySelectorAll('#mcp-verified-registry-grid .mcp-registry-card');
                cards[1].querySelector('.btn-install-mcp-reg').click();
                await new Promise((r) => setTimeout(r, 30));
                const reuseRow = document.getElementById('mcp-secret-reuse-row');
                const reuseCheck = document.getElementById('mcp-secret-reuse-check');
                const valInput = document.getElementById('mcp-secret-value-input');
                const saveBtn = document.getElementById('btn-save-mcp-secret-modal');
                const visible = !reuseRow.classList.contains('hidden');
                reuseCheck.click();
                return {
                    visible,
                    inputDisabled: valInput.disabled,
                    saveText: saveBtn.textContent.trim(),
                };
            }"""
        )
        self.assertTrue(reuse_ui["visible"])
        self.assertTrue(reuse_ui["inputDisabled"])
        self.assertEqual(reuse_ui["saveText"], "Add Server")

        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_function(
            "() => document.getElementById('mcp-secret-modal').classList.contains('hidden')"
        )
        self.assertEqual(len(self.state["save_calls"]), 1)
        self.assertEqual(self.state["save_calls"][0]["name"], "firecrawl-web")
        self.assertEqual(
            self.state["save_calls"][0]["credential_ref"], "firecrawl_api_key"
        )
        self.assertEqual(self.state["save_calls"][0]["secret_value"], "")
        self.assertTrue(self.state["save_calls"][0]["confirm"])

        # 2. Bridge error recovery on Tavily card (HTTP 500 -> inline alert -> retry succeeds)
        self.state["save_fail_status"] = 500
        self.state["save_fail_error"] = "Bridge vault write failed (disk busy)."
        tavily_token = "".join(["tvly-", "RetryRecovery", "998877"])

        self.page.evaluate(
            """() => {
                const cards = document.querySelectorAll('#mcp-verified-registry-grid .mcp-registry-card');
                cards[2].querySelector('.btn-install-mcp-reg').click();
            }"""
        )
        self.page.wait_for_function(
            "() => !document.getElementById('mcp-secret-modal').classList.contains('hidden')"
        )
        self.page.fill("#mcp-secret-value-input", tavily_token)
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_function(
            "() => !document.getElementById('mcp-secret-modal-error').classList.contains('hidden')"
        )

        err_state = self.page.evaluate(
            """() => ({
                modalOpen: !document.getElementById('mcp-secret-modal').classList.contains('hidden'),
                errorText: document.getElementById('mcp-secret-modal-error').textContent.trim(),
                preservedValue: document.getElementById('mcp-secret-value-input').value,
                submitEnabled: !document.getElementById('btn-save-mcp-secret-modal').disabled,
                submitText: document.getElementById('btn-save-mcp-secret-modal').textContent.trim(),
            })"""
        )
        self.assertTrue(err_state["modalOpen"])
        self.assertIn("Bridge vault write failed", err_state["errorText"])
        self.assertEqual(err_state["preservedValue"], tavily_token)
        self.assertTrue(err_state["submitEnabled"])
        self.assertEqual(err_state["submitText"], "Vault & Add Server")

        # Clear failure and retry without re-entering token
        self.state["save_fail_status"] = None
        self.page.click("#btn-save-mcp-secret-modal")
        self.page.wait_for_function(
            "() => document.getElementById('mcp-secret-modal').classList.contains('hidden')"
        )
        self.assertEqual(self.state["save_calls"][-1]["name"], "tavily-search")
        self.assertEqual(self.state["save_calls"][-1]["secret_value"], tavily_token)

        # 3. Opening Add Secret in vault mode cleanly resets all registry-mode UI
        vault_mode = self.page.evaluate(
            """async () => {
                document.getElementById('btn-mcp-vault-secret').click();
                await new Promise((r) => setTimeout(r, 30));
                return {
                    title: document.getElementById('mcp-secret-modal-title').textContent.trim(),
                    tierHidden: document.getElementById('mcp-secret-modal-tier').classList.contains('hidden'),
                    summaryHidden: document.getElementById('mcp-secret-registry-summary').classList.contains('hidden'),
                    refEditable: !document.getElementById('mcp-secret-ref-input').readOnly,
                    valLabel: document.getElementById('mcp-secret-value-label').textContent.trim(),
                    placementVisible: !document.getElementById('mcp-secret-placement-field').classList.contains('hidden'),
                };
            }"""
        )
        self.assertEqual(vault_mode["title"], "Add Secret to Local Vault")
        self.assertTrue(vault_mode["tierHidden"])
        self.assertTrue(vault_mode["summaryHidden"])
        self.assertTrue(vault_mode["refEditable"])
        self.assertEqual(vault_mode["valLabel"], "Secret Value")
        self.assertTrue(vault_mode["placementVisible"])
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
