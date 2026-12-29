"""Unit & bridge API tests for inline MCP chat approval cards, session-scoped tool grants,
ToolFirewall denial logging, and Inspector per-tool policy toggles (T185).
"""

from __future__ import annotations

import http.client
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401
import mcp_client
import mcp_hub
from capabilities import PermissionDenied

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class _FakePolicyTransport(mcp_client.MCPTransport):
    """Deterministic in-process MCPTransport with READ, WRITE, and DESTRUCTIVE tools."""

    def __init__(self):
        self.closed = False
        self.calls: list[tuple[str, dict]] = []
        self._tools = [
            {
                "name": "get_issue",
                "description": "Read a GitHub issue.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"repo": {"type": "string"}},
                    "required": ["repo"],
                },
                "annotations": {"readOnlyHint": True},
            },
            {
                "name": "create_issue",
                "description": "Create a new GitHub issue.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "repo": {"type": "string"},
                        "title": {"type": "string"},
                    },
                    "required": ["repo", "title"],
                },
                "annotations": {"readOnlyHint": False},
            },
            {
                "name": "delete_branch",
                "description": "Delete a remote branch.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"branch": {"type": "string"}},
                    "required": ["branch"],
                },
                "annotations": {"destructiveHint": True},
            },
        ]

    def send_request(self, method: str, params=None):
        params = params or {}
        if method == "initialize":
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "github-mcp", "version": "1.8.2"},
            }
        if method == "tools/list":
            return {"tools": list(self._tools)}
        if method == "tools/call":
            tname = str(params.get("name", ""))
            targs = dict(params.get("arguments") or {})
            self.calls.append((tname, targs))
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"ok:{tname}:{json.dumps(targs, sort_keys=True)}",
                    }
                ],
                "isError": False,
            }
        return {}

    def close(self) -> None:
        self.closed = True


class TestMCPPolicyAndSessionApprovals(unittest.TestCase):
    """Tests for MCPClient discovered_tools/apply_policy and MCPHubManager session grants."""

    def _make_hub_with_client(self, policy: mcp_client.MCPServerPolicy | None = None):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        cfg_path = Path(td.name) / "mcp_servers.json"
        hub = mcp_hub.MCPHubManager(config_path=cfg_path)
        transport = _FakePolicyTransport()
        client = mcp_client.MCPClient(
            name="github-mcp",
            transport=transport,
            policy=policy or mcp_client.MCPServerPolicy(),
        )
        client.initialize()
        client.list_tools(apply_policy=True)
        hub.register_client_for_session(client)
        self.addCleanup(lambda: hub.disconnect_server("github-mcp"))
        return hub, client, transport

    def test_discovered_tools_preserved_while_model_prompts_filter_disabled(self):
        hub, client, _transport = self._make_hub_with_client(
            mcp_client.MCPServerPolicy(excluded_tools=("delete_branch",))
        )
        # list_tools(apply_policy=True) keeps only permitted tools in available_tools
        self.assertEqual(
            sorted(client.available_tools.keys()), ["create_issue", "get_issue"]
        )
        # discovered_tools retains all 3 tools for Inspector display
        self.assertEqual(
            sorted(client.discovered_tools.keys()),
            ["create_issue", "delete_branch", "get_issue"],
        )

        # Model-facing ToolIndex queries omit disabled tools
        model_tools = hub.tool_index.search_tools(
            server="github-mcp", include_schema=True, include_disabled=False
        )
        self.assertEqual(
            sorted(t["tool"] for t in model_tools), ["create_issue", "get_issue"]
        )
        openai_tools = hub.tool_index.to_openai_function_tools(server="github-mcp")
        self.assertEqual(
            sorted(t["function"]["name"] for t in openai_tools),
            ["github-mcp__create_issue", "github-mcp__get_issue"],
        )

        # Inspector query with include_disabled=True returns all tools with policy status
        inspector_tools = hub.tool_index.search_tools(
            server="github-mcp", include_schema=True, include_disabled=True
        )
        by_name = {t["tool"]: t for t in inspector_tools}
        self.assertEqual(
            sorted(by_name.keys()), ["create_issue", "delete_branch", "get_issue"]
        )
        self.assertTrue(by_name["get_issue"]["enabled"])
        self.assertFalse(by_name["delete_branch"]["enabled"])
        self.assertTrue(by_name["delete_branch"]["excluded"])

        # Negative control: disabled tool is rejected by MCPClient.call_tool
        with self.assertRaises(PermissionDenied):
            client.call_tool(
                "delete_branch", {"branch": "tmp"}, confirm=lambda _r: True
            )

        # Live policy update re-enables delete_branch and disables create_issue
        updated = hub.update_server_policy(
            "github-mcp",
            {
                "name": "github-mcp",
                "command": "echo ok",
                "excluded_tools": ["create_issue"],
            },
        )
        self.assertTrue(updated)
        self.assertEqual(
            sorted(client.available_tools.keys()), ["delete_branch", "get_issue"]
        )
        with self.assertRaises(PermissionDenied):
            client.call_tool(
                "create_issue", {"repo": "a/b", "title": "t"}, confirm=lambda _r: True
            )

    def test_session_approval_flow_and_policy_override_negative_controls(self):
        hub, client, transport = self._make_hub_with_client()

        # Without confirm or session grant, destructive tool raises PermissionDenied
        with self.assertRaises(PermissionDenied):
            hub.execute_tool(
                "github-mcp", "delete_branch", {"branch": "old"}, confirm=None
            )

        # Always Allow (Session) executes once and grants session approval for (server, tool)
        res1 = hub.execute_tool(
            "github-mcp",
            "delete_branch",
            {"branch": "old-1"},
            confirm=lambda _req: True,
            allow_session=True,
        )
        self.assertFalse(res1.is_error)
        self.assertTrue(hub.is_tool_session_approved("github-mcp", "delete_branch"))

        # Subsequent call to same (server, tool) executes without re-prompting
        res2 = hub.execute_tool(
            "github-mcp", "delete_branch", {"branch": "old-2"}, confirm=None
        )
        self.assertFalse(res2.is_error)
        self.assertEqual(len(transport.calls), 2)

        # Different tool on same server is NOT covered by session grant
        with self.assertRaises(PermissionDenied):
            hub.execute_tool(
                "github-mcp",
                "create_issue",
                {"repo": "a/b", "title": "t"},
                tainted=True,
                confirm=None,
            )

        # Negative control 1: lockdown_mode overrides session approval
        client.apply_policy(mcp_client.MCPServerPolicy(lockdown_mode=True))
        with self.assertRaises(PermissionDenied):
            hub.execute_tool(
                "github-mcp", "delete_branch", {"branch": "old-3"}, confirm=None
            )

        # Negative control 2: read_only overrides session approval
        client.apply_policy(mcp_client.MCPServerPolicy(read_only=True))
        with self.assertRaises(PermissionDenied):
            hub.execute_tool(
                "github-mcp", "delete_branch", {"branch": "old-4"}, confirm=None
            )

        # Restore permissive policy, then verify disconnect clears session grants
        client.apply_policy(mcp_client.MCPServerPolicy())
        self.assertTrue(hub.is_tool_session_approved("github-mcp", "delete_branch"))
        hub.disconnect_server("github-mcp")
        self.assertFalse(hub.is_tool_session_approved("github-mcp", "delete_branch"))


class TestMCPBridgeApprovalAndToolToggleEndpoints(unittest.TestCase):
    """End-to-end HTTP bridge tests for /api/mcp/call_tool, /api/mcp/toggle, and /api/mcp/tools."""

    @classmethod
    def setUpClass(cls):
        import desktop.bridge_server as bs

        cls.bs = bs

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self._cfg_path = Path(self._td.name) / "mcp_servers.json"
        self._initial_servers = [
            {
                "name": "github-mcp",
                "command": "echo ok",
                "transport": "stdio",
                "enabled": True,
                "read_only": False,
                "lockdown_mode": False,
                "excluded_tools": [],
                "allowed_tools": [],
            }
        ]
        self._cfg_path.write_text(json.dumps(self._initial_servers), encoding="utf-8")

        self._hub = mcp_hub.MCPHubManager(config_path=self._cfg_path)
        self._transport = _FakePolicyTransport()
        self._client = mcp_client.MCPClient(
            name="github-mcp",
            transport=self._transport,
            policy=mcp_client.MCPServerPolicy(),
        )
        self._client.initialize()
        self._client.list_tools(apply_policy=True)
        self._hub.register_client_for_session(self._client)

        self._patches = [
            mock.patch.object(self.bs, "_mcp_hub", self._hub),
            mock.patch.object(
                self.bs,
                "load_mcp_servers",
                side_effect=lambda: json.loads(
                    self._cfg_path.read_text(encoding="utf-8")
                ),
            ),
            mock.patch.object(
                self.bs,
                "save_mcp_servers",
                side_effect=lambda srvs: (
                    self._cfg_path.write_text(json.dumps(srvs), encoding="utf-8")
                    or True
                ),
            ),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: self._hub.disconnect_server("github-mcp"))

        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self.bs.PAIBridgeHandler
        )
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.addCleanup(self._server.shutdown)
        self.addCleanup(self._server.server_close)

    def _req(self, method: str, path: str, body: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        headers = {"X-PAI-Token": self.bs.PAI_BRIDGE_TOKEN}
        raw = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            raw = json.dumps(body).encode("utf-8")
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, data

    def test_call_tool_deny_logs_firewall_blocked_event(self):
        status, data = self._req(
            "POST",
            "/api/mcp/call_tool",
            {
                "server": "github-mcp",
                "tool": "create_issue",
                "arguments": {"repo": "hugur/core", "title": "test"},
                "tainted": True,
                "deny": True,
                "reason": "Denied by user in chat",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertTrue(data["denied"])
        self.assertEqual(data["status"], "denied")
        self.assertEqual(len(self._transport.calls), 0)

        fw_status, fw_data = self._req("GET", "/api/mcp/firewall")
        self.assertEqual(fw_status, 200)
        events = fw_data["events"]
        self.assertTrue(len(events) >= 1)
        latest = events[0]
        self.assertEqual(latest["server"], "github-mcp")
        self.assertEqual(latest["tool"], "create_issue")
        self.assertFalse(latest["allowed"])
        self.assertIn("Denied", latest["reason"])

    def test_call_tool_allow_session_and_toggle_excluded_tools_end_to_end(self):
        # 1. Always Allow (Session) via /api/mcp/call_tool
        st, d = self._req(
            "POST",
            "/api/mcp/call_tool",
            {
                "server": "github-mcp",
                "tool": "delete_branch",
                "arguments": {"branch": "stale"},
                "confirm": True,
                "allow_session": True,
            },
        )
        self.assertEqual(st, 200)
        self.assertTrue(d["success"])
        self.assertTrue(d["session_approved"])

        # Subsequent call without confirm succeeds via session approval
        st2, d2 = self._req(
            "POST",
            "/api/mcp/call_tool",
            {
                "server": "github-mcp",
                "tool": "delete_branch",
                "arguments": {"branch": "stale-2"},
            },
        )
        self.assertEqual(st2, 200)
        self.assertTrue(d2["success"])

        # 2. Negative control: /api/mcp/toggle without confirm: true must return 403
        st_no_confirm, _ = self._req(
            "POST",
            "/api/mcp/toggle",
            {
                "name": "github-mcp",
                "excluded_tools": ["delete_branch"],
            },
        )
        self.assertEqual(st_no_confirm, 403)

        # 3. Negative control: invalid non-list excluded_tools must return 400
        st_bad_type, _ = self._req(
            "POST",
            "/api/mcp/toggle",
            {
                "name": "github-mcp",
                "excluded_tools": "delete_branch",
                "confirm": True,
            },
        )
        self.assertEqual(st_bad_type, 400)

        # 4. Toggle delete_branch OFF with confirm: true
        st_tog, d_tog = self._req(
            "POST",
            "/api/mcp/toggle",
            {
                "name": "github-mcp",
                "excluded_tools": ["delete_branch"],
                "confirm": True,
            },
        )
        self.assertEqual(st_tog, 200)
        self.assertTrue(d_tog["success"])
        persisted = json.loads(self._cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted[0]["excluded_tools"], ["delete_branch"])

        # 5. Live policy updated: /api/mcp/tools?include_disabled=1 includes it as disabled,
        # while default /api/mcp/tools omits it
        _, tools_default = self._req("GET", "/api/mcp/tools?server=github-mcp")
        self.assertEqual(
            sorted(t["tool"] for t in tools_default["tools"]),
            ["create_issue", "get_issue"],
        )
        _, tools_inspector = self._req(
            "GET", "/api/mcp/tools?server=github-mcp&include_disabled=1"
        )
        insp_map = {t["tool"]: t for t in tools_inspector["tools"]}
        self.assertIn("delete_branch", insp_map)
        self.assertFalse(insp_map["delete_branch"]["enabled"])
        self.assertTrue(insp_map["delete_branch"]["excluded"])

        # 6. Negative control: excluded tool is rejected by /api/mcp/call_tool even with confirm: true
        st_blocked, d_blocked = self._req(
            "POST",
            "/api/mcp/call_tool",
            {
                "server": "github-mcp",
                "tool": "delete_branch",
                "arguments": {"branch": "main"},
                "confirm": True,
            },
        )
        self.assertEqual(st_blocked, 403)
        self.assertFalse(d_blocked["success"])


class TestMCPApprovalAndInspectorFrontendContracts(unittest.TestCase):
    """Static UI contract checks for inline approval card and Inspector per-tool switches."""

    def test_app_js_inline_approval_card_and_inspector_toggles(self):
        from _desktop_sources import read_desktop_ui_js

        app_js = read_desktop_ui_js(REPO_ROOT)

        # Inline approval card has collapsible JSON args + 3 buttons, no showPaiConfirm modal
        self.assertIn("MCP Tool Approval Required", app_js)
        self.assertIn("Arguments (JSON)", app_js)
        self.assertIn("btn-approve-mcp-tool", app_js)
        self.assertIn("btn-always-allow-mcp-tool", app_js)
        self.assertIn("btn-deny-mcp-tool", app_js)
        self.assertIn("Always Allow (Session)", app_js)
        self.assertIn("allow_session:", app_js)
        self.assertIn("deny: true", app_js)

        # Inspector renders per-tool switches and enabled counter, fetching include_disabled=1
        self.assertIn("/api/mcp/tools?limit=100&include_disabled=1", app_js)
        self.assertIn("mcp-inspector-tools-counter", app_js)
        self.assertIn("mcp-tool-switch", app_js)
        self.assertIn("async toggleMcpTool(serverName, toolName, nextEnabled)", app_js)


if __name__ == "__main__":
    unittest.main()
