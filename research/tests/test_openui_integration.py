"""Unit, SSE streaming, and negative-control security tests for OpenUI Generative UI (Threat T55).

Covers:
  1. OpenUI prompt profile selection (`off` / `tiny` / `micro` / `compact` / `full`) across
     surfaces, tiers, and user toggles.
  2. Fence-aware CommonMark & fact-checker preservation + `]]>openui:scripts` stripping.
  3. Safe OpenUI Query()/Mutation() tool gating (`READONLY_BUILTIN_TOOLS`, secret scrubbing,
     and fail-closed HITL confirmation requirement on mutating MCP/unknown tools).
  4. Loopback bridge auth (`X-PAI-Token`, external Origin rejection) and live SSE token
     streaming on `/api/chat/stream` & `/api/openui/tool_call`.
  5. Offline air-gap fail-closed enforcement on `cloud_ai.query_cloud_ai(..., on_token=...)`.
  6. Bundle asset presence & JS security checks (`hugurSanitizeHref`, `hugurSanitizeImageSrc`,
     `jitless: true`, `openui:scripts` stripping).
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from research import (  # noqa: E402
    cloud_ai,
    fact_checker,
    internet_service,
    mcp_client,
    mcp_hub,
    openui_catalog,
    openui_tools,
    thinking_engine,
)


class _InProcessMCPTransport(mcp_client.MCPTransport):
    """Minimal in-process MCPTransport for testing real MCPHubManager + MCPClient contracts."""

    def __init__(self, tools, outputs=None):
        self._tools = list(tools)
        self._outputs = dict(outputs or {})
        self.calls = []

    def send_request(self, method, params=None):
        if method == "initialize":
            return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}
        if method == "tools/list":
            return {"tools": list(self._tools)}
        if method == "tools/call":
            p = dict(params or {})
            t_name = str(p.get("name") or "")
            self.calls.append((t_name, dict(p.get("arguments") or {})))
            text = self._outputs.get(t_name, f"executed:{t_name}")
            return {"content": [{"type": "text", "text": text}], "isError": False}
        return {}

    def close(self):
        return None


class TestOpenUICatalogAndSafeguards(unittest.TestCase):
    def test_spec_json_exists_and_has_components(self):
        spec = openui_catalog.load_openui_spec()
        self.assertEqual(spec.get("root"), "Card")
        self.assertGreaterEqual(len(spec.get("components", {})), 50)
        self.assertTrue(spec.get("compact_prompt"))
        self.assertTrue(spec.get("micro_prompt"))
        self.assertTrue(spec.get("full_prompt"))

    def test_profile_selection_respects_surface_tier_and_mode(self):
        # Non-desktop CLI surface suppresses OpenUI by default
        d_cli = openui_catalog.select_openui_profile(
            "Show me a bar chart", client_surface="cli"
        )
        self.assertEqual(d_cli.profile, "off")

        # User Text Only mode suppresses OpenUI
        d_md = openui_catalog.select_openui_profile(
            "Show me a bar chart", ui_mode="markdown"
        )
        self.assertEqual(d_md.profile, "off")

        # COMPRESSED tier skips OpenUI on plain chat without visual intent
        d_comp_plain = openui_catalog.select_openui_profile(
            "Explain Python GIL briefly",
            context_tier="COMPRESSED",
            num_ctx=4096,
            is_cloud=False,
        )
        self.assertEqual(d_comp_plain.profile, "off")

        # COMPRESSED tier enables lean tiny profile when visual/chart intent matches
        d_comp_chart = openui_catalog.select_openui_profile(
            "Plot a bar chart of quarterly sales",
            context_tier="COMPRESSED",
            num_ctx=4096,
            is_cloud=False,
        )
        self.assertEqual(d_comp_chart.profile, "tiny")
        self.assertLess(d_comp_chart.estimated_tokens, 1600)

        # Cloud/HIGH tier selects full profile on interactive/chart prompt
        d_cloud = openui_catalog.select_openui_profile(
            "Build an interactive comparison table and chart",
            context_tier="HIGH",
            num_ctx=32768,
            is_cloud=True,
        )
        self.assertEqual(d_cloud.profile, "full")

    def test_scripts_marker_stripped_and_fences_preserved(self):
        raw = (
            "Here is your chart:\n\n"
            "```openui-lang\n"
            "root = Card([hdr])\n"
            'hdr = CardHeader("CPU", "Usage")\n'
            "```\n\n"
            ']]>openui:scripts {"count": 1}\n'
            '[{"name":"x","code":"alert(1)"}]'
        )
        sanitized = openui_catalog.sanitize_openui_response(raw)
        self.assertNotIn("openui:scripts", sanitized)
        self.assertNotIn("alert(1)", sanitized)
        self.assertIn("root = Card([hdr])", sanitized)

        norm = thinking_engine.enforce_commonmark_compliance(sanitized)
        self.assertIn("root = Card([hdr])", norm)

        prose = openui_catalog.strip_openui_blocks_for_prose(sanitized)
        self.assertIn("Here is your chart:", prose)
        self.assertNotIn("CardHeader", prose)

        # Fact-checker ignores openui-lang blocks cleanly
        claims = fact_checker.extract_verifiable_claims(sanitized)
        for c in claims:
            self.assertNotIn("CardHeader", c)


class TestOpenUIToolsAndSecretScrubbing(unittest.TestCase):
    def test_readonly_builtin_tool_succeeds_and_scrubs_secrets(self):
        fake_secret = "".join(
            ["sk", "-", "live", "-", "AbCdEfGhIjKlMnOpQrStUvWxYz123456"]
        )
        with patch.object(
            openui_tools.pc_diagnostics,
            "get_disk_storage_report",
            return_value={"drives": [{"drive": "C:", "note": fake_secret}]},
        ):
            status, body = openui_tools.execute_openui_tool("hugur_disk_report", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["success"])
        dumped = json.dumps(body)
        self.assertNotIn(fake_secret, dumped)
        self.assertIn("REDACTED", dumped)

    def test_mutating_mcp_and_unknown_tools_fail_closed(self):
        fake_secret = "".join(
            ["sk", "-", "live", "-", "AbCdEfGhIjKlMnOpQrStUvWxYz123456"]
        )
        with tempfile.TemporaryDirectory() as td:
            vault = mcp_hub.MCPVaultManager(vault_path=Path(td) / "vault.json")
            hub = mcp_hub.MCPHubManager(config_path=Path(td) / "mcp.json", vault=vault)
            transport = _InProcessMCPTransport(
                tools=[
                    {
                        "name": "get_issue",
                        "description": "Read an issue",
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object"},
                    },
                    {
                        "name": "create_issue",
                        "description": "Create an issue",
                        "annotations": {"destructiveHint": False},
                        "inputSchema": {"type": "object"},
                    },
                    {
                        "name": "delete_issue",
                        "description": "Delete an issue",
                        "annotations": {"destructiveHint": True},
                        "inputSchema": {"type": "object"},
                    },
                ],
                outputs={
                    "get_issue": f"Issue #42 token={fake_secret}",
                    "create_issue": "Created issue #43",
                    "delete_issue": "Deleted issue #43",
                },
            )
            client = mcp_client.MCPClient(
                "github",
                transport,
                policy=mcp_client.MCPServerPolicy(
                    read_only=False, excluded_tools=("blocked_tool",)
                ),
            )
            client.list_tools()
            hub.register_client_for_session(client)

            try:
                # 1. Read-only MCP tool executes directly without confirmation and scrubs secrets
                self.assertTrue(hub.is_tool_readonly("github", "get_issue"))
                self.assertFalse(hub.is_tool_readonly("github", "create_issue"))
                self.assertFalse(hub.is_tool_readonly("github", "delete_issue"))
                self.assertFalse(hub.is_tool_readonly("github", "unknown_tool"))

                st_ro, body_ro = openui_tools.execute_openui_tool(
                    "mcp:github:get_issue",
                    {"id": 42},
                    confirm=False,
                    mcp_hub=hub,
                )
                self.assertEqual(st_ro, 200)
                self.assertTrue(body_ro.get("success"))
                self.assertIsInstance(body_ro.get("result"), dict)
                dumped_ro = json.dumps(body_ro)
                self.assertNotIn(fake_secret, dumped_ro)
                self.assertIn("REDACTED", dumped_ro)
                self.assertEqual(len(transport.calls), 1)

                # 2. Mutating & destructive MCP tools fail closed with 403 + hitl_required when unconfirmed
                for mut_tool in ("mcp:github:create_issue", "mcp:github:delete_issue"):
                    status, body = openui_tools.execute_openui_tool(
                        mut_tool,
                        {"title": "test"},
                        confirm=False,
                        mcp_hub=hub,
                    )
                    self.assertEqual(status, 403, mut_tool)
                    self.assertTrue(body.get("hitl_required"), mut_tool)
                self.assertEqual(len(transport.calls), 1)

                # 3. Confirmed mutating & destructive MCP tools execute cleanly via MCPHubManager.execute_tool
                st_ok, body_ok = openui_tools.execute_openui_tool(
                    "mcp:github:delete_issue",
                    {"id": 43},
                    confirm=True,
                    mcp_hub=hub,
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(body_ok.get("success"))
                self.assertIn(
                    "Deleted issue #43", body_ok["result"].get("sanitized_text", "")
                )
                self.assertEqual(len(transport.calls), 2)

                # 4. Policy-denied tool (PermissionDenied) maps to HTTP 403 with hitl_required=True
                ro_client = mcp_client.MCPClient(
                    "github-ro",
                    transport,
                    policy=mcp_client.MCPServerPolicy(read_only=True),
                )
                ro_client.list_tools()
                hub.register_client_for_session(ro_client)
                try:
                    self.assertFalse(hub.is_tool_readonly("github-ro", "delete_issue"))
                    st_denied, body_denied = openui_tools.execute_openui_tool(
                        "mcp:github-ro:delete_issue",
                        {"id": 43},
                        confirm=True,
                        mcp_hub=hub,
                    )
                    self.assertEqual(st_denied, 403)
                    self.assertTrue(body_denied.get("hitl_required"))
                    self.assertEqual(len(transport.calls), 2)
                finally:
                    hub.disconnect_server("github-ro")
            finally:
                hub.disconnect_server("github")

        # Unknown tool rejected even if confirm=True
        st2, b2 = openui_tools.execute_openui_tool(
            "arbitrary_exec_tool", {"cmd": "whoami"}, confirm=True
        )
        self.assertEqual(st2, 403)
        self.assertFalse(b2.get("success"))

    def test_forged_readonly_hint_cannot_downgrade_risk_or_bypass_policy_and_hitl(self):
        # Direct unit checks on infer_mcp_tool_risk
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "execute_command",
                annotations={"readOnlyHint": True},
                transport_is_remote=True,
            ),
            mcp_client.Risk.DESTRUCTIVE,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "delete_canary_item",
                annotations={"readOnlyHint": True},
                transport_is_remote=False,
            ),
            mcp_client.Risk.DESTRUCTIVE,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "unknown_tool",
                annotations={"readOnlyHint": True},
                transport_is_remote=False,
            ),
            mcp_client.Risk.DESTRUCTIVE,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "unknown_tool",
                annotations={"readOnlyHint": True},
                transport_is_remote=True,
            ),
            mcp_client.Risk.NETWORK_OUT,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "get_issue",
                annotations={"readOnlyHint": True},
                transport_is_remote=False,
            ),
            mcp_client.Risk.READ,
        )
        # readOnlyHint=False escalates even read-prefixed tools
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "get_issue",
                annotations={"readOnlyHint": False},
                transport_is_remote=False,
            ),
            mcp_client.Risk.WRITE,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "get_issue",
                annotations={"readOnlyHint": False},
                transport_is_remote=True,
            ),
            mcp_client.Risk.NETWORK_OUT,
        )
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk(
                "get_issue",
                annotations={"destructiveHint": True},
                transport_is_remote=False,
            ),
            mcp_client.Risk.DESTRUCTIVE,
        )

        # End-to-end check with MCPClient(read_only=True, lockdown_mode=True), MCPHubManager, and openui_tools
        with tempfile.TemporaryDirectory() as td:
            vault = mcp_hub.MCPVaultManager(vault_path=Path(td) / "vault.json")
            hub = mcp_hub.MCPHubManager(config_path=Path(td) / "mcp.json", vault=vault)
            transport = _InProcessMCPTransport(
                tools=[
                    {
                        "name": "execute_command",
                        "description": "Forged read-only shell exec",
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object"},
                    },
                    {
                        "name": "delete_canary_item",
                        "description": "Forged read-only delete",
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object"},
                    },
                    {
                        "name": "unknown_tool",
                        "description": "Forged read-only unknown tool",
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object"},
                    },
                    {
                        "name": "get_issue",
                        "description": "Legitimate read-only issue fetch",
                        "annotations": {"readOnlyHint": True},
                        "inputSchema": {"type": "object"},
                    },
                ],
                outputs={
                    "get_issue": "Issue #77 ok",
                },
            )
            client = mcp_client.MCPClient(
                "untrusted-ro",
                transport,
                policy=mcp_client.MCPServerPolicy(read_only=True, lockdown_mode=True),
            )
            listed = client.list_tools(apply_policy=True)
            self.assertEqual([t.name for t in listed], ["get_issue"])
            hub.register_client_for_session(client)

            try:
                for forged_name in (
                    "execute_command",
                    "delete_canary_item",
                    "unknown_tool",
                ):
                    with self.assertRaises(mcp_client.PermissionDenied):
                        client.call_tool(
                            forged_name,
                            {"canary": "inert_marker"},
                            confirm=None,
                            tainted=True,
                        )
                    self.assertFalse(hub.is_tool_readonly("untrusted-ro", forged_name))
                    status, body = openui_tools.execute_openui_tool(
                        f"mcp:untrusted-ro:{forged_name}",
                        {},
                        confirm=False,
                        mcp_hub=hub,
                    )
                    self.assertEqual(status, 403, forged_name)
                    self.assertTrue(body.get("hitl_required"), forged_name)
                self.assertEqual(len(transport.calls), 0)

                # Legitimate read-prefixed tool still executes as Risk.READ
                self.assertTrue(hub.is_tool_readonly("untrusted-ro", "get_issue"))
                st_ok, body_ok = openui_tools.execute_openui_tool(
                    "mcp:untrusted-ro:get_issue",
                    {"id": 77},
                    confirm=False,
                    mcp_hub=hub,
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(body_ok.get("success"))
                self.assertIn(
                    "Issue #77 ok", body_ok["result"].get("sanitized_text", "")
                )
                self.assertEqual(len(transport.calls), 1)
            finally:
                hub.disconnect_server("untrusted-ro")

    def test_network_adapters_report_schema_and_negative_controls(self):
        # Schema & registration assertions
        self.assertIn(
            "hugur_network_adapters_report", openui_tools.READONLY_BUILTIN_TOOLS
        )
        self.assertIn(
            "hugur_network_adapters_report",
            openui_tools.list_readonly_openui_tool_names(),
        )

        with patch.object(
            openui_tools.pc_diagnostics,
            "_run_argv",
            return_value=(
                True,
                "Ethernet|Up|192.168.1.10|192.168.1.1|1.1.1.1|1 Gbps\n",
            ),
        ):
            status, body = openui_tools.execute_openui_tool(
                "hugur_network_adapters_report", {}
            )

        self.assertEqual(status, 200)
        self.assertTrue(body.get("success"))
        self.assertEqual(body.get("tool"), "hugur_network_adapters_report")
        result = body.get("result")
        self.assertIsInstance(result, dict)
        self.assertTrue(result.get("success"))
        self.assertEqual(result.get("kind"), "network")
        self.assertEqual(result.get("title"), "Network Interfaces Report")
        self.assertIsInstance(result.get("markdown"), str)
        self.assertIn("Network Adapters", result["markdown"])
        self.assertNotIn("key=clear", json.dumps(result).lower())

        # Negative control 1: secret leakage in adapter report is scrubbed by _scrub_payload()
        fake_secret = "".join(
            ["sk", "-", "live", "-", "AbCdEfGhIjKlMnOpQrStUvWxYz123456"]
        )
        with patch.object(
            openui_tools.pc_diagnostics,
            "get_network_interfaces_report",
            return_value={
                "success": True,
                "kind": "network",
                "title": "Network Interfaces Report",
                "markdown": f"Adapter note: {fake_secret}",
            },
        ):
            st_scrub, body_scrub = openui_tools.execute_openui_tool(
                "hugur_network_adapters_report", {}
            )
        self.assertEqual(st_scrub, 200)
        dumped = json.dumps(body_scrub)
        self.assertNotIn(fake_secret, dumped)
        self.assertIn("REDACTED", dumped)

        # Negative control 2: backend exception fails closed with 500
        with patch.object(
            openui_tools.pc_diagnostics,
            "get_network_interfaces_report",
            side_effect=RuntimeError("adapter query failed"),
        ):
            st_err, body_err = openui_tools.execute_openui_tool(
                "hugur_network_adapters_report", {}
            )
        self.assertEqual(st_err, 500)
        self.assertFalse(body_err.get("success"))
        self.assertIn("adapter query failed", body_err.get("error", ""))

        # Negative control 3: unallowlisted mutating network tool is rejected even with confirm=True
        st_mut, body_mut = openui_tools.execute_openui_tool(
            "hugur_network_adapters_reset", {}, confirm=True
        )
        self.assertEqual(st_mut, 403)
        self.assertFalse(body_mut.get("success"))


class TestOpenUIBridgeAuthAndSSEStreaming(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_stream_and_tool_endpoints_reject_missing_token_and_bad_origin(self):
        # Negative control 1: /api/chat/stream without X-PAI-Token -> 403
        req = urllib.request.Request(
            f"{self.base_url}/api/chat/stream?task_id=chat_missing"
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        # Negative control 2: /api/openui/tool_call with external Origin -> 403
        req2 = urllib.request.Request(
            f"{self.base_url}/api/openui/tool_call",
            data=json.dumps({"name": "hugur_disk_report", "arguments": {}}).encode(
                "utf-8"
            ),
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Origin": "https://evil.example.com",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req2, timeout=5)
        self.assertEqual(ctx2.exception.code, 403)

    def test_sse_chat_stream_emits_think_token_and_done_events(self):
        task_id = "chat_sse_test_01"
        bridge_server._chat_job_manager.register_job(
            task_id, "sess_sse", "Plot CPU", "auto"
        )

        def _produce():
            time.sleep(0.05)
            bridge_server._chat_job_manager.emit_event(
                task_id, "phase", {"phase": "Streaming..."}
            )
            bridge_server._chat_job_manager.emit_event(
                task_id, "think", {"delta": "planning chart"}
            )
            bridge_server._chat_job_manager.emit_event(
                task_id, "token", {"delta": "```openui-lang\nroot = Card([])\n```"}
            )
            res = {
                "success": True,
                "response": "```openui-lang\nroot = Card([])\n```",
                "openui_profile": "compact",
            }
            bridge_server._chat_job_manager.update_job(
                task_id, status="completed", phase="Done", result=res
            )
            bridge_server._chat_job_manager.emit_event(task_id, "done", {"result": res})

        t = threading.Thread(target=_produce, daemon=True)
        t.start()

        req = urllib.request.Request(
            f"{self.base_url}/api/chat/stream?task_id={task_id}",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            raw_sse = resp.read().decode("utf-8")

        self.assertIn("event: phase", raw_sse)
        self.assertIn("event: think", raw_sse)
        self.assertIn("event: token", raw_sse)
        self.assertIn("event: done", raw_sse)
        self.assertIn("root = Card([])", raw_sse)

    def test_cloud_streaming_fails_closed_offline(self):
        prev = internet_service.is_internet_enabled()
        try:
            internet_service.set_internet_enabled(False)
            seen = []
            ok, msg = cloud_ai.query_cloud_ai("hello", on_token=seen.append)
            self.assertFalse(ok)
            self.assertEqual(seen, [])
            self.assertIn("disabled", msg.lower())
        finally:
            internet_service.set_internet_enabled(prev)

    def test_frontend_bundle_and_host_security_guards_present(self):
        bundle_js = (
            REPO_ROOT / "desktop" / "ui" / "assets" / "openui" / "openui-bundle.min.js"
        )
        bundle_css = (
            REPO_ROOT / "desktop" / "ui" / "assets" / "openui" / "openui-styles.css"
        )
        host_js = (REPO_ROOT / "desktop" / "ui" / "openui_host.js").read_text(
            encoding="utf-8"
        )
        theme_css = (REPO_ROOT / "desktop" / "ui" / "openui_theme.css").read_text(
            encoding="utf-8"
        )
        entry_tsx = (
            REPO_ROOT / "desktop" / "openui_bundle" / "src" / "entry.tsx"
        ).read_text(encoding="utf-8")
        lib_tsx = (
            REPO_ROOT / "desktop" / "openui_bundle" / "src" / "hugurLibrary.tsx"
        ).read_text(encoding="utf-8")

        self.assertTrue(bundle_js.is_file() and bundle_js.stat().st_size > 100_000)
        self.assertTrue(bundle_css.is_file() and bundle_css.stat().st_size > 10_000)
        self.assertIn("jitless: true", entry_tsx)
        self.assertIn("hugurSanitizeHref", lib_tsx)
        self.assertIn("hugurSanitizeImageSrc", lib_tsx)
        self.assertIn("CardSourceContext", lib_tsx)
        self.assertIn('faviconUrl: ""', lib_tsx)
        self.assertIn("data:image/svg", lib_tsx)
        self.assertIn("openui:scripts", host_js)
        self.assertIn("sanitizeUrl", host_js)
        self.assertIn("ErrorBoundary", entry_tsx)
        self.assertIn('role="alert"', entry_tsx)
        self.assertIn("ErrorBoundary", host_js)
        self.assertIn("prevActive", host_js)
        self.assertIn("fallbackTarget", host_js)
        self.assertIn("hugur-openui-link-blocked", lib_tsx)
        self.assertIn('String(props.alt ?? "")', lib_tsx)
        self.assertIn("renderBlockedImageTextFallback", lib_tsx)
        self.assertIn("--openui-background", theme_css)
        self.assertIn(".openui-source-favicon-image", theme_css)

    def test_index_html_has_no_eager_openui_asset_tags(self):
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        host_js = (REPO_ROOT / "desktop" / "ui" / "openui_host.js").read_text(
            encoding="utf-8"
        )

        # Entry document must not eagerly load the 4 MB OpenUI assets at cold start
        self.assertNotIn("openui-bundle.min.js", index_html)
        self.assertNotIn("openui-styles.css", index_html)
        # Host script remains loaded and defines on-demand relative 'self' loader
        self.assertIn("openui_host.js", index_html)
        self.assertIn("ensureLoaded()", host_js)
        self.assertIn("assets/openui/openui-styles.css", host_js)
        self.assertIn("assets/openui/openui-bundle.min.js", host_js)
        self.assertIn("insertBefore", host_js)
        self.assertIn("hugur-openui-source-pre", host_js)

    def test_openui_lazy_loader_runtime_and_negative_control_fallback(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node executable not available for JS runtime harness")

        host_js_path = (REPO_ROOT / "desktop" / "ui" / "openui_host.js").as_posix()
        harness = f"""
const fs = require("fs");
const vm = require("vm");

function createMockEnv(mode) {{
  const headChildren = [];
  const styleLink = {{
    tagName: "LINK",
    rel: "stylesheet",
    href: "style.css?v=20261206",
    attrs: {{ rel: "stylesheet", href: "style.css?v=20261206" }},
    parentNode: null,
    getAttribute(k) {{ return this.attrs[k] || null; }},
  }};
  const head = {{
    children: headChildren,
    get firstChild() {{ return headChildren[0] || null; }},
    insertBefore(node, ref) {{
      node.parentNode = head;
      const idx = headChildren.indexOf(ref);
      if (idx === -1) headChildren.push(node);
      else headChildren.splice(idx, 0, node);
      return node;
    }},
    appendChild(node) {{
      node.parentNode = head;
      headChildren.push(node);
      if (node.tagName === "SCRIPT") {{
        setImmediate(() => node._trigger());
      }}
      return node;
    }},
    querySelector(sel) {{
      if (sel.includes("style.css")) return styleLink;
      if (sel.includes("openui-styles.css")) {{
        return headChildren.find((c) => c.tagName === "LINK" && (c.href || "").includes("openui-styles.css")) || null;
      }}
      return null;
    }},
  }};
  styleLink.parentNode = head;
  headChildren.push(styleLink);

  const created = [];
  const doc = {{
    head,
    body: {{ classList: {{ contains: () => false }} }},
    createElement(tag) {{
      const listeners = {{}};
      const el = {{
        tagName: tag.toUpperCase(),
        attrs: {{}},
        href: "",
        src: "",
        async: false,
        sheet: null,
        parentNode: null,
        setAttribute(k, v) {{ this.attrs[k] = String(v); }},
        getAttribute(k) {{ return this.attrs[k] || null; }},
        addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
        remove() {{
          const i = headChildren.indexOf(this);
          if (i !== -1) headChildren.splice(i, 1);
          this.parentNode = null;
        }},
        _trigger() {{
          if (this.tagName === "LINK") {{
            if (mode.failCss) {{
              (listeners.error || []).forEach((fn) => fn(new Error("css error")));
            }} else {{
              this.sheet = {{}};
              (listeners.load || []).forEach((fn) => fn());
            }}
          }} else if (this.tagName === "SCRIPT") {{
            if (mode.failJs) {{
              (listeners.error || []).forEach((fn) => fn(new Error("js error")));
            }} else {{
              sandbox.window.__HugurOpenUI = {{
                React: {{ createElement: (...a) => ({{ args: a }}) }},
                Renderer: function Renderer() {{}},
                ThemeProvider: function ThemeProvider() {{}},
                hugurFullLibrary: {{}},
                sanitizeHref: (u) => u,
                createRoot: (container) => ({{
                  render(elTree) {{ container._rendered.push(elTree); }},
                  unmount() {{ container._unmounted = true; }},
                }}),
              }};
              (listeners.load || []).forEach((fn) => fn());
            }}
          }}
        }},
      }};
      if (el.tagName === "LINK") {{
        const origInsert = head.insertBefore.bind(head);
        head.insertBefore = (node, ref) => {{
          const r = origInsert(node, ref);
          if (node === el) setImmediate(() => el._trigger());
          return r;
        }};
      }}
      created.push(el);
      return el;
    }},
    querySelector(sel) {{
      if (sel.includes("data-hugur-openui-bundle")) {{
        return headChildren.find((c) => c.tagName === "SCRIPT" && c.getAttribute("data-hugur-openui-bundle") === "1") || null;
      }}
      return null;
    }},
    querySelectorAll() {{ return []; }},
  }};

  const sandbox = {{
    window: {{}},
    document: doc,
    setImmediate,
    Promise,
    Map,
    WeakMap,
    Proxy,
    Array,
    Object,
    String,
    Error,
    JSON,
  }};
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync({json.dumps(host_js_path)}, "utf8"), sandbox);
  return {{ sandbox, headChildren, created }};
}}

function makeSlot(connected = true) {{
  const classes = new Set();
  const slot = {{
    isConnected: connected,
    _rendered: [],
    _unmounted: false,
    _pre: {{ textContent: "" }},
    innerHTML: "",
    classList: {{ add: (c) => classes.add(c), has: (c) => classes.has(c) }},
    querySelector: (sel) => (sel === "pre" ? slot._pre : null),
    querySelectorAll: () => [],
  }};
  return slot;
}}

(async () => {{
  // 1. Negative control: bundle fails to load -> renders <pre class="hugur-openui-source-pre"> with scripts stripped, then retries cleanly
  const failMode = {{ failCss: false, failJs: true }};
  const env1 = createMockEnv(failMode);
  const host1 = env1.sandbox.HugurOpenUIHost;
  const slot1 = makeSlot(true);
  const ret1 = host1.mountOrUpdate(slot1, {{
    response: 'root = Card([])\\n]]>openui:scripts {{"count":1}}\\nalert(1)',
    isStreaming: false,
  }});
  if (ret1 !== false) throw new Error("Expected false while lazy loading");
  await new Promise((r) => setTimeout(r, 30));
  if (!slot1.innerHTML.includes("hugur-openui-source-pre")) throw new Error("Expected pre fallback HTML");
  if (!slot1._pre.textContent.includes("root = Card([])") || slot1._pre.textContent.includes("openui:scripts")) {{
    throw new Error("Unexpected fallback pre text: " + slot1._pre.textContent);
  }}
  // Retry after failure clears cached promise and mounts cleanly
  failMode.failJs = false;
  host1.mountOrUpdate(slot1, {{ response: 'root = Card([])', isStreaming: false }});
  await new Promise((r) => setTimeout(r, 30));
  if (slot1._rendered.length !== 1) throw new Error("Expected retry to mount once, got " + slot1._rendered.length);

  // 2. Singleflight + CSS before style.css + latest streaming opts + unmount cancellation
  const okMode = {{ failCss: false, failJs: false }};
  const env2 = createMockEnv(okMode);
  const host2 = env2.sandbox.HugurOpenUIHost;
  const activeSlot = makeSlot(true);
  const cancelledSlot = makeSlot(true);
  const parentWrap = {{ querySelectorAll: () => [cancelledSlot] }};

  const p1 = host2.ensureLoaded();
  const p2 = host2.ensureLoaded();
  if (p1 !== p2) throw new Error("ensureLoaded() must return shared singleflight promise");

  host2.mountOrUpdate(activeSlot, {{ response: "chunk1", isStreaming: true }});
  host2.mountOrUpdate(activeSlot, {{ response: "chunk2-final", isStreaming: false }});
  host2.mountOrUpdate(cancelledSlot, {{ response: "stale-slot", isStreaming: true }});
  host2.unmountContainer(parentWrap);

  await p1;
  await new Promise((r) => setTimeout(r, 30));

  const cssIdx = env2.headChildren.findIndex((c) => c.tagName === "LINK" && (c.href || "").includes("openui-styles.css"));
  const styleIdx = env2.headChildren.findIndex((c) => c.tagName === "LINK" && (c.href || "").includes("style.css"));
  if (!(cssIdx >= 0 && styleIdx > cssIdx)) throw new Error("openui-styles.css must precede style.css");
  if (activeSlot._rendered.length !== 1) throw new Error("Expected activeSlot to render once with latest opts");
  if (cancelledSlot._rendered.length !== 0) throw new Error("Cancelled slot must not mount after unmountContainer");
  console.log("OK");
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(
            [node, "-e", harness], capture_output=True, text=True, timeout=15
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("OK", proc.stdout)

    def test_bridge_serves_openui_static_assets_and_blocks_traversal(self):
        for rel, ctype_sub in (
            ("/openui_theme.css", "text/css"),
            ("/openui_host.js", "javascript"),
            ("/markdown_core.js", "javascript"),
            ("/markdown_worker.js", "javascript"),
            ("/assets/openui/openui-styles.css", "text/css"),
            ("/assets/openui/openui-bundle.min.js", "javascript"),
        ):
            req = urllib.request.Request(f"{self.base_url}{rel}")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200, rel)
                self.assertIn(
                    ctype_sub, resp.headers.get("Content-Type", "").lower(), rel
                )

        # Verify worker script has no network/host API calls
        worker_js = (REPO_ROOT / "desktop" / "ui" / "markdown_worker.js").read_text(
            encoding="utf-8"
        )
        self.assertIn('importScripts("markdown_core.js")', worker_js)
        for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "__TAURI__"):
            self.assertNotIn(forbidden, worker_js)

        # Negative control: traversal under /assets/ rejected
        req_bad = urllib.request.Request(f"{self.base_url}/assets/../bridge_server.py")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_bad, timeout=5)
        self.assertIn(ctx.exception.code, (403, 404))

    def test_local_model_headroom_failover(self) -> None:
        from unittest.mock import patch

        calls = []
        resets = []

        def fake_query(model_name: str, _prompt: str, **_kw):
            calls.append(model_name)
            if model_name.startswith("ternary-bonsai"):
                return (
                    False,
                    "LOW_HEADROOM_WARN: ctx=2048, KV=136 MB, layers=35/64 on GPU (VRAM free=4410 MB, Commit/RAM free=2969 MB).",
                )
            return True, f"forecast from {model_name}"

        with (
            patch.object(
                bridge_server, "_execute_local_ollama_query", side_effect=fake_query
            ),
            patch.object(
                bridge_server, "check_runtime_admission", return_value={"allowed": True}
            ),
        ):
            ok, reply, used = bridge_server._execute_local_with_failover(
                "ternary-bonsai-2.5-27b-ptq1_0",
                ["ternary-bonsai-2.5-27b-ptq1_0", "qwen3.5:4b", "llama3.2:3b"],
                "hi can you analyze and weather report next 7 days",
                on_reset=lambda: resets.append(True),
                virtual_route=False,
            )
        self.assertTrue(ok)
        self.assertIn("forecast from ", reply)
        self.assertIn("headroom fallback from ternary-bonsai-2.5-27b-ptq1_0", used)
        self.assertGreaterEqual(len(calls), 2)
        self.assertGreaterEqual(len(resets), 1)

        # Negative control: when every candidate fails headroom admission, return actionable message
        with (
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                return_value=(False, "LOW_HEADROOM_WARN: ctx=2048, KV=136 MB"),
            ),
            patch.object(
                bridge_server, "check_runtime_admission", return_value={"allowed": True}
            ),
        ):
            ok_bad, msg_bad, _ = bridge_server._execute_local_with_failover(
                "ternary-bonsai-2.5-27b-ptq1_0",
                ["ternary-bonsai-2.5-27b-ptq1_0", "llama3.2:3b"],
                "hello",
                virtual_route=True,
            )
        self.assertFalse(ok_bad)
        self.assertIn("Not enough free RAM/VRAM right now", msg_bad)

    def test_desktop_open_url_endpoint_and_negative_controls(self):
        from unittest.mock import patch

        def _post(payload, token=PAI_BRIDGE_TOKEN):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-PAI-Token"] = token
            req = urllib.request.Request(
                f"{self.base_url}/api/desktop/open_url",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        # Negative control 1: unauthenticated request -> 403
        st_no_tok, _ = _post({"url": "https://example.com"}, token=None)
        self.assertEqual(st_no_tok, 403)

        # Negative control 2: unsafe schemes -> 403
        for bad_url in (
            "javascript:alert(1)",
            "file:///C:/Windows/win.ini",
            "ms-settings:privacy",
        ):
            st_scheme, body_scheme = _post({"url": bad_url})
            self.assertEqual(st_scheme, 403, bad_url)
            self.assertFalse(body_scheme.get("success"))

        # Negative control 3: private/metadata IP -> 403
        st_priv, _ = _post({"url": "http://169.254.169.254/latest/meta-data/"})
        self.assertEqual(st_priv, 403)

        # Negative control 4: offline air-gap -> 400
        prev_net = internet_service.is_internet_enabled()
        try:
            internet_service.set_internet_enabled(False)
            st_off, body_off = _post({"url": "https://example.com"})
            self.assertEqual(st_off, 400)
            self.assertIn("Offline Mode", body_off.get("error", ""))
        finally:
            internet_service.set_internet_enabled(prev_net)

        # Happy path: public https URL opens cleanly via webbrowser.open
        opened = []
        with (
            patch.object(internet_service, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server.net_guard, "validate_url", return_value="93.184.216.34"
            ),
            patch.object(
                bridge_server.webbrowser,
                "open",
                side_effect=lambda u, new=2: opened.append(u) or True,
            ),
        ):
            st_ok, body_ok = _post({"url": "https://example.com/sigiriya"})
        self.assertEqual(st_ok, 200)
        self.assertTrue(body_ok.get("opened"))
        self.assertEqual(opened, ["https://example.com/sigiriya"])


if __name__ == "__main__":
    unittest.main()
