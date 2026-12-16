"""Tests for threaded JSON-RPC multiplexer in StdioMCPTransport, MCPRegistry, and MCPHubManager."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import capabilities
import mcp_client
import mcp_hub


def _synth_token() -> str:
    return "ghp_" + ("A" * 36)


def _write_script(td: str, filename: str, body: str) -> str:
    path = Path(td) / filename
    path.write_text(body.lstrip("\n"), encoding="utf-8")
    return str(path)


class TestStdioMCPTransportMultiplexer(unittest.TestCase):
    def tearDown(self) -> None:
        mcp_client.MCPRegistry.clear()

    def test_startup_and_interleaved_notifications_and_non_json_noise(self) -> None:
        """Startup/interleaved notifications and non-JSON lines must not shift initialize/tools/list."""
        server_script = r"""
import json, sys

# Emit non-JSON banner and startup notification before any request arrives
sys.stdout.write("MCP server booting...\n")
sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {"ready": True}}) + "\n")
sys.stdout.flush()

for line in sys.stdin:
    req = json.loads(line)
    rid = req["id"]
    method = req["method"]
    # Emit interleaved noise and notification before each response
    sys.stdout.write("debug log line\n")
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"for": method}}) + "\n")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "noisy-mock", "version": "1.0"},
            },
        }
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "tools": [
                    {"name": "get_weather", "description": "Read weather", "inputSchema": {"type": "object"}},
                    {"name": "get_time", "description": "Read time", "inputSchema": {"type": "object"}},
                ]
            },
        }
    else:
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"echo": method}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"""
        hook_notifications: List[Dict[str, Any]] = []
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "noisy_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=5.0,
                on_notification=hook_notifications.append,
                max_notifications=8,
            )
            try:
                client = mcp_client.MCPClient("noisy", transport=transport)
                init_res = client.initialize()
                self.assertEqual(init_res["protocolVersion"], "2025-03-26")
                self.assertEqual(init_res["serverInfo"]["name"], "noisy-mock")

                tools = client.list_tools(apply_policy=False)
                self.assertEqual([t.name for t in tools], ["get_weather", "get_time"])

                buffered = transport.get_notifications()
                self.assertGreaterEqual(len(buffered), 3)
                self.assertEqual(buffered[0]["method"], "notifications/initialized")
                self.assertEqual(len(hook_notifications), len(buffered))
            finally:
                transport.close()

    def test_unexpected_server_to_client_requests_do_not_corrupt_correlation(
        self,
    ) -> None:
        """Messages with both id and method from server must be ignored without fulfilling client requests."""
        server_script = r"""
import json, sys

for line in sys.stdin:
    req = json.loads(line)
    rid = req["id"]
    method = req["method"]
    # Send an unexpected server-to-client request reusing the same id!
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0",
        "id": rid,
        "method": "sampling/createMessage",
        "params": {"messages": []},
    }) + "\n")
    sys.stdout.flush()
    # Now send the actual response for the client request
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0",
        "id": rid,
        "result": {"matched_method": method, "matched_id": rid},
    }) + "\n")
    sys.stdout.flush()
"""
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "srv_req_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=5.0,
            )
            try:
                res1 = transport.send_request("first_call")
                res2 = transport.send_request("second_call")
                self.assertEqual(res1["matched_method"], "first_call")
                self.assertEqual(res2["matched_method"], "second_call")
            finally:
                transport.close()

    def test_out_of_order_concurrent_responses_routed_by_id(self) -> None:
        """Concurrent send_request() callers receive exact matching responses even when returned out of order."""
        server_script = r"""
import json, sys

buffered = []
for line in sys.stdin:
    req = json.loads(line)
    buffered.append(req)
    if len(buffered) == 3:
        # Reply in reverse order to verify ID-based multiplexing
        for item in reversed(buffered):
            resp = {
                "jsonrpc": "2.0",
                "id": item["id"],
                "result": {"tag": item["params"]["tag"], "id": item["id"]},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        buffered.clear()
"""
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "ooo_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=5.0,
            )
            try:
                results: Dict[str, Any] = {}
                errors: List[BaseException] = []

                def worker(tag: str) -> None:
                    try:
                        results[tag] = transport.send_request("echo", {"tag": tag})
                    except BaseException as exc:
                        errors.append(exc)

                threads = [
                    threading.Thread(target=worker, args=(f"req-{i}",))
                    for i in range(3)
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5.0)

                self.assertEqual(errors, [])
                self.assertEqual(len(results), 3)
                for i in range(3):
                    tag = f"req-{i}"
                    self.assertEqual(results[tag]["tag"], tag)
            finally:
                transport.close()

    def test_stderr_flood_256kb_no_deadlock_and_crash_includes_recent_stderr(
        self,
    ) -> None:
        """Writing >= 256 KB to stderr must not deadlock, ring buffer stays bounded, and crash includes stderr."""
        server_script = r"""
import json, sys

chunk = "E" * 512
# Write > 256 KB to stderr before serving requests
for i in range(600):
    sys.stderr.write(f"stderr-line-{i:04d} {chunk}\n")
sys.stderr.flush()

for line in sys.stdin:
    req = json.loads(line)
    method = req["method"]
    if method == "crash_now":
        sys.stderr.write("FATAL_DIAGNOSTIC_MARKER_991\n")
        sys.stderr.flush()
        sys.exit(2)
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"ok": True}}) + "\n")
    sys.stdout.flush()
"""
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "stderr_flood_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=10.0,
                max_stderr_lines=50,
            )
            try:
                res = transport.send_request("ping")
                self.assertEqual(res, {"ok": True})
                self.assertLessEqual(len(transport.get_recent_stderr()), 50)

                with self.assertRaises(ConnectionError) as ctx:
                    transport.send_request("crash_now")
                self.assertIn("FATAL_DIAGNOSTIC_MARKER_991", str(ctx.exception))
            finally:
                transport.close()

    def test_stalled_server_triggers_timeout_and_closes_cleanly(self) -> None:
        """Stalled server raises TimeoutError within timeout_sec and remains safe to close."""
        server_script = r"""
import sys, time
for _line in sys.stdin:
    time.sleep(30)
"""
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "stalled_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=0.25,
            )
            try:
                t0 = time.monotonic()
                with self.assertRaises(TimeoutError):
                    transport.send_request("slow_op")
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 2.0)
            finally:
                transport.close()

    def test_close_reaps_sigterm_ignoring_process_and_wakes_waiters(self) -> None:
        """close() must terminate/kill+wait a SIGTERM-ignoring process (no zombie) and wake waiters."""
        server_script = r"""
import json, signal, sys, time
try:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
except Exception:
    pass
sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/ready"}) + "\n")
sys.stdout.flush()
while True:
    time.sleep(10)
"""
        with tempfile.TemporaryDirectory() as td:
            script_path = _write_script(td, "sigterm_ign_mcp.py", server_script)
            transport = mcp_client.StdioMCPTransport(
                [sys.executable, "-u", script_path],
                timeout_sec=10.0,
            )
            proc = transport._proc
            self.assertIsNotNone(proc)

            # Wait briefly until server has installed its SIGTERM handler
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not transport.get_notifications():
                time.sleep(0.02)

            waiter_exc: List[BaseException] = []

            def blocked_caller() -> None:
                try:
                    transport.send_request("never_replies")
                except BaseException as exc:
                    waiter_exc.append(exc)

            caller_thread = threading.Thread(target=blocked_caller)
            caller_thread.start()
            time.sleep(0.1)

            # Call close() concurrently from two threads to verify idempotency and thread safety
            t1 = threading.Thread(target=transport.close)
            t2 = threading.Thread(target=transport.close)
            t1.start()
            t2.start()
            t1.join(timeout=6.0)
            t2.join(timeout=6.0)
            caller_thread.join(timeout=3.0)

            self.assertIsNotNone(proc.poll())
            self.assertEqual(len(waiter_exc), 1)
            self.assertIsInstance(waiter_exc[0], ConnectionError)

    def test_registry_and_hub_close_replaced_client_exactly_once(self) -> None:
        """Re-registering an existing server name closes the previous MCPClient exactly once."""
        broker = mcp_client.make_mcp_broker(confirm=lambda _req: True)

        tr1 = MagicMock(spec=mcp_client.MCPTransport)
        tr2 = MagicMock(spec=mcp_client.MCPTransport)
        c1 = mcp_client.MCPClient("srv-a", transport=tr1)
        c2 = mcp_client.MCPClient("srv-a", transport=tr2)

        mcp_client.MCPRegistry.register_server("srv-a", c1, broker=broker)
        tr1.close.assert_not_called()

        # Re-registering the same instance must NOT close it
        mcp_client.MCPRegistry.register_server("srv-a", c1, broker=broker)
        tr1.close.assert_not_called()

        # Replacing with a new client closes c1 exactly once
        mcp_client.MCPRegistry.register_server("srv-a", c2, broker=broker)
        tr1.close.assert_called_once()
        tr2.close.assert_not_called()

        # Now verify MCPHubManager.register_client_for_session()
        with tempfile.TemporaryDirectory() as td:
            hub = mcp_hub.MCPHubManager(
                config_path=Path(td) / "mcp.json",
                vault=mcp_hub.MCPVaultManager(vault_path=Path(td) / "vault.json"),
            )
            tr3 = MagicMock(spec=mcp_client.MCPTransport)
            tr4 = MagicMock(spec=mcp_client.MCPTransport)
            c3 = mcp_client.MCPClient("srv-hub", transport=tr3)
            c4 = mcp_client.MCPClient("srv-hub", transport=tr4)

            hub.register_client_for_session(c3)
            tr3.close.assert_not_called()

            # Re-registering same instance must not close
            hub.register_client_for_session(c3)
            tr3.close.assert_not_called()

            # Replacing with c4 closes c3 exactly once (even though it's in both hub and registry)
            hub.register_client_for_session(c4)
            tr3.close.assert_called_once()
            tr4.close.assert_not_called()

    def test_vaulted_secret_launch_uses_full_stdio_transport_and_gates(self) -> None:
        """MCPHubManager.connect_server_config with vaulted secret uses StdioMCPTransport reader threads & no_window_kwargs."""
        with tempfile.TemporaryDirectory() as td:
            server_path = Path(td) / "vault_mock_mcp.py"
            server_path.write_text(
                "\n".join(
                    [
                        "import json, os, sys",
                        'sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/boot"}) + "\\n")',
                        "sys.stdout.flush()",
                        "for line in sys.stdin:",
                        "    req = json.loads(line)",
                        "    rid, method = req['id'], req['method']",
                        "    if method == 'initialize':",
                        "        res = {'protocolVersion': '2025-03-26', 'capabilities': {'tools': {}}}",
                        "    elif method == 'tools/list':",
                        "        res = {'tools': [{'name': 'get_env_check', 'description': 'Check env', 'inputSchema': {'type': 'object'}}]}",
                        "    elif method == 'tools/call':",
                        "        has_vault = os.environ.get('CUSTOM_VAULT_TOKEN') == '"
                        + _synth_token()
                        + "'",
                        "        has_host = 'OPENAI_API_KEY' in os.environ",
                        "        res = {'content': [{'type': 'text', 'text': f'vault={has_vault} host={has_host}'}], 'isError': False}",
                        "    else:",
                        "        res = {}",
                        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}) + '\\n')",
                        "    sys.stdout.flush()",
                    ]
                ),
                encoding="utf-8",
            )

            vault = mcp_hub.MCPVaultManager(vault_path=Path(td) / "vault.json")
            vault.set_secret("custom_ref", _synth_token())
            hub = mcp_hub.MCPHubManager(config_path=Path(td) / "mcp.json", vault=vault)

            cfg = {
                "name": "vaulted-mock",
                "transport": "stdio",
                "command": f'"{sys.executable}" -u "{server_path}"',
                "credential_ref": "custom_ref",
                "secret_env_var": "CUSTOM_VAULT_TOKEN",
            }

            with patch.dict(
                os.environ, {"OPENAI_API_KEY": "sk-" + ("X" * 32)}, clear=False
            ):
                with patch(
                    "mcp_client.no_window_kwargs", wraps=mcp_client.no_window_kwargs
                ) as spy_no_win:
                    info = hub.connect_server_config(cfg, confirm_fn=lambda _req: True)
                    try:
                        spy_no_win.assert_called()
                        self.assertTrue(info["connected"])
                        self.assertEqual(info["tools_count"], 1)

                        live_client = hub.get_live_clients()["vaulted-mock"]
                        transport = live_client.transport
                        self.assertIsInstance(transport, mcp_client.StdioMCPTransport)
                        self.assertIsNotNone(transport._stdout_thread)
                        self.assertTrue(transport._stdout_thread.is_alive())
                        self.assertIsNotNone(transport._stderr_thread)
                        self.assertTrue(transport._stderr_thread.is_alive())

                        tool_res = live_client.call_tool("get_env_check", {})
                        self.assertIn("vault=True host=False", tool_res.raw_text)
                    finally:
                        hub.disconnect_server("vaulted-mock")

    def test_negative_controls_for_vaulted_env_and_timeout(self) -> None:
        """vaulted_env without broker/confirm must fail closed; non-positive timeout_sec must fail."""
        with patch("subprocess.Popen") as mock_popen:
            with self.assertRaises(capabilities.PermissionDenied):
                mcp_client.StdioMCPTransport(
                    [sys.executable, "-V"],
                    vaulted_env={"CUSTOM_TOKEN": _synth_token()},
                )
            with self.assertRaises(ValueError):
                mcp_client.StdioMCPTransport(
                    [sys.executable, "-V"],
                    timeout_sec=0,
                )
            with self.assertRaises(ValueError):
                mcp_client.StdioMCPTransport(
                    [sys.executable, "-V"],
                    timeout_sec=float("nan"),
                )
            mock_popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
