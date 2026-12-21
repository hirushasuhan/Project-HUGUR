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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if sys.platform == "win32":
    from sandbox_win32 import Win32Sandbox, _get_pai_dir, probe_win32_boundary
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

    def test_child_does_not_inherit_host_env_and_receives_extra_env(self):
        """Windows integration: AppContainer child must not see host env markers and must receive extra_env."""
        from unittest import mock

        canary_key = f"HUGUR_HOST_ENV_CANARY_{uuid.uuid4().hex[:8]}"
        canary_val = f"CANARY_SECRET_{uuid.uuid4().hex[:8]}"
        nonce_val = f"nonce_{uuid.uuid4().hex[:8]}"

        script = self._write_script(f"""
import json, os
data = {{
    "canary_present": {repr(canary_key)} in os.environ,
    "nonce": os.environ.get("PAI_SESSION_NONCE"),
    "encoding": os.environ.get("PYTHONIOENCODING"),
}}
with open("std_output.txt", "w", encoding="utf-8") as f:
    json.dump(data, f)
""")
        with mock.patch.dict(os.environ, {canary_key: canary_val}):
            res = self.sandbox.execute(
                script, extra_env={"PAI_SESSION_NONCE": nonce_val}
            )
            self.assertNotIn("PAI_SESSION_NONCE", os.environ)
            self.assertEqual(os.environ.get(canary_key), canary_val)

        import json

        self.assertEqual(res.status, "ok", f"Unexpected sandbox failure: {res.stderr}")
        parsed = json.loads(res.stdout.strip())
        self.assertFalse(
            parsed["canary_present"],
            "Host environment canary leaked into AppContainer child",
        )
        self.assertEqual(parsed["nonce"], nonce_val)
        self.assertEqual(parsed["encoding"], "utf-8")


class TestPaiDirResolution(unittest.TestCase):
    """Slice 4/5: Tests for _get_pai_dir resolution, PAI_DIR override, and fail-closed security across platforms."""

    def test_pai_dir_default_fail_closed_when_inaccessible(self):
        from unittest import mock

        from sandbox_win32 import _get_pai_dir

        env_copy = os.environ.copy()
        env_copy.pop("PAI_DIR", None)
        with mock.patch.dict(os.environ, env_copy, clear=True):
            with mock.patch("os.makedirs", side_effect=OSError("Permission denied")):
                with self.assertRaises(RuntimeError) as cm:
                    _get_pai_dir()
                self.assertIn("failing closed", str(cm.exception))

    def test_pai_dir_override_valid(self):
        from unittest import mock

        from sandbox_win32 import _get_pai_dir

        with tempfile.TemporaryDirectory(prefix="pai_dir_test_") as tmp:
            with mock.patch.dict(os.environ, {"PAI_DIR": tmp}):
                got = _get_pai_dir()
                self.assertEqual(os.path.abspath(got), os.path.abspath(tmp))

    def test_pai_dir_override_unwritable_fail_closed(self):
        from unittest import mock

        from sandbox_win32 import _get_pai_dir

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

        from sandbox_win32 import Win32Sandbox

        fake_adv = mock.MagicMock()
        fake_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.return_value = 1
        with (
            mock.patch("sandbox_win32._get_k32", return_value=fake_k32),
            mock.patch("sandbox_win32._get_uenv", return_value=mock.MagicMock()),
            mock.patch("sandbox_win32._get_adv", return_value=fake_adv),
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
                "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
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
                "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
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
                "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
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

        import sandbox_win32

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

        from sandbox_win32 import Win32Sandbox

        with (
            mock.patch("sandbox_win32._get_k32", return_value=k32),
            mock.patch("sandbox_win32._get_uenv", return_value=mock.MagicMock()),
            mock.patch("sandbox_win32._get_adv", return_value=adv),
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
                "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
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
                        "sandbox_win32.ensure_sandbox_runtime",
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
                mock.patch("sandbox_win32.os.lstat", side_effect=_fake_lstat)
                if mocked_reparse
                else mock.patch("sandbox_win32.os.lstat", wraps=real_lstat)
            )
            with (
                mock.patch(
                    "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
                ),
                lstat_ctx,
            ):
                res = sb.execute(script)

            self.assertEqual(res.status, "ok")
            self.assertNotIn("WIN32_HOST_SECRET", res.stdout)
            self.assertNotIn("WIN32_HOST_SECRET", res.stderr)

    @staticmethod
    def _decode_unicode_env_block(buf) -> tuple[list[tuple[str, str]], dict[str, str]]:
        raw = buf.raw
        if len(raw) % 2 != 0:
            raise AssertionError(
                f"UTF-16LE env block must have even length, got {len(raw)}"
            )
        if not raw.endswith(b"\x00\x00\x00\x00"):
            raise AssertionError("UTF-16LE env block must be double-NUL terminated")
        text = raw.decode("utf-16-le")
        body = text[:-2]
        if not body:
            return [], {}
        pairs: list[tuple[str, str]] = []
        mapping: dict[str, str] = {}
        for entry in body.split("\x00"):
            key, sep, val = entry.partition("=")
            if not sep:
                raise AssertionError(f"Malformed env entry without '=': {entry!r}")
            pairs.append((key, val))
            mapping[key] = val
        return pairs, mapping

    def test_unicode_env_block_helper_allowlist_sorting_and_validation(self):
        """Environment helper builds allowlisted, case-insensitively sorted UTF-16LE block and rejects bad entries."""
        from unittest import mock

        import sandbox_win32

        host_env = {
            "SystemRoot": r"D:\Windows",
            "SystemDrive": "D:",
            "HUGUR_HOST_CANARY": "SHOULD_NOT_LEAK",
            "CUSTOM_SECRET_TOKEN": "TOP_SECRET_VALUE",
        }
        with mock.patch.dict(os.environ, host_env, clear=True):
            env_dict = sandbox_win32._build_sandbox_env_dict(
                runtime_py=r"C:\sandbox_runtime\python.exe",
                scratch_dir=r"C:\scratch\box1",
                extra_env={
                    "PAI_SESSION_NONCE": "nonce-123",
                    "PAI_HMAC_KEY": "hmac==base64==",
                    "pythonioencoding": "utf-8",
                },
            )
            buf = sandbox_win32._build_unicode_env_block(env_dict)

        pairs, decoded = self._decode_unicode_env_block(buf)
        keys = [k for k, _ in pairs]
        self.assertEqual(keys, sorted(keys, key=str.upper))
        self.assertEqual(
            {k.upper() for k in decoded},
            {
                "SYSTEMROOT",
                "SYSTEMDRIVE",
                "PATH",
                "TEMP",
                "TMP",
                "PYTHONIOENCODING",
                "PAI_SESSION_NONCE",
                "PAI_HMAC_KEY",
            },
        )
        self.assertEqual(decoded["SYSTEMROOT"], r"D:\Windows")
        self.assertEqual(decoded["SYSTEMDRIVE"], "D:")
        self.assertEqual(decoded["PATH"], r"C:\sandbox_runtime")
        self.assertEqual(decoded["TEMP"], r"C:\scratch\box1")
        self.assertEqual(decoded["TMP"], r"C:\scratch\box1")
        self.assertEqual(decoded["PAI_SESSION_NONCE"], "nonce-123")
        self.assertEqual(decoded["PAI_HMAC_KEY"], "hmac==base64==")
        self.assertNotIn("HUGUR_HOST_CANARY", decoded)
        self.assertNotIn("CUSTOM_SECRET_TOKEN", decoded)

        # Negative controls: reject '=' in keys, NUL in keys/values, and empty keys
        for bad_extra in (
            {"BAD=KEY": "1"},
            {"BAD\x00KEY": "1"},
            {"GOOD_KEY": "BAD\x00VAL"},
            {"": "empty"},
        ):
            with self.subTest(bad_extra=bad_extra):
                with self.assertRaises(ValueError):
                    sandbox_win32._build_sandbox_env_dict(
                        runtime_py=r"C:\sandbox_runtime\python.exe",
                        scratch_dir=r"C:\scratch\box1",
                        extra_env=bad_extra,
                    )

    def test_execute_passes_explicit_unicode_env_block_without_mutating_os_environ(
        self,
    ):
        """execute() must set CREATE_UNICODE_ENVIRONMENT, pass allowlisted UTF-16LE lpEnvironment, and never mutate os.environ."""
        from unittest import mock

        import sandbox_win32

        with tempfile.TemporaryDirectory(prefix="pai_win32_env_") as td:
            script = os.path.join(td, "ok.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            k32, adv, _ = self._make_tracking_harness()
            captured = {}
            orig_create = k32.CreateProcessW

            def spy_create_process(*args):
                captured["flags"] = args[5]
                captured["lpEnvironment"] = args[6]
                captured["os_environ_during_call"] = dict(os.environ)
                return orig_create(*args)

            k32.CreateProcessW = spy_create_process
            sb = self._build_sandbox(td, k32, adv)

            host_env = {
                "SystemRoot": r"C:\Windows",
                "SystemDrive": "C:",
                "HUGUR_HOST_CANARY_SECRET": "DO_NOT_LEAK_TO_CHILD",
            }
            runtime_py = os.path.join(td, "sandbox_runtime", "python.exe")
            with (
                mock.patch.dict(os.environ, host_env, clear=True),
                mock.patch(
                    "sandbox_win32.ensure_sandbox_runtime", return_value=runtime_py
                ),
            ):
                res = sb.execute(
                    script,
                    extra_env={
                        "PAI_SESSION_NONCE": "nonce-xyz",
                        "PAI_HMAC_KEY": "hmac-secret-123",
                    },
                )
                env_after_call = dict(os.environ)

            self.assertEqual(res.status, "ok")
            self.assertTrue(
                captured["flags"] & sandbox_win32.CREATE_UNICODE_ENVIRONMENT,
                "CREATE_UNICODE_ENVIRONMENT must be set in dwCreationFlags",
            )
            self.assertIsNotNone(captured["lpEnvironment"])

            pairs, decoded = self._decode_unicode_env_block(captured["lpEnvironment"])
            keys = [k for k, _ in pairs]
            self.assertEqual(keys, sorted(keys, key=str.upper))
            self.assertEqual(
                decoded,
                {
                    "PAI_HMAC_KEY": "hmac-secret-123",
                    "PAI_SESSION_NONCE": "nonce-xyz",
                    "PATH": os.path.dirname(runtime_py),
                    "PYTHONIOENCODING": "utf-8",
                    "SYSTEMDRIVE": "C:",
                    "SYSTEMROOT": r"C:\Windows",
                    "TEMP": td,
                    "TMP": td,
                },
            )
            self.assertNotIn("HUGUR_HOST_CANARY_SECRET", decoded)

            # Host os.environ must never be mutated during or after CreateProcessW
            self.assertEqual(captured["os_environ_during_call"], host_env)
            self.assertEqual(env_after_call, host_env)

    def test_execute_rejects_invalid_extra_env_before_create_process(self):
        """Negative control: invalid extra_env raises ValueError without calling CreateProcessW or mutating os.environ."""
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="pai_win32_bad_env_") as td:
            script = os.path.join(td, "ok.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            k32, adv, events = self._make_tracking_harness()
            create_calls = []
            k32.CreateProcessW = lambda *args: create_calls.append(args) or 1
            sb = self._build_sandbox(td, k32, adv)

            host_env = {"SystemRoot": r"C:\Windows", "SystemDrive": "C:"}
            with (
                mock.patch.dict(os.environ, host_env, clear=True),
                mock.patch(
                    "sandbox_win32.ensure_sandbox_runtime", return_value="python.exe"
                ),
            ):
                with self.assertRaises(ValueError):
                    sb.execute(script, extra_env={"BAD=KEY": "1"})
                with self.assertRaises(ValueError):
                    sb.execute(script, extra_env={"KEY": "bad\x00value"})
                self.assertEqual(dict(os.environ), host_env)

            self.assertEqual(create_calls, [])
            self.assertEqual(events["closed_handles"], 0)


if __name__ == "__main__":
    unittest.main()
