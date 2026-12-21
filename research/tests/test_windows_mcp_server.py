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

import automation as auto_mod  # noqa: E402
import desktop_control as dc_mod  # noqa: E402
import windows_mcp_server as wmcp  # noqa: E402
from capabilities import Risk, ToolRequest  # noqa: E402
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

        tool_calls = [
            ("Click-Tool", {"x": 200, "y": 200}),
            ("Type-Tool", {"text": "hello"}),
            ("Shortcut-Tool", {"keys": "ctrl+c"}),
            ("Launch-Tool", {"app": "notepad"}),
            ("Clipboard-Tool", {"text": "secret"}),
        ]
        with (
            patch.object(auto_mod, "_launch_app") as mock_launch,
            patch.object(auto_mod, "copy_to_clipboard") as mock_clip,
        ):
            for tool, args in tool_calls:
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
            mock_launch.assert_not_called()
            mock_clip.assert_not_called()

        self.assertEqual(len(ctrl.broker.audit), len(tool_calls))
        self.assertTrue(all(not entry.allowed for entry in ctrl.broker.audit))
        self.assertEqual(
            [entry.tool for entry in ctrl.broker.audit[-2:]],
            ["desktop_launch_app", "desktop_clipboard_copy"],
        )
        self.assertTrue(ctrl.broker.verify_audit_chain())

    def test_launch_and_clipboard_pass_typed_risk_and_record_audit_entries(
        self,
    ) -> None:
        seen_requests: list[ToolRequest] = []
        decisions = iter([True, False, True, False])

        def confirm(req: ToolRequest) -> bool:
            seen_requests.append(req)
            # Confirm callbacks can read Risk enum attributes (e.g. .name)
            _ = req.risk.name
            return next(decisions)

        ctrl = dc_mod.DesktopController(
            confirm=confirm, binary_path=Path(__file__), max_calls=2
        )
        srv = wmcp.WindowsMCPServer(controller=ctrl)

        with (
            patch.object(
                auto_mod, "_launch_app", return_value=(True, "Launched Notepad.")
            ) as mock_launch,
            patch.object(auto_mod, "copy_to_clipboard", return_value=True) as mock_clip,
        ):
            launch_ok = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 30,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "NotePad"}},
                }
            )
            launch_denied = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 31,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "calc"}},
                }
            )
            clip_ok = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 32,
                    "method": "tools/call",
                    "params": {"name": "Clipboard-Tool", "arguments": {"text": "abc"}},
                }
            )
            clip_denied = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 33,
                    "method": "tools/call",
                    "params": {"name": "Clipboard-Tool", "arguments": {"text": "xyz"}},
                }
            )

        self.assertFalse(launch_ok["result"]["isError"])
        self.assertEqual(launch_ok["result"]["content"][0]["text"], "Launched Notepad.")
        self.assertTrue(launch_denied["result"]["isError"])
        mock_launch.assert_called_once_with("notepad")

        self.assertFalse(clip_ok["result"]["isError"])
        self.assertEqual(
            clip_ok["result"]["content"][0]["text"], "Copied to clipboard."
        )
        self.assertTrue(clip_denied["result"]["isError"])
        mock_clip.assert_called_once_with("abc")

        self.assertEqual(len(seen_requests), 4)
        self.assertEqual(seen_requests[0].tool, "desktop_launch_app")
        self.assertIsInstance(seen_requests[0].risk, Risk)
        self.assertEqual(seen_requests[0].risk, Risk.DESTRUCTIVE)
        self.assertEqual(seen_requests[0].risk.name, "DESTRUCTIVE")
        self.assertEqual(seen_requests[2].tool, "desktop_clipboard_copy")
        self.assertIsInstance(seen_requests[2].risk, Risk)
        self.assertEqual(seen_requests[2].risk, Risk.WRITE)
        self.assertEqual(seen_requests[2].risk.name, "WRITE")

        self.assertEqual(len(ctrl.broker.audit), 4)
        self.assertEqual(
            [(e.tool, e.allowed) for e in ctrl.broker.audit],
            [
                ("desktop_launch_app", True),
                ("desktop_launch_app", False),
                ("desktop_clipboard_copy", True),
                ("desktop_clipboard_copy", False),
            ],
        )
        self.assertTrue(ctrl.broker.verify_audit_chain())

    def test_launch_and_clipboard_catch_callback_exceptions_and_enforce_budget_and_abort(
        self,
    ) -> None:
        def exploding_confirm(req: ToolRequest) -> bool:
            _ = req.risk.name
            raise RuntimeError("confirm UI crashed")

        ctrl = dc_mod.DesktopController(
            confirm=exploding_confirm, binary_path=Path(__file__)
        )
        srv = wmcp.WindowsMCPServer(controller=ctrl)

        with (
            patch.object(auto_mod, "_launch_app") as mock_launch,
            patch.object(auto_mod, "copy_to_clipboard") as mock_clip,
        ):
            launch_resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 40,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "notepad"}},
                }
            )
            clip_resp = srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 41,
                    "method": "tools/call",
                    "params": {"name": "Clipboard-Tool", "arguments": {"text": "abc"}},
                }
            )
            mock_launch.assert_not_called()
            mock_clip.assert_not_called()

        self.assertTrue(launch_resp["result"]["isError"])
        self.assertTrue(clip_resp["result"]["isError"])
        self.assertEqual(len(ctrl.broker.audit), 2)
        self.assertTrue(all(not e.allowed for e in ctrl.broker.audit))
        self.assertTrue(ctrl.broker.verify_audit_chain())

        # Grant budget enforcement (max_calls=1)
        budget_ctrl = dc_mod.DesktopController(
            confirm=lambda _r: True, binary_path=Path(__file__), max_calls=1
        )
        budget_srv = wmcp.WindowsMCPServer(controller=budget_ctrl)
        with patch.object(
            auto_mod, "_launch_app", return_value=(True, "Launched Notepad.")
        ):
            first = budget_srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 42,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "notepad"}},
                }
            )
            second = budget_srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 43,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "notepad"}},
                }
            )
        self.assertFalse(first["result"]["isError"])
        self.assertTrue(second["result"]["isError"])
        self.assertIn("budget", second["result"]["content"][0]["text"].lower())
        self.assertTrue(budget_ctrl.broker.verify_audit_chain())

        # Abort event failsafe
        abort_ctrl = dc_mod.DesktopController(
            confirm=lambda _r: True, binary_path=Path(__file__)
        )
        abort_ctrl.abort_event.set()
        abort_srv = wmcp.WindowsMCPServer(controller=abort_ctrl)
        with (
            patch.object(auto_mod, "_launch_app") as mock_launch,
            patch.object(auto_mod, "copy_to_clipboard") as mock_clip,
        ):
            aborted_launch = abort_srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 44,
                    "method": "tools/call",
                    "params": {"name": "Launch-Tool", "arguments": {"app": "notepad"}},
                }
            )
            aborted_clip = abort_srv.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 45,
                    "method": "tools/call",
                    "params": {"name": "Clipboard-Tool", "arguments": {"text": "abc"}},
                }
            )
            mock_launch.assert_not_called()
            mock_clip.assert_not_called()
        self.assertTrue(aborted_launch["result"]["isError"])
        self.assertTrue(aborted_clip["result"]["isError"])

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
