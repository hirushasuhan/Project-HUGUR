"""Tests for PAI Windows Desktop Automation MCP Server (research/windows_mcp_server.py)."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop_control as dc_mod  # noqa: E402
import windows_mcp_server as wmcp  # noqa: E402
from mcp_stdio_server import DEFAULT_MCP_PROTOCOL_VERSION, run_jsonrpc_stdio_loop  # noqa: E402


class TestWindowsMCPServer(unittest.TestCase):
    """Verify JSON-RPC 2.0 protocol, tool schemas, and ToolBroker fail-closed containment."""

    def test_initialize_and_tools_list(self) -> None:
        srv = wmcp.WindowsMCPServer(confirm=None)
        init = srv.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "pai-windows-mcp")

        tools_resp = srv.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        names = {t["name"] for t in tools_resp["result"]["tools"]}
        for expected in (
            "State-Tool",
            "Launch-Tool",
            "Click-Tool",
            "Move-Tool",
            "Type-Tool",
            "Shortcut-Tool",
            "Screenshot-Tool",
        ):
            self.assertIn(expected, names)

    def test_negative_control_denies_destructive_tools_without_confirm(self) -> None:
        ctrl = dc_mod.DesktopController(confirm=None, binary_path=Path(__file__))
        srv = wmcp.WindowsMCPServer(controller=ctrl)

        for tool, args in [
            ("Click-Tool", {"x": 200, "y": 200}),
            ("Type-Tool", {"text": "hello"}),
            ("Shortcut-Tool", {"keys": "ctrl+c"}),
            ("Launch-Tool", {"app": "notepad"}),
        ]:
            resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                }
            )
            self.assertTrue(
                resp["result"]["isError"],
                f"Expected ToolBroker error for {tool} without confirmation",
            )

    def test_confirmed_tool_calls_dispatch_cleanly(self) -> None:
        ctrl = dc_mod.DesktopController(
            confirm=lambda _r: True, binary_path=Path(__file__)
        )
        srv = wmcp.WindowsMCPServer(controller=ctrl)

        with patch.object(
            ctrl, "_run_helper", return_value={"ok": True, "action": "mouse_click"}
        ) as mock_run:
            resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "Click-Tool", "arguments": {"x": 350, "y": 420}},
                }
            )
            self.assertFalse(resp["result"]["isError"])
            mock_run.assert_called_once()

    def test_notifications_and_unknown_methods(self) -> None:
        srv = wmcp.WindowsMCPServer(confirm=None)
        self.assertEqual(wmcp.MCP_PROTOCOL_VERSION, DEFAULT_MCP_PROTOCOL_VERSION)
        self.assertIsNone(
            srv.handle_request(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )

        unknown = srv.handle_request(
            {"jsonrpc": "2.0", "id": 10, "method": "does/not/exist"}
        )
        self.assertEqual(unknown["error"]["code"], -32601)
        self.assertEqual(
            unknown["error"]["message"], "Method not found: does/not/exist"
        )

        non_str = srv.handle_request({"jsonrpc": "2.0", "id": 11, "method": 99})
        self.assertEqual(non_str["error"]["code"], -32601)
        self.assertEqual(non_str["error"]["message"], "Method not found: 99")

        missing = srv.handle_request({"jsonrpc": "2.0", "id": 12})
        self.assertEqual(missing["error"]["code"], -32601)
        self.assertEqual(missing["error"]["message"], "Method not found: ")

        non_dict_req = srv.handle_request(["not-a-dict"])  # type: ignore[arg-type]
        self.assertEqual(
            non_dict_req,
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            },
        )

    def test_tool_call_error_paths_and_duck_typed_permission_denied(self) -> None:
        ctrl = dc_mod.DesktopController(
            confirm=lambda _r: True, binary_path=Path(__file__)
        )
        srv = wmcp.WindowsMCPServer(controller=ctrl)

        # DesktopControlError (unknown tool)
        unknown_tool = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {"name": "No-Such-Tool", "arguments": {}},
            }
        )
        self.assertTrue(unknown_tool["result"]["isError"])
        self.assertIn("Unknown tool", unknown_tool["result"]["content"][0]["text"])

        # KeyError (missing required coordinate)
        missing_key = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {"name": "Move-Tool", "arguments": {"x": 10}},
            }
        )
        self.assertTrue(missing_key["result"]["isError"])
        self.assertTrue(
            missing_key["result"]["content"][0]["text"].startswith("Error: ")
        )

        # ValueError (non-integer coordinate)
        bad_val = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {"name": "Move-Tool", "arguments": {"x": "bad", "y": 20}},
            }
        )
        self.assertTrue(bad_val["result"]["isError"])
        self.assertTrue(bad_val["result"]["content"][0]["text"].startswith("Error: "))

        # Duck-typed PermissionDenied from a distinct module identity
        class PermissionDenied(Exception):
            pass

        with patch.object(
            srv, "_call_tool", side_effect=PermissionDenied("dual-import denial")
        ):
            duck_resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 23,
                    "method": "tools/call",
                    "params": {"name": "Click-Tool", "arguments": {"x": 1, "y": 2}},
                }
            )
        self.assertTrue(duck_resp["result"]["isError"])
        self.assertEqual(
            duck_resp["result"]["content"][0]["text"], "Error: dual-import denial"
        )

        # Unexpected exception must still propagate
        with (
            patch.object(
                srv, "_call_tool", side_effect=RuntimeError("unexpected failure")
            ),
            self.assertRaises(RuntimeError),
        ):
            srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 24,
                    "method": "tools/call",
                    "params": {"name": "State-Tool", "arguments": {}},
                }
            )

    def test_serve_stdio_parse_error_blank_lines_and_notifications(self) -> None:
        srv = wmcp.WindowsMCPServer(confirm=None)
        non_dict_args = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "Click-Tool", "arguments": "not-a-dict"},
            }
        )
        self.assertTrue(non_dict_args["result"]["isError"])

        stdin_buf = io.StringIO(
            "\n"
            "  \t \n"
            "{invalid json\n"
            "null\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize"})
            + "\n"
        )
        stdout_buf = io.StringIO()
        rc = run_jsonrpc_stdio_loop(
            srv.handle_request,
            stdin=stdin_buf,
            stdout=stdout_buf,
            include_parse_error_detail=False,
        )
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            lines[0],
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
        )
        self.assertEqual(
            lines[1],
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            },
        )
        self.assertEqual(lines[2]["id"], 7)
        self.assertEqual(lines[2]["result"]["serverInfo"]["name"], "pai-windows-mcp")

        # Verify serve_stdio keeps exact "Parse error" text (no detail)
        patched_in = io.StringIO("\n{bad\n")
        patched_out = io.StringIO()
        with patch("sys.stdin", patched_in), patch("sys.stdout", patched_out):
            self.assertEqual(wmcp.serve_stdio(allow_control=False), 0)
        err_resp = json.loads(patched_out.getvalue().strip())
        self.assertEqual(
            err_resp,
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
        )


if __name__ == "__main__":
    unittest.main()
