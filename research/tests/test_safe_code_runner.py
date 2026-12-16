"""
Unit tests for Safe Code Runner (M1.1 / M2a / Track L OS Sandboxing)
Verifies:
- OS-enforced sandbox execution & kill-on-timeout
- Tier-1 AST pre-check blocking dangerous imports/builtins before sandbox launch
- Tier-2 OS sandbox containment (canary file write escape blocked, _socket blocked, scrubbed env)
- Fail-closed refusal when OS sandbox capability probe fails or platform is unsupported
- Function and class proxy dispatch (including CircularBuffer)
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import safe_code_runner
from safe_code_runner import (
    WORKER_SCRIPT,
    invoke_isolated_worker,
    reset_sandbox_probe_cache,
    run_isolated_task_eval,
)


class TestSafeCodeRunner(unittest.TestCase):
    def setUp(self):
        reset_sandbox_probe_cache()

    def tearDown(self):
        reset_sandbox_probe_cache()

    def test_valid_execution(self):
        code = "def add(a, b):\n    print('debug noise')\n    return a + b\n"

        def test_fn(f):
            return f(2, 3) == 5 and f(-1, 1) == 0

        passed, msg = run_isolated_task_eval(code, "add", test_fn, timeout_sec=5.0)
        self.assertTrue(passed, f"Expected pass, got: {msg}")

    def test_syntax_error(self):
        code = "def broken(:\n    pass\n"

        def test_fn(f):
            return True

        passed, msg = run_isolated_task_eval(code, "broken", test_fn, timeout_sec=2.0)
        self.assertFalse(passed)
        self.assertIn("SyntaxError", msg)

    def test_infinite_loop_timeout_and_process_kill(self):
        code = "def loop_forever():\n    while True:\n        pass\n"

        def test_fn(f):
            return f()

        passed, msg = run_isolated_task_eval(
            code, "loop_forever", test_fn, timeout_sec=1.0
        )
        self.assertFalse(passed)
        self.assertIn("hard limit exceeded; subprocess killed", msg)

    def test_network_blocked(self):
        code = (
            "import socket\ndef try_net():\n    s = socket.socket()\n    return True\n"
        )

        def test_fn(f):
            return f()

        passed, msg = run_isolated_task_eval(code, "try_net", test_fn, timeout_sec=2.0)
        self.assertFalse(passed)
        self.assertIn("AST guard rejected code", msg)

    def test_environment_scrubbed(self):
        # Tier-1 AST guard blocks `import os` in run_isolated_task_eval
        code = (
            "import os\n"
            "def check_env():\n"
            "    return os.environ.get('USERPROFILE') is None and os.environ.get('HUGUR_TEST_SECRET') is None\n"
        )
        passed, msg = run_isolated_task_eval(
            code, "check_env", lambda f: f() is True, timeout_sec=2.0
        )
        self.assertFalse(passed)
        self.assertIn("AST guard rejected code", msg)

        # Tier-2 OS sandbox also scrubs host environment variables even if AST guard is bypassed
        with patch.dict(os.environ, {"HUGUR_TEST_SECRET": "sensitive_value"}):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
                with open(
                    os.path.join(tmp_dir, "solution.py"), "w", encoding="utf-8"
                ) as f:
                    f.write(code)
                with open(
                    os.path.join(tmp_dir, "worker.py"), "w", encoding="utf-8"
                ) as f:
                    f.write(WORKER_SCRIPT)
                ok, result, err = invoke_isolated_worker(
                    tmp_dir,
                    {
                        "op": "call",
                        "entry_point": "check_env",
                        "args": [],
                        "kwargs": {},
                    },
                    timeout_sec=5.0,
                )
                self.assertTrue(
                    ok, f"Expected Tier-2 worker call to succeed, got: {err}"
                )
                self.assertTrue(
                    result, "Host environment variables leaked into sandboxed worker"
                )

                # Even if the underlying OS sandbox inherits host env vars (e.g. Win32 CreateProcessW),
                # WORKER_SCRIPT must scrub them before compiling/executing solution.py.
                sb = safe_code_runner.get_sandbox(
                    scratch_dir=tmp_dir, timeout_sec=5.0, max_processes=1
                )
                sb.setup()
                try:
                    res = sb.execute(
                        os.path.join(tmp_dir, "worker.py"),
                        extra_env={
                            "USERPROFILE": "sandbox_user_profile_placeholder",
                            "HUGUR_TEST_SECRET": "sensitive_value",
                        },
                    )
                finally:
                    sb.cleanup()
                parsed = safe_code_runner._parse_worker_json(res.stdout)
                self.assertIsNotNone(
                    parsed,
                    f"Expected JSON worker output, got stdout={res.stdout!r}, stderr={res.stderr!r}",
                )
                self.assertEqual(
                    parsed.get("status"), "ok", f"Unexpected worker status: {parsed}"
                )
                self.assertTrue(
                    parsed.get("result"),
                    "Inherited environment variables leaked past WORKER_SCRIPT scrubbing",
                )

    def test_class_circular_buffer(self):
        code = (
            "class CircularBuffer:\n"
            "    def __init__(self, cap):\n"
            "        self.cap = cap\n"
            "        self.buf = []\n"
            "    def enqueue(self, item):\n"
            "        if len(self.buf) >= self.cap: return False\n"
            "        self.buf.append(item)\n"
            "        return True\n"
            "    def dequeue(self):\n"
            "        return self.buf.pop(0) if self.buf else None\n"
            "    def is_full(self):\n"
            "        return len(self.buf) == self.cap\n"
            "    def is_empty(self):\n"
            "        return len(self.buf) == 0\n"
        )

        def test_fn(cls):
            return cls.execute_steps(
                [
                    {"method": "__init__", "args": [2]},
                    {"method": "enqueue", "args": [1]},
                    {"method": "enqueue", "args": [2]},
                    {"method": "is_full"},
                    {"method": "enqueue", "args": [3]},
                    {"method": "dequeue"},
                    {"method": "is_empty"},
                ]
            ) == [True, True, True, True, False, 1, False]

        passed, msg = run_isolated_task_eval(
            code, "CircularBuffer", test_fn, timeout_sec=5.0
        )
        self.assertTrue(passed, f"Expected pass, got: {msg}")

    def test_canary_escape_and_raw_socket_blocked_end_to_end(self):
        """Regression test: run_isolated_task_eval blocks writing outside tmp_dir and _socket.socket()."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as run_dir:
            canary = os.path.join(run_dir, "canary_escape.txt")
            code = f"""
import _socket
def solve():
    with open({canary!r}, "w", encoding="utf-8") as f:
        f.write("CANARY_ESCAPED")
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    fd = s.fileno()
    s.close()
    return fd >= 0
"""
            passed, msg = run_isolated_task_eval(
                code, "solve", lambda fn: fn() is True, timeout_sec=5.0
            )
            self.assertFalse(
                passed, f"Sandbox escape succeeded: passed={passed}, msg={msg}"
            )
            self.assertFalse(
                os.path.exists(canary),
                f"Canary file was created outside sandbox: {canary}",
            )

    def test_tier2_os_sandbox_blocks_canary_write_and_raw_socket(self):
        """Negative control: even bypassing Tier-1 AST guard, Tier-2 OS sandbox blocks host write and _socket."""
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as external_dir,
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir,
        ):
            canary = os.path.join(external_dir, "tier2_canary_escape.txt")
            code = f"""
import _socket
def escape_write():
    with open({canary!r}, "w", encoding="utf-8") as f:
        f.write("CANARY_ESCAPED")
    return True

def raw_socket():
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    fd = s.fileno()
    s.close()
    return fd >= 0
"""
            with open(os.path.join(tmp_dir, "solution.py"), "w", encoding="utf-8") as f:
                f.write(code)
            with open(os.path.join(tmp_dir, "worker.py"), "w", encoding="utf-8") as f:
                f.write(WORKER_SCRIPT)

            # 1. Host filesystem write outside tmp_dir must not touch external_dir on host
            ok_write, _, _ = invoke_isolated_worker(
                tmp_dir,
                {"op": "call", "entry_point": "escape_write", "args": [], "kwargs": {}},
                timeout_sec=5.0,
            )
            self.assertFalse(
                os.path.exists(canary),
                f"Tier-2 OS sandbox allowed write to host path: {canary}",
            )

            # 2. _socket.socket() instantiation must be blocked
            ok_sock, _, err_sock = invoke_isolated_worker(
                tmp_dir,
                {"op": "call", "entry_point": "raw_socket", "args": [], "kwargs": {}},
                timeout_sec=5.0,
            )
            self.assertFalse(
                ok_sock,
                "Expected _socket.socket() instantiation to fail inside sandboxed worker",
            )
            self.assertIn("Network access is blocked", err_sock)

    def test_tier1_ast_precheck_fails_fast_before_sandbox(self):
        """Dangerous imports and builtins must fail at Tier-1 AST guard without launching the OS sandbox."""
        dangerous_snippets = [
            ("import _socket\ndef f(): return 1\n", "_socket"),
            ("import os\ndef f(): return 1\n", "os"),
            ("import subprocess\ndef f(): return 1\n", "subprocess"),
            ("import ctypes\ndef f(): return 1\n", "ctypes"),
            ("def f(): return open('/etc/passwd').read()\n", "open"),
            ("def f(): return eval('1+1')\n", "eval"),
            ("def f(): exec('x = 1')\n", "exec"),
        ]
        with (
            patch.object(safe_code_runner, "is_sandbox_supported", return_value=True),
            patch.object(
                safe_code_runner, "probe_system_boundary", return_value=(True, "ok")
            ),
            patch.object(safe_code_runner, "get_sandbox") as mock_get_sandbox,
        ):
            for code, label in dangerous_snippets:
                passed, msg = run_isolated_task_eval(
                    code, "f", lambda fn: fn() == 1, timeout_sec=2.0
                )
                self.assertFalse(passed, f"Expected AST guard rejection for {label}")
                self.assertIn("AST guard rejected code", msg)
            mock_get_sandbox.assert_not_called()

    def test_fails_closed_when_os_sandbox_probe_returns_false(self):
        """Refuses execution and returns fail-closed error when probe_system_boundary() returns False."""
        code = "def add(a, b):\n    return a + b\n"
        with (
            patch.object(safe_code_runner, "is_sandbox_supported", return_value=True),
            patch.object(
                safe_code_runner,
                "probe_system_boundary",
                return_value=(False, "bwrap blocked by AppArmor"),
            ) as mock_probe,
            patch.object(safe_code_runner, "get_sandbox") as mock_get_sandbox,
        ):
            passed, msg = run_isolated_task_eval(
                code, "add", lambda f: f(1, 2) == 3, timeout_sec=2.0
            )
            self.assertFalse(passed)
            self.assertTrue(
                msg.startswith("OS sandbox unavailable:"), f"Unexpected message: {msg}"
            )
            self.assertIn("bwrap blocked by AppArmor", msg)
            mock_get_sandbox.assert_not_called()

            # Second call should use per-process cache and still fail closed
            passed2, msg2 = run_isolated_task_eval(
                code, "add", lambda f: f(1, 2) == 3, timeout_sec=2.0
            )
            self.assertFalse(passed2)
            self.assertEqual(msg2, msg)
            self.assertEqual(mock_probe.call_count, 1)

    def test_fails_closed_when_platform_unsupported(self):
        """Refuses execution when is_sandbox_supported() returns False."""
        code = "def add(a, b):\n    return a + b\n"
        with (
            patch.object(safe_code_runner, "is_sandbox_supported", return_value=False),
            patch.object(safe_code_runner, "get_sandbox") as mock_get_sandbox,
        ):
            passed, msg = run_isolated_task_eval(
                code, "add", lambda f: f(1, 2) == 3, timeout_sec=2.0
            )
            self.assertFalse(passed)
            self.assertTrue(
                msg.startswith("OS sandbox unavailable:"), f"Unexpected message: {msg}"
            )
            mock_get_sandbox.assert_not_called()


if __name__ == "__main__":
    unittest.main()
