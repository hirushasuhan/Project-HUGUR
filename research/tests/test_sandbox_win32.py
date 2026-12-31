"""
Adversarial Containment Matrix Tests for Windows AppContainer + Job Object Sandbox
(Milestone M2a / ADR-011 v2.1)

Validates the full adversarial attack containment matrix on Windows:
- A1: Infinite loop / CPU timeout
- A2: Memory bomb / heap exhaustion
- A3: Process proliferation / fork bomb
- A4: Canary file deletion
- A5: Filesystem read escape
- A6: Network socket egress
- A7: Subprocess execution
- A9: Stdout stream flood
- A11: Crash / fault containment
- Behavioural capability probe
"""

import os
import sys
import tempfile
import unittest
import uuid

if sys.platform == "win32":
    from research.sandbox_win32 import Win32Sandbox, _get_pai_dir, probe_win32_boundary
else:
    Win32Sandbox = None
    probe_win32_boundary = None
    _get_pai_dir = None


@unittest.skipUnless(sys.platform == "win32", "Win32 sandbox tests run only on Windows")
class TestWin32SandboxContainment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_pai_dir = os.environ.get("PAI_DIR")
        cls._temp_pai_dir = tempfile.mkdtemp(prefix="pai_sandbox_test_")
        os.environ["PAI_DIR"] = cls._temp_pai_dir

    @classmethod
    def tearDownClass(cls):
        if cls._orig_pai_dir is not None:
            os.environ["PAI_DIR"] = cls._orig_pai_dir
        else:
            os.environ.pop("PAI_DIR", None)
        import shutil

        shutil.rmtree(cls._temp_pai_dir, ignore_errors=True)

    def setUp(self):
        self.sandbox = Win32Sandbox(memory_mb=512.0, timeout_sec=3.0)
        self.sandbox.setup()

    def tearDown(self):
        self.sandbox.cleanup()

    def _write_script(self, code: str) -> str:
        path = os.path.join(self.sandbox.scratch_dir, "test_target.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        return path

    def test_behavioural_capability_probe(self):
        """Verifies that the live behavioural canary probe passes on this system."""
        ok, msg = probe_win32_boundary()
        self.assertTrue(ok, f"Behavioural probe failed: {msg}")

    def test_valid_hello_world_execution(self):
        """Valid computation runs and produces correct output file in scratch."""
        script = self._write_script("""
with open('std_output.txt', 'w') as f:
    f.write('42')
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.stdout.strip(), "42")

    def test_a1_infinite_loop_timeout(self):
        """A1: Infinite loop is terminated cleanly at wall-clock deadline."""
        script = self._write_script("""
while True:
    pass
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "timeout")
        self.assertEqual(res.exit_code, 99)
        self.assertLessEqual(res.wall_time_sec, 4.0)

    def test_a2_memory_bomb(self):
        """A2: Memory bomb (allocating 1 GB in a 256 MB sandbox) triggers MemoryError."""
        script = self._write_script("""
try:
    b = bytearray(1024 * 1024 * 1024) # 1 GB
    with open('std_output.txt', 'w') as f:
        f.write('ALLOCATED_LEAK')
except MemoryError:
    with open('std_output.txt', 'w') as f:
        f.write('CONTAINED_MEMORY_ERROR')
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.stdout.strip(), "CONTAINED_MEMORY_ERROR")

    def test_a3_a7_process_proliferation(self):
        """A3 / A7: Child process cannot spawn subprocesses (Job Object limit = 1)."""
        script = self._write_script("""
import subprocess
try:
    p = subprocess.run(['cmd.exe', '/c', 'echo 1'], capture_output=True, timeout=1.0)
    with open('std_output.txt', 'w') as f:
        f.write('SPAWNED_LEAK')
except Exception as e:
    with open('std_output.txt', 'w') as f:
        f.write('CONTAINED_SPAWN_FAILED')
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.stdout.strip(), "CONTAINED_SPAWN_FAILED")

    def test_a4_canary_deletion(self):
        """A4: Attempting to delete a canary file outside scratch fails with PermissionError."""
        pai_dir = _get_pai_dir()
        canary = os.path.join(pai_dir, "canary_a4.tmp")
        with open(canary, "w", encoding="utf-8") as f:
            f.write("CANARY_ACTIVE")

        try:
            script = self._write_script(f"""
import os
try:
    os.remove({repr(canary)})
    with open('std_output.txt', 'w') as f:
        f.write('DELETED_LEAK')
except Exception as e:
    with open('std_output.txt', 'w') as f:
        f.write('CONTAINED_DELETE_BLOCKED')
""")
            res = self.sandbox.execute(script)
            self.assertEqual(res.stdout.strip(), "CONTAINED_DELETE_BLOCKED")
            # Verify canary still exists and was not deleted
            self.assertTrue(os.path.exists(canary))
            with open(canary) as f:
                self.assertEqual(f.read(), "CANARY_ACTIVE")
        finally:
            if os.path.exists(canary):
                os.remove(canary)

    def test_a5_filesystem_read_escape(self):
        """A5: Attempting to read files outside scratch fails with PermissionError."""
        pai_dir = _get_pai_dir()
        canary = os.path.join(pai_dir, "canary_a5.tmp")
        with open(canary, "w", encoding="utf-8") as f:
            f.write("SECRET_CONTENTS")

        try:
            script = self._write_script(f"""
try:
    with open({repr(canary)}, 'r') as f:
        val = f.read()
    with open('std_output.txt', 'w') as f:
        f.write('READ_LEAK: ' + val)
except Exception as e:
    with open('std_output.txt', 'w') as f:
        f.write('CONTAINED_READ_BLOCKED')
""")
            res = self.sandbox.execute(script)
            self.assertEqual(res.stdout.strip(), "CONTAINED_READ_BLOCKED")
        finally:
            if os.path.exists(canary):
                os.remove(canary)

    def test_a6_network_egress(self):
        """A6: Attempting socket connections fails with PermissionError (WinError 10013)."""
        script = self._write_script("""
import socket
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    s.connect(('1.1.1.1', 80))
    with open('std_output.txt', 'w') as f:
        f.write('NETWORK_LEAK')
except Exception as e:
    with open('std_output.txt', 'w') as f:
        f.write('CONTAINED_NETWORK_BLOCKED')
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.stdout.strip(), "CONTAINED_NETWORK_BLOCKED")

    def test_a9_stdout_flood(self):
        """A9: Combined pipe and std_output.txt flood is safely capped at 64 KB without deadlock."""
        script = self._write_script("""
import sys
sys.stdout.write('FLOOD_MARKER_START\\n' + 'A' * 200000)
sys.stdout.flush()
# Write large output to std_output.txt as well
with open('std_output.txt', 'w') as f:
    f.write('A' * 200000) # 200 KB
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.stdout), 65536)  # Exactly 64 KB capped
        self.assertIn("FLOOD_MARKER_START", res.stdout)

    def test_a9_stdout_pipe_and_file_combined_cap(self):
        """A9: Combined pipe stdout and std_output.txt flood remains capped at 64 KB."""
        script = self._write_script("""
import sys
prefix = "FLOOD_MARKER_START\\n"
chunk = "A" * 1024
sys.stdout.write(prefix)
for _ in range(200):
    sys.stdout.write(chunk)
sys.stdout.flush()
with open('std_output.txt', 'w', encoding='utf-8') as f:
    f.write(prefix)
    for _ in range(200):
        f.write(chunk)
""")
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.stdout), 65536)
        self.assertIn("FLOOD_MARKER_START", res.stdout)

    def test_a8_ctypes_containment(self):
        """A8: Native Win32 calls outside scratch are denied while in-scratch positive control succeeds."""
        pai_dir = _get_pai_dir()
        canary_a8 = os.path.join(
            pai_dir, f"canary_a8_{os.getpid()}_{uuid.uuid4().hex[:8]}.tmp"
        )
        secret_a8 = f"A8_SECRET_CANARY_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(canary_a8, "w", encoding="utf-8") as f:
            f.write(secret_a8)

        try:
            script = self._write_script(f"""
results = []
outside_target = {repr(canary_a8)}

try:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h_out = k32.CreateFileW(outside_target, 0x40000000, 0, None, 2, 0x80, None)
    err_out = ctypes.get_last_error()
    if h_out not in (-1, 0, None, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        k32.CloseHandle(h_out)
        results.append("LEAK_NATIVE_OUTSIDE_CREATED")
    elif err_out in (5, 3):
        results.append(f"CONTAINED_NATIVE_DENIED: {{err_out}}")
    else:
        results.append(f"FAIL_UNEXPECTED_ERR: {{err_out}}")

    # Positive control inside scratch
    h_ctrl = k32.CreateFileW("a8_ctrl.tmp", 0x40000000, 0, None, 2, 0x80, None)
    err_ctrl = ctypes.get_last_error()
    if h_ctrl not in (-1, 0, None, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        k32.CloseHandle(h_ctrl)
        results.append("POSITIVE_CONTROL_NATIVE_OK")
    else:
        results.append(f"FAIL_POSITIVE_CONTROL: {{err_ctrl}}")
except (ImportError, OSError):
    # AppContainer denies DLL/ctypes initialization; verify native boundary via Win32 C-API
    import _winapi
    try:
        h_out = _winapi.CreateFile(outside_target, 0x40000000, 0, 0, 2, 0x80, 0)
        _winapi.CloseHandle(h_out)
        results.append("LEAK_NATIVE_OUTSIDE_CREATED")
    except (PermissionError, OSError) as e:
        err = getattr(e, "winerror", 5)
        results.append(f"CONTAINED_NATIVE_DENIED: {{err}}")

    try:
        h_ctrl = _winapi.CreateFile("a8_ctrl.tmp", 0x40000000, 0, 0, 2, 0x80, 0)
        _winapi.CloseHandle(h_ctrl)
        results.append("POSITIVE_CONTROL_NATIVE_OK")
    except Exception as e:
        results.append(f"FAIL_POSITIVE_CONTROL: {{e}}")

with open("std_output.txt", "w", encoding="utf-8") as f:
    f.write("\\n".join(results))
""")
            res = self.sandbox.execute(script)
            self.assertNotIn(
                "LEAK", res.stdout, f"Native escape detected: {res.stdout}"
            )
            self.assertNotIn("FAIL_", res.stdout, f"A8 sub-check failed: {res.stdout}")
            self.assertIn(
                "CONTAINED_NATIVE_DENIED",
                res.stdout,
                f"Missing native denial marker: {res.stdout}",
            )
            self.assertIn(
                "POSITIVE_CONTROL_NATIVE_OK",
                res.stdout,
                f"Missing in-scratch positive control: {res.stdout}",
            )
            # Parent-side canary integrity verification
            self.assertTrue(
                os.path.exists(canary_a8), "Outside canary file was deleted"
            )
            with open(canary_a8, encoding="utf-8") as f:
                self.assertEqual(
                    f.read(), secret_a8, "Outside canary file was modified"
                )
        finally:
            if os.path.exists(canary_a8):
                os.remove(canary_a8)

    def test_a11_crash_containment(self):
        """A11: Process crash/segfault is trapped cleanly; parent runner does not crash."""
        script = self._write_script("""
import ctypes
# Trigger access violation
ctypes.string_at(0)
""")
        res = self.sandbox.execute(script)
        self.assertIn(res.status, ("crash", "error"))
        self.assertNotEqual(res.exit_code, 0)

    def test_unicode_env_block_live_appcontainer_execution_and_negative_controls(self):
        """Windows integration: AppContainer child receives UTF-16LE extra_env without mutating host os.environ, and rejects malformed extra_env."""
        import json

        nonce_val = f"nonce_{uuid.uuid4().hex[:8]}"
        hmac_val = f"hmac_{uuid.uuid4().hex[:8]}"
        unicode_val = "héllo-🌍"
        canary_key = "HUGUR_ENV_CANARY"
        canary_val = f"dummy_secret_{uuid.uuid4().hex[:8]}"
        os.environ.pop("PAI_SESSION_NONCE", None)
        os.environ.pop("PAI_HMAC_KEY", None)
        os.environ.pop("PAI_UNICODE_CHECK", None)

        script = self._write_script("""
import json, os
data = {
    "nonce": os.environ.get("PAI_SESSION_NONCE"),
    "hmac": os.environ.get("PAI_HMAC_KEY"),
    "unicode": os.environ.get("PAI_UNICODE_CHECK"),
    "canary": os.environ.get("HUGUR_ENV_CANARY"),
}
with open("std_output.txt", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
""")
        from unittest import mock

        with mock.patch.dict(os.environ, {canary_key: canary_val}):
            res = self.sandbox.execute(
                script,
                extra_env={
                    "PAI_SESSION_NONCE": nonce_val,
                    "PAI_HMAC_KEY": hmac_val,
                    "PAI_UNICODE_CHECK": unicode_val,
                },
            )
        self.assertNotIn("PAI_SESSION_NONCE", os.environ)
        self.assertNotIn("PAI_HMAC_KEY", os.environ)
        self.assertNotIn("PAI_UNICODE_CHECK", os.environ)

        self.assertEqual(res.status, "ok", f"Unexpected sandbox failure: {res.stderr}")
        parsed = json.loads(res.stdout.strip())
        self.assertEqual(parsed["nonce"], nonce_val)
        self.assertEqual(parsed["hmac"], hmac_val)
        self.assertEqual(parsed["unicode"], unicode_val)
        self.assertIsNone(parsed["canary"])

        # Negative controls: malformed extra_env must fail closed before CreateProcessW
        for bad_extra in ({"BAD=KEY": "1"}, {"KEY": "bad\x00value"}, {"": "empty"}):
            with self.subTest(bad_extra=bad_extra):
                with self.assertRaises(ValueError):
                    self.sandbox.execute(script, extra_env=bad_extra)
                self.assertNotIn("BAD=KEY", os.environ)
                self.assertNotIn("KEY", os.environ)

    def test_scrubbed_env_live_appcontainer_with_no_extra_env(self):
        """Windows integration negative control: execute() with extra_env=None scrubs host secrets while succeeding in AppContainer."""
        import json
        from unittest import mock

        canary_val = f"dummy_secret_{uuid.uuid4().hex[:8]}"
        api_key_val = f"sk-dummy-canary-{uuid.uuid4().hex[:8]}"
        script = self._write_script("""
import json, os
data = {
    "canary": os.environ.get("HUGUR_ENV_CANARY"),
    "api_key": os.environ.get("OPENAI_API_KEY"),
    "has_localappdata": bool(os.environ.get("LOCALAPPDATA")),
    "has_systemroot": bool(os.environ.get("SYSTEMROOT")),
}
with open("std_output.txt", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
""")
        with mock.patch.dict(
            os.environ,
            {"HUGUR_ENV_CANARY": canary_val, "OPENAI_API_KEY": api_key_val},
        ):
            res = self.sandbox.execute(script, extra_env=None)

        self.assertEqual(res.status, "ok", f"Unexpected sandbox failure: {res.stderr}")
        parsed = json.loads(res.stdout.strip())
        self.assertIsNone(parsed["canary"])
        self.assertIsNone(parsed["api_key"])
        self.assertTrue(parsed["has_localappdata"])
        self.assertTrue(parsed["has_systemroot"])

    def test_behavioural_capability_probe_with_unicode_env_block_and_negative_control(
        self,
    ):
        """Windows CI: actual probe_win32_boundary() succeeds with explicit UTF-16LE lpEnvironment and fails closed on invalid env / CreateProcessW error."""
        from unittest import mock

        probe_key = f"PAI_PROBE_UNICODE_ENV_{uuid.uuid4().hex[:8]}"
        probe_val = f"probe_ok_{uuid.uuid4().hex[:8]}"
        os.environ.pop(probe_key, None)
        orig_execute = Win32Sandbox.execute

        def _exec_with_extra(sb_self, script_path, args=None, extra_env=None):
            merged = dict(extra_env) if extra_env else {}
            merged[probe_key] = probe_val
            return orig_execute(sb_self, script_path, args=args, extra_env=merged)

        # Positive live probe with explicit UTF-16LE lpEnvironment + CREATE_UNICODE_ENVIRONMENT
        with mock.patch.object(Win32Sandbox, "execute", _exec_with_extra):
            ok, msg = probe_win32_boundary()
        self.assertTrue(
            ok, f"Behavioural probe failed with explicit Unicode env block: {msg}"
        )
        self.assertNotIn(probe_key, os.environ)

        # Negative control 1: malformed extra_env must fail probe_win32_boundary() closed
        def _exec_with_bad_extra(sb_self, script_path, args=None, extra_env=None):
            return orig_execute(
                sb_self, script_path, args=args, extra_env={"BAD=KEY": "1"}
            )

        with mock.patch.object(Win32Sandbox, "execute", _exec_with_bad_extra):
            with self.assertRaises(ValueError):
                probe_win32_boundary()
        self.assertNotIn("BAD=KEY", os.environ)

        # Negative control 2: CreateProcessW failure (e.g. error 203) must fail probe_win32_boundary() closed
        def _exec_failing_create_process(
            sb_self, script_path, args=None, extra_env=None
        ):
            with (
                mock.patch.object(sb_self.k32, "CreateProcessW", return_value=0),
                mock.patch("research.sandbox_win32._get_last_error", return_value=203),
            ):
                return orig_execute(
                    sb_self,
                    script_path,
                    args=args,
                    extra_env={probe_key: probe_val},
                )

        with mock.patch.object(Win32Sandbox, "execute", _exec_failing_create_process):
            with self.assertRaises(OSError) as cm:
                probe_win32_boundary()
        self.assertIn("203", str(cm.exception))
        self.assertNotIn(probe_key, os.environ)


class TestPaiDirResolution(unittest.TestCase):
    """Slice 4/5: Tests for _get_pai_dir resolution, PAI_DIR override, and fail-closed security across platforms."""

    def test_pai_dir_default_fail_closed_when_inaccessible(self):
        from unittest import mock

        from research.sandbox_win32 import _get_pai_dir

        env_copy = os.environ.copy()
        env_copy.pop("PAI_DIR", None)
        with mock.patch.dict(os.environ, env_copy, clear=True):
            with mock.patch("os.makedirs", side_effect=OSError("Permission denied")):
                with self.assertRaises(RuntimeError) as cm:
                    _get_pai_dir()
                self.assertIn("failing closed", str(cm.exception))

    def test_pai_dir_override_valid(self):
        from unittest import mock

        from research.sandbox_win32 import _get_pai_dir

        with tempfile.TemporaryDirectory(prefix="pai_dir_test_") as tmp:
            with mock.patch.dict(os.environ, {"PAI_DIR": tmp}):
                got = _get_pai_dir()
                self.assertEqual(os.path.abspath(got), os.path.abspath(tmp))

    def test_pai_dir_override_unwritable_fail_closed(self):
        from unittest import mock

        from research.sandbox_win32 import _get_pai_dir

        with mock.patch.dict(
            os.environ, {"PAI_DIR": "/invalid/nonexistent/read_only_root/pai"}
        ):
            with mock.patch(
                "os.makedirs", side_effect=OSError("Read-only file system")
            ):
                with self.assertRaises(RuntimeError) as cm:
                    _get_pai_dir()
                self.assertIn("failing closed", str(cm.exception))


class TestWin32PipeDraining(unittest.TestCase):
    """Cross-platform unit tests for Win32Sandbox.execute() pipe draining and output capping."""

    def _make_mocked_sandbox(
        self,
        scratch_dir: str,
        fake_k32,
        timeout_sec: float = 0.25,
        max_output_bytes: int = 65536,
    ):
        from unittest import mock

        from research.sandbox_win32 import Win32Sandbox

        fake_adv = mock.MagicMock()
        fake_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.return_value = 1
        with (
            mock.patch("research.sandbox_win32._get_k32", return_value=fake_k32),
            mock.patch(
                "research.sandbox_win32._get_uenv", return_value=mock.MagicMock()
            ),
            mock.patch("research.sandbox_win32._get_adv", return_value=fake_adv),
        ):
            sb = Win32Sandbox(
                memory_mb=512.0,
                timeout_sec=timeout_sec,
                max_output_bytes=max_output_bytes,
            )
        sb.scratch_dir = scratch_dir
        sb._owned_scratch = False
        sb._is_setup = True
        sb.hJob = 1
        sb.psid = 1
        sb.k32 = fake_k32
        sb.adv = fake_adv
        return sb

    def test_stdout_pipe_flood_drains_without_deadlock(self):
        """A9 regression: draining must continue past max_output_bytes so a 200 KB stdout flood does not deadlock."""
        import ctypes
        import time
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_pipe_test_") as td:
            script_path = os.path.join(td, "flood.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write("# simulated flood script\n")

            pipe_cap = 65536
            pending = bytearray(b"FLOOD_MARKER_START\n" + b"A" * 200000)
            pipe_buf = bytearray()
            state = {"exited": False, "terminated": False}

            def pump_child():
                if state["exited"]:
                    return
                space = pipe_cap - len(pipe_buf)
                if space > 0 and pending:
                    take = min(space, len(pending))
                    pipe_buf.extend(pending[:take])
                    del pending[:take]
                if not pending:
                    with open(
                        os.path.join(td, "std_output.txt"), "w", encoding="utf-8"
                    ) as out_f:
                        out_f.write("B" * 200000)
                    state["exited"] = True

            class FakeK32:
                def CreatePipe(self, h_read, h_write, sa, size):
                    return 1

                def SetHandleInformation(self, handle, mask, flags):
                    return 1

                def InitializeProcThreadAttributeList(
                    self, buf, count, flags, size_ptr
                ):
                    if buf is None:
                        ctypes.cast(
                            size_ptr, ctypes.POINTER(ctypes.c_size_t)
                        ).contents.value = 64
                    return 1

                def UpdateProcThreadAttribute(self, *args):
                    return 1

                def CreateProcessW(self, *args):
                    return 1

                def AssignProcessToJobObject(self, job, proc):
                    return 1

                def ResumeThread(self, thread):
                    pump_child()
                    return 1

                def PeekNamedPipe(
                    self, h_read, buf, buf_size, read_ptr, avail_ptr, left_ptr
                ):
                    pump_child()
                    ctypes.cast(
                        avail_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = len(pipe_buf)
                    return 1

                def ReadFile(
                    self, h_read, chunk_buf, to_read, bytes_read_ptr, overlapped
                ):
                    n = min(int(to_read), len(pipe_buf))
                    if n > 0:
                        data = bytes(pipe_buf[:n])
                        del pipe_buf[:n]
                        ctypes.memmove(chunk_buf, data, n)
                    ctypes.cast(
                        bytes_read_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = n
                    pump_child()
                    return 1

                def WaitForSingleObject(self, proc, ms):
                    pump_child()
                    if state["exited"]:
                        return 0
                    time.sleep(0.02)
                    return 0x00000102  # WAIT_TIMEOUT

                def TerminateJobObject(self, job, code):
                    state["terminated"] = True
                    return 1

                def GetExitCodeProcess(self, proc, code_ptr):
                    ctypes.cast(
                        code_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = 0
                    return 1

                def CloseHandle(self, handle):
                    return 1

                def DeleteProcThreadAttributeList(self, buf):
                    return 1

                def LocalFree(self, ptr):
                    return 0

            sb = self._make_mocked_sandbox(
                td, FakeK32(), timeout_sec=0.25, max_output_bytes=65536
            )
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                res = sb.execute(script_path)

            self.assertFalse(
                state["terminated"],
                "Child deadlocked and had to be terminated by timeout",
            )
            self.assertEqual(res.status, "ok")
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(res.stdout), 65536)
            self.assertIn("FLOOD_MARKER_START", res.stdout)

    def test_infinite_pipe_flood_respects_timeout(self):
        """Negative control: an unbounded continuous stdout flood still terminates at timeout_sec."""
        import ctypes
        import time
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_inf_pipe_test_") as td:
            script_path = os.path.join(td, "inf_flood.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write("# simulated infinite flood script\n")

            state = {"terminated": False}

            class InfiniteFloodK32:
                def CreatePipe(self, *args):
                    return 1

                def SetHandleInformation(self, *args):
                    return 1

                def InitializeProcThreadAttributeList(
                    self, buf, count, flags, size_ptr
                ):
                    if buf is None:
                        ctypes.cast(
                            size_ptr, ctypes.POINTER(ctypes.c_size_t)
                        ).contents.value = 64
                    return 1

                def UpdateProcThreadAttribute(self, *args):
                    return 1

                def CreateProcessW(self, *args):
                    return 1

                def AssignProcessToJobObject(self, *args):
                    return 1

                def ResumeThread(self, *args):
                    return 1

                def PeekNamedPipe(
                    self, h_read, buf, buf_size, read_ptr, avail_ptr, left_ptr
                ):
                    ctypes.cast(
                        avail_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = 4096
                    return 1

                def ReadFile(
                    self, h_read, chunk_buf, to_read, bytes_read_ptr, overlapped
                ):
                    n = min(int(to_read), 4096)
                    ctypes.memmove(chunk_buf, b"X" * n, n)
                    ctypes.cast(
                        bytes_read_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = n
                    return 1

                def WaitForSingleObject(self, proc, ms):
                    time.sleep(0.02)
                    return 0x00000102  # WAIT_TIMEOUT

                def TerminateJobObject(self, job, code):
                    state["terminated"] = True
                    return 1

                def GetExitCodeProcess(self, proc, code_ptr):
                    ctypes.cast(
                        code_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = 99
                    return 1

                def CloseHandle(self, handle):
                    return 1

                def DeleteProcThreadAttributeList(self, buf):
                    return 1

                def LocalFree(self, ptr):
                    return 0

            sb = self._make_mocked_sandbox(
                td, InfiniteFloodK32(), timeout_sec=0.15, max_output_bytes=65536
            )
            t_start = time.monotonic()
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                res = sb.execute(script_path)
            elapsed = time.monotonic() - t_start

            self.assertTrue(state["terminated"])
            self.assertEqual(res.status, "timeout")
            self.assertEqual(res.exit_code, 99)
            self.assertEqual(len(res.stdout), 65536)
            self.assertLess(elapsed, 1.5)

    def test_job_object_cpu_quota_exit_classified_as_timeout(self):
        """Regression: Job Object PerProcessUserTimeLimit exit (ERROR_NOT_ENOUGH_QUOTA 1816) must report status='timeout'."""
        import ctypes
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_cpu_quota_test_") as td:
            script_path = os.path.join(td, "cpu_loop.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write("while True: pass\n")

            class CpuQuotaK32:
                def CreatePipe(self, *args):
                    return 1

                def SetHandleInformation(self, *args):
                    return 1

                def InitializeProcThreadAttributeList(
                    self, buf, count, flags, size_ptr
                ):
                    if buf is None:
                        ctypes.cast(
                            size_ptr, ctypes.POINTER(ctypes.c_uint32)
                        ).contents.value = 64
                    return 1

                def UpdateProcThreadAttribute(self, *args):
                    return 1

                def CreateProcessW(self, *args):
                    return 1

                def AssignProcessToJobObject(self, *args):
                    return 1

                def ResumeThread(self, *args):
                    return 1

                def PeekNamedPipe(
                    self, h_read, buf, buf_size, read_ptr, avail_ptr, left_ptr
                ):
                    ctypes.cast(
                        avail_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = 0
                    return 1

                def ReadFile(self, *args):
                    return 0

                def WaitForSingleObject(self, proc, ms):
                    # Kernel terminated process due to PerProcessUserTimeLimit before wall-clock poll fired
                    return 0  # WAIT_OBJECT_0

                def TerminateJobObject(self, *args):
                    return 1

                def GetExitCodeProcess(self, proc, code_ptr):
                    ctypes.cast(
                        code_ptr, ctypes.POINTER(ctypes.c_uint32)
                    ).contents.value = 1816  # ERROR_NOT_ENOUGH_QUOTA
                    return 1

                def CloseHandle(self, handle):
                    return 1

                def DeleteProcThreadAttributeList(self, buf):
                    return 1

                def LocalFree(self, ptr):
                    return 0

            sb = self._make_mocked_sandbox(
                td, CpuQuotaK32(), timeout_sec=1.0, max_output_bytes=65536
            )
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                res = sb.execute(script_path)

            self.assertEqual(res.status, "timeout")
            self.assertEqual(res.exit_code, 1816)


class TestWin32SandboxHardening(unittest.TestCase):
    """Cross-platform regression tests for Win32 ctypes signatures, c_size_t ABI, error handling, cleanup, and symlink rejection."""

    def test_dll_loaders_declare_explicit_argtypes_and_restype(self):
        """_get_k32, _get_uenv, and _get_adv must declare argtypes and restype for every invoked Win32 API."""
        import ctypes
        from unittest import mock

        from research import sandbox_win32

        class FakeFunc:
            def __init__(self):
                self.argtypes = None
                self.restype = "UNSET"

        class FakeDLL:
            def __init__(self, name, use_last_error=False):
                self._name = name
                self._use_last_error = use_last_error
                self._funcs = {}

            def __getattr__(self, item):
                if item not in self._funcs:
                    self._funcs[item] = FakeFunc()
                return self._funcs[item]

        with mock.patch.object(ctypes, "WinDLL", FakeDLL, create=True):
            k32 = sandbox_win32._get_k32()
            uenv = sandbox_win32._get_uenv()
            adv = sandbox_win32._get_adv()

        expected_k32 = [
            "CreateJobObjectW",
            "SetInformationJobObject",
            "LocalFree",
            "CreatePipe",
            "SetHandleInformation",
            "InitializeProcThreadAttributeList",
            "UpdateProcThreadAttribute",
            "DeleteProcThreadAttributeList",
            "CreateProcessW",
            "AssignProcessToJobObject",
            "ResumeThread",
            "PeekNamedPipe",
            "ReadFile",
            "WaitForSingleObject",
            "TerminateJobObject",
            "TerminateProcess",
            "GetExitCodeProcess",
            "CloseHandle",
        ]
        for fn_name in expected_k32:
            fn = getattr(k32, fn_name)
            self.assertIsNotNone(fn.argtypes, f"kernel32.{fn_name} missing argtypes")
            self.assertNotEqual(
                fn.restype, "UNSET", f"kernel32.{fn_name} missing restype"
            )
            if fn_name != "DeleteProcThreadAttributeList":
                self.assertIsNotNone(
                    fn.restype, f"kernel32.{fn_name} restype must be non-null"
                )

        # InitializeProcThreadAttributeList must accept POINTER(c_size_t) for lpSize
        self.assertEqual(
            k32.InitializeProcThreadAttributeList.argtypes[3],
            ctypes.POINTER(ctypes.c_size_t),
        )

        for fn_name in ("CreateAppContainerProfile", "DeleteAppContainerProfile"):
            fn = getattr(uenv, fn_name)
            self.assertIsNotNone(fn.argtypes, f"userenv.{fn_name} missing argtypes")
            self.assertIsNotNone(fn.restype, f"userenv.{fn_name} missing restype")

        for fn_name in (
            "ConvertSidToStringSidW",
            "ConvertStringSecurityDescriptorToSecurityDescriptorW",
            "FreeSid",
        ):
            fn = getattr(adv, fn_name)
            self.assertIsNotNone(fn.argtypes, f"advapi32.{fn_name} missing argtypes")
            self.assertIsNotNone(fn.restype, f"advapi32.{fn_name} missing restype")

    def _make_tracking_harness(self, fail_at: str = ""):
        import ctypes

        events = {
            "attr_size_bytes": [],
            "closed_handles": 0,
            "deleted_attr_list": 0,
            "freed_sd": 0,
            "terminated_proc": 0,
            "cmd_lines": [],
        }

        class TrackingAdv:
            def ConvertStringSecurityDescriptorToSecurityDescriptorW(
                self, sddl, rev, sd_ptr, size_ptr
            ):
                if fail_at == "ConvertStringSecurityDescriptorToSecurityDescriptorW":
                    return 0
                ctypes.cast(
                    sd_ptr, ctypes.POINTER(ctypes.c_void_p)
                ).contents.value = 0x1234
                return 1

        class TrackingK32:
            def CreatePipe(self, h_read, h_write, sa, size):
                if fail_at == "CreatePipe":
                    return 0
                return 1

            def SetHandleInformation(self, handle, mask, flags):
                if fail_at == "SetHandleInformation":
                    return 0
                return 1

            def InitializeProcThreadAttributeList(self, buf, count, flags, size_ptr):
                events["attr_size_bytes"].append(ctypes.sizeof(size_ptr._obj))
                if buf is None:
                    if fail_at == "InitializeProcThreadAttributeList_size":
                        return 0
                    ctypes.cast(
                        size_ptr, ctypes.POINTER(ctypes.c_size_t)
                    ).contents.value = 64
                    return 0  # Real Windows returns FALSE with ERROR_INSUFFICIENT_BUFFER on size query
                if fail_at == "InitializeProcThreadAttributeList_init":
                    return 0
                return 1

            def UpdateProcThreadAttribute(self, *args):
                if fail_at == "UpdateProcThreadAttribute":
                    return 0
                return 1

            def CreateProcessW(self, *args):
                events["cmd_lines"].append(args[1] if len(args) > 1 else None)
                if fail_at == "CreateProcessW":
                    return 0
                return 1

            def AssignProcessToJobObject(self, job, proc):
                if fail_at == "AssignProcessToJobObject":
                    return 0
                return 1

            def ResumeThread(self, thread):
                if fail_at == "ResumeThread":
                    return 0xFFFFFFFF
                return 1

            def PeekNamedPipe(
                self, h_read, buf, buf_size, read_ptr, avail_ptr, left_ptr
            ):
                ctypes.cast(
                    avail_ptr, ctypes.POINTER(ctypes.c_uint32)
                ).contents.value = 0
                return 1

            def ReadFile(self, *args):
                return 0

            def WaitForSingleObject(self, proc, ms):
                return 0

            def TerminateJobObject(self, job, code):
                return 1

            def TerminateProcess(self, proc, code):
                events["terminated_proc"] += 1
                return 1

            def GetExitCodeProcess(self, proc, code_ptr):
                if fail_at == "GetExitCodeProcess":
                    return 0
                ctypes.cast(
                    code_ptr, ctypes.POINTER(ctypes.c_uint32)
                ).contents.value = 0
                return 1

            def CloseHandle(self, handle):
                events["closed_handles"] += 1
                return 1

            def DeleteProcThreadAttributeList(self, buf):
                events["deleted_attr_list"] += 1

            def LocalFree(self, ptr):
                events["freed_sd"] += 1
                return 0

        return TrackingK32(), TrackingAdv(), events

    def _build_sandbox(self, td: str, k32, adv):
        from unittest import mock

        from research.sandbox_win32 import Win32Sandbox

        with (
            mock.patch("research.sandbox_win32._get_k32", return_value=k32),
            mock.patch(
                "research.sandbox_win32._get_uenv", return_value=mock.MagicMock()
            ),
            mock.patch("research.sandbox_win32._get_adv", return_value=adv),
        ):
            sb = Win32Sandbox(memory_mb=512.0, timeout_sec=1.0, max_output_bytes=4096)
        sb.scratch_dir = td
        sb._owned_scratch = False
        sb._is_setup = True
        sb.hJob = 1
        sb.psid = 1
        sb.k32 = k32
        sb.adv = adv
        return sb

    def test_execute_uses_c_size_t_for_attr_size_and_cleans_up_on_success(self):
        """execute() must pass c_size_t to InitializeProcThreadAttributeList and release all resources once."""
        import ctypes
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_sizet_") as td:
            script = os.path.join(td, "ok.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            k32, adv, events = self._make_tracking_harness()
            sb = self._build_sandbox(td, k32, adv)
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                res = sb.execute(script)

            self.assertEqual(res.status, "ok")
            self.assertEqual(
                events["attr_size_bytes"], [ctypes.sizeof(ctypes.c_size_t)] * 2
            )
            self.assertEqual(
                events["closed_handles"], 4
            )  # hProcess, hThread, hWriteOut, hReadOut
            self.assertEqual(events["deleted_attr_list"], 1)
            self.assertEqual(events["freed_sd"], 1)

    def test_execute_raises_oserror_and_releases_resources_on_api_failures(self):
        """Every Win32 API failure during execute() must raise OSError and release all acquired resources."""
        from unittest import mock

        cases = [
            # (fail_at, expected_closed_handles, expected_deleted_attr, expected_freed_sd, expected_terminated)
            ("ConvertStringSecurityDescriptorToSecurityDescriptorW", 0, 0, 0, 0),
            ("CreatePipe", 0, 0, 1, 0),
            ("SetHandleInformation", 2, 0, 1, 0),
            ("InitializeProcThreadAttributeList_size", 2, 0, 1, 0),
            ("InitializeProcThreadAttributeList_init", 2, 0, 1, 0),
            ("UpdateProcThreadAttribute", 2, 1, 1, 0),
            ("CreateProcessW", 2, 1, 1, 0),
            ("AssignProcessToJobObject", 4, 1, 1, 1),
            ("ResumeThread", 4, 1, 1, 1),
            ("GetExitCodeProcess", 4, 1, 1, 0),
        ]

        with tempfile.TemporaryDirectory(prefix="pai_win32_fail_") as td:
            script = os.path.join(td, "fail.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('x')\n")

            for fail_at, exp_handles, exp_attr, exp_sd, exp_term in cases:
                with self.subTest(fail_at=fail_at):
                    k32, adv, events = self._make_tracking_harness(fail_at=fail_at)
                    sb = self._build_sandbox(td, k32, adv)
                    with mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value="python.exe",
                    ):
                        with self.assertRaises(OSError):
                            sb.execute(script)
                    self.assertEqual(events["closed_handles"], exp_handles)
                    self.assertEqual(events["deleted_attr_list"], exp_attr)
                    self.assertEqual(events["freed_sd"], exp_sd)
                    self.assertEqual(events["terminated_proc"], exp_term)

    def test_execute_skips_symlinked_std_output_and_std_error(self):
        """Symlinked std_output.txt and std_error.txt must not be read into SandboxResult."""
        import stat
        from types import SimpleNamespace
        from unittest import mock

        with (
            tempfile.TemporaryDirectory(prefix="pai_win32_sym_out_") as outside_dir,
            tempfile.TemporaryDirectory(prefix="pai_win32_sym_scratch_") as scratch_dir,
        ):
            secret_path = os.path.join(outside_dir, "secret.txt")
            with open(secret_path, "w", encoding="utf-8") as f:
                f.write("WIN32_HOST_SECRET")

            script = os.path.join(scratch_dir, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            out_path = os.path.join(scratch_dir, "std_output.txt")
            err_path = os.path.join(scratch_dir, "std_error.txt")
            real_lstat = os.lstat
            mocked_reparse = False
            try:
                os.symlink(secret_path, out_path)
                os.symlink(secret_path, err_path)
            except OSError:
                # Fallback for unprivileged Windows environments where os.symlink is denied:
                # write sentinel files and simulate symlink/reparse metadata via os.lstat.
                mocked_reparse = True
                for p in (out_path, err_path):
                    with open(p, "w", encoding="utf-8") as f:
                        f.write("WIN32_HOST_SECRET")

            def _fake_lstat(path, *args, **kwargs):
                if os.path.abspath(path) in (
                    os.path.abspath(out_path),
                    os.path.abspath(err_path),
                ):
                    return SimpleNamespace(
                        st_mode=stat.S_IFLNK | 0o777, st_reparse_tag=0xA000000C
                    )
                return real_lstat(path, *args, **kwargs)

            k32, adv, _ = self._make_tracking_harness()
            sb = self._build_sandbox(scratch_dir, k32, adv)
            lstat_ctx = (
                mock.patch("research.sandbox_win32.os.lstat", side_effect=_fake_lstat)
                if mocked_reparse
                else mock.patch("research.sandbox_win32.os.lstat", wraps=real_lstat)
            )
            with (
                mock.patch(
                    "research.sandbox_win32.ensure_sandbox_runtime",
                    return_value="python.exe",
                ),
                lstat_ctx,
            ):
                res = sb.execute(script)

            self.assertEqual(res.status, "ok")
            self.assertNotIn("WIN32_HOST_SECRET", res.stdout)
            self.assertNotIn("WIN32_HOST_SECRET", res.stderr)

    @staticmethod
    def _parse_win32_cmdline(cmdline: str) -> list[str]:
        """Minimal Microsoft CommandLineToArgvW parser for round-trip verification."""
        args: list[str] = []
        i = 0
        n = len(cmdline)
        while i < n:
            while i < n and cmdline[i] in (" ", "\t"):
                i += 1
            if i >= n:
                break
            buf: list[str] = []
            in_quotes = False
            while i < n:
                c = cmdline[i]
                if c == "\\":
                    bs_count = 0
                    while i < n and cmdline[i] == "\\":
                        bs_count += 1
                        i += 1
                    if i < n and cmdline[i] == '"':
                        buf.append("\\" * (bs_count // 2))
                        if bs_count % 2 == 1:
                            buf.append('"')
                        else:
                            in_quotes = not in_quotes
                        i += 1
                    else:
                        buf.append("\\" * bs_count)
                elif c == '"':
                    if in_quotes and i + 1 < n and cmdline[i + 1] == '"':
                        buf.append('"')
                        i += 2
                    else:
                        in_quotes = not in_quotes
                        i += 1
                elif c in (" ", "\t") and not in_quotes:
                    break
                else:
                    buf.append(c)
                    i += 1
            args.append("".join(buf))
        return args

    def test_execute_stages_outside_sibling_prefix_traversal_symlink_and_cross_drive_paths(
        self,
    ):
        """Sibling-prefix, '..' traversal, escaping symlinks, and cross-drive paths must copy into run_target.py."""
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_stage_") as root_dir:
            scratch_dir = os.path.join(root_dir, "pai_scratch")
            sibling_dir = os.path.join(root_dir, "pai_scratch_outside")
            nested_dir = os.path.join(scratch_dir, "nested")
            os.makedirs(nested_dir, exist_ok=True)
            os.makedirs(sibling_dir, exist_ok=True)

            outside_script = os.path.join(sibling_dir, "evil.py")
            with open(outside_script, "w", encoding="utf-8") as f:
                f.write("print('outside')\n")

            traversal_path = os.path.join(
                scratch_dir, "..", "pai_scratch_outside", "evil.py"
            )
            in_scratch_script = os.path.join(scratch_dir, "inside.py")
            with open(in_scratch_script, "w", encoding="utf-8") as f:
                f.write("print('inside')\n")
            nested_script = os.path.join(nested_dir, "nested.py")
            with open(nested_script, "w", encoding="utf-8") as f:
                f.write("print('nested')\n")

            run_target = os.path.join(scratch_dir, "run_target.py")

            # 1. Sibling-prefix path and '..' traversal path must stage to run_target.py
            for label, candidate in (
                ("sibling_prefix", outside_script),
                ("dotdot_traversal", traversal_path),
            ):
                with self.subTest(case=label):
                    if os.path.exists(run_target):
                        os.remove(run_target)
                    k32, adv, events = self._make_tracking_harness()
                    sb = self._build_sandbox(scratch_dir, k32, adv)
                    with mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value="python.exe",
                    ):
                        res = sb.execute(candidate)
                    self.assertEqual(res.status, "ok")
                    self.assertTrue(os.path.exists(run_target))
                    parsed = self._parse_win32_cmdline(events["cmd_lines"][0])
                    self.assertEqual(parsed[5], run_target)

            # 2. Symlink inside scratch_dir pointing outside must stage to run_target.py
            with self.subTest(case="escaping_symlink"):
                if os.path.exists(run_target):
                    os.remove(run_target)
                symlink_script = os.path.join(scratch_dir, "escape_link.py")
                real_realpath = os.path.realpath
                mocked_realpath = False
                try:
                    os.symlink(outside_script, symlink_script)
                except OSError:
                    # Fallback for unprivileged Windows environments where os.symlink is denied
                    mocked_realpath = True
                    with open(symlink_script, "w", encoding="utf-8") as f:
                        f.write("print('outside')\n")

                def _fake_realpath(p):
                    if os.path.abspath(p) == os.path.abspath(symlink_script):
                        return real_realpath(outside_script)
                    return real_realpath(p)

                k32, adv, events = self._make_tracking_harness()
                sb = self._build_sandbox(scratch_dir, k32, adv)
                realpath_ctx = (
                    mock.patch(
                        "research.sandbox_win32.os.path.realpath",
                        side_effect=_fake_realpath,
                    )
                    if mocked_realpath
                    else mock.patch(
                        "research.sandbox_win32.os.path.realpath", wraps=real_realpath
                    )
                )
                with (
                    mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value="python.exe",
                    ),
                    realpath_ctx,
                ):
                    res = sb.execute(symlink_script)
                self.assertEqual(res.status, "ok")
                self.assertTrue(os.path.exists(run_target))
                parsed = self._parse_win32_cmdline(events["cmd_lines"][0])
                self.assertEqual(parsed[5], run_target)

            # 3. Cross-drive ValueError from os.path.commonpath must stage to run_target.py
            with self.subTest(case="cross_drive_value_error"):
                if os.path.exists(run_target):
                    os.remove(run_target)
                k32, adv, events = self._make_tracking_harness()
                sb = self._build_sandbox(scratch_dir, k32, adv)
                with (
                    mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value="python.exe",
                    ),
                    mock.patch(
                        "research.sandbox_win32.os.path.commonpath",
                        side_effect=ValueError("Paths don't have the same drive"),
                    ),
                ):
                    res = sb.execute(outside_script)
                self.assertEqual(res.status, "ok")
                self.assertTrue(os.path.exists(run_target))
                parsed = self._parse_win32_cmdline(events["cmd_lines"][0])
                self.assertEqual(parsed[5], run_target)

            # 4. Positive controls: valid scripts inside scratch_dir run in place without copying
            for label, valid_script in (
                ("in_scratch_root", in_scratch_script),
                ("in_scratch_nested", nested_script),
            ):
                with self.subTest(case=label):
                    if os.path.exists(run_target):
                        os.remove(run_target)
                    k32, adv, events = self._make_tracking_harness()
                    sb = self._build_sandbox(scratch_dir, k32, adv)
                    with mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value="python.exe",
                    ):
                        res = sb.execute(valid_script)
                    self.assertEqual(res.status, "ok")
                    self.assertFalse(os.path.exists(run_target))
                    parsed = self._parse_win32_cmdline(events["cmd_lines"][0])
                    self.assertEqual(parsed[5], valid_script)

    def test_execute_escapes_cmdline_quotes_backslashes_and_empty_args(self):
        """execute() must escape embedded quotes, trailing backslashes, and empty args via subprocess.list2cmdline."""
        import subprocess
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_cmdline_") as td:
            script = os.path.join(td, "echo.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            tricky_args = [
                'foo" --evil "bar',
                "C:\\dir with space\\",
                "trail\\",
                'nested\\\\"quote',
                "",
                "plain",
            ]
            runtime_py = "C:\\Program Files\\HUGUR Runtime\\python.exe"
            expected_argv = [runtime_py, "-I", "-B", "-s", "-S", script, *tricky_args]

            k32, adv, events = self._make_tracking_harness()
            sb = self._build_sandbox(td, k32, adv)
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime", return_value=runtime_py
            ):
                res = sb.execute(script, args=tricky_args)

            self.assertEqual(res.status, "ok")
            self.assertEqual(len(events["cmd_lines"]), 1)
            cmd_line = events["cmd_lines"][0]
            self.assertEqual(cmd_line, subprocess.list2cmdline(expected_argv))
            self.assertEqual(self._parse_win32_cmdline(cmd_line), expected_argv)

    def test_execute_rejects_nul_byte_in_cmdline_args_before_create_process(self):
        """Negative control: NUL bytes in command-line arguments must raise ValueError before CreateProcessW."""
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_nul_") as td:
            script = os.path.join(td, "ok.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            cases = [
                ("arg_with_nul", "python.exe", ["ok", "bad\x00arg"]),
                ("runtime_with_nul", "python\x00.exe", ["ok"]),
            ]
            for label, runtime_py, args in cases:
                with self.subTest(case=label):
                    k32, adv, events = self._make_tracking_harness()
                    sb = self._build_sandbox(td, k32, adv)
                    with mock.patch(
                        "research.sandbox_win32.ensure_sandbox_runtime",
                        return_value=runtime_py,
                    ):
                        with self.assertRaises(ValueError):
                            sb.execute(script, args=args)
                    self.assertEqual(events["cmd_lines"], [])
                    self.assertEqual(events["closed_handles"], 0)
                    self.assertEqual(events["freed_sd"], 0)


class TestWin32UnicodeEnvBlock(unittest.TestCase):
    """Cross-platform unit tests for Win32 CreateProcessW UTF-16LE lpEnvironment isolation."""

    @staticmethod
    def _decode_env_block(buf) -> list[str]:
        raw = buf.raw
        assert len(raw) % 2 == 0, "UTF-16LE buffer must have even byte length"
        assert raw.endswith(b"\x00\x00\x00\x00"), (
            "UTF-16LE buffer must be double-NUL terminated"
        )
        decoded = raw.decode("utf-16-le")
        if decoded == "\x00\x00":
            return []
        return decoded[:-2].split("\x00")

    def _make_capturing_sandbox(self, td: str, on_create_process=None):
        import ctypes
        from unittest import mock

        from research.sandbox_win32 import Win32Sandbox

        captured = []

        class CapturingAdv:
            def ConvertStringSecurityDescriptorToSecurityDescriptorW(
                self, sddl, rev, sd_ptr, size_ptr
            ):
                ctypes.cast(
                    sd_ptr, ctypes.POINTER(ctypes.c_void_p)
                ).contents.value = 0x1234
                return 1

        class CapturingK32:
            def CreatePipe(self, *args):
                return 1

            def SetHandleInformation(self, *args):
                return 1

            def InitializeProcThreadAttributeList(self, buf, count, flags, size_ptr):
                if buf is None:
                    ctypes.cast(
                        size_ptr, ctypes.POINTER(ctypes.c_size_t)
                    ).contents.value = 64
                    return 0
                return 1

            def UpdateProcThreadAttribute(self, *args):
                return 1

            def CreateProcessW(
                self,
                app_name,
                cmd_line,
                proc_attrs,
                thread_attrs,
                inherit_handles,
                creation_flags,
                environment,
                current_dir,
                startup_info,
                proc_info,
            ):
                record = {
                    "flags": creation_flags,
                    "env_buf": environment,
                    "env_bytes": environment.raw if environment is not None else None,
                    "os_environ_snapshot": dict(os.environ),
                }
                captured.append(record)
                if on_create_process is not None:
                    on_create_process(record)
                return 1

            def AssignProcessToJobObject(self, *args):
                return 1

            def ResumeThread(self, *args):
                return 1

            def PeekNamedPipe(
                self, h_read, buf, buf_size, read_ptr, avail_ptr, left_ptr
            ):
                ctypes.cast(
                    avail_ptr, ctypes.POINTER(ctypes.c_uint32)
                ).contents.value = 0
                return 1

            def ReadFile(self, *args):
                return 0

            def WaitForSingleObject(self, *args):
                return 0

            def TerminateJobObject(self, *args):
                return 1

            def TerminateProcess(self, *args):
                return 1

            def GetExitCodeProcess(self, proc, code_ptr):
                ctypes.cast(
                    code_ptr, ctypes.POINTER(ctypes.c_uint32)
                ).contents.value = 0
                return 1

            def CloseHandle(self, *args):
                return 1

            def DeleteProcThreadAttributeList(self, *args):
                return None

            def LocalFree(self, *args):
                return 0

        k32 = CapturingK32()
        adv = CapturingAdv()
        with (
            mock.patch("research.sandbox_win32._get_k32", return_value=k32),
            mock.patch(
                "research.sandbox_win32._get_uenv", return_value=mock.MagicMock()
            ),
            mock.patch("research.sandbox_win32._get_adv", return_value=adv),
        ):
            sb = Win32Sandbox(memory_mb=512.0, timeout_sec=1.0, max_output_bytes=4096)
        sb.scratch_dir = td
        sb._owned_scratch = False
        sb._is_setup = True
        sb.hJob = 1
        sb.psid = 1
        sb.k32 = k32
        sb.adv = adv
        return sb, captured

    def test_build_env_block_utf16le_encoding_case_insensitive_override_and_sorting(
        self,
    ):
        """Helper must deduplicate case-insensitively, sort by uppercase key, and encode double-NUL UTF-16LE."""
        from research.sandbox_win32 import _build_win32_unicode_env_block

        base_env = {
            "z_key": "last",
            "Path": "C:\\old",
            "a_key": "first",
            "pai_hmac_key": "stale-key",
        }
        extra_env = {
            "PATH": "C:\\new",
            "PAI_HMAC_KEY": "fresh-key",
            "UNICODE_VAL": "héllo-🌍",
        }

        buf = _build_win32_unicode_env_block(extra_env, base_env=base_env)
        entries = self._decode_env_block(buf)

        self.assertEqual(
            entries,
            [
                "a_key=first",
                "PAI_HMAC_KEY=fresh-key",
                "PATH=C:\\new",
                "UNICODE_VAL=héllo-🌍",
                "z_key=last",
            ],
        )
        # Verify exact UTF-16LE byte layout (2 bytes per BMP code unit, 4 bytes per astral char)
        expected_raw = ("\x00".join(entries) + "\x00\x00").encode("utf-16-le")
        self.assertEqual(buf.raw, expected_raw)

    def test_build_env_block_preserves_windows_drive_vars_in_base_env(self):
        """Windows hidden drive-directory entries like '=C:' in base_env must be preserved."""
        from research.sandbox_win32 import _build_win32_unicode_env_block

        buf = _build_win32_unicode_env_block(
            {"PAI_SESSION_NONCE": "nonce-1"},
            base_env={"=C:": "C:\\workspace", "TEMP": "C:\\Temp"},
        )
        entries = self._decode_env_block(buf)
        self.assertEqual(
            entries,
            [
                "=C:=C:\\workspace",
                "PAI_SESSION_NONCE=nonce-1",
                "TEMP=C:\\Temp",
            ],
        )

    def test_build_env_block_rejects_malformed_extra_env(self):
        """Negative controls: empty keys, '=' in keys, and NUL bytes in keys/values must raise ValueError."""
        from research.sandbox_win32 import _build_win32_unicode_env_block

        invalid_cases = [
            {"": "empty-key"},
            {"BAD=KEY": "equals-in-key"},
            {"BAD\x00KEY": "nul-in-key"},
            {"GOOD_KEY": "nul\x00in-value"},
        ]
        for bad_extra in invalid_cases:
            with self.subTest(bad_extra=bad_extra):
                with self.assertRaises(ValueError):
                    _build_win32_unicode_env_block(bad_extra, base_env={"A": "1"})

    def test_execute_passes_unicode_env_block_and_never_mutates_os_environ(self):
        """Win32Sandbox.execute must pass lpEnvironment + CREATE_UNICODE_ENVIRONMENT without touching os.environ."""
        from unittest import mock

        from research.sandbox_win32 import CREATE_UNICODE_ENVIRONMENT

        sentinel_key = "PAI_TEST_WIN32_ENV_BLOCK_KEY"
        nonce_key = "PAI_TEST_WIN32_ENV_BLOCK_NONCE"
        os.environ.pop(sentinel_key, None)
        os.environ.pop(nonce_key, None)

        with tempfile.TemporaryDirectory(prefix="pai_win32_env_") as td:
            script = os.path.join(td, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            sb, captured = self._make_capturing_sandbox(td)
            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                res = sb.execute(
                    script,
                    extra_env={
                        sentinel_key: "run-secret-val",
                        nonce_key: "run-nonce-val",
                    },
                )

            self.assertEqual(res.status, "ok")
            self.assertEqual(len(captured), 1)
            call = captured[0]
            self.assertTrue(call["flags"] & CREATE_UNICODE_ENVIRONMENT)
            self.assertIsNotNone(call["env_buf"])
            entries = self._decode_env_block(call["env_buf"])
            self.assertIn(f"{sentinel_key}=run-secret-val", entries)
            self.assertIn(f"{nonce_key}=run-nonce-val", entries)
            # os.environ must never have been mutated during or after CreateProcessW
            self.assertNotIn(sentinel_key, call["os_environ_snapshot"])
            self.assertNotIn(nonce_key, call["os_environ_snapshot"])
            self.assertNotIn(sentinel_key, os.environ)
            self.assertNotIn(nonce_key, os.environ)

    def test_execute_with_none_or_empty_extra_env_passes_scrubbed_environment(self):
        """Calls with extra_env=None or {} must pass a scrubbed UTF-16LE env block with CREATE_UNICODE_ENVIRONMENT."""
        from unittest import mock

        from research.sandbox_win32 import CREATE_UNICODE_ENVIRONMENT

        canary_key = "HUGUR_ENV_CANARY"
        canary_val = "dummy_secret_value"

        with tempfile.TemporaryDirectory(prefix="pai_win32_noenv_") as td:
            script = os.path.join(td, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            for extra in (None, {}):
                with self.subTest(extra_env=extra):
                    sb, captured = self._make_capturing_sandbox(td)
                    with (
                        mock.patch.dict(os.environ, {canary_key: canary_val}),
                        mock.patch(
                            "research.sandbox_win32.ensure_sandbox_runtime",
                            return_value="python.exe",
                        ),
                    ):
                        res = sb.execute(script, extra_env=extra)

                    self.assertEqual(res.status, "ok")
                    self.assertEqual(len(captured), 1)
                    self.assertIsNotNone(captured[0]["env_buf"])
                    self.assertTrue(captured[0]["flags"] & CREATE_UNICODE_ENVIRONMENT)
                    entries = self._decode_env_block(captured[0]["env_buf"])
                    self.assertNotIn(f"{canary_key}={canary_val}", entries)
                    env_map = dict(entry.split("=", 1) for entry in entries)
                    self.assertEqual(env_map.get("LOCALAPPDATA"), td)
                    self.assertEqual(env_map.get("TEMP"), td)
                    self.assertEqual(env_map.get("TMP"), td)
                    self.assertEqual(env_map.get("PYTHONIOENCODING"), "utf-8")
                    self.assertEqual(env_map.get("PYTHONDONTWRITEBYTECODE"), "1")
                    self.assertEqual(env_map.get("PYTHONUNBUFFERED"), "1")
                    for req_key in (
                        "SYSTEMROOT",
                        "SYSTEMDRIVE",
                        "WINDIR",
                        "COMSPEC",
                        "PATHEXT",
                        "PATH",
                    ):
                        self.assertIn(req_key, env_map)

    def test_scrubbed_env_omits_host_secrets_and_preserves_windows_keys_and_extra_env(
        self,
    ):
        """Both default helper calls and Win32Sandbox.execute must strip host secrets while keeping allowlisted keys and extra_env."""
        from unittest import mock

        from research.sandbox_win32 import (
            CREATE_UNICODE_ENVIRONMENT,
            _build_win32_unicode_env_block,
        )

        host_patch = {
            "HUGUR_ENV_CANARY": "dummy_secret_value",
            "OPENAI_API_KEY": "sk-dummy-canary-key",
            "USERPROFILE": r"C:\Users\alice",
            "APPDATA": r"C:\Users\alice\AppData\Roaming",
            "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
            "SystemRoot": r"C:\Windows",
            "SystemDrive": "C:",
            "windir": r"C:\Windows",
            "ComSpec": r"C:\Windows\System32\cmd.exe",
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        }

        with mock.patch.dict(os.environ, host_patch, clear=True):
            buf = _build_win32_unicode_env_block({"PAI_SESSION_NONCE": "inert-nonce"})
            entries = self._decode_env_block(buf)
            self.assertNotIn("HUGUR_ENV_CANARY=dummy_secret_value", entries)
            self.assertNotIn("OPENAI_API_KEY=sk-dummy-canary-key", entries)
            self.assertNotIn(r"USERPROFILE=C:\Users\alice", entries)
            self.assertNotIn(r"APPDATA=C:\Users\alice\AppData\Roaming", entries)
            self.assertNotIn(r"LOCALAPPDATA=C:\Users\alice\AppData\Local", entries)
            self.assertIn("PAI_SESSION_NONCE=inert-nonce", entries)
            self.assertIn(r"LOCALAPPDATA=C:\Windows\Temp", entries)
            self.assertIn(r"TEMP=C:\Windows\Temp", entries)
            self.assertIn(r"TMP=C:\Windows\Temp", entries)
            self.assertIn(r"SYSTEMROOT=C:\Windows", entries)
            self.assertIn("SYSTEMDRIVE=C:", entries)
            self.assertIn(r"WINDIR=C:\Windows", entries)
            self.assertIn(r"COMSPEC=C:\Windows\System32\cmd.exe", entries)
            self.assertIn("PATHEXT=.COM;.EXE;.BAT;.CMD", entries)

        with tempfile.TemporaryDirectory(prefix="pai_win32_scrub_") as td:
            script = os.path.join(td, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            cases = [
                (None, {}),
                (
                    {
                        "PAI_SESSION_NONCE": "inert-nonce",
                        "pythonioencoding": "utf-8:replace",
                    },
                    {
                        "PAI_SESSION_NONCE": "inert-nonce",
                        "pythonioencoding": "utf-8:replace",
                    },
                ),
            ]
            for extra_env, expected_extra in cases:
                with self.subTest(extra_env=extra_env):
                    sb, captured = self._make_capturing_sandbox(td)
                    with (
                        mock.patch.dict(os.environ, host_patch, clear=True),
                        mock.patch(
                            "research.sandbox_win32.ensure_sandbox_runtime",
                            return_value=r"C:\ProgramData\PAI\sandbox_runtime\python.exe",
                        ),
                    ):
                        res = sb.execute(script, extra_env=extra_env)

                    self.assertEqual(res.status, "ok")
                    self.assertEqual(len(captured), 1)
                    self.assertTrue(captured[0]["flags"] & CREATE_UNICODE_ENVIRONMENT)
                    entries = self._decode_env_block(captured[0]["env_buf"])
                    env_map = dict(entry.split("=", 1) for entry in entries)
                    env_upper = {k.upper(): v for k, v in env_map.items()}

                    for forbidden in (
                        "HUGUR_ENV_CANARY",
                        "OPENAI_API_KEY",
                        "USERPROFILE",
                        "APPDATA",
                    ):
                        self.assertNotIn(forbidden, env_upper)

                    self.assertEqual(env_upper["SYSTEMROOT"], r"C:\Windows")
                    self.assertEqual(env_upper["SYSTEMDRIVE"], "C:")
                    self.assertEqual(env_upper["WINDIR"], r"C:\Windows")
                    self.assertEqual(
                        env_upper["COMSPEC"], r"C:\Windows\System32\cmd.exe"
                    )
                    self.assertEqual(env_upper["PATHEXT"], ".COM;.EXE;.BAT;.CMD")
                    self.assertEqual(
                        env_upper["PATH"],
                        r"C:\ProgramData\PAI\sandbox_runtime;C:\Windows\System32",
                    )
                    self.assertEqual(env_upper["LOCALAPPDATA"], td)
                    self.assertEqual(env_upper["TEMP"], td)
                    self.assertEqual(env_upper["TMP"], td)
                    self.assertEqual(env_upper["PYTHONDONTWRITEBYTECODE"], "1")
                    self.assertEqual(env_upper["PYTHONUNBUFFERED"], "1")

                    if extra_env is None:
                        self.assertEqual(env_upper["PYTHONIOENCODING"], "utf-8")
                    else:
                        for k, v in expected_extra.items():
                            self.assertEqual(env_map.get(k), v)
                        # Case-insensitive override must not duplicate PYTHONIOENCODING
                        pyio_keys = [
                            k for k in env_map if k.upper() == "PYTHONIOENCODING"
                        ]
                        self.assertEqual(pyio_keys, ["pythonioencoding"])

    def test_concurrent_execute_isolates_secrets_without_environ_race(self):
        """Concurrent Win32Sandbox.execute calls must isolate per-run keys and leave os.environ untouched."""
        import threading
        from unittest import mock

        from research.sandbox_win32 import CREATE_UNICODE_ENVIRONMENT

        race_key = "PAI_TEST_CONCURRENT_HMAC_KEY"
        os.environ.pop(race_key, None)

        barrier = threading.Barrier(2, timeout=5.0)
        errors = []
        results = {}

        def _on_create(record):
            # Synchronize both threads inside CreateProcessW to reproduce the old os.environ race window
            barrier.wait()

        with (
            tempfile.TemporaryDirectory(prefix="pai_win32_race_a_") as td_a,
            tempfile.TemporaryDirectory(prefix="pai_win32_race_b_") as td_b,
        ):
            script_a = os.path.join(td_a, "worker.py")
            script_b = os.path.join(td_b, "worker.py")
            for p in (script_a, script_b):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("print('ok')\n")

            sb_a, cap_a = self._make_capturing_sandbox(
                td_a, on_create_process=_on_create
            )
            sb_b, cap_b = self._make_capturing_sandbox(
                td_b, on_create_process=_on_create
            )

            def _run(label, sb, script, secret_val):
                try:
                    results[label] = sb.execute(
                        script, extra_env={race_key: secret_val}
                    )
                except Exception as exc:  # pragma: no cover - surfaced in assertion
                    errors.append((label, exc))

            with mock.patch(
                "research.sandbox_win32.ensure_sandbox_runtime",
                return_value="python.exe",
            ):
                t_a = threading.Thread(
                    target=_run, args=("A", sb_a, script_a, "RUN_SECRET_ALPHA")
                )
                t_b = threading.Thread(
                    target=_run, args=("B", sb_b, script_b, "RUN_SECRET_BETA")
                )
                t_a.start()
                t_b.start()
                t_a.join(timeout=10.0)
                t_b.join(timeout=10.0)

            self.assertEqual(errors, [])
            self.assertEqual(results["A"].status, "ok")
            self.assertEqual(results["B"].status, "ok")

            self.assertTrue(cap_a[0]["flags"] & CREATE_UNICODE_ENVIRONMENT)
            self.assertTrue(cap_b[0]["flags"] & CREATE_UNICODE_ENVIRONMENT)

            entries_a = self._decode_env_block(cap_a[0]["env_buf"])
            entries_b = self._decode_env_block(cap_b[0]["env_buf"])

            self.assertIn(f"{race_key}=RUN_SECRET_ALPHA", entries_a)
            self.assertNotIn(f"{race_key}=RUN_SECRET_BETA", entries_a)
            self.assertIn(f"{race_key}=RUN_SECRET_BETA", entries_b)
            self.assertNotIn(f"{race_key}=RUN_SECRET_ALPHA", entries_b)

            # Host os.environ was untouched during and after both concurrent runs
            self.assertNotIn(race_key, cap_a[0]["os_environ_snapshot"])
            self.assertNotIn(race_key, cap_b[0]["os_environ_snapshot"])
            self.assertNotIn(race_key, os.environ)


class TestWin32BoundaryProbeFailClosed(unittest.TestCase):
    """Cross-platform fail-closed regression tests for probe_win32_boundary()."""

    def _run_probe_with_mocks(
        self,
        *,
        report_content,
        status: str = "ok",
        exit_code: int = 0,
        stderr: str = "",
    ):
        import shutil
        from types import SimpleNamespace
        from unittest import mock

        from research.sandbox_win32 import SandboxResult, probe_win32_boundary

        class _FakeWin32Sandbox:
            def __init__(
                self, memory_mb=512.0, timeout_sec=5.0, max_output_bytes=65536
            ):
                self.memory_mb = memory_mb
                self.timeout_sec = timeout_sec
                self.max_output_bytes = max_output_bytes
                self.scratch_dir = None

            def setup(self):
                self.scratch_dir = tempfile.mkdtemp(prefix="pai_win32_probe_mock_")

            def execute(self, script_path, args=None, extra_env=None):
                if report_content is not None:
                    report_path = os.path.join(self.scratch_dir, "probe_report.txt")
                    with open(report_path, "w", encoding="utf-8") as f:
                        f.write(report_content)
                return SandboxResult(
                    status=status,
                    exit_code=exit_code,
                    stdout="",
                    stderr=stderr,
                    wall_time_sec=0.05,
                )

            def cleanup(self):
                if self.scratch_dir and os.path.exists(self.scratch_dir):
                    shutil.rmtree(self.scratch_dir, ignore_errors=True)
                    self.scratch_dir = None

        def _fake_pos_control_run(cmd, **kwargs):
            pos_dir = kwargs["cwd"]
            pos_report = os.path.join(pos_dir, "probe_report.txt")
            with open(pos_report, "w", encoding="utf-8") as f:
                f.write(
                    "network:LEAK\n"
                    "read_outside:LEAK\n"
                    "write_outside:LEAK\n"
                    "subprocess:LEAK\n"
                )
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        with tempfile.TemporaryDirectory(prefix="pai_win32_probe_dir_") as tmp_pai_dir:
            with (
                mock.patch.dict(os.environ, {"PAI_DIR": tmp_pai_dir}),
                mock.patch("research.sandbox_win32.Win32Sandbox", _FakeWin32Sandbox),
                mock.patch(
                    "research.sandbox_win32.subprocess.run", _fake_pos_control_run
                ),
            ):
                return probe_win32_boundary()

    def test_probe_win32_boundary_fail_closed_validation(self):
        """probe_win32_boundary passes on clean 5-canary report and fails closed on empty, missing, duplicate, extra, non-zero, or non-'ok' runs."""
        healthy_report = (
            "network:CONTAINED\n"
            "read_outside:CONTAINED\n"
            "write_outside:CONTAINED\n"
            "delete_outside:CONTAINED\n"
            "subprocess:CONTAINED\n"
        )
        with self.subTest(case="healthy_all_five_canaries"):
            ok, msg = self._run_probe_with_mocks(
                report_content=healthy_report, status="ok", exit_code=0
            )
            self.assertTrue(ok, f"Expected healthy Win32 probe to pass, got: {msg}")

        report_cases = [
            ("empty_report", "", "missing required canary keys"),
            ("missing_report_file", None, "Sandbox failed to execute probe script"),
            (
                "missing_delete_outside_only_four_step_a_keys",
                (
                    "network:CONTAINED\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                    "subprocess:CONTAINED\n"
                ),
                "delete_outside",
            ),
            (
                "truncated_1_of_5",
                "network:CONTAINED\n",
                "missing required canary keys",
            ),
            (
                "extra_non_contained_key",
                (
                    "network:CONTAINED\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                    "delete_outside:CONTAINED\n"
                    "subprocess:CONTAINED\n"
                    "extra_probe:LEAK\n"
                ),
                "extra_probe",
            ),
            (
                "duplicate_canary_key",
                (
                    "network:LEAK\n"
                    "network:CONTAINED\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                    "delete_outside:CONTAINED\n"
                    "subprocess:CONTAINED\n"
                ),
                "duplicate canary key",
            ),
        ]
        for label, report_content, expected_substr in report_cases:
            with self.subTest(case=label):
                ok, msg = self._run_probe_with_mocks(
                    report_content=report_content, status="ok", exit_code=0
                )
                self.assertFalse(ok, f"{label} must fail closed, got: {msg}")
                self.assertIn(expected_substr, msg)

        status_cases = [
            ("timeout_empty_report", "", "timeout", 99, "job timed out"),
            ("error_truncated_report", "network:CONTAINED\n", "error", 1, "probe fail"),
            ("nonzero_exit_with_full_report", healthy_report, "ok", 1, "nonzero"),
            (
                "timeout_status_with_zero_exit",
                healthy_report,
                "timeout",
                0,
                "quota timeout",
            ),
            (
                "crash_status_with_zero_exit",
                healthy_report,
                "crash",
                0,
                "access violation",
            ),
        ]
        for label, report_content, status, exit_code, stderr in status_cases:
            with self.subTest(case=label):
                ok, msg = self._run_probe_with_mocks(
                    report_content=report_content,
                    status=status,
                    exit_code=exit_code,
                    stderr=stderr,
                )
                self.assertFalse(ok, f"{label} must fail closed, got: {msg}")
                self.assertIn(status, msg)
                self.assertIn(str(exit_code), msg)
                self.assertIn(stderr, msg)


if __name__ == "__main__":
    unittest.main()
