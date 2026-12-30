"""Unit and negative-control tests for Chat Studio OS-sandboxed Python runner (T217)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from desktop import bridge_server
from research import ast_guard, safe_code_runner


class TestAstGuardChatExecutionProfile(unittest.TestCase):
    """Tests for configurable ast_guard profiles (strict vs chat_execution)."""

    def test_chat_execution_allows_data_science_imports(self) -> None:
        code = (
            "import numpy as np\n"
            "import pandas as pd\n"
            "import matplotlib.pyplot as plt\n"
            "from datetime import datetime\n"
            "x = 1 + 2\n"
        )
        rep_chat = ast_guard.check_source(code, profile="chat_execution")
        self.assertTrue(rep_chat.ok, f"Unexpected violations: {rep_chat.violations}")

        # Negative control: strict profile still rejects scientific/datetime imports
        rep_strict = ast_guard.check_source(code, profile="strict")
        self.assertFalse(rep_strict.ok)

    def test_chat_execution_still_blocks_forbidden_builtins_and_dangerous_imports(
        self,
    ) -> None:
        for snippet in (
            "eval('1+1')",
            "exec('x=1')",
            "open('/etc/passwd')",
            "__import__('os')",
            "import os\nos.listdir('.')",
            "import subprocess\nsubprocess.run(['id'])",
            "import socket\nsocket.socket()",
            "import urllib.request",
            "x = ().__class__.__base__.__subclasses__()",
        ):
            with self.subTest(snippet=snippet):
                rep = ast_guard.check_source(snippet, profile="chat_execution")
                self.assertFalse(rep.ok, f"Expected AST guard rejection for: {snippet}")

    def test_unknown_profile_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            ast_guard.check_source("x = 1", profile="unrestricted")


class TestInteractiveSafeCodeRunner(unittest.TestCase):
    """Tests for research/safe_code_runner.py::run_interactive_python."""

    def setUp(self) -> None:
        safe_code_runner.reset_sandbox_probe_cache()

    def tearDown(self) -> None:
        safe_code_runner.reset_sandbox_probe_cache()

    def test_fail_closed_when_sandbox_unavailable(self) -> None:
        with mock.patch.object(
            safe_code_runner,
            "_ensure_os_sandbox_ready",
            return_value=(False, "OS sandbox unavailable: probe failed"),
        ):
            res = safe_code_runner.run_interactive_python("print('should not run')\n42")
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "sandbox_unavailable")
        self.assertEqual(res["sandbox_engine"], "unavailable")
        self.assertIn("OS sandbox unavailable", res["error"])
        self.assertEqual(res["stdout"], "")
        self.assertIsNone(res["result"])

    def test_stdout_stderr_and_trailing_expression_result(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        code = "import math\nprint('hello sandbox')\nround(math.sqrt(81) * 3.5, 2)\n"
        res = safe_code_runner.run_interactive_python(code, timeout_sec=10.0)
        self.assertTrue(res["ok"], f"Run failed: {res}")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["stdout"], "hello sandbox\n")
        self.assertEqual(res["stderr"], "")
        self.assertEqual(res["result"], "31.5")
        self.assertIsInstance(res["elapsed_ms"], int)
        self.assertIn(res["sandbox_engine"], ("bubblewrap", "appcontainer"))

    def test_runtime_exception_captures_stderr_and_error(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        res = safe_code_runner.run_interactive_python(
            "print('before crash')\n1 / 0", timeout_sec=10.0
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "error")
        self.assertIn("before crash", res["stdout"])
        self.assertIn("ZeroDivisionError", res["stderr"])
        self.assertIn("ZeroDivisionError", res["error"])

    def test_timeout_terminates_process_and_preserves_partial_output(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        code = "import time\nprint('starting loop')\ntime.sleep(10)\n"
        res = safe_code_runner.run_interactive_python(code, timeout_sec=1.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "timeout")
        self.assertIn("starting loop", res["stdout"])
        self.assertIn("timed out", res["error"].lower())

    def test_cancel_event_stops_running_process_immediately(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        cancel_ev = threading.Event()
        started = threading.Event()

        def _trigger_stop() -> None:
            started.wait(timeout=2.0)
            time.sleep(0.3)
            cancel_ev.set()

        stopper = threading.Thread(target=_trigger_stop, daemon=True)
        stopper.start()
        try:
            started.set()
            res = safe_code_runner.run_interactive_python(
                "import time\nprint('partial-before-stop')\ntime.sleep(15)\n",
                timeout_sec=10.0,
                cancel_event=cancel_ev,
            )
        finally:
            stopper.join(timeout=3.0)

        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "terminated")
        self.assertIn("partial-before-stop", res["stdout"])
        self.assertLess(res["elapsed_ms"], 5000)

    def test_output_truncation_caps_stdout(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        res = safe_code_runner.run_interactive_python(
            "print('A' * 20000)",
            timeout_sec=10.0,
            max_output_bytes=2048,
        )
        self.assertTrue(res["ok"], f"Run failed: {res}")
        self.assertTrue(res["stdout_truncated"])
        self.assertLessEqual(len(res["stdout"].encode("utf-8")), 2048)

    def test_network_and_filesystem_isolation_inside_os_sandbox(self) -> None:
        """Negative control: even if AST guard were bypassed, OS sandbox blocks network & host writes."""
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        with tempfile.TemporaryDirectory() as host_dir:
            canary_path = os.path.join(host_dir, "escaped.txt")
            # Bypass AST guard only to prove Tier-2 OS sandbox containment directly
            bypass_code = (
                "import socket\n"
                "net_blocked = False\n"
                "try:\n"
                "    s = socket.socket()\n"
                "    s.connect(('127.0.0.1', 80))\n"
                "except Exception:\n"
                "    net_blocked = True\n"
                "fs_blocked = False\n"
                "try:\n"
                f"    with open({canary_path!r}, 'w') as f:\n"
                "        f.write('leak')\n"
                "except Exception:\n"
                "    fs_blocked = True\n"
                "(net_blocked, fs_blocked)\n"
            )
            with mock.patch.object(
                safe_code_runner,
                "check_source",
                return_value=ast_guard.GuardReport(ok=True),
            ):
                res = safe_code_runner.run_interactive_python(
                    bypass_code, timeout_sec=10.0
                )
            self.assertTrue(res["ok"], f"Run failed: {res}")
            self.assertEqual(res["result"], "(True, True)")
            self.assertFalse(os.path.exists(canary_path))

    def test_matplotlib_png_capture_in_worker(self) -> None:
        """Verifies worker captures PNG figures from matplotlib.pyplot when present."""
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        # Inject a tiny synthetic matplotlib.pyplot stub in sys.modules inside the sandbox
        # (bypassing AST guard for sys only) so this test works even when matplotlib is not installed.
        fake_png = b"\x89PNG\r\n\x1a\nfake-chart-bytes"
        code = (
            "import sys, types\n"
            "m = types.ModuleType('matplotlib.pyplot')\n"
            "class _Fig:\n"
            "    def savefig(self, buf, **kw):\n"
            f"        buf.write({fake_png!r})\n"
            "m.get_fignums = lambda: [1]\n"
            "m.figure = lambda n: _Fig()\n"
            "m.close = lambda *a, **kw: None\n"
            "sys.modules['matplotlib.pyplot'] = m\n"
            "'chart-ready'\n"
        )
        with mock.patch.object(
            safe_code_runner,
            "check_source",
            return_value=ast_guard.GuardReport(ok=True),
        ):
            res = safe_code_runner.run_interactive_python(code, timeout_sec=10.0)
        self.assertTrue(res["ok"], f"Run failed: {res}")
        self.assertEqual(res["result"], "'chart-ready'")
        self.assertEqual(len(res["images"]), 1)
        self.assertEqual(res["images"][0]["mime"], "image/png")
        self.assertEqual(base64.b64decode(res["images"][0]["data_b64"]), fake_png)


class TestBridgeChatExecutePythonRoutes(unittest.TestCase):
    """HTTP integration tests for POST /api/chat/execute-python and /stop."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._token = "test-py-exec-token-12345"
        cls._orig_pai_token = bridge_server.PAI_BRIDGE_TOKEN
        cls._orig_hugur_token = bridge_server.HUGUR_BRIDGE_TOKEN
        bridge_server.PAI_BRIDGE_TOKEN = cls._token
        bridge_server.HUGUR_BRIDGE_TOKEN = cls._token
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3.0)
        bridge_server.PAI_BRIDGE_TOKEN = cls._orig_pai_token
        bridge_server.HUGUR_BRIDGE_TOKEN = cls._orig_hugur_token

    def _post(
        self, path: str, payload: dict, *, include_token: bool = True
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        if include_token:
            headers["X-PAI-Token"] = self._token
            headers["X-HUGUR-Token"] = self._token
        conn.request("POST", path, body=json.dumps(payload), headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw)

    def test_routes_registered_in_workspace_policies(self) -> None:
        self.assertIn(
            ("POST", "/api/chat/execute-python"),
            bridge_server.BRIDGE_API_WORKSPACE_POLICIES,
        )
        self.assertIn(
            ("POST", "/api/chat/execute-python/stop"),
            bridge_server.BRIDGE_API_WORKSPACE_POLICIES,
        )

    def test_execute_python_rejects_unauthenticated_and_invalid_payloads(self) -> None:
        status, _ = self._post(
            "/api/chat/execute-python", {"code": "1+1"}, include_token=False
        )
        self.assertEqual(status, 403)

        status, data = self._post("/api/chat/execute-python", {"code": "   "})
        self.assertEqual(status, 400)
        self.assertFalse(data["success"])

        status, data = self._post(
            "/api/chat/execute-python",
            {"code": "1+1", "run_id": "../bad/id"},
        )
        self.assertEqual(status, 400)

    def test_execute_python_returns_503_when_sandbox_unavailable(self) -> None:
        with mock.patch(
            "desktop.bridge.routes.chat._load_interactive_python_runner",
            return_value=lambda code, **kw: {
                "ok": False,
                "status": "sandbox_unavailable",
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": 1,
                "sandbox_engine": "unavailable",
                "error": "OS sandbox unavailable: bwrap missing",
                "violations": [],
            },
        ):
            status, data = self._post("/api/chat/execute-python", {"code": "1 + 1"})
        self.assertEqual(status, 503)
        self.assertFalse(data["success"])
        self.assertEqual(data["status"], "sandbox_unavailable")

    def test_execute_python_and_stop_endpoint_live(self) -> None:
        ok, reason = safe_code_runner._ensure_os_sandbox_ready()
        if not ok:
            self.skipTest(f"Host OS sandbox unavailable: {reason}")

        status, data = self._post(
            "/api/chat/execute-python",
            {"code": "print('bridge-ok')\n6 * 7", "run_id": "test-run-basic"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["stdout"], "bridge-ok\n")
        self.assertEqual(data["result"], "42")

        # Test live Stop endpoint against a sleeping snippet
        run_id = "test-run-stop-live"
        result_box: dict = {}

        def _run_slow() -> None:
            st, body = self._post(
                "/api/chat/execute-python",
                {
                    "code": "import time\nprint('alive')\ntime.sleep(15)\n",
                    "run_id": run_id,
                    "timeout_sec": 15,
                },
            )
            result_box["status"] = st
            result_box["body"] = body

        t = threading.Thread(target=_run_slow, daemon=True)
        t.start()
        try:
            time.sleep(0.35)
            stop_status, stop_data = self._post(
                "/api/chat/execute-python/stop", {"run_id": run_id}
            )
            self.assertEqual(stop_status, 200)
            self.assertTrue(stop_data["success"])
            self.assertTrue(stop_data["stopped"])
        finally:
            t.join(timeout=6.0)

        self.assertEqual(result_box.get("status"), 200)
        self.assertEqual(result_box["body"]["status"], "terminated")
        self.assertIn("alive", result_box["body"]["stdout"])


if __name__ == "__main__":
    unittest.main()
