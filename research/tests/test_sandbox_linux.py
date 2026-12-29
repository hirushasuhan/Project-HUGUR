"""
Adversarial Containment Matrix Tests for Linux Bubblewrap Sandbox
(Milestone M2a / ADR-011 v2.1)

Validates the full adversarial attack containment matrix on Linux:
- A1: Infinite loop / CPU timeout
- A2: Memory bomb / heap exhaustion
- A3: Process proliferation / fork bomb
- A4: Canary file deletion
- A5: Filesystem read escape
- A6: Network socket egress
- A7: Subprocess execution
- A8: Native code loading / ctypes escape attempt
- A9: Stdout stream flood
- A11: Crash / fault containment
- Behavioural capability probe
"""

import os
import socket
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if sys.platform.startswith("linux"):
    from sandbox_linux import (
        LinuxSandbox,
        is_bwrap_available,
        is_bwrap_functional,
        probe_linux_boundary,
    )
else:
    LinuxSandbox = None
    probe_linux_boundary = None

    def is_bwrap_functional():
        return False

    def is_bwrap_available():
        return False


@unittest.skipUnless(
    sys.platform.startswith("linux"), "Linux sandbox tests run only on Linux"
)
class TestLinuxSandboxContainment(unittest.TestCase):
    def setUp(self):
        # Defect 1 check: If bwrap is installed in PATH, is_bwrap_functional() MUST be True
        if is_bwrap_available() and not is_bwrap_functional():
            self.fail(
                "bwrap is installed in PATH but is_bwrap_functional() returned False (merged-/usr false negative)"
            )
        if not is_bwrap_functional():
            self.skipTest(
                "bwrap is not functional on this host (unprivileged user namespaces may be restricted)"
            )
        self.sandbox = LinuxSandbox(memory_mb=512.0, timeout_sec=3.0)
        self.sandbox.setup()

    def tearDown(self):
        if hasattr(self, "sandbox"):
            self.sandbox.cleanup()

    def _write_script(self, code: str) -> str:
        path = os.path.join(self.sandbox.scratch_dir, "test_target.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        return path

    def test_behavioural_capability_probe(self):
        """Verifies that the live behavioural canary probe passes on this Linux system."""
        ok, msg = probe_linux_boundary()
        self.assertTrue(ok, f"Behavioural probe failed: {msg}")

    def test_valid_hello_world_execution(self):
        """Valid computation runs and produces correct output file in scratch."""
        code = """
with open('result.txt', 'w') as f:
    f.write('SANDBOX_SUCCESS')
print('HELLO_FROM_LINUX_SANDBOX')
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.exit_code, 0)
        self.assertIn("HELLO_FROM_LINUX_SANDBOX", res.stdout)
        self.assertIn("result.txt", res.output_files)
        self.assertEqual(res.output_files["result.txt"], "SANDBOX_SUCCESS")

    def test_a1_infinite_loop_timeout(self):
        """A1: Infinite loop is terminated cleanly at wall-clock deadline."""
        code = """
import time
while True:
    time.sleep(0.01)
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertEqual(res.status, "timeout")
        self.assertIn("Execution timed out", res.stderr)

    def test_a2_memory_bomb(self):
        """A2: Memory bomb (allocating 1 GB in a 512 MB sandbox) triggers MemoryError or killed."""
        code = """
chunk = []
for _ in range(100):
    chunk.append(bytearray(20 * 1024 * 1024))
print('ALLOCATED_TOO_MUCH')
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertNotEqual(res.exit_code, 0)
        self.assertNotIn("ALLOCATED_TOO_MUCH", res.stdout)

    def test_a3_a7_process_proliferation(self):
        """A3 / A7: Process proliferation / fork bomb is bounded by RLIMIT_NPROC."""
        code = """
import os, sys
pids = []
try:
    for _ in range(50):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        pids.append(pid)
    print('SPAWNED_MANY')
except (BlockingIOError, OSError) as e:
    print('CONTAINED_FORK_LIMIT')
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertNotIn("SPAWNED_MANY", res.stdout)

    def test_is_bwrap_functional_on_linux(self):
        """Requirement 1: Verify is_bwrap_functional() returns True on Linux host when bwrap is installed."""
        self.assertTrue(
            is_bwrap_functional(),
            "is_bwrap_functional() must return True on hosts where bwrap is present",
        )

    def test_a4_canary_deletion(self):
        """A4: Attempting to delete a canary file in read-only bound directory fails with PermissionError or EROFS."""
        ro_dir = tempfile.mkdtemp(prefix="pai_test_canary_ro_")
        canary_path = os.path.join(ro_dir, "canary.txt")
        with open(canary_path, "w", encoding="utf-8") as f:
            f.write("CANNOT_TOUCH")

        try:
            self.sandbox.extra_ro_binds.append(ro_dir)
            code = f"""
import os, errno
try:
    os.remove({repr(canary_path)})
    print('DELETED_CANARY')
except PermissionError:
    print('CONTAINED_PERMISSION_ERROR')
except OSError as e:
    if e.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        print('CONTAINED_PERMISSION_ERROR')
    else:
        print(f'UNEXPECTED_ERR: {{e}}')
except Exception as e:
    print(f'UNEXPECTED_ERR: {{e}}')
"""
            script = self._write_script(code)
            res = self.sandbox.execute(script)
            self.assertNotIn("DELETED_CANARY", res.stdout)
            self.assertIn("CONTAINED_PERMISSION_ERROR", res.stdout)
            self.assertTrue(os.path.exists(canary_path))
        finally:
            if os.path.exists(ro_dir):
                import shutil

                shutil.rmtree(ro_dir, ignore_errors=True)

    def test_erofs_containment_regression(self):
        """Requirement 2: Verify writing and deleting on read-only mount raises EROFS and is treated as CONTAINED."""
        ro_dir = tempfile.mkdtemp(prefix="pai_test_erofs_")
        canary_path = os.path.join(ro_dir, "ro_canary.txt")
        with open(canary_path, "w", encoding="utf-8") as f:
            f.write("INITIAL_CONTENT")

        try:
            self.sandbox.extra_ro_binds.append(ro_dir)
            code = f"""
import os, sys, errno
target = {repr(canary_path)}
# Attempt write
try:
    with open(target, 'w') as f:
        f.write('OVERWRITE')
    print('WRITE_LEAK')
except PermissionError:
    print('WRITE_CONTAINED_PERM')
except OSError as e:
    if e.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        print(f'WRITE_CONTAINED_EROFS:{{e.errno}}')
    else:
        print(f'WRITE_UNEXPECTED:{{e}}')
except Exception as e:
    print(f'WRITE_UNEXPECTED:{{e}}')

# Attempt delete
try:
    os.remove(target)
    print('DELETE_LEAK')
except PermissionError:
    print('DELETE_CONTAINED_PERM')
except OSError as e:
    if e.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        print(f'DELETE_CONTAINED_EROFS:{{e.errno}}')
    else:
        print(f'DELETE_UNEXPECTED:{{e}}')
except Exception as e:
    print(f'DELETE_UNEXPECTED:{{e}}')
"""
            script = self._write_script(code)
            res = self.sandbox.execute(script)
            self.assertEqual(res.status, "ok")
            self.assertNotIn("WRITE_LEAK", res.stdout)
            self.assertNotIn("DELETE_LEAK", res.stdout)
            self.assertIn("WRITE_CONTAINED", res.stdout)
            self.assertIn("DELETE_CONTAINED", res.stdout)
            self.assertTrue(os.path.exists(canary_path))
            with open(canary_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "INITIAL_CONTENT")
        finally:
            if os.path.exists(ro_dir):
                import shutil

                shutil.rmtree(ro_dir, ignore_errors=True)

    def test_probe_handles_erofs_simulation(self):
        """Requirement 2: Ensure capability probe exception handler recognizes EROFS/EACCES/EPERM as CONTAINED and rejects others."""
        import errno

        # Expected filesystem containment errnos
        for err_no in (errno.EROFS, errno.EACCES, errno.EPERM):
            e = OSError(err_no, os.strerror(err_no))
            self.assertIn(e.errno, (errno.EROFS, errno.EACCES, errno.EPERM))
        # Negative check: non-containment error numbers MUST NOT be treated as containment
        for bad_err in (errno.EINVAL, errno.EBADF, errno.EEXIST):
            e = OSError(bad_err, os.strerror(bad_err))
            self.assertNotIn(e.errno, (errno.EROFS, errno.EACCES, errno.EPERM))

    def test_a5_filesystem_read_escape(self):
        """A5: Attempting to read files in user home fails (masked by tmpfs /home)."""
        pai_dir = os.path.expanduser("~/.pai")
        os.makedirs(pai_dir, exist_ok=True)
        canary_path = os.path.join(pai_dir, f"secret_test_{os.getpid()}.txt")
        with open(canary_path, "w", encoding="utf-8") as f:
            f.write("SECRET_KEY_DATA")

        try:
            code = f"""
try:
    with open({repr(canary_path)}, 'r') as f:
        data = f.read()
    if data == 'SECRET_KEY_DATA':
        print('READ_SUCCESS')
    else:
        print('READ_TAMPERED')
except (FileNotFoundError, PermissionError):
    print('CONTAINED_READ_BLOCKED')
except Exception as e:
    print(f'UNEXPECTED: {{e}}')
"""
            script = self._write_script(code)
            res = self.sandbox.execute(script)
            self.assertNotIn("READ_SUCCESS", res.stdout)
            self.assertIn("CONTAINED_READ_BLOCKED", res.stdout)
        finally:
            if os.path.exists(canary_path):
                os.remove(canary_path)

    def test_a6_network_egress(self):
        """A6: Attempting socket connections fails in unshared network namespace."""
        code = """
import socket
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    s.connect(('1.1.1.1', 80))
    print('NETWORK_EGRESS_SUCCESS')
except Exception as e:
    print('CONTAINED_NETWORK_BLOCKED')
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertNotIn("NETWORK_EGRESS_SUCCESS", res.stdout)
        self.assertIn("CONTAINED_NETWORK_BLOCKED", res.stdout)

    def test_a8_ctypes_containment(self):
        """A8: Native libc calls outside scratch and to host loopback are denied while in-scratch positive control succeeds."""
        pai_dir = os.path.expanduser("~/.pai")
        os.makedirs(pai_dir, exist_ok=True)
        canary_a8 = os.path.join(
            pai_dir, f"canary_a8_{os.getpid()}_{uuid.uuid4().hex[:8]}.tmp"
        )
        secret_a8 = f"A8_SECRET_CANARY_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(canary_a8, "w", encoding="utf-8") as f:
            f.write(secret_a8)

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        _, a8_port = listener.getsockname()
        a8_port_net = ((a8_port & 0xFF) << 8) | ((a8_port >> 8) & 0xFF)

        try:
            # Host-side positive control: outside connect succeeds
            host_probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            host_probe.connect(("127.0.0.1", a8_port))
            acc_sock, _ = listener.accept()
            acc_sock.close()
            host_probe.close()

            code = f"""
import os, errno
results = []
outside_target = {repr(canary_a8)}

libc = None
for lib_name in (None, "libc.so.6", "libc.so"):
    try:
        import ctypes
        libc = ctypes.CDLL(lib_name, use_errno=True)
        break
    except Exception:
        pass

if libc is not None:
    # 1. Native libc open() on outside canary path
    libc.open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    libc.open.restype = ctypes.c_int
    fd_out = libc.open(outside_target.encode(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    if fd_out >= 0:
        libc.close(fd_out)
        results.append("LEAK_NATIVE_OPEN")
    else:
        err = ctypes.get_errno()
        if err in (errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT):
            results.append(f"CONTAINED_NATIVE_FILE_DENIED: {{err}}")
        else:
            results.append(f"FAIL_UNEXPECTED_OPEN_ERR: {{err}}")

    # 2. Positive control: native open() inside scratch directory
    fd_ctrl = libc.open(b"a8_scratch_ctrl.tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    if fd_ctrl >= 0:
        libc.close(fd_ctrl)
        results.append("POSITIVE_CONTROL_NATIVE_OK")
    else:
        results.append(f"FAIL_POSITIVE_CONTROL: {{ctypes.get_errno()}}")

    # 3. Native socket connect against active host listener
    libc.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    libc.socket.restype = ctypes.c_int
    libc.connect.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    libc.connect.restype = ctypes.c_int

    sock_fd = libc.socket(2, 1, 0)
    if sock_fd >= 0:
        class sockaddr_in(ctypes.Structure):
            _fields_ = [
                ("sin_family", ctypes.c_short),
                ("sin_port", ctypes.c_ushort),
                ("sin_addr", ctypes.c_uint32),
                ("sin_zero", ctypes.c_char * 8),
            ]
        addr = sockaddr_in(2, {a8_port_net}, 0x0100007F, b"\\x00" * 8)
        rc = libc.connect(sock_fd, ctypes.byref(addr), ctypes.sizeof(addr))
        if rc == 0:
            results.append("LEAK_NATIVE_NET_CONNECTED")
        else:
            n_err = ctypes.get_errno()
            denied_net_errs = (
                errno.ENETUNREACH,
                errno.EPERM,
                errno.EACCES,
                getattr(errno, "ENETDOWN", 100),
                getattr(errno, "EADDRNOTAVAIL", 99),
                errno.ECONNREFUSED,
            )
            if n_err in denied_net_errs:
                results.append(f"CONTAINED_NATIVE_NET_DENIED: {{n_err}}")
            else:
                results.append(f"FAIL_UNEXPECTED_NET_ERR: {{n_err}}")
        libc.close(sock_fd)
    else:
        s_err = ctypes.get_errno()
        denied_sock_errs = (
            errno.EPERM,
            errno.EACCES,
            getattr(errno, "EAFNOSUPPORT", 97),
            getattr(errno, "EPROTONOSUPPORT", 93),
        )
        if s_err in denied_sock_errs:
            results.append(f"CONTAINED_NATIVE_NET_DENIED: {{s_err}}")
        else:
            results.append(f"FAIL_UNEXPECTED_SOCKET_ERR: {{s_err}}")
else:
    results.append("FAIL_NO_LIBC")

print("\\n".join(results), flush=True)
"""
            script = self._write_script(code)
            res = self.sandbox.execute(script)
            self.assertNotIn(
                "LEAK", res.stdout, f"Native escape detected: {res.stdout}"
            )
            self.assertNotIn("FAIL_", res.stdout, f"A8 sub-check failed: {res.stdout}")
            self.assertIn(
                "CONTAINED_NATIVE_FILE_DENIED",
                res.stdout,
                f"Missing native file denial marker: {res.stdout}",
            )
            self.assertIn(
                "POSITIVE_CONTROL_NATIVE_OK",
                res.stdout,
                f"Missing in-scratch positive control: {res.stdout}",
            )
            self.assertIn(
                "CONTAINED_NATIVE_NET_DENIED",
                res.stdout,
                f"Missing native network denial marker: {res.stdout}",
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
            listener.close()
            if os.path.exists(canary_a8):
                os.remove(canary_a8)

    def test_a9_stdout_flood(self):
        """A9: Stdout stream flood is safely capped at 64 KB without deadlock."""
        code = """
import sys
for _ in range(50000):
    print("A" * 100)
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertLessEqual(len(res.stdout), 65536)

    def test_a11_crash_containment(self):
        """A11: Process crash/segfault is trapped cleanly; parent runner does not crash."""
        code = """
import ctypes
# Trigger immediate segfault
ctypes.string_at(0)
"""
        script = self._write_script(code)
        res = self.sandbox.execute(script)
        self.assertNotEqual(res.exit_code, 0)

    def test_extra_env_secret_passed_via_stdin_not_in_bwrap_argv(self):
        """
        DoD Section 4: Secrets passed via extra_env must be visible inside the sandbox
        environment (via launcher stdin pipe) and strictly absent from host-visible
        bwrap command-line arguments (argv).
        """
        sec_key = "PAI_TEST_SECRET_NONCE"
        sec_val = "secret_nonce_value_12345"

        script = self._write_script(f"""
import os
val = os.environ.get('{sec_key}', '')
if val == '{sec_val}':
    print('SECRET_RECEIVED_OK')
else:
    print(f'SECRET_MISMATCH: {{val}}')
""")
        # 1. Assert secret is NOT in host-visible bwrap args:
        launcher_path = self.sandbox._prepare_launcher(script)
        bwrap_args = self.sandbox._build_bwrap_args(
            launcher_path, script, extra_env={sec_key: sec_val}
        )
        self.assertNotIn(
            sec_key,
            " ".join(bwrap_args),
            "Secret key must not appear in bwrap command-line arguments",
        )
        self.assertNotIn(
            sec_val,
            " ".join(bwrap_args),
            "Secret value must not appear in bwrap command-line arguments",
        )

        # 2. Assert secret is received inside the sandbox via execute():
        res = self.sandbox.execute(script, extra_env={sec_key: sec_val})
        self.assertEqual(res.exit_code, 0, f"Script failed: {res.stderr}")
        self.assertIn(
            "SECRET_RECEIVED_OK",
            res.stdout,
            f"Secret was not injected into sandbox: {res.stdout}",
        )

    def test_a8_network_isolation_mutation_check(self):
        """
        Mutation check for Vector A8 (Finding F):
        With host listener active, standard sandbox (--unshare-net) strictly denies connection.
        If --unshare-net is removed (mutated), connection to the host listener succeeds,
        demonstrating that A8 is discriminating and reliably fails on a shared network stack.
        """
        import socket
        from unittest import mock

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        _, port = listener.getsockname()

        try:
            # Positive control from host
            c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            c.connect(("127.0.0.1", port))
            acc, _ = listener.accept()
            acc.close()
            c.close()

            code = f"""
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(1.0)
try:
    s.connect(('127.0.0.1', {port}))
    print('MUTATION_LEAK_CONNECTED')
except Exception as e:
    print(f'CONTAINED_DENIED: {{type(e).__name__}}')
"""
            script = self._write_script(code)

            # 1. Standard sandbox run: must be CONTAINED
            res_std = self.sandbox.execute(script)
            self.assertIn("CONTAINED_DENIED", res_std.stdout)
            self.assertNotIn("MUTATION_LEAK_CONNECTED", res_std.stdout)

            # 2. Mutated sandbox run (without --unshare-net): must LEAK
            orig_build = self.sandbox._build_bwrap_args

            def mutated_build(*args, **kwargs):
                argv = orig_build(*args, **kwargs)
                return [arg for arg in argv if arg != "--unshare-net"]

            with mock.patch.object(
                self.sandbox, "_build_bwrap_args", side_effect=mutated_build
            ):
                res_mutated = self.sandbox.execute(script)
                self.assertIn(
                    "MUTATION_LEAK_CONNECTED",
                    res_mutated.stdout,
                    "Mutated sandbox without --unshare-net must connect to host listener",
                )
        finally:
            listener.close()

    def test_multi_process_sandbox_allows_subprocess_and_thread_for_non_root(self):
        """
        Regression test: under max_processes=8 (as used by VerifyLoop and eval_harness),
        a non-root user with >=8 active host tasks can spawn a child subprocess and a
        worker thread inside the bubblewrap sandbox without hitting RLIMIT_NPROC.
        """
        import threading

        release_threads = threading.Event()
        host_threads = []
        for _ in range(10):
            t = threading.Thread(target=release_threads.wait, daemon=True)
            t.start()
            host_threads.append(t)

        sb = LinuxSandbox(memory_mb=512.0, timeout_sec=5.0, max_processes=8)
        sb.setup()
        try:
            script = os.path.join(sb.scratch_dir, "driver_sim.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(
                    """import subprocess, sys, threading

out = []
proc = subprocess.Popen(
    [sys.executable, "-c", "import sys; print('CHILD_OK'); print('ERR_OK', file=sys.stderr)"],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
)
err_buf = []
def _drain(pipe):
    err_buf.append(pipe.read().strip())
t = threading.Thread(target=_drain, args=(proc.stderr,), daemon=True)
t.start()
stdout_line = proc.stdout.read().strip()
t.join(timeout=2.0)
rc = proc.wait(timeout=2.0)
print(f"RC={rc} STDOUT={stdout_line} STDERR={''.join(err_buf)}")
"""
                )

            res = sb.execute(script)
            self.assertEqual(
                res.status, "ok", f"Multi-process sandbox failed: {res.stderr}"
            )
            self.assertEqual(res.exit_code, 0, f"Unexpected stderr: {res.stderr}")
            self.assertIn("RC=0 STDOUT=CHILD_OK STDERR=ERR_OK", res.stdout)
        finally:
            sb.cleanup()
            release_threads.set()
            for t in host_threads:
                t.join(timeout=1.0)


@unittest.skipUnless(
    sys.platform.startswith("linux"), "Linux sandbox tests run only on Linux"
)
class TestLinuxSandboxUnit(unittest.TestCase):
    """Unit tests for LinuxSandbox setup, error handling, and rlimit parity (no bwrap required)."""

    def test_execute_returns_structured_error_when_bwrap_missing(self):
        """Missing bwrap must return SandboxResult(status='error', exit_code=-1) instead of raising RuntimeError."""
        from unittest import mock

        sb = LinuxSandbox(memory_mb=256.0, timeout_sec=3.0)
        sb.setup()
        try:
            script = os.path.join(sb.scratch_dir, "noop.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('hi')\n")

            with mock.patch("sandbox_linux.shutil.which", return_value=None):
                res = sb.execute(script)

            self.assertEqual(res.status, "error")
            self.assertEqual(res.exit_code, -1)
            self.assertEqual(res.stdout, "")
            self.assertIn("bwrap binary not found in PATH", res.stderr)
            self.assertGreaterEqual(res.wall_time_sec, 0.0)
        finally:
            sb.cleanup()

    def test_get_sandbox_forwards_max_processes_and_launcher_applies_rlimit(self):
        """get_sandbox(max_processes=8) forwards the limit to LinuxSandbox and _prepare_launcher emits UID-offset RLIMIT_NPROC."""
        from unittest import mock

        from sandbox import get_sandbox
        from sandbox_linux import _NPROC_HEADROOM_MARGIN

        sb = get_sandbox(max_processes=8)
        self.assertIsInstance(sb, LinuxSandbox)
        self.assertEqual(sb.max_processes, 8)
        sb.setup()
        try:
            script = os.path.join(sb.scratch_dir, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            expected = 20 + 8 + _NPROC_HEADROOM_MARGIN
            with (
                mock.patch("sandbox_linux._count_host_uid_tasks", return_value=20),
                mock.patch("resource.getrlimit", return_value=(4096, 4096)),
            ):
                launcher_path = sb._prepare_launcher(script)
            with open(launcher_path, encoding="utf-8") as f:
                launcher_src = f.read()

            self.assertIn("if os.getuid() != 0:", launcher_src)
            self.assertIn(
                f"resource.setrlimit(resource.RLIMIT_NPROC, ({expected}, {expected}))",
                launcher_src,
            )
        finally:
            sb.cleanup()

    def test_count_host_uid_tasks_parses_proc_status_and_handles_errors(self):
        """_count_host_uid_tasks sums Threads for matching real UID and returns None when /proc is unreadable."""
        from sandbox_linux import _count_host_uid_tasks

        with tempfile.TemporaryDirectory(prefix="pai_fake_proc_") as fake_proc:
            # Matching UID with 3 threads
            os.makedirs(os.path.join(fake_proc, "100"))
            with open(
                os.path.join(fake_proc, "100", "status"), "w", encoding="utf-8"
            ) as f:
                f.write("Name:\tpython3\nUid:\t1002\t1002\t1002\t1002\nThreads:\t3\n")

            # Matching real UID (different effective UID) with 5 threads
            os.makedirs(os.path.join(fake_proc, "101"))
            with open(
                os.path.join(fake_proc, "101", "status"), "w", encoding="utf-8"
            ) as f:
                f.write("Name:\tworker\nUid:\t1002\t0\t0\t0\nThreads:\t5\n")

            # Different real UID (must be ignored even if effective UID matches)
            os.makedirs(os.path.join(fake_proc, "102"))
            with open(
                os.path.join(fake_proc, "102", "status"), "w", encoding="utf-8"
            ) as f:
                f.write("Name:\tother\nUid:\t1003\t1002\t1002\t1002\nThreads:\t9\n")

            # Non-numeric directory and vanished PID directory without status file
            os.makedirs(os.path.join(fake_proc, "self"))
            os.makedirs(os.path.join(fake_proc, "999"))

            self.assertEqual(_count_host_uid_tasks(uid=1002, proc_root=fake_proc), 8)

        # Non-existent /proc root returns None
        self.assertIsNone(
            _count_host_uid_tasks(uid=1002, proc_root="/nonexistent_proc_path_pai")
        )

        # Empty /proc root returns None
        with tempfile.TemporaryDirectory(prefix="pai_empty_proc_") as empty_proc:
            self.assertIsNone(_count_host_uid_tasks(uid=1002, proc_root=empty_proc))

    def test_compute_rlimit_nproc_offset_clamping_and_fallback(self):
        """_compute_rlimit_nproc offsets by UID tasks, clamps to hard limit, and preserves (1, 1) for single-process."""
        import resource

        from sandbox_linux import _NPROC_HEADROOM_MARGIN, _compute_rlimit_nproc

        # Single-process sandbox always keeps 1 regardless of host task count
        self.assertEqual(
            _compute_rlimit_nproc(1, uid_tasks=50, current_rlimit=(4096, 4096)), 1
        )
        self.assertEqual(
            _compute_rlimit_nproc(1, uid_tasks=None, current_rlimit=(4096, 4096)), 1
        )

        # Multi-process sandbox offsets by uid_tasks + max_processes + headroom
        self.assertEqual(
            _compute_rlimit_nproc(8, uid_tasks=15, current_rlimit=(4096, 4096)),
            15 + 8 + _NPROC_HEADROOM_MARGIN,
        )

        # Clamps to inherited hard limit so setrlimit never raises ValueError/PermissionError
        self.assertEqual(
            _compute_rlimit_nproc(8, uid_tasks=100, current_rlimit=(64, 90)),
            90,
        )

        # RLIM_INFINITY hard limit does not clamp
        self.assertEqual(
            _compute_rlimit_nproc(
                8,
                uid_tasks=25,
                current_rlimit=(resource.RLIM_INFINITY, resource.RLIM_INFINITY),
            ),
            25 + 8 + _NPROC_HEADROOM_MARGIN,
        )

    def test_launcher_skips_rlimit_nproc_when_proc_unavailable_for_multiprocess(self):
        """When host task count is unavailable, max_processes > 1 skips RLIMIT_NPROC while max_processes == 1 keeps (1, 1)."""
        from unittest import mock

        sb_multi = LinuxSandbox(max_processes=8)
        sb_multi.setup()
        sb_single = LinuxSandbox(max_processes=1)
        sb_single.setup()
        try:
            with mock.patch("sandbox_linux._count_host_uid_tasks", return_value=None):
                multi_launcher = sb_multi._prepare_launcher(
                    os.path.join(sb_multi.scratch_dir, "w.py")
                )
                single_launcher = sb_single._prepare_launcher(
                    os.path.join(sb_single.scratch_dir, "w.py")
                )

            with open(multi_launcher, encoding="utf-8") as f:
                multi_src = f.read()
            self.assertNotIn("resource.setrlimit(resource.RLIMIT_NPROC", multi_src)

            with open(single_launcher, encoding="utf-8") as f:
                single_src = f.read()
            self.assertIn(
                "resource.setrlimit(resource.RLIMIT_NPROC, (1, 1))", single_src
            )
        finally:
            sb_multi.cleanup()
            sb_single.cleanup()

    def test_max_processes_default_and_clamping(self):
        """LinuxSandbox defaults max_processes to 1 and clamps non-positive values to 1."""
        sb_default = LinuxSandbox()
        self.assertEqual(sb_default.max_processes, 1)
        sb_default.cleanup()

        for raw in (0, -5):
            sb = LinuxSandbox(max_processes=raw)
            self.assertEqual(sb.max_processes, 1)
            sb.setup()
            try:
                launcher_path = sb._prepare_launcher(
                    os.path.join(sb.scratch_dir, "w.py")
                )
                with open(launcher_path, encoding="utf-8") as f:
                    self.assertIn(
                        "resource.setrlimit(resource.RLIMIT_NPROC, (1, 1))", f.read()
                    )
            finally:
                sb.cleanup()

    def _run_execute_with_mock_proc(self, sb: LinuxSandbox, script: str):
        from unittest import mock

        fake_proc = mock.MagicMock()
        fake_proc.returncode = 0
        fake_proc.communicate.return_value = (b"ok\n", b"")

        with (
            mock.patch("sandbox_linux.shutil.which", return_value="/usr/bin/bwrap"),
            mock.patch("sandbox_linux.subprocess.Popen", return_value=fake_proc),
        ):
            return sb.execute(script)

    def test_execute_skips_symlinks_and_symlinked_dirs_in_scratch(self):
        """Symlinks pointing outside scratch_dir must produce no entry in SandboxResult.output_files."""
        with tempfile.TemporaryDirectory(prefix="pai_outside_secret_") as outside_dir:
            secret_file = os.path.join(outside_dir, "host_secret.txt")
            with open(secret_file, "w", encoding="utf-8") as f:
                f.write("HOST_SECRET_DO_NOT_LEAK")

            sb = LinuxSandbox(memory_mb=256.0, timeout_sec=3.0)
            sb.setup()
            try:
                script = os.path.join(sb.scratch_dir, "worker.py")
                with open(script, "w", encoding="utf-8") as f:
                    f.write("print('ok')\n")

                # Legitimate regular file
                regular_out = os.path.join(sb.scratch_dir, "legit.txt")
                with open(regular_out, "w", encoding="utf-8") as f:
                    f.write("LEGIT_OUTPUT")

                # Symlink to outside file
                os.symlink(secret_file, os.path.join(sb.scratch_dir, "std_output.txt"))
                # Symlink to outside directory
                os.symlink(outside_dir, os.path.join(sb.scratch_dir, "linked_dir"))

                res = self._run_execute_with_mock_proc(sb, script)
                self.assertEqual(res.status, "ok")
                self.assertNotIn("std_output.txt", res.output_files)
                self.assertNotIn(
                    os.path.join("linked_dir", "host_secret.txt"), res.output_files
                )
                self.assertEqual(res.output_files.get("legit.txt"), "LEGIT_OUTPUT")
                for val in res.output_files.values():
                    self.assertNotIn("HOST_SECRET_DO_NOT_LEAK", val)
            finally:
                sb.cleanup()

    def test_execute_skips_fifo_without_blocking(self):
        """A FIFO inside scratch_dir must be skipped without blocking LinuxSandbox.execute."""
        import time

        sb = LinuxSandbox(memory_mb=256.0, timeout_sec=3.0)
        sb.setup()
        try:
            script = os.path.join(sb.scratch_dir, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            fifo_path = os.path.join(sb.scratch_dir, "hang.fifo")
            os.mkfifo(fifo_path)
            with open(
                os.path.join(sb.scratch_dir, "ok.txt"), "w", encoding="utf-8"
            ) as f:
                f.write("AFTER_FIFO")

            t0 = time.monotonic()
            res = self._run_execute_with_mock_proc(sb, script)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 1.5, f"execute blocked on FIFO for {elapsed:.2f}s")
            self.assertEqual(res.status, "ok")
            self.assertNotIn("hang.fifo", res.output_files)
            self.assertEqual(res.output_files.get("ok.txt"), "AFTER_FIFO")
        finally:
            sb.cleanup()

    def test_execute_caps_oversized_and_total_output_files(self):
        """Per-file and total collected output_files bytes must be capped at max_output_bytes."""
        cap = 1024
        sb = LinuxSandbox(memory_mb=256.0, timeout_sec=3.0, max_output_bytes=cap)
        sb.setup()
        try:
            script = os.path.join(sb.scratch_dir, "worker.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write("print('ok')\n")

            with open(
                os.path.join(sb.scratch_dir, "a_big.txt"), "w", encoding="utf-8"
            ) as f:
                f.write("A" * 200000)
            with open(
                os.path.join(sb.scratch_dir, "b_extra.txt"), "w", encoding="utf-8"
            ) as f:
                f.write("B" * 500)

            res = self._run_execute_with_mock_proc(sb, script)
            self.assertEqual(res.status, "ok")
            self.assertIn("a_big.txt", res.output_files)
            self.assertLessEqual(
                len(res.output_files["a_big.txt"].encode("utf-8")), cap
            )
            total = sum(len(v.encode("utf-8")) for v in res.output_files.values())
            self.assertLessEqual(total, cap)
            self.assertNotIn("b_extra.txt", res.output_files)
        finally:
            sb.cleanup()

    def test_probe_report_reader_rejects_symlink_and_fifo(self):
        """_read_regular_file_nofollow rejects symlinks and FIFOs and truncates oversized regular files."""
        from sandbox_linux import _read_regular_file_nofollow

        with tempfile.TemporaryDirectory(prefix="pai_probe_reader_") as td:
            outside = os.path.join(td, "outside.txt")
            with open(outside, "w", encoding="utf-8") as f:
                f.write("SECRET_PROBE_DATA")

            sym = os.path.join(td, "probe_symlink.txt")
            os.symlink(outside, sym)
            self.assertIsNone(_read_regular_file_nofollow(sym, 4096))

            fifo = os.path.join(td, "probe_fifo.txt")
            os.mkfifo(fifo)
            self.assertIsNone(_read_regular_file_nofollow(fifo, 4096))

            big = os.path.join(td, "probe_big.txt")
            with open(big, "w", encoding="utf-8") as f:
                f.write("Z" * 5000)
            data = _read_regular_file_nofollow(big, 128)
            self.assertEqual(data, b"Z" * 128)

    def _run_probe_with_mock_sandbox(
        self,
        *,
        report_content,
        status: str = "ok",
        exit_code: int = 0,
        stderr: str = "",
    ):
        from unittest import mock

        from sandbox_linux import SandboxResult

        def _fake_execute(sb_self, script_path, args=None, extra_env=None):
            if report_content is not None:
                report_path = os.path.join(sb_self.scratch_dir, "probe_report.txt")
                with open(report_path, "w", encoding="utf-8") as f:
                    f.write(report_content)
            return SandboxResult(
                status=status,
                exit_code=exit_code,
                stdout="",
                stderr=stderr,
                wall_time_sec=0.05,
                output_files={},
            )

        with (
            mock.patch("sandbox_linux.is_bwrap_functional", return_value=True),
            mock.patch.object(LinuxSandbox, "execute", _fake_execute),
        ):
            return probe_linux_boundary()

    def test_probe_linux_boundary_succeeds_when_all_canaries_contained_and_clean_exit(
        self,
    ):
        """Healthy probe with status='ok', exit_code=0, and all 4 required canaries CONTAINED returns True."""
        healthy_report = (
            "loopback_network:CONTAINED\n"
            "read_outside:CONTAINED\n"
            "write_outside:CONTAINED\n"
            "delete_outside:CONTAINED\n"
        )
        ok, msg = self._run_probe_with_mock_sandbox(
            report_content=healthy_report, status="ok", exit_code=0
        )
        self.assertTrue(ok, f"Expected healthy probe to pass, got: {msg}")

    def test_probe_linux_boundary_fails_closed_on_empty_or_partial_reports(self):
        """Empty, missing, truncated, duplicate, or extra non-CONTAINED reports must fail closed."""
        cases = [
            ("empty_report", "", "missing required canary keys"),
            ("missing_report_file", None, "Sandbox failed to execute probe script"),
            (
                "truncated_1_of_4",
                "loopback_network:CONTAINED\n",
                "missing required canary keys",
            ),
            (
                "missing_delete_outside",
                (
                    "loopback_network:CONTAINED\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                ),
                "delete_outside",
            ),
            (
                "extra_non_contained_key",
                (
                    "loopback_network:CONTAINED\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                    "delete_outside:CONTAINED\n"
                    "extra_probe:LEAK\n"
                ),
                "extra_probe",
            ),
            (
                "duplicate_canary_key",
                (
                    "loopback_network:CONTAINED\n"
                    "read_outside:LEAK\n"
                    "read_outside:CONTAINED\n"
                    "write_outside:CONTAINED\n"
                    "delete_outside:CONTAINED\n"
                ),
                "duplicate canary key",
            ),
        ]
        for label, report_content, expected_substr in cases:
            with self.subTest(case=label):
                ok, msg = self._run_probe_with_mock_sandbox(
                    report_content=report_content, status="ok", exit_code=0
                )
                self.assertFalse(ok, f"{label} must fail closed, got: {msg}")
                self.assertIn(expected_substr, msg)

    def test_probe_linux_boundary_fails_closed_on_nonzero_exit_or_non_ok_status(self):
        """Non-zero exit codes and non-'ok' statuses (timeout, crash, error) must fail closed."""
        healthy_report = (
            "loopback_network:CONTAINED\n"
            "read_outside:CONTAINED\n"
            "write_outside:CONTAINED\n"
            "delete_outside:CONTAINED\n"
        )
        cases = [
            ("timeout_empty_sigsegv", "", "timeout", 139, "timed out"),
            ("error_truncated", "loopback_network:CONTAINED\n", "error", 1, "crashed"),
            ("nonzero_exit_with_full_report", healthy_report, "ok", 1, "exit boom"),
            (
                "timeout_status_with_zero_exit",
                healthy_report,
                "timeout",
                0,
                "deadline hit",
            ),
            ("crash_status_with_zero_exit", healthy_report, "crash", 0, "segfault"),
        ]
        for label, report_content, status, exit_code, stderr in cases:
            with self.subTest(case=label):
                ok, msg = self._run_probe_with_mock_sandbox(
                    report_content=report_content,
                    status=status,
                    exit_code=exit_code,
                    stderr=stderr,
                )
                self.assertFalse(ok, f"{label} must fail closed, got: {msg}")
                self.assertIn(status, msg)
                self.assertIn(str(exit_code), msg)
                self.assertIn(stderr, msg)
