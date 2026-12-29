"""Regression tests for cached MCP snapshots, bounded parallel refresh, bridge ?refresh=1, and UI coalescing."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import sys
import threading
import time
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import mcp_client  # noqa: E402


class _TimedMockTransport(mcp_client.MCPTransport):
    """Configurable mock MCP transport tracking RPC calls, delays, errors, and hangs."""

    def __init__(
        self,
        name: str,
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        resources: Optional[List[Dict[str, Any]]] = None,
        prompts: Optional[List[Dict[str, Any]]] = None,
        delay_sec: float = 0.0,
        fail_methods: Optional[set[str]] = None,
        hang_event: Optional[threading.Event] = None,
        on_request: Optional[Any] = None,
    ):
        self.name = name
        self.tools = list(tools) if tools is not None else []
        self.resources = list(resources) if resources is not None else []
        self.prompts = list(prompts) if prompts is not None else []
        self.delay_sec = delay_sec
        self.fail_methods = set(fail_methods or ())
        self.hang_event = hang_event
        self.on_request = on_request
        self.calls: List[str] = []
        self._lock = threading.Lock()

    def send_request(
        self, method: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        with self._lock:
            self.calls.append(method)
        if self.on_request is not None:
            self.on_request(method)
        if method == "initialize":
            return {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": self.name, "version": "1.0"},
            }
        if self.hang_event is not None:
            self.hang_event.wait(timeout=10.0)
        elif self.delay_sec > 0:
            time.sleep(self.delay_sec)
        if method in self.fail_methods:
            raise RuntimeError(f"Simulated RPC failure on {self.name}:{method}")
        if method == "tools/list":
            return {"tools": list(self.tools)}
        if method == "resources/list":
            return {"resources": list(self.resources)}
        if method == "prompts/list":
            return {"prompts": list(self.prompts)}
        return {}

    def close(self) -> None:
        pass


class TestMCPCachedSnapshotsAndParallelRefresh(unittest.TestCase):
    def setUp(self) -> None:
        mcp_client.MCPRegistry.clear()
        self._hang_events: List[threading.Event] = []

    def tearDown(self) -> None:
        for ev in self._hang_events:
            ev.set()
        mcp_client.MCPRegistry.clear()

    def test_cached_reads_issue_zero_rpcs_including_empty_servers_and_preserve_policy(
        self,
    ) -> None:
        t_full = _TimedMockTransport(
            "srv_full",
            tools=[
                {
                    "name": "read_file",
                    "description": "Read",
                    "annotations": {"readOnlyHint": True},
                },
                {
                    "name": "delete_file",
                    "description": "Delete",
                    "annotations": {"destructiveHint": True},
                },
            ],
            resources=[{"uri": "res://full/a", "name": "res_a"}],
            prompts=[{"name": "prompt_a", "description": "Prompt A"}],
        )
        t_empty = _TimedMockTransport("srv_empty", tools=[], resources=[], prompts=[])

        c_full = mcp_client.MCPClient(
            "srv_full", t_full, policy=mcp_client.MCPServerPolicy(read_only=True)
        )
        c_empty = mcp_client.MCPClient("srv_empty", t_empty)

        for c in (c_full, c_empty):
            self.assertFalse(c._tools_loaded)
            self.assertFalse(c._resources_loaded)
            self.assertFalse(c._prompts_loaded)
            c.initialize()
            c.list_tools(apply_policy=True)
            c.list_resources()
            c.list_prompts()
            self.assertTrue(c._tools_loaded)
            self.assertTrue(c._resources_loaded)
            self.assertTrue(c._prompts_loaded)

        t_full.calls.clear()
        t_empty.calls.clear()

        mcp_client.MCPRegistry.register_server(
            "srv_full", c_full, confirm=lambda _r: True
        )
        mcp_client.MCPRegistry.register_server(
            "srv_empty", c_empty, confirm=lambda _r: True
        )

        tools = mcp_client.MCPRegistry.list_all_tools()
        resources = mcp_client.MCPRegistry.list_all_resources()
        prompts = mcp_client.MCPRegistry.list_all_prompts()

        self.assertEqual(t_full.calls, [])
        self.assertEqual(t_empty.calls, [])
        self.assertEqual([t.name for t in tools], ["read_file"])
        self.assertEqual([r.uri for r in resources], ["res://full/a"])
        self.assertEqual([p.name for p in prompts], ["prompt_a"])

    def test_failed_discovery_does_not_mark_loaded_flag(self) -> None:
        t_fail = _TimedMockTransport(
            "srv_fail",
            fail_methods={"tools/list", "resources/list", "prompts/list"},
        )
        c_fail = mcp_client.MCPClient("srv_fail", t_fail)
        c_fail.initialize()
        with self.assertRaises(RuntimeError):
            c_fail.list_tools()
        self.assertFalse(c_fail._tools_loaded)
        self.assertEqual(c_fail.list_resources(), [])
        self.assertFalse(c_fail._resources_loaded)
        self.assertEqual(c_fail.list_prompts(), [])
        self.assertFalse(c_fail._prompts_loaded)

    def test_parallel_refresh_and_unprimed_servers_preserve_order_and_beat_serial(
        self,
    ) -> None:
        transports: List[_TimedMockTransport] = []
        for i in range(5):
            t = _TimedMockTransport(
                f"srv{i}",
                tools=[{"name": f"tool_{i}", "description": f"Tool {i}"}],
                resources=[{"uri": f"res://s/{i}", "name": f"res_{i}"}],
                prompts=[{"name": f"prompt_{i}", "description": f"Prompt {i}"}],
                delay_sec=0.15,
            )
            c = mcp_client.MCPClient(f"srv{i}", t)
            c.initialize()
            # Prime srv0 and srv2 only; leave srv1, srv3, srv4 unprimed for mixed test
            if i in (0, 2):
                c.list_prompts()
            t.calls.clear()
            mcp_client.MCPRegistry.register_server(
                f"srv{i}", c, confirm=lambda _r: True
            )
            transports.append(t)

        # Mixed cached + unprimed (refresh=False): srv0 and srv2 must make 0 RPCs;
        # srv1, srv3, srv4 must fetch in parallel (< 0.40s vs 0.45s serial)
        t0 = time.perf_counter()
        prompts = mcp_client.MCPRegistry.list_all_prompts(refresh=False)
        elapsed_mixed = time.perf_counter() - t0
        self.assertEqual(
            [p.name for p in prompts],
            ["prompt_0", "prompt_1", "prompt_2", "prompt_3", "prompt_4"],
        )
        self.assertEqual(transports[0].calls, [])
        self.assertEqual(transports[2].calls, [])
        self.assertEqual(transports[1].calls, ["prompts/list"])
        self.assertEqual(transports[3].calls, ["prompts/list"])
        self.assertEqual(transports[4].calls, ["prompts/list"])
        self.assertLess(
            elapsed_mixed,
            0.40,
            f"Unprimed server discovery should run in parallel (took {elapsed_mixed:.3f}s)",
        )

        # Full parallel refresh (refresh=True across all 5 servers: 5 * 0.15s = 0.75s serial)
        for t in transports:
            t.calls.clear()
        t0 = time.perf_counter()
        refreshed = mcp_client.MCPRegistry.list_all_prompts(refresh=True)
        elapsed_refresh = time.perf_counter() - t0
        self.assertEqual(
            [p.name for p in refreshed],
            ["prompt_0", "prompt_1", "prompt_2", "prompt_3", "prompt_4"],
        )
        for t in transports:
            self.assertEqual(t.calls, ["prompts/list"])
        self.assertLess(
            elapsed_refresh,
            0.55,
            f"Parallel refresh of 5x150ms servers should be well below serial 0.75s (took {elapsed_refresh:.3f}s)",
        )

    def test_hung_and_failing_servers_do_not_block_healthy_servers(self) -> None:
        hang_ev = threading.Event()
        self._hang_events.append(hang_ev)

        specs = [
            ("healthy_0", 0.05, None, None),
            ("failing_1", 0.02, {"tools/list", "resources/list", "prompts/list"}, None),
            ("hung_2", 0.0, None, hang_ev),
            ("healthy_3", 0.05, None, None),
            ("healthy_4", 0.05, None, None),
        ]
        for name, delay, fail_m, hev in specs:
            t = _TimedMockTransport(
                name,
                tools=[{"name": f"tool_{name}", "description": name}],
                resources=[{"uri": f"res://{name}", "name": name}],
                prompts=[{"name": f"prompt_{name}", "description": name}],
                delay_sec=delay,
                fail_methods=fail_m,
                hang_event=hev,
            )
            c = mcp_client.MCPClient(name, t)
            c.initialize()
            mcp_client.MCPRegistry.register_server(name, c, confirm=lambda _r: True)

        t0 = time.perf_counter()
        tools = mcp_client.MCPRegistry.list_all_tools(refresh=True, timeout_sec=0.30)
        elapsed = time.perf_counter() - t0

        self.assertEqual(
            [t.name for t in tools],
            ["tool_healthy_0", "tool_healthy_3", "tool_healthy_4"],
        )
        self.assertLess(
            elapsed,
            0.70,
            f"Hung server must be bounded by timeout_sec (took {elapsed:.3f}s)",
        )

    def test_registry_lock_not_held_during_rpc(self) -> None:
        lock_acquired_from_other_thread = {"ok": False}

        def _check_lock(method: str) -> None:
            if method != "prompts/list":
                return

            def _probe() -> None:
                got = mcp_client.MCPRegistry._lock.acquire(blocking=False)
                if got:
                    lock_acquired_from_other_thread["ok"] = True
                    mcp_client.MCPRegistry._lock.release()

            th = threading.Thread(target=_probe)
            th.start()
            th.join(timeout=2.0)

        t = _TimedMockTransport(
            "lock_probe",
            prompts=[{"name": "p1", "description": "d"}],
            on_request=_check_lock,
        )
        c = mcp_client.MCPClient("lock_probe", t)
        c.initialize()
        mcp_client.MCPRegistry.register_server("lock_probe", c, confirm=lambda _r: True)

        prompts = mcp_client.MCPRegistry.list_all_prompts(refresh=True)
        self.assertEqual([p.name for p in prompts], ["p1"])
        self.assertTrue(
            lock_acquired_from_other_thread["ok"],
            "MCPRegistry._lock must not be held while transport RPCs execute",
        )


class TestBridgeMCPCacheAndRefreshRoutes(unittest.TestCase):
    def test_bridge_prompts_and_resources_default_cached_and_refresh_flag(self) -> None:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        if str(DESKTOP_DIR) not in sys.path:
            sys.path.insert(0, str(DESKTOP_DIR))

        import desktop.bridge_server as bs

        reg = bs.mcp_client.MCPRegistry
        orig_servers = reg.list_servers()
        t = _TimedMockTransport(
            "bridge_srv",
            resources=[{"uri": "res://bridge/1", "name": "r1"}],
            prompts=[{"name": "p_initial", "description": "initial"}],
        )
        c = bs.mcp_client.MCPClient("bridge_srv", t)
        c.initialize()
        c.list_resources()
        c.list_prompts()
        t.calls.clear()

        reg.clear()
        reg.register_server("bridge_srv", c, confirm=lambda _r: True)

        server = ThreadingHTTPServer(("127.0.0.1", 0), bs.PAIBridgeHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            headers = {
                "X-PAI-Token": bs.PAI_BRIDGE_TOKEN,
                "Host": f"127.0.0.1:{port}",
            }

            def _get(path: str) -> Dict[str, Any]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                try:
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    return json.loads(resp.read().decode("utf-8"))
                finally:
                    conn.close()

            # Default requests serve cached snapshots with zero RPCs
            d_res = _get("/api/mcp/resources")
            d_prm = _get("/api/mcp/prompts?project_path=")
            self.assertTrue(d_res["success"])
            self.assertEqual([r["uri"] for r in d_res["resources"]], ["res://bridge/1"])
            self.assertTrue(d_prm["success"])
            self.assertIn("plugin_commands", d_prm)
            self.assertEqual([p["name"] for p in d_prm["prompts"]], ["p_initial"])
            self.assertEqual(t.calls, [])

            # Mutate mock server items; ?refresh=1 triggers live RPCs
            t.resources.append({"uri": "res://bridge/2", "name": "r2"})
            t.prompts.append({"name": "p_new", "description": "new"})

            d_res2 = _get("/api/mcp/resources?refresh=1")
            d_prm2 = _get("/api/mcp/prompts?refresh=1&project_path=")
            self.assertEqual(
                [r["uri"] for r in d_res2["resources"]],
                ["res://bridge/1", "res://bridge/2"],
            )
            self.assertEqual(
                [p["name"] for p in d_prm2["prompts"]],
                ["p_initial", "p_new"],
            )
            self.assertEqual(t.calls, ["resources/list", "prompts/list"])
        finally:
            server.shutdown()
            server.server_close()
            reg.clear()
            for name, client in orig_servers.items():
                reg.register_server(name, client, confirm=lambda _r: True)


class TestAppJsPromptSyncCoalescing(unittest.TestCase):
    def test_no_duplicate_adjacent_sync_calls_and_in_flight_coalescing(self) -> None:
        app_js = read_desktop_ui_js()

        # Duplicate adjacent calls after loadSkills() must not exist
        self.assertNotIn(
            "loadSkills();\n      syncDynamicMcpPromptsToSlashCommands();", app_js
        )
        self.assertNotIn(
            "loadSkills();\n        syncDynamicMcpPromptsToSlashCommands();", app_js
        )
        self.assertNotIn(
            "loadMcpServers(),\n    syncDynamicMcpPromptsToSlashCommands(),", app_js
        )

        # Verify in-flight promise coalescing behavior via Node if available
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available")

        start_idx = app_js.index("let _mcpPromptsSyncInFlight = null;")
        end_idx = app_js.index("function setupSkills()", start_idx)
        snippet = app_js[start_idx:end_idx]

        js_harness = f"""
const vm = require("vm");
let fetchCalls = 0;
let refreshCalls = 0;
const ctx = {{
  activeProjectPath: "/tmp/proj",
  API_BASE: "http://127.0.0.1:8765",
  encodeURIComponent,
  Promise,
  setTimeout,
  refreshSkillSlashCommands: (cmds, prompts) => {{ refreshCalls++; }},
  fetch: async (url) => {{
    fetchCalls++;
    await new Promise((r) => setTimeout(r, 40));
    return {{ json: async () => ({{ success: true, prompts: [{{ name: "p1" }}], plugin_commands: [] }}) }};
  }},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(snippet)}, ctx);
(async () => {{
  await Promise.all([
    ctx.syncDynamicMcpPromptsToSlashCommands(),
    ctx.syncDynamicMcpPromptsToSlashCommands(),
    ctx.syncDynamicMcpPromptsToSlashCommands(),
  ]);
  if (fetchCalls !== 1 || refreshCalls !== 1) {{
    console.error("Expected 1 coalesced fetch, got fetchCalls=" + fetchCalls + " refreshCalls=" + refreshCalls);
    process.exit(1);
  }}
  await ctx.syncDynamicMcpPromptsToSlashCommands();
  if (fetchCalls !== 2 || refreshCalls !== 2) {{
    console.error("Expected second sequential fetch after completion, got fetchCalls=" + fetchCalls);
    process.exit(1);
  }}
  console.log("OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", js_harness],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(
            proc.returncode, 0, f"Node coalescing check failed: {proc.stderr}"
        )
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
