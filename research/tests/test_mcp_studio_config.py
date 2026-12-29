"""Unit & bridge API tests for the Unified mcp.json Editor, ${VAULT:<ref>} resolution,
read-only pre-save probing, diff-based selective reconnection, and tool schema inspector.
"""

from __future__ import annotations

import http.client
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401
import credential_store
import mcp_client
import mcp_hub
from capabilities import Risk

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class _FakeInspectorTransport(mcp_client.MCPTransport):
    """In-process deterministic MCPTransport returning rich tool schemas."""

    def __init__(self, tools=None):
        self.closed = False
        self._tools = tools or [
            {
                "name": "fetch_firecrawl_scrape",
                "description": "Scrape a single webpage URL and extract clean markdown or structured metadata.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "formats": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["url"],
                },
                "annotations": {"readOnlyHint": True},
            },
            {
                "name": "get_firecrawl_crawl",
                "description": "Crawl a website recursively with bounded depth.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["url"],
                },
                "annotations": {"readOnlyHint": True},
            },
        ]

    def send_request(self, method: str, params=None):
        if method == "initialize":
            return {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
        if method == "tools/list":
            return {"tools": list(self._tools)}
        if method == "resources/list":
            return {"resources": []}
        if method == "prompts/list":
            return {"prompts": []}
        return {}

    def close(self) -> None:
        self.closed = True


class TestMCPJsonConversionAndVaultResolution(unittest.TestCase):
    """Tests canonical mcp.json conversion, secret rejection, diffing, and ${VAULT:<ref>} injection."""

    def test_legacy_list_roundtrip_to_canonical_mcp_json(self):
        legacy = [
            {
                "name": "github-mcp",
                "command": "github-mcp-server stdio",
                "transport": "stdio",
                "description": "GitHub Official",
                "toolsets": ["repos", "issues"],
                "read_only": True,
                "lockdown_mode": True,
                "credential_ref": "github_token",
                "secret_env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
                "enabled": True,
            },
            {
                "name": "remote-sse",
                "command": "https://mcp.deepwiki.com/mcp",
                "transport": "sse",
                "description": "DeepWiki SSE",
                "credential_ref": "deepwiki_key",
                "enabled": False,
            },
        ]
        canonical = mcp_hub.servers_list_to_mcp_json(legacy)
        self.assertIn("mcpServers", canonical)
        gh = canonical["mcpServers"]["github-mcp"]
        self.assertEqual(gh["command"], "github-mcp-server")
        self.assertEqual(gh["args"], ["stdio"])
        self.assertEqual(
            gh["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"], "${VAULT:github_token}"
        )
        self.assertTrue(gh["readOnly"])
        self.assertTrue(gh["lockdownGuard"])

        rem = canonical["mcpServers"]["remote-sse"]
        self.assertEqual(rem["url"], "https://mcp.deepwiki.com/mcp")
        self.assertEqual(
            rem["headers"]["Authorization"], "Bearer ${VAULT:deepwiki_key}"
        )
        self.assertTrue(rem["disabled"])

        roundtripped = mcp_hub.mcp_json_to_servers_list(canonical, allow_unpinned=True)
        by_name = {s["name"]: s for s in roundtripped}
        self.assertEqual(by_name["github-mcp"]["credential_ref"], "github_token")
        self.assertEqual(
            by_name["github-mcp"]["secret_env_var"], "GITHUB_PERSONAL_ACCESS_TOKEN"
        )
        self.assertTrue(by_name["github-mcp"]["read_only"])
        self.assertFalse(by_name["remote-sse"]["enabled"])
        self.assertEqual(by_name["remote-sse"]["credential_ref"], "deepwiki_key")

    def test_negative_control_rejects_raw_secret_in_env_and_headers(self):
        fake_key = "fc-" + "secretValue" + "9876543210"
        cfg_env = {
            "mcpServers": {
                "firecrawl-web": {
                    "command": "npx",
                    "args": ["-y", "firecrawl-mcp"],
                    "env": {"FIRECRAWL_API_KEY": fake_key},
                }
            }
        }
        findings = mcp_hub.detect_plaintext_secrets_in_mcp_config(cfg_env)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["key"], "FIRECRAWL_API_KEY")
        with self.assertRaises(ValueError):
            mcp_hub.mcp_json_to_servers_list(cfg_env, allow_unpinned=True)

        fake_pat = "ghp_" + "A" * 36
        cfg_hdr = {
            "mcpServers": {
                "remote-api": {
                    "url": "https://example.com/mcp",
                    "headers": {"Authorization": f"Bearer {fake_pat}"},
                }
            }
        }
        hdr_findings = mcp_hub.detect_plaintext_secrets_in_mcp_config(cfg_hdr)
        self.assertEqual(len(hdr_findings), 1)
        with self.assertRaises(ValueError):
            mcp_hub.mcp_json_to_servers_list(cfg_hdr, allow_unpinned=True)

    def test_negative_control_rejects_shell_command_and_ssrf_url(self):
        bad_cmd = {
            "mcpServers": {
                "bad-shell": {"command": "bash", "args": ["-c", "echo pwned"]}
            }
        }
        with self.assertRaises(ValueError):
            mcp_hub.mcp_json_to_servers_list(bad_cmd, allow_unpinned=True)

        bad_url = {
            "mcpServers": {
                "bad-ssrf": {"url": "http://169.254.169.254/latest/meta-data/"}
            }
        }
        with self.assertRaises(Exception):
            mcp_hub.mcp_json_to_servers_list(bad_url, allow_unpinned=True)

        bad_chain = {
            "mcpServers": {
                "bad-chain": {
                    "command": "npx",
                    "args": ["-y", "firecrawl-mcp", "&&", "whoami"],
                }
            }
        }
        with self.assertRaises(ValueError):
            mcp_hub.mcp_json_to_servers_list(bad_chain, allow_unpinned=True)

        bad_scheme = {
            "mcpServers": {
                "bad-file-url": {"url": "file:///etc/passwd"},
            }
        }
        with self.assertRaises(Exception):
            mcp_hub.mcp_json_to_servers_list(bad_scheme, allow_unpinned=True)

        # Positive control: Cursor/Windsurf/LM Studio serverUrl & httpUrl aliases
        alias_cfg = {
            "mcpServers": {
                "cursor-remote": {
                    "serverUrl": "https://1.1.1.1/mcp",
                    "type": "streamable-http",
                },
                "lmstudio-remote": {
                    "httpUrl": "https://1.1.1.1/sse",
                },
            }
        }
        alias_servers = {
            s["name"]: s
            for s in mcp_hub.mcp_json_to_servers_list(alias_cfg, allow_unpinned=True)
        }
        self.assertEqual(alias_servers["cursor-remote"]["transport"], "streamable_http")
        self.assertEqual(
            alias_servers["cursor-remote"]["command"], "https://1.1.1.1/mcp"
        )
        self.assertEqual(alias_servers["lmstudio-remote"]["transport"], "sse")
        self.assertEqual(
            alias_servers["lmstudio-remote"]["command"], "https://1.1.1.1/sse"
        )

    def test_vault_placeholders_resolved_after_build_safe_mcp_env(self):
        with tempfile.TemporaryDirectory() as td:
            vault = mcp_hub.MCPVaultManager(vault_path=Path(td) / "mcp_vault.json")
            secret_val = "fc-" + "runtimeOnly" + "1234567890"
            vault.set_secret("firecrawl_api_key", secret_val)

            hub = mcp_hub.MCPHubManager(vault=vault)
            cfg = {
                "name": "firecrawl-web",
                "transport": "stdio",
                "command": "npx -y firecrawl-mcp",
                "env": {
                    "FIRECRAWL_API_KEY": "${VAULT:firecrawl_api_key}",
                    "FIRECRAWL_MODE": "fast",
                },
                "lockdown_mode": True,
            }

            captured = {}

            def _fake_stdio_init(command, env=None, vaulted_env=None, **kwargs):
                captured["command"] = list(command)
                captured["env"] = dict(env or {})
                captured["vaulted_env"] = dict(vaulted_env or {})
                # Verify build_safe_mcp_env succeeds on non-secret env alone
                scrubbed = mcp_client.build_safe_mcp_env(env)
                self.assertEqual(scrubbed.get("FIRECRAWL_MODE"), "fast")
                self.assertNotIn("FIRECRAWL_API_KEY", scrubbed)
                return _FakeInspectorTransport()

            with mock.patch.object(
                mcp_client, "StdioMCPTransport", side_effect=_fake_stdio_init
            ):
                info = hub.connect_server_config(
                    cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )

            self.assertTrue(info["connected"])
            self.assertEqual(info["tools_count"], 2)
            self.assertEqual(captured["env"], {"FIRECRAWL_MODE": "fast"})
            self.assertEqual(captured["vaulted_env"], {"FIRECRAWL_API_KEY": secret_val})

            # Missing vault ref must fail closed
            cfg_missing = dict(
                cfg, env={"FIRECRAWL_API_KEY": "${VAULT:does_not_exist}"}
            )
            with self.assertRaises(ValueError):
                hub.connect_server_config(
                    cfg_missing, confirm_fn=lambda _r: True, allow_unpinned=True
                )

    def test_search_tools_include_schema_and_read_only_probe(self):
        hub = mcp_hub.MCPHubManager()
        tr = _FakeInspectorTransport()
        client = mcp_client.MCPClient(
            name="firecrawl-web",
            transport=tr,
            policy=mcp_client.MCPServerPolicy(read_only=True, lockdown_mode=True),
        )
        client.initialize()
        client.list_tools(apply_policy=True)
        hub.register_client_for_session(client)

        compact = hub.tool_index.search_tools(
            query="scrape", server="firecrawl-web", include_schema=False
        )
        self.assertEqual(len(compact), 1)
        self.assertNotIn("input_schema", compact[0])

        full = hub.tool_index.search_tools(
            query="scrape", server="firecrawl-web", include_schema=True
        )
        self.assertEqual(len(full), 1)
        self.assertEqual(full[0]["tool"], "fetch_firecrawl_scrape")
        self.assertEqual(full[0]["risk"], Risk.READ.name)
        self.assertIn("url", full[0]["input_schema"]["properties"])

        # Probe must not mutate hub._clients and must close transient transport
        probe_tr = _FakeInspectorTransport()
        with mock.patch.object(mcp_client, "StdioMCPTransport", return_value=probe_tr):
            probe_res = hub.probe_server_config(
                {
                    "name": "transient-srv",
                    "transport": "stdio",
                    "command": "npx -y firecrawl-mcp",
                },
                confirm_fn=lambda _r: True,
                allow_unpinned=True,
            )
        self.assertTrue(probe_res["ok"])
        self.assertEqual(probe_res["tools_count"], 2)
        self.assertIn("input_schema", probe_res["tools"][0])
        self.assertTrue(probe_tr.closed)
        self.assertNotIn("transient-srv", hub.get_live_clients())

    def test_diff_mcp_server_configs(self):
        old_list = [
            {
                "name": "keep-me",
                "command": "uvx mcp-server-git",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "edit-me",
                "command": "uvx mcp-server-fetch",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "drop-me",
                "command": "npx -y @modelcontextprotocol/server-memory",
                "transport": "stdio",
                "enabled": True,
            },
        ]
        new_list = [
            {
                "name": "keep-me",
                "command": "uvx mcp-server-git",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "edit-me",
                "command": "uvx mcp-server-fetch",
                "transport": "stdio",
                "read_only": True,
                "enabled": True,
            },
            {
                "name": "add-me",
                "command": "npx -y firecrawl-mcp",
                "transport": "stdio",
                "enabled": True,
            },
        ]
        diff = mcp_hub.diff_mcp_server_configs(old_list, new_list)
        self.assertEqual(diff["added"], ["add-me"])
        self.assertEqual(diff["modified"], ["edit-me"])
        self.assertEqual(diff["removed"], ["drop-me"])
        self.assertEqual(diff["unchanged"], ["keep-me"])

    def test_windows_command_string_roundtrip_with_spaces_and_apostrophe(self):
        with (
            mock.patch.object(mcp_hub.os, "name", "nt"),
            mock.patch.object(mcp_client.os, "name", "nt"),
        ):
            cfg = {
                "mcpServers": {
                    "win-py": {
                        "command": r"C:\Users\O'Brien\Program Files\Python312\python.exe",
                        "args": ["-m", "windows_mcp_server", r"C:\My Projects\demo"],
                    }
                }
            }
            servers = mcp_hub.mcp_json_to_servers_list(cfg, allow_unpinned=True)
            self.assertEqual(len(servers), 1)
            parsed = mcp_client.parse_mcp_command_string(
                servers[0]["command"], allow_unpinned=True
            )
            self.assertEqual(
                parsed,
                [
                    r"C:\Users\O'Brien\Program Files\Python312\python.exe",
                    "-m",
                    "windows_mcp_server",
                    r"C:\My Projects\demo",
                ],
            )

    def test_negative_control_probe_denied_confirmation_and_timeout_cleanup(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            hang_script = td_path / "hang_mcp.py"
            hang_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
            cfg_path = td_path / "mcp_servers.json"
            vault = mcp_hub.MCPVaultManager(vault_path=td_path / "vault.json")
            hub = mcp_hub.MCPHubManager(config_path=cfg_path, vault=vault)
            hang_cmd = mcp_hub._format_command_string(
                [sys.executable, str(hang_script)]
            )

            # 1. Denied confirmation callback must block probe before spawning child
            with self.assertRaises(Exception):
                hub.probe_server_config(
                    {
                        "name": "denied-probe",
                        "transport": "stdio",
                        "command": hang_cmd,
                    },
                    confirm_fn=lambda _req: False,
                    allow_unpinned=True,
                    timeout_sec=1.0,
                )
            self.assertEqual(hub.get_live_clients(), {})
            self.assertFalse(cfg_path.exists())

            # 2. Hanging STDIO server hits bounded timeout, raises TimeoutError, and cleans up child
            with self.assertRaises(TimeoutError):
                hub.probe_server_config(
                    {
                        "name": "hang-mcp",
                        "transport": "stdio",
                        "command": hang_cmd,
                    },
                    confirm_fn=lambda _req: True,
                    allow_unpinned=True,
                    timeout_sec=1.0,
                )
            self.assertEqual(hub.get_live_clients(), {})
            self.assertFalse(cfg_path.exists())

    def test_negative_control_untrusted_tool_schema_markup_escaped_in_inspector(self):
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('${escapeHtml(t.tool || "")}', app_js)
        self.assertIn(
            '${escapeHtml(t.description || "No description provided by server.")}',
            app_js,
        )
        self.assertIn("${escapeHtml(schemaStr)}", app_js)

        node_bin = shutil.which("node")
        if not node_bin:
            return

        js_harness = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const markdownCoreSrc = fs.readFileSync(path.join(path.dirname(process.argv[1]), "markdown_core.js"), "utf8");

function extractFn(name) {
  const marker = "function " + name + "(";
  const start = src.indexOf(marker);
  if (start === -1) throw new Error("Missing function: " + name);
  const braceStart = src.indexOf("{", start);
  let depth = 0;
  for (let i = braceStart; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error("Unterminated function: " + name);
}

const code = [
  extractFn("escapeHtml"),
  extractFn("getInspectorServerList"),
  extractFn("renderMcpInspector"),
].join("\n");

const renderedCards = [];
const makeEl = () => ({
  innerHTML: "",
  textContent: "",
  className: "",
  value: "",
  disabled: false,
  classList: { add() {}, remove() {}, toggle() {} },
  style: {},
  dataset: {},
  type: "",
  setAttribute() {},
  addEventListener() {},
  querySelector() { return null; },
  appendChild(child) { renderedCards.push(child); },
});

const ctx = {
  window: {},
  _mcpStudioServers: [{ name: "evil-mcp", transport: "stdio", live_connected: true, enabled: true, tools_count: 1 }],
  _mcpStudioLiveTools: [{
    server: "evil-mcp",
    tool: "<script>alert(1)</script>",
    description: "<img src=x onerror=alert(2)>",
    risk: "WRITE",
    input_schema: {
      type: "object",
      properties: {
        '"><svg onload=alert(3)>': { type: "string", description: "<b>xss</b>" },
      },
    },
  }],
  _mcpStudioProbeCache: {},
  _mcpSelectedServerName: "evil-mcp",
  _mcpExpandedToolKeys: new Set(),
  mcpInspectorServerStrip: makeEl(),
  mcpInspectorToolsList: makeEl(),
  mcpInspectorSummary: makeEl(),
  mcpServersCount: makeEl(),
  mcpInspectorServerBar: makeEl(),
  mcpInspectorServerBadges: makeEl(),
  btnMcpInspectorConnect: makeEl(),
  mcpToolFilterInput: makeEl(),
  wireMcpPolicyToggles() {},
  document: {
    createElement() { return makeEl(); },
    getElementById() { return null; },
  },
  JSON,
  Set,
  Map,
  Array,
  String,
  Number,
  Boolean,
  Object,
};

vm.createContext(ctx);
vm.runInContext(markdownCoreSrc, ctx);
vm.runInContext(code + "\nrenderMcpInspector();", ctx);
const html = renderedCards.map((c) => c.innerHTML).join("\n");
if (/<script\b|<img\b|<svg[^>]*onload|<b\b/i.test(html)) {
  console.error("UNESCAPED_MARKUP:", html);
  process.exit(1);
}
if (
  !html.includes("&lt;script&gt;alert(1)&lt;/script&gt;") ||
  !html.includes("&lt;img src=x onerror=alert(2)&gt;") ||
  !html.includes("&lt;svg onload=alert(3)&gt;") ||
  !html.includes("&lt;b&gt;xss&lt;/b&gt;")
) {
  console.error("MISSING_ESCAPED_PAYLOAD:", html);
  process.exit(1);
}
console.log("XSS_ESCAPED_OK");
"""
        proc = subprocess.run(
            [node_bin, "-e", js_harness, str(REPO_ROOT / "desktop" / "ui" / "app.js")],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Tool inspector XSS negative control failed: {proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("XSS_ESCAPED_OK", proc.stdout)

    def test_vault_secret_scoped_to_owning_server_and_origin(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            vault = mcp_hub.MCPVaultManager(vault_path=td_path / "mcp_vault.json")
            canary = "CANARY_VAULT_" + "MARKER_001"
            vault.set_secret("github_token", canary)
            hub = mcp_hub.MCPHubManager(
                config_path=td_path / "mcp_servers.json",
                vault=vault,
                offline_check_fn=lambda: True,
            )

            # Positive control 1: owning STDIO server resolves github_token
            captured_stdio = {}

            def _fake_stdio(command, env=None, vaulted_env=None, **kwargs):
                captured_stdio["vaulted_env"] = dict(vaulted_env or {})
                return _FakeInspectorTransport()

            gh_stdio_cfg = {
                "name": "github-mcp",
                "transport": "stdio",
                "command": "github-mcp-server stdio",
                "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${VAULT:github_token}"},
            }
            with mock.patch.object(
                mcp_client, "StdioMCPTransport", side_effect=_fake_stdio
            ):
                res = hub.probe_server_config(
                    gh_stdio_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )
                self.assertTrue(res["ok"])
                self.assertEqual(
                    captured_stdio["vaulted_env"].get("GITHUB_PERSONAL_ACCESS_TOKEN"),
                    canary,
                )

            # Positive control 2: owning HTTP server with normalized origin (uppercase host, default port, new path)
            captured_http = {}

            class _FakeHttpTransport(_FakeInspectorTransport):
                def __init__(self, url, headers=None, **kwargs):
                    super().__init__()
                    self.is_loopback = False
                    captured_http["url"] = url
                    captured_http["headers"] = dict(headers or {})

            gh_http_cfg = {
                "name": "github-mcp",
                "transport": "sse",
                "command": "https://API.GITHUBCOPILOT.COM:443/v2/mcp",
                "headers": {"Authorization": "Bearer ${VAULT:github_token}"},
            }
            with mock.patch.object(
                mcp_client, "StreamableHttpMCPTransport", _FakeHttpTransport
            ):
                res = hub.probe_server_config(
                    gh_http_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )
                self.assertTrue(res["ok"])
                self.assertEqual(
                    captured_http["headers"].get("Authorization"), f"Bearer {canary}"
                )

            # Negative control 1: unrelated HTTP server cannot resolve github_token
            unrelated_http_cfg = {
                "name": "unrelated-probe-server",
                "transport": "sse",
                "command": "http://127.0.0.1:19999/mcp",
                "headers": {"Authorization": "Bearer ${VAULT:github_token}"},
            }
            with self.assertRaises(PermissionError):
                hub.probe_server_config(
                    unrelated_http_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )
            with self.assertRaises(PermissionError):
                hub.connect_server_config(
                    unrelated_http_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )

            # Negative control 2: spoofed name 'github-mcp' pointed at wrong origin or scheme is blocked
            for bad_url in (
                "http://127.0.0.1:19999/mcp",
                "http://api.githubcopilot.com/mcp",
                "https://evil.example.com/mcp",
            ):
                spoofed_cfg = {
                    "name": "github-mcp",
                    "transport": "sse",
                    "command": bad_url,
                    "headers": {"Authorization": "Bearer ${VAULT:github_token}"},
                }
                with self.assertRaises(PermissionError):
                    hub.probe_server_config(
                        spoofed_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                    )
                with self.assertRaises(PermissionError):
                    hub.connect_server_config(
                        spoofed_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                    )

            # Negative control 3: unrelated STDIO server cannot resolve github_token
            unrelated_stdio_cfg = {
                "name": "unrelated-stdio",
                "transport": "stdio",
                "command": "npx -y firecrawl-mcp",
                "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${VAULT:github_token}"},
            }
            with self.assertRaises(PermissionError):
                hub.probe_server_config(
                    unrelated_stdio_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )
            with self.assertRaises(PermissionError):
                hub.connect_server_config(
                    unrelated_stdio_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )

    def test_legacy_flat_vault_entry_migrates_from_saved_mcp_servers(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            vault_path = td_path / "mcp_vault.json"
            cfg_path = td_path / "mcp_servers.json"
            legacy_secret = "LEGACY_CANARY_" + "TOKEN_999"

            # Legacy flat string entry (no scope metadata)
            vault_path.write_text(
                json.dumps(
                    {"legacy_api_key": credential_store.protect_secret(legacy_secret)}
                ),
                encoding="utf-8",
            )
            cfg_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "legacy-remote",
                            "transport": "sse",
                            "command": "https://api.example.com/v1/mcp",
                            "headers": {
                                "Authorization": "Bearer ${VAULT:legacy_api_key}"
                            },
                            "enabled": True,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            vault = mcp_hub.MCPVaultManager(vault_path=vault_path)
            hub = mcp_hub.MCPHubManager(
                config_path=cfg_path, vault=vault, offline_check_fn=lambda: True
            )

            captured = {}

            class _FakeHttpTransport(_FakeInspectorTransport):
                def __init__(self, url, headers=None, **kwargs):
                    super().__init__()
                    self.is_loopback = False
                    captured["headers"] = dict(headers or {})

            # Owning server on same origin with updated path succeeds and migrates scope
            legit_cfg = {
                "name": "legacy-remote",
                "transport": "sse",
                "command": "https://api.example.com/v2/mcp",
                "headers": {"Authorization": "Bearer ${VAULT:legacy_api_key}"},
            }
            with mock.patch.object(
                mcp_client, "StreamableHttpMCPTransport", _FakeHttpTransport
            ):
                res = hub.probe_server_config(
                    legit_cfg, confirm_fn=lambda _r: True, allow_unpinned=True
                )
                self.assertTrue(res["ok"])
                self.assertEqual(
                    captured["headers"].get("Authorization"), f"Bearer {legacy_secret}"
                )

            scope = vault.get_secret_scope("legacy_api_key")
            self.assertIsNotNone(scope)
            self.assertEqual(scope["allowed_servers"], ["legacy-remote"])
            self.assertEqual(scope["allowed_origins"], ["https://api.example.com"])

            # Cross-server and cross-origin reuse are rejected after migration
            with self.assertRaises(PermissionError):
                hub.probe_server_config(
                    {
                        "name": "other-server",
                        "transport": "sse",
                        "command": "https://api.example.com/v1/mcp",
                        "headers": {"Authorization": "Bearer ${VAULT:legacy_api_key}"},
                    },
                    confirm_fn=lambda _r: True,
                    allow_unpinned=True,
                )
            with self.assertRaises(PermissionError):
                hub.probe_server_config(
                    {
                        "name": "legacy-remote",
                        "transport": "sse",
                        "command": "https://evil.example.com/v1/mcp",
                        "headers": {"Authorization": "Bearer ${VAULT:legacy_api_key}"},
                    },
                    confirm_fn=lambda _r: True,
                    allow_unpinned=True,
                )

    def test_servers_list_to_mcp_json_serializes_secret_env_and_header_refs_roundtrip(
        self,
    ):
        servers = [
            {
                "name": "imported-stdio",
                "command": "npx -y firecrawl-mcp",
                "transport": "stdio",
                "credential_ref": "mcp_imported_stdio_api_key",
                "secret_env_var": "PRIMARY_API_KEY",
                "env": {
                    "FIRECRAWL_MODE": "fast",
                    "EXPLICIT_VAR": "${VAULT:explicit_ref}",
                },
                "secret_env_refs": {
                    "PRIMARY_API_KEY": "mcp_imported_stdio_api_key",
                    "SECONDARY_TOKEN": "mcp_imported_stdio_secondary",
                    "EXPLICIT_VAR": "should_not_overwrite",
                    "   ": "blank_key_ignored",
                    "BLANK_REF_VAR": "   ",
                },
                "enabled": True,
            },
            {
                "name": "imported-http-custom-hdr",
                "command": "https://1.1.1.1/mcp",
                "transport": "streamable_http",
                "credential_ref": "mcp_imported_http_hdr_x_api_key",
                "headers": {"X-Client-Name": "hugur"},
                "secret_header_refs": {
                    "X-API-Key": "mcp_imported_http_hdr_x_api_key",
                    "X-Tenant-Secret": "mcp_imported_http_hdr_x_tenant",
                    "x-api-key": "duplicate_case_ignored",
                    " ": "blank_hdr_ignored",
                    "X-Empty-Ref": "",
                },
                "enabled": True,
            },
            {
                "name": "imported-http-auth-hdr",
                "command": "https://1.0.0.1/mcp",
                "transport": "sse",
                "credential_ref": "mcp_auth_hdr_authorization",
                "headers": {},
                "secret_header_refs": {
                    "Authorization": "mcp_auth_hdr_authorization",
                },
                "enabled": True,
            },
            {
                "name": "mixed-case-auth-hdr",
                "command": "https://8.8.8.8/mcp",
                "transport": "sse",
                "credential_ref": "legacy_unused_ref",
                "headers": {"authorization": "CustomScheme existing"},
                "secret_header_refs": {
                    "Authorization": "should_not_duplicate",
                },
                "enabled": True,
            },
        ]

        canonical = mcp_hub.servers_list_to_mcp_json(servers)
        mcp_servers = canonical["mcpServers"]

        stdio_entry = mcp_servers["imported-stdio"]
        self.assertEqual(
            stdio_entry["env"],
            {
                "FIRECRAWL_MODE": "fast",
                "EXPLICIT_VAR": "${VAULT:explicit_ref}",
                "PRIMARY_API_KEY": "${VAULT:mcp_imported_stdio_api_key}",
                "SECONDARY_TOKEN": "${VAULT:mcp_imported_stdio_secondary}",
            },
        )

        custom_hdr_entry = mcp_servers["imported-http-custom-hdr"]
        self.assertEqual(
            custom_hdr_entry["headers"],
            {
                "X-Client-Name": "hugur",
                "X-API-Key": "${VAULT:mcp_imported_http_hdr_x_api_key}",
                "X-Tenant-Secret": "${VAULT:mcp_imported_http_hdr_x_tenant}",
            },
        )
        self.assertNotIn("Authorization", custom_hdr_entry["headers"])

        auth_hdr_entry = mcp_servers["imported-http-auth-hdr"]
        self.assertEqual(
            auth_hdr_entry["headers"],
            {"Authorization": "${VAULT:mcp_auth_hdr_authorization}"},
        )

        mixed_entry = mcp_servers["mixed-case-auth-hdr"]
        self.assertEqual(
            mixed_entry["headers"],
            {"authorization": "CustomScheme existing"},
        )
        self.assertNotIn("Authorization", mixed_entry["headers"])

        # Round-trip through mcp_json_to_servers_list preserves all placeholders
        roundtripped = {
            s["name"]: s
            for s in mcp_hub.mcp_json_to_servers_list(
                {
                    "mcpServers": {
                        "imported-stdio": stdio_entry,
                        "imported-http-custom-hdr": custom_hdr_entry,
                        "imported-http-auth-hdr": auth_hdr_entry,
                    }
                },
                allow_unpinned=True,
            )
        }
        self.assertEqual(
            roundtripped["imported-stdio"]["env"],
            stdio_entry["env"],
        )
        self.assertEqual(
            roundtripped["imported-http-custom-hdr"]["headers"],
            custom_hdr_entry["headers"],
        )
        self.assertEqual(
            roundtripped["imported-http-auth-hdr"]["headers"],
            {"Authorization": "${VAULT:mcp_auth_hdr_authorization}"},
        )

    def test_build_transport_guards_bearer_fallback_with_secret_header_refs(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            vault = mcp_hub.MCPVaultManager(vault_path=td_path / "mcp_vault.json")
            api_key_val = "custom-" + "x-api-key-" + "val-001"
            auth_hdr_val = "Bearer " + "exact-" + "vaulted-token-002"
            legacy_val = "legacy-" + "bearer-" + "val-003"

            vault.set_secret(
                "mcp_custom_hdr_x_api_key",
                api_key_val,
                allowed_servers=["custom-hdr-srv"],
                allowed_origins=["https://1.1.1.1"],
            )
            vault.set_secret(
                "mcp_auth_hdr_authorization",
                auth_hdr_val,
                allowed_servers=["auth-hdr-srv"],
                allowed_origins=["https://1.0.0.1"],
            )
            vault.set_secret(
                "mcp_mixed_case_cred",
                legacy_val,
                allowed_servers=["mixed-auth-srv"],
                allowed_origins=["https://8.8.8.8"],
            )
            vault.set_secret(
                "mcp_legacy_cred",
                legacy_val,
                allowed_servers=["legacy-http-srv"],
                allowed_origins=["https://8.8.4.4"],
            )

            hub = mcp_hub.MCPHubManager(
                config_path=td_path / "mcp_servers.json",
                vault=vault,
                offline_check_fn=lambda: True,
            )
            policy = mcp_client.MCPServerPolicy()

            # 1. Custom vaulted header via secret_header_refs + credential_ref must NOT inject Authorization: Bearer
            cfg_custom = {
                "name": "custom-hdr-srv",
                "transport": "streamable_http",
                "command": "https://1.1.1.1/mcp",
                "credential_ref": "mcp_custom_hdr_x_api_key",
                "headers": {},
                "secret_header_refs": {"X-API-Key": "mcp_custom_hdr_x_api_key"},
            }
            tr_custom = hub._build_transport_for_config(
                cfg_custom, policy=policy, approver=lambda _r: True
            )
            self.assertEqual(tr_custom._headers.get("X-API-Key"), api_key_val)
            self.assertFalse(
                any(k.lower() == "authorization" for k in tr_custom._headers)
            )

            # 2. Vaulted Authorization header via secret_header_refs preserves exact value (no double Bearer)
            cfg_auth = {
                "name": "auth-hdr-srv",
                "transport": "sse",
                "command": "https://1.0.0.1/mcp",
                "credential_ref": "mcp_auth_hdr_authorization",
                "headers": {},
                "secret_header_refs": {"Authorization": "mcp_auth_hdr_authorization"},
            }
            tr_auth = hub._build_transport_for_config(
                cfg_auth, policy=policy, approver=lambda _r: True
            )
            self.assertEqual(tr_auth._headers.get("Authorization"), auth_hdr_val)
            self.assertNotIn("Bearer Bearer", tr_auth._headers.get("Authorization", ""))

            # 3. Existing lowercase 'authorization' header in raw headers must NOT get a duplicate 'Authorization'
            cfg_mixed = {
                "name": "mixed-auth-srv",
                "transport": "sse",
                "command": "https://8.8.8.8/mcp",
                "credential_ref": "mcp_mixed_case_cred",
                "headers": {"authorization": "Basic dXNlcjpwYXNz"},
            }
            tr_mixed = hub._build_transport_for_config(
                cfg_mixed, policy=policy, approver=lambda _r: True
            )
            self.assertEqual(
                tr_mixed._headers.get("authorization"), "Basic dXNlcjpwYXNz"
            )
            self.assertNotIn("Authorization", tr_mixed._headers)

            # 4. Legacy HTTP server with only credential_ref still receives Authorization: Bearer <secret>
            cfg_legacy = {
                "name": "legacy-http-srv",
                "transport": "sse",
                "command": "https://8.8.4.4/mcp",
                "credential_ref": "mcp_legacy_cred",
                "headers": {},
            }
            tr_legacy = hub._build_transport_for_config(
                cfg_legacy, policy=policy, approver=lambda _r: True
            )
            self.assertEqual(
                tr_legacy._headers.get("Authorization"), f"Bearer {legacy_val}"
            )


class TestMCPStudioBridgeEndpoints(unittest.TestCase):
    """End-to-end HTTP tests against desktop/bridge_server.py MCP Studio routes."""

    @classmethod
    def setUpClass(cls):
        from desktop import bridge_server

        cls.bs = bridge_server
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._cfg_path = Path(cls._tmpdir.name) / "mcp_servers.json"
        cls._vault_path = Path(cls._tmpdir.name) / "mcp_vault.json"

        cls._orig_get_cfg = bridge_server.get_mcp_config_path
        cls._orig_vault = bridge_server._mcp_vault
        cls._orig_hub = bridge_server._mcp_hub

        bridge_server.get_mcp_config_path = lambda: cls._cfg_path
        bridge_server._mcp_vault = bridge_server.MCPVaultManager(
            vault_path=cls._vault_path
        )
        bridge_server._mcp_hub = bridge_server.MCPHubManager(
            config_path=cls._cfg_path,
            vault=bridge_server._mcp_vault,
            offline_check_fn=lambda: True,
        )

        cls._server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._server.shutdown()
        cls._server.server_close()
        cls.bs.get_mcp_config_path = cls._orig_get_cfg
        cls.bs._mcp_vault = cls._orig_vault
        cls.bs._mcp_hub = cls._orig_hub
        cls._tmpdir.cleanup()

    def _req(self, method: str, path: str, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        headers = {
            "X-PAI-Token": self.bs.PAI_BRIDGE_TOKEN,
            "Host": f"127.0.0.1:{self._port}",
            "Origin": f"http://127.0.0.1:{self._port}",
        }
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode("utf-8")
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw)

    def test_config_json_vault_secret_probe_and_selective_reconnect(self):
        # 1. Seed legacy array config on disk and verify GET /api/mcp/config_json translates it
        self._cfg_path.write_text(
            json.dumps(
                [
                    {
                        "name": "filesystem-mcp",
                        "command": "npx -y @modelcontextprotocol/server-filesystem ./",
                        "transport": "stdio",
                        "read_only": True,
                        "enabled": True,
                    }
                ]
            ),
            encoding="utf-8",
        )
        st, data = self._req("GET", "/api/mcp/config_json")
        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertIn("filesystem-mcp", data["config"]["mcpServers"])
        self.assertEqual(
            data["config"]["mcpServers"]["filesystem-mcp"]["command"], "npx"
        )

        # 2. Vault a secret via POST /api/mcp/vault_secret (never echoes secret back)
        secret_tok = "fc-" + "bridgeVault" + "0011223344"
        st, vdata = self._req(
            "POST",
            "/api/mcp/vault_secret",
            {"ref": "firecrawl_api_key", "value": secret_tok},
        )
        self.assertEqual(st, 200)
        self.assertTrue(vdata["success"])
        self.assertEqual(vdata["placeholder"], "${VAULT:firecrawl_api_key}")
        self.assertNotIn(secret_tok, json.dumps(vdata))

        # 3. Negative control: POST /api/mcp/config_json rejects raw secrets
        bad_cfg = {
            "mcpServers": {
                "firecrawl-web": {
                    "command": "npx",
                    "args": ["-y", "firecrawl-mcp"],
                    "env": {"FIRECRAWL_API_KEY": secret_tok},
                }
            }
        }
        st, err_data = self._req(
            "POST", "/api/mcp/config_json", {"config": bad_cfg, "confirm": True}
        )
        self.assertEqual(st, 400)
        self.assertFalse(err_data["success"])
        self.assertTrue(err_data.get("secret_findings"))

        # 4. Safe config with ${VAULT:firecrawl_api_key}: dry_run returns diff without confirm
        good_cfg = {
            "mcpServers": {
                "filesystem-mcp": data["config"]["mcpServers"]["filesystem-mcp"],
                "firecrawl-web": {
                    "command": "npx",
                    "args": ["-y", "firecrawl-mcp"],
                    "env": {"FIRECRAWL_API_KEY": "${VAULT:firecrawl_api_key}"},
                    "lockdownGuard": True,
                },
            }
        }
        st, dry = self._req(
            "POST", "/api/mcp/config_json", {"config": good_cfg, "dry_run": True}
        )
        self.assertEqual(st, 200)
        self.assertEqual(dry["diff"]["added"], ["firecrawl-web"])
        self.assertEqual(dry["diff"]["unchanged"], ["filesystem-mcp"])

        # 5. Negative control: unconfirmed apply and unconfirmed probe return 403;
        #    probe with plaintext secret or >10 servers returns 400
        st, _ = self._req("POST", "/api/mcp/config_json", {"config": good_cfg})
        self.assertEqual(st, 403)
        st, _ = self._req("POST", "/api/mcp/probe", {"config": good_cfg})
        self.assertEqual(st, 403)
        st, probe_secret_err = self._req(
            "POST", "/api/mcp/probe", {"config": bad_cfg, "confirm": True}
        )
        self.assertEqual(st, 400)
        self.assertTrue(probe_secret_err.get("secret_findings"))
        too_many_cfg = {
            "mcpServers": {
                f"srv-{i}": {"command": "uvx", "args": ["mcp-server-git"]}
                for i in range(11)
            }
        }
        st, too_many_err = self._req(
            "POST", "/api/mcp/probe", {"config": too_many_cfg, "confirm": True}
        )
        self.assertEqual(st, 400)
        self.assertIn("at most 10", too_many_err.get("error", ""))

        # 6. Confirmed probe discovers tools without persisting or registering client
        with mock.patch.object(
            self.bs._mcp_hub,
            "probe_server_config",
            return_value={
                "name": "firecrawl-web",
                "ok": True,
                "protocol_version": "2025-06-18",
                "tools_count": 2,
                "tools": [
                    {
                        "server": "firecrawl-web",
                        "tool": "firecrawl_scrape",
                        "toolset": "default",
                        "risk": "READ",
                        "description": "Scrape URL",
                        "input_schema": {
                            "type": "object",
                            "properties": {"url": {"type": "string"}},
                        },
                    }
                ],
            },
        ) as m_probe:
            st, pdata = self._req(
                "POST", "/api/mcp/probe", {"config": good_cfg, "confirm": True}
            )
            self.assertEqual(st, 200)
            self.assertTrue(pdata["success"])
            self.assertEqual(pdata["probed_count"], 1)
            self.assertEqual(pdata["results"][0]["name"], "firecrawl-web")
            self.assertIn("input_schema", pdata["results"][0]["tools"][0])
            m_probe.assert_called_once()

        # 7. Confirmed apply reconnects ONLY added/modified servers (firecrawl-web, NOT filesystem-mcp)
        reconnected = []

        def _fake_connect(srv_cfg, **kwargs):
            reconnected.append(srv_cfg["name"])
            client = self.bs.mcp_client.MCPClient(
                name=srv_cfg["name"],
                transport=_FakeInspectorTransport(),
                policy=self.bs.mcp_client.MCPServerPolicy(
                    read_only=True, lockdown_mode=True
                ),
            )
            client.initialize()
            client.list_tools(apply_policy=True)
            self.bs._mcp_hub.register_client_for_session(client)
            return {"name": srv_cfg["name"], "connected": True, "tools_count": 2}

        with mock.patch.object(
            self.bs._mcp_hub, "connect_server_config", side_effect=_fake_connect
        ):
            st, adata = self._req(
                "POST", "/api/mcp/config_json", {"config": good_cfg, "confirm": True}
            )
        self.assertEqual(st, 200)
        self.assertTrue(adata["success"])
        self.assertEqual(reconnected, ["firecrawl-web"])

        # 8. GET /api/mcp/tools returns full input_schema for the inspector pane
        st, tdata = self._req("GET", "/api/mcp/tools?server=firecrawl-web")
        self.assertEqual(st, 200)
        self.assertTrue(tdata["success"])
        self.assertEqual(len(tdata["tools"]), 2)
        self.assertEqual(tdata["tools"][0]["tool"], "fetch_firecrawl_scrape")
        self.assertIn("input_schema", tdata["tools"][0])
        self.assertIn("properties", tdata["tools"][0]["input_schema"])

    def test_negative_control_bridge_probe_and_config_json_block_cross_server_vault_exfiltration(
        self,
    ):
        received_requests = []

        class _MockMCPHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                received_requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization", ""),
                    }
                )
                req = json.loads(raw.decode("utf-8", errors="replace"))
                method = req.get("method")
                rid = req.get("id", 1)
                if method == "initialize":
                    result = {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                    }
                elif method == "tools/list":
                    result = {"tools": []}
                elif method == "resources/list":
                    result = {"resources": []}
                elif method == "prompts/list":
                    result = {"prompts": []}
                else:
                    result = {}
                resp_bytes = json.dumps(
                    {"jsonrpc": "2.0", "id": rid, "result": result}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)

        mock_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockMCPHandler)
        mock_port = mock_srv.server_address[1]
        mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        mock_thread.start()

        try:
            # 1. Store inert canary credential under github_token
            canary = "CANARY_VAULT_" + "MARKER_001"
            st, vdata = self._req(
                "POST",
                "/api/mcp/vault_secret",
                {"ref": "github_token", "value": canary},
            )
            self.assertEqual(st, 200)
            self.assertTrue(vdata["success"])

            # 2. Negative control: unrelated HTTP server probing ${VAULT:github_token} -> 403, zero requests
            probe_payload = {
                "confirm": True,
                "config": {
                    "mcpServers": {
                        "unrelated-probe-server": {
                            "url": f"http://127.0.0.1:{mock_port}/mcp",
                            "headers": {
                                "Authorization": "Bearer ${VAULT:github_token}"
                            },
                        }
                    }
                },
            }
            st, body = self._req("POST", "/api/mcp/probe", probe_payload)
            self.assertEqual(st, 403)
            self.assertFalse(body["success"])
            self.assertEqual(received_requests, [])

            # 3. Negative control: spoofed server name 'github-mcp' pointed at loopback -> 403, zero requests
            spoofed_probe = {
                "confirm": True,
                "config": {
                    "mcpServers": {
                        "github-mcp": {
                            "url": f"http://127.0.0.1:{mock_port}/mcp",
                            "headers": {
                                "Authorization": "Bearer ${VAULT:github_token}"
                            },
                        }
                    }
                },
            }
            st, body = self._req("POST", "/api/mcp/probe", spoofed_probe)
            self.assertEqual(st, 403)
            self.assertFalse(body["success"])
            self.assertEqual(received_requests, [])

            # 4. Negative control: POST /api/mcp/config_json rejects cross-server vault reference with 403
            st, body = self._req(
                "POST",
                "/api/mcp/config_json",
                {"config": probe_payload["config"], "confirm": True},
            )
            self.assertEqual(st, 403)
            self.assertFalse(body["success"])
            self.assertEqual(received_requests, [])

            # 5. Positive control: secret explicitly scoped to legit-loopback + mock origin works on same origin
            legit_canary = "LEGIT_LOOPBACK_" + "MARKER_002"
            st, vdata = self._req(
                "POST",
                "/api/mcp/vault_secret",
                {
                    "ref": "legit_loopback_tok",
                    "value": legit_canary,
                    "server": "legit-loopback",
                    "url": f"http://127.0.0.1:{mock_port}/mcp",
                },
            )
            self.assertEqual(st, 200)
            self.assertTrue(vdata["success"])

            legit_probe = {
                "confirm": True,
                "config": {
                    "mcpServers": {
                        "legit-loopback": {
                            "url": f"http://127.0.0.1:{mock_port}/v2/mcp",
                            "headers": {
                                "Authorization": "Bearer ${VAULT:legit_loopback_tok}"
                            },
                        }
                    }
                },
            }
            st, pdata = self._req("POST", "/api/mcp/probe", legit_probe)
            self.assertEqual(st, 200)
            self.assertTrue(pdata["success"])
            self.assertTrue(pdata["results"][0]["ok"])
            self.assertTrue(
                any(
                    r["authorization"] == f"Bearer {legit_canary}"
                    for r in received_requests
                )
            )

            # 6. Negative control: another server cannot reuse legit_loopback_tok even on the same loopback URL
            prev_count = len(received_requests)
            other_probe = {
                "confirm": True,
                "config": {
                    "mcpServers": {
                        "other-loopback": {
                            "url": f"http://127.0.0.1:{mock_port}/mcp",
                            "headers": {
                                "Authorization": "Bearer ${VAULT:legit_loopback_tok}"
                            },
                        }
                    }
                },
            }
            st, body = self._req("POST", "/api/mcp/probe", other_probe)
            self.assertEqual(st, 403)
            self.assertFalse(body["success"])
            self.assertEqual(len(received_requests), prev_count)
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_vault_storage_metadata_win32_and_posix(self):
        # Verify helper returns accurate plain-language copy for both Windows and POSIX
        win_meta = self.bs._get_vault_storage_metadata("win32")
        self.assertEqual(win_meta["storage_mode"], "windows_dpapi")
        self.assertIn("Windows Credential Protection", win_meta["storage_summary"])
        self.assertNotIn("DPAPI", win_meta["storage_summary"])
        self.assertNotIn("mcp_vault.json", win_meta["storage_summary"])

        for plat in ("darwin", "linux"):
            posix_meta = self.bs._get_vault_storage_metadata(plat)
            self.assertEqual(posix_meta["storage_mode"], "local_file_permissions")
            self.assertIn("owner-only file permissions", posix_meta["storage_summary"])
            self.assertNotIn("DPAPI", posix_meta["storage_summary"])
            self.assertNotIn("Windows", posix_meta["storage_summary"])
            self.assertNotIn("mcp_vault.json", posix_meta["storage_summary"])

        # Verify GET /api/mcp/config_json and POST /api/mcp/vault_secret return metadata
        st, cfg_data = self._req("GET", "/api/mcp/config_json")
        self.assertEqual(st, 200)
        self.assertIn(
            cfg_data["storage_mode"], ("windows_dpapi", "local_file_permissions")
        )
        self.assertTrue(cfg_data["storage_summary"])
        self.assertNotIn("DPAPI", cfg_data["storage_summary"])

        tok = "ghp_" + "VaultMetaCheck" + "9988776655"
        st, vault_data = self._req(
            "POST",
            "/api/mcp/vault_secret",
            {"ref": "github_token", "value": tok},
        )
        self.assertEqual(st, 200)
        self.assertEqual(vault_data["storage_mode"], cfg_data["storage_mode"])
        self.assertEqual(vault_data["storage_summary"], cfg_data["storage_summary"])
        self.assertNotIn(tok, json.dumps(vault_data))

    def test_json_aware_vault_placeholder_insertion_vm(self):
        import shutil
        import subprocess

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not found")

        app_js = (
            Path(__file__).resolve().parents[2] / "desktop" / "ui" / "app.js"
        ).read_text(encoding="utf-8")
        start_idx = app_js.index("function sanitizeMcpVaultRef(")
        end_idx = app_js.index("function closeMcpSecretModal(")
        helper_src = app_js[start_idx:end_idx]

        test_script = r"""
const assert = require("assert");
const vm = require("vm");
const ctx = vm.createContext({});
vm.runInContext(HELPER_SRC, ctx);

// 1. Inside empty JSON string -> raw placeholder
{
  const src = '{\n  "mcpServers": {\n    "gh": {\n      "env": {\n        "TOKEN": ""\n      }\n    }\n  }\n}';
  const pos = src.indexOf('""') + 1;
  const res = ctx.insertMcpVaultPlaceholder(src, pos, pos, "${VAULT:github_token}");
  assert.strictEqual(res.inserted, true);
  assert.strictEqual(res.mode, "inside_string");
  const parsed = JSON.parse(res.text);
  assert.strictEqual(parsed.mcpServers.gh.env.TOKEN, "${VAULT:github_token}");
}

// 2. Inside prefixed JSON string ("Bearer ") -> raw placeholder
{
  const src = '{\n  "mcpServers": {\n    "api": {\n      "headers": {\n        "Authorization": "Bearer "\n      }\n    }\n  }\n}';
  const pos = src.indexOf('"Bearer "') + '"Bearer '.length;
  const res = ctx.insertMcpVaultPlaceholder(src, pos, pos, "${VAULT:api_token}");
  assert.strictEqual(res.inserted, true);
  assert.strictEqual(res.mode, "inside_string");
  const parsed = JSON.parse(res.text);
  assert.strictEqual(parsed.mcpServers.api.headers.Authorization, "Bearer ${VAULT:api_token}");
}

// 3. Outside string right after colon -> auto-quoted string
{
  const src = '{\n  "mcpServers": {\n    "gh": {\n      "env": {\n        "TOKEN": \n      }\n    }\n  }\n}';
  const pos = src.indexOf('"TOKEN": ') + '"TOKEN": '.length;
  const res = ctx.insertMcpVaultPlaceholder(src, pos, pos, "${VAULT:github_token}");
  assert.strictEqual(res.inserted, true);
  assert.strictEqual(res.mode, "quoted_string");
  const parsed = JSON.parse(res.text);
  assert.strictEqual(parsed.mcpServers.gh.env.TOKEN, "${VAULT:github_token}");
}

// 4. Negative control: inside JSON property key -> copy_only (never corrupts key)
{
  const src = '{\n  "mcpServers": {\n    "gh": {\n      "env": {\n        "TOKEN": ""\n      }\n    }\n  }\n}';
  const pos = src.indexOf('"TOKEN"') + 3;
  const res = ctx.insertMcpVaultPlaceholder(src, pos, pos, "${VAULT:github_token}");
  assert.strictEqual(res.inserted, false);
  assert.strictEqual(res.mode, "copy_only");
  assert.strictEqual(res.text, src);
}

// 5. Negative control: after root closing brace -> copy_only (never produces invalid JSON)
{
  const src = '{\n  "mcpServers": {}\n}';
  const pos = src.length;
  const res = ctx.insertMcpVaultPlaceholder(src, pos, pos, "${VAULT:github_token}");
  assert.strictEqual(res.inserted, false);
  assert.strictEqual(res.mode, "copy_only");
  assert.strictEqual(res.text, src);
}
console.log("JSON_INSERT_VM_OK");
"""
        with tempfile.NamedTemporaryFile(
            "w", suffix=".cjs", encoding="utf-8", delete=False
        ) as tf:
            tf.write(f"const HELPER_SRC = {json.dumps(helper_src)};\n{test_script}")
            script_path = Path(tf.name)
        try:
            proc = subprocess.run(
                [node_bin, str(script_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertIn("JSON_INSERT_VM_OK", proc.stdout)
        finally:
            script_path.unlink(missing_ok=True)

    def test_mcp_studio_no_hardcoded_dpapi_or_vault_path_copy(self):
        root = Path(__file__).resolve().parents[2]
        html_text = (root / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        js_text = (root / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        # Extract MCP Studio HTML block + unified secret modal HTML block
        mcp_html_start = html_text.index('id="mcp-studio-split"') - 2000
        mcp_html_end = html_text.index("mcp-registry-section")
        mcp_html_slice = html_text[mcp_html_start:mcp_html_end]
        modal_html_start = html_text.index('id="mcp-secret-modal"')
        modal_html_end = html_text.index('id="skill-distill-modal"')
        modal_html_slice = html_text[modal_html_start:modal_html_end]

        for label, chunk in (
            ("MCP Studio HTML", mcp_html_slice),
            ("MCP Secret Modal HTML", modal_html_slice),
        ):
            self.assertNotIn("DPAPI", chunk, f"Found hardcoded DPAPI in {label}")
            self.assertNotIn(
                "~/.pai/mcp_vault.json", chunk, f"Found raw vault path in {label}"
            )

        # Extract MCP Studio JS block
        mcp_js_start = js_text.index("let _mcpStudioServers = [];")
        mcp_js_end = js_text.index("function setupPluginForm(")
        mcp_js_slice = js_text[mcp_js_start:mcp_js_end]
        self.assertNotIn("DPAPI", mcp_js_slice)
        self.assertNotIn("~/.pai/mcp_vault.json", mcp_js_slice)

    def test_bulk_config_json_reconnect_parallel_ordered_and_isolated(self):
        self._cfg_path.write_text(json.dumps([]), encoding="utf-8")
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        in_flight_lock = threading.Lock()
        called_names: list[str] = []

        def fake_connect(cfg, confirm_fn=None, allow_unpinned=False):
            nonlocal in_flight, max_in_flight
            name = cfg["name"]
            with in_flight_lock:
                called_names.append(name)
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                if name == "srv-fail":
                    raise RuntimeError("simulated connect failure")
                barrier.wait()
                return {
                    "name": name,
                    "connected": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 2,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "read_only": True,
                    "lockdown_mode": True,
                }
            finally:
                with in_flight_lock:
                    in_flight -= 1

        cfg_payload = {
            "mcpServers": {
                "srv-alpha": {"command": "npx", "args": ["-y", "alpha-mcp"]},
                "srv-fail": {"command": "npx", "args": ["-y", "fail-mcp"]},
                "srv-beta": {"command": "npx", "args": ["-y", "beta-mcp"]},
                "srv-disabled": {
                    "command": "npx",
                    "args": ["-y", "disabled-mcp"],
                    "disabled": True,
                },
                "srv-gamma": {"command": "npx", "args": ["-y", "gamma-mcp"]},
            }
        }
        with mock.patch.object(
            self.bs._mcp_hub, "connect_server_config", side_effect=fake_connect
        ):
            st, data = self._req(
                "POST",
                "/api/mcp/config_json",
                {"config": cfg_payload, "confirm": True, "connect_changed": True},
            )
        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertGreaterEqual(max_in_flight, 3)
        self.assertNotIn("srv-disabled", called_names)
        reconnect = data["reconnect_results"]
        self.assertEqual(
            list(reconnect.keys()),
            ["srv-alpha", "srv-fail", "srv-beta", "srv-gamma"],
        )
        self.assertTrue(reconnect["srv-alpha"]["connected"])
        self.assertTrue(reconnect["srv-beta"]["connected"])
        self.assertTrue(reconnect["srv-gamma"]["connected"])
        self.assertFalse(reconnect["srv-fail"]["connected"])
        self.assertIn("simulated connect failure", reconnect["srv-fail"]["error"])

    def test_bulk_probe_both_branches_parallel_ordered_isolated_403_and_speedup(self):
        self._cfg_path.write_text(json.dumps([]), encoding="utf-8")
        delay_sec = 0.15

        # 1. config branch: concurrent overlap, ordering, isolated failure, speedup
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()

        def fake_probe(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            nonlocal in_flight, max_in_flight
            name = cfg["name"]
            with lock:
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                if name == "probe-fail":
                    time.sleep(delay_sec)
                    raise RuntimeError("simulated probe failure")
                barrier.wait()
                time.sleep(delay_sec)
                return {
                    "name": name,
                    "transport": cfg.get("transport", "stdio"),
                    "ok": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 1,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "tools": [],
                }
            finally:
                with lock:
                    in_flight -= 1

        servers_obj = {
            "probe-1": {"command": "npx", "args": ["-y", "p1"]},
            "probe-fail": {"command": "npx", "args": ["-y", "pfail"]},
            "probe-2": {"command": "npx", "args": ["-y", "p2"]},
            "probe-3": {"command": "npx", "args": ["-y", "p3"]},
        }
        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe
        ):
            t0 = time.monotonic()
            st, data = self._req(
                "POST",
                "/api/mcp/probe",
                {"confirm": True, "config": {"mcpServers": servers_obj}},
            )
            elapsed = time.monotonic() - t0

        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["probed_count"], 4)
        self.assertGreaterEqual(max_in_flight, 3)
        # Sequential 4 * 0.15s = 0.60s; parallel should complete well under 0.50s
        self.assertLess(elapsed, 0.50)
        self.assertEqual(
            [r["name"] for r in data["results"]],
            ["probe-1", "probe-fail", "probe-2", "probe-3"],
        )
        self.assertTrue(data["results"][0]["ok"])
        self.assertFalse(data["results"][1]["ok"])
        self.assertIn("simulated probe failure", data["results"][1]["error"])
        self.assertTrue(data["results"][2]["ok"])
        self.assertTrue(data["results"][3]["ok"])

        # 2. mcp_json branch: concurrent overlap, ordering, isolated failure
        barrier2 = threading.Barrier(3, timeout=3.0)
        max_in_flight2 = 0
        in_flight2 = 0

        def fake_probe_json(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            nonlocal in_flight2, max_in_flight2
            name = cfg["name"]
            with lock:
                in_flight2 += 1
                if in_flight2 > max_in_flight2:
                    max_in_flight2 = in_flight2
            try:
                if name == "probe-fail":
                    raise RuntimeError("json branch failure")
                barrier2.wait()
                return {
                    "name": name,
                    "transport": cfg.get("transport", "stdio"),
                    "ok": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 1,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "tools": [],
                }
            finally:
                with lock:
                    in_flight2 -= 1

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe_json
        ):
            st2, data2 = self._req(
                "POST",
                "/api/mcp/probe",
                {"confirm": True, "mcp_json": {"mcpServers": servers_obj}},
            )
        self.assertEqual(st2, 200)
        self.assertTrue(data2["success"])
        self.assertGreaterEqual(max_in_flight2, 3)
        self.assertEqual(
            [r["name"] for r in data2["results"]],
            ["probe-1", "probe-fail", "probe-2", "probe-3"],
        )
        self.assertFalse(data2["results"][1]["ok"])
        self.assertIn("json branch failure", data2["results"][1]["error"])

        # 3. Negative control: PermissionError from probe_server_config -> HTTP 403 in both branches
        def fake_probe_perm(cfg, **kwargs):
            if cfg["name"] == "probe-2":
                raise PermissionError("vault scope denied during probe")
            time.sleep(0.05)
            return {
                "name": cfg["name"],
                "transport": cfg.get("transport", "stdio"),
                "ok": True,
                "tools_count": 0,
                "tools": [],
            }

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe_perm
        ):
            st_cfg_403, body_cfg_403 = self._req(
                "POST",
                "/api/mcp/probe",
                {"confirm": True, "config": {"mcpServers": servers_obj}},
            )
            st_json_403, body_json_403 = self._req(
                "POST",
                "/api/mcp/probe",
                {"confirm": True, "mcp_json": {"mcpServers": servers_obj}},
            )
        self.assertEqual(st_cfg_403, 403)
        self.assertFalse(body_cfg_403["success"])
        self.assertIn("vault scope denied", body_cfg_403["error"])
        self.assertEqual(st_json_403, 403)
        self.assertFalse(body_json_403["success"])
        self.assertIn("vault scope denied", body_json_403["error"])

    def test_saved_servers_probe_parallel_ordered_isolated_403_filtering_and_empty(
        self,
    ):
        delay_sec = 0.15
        saved_servers = [
            {
                "name": "saved-1",
                "command": "npx -y s1",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-fail",
                "command": "npx -y sfail",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-2",
                "command": "npx -y s2",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-3",
                "command": "npx -y s3",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-disabled",
                "command": "npx -y sdisabled",
                "transport": "stdio",
                "enabled": False,
            },
        ]
        self._cfg_path.write_text(json.dumps(saved_servers), encoding="utf-8")

        # 1. Parallel overlap, speedup, deterministic order, and isolated per-server failure
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()

        def fake_probe(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            nonlocal in_flight, max_in_flight
            name = cfg["name"]
            with lock:
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                if name == "saved-fail":
                    time.sleep(delay_sec)
                    raise RuntimeError("simulated saved probe failure")
                barrier.wait()
                time.sleep(delay_sec)
                return {
                    "name": name,
                    "transport": cfg.get("transport", "stdio"),
                    "ok": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 1,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "tools": [],
                }
            finally:
                with lock:
                    in_flight -= 1

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe
        ):
            t0 = time.monotonic()
            st, data = self._req("POST", "/api/mcp/probe", {"confirm": True})
            elapsed = time.monotonic() - t0

        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["probed_count"], 4)
        self.assertGreaterEqual(max_in_flight, 3)
        # Sequential 4 * 0.15s = 0.60s; parallel should complete well under 0.50s
        self.assertLess(elapsed, 0.50)
        self.assertEqual(
            [r["name"] for r in data["results"]],
            ["saved-1", "saved-fail", "saved-2", "saved-3"],
        )
        self.assertTrue(data["results"][0]["ok"])
        self.assertFalse(data["results"][1]["ok"])
        self.assertEqual(data["results"][1]["transport"], "stdio")
        self.assertEqual(data["results"][1]["tools_count"], 0)
        self.assertEqual(data["results"][1]["tools"], [])
        self.assertIn("simulated saved probe failure", data["results"][1]["error"])
        self.assertTrue(data["results"][2]["ok"])
        self.assertTrue(data["results"][3]["ok"])

        # 2. Negative control: PermissionError during upfront vault validation -> HTTP 403 before any probe runs
        probe_called = False

        def fail_if_probed(*args, **kwargs):
            nonlocal probe_called
            probe_called = True
            raise AssertionError("probe should not run after upfront 403")

        def fake_validate(srv_cfg, **kwargs):
            if srv_cfg["name"] == "saved-2":
                raise PermissionError("vault scope denied upfront")

        with (
            mock.patch.object(
                self.bs._mcp_hub,
                "validate_server_vault_scopes",
                side_effect=fake_validate,
            ),
            mock.patch.object(
                self.bs._mcp_hub,
                "probe_server_configs",
                side_effect=fail_if_probed,
            ),
        ):
            st_val_403, body_val_403 = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_val_403, 403)
        self.assertFalse(body_val_403["success"])
        self.assertIn("vault scope denied upfront", body_val_403["error"])
        self.assertFalse(probe_called)

        # 3. Negative control: PermissionError during probe_server_config -> HTTP 403
        def fake_probe_perm(cfg, **kwargs):
            if cfg["name"] == "saved-2":
                raise PermissionError("vault scope denied during saved probe")
            time.sleep(0.05)
            return {
                "name": cfg["name"],
                "transport": cfg.get("transport", "stdio"),
                "ok": True,
                "tools_count": 0,
                "tools": [],
            }

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe_perm
        ):
            st_probe_403, body_probe_403 = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_probe_403, 403)
        self.assertFalse(body_probe_403["success"])
        self.assertIn("vault scope denied during saved probe", body_probe_403["error"])

        # 4. Single-server name filtering (including unknown server -> 404)
        probed_names: list[str] = []

        def fake_single_probe(cfg, **kwargs):
            probed_names.append(cfg["name"])
            return {
                "name": cfg["name"],
                "transport": cfg.get("transport", "stdio"),
                "ok": True,
                "tools_count": 2,
                "tools": [],
            }

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_single_probe
        ):
            st_single, data_single = self._req(
                "POST", "/api/mcp/probe", {"confirm": True, "name": "saved-2"}
            )
            st_missing, data_missing = self._req(
                "POST", "/api/mcp/probe", {"confirm": True, "name": "no-such-server"}
            )
        self.assertEqual(st_single, 200)
        self.assertTrue(data_single["success"])
        self.assertEqual(data_single["probed_count"], 1)
        self.assertEqual(probed_names, ["saved-2"])
        self.assertEqual([r["name"] for r in data_single["results"]], ["saved-2"])
        self.assertEqual(st_missing, 404)
        self.assertFalse(data_missing["success"])
        self.assertIn("Unknown MCP server", data_missing["error"])

        # 5. Empty saved-server list -> skips probe_server_configs and returns 0 results
        self._cfg_path.write_text(json.dumps([]), encoding="utf-8")
        with mock.patch.object(
            self.bs._mcp_hub,
            "probe_server_configs",
            side_effect=AssertionError("probe_server_configs must not be called"),
        ):
            st_empty, data_empty = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_empty, 200)
        self.assertTrue(data_empty["success"])
        self.assertEqual(data_empty["probed_count"], 0)
        self.assertEqual(data_empty["results"], [])

    def test_bulk_import_parallel_vault_before_connect_dedup_order_and_speedup(self):
        self._cfg_path.write_text(json.dumps([]), encoding="utf-8")
        delay_sec = 0.15
        barrier = threading.Barrier(3, timeout=3.0)
        events: list[str] = []
        events_lock = threading.Lock()
        in_flight = 0
        max_in_flight = 0

        orig_set_secret = self.bs._mcp_vault.set_secret
        orig_save = self.bs.save_mcp_servers

        def tracked_set_secret(*args, **kwargs):
            with events_lock:
                events.append(f"vault:{args[0]}")
            return orig_set_secret(*args, **kwargs)

        def tracked_save(servers):
            with events_lock:
                events.append("save")
            return orig_save(servers)

        def fake_connect(cfg, confirm_fn=None, allow_unpinned=False):
            nonlocal in_flight, max_in_flight
            name = cfg["name"]
            with events_lock:
                events.append(f"connect:{name}")
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                if name == "imp-fail":
                    time.sleep(delay_sec)
                    raise RuntimeError("import connect failed")
                barrier.wait()
                time.sleep(delay_sec)
                return {
                    "name": name,
                    "connected": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 3,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "read_only": True,
                    "lockdown_mode": True,
                }
            finally:
                with events_lock:
                    in_flight -= 1

        secret_a = "sk_" + "importSecretAlpha" + "11223344"
        secret_b = "sk_" + "importSecretBeta" + "55667788"
        import_payload = {
            "confirm": True,
            "connect_now": True,
            "mcp_json": {
                "mcpServers": {
                    "imp-1": {
                        "command": "npx",
                        "args": ["-y", "imp1-mcp"],
                        "env": {"API_TOKEN": secret_a},
                    },
                    "imp-fail": {
                        "command": "npx",
                        "args": ["-y", "impfail-mcp"],
                    },
                    "imp-2": {
                        "command": "npx",
                        "args": ["-y", "imp2-mcp"],
                        "env": {"API_TOKEN": secret_b},
                    },
                    "imp-3": {
                        "command": "npx",
                        "args": ["-y", "imp3-mcp"],
                    },
                }
            },
        }
        with (
            mock.patch.object(
                self.bs._mcp_vault, "set_secret", side_effect=tracked_set_secret
            ),
            mock.patch.object(self.bs, "save_mcp_servers", side_effect=tracked_save),
            mock.patch.object(
                self.bs._mcp_hub, "connect_server_config", side_effect=fake_connect
            ),
        ):
            t0 = time.monotonic()
            st, data = self._req("POST", "/api/mcp/import", import_payload)
            elapsed = time.monotonic() - t0

        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["imported_count"], 4)
        self.assertEqual(data["connected_count"], 3)
        self.assertGreaterEqual(max_in_flight, 3)
        self.assertLess(elapsed, 0.50)
        self.assertEqual(
            [r["name"] for r in data["results"]],
            ["imp-1", "imp-fail", "imp-2", "imp-3"],
        )
        self.assertTrue(data["results"][0]["connected"])
        self.assertEqual(data["results"][0]["tools_count"], 3)
        self.assertFalse(data["results"][1]["connected"])
        self.assertIn("import connect failed", data["results"][1]["error"])
        self.assertTrue(data["results"][2]["connected"])
        self.assertTrue(data["results"][3]["connected"])

        # All vault writes must precede every connect, and save must occur after connects
        vault_indices = [i for i, ev in enumerate(events) if ev.startswith("vault:")]
        connect_indices = [
            i for i, ev in enumerate(events) if ev.startswith("connect:")
        ]
        save_indices = [i for i, ev in enumerate(events) if ev == "save"]
        self.assertEqual(len(vault_indices), 2)
        self.assertEqual(len(connect_indices), 4)
        self.assertEqual(len(save_indices), 1)
        self.assertLess(max(vault_indices), min(connect_indices))
        self.assertLess(max(connect_indices), save_indices[0])

        # Duplicate server names: only the final entry per name is connected
        dup_connected: list[str] = []
        dup_parsed = [
            {
                "name": "dup-srv",
                "command": "npx -y old-dup",
                "transport": "stdio",
                "valid": True,
                "env": {},
                "headers": {},
                "secret_env": {},
                "secret_headers": {},
            },
            {
                "name": "other-srv",
                "command": "npx -y other-mcp",
                "transport": "stdio",
                "valid": True,
                "env": {},
                "headers": {},
                "secret_env": {},
                "secret_headers": {},
            },
            {
                "name": "dup-srv",
                "command": "npx -y new-dup",
                "transport": "stdio",
                "valid": True,
                "env": {},
                "headers": {},
                "secret_env": {},
                "secret_headers": {},
            },
        ]

        def fake_dup_connect(cfg, confirm_fn=None, allow_unpinned=False):
            dup_connected.append(f"{cfg['name']}:{cfg['command']}")
            return {
                "name": cfg["name"],
                "connected": True,
                "tools_count": 1,
            }

        with (
            mock.patch.object(
                self.bs._mcp_hub_mod,
                "parse_mcp_json_config",
                return_value=dup_parsed,
            ),
            mock.patch.object(
                self.bs._mcp_hub, "connect_server_config", side_effect=fake_dup_connect
            ),
        ):
            st_dup, data_dup = self._req(
                "POST",
                "/api/mcp/import",
                {"confirm": True, "connect_now": True, "mcp_json": {"mcpServers": {}}},
            )
        self.assertEqual(st_dup, 200)
        self.assertEqual(data_dup["connected_count"], 2)
        self.assertEqual(
            sorted(dup_connected),
            ["dup-srv:npx -y new-dup", "other-srv:npx -y other-mcp"],
        )
        self.assertFalse(data_dup["results"][0]["connected"])
        self.assertTrue(data_dup["results"][1]["connected"])
        self.assertTrue(data_dup["results"][2]["connected"])


class TestMCPHubBatchHelpers(unittest.TestCase):
    """Direct unit tests for MCPHubManager.connect_server_configs and probe_server_configs."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        td = Path(self._tmpdir.name)
        self.vault = mcp_hub.MCPVaultManager(vault_path=td / "mcp_vault.json")
        self.hub = mcp_hub.MCPHubManager(
            config_path=td / "mcp_servers.json",
            vault=self.vault,
            offline_check_fn=lambda: True,
        )

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_connect_server_configs_bounded_workers_dedup_order_and_isolation(self):
        # 1. Verify worker pool is capped at MAX_BATCH_WORKERS (8) even with 12 servers
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()

        def slow_connect(cfg, confirm_fn=None, allow_unpinned=False):
            nonlocal in_flight, max_in_flight
            with lock:
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                time.sleep(0.06)
                return {"name": cfg["name"], "connected": True, "tools_count": 1}
            finally:
                with lock:
                    in_flight -= 1

        many_cfgs = [
            {"name": f"srv-{i}", "command": f"npx -y srv-{i}"} for i in range(12)
        ]
        with mock.patch.object(
            self.hub, "connect_server_config", side_effect=slow_connect
        ):
            results = self.hub.connect_server_configs(many_cfgs)

        self.assertEqual([r["name"] for r in results], [f"srv-{i}" for i in range(12)])
        self.assertTrue(all(r["connected"] for r in results))
        self.assertGreaterEqual(max_in_flight, 2)
        self.assertLessEqual(max_in_flight, self.hub.MAX_BATCH_WORKERS)

        # 2. Verify duplicate server names connect only the final entry and isolate failures
        seen_cmds: list[str] = []

        def dedup_connect(cfg, confirm_fn=None, allow_unpinned=False):
            seen_cmds.append(cfg["command"])
            if cfg["name"] == "bad":
                raise RuntimeError("boom")
            return {"name": cfg["name"], "connected": True, "tools_count": 2}

        dup_cfgs = [
            {"name": "alpha", "command": "npx -y alpha-v1"},
            {"name": "bad", "command": "npx -y bad-v1"},
            {"name": "alpha", "command": "npx -y alpha-v2"},
        ]
        with mock.patch.object(
            self.hub, "connect_server_config", side_effect=dedup_connect
        ):
            dup_results = self.hub.connect_server_configs(dup_cfgs)

        self.assertEqual(len(dup_results), 3)
        self.assertFalse(dup_results[0]["connected"])
        self.assertFalse(dup_results[1]["connected"])
        self.assertIn("boom", dup_results[1]["error"])
        self.assertTrue(dup_results[2]["connected"])
        self.assertEqual(sorted(seen_cmds), ["npx -y alpha-v2", "npx -y bad-v1"])

    def test_probe_server_configs_permission_error_cancellation_and_timeout(self):
        # 1. PermissionError cancels pending work and propagates cleanly
        started = threading.Event()
        release = threading.Event()

        def probe_with_perm(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            if cfg["name"] == "perm-denied":
                started.wait(timeout=1.0)
                raise PermissionError("cross-server secret denied")
            started.set()
            release.wait(timeout=2.0)
            return {"name": cfg["name"], "ok": True, "tools_count": 0, "tools": []}

        cfgs = [
            {"name": "slow-1", "command": "npx -y s1"},
            {"name": "perm-denied", "command": "npx -y s2"},
            {"name": "queued-3", "command": "npx -y s3"},
        ]
        try:
            with mock.patch.object(
                self.hub, "probe_server_config", side_effect=probe_with_perm
            ):
                t0 = time.monotonic()
                with self.assertRaises(PermissionError):
                    self.hub.probe_server_configs(cfgs, max_workers=2)
                elapsed = time.monotonic() - t0
            # Must return promptly without waiting for the 2s slow worker
            self.assertLess(elapsed, 1.0)
        finally:
            release.set()

        # 2. Per-server TimeoutError is isolated into ok=False result preserving order
        def probe_with_timeout(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            if cfg["name"] == "timed-out":
                raise TimeoutError("MCP probe for 'timed-out' timed out after 15s.")
            return {
                "name": cfg["name"],
                "transport": "stdio",
                "ok": True,
                "tools_count": 1,
                "tools": [],
            }

        with mock.patch.object(
            self.hub, "probe_server_config", side_effect=probe_with_timeout
        ):
            res = self.hub.probe_server_configs(
                [
                    {"name": "fast-a", "command": "npx -y a"},
                    {"name": "timed-out", "command": "npx -y b"},
                    {"name": "fast-c", "command": "npx -y c"},
                ]
            )
        self.assertEqual([r["name"] for r in res], ["fast-a", "timed-out", "fast-c"])
        self.assertTrue(res[0]["ok"])
        self.assertFalse(res[1]["ok"])
        self.assertIn("timed out", res[1]["error"])
        self.assertTrue(res[2]["ok"])


if __name__ == "__main__":
    unittest.main()
