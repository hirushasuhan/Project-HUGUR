"""
Safe Isolated Code Runner (Track L / ADR-008 / M1.1 & M2a Sandbox Specification)

Enforces defense in depth:
1. No in-process exec of model code.
2. Fail-closed OS sandbox capability verification (`is_sandbox_supported()` and
   `probe_system_boundary()`, cached per process) — refuses execution if OS
   sandboxing is unavailable rather than falling back to an unsandboxed host subprocess.
3. Tier-1 static AST pre-filtering (`ast_guard.check_source`) before staging or
   launching the sandbox.
4. Tier-2 OS-level sandbox execution via `sandbox.get_sandbox()` (Linux bubblewrap
   with `--unshare-net` + POSIX rlimits, or Windows AppContainer + Job Objects)
   with hard timeout, `max_processes=1`, and scratch-only writable containment.
5. In-worker `socket` / `_socket` interception as an additional layer.
6. Hidden test logic and assertions remain strictly in Process A (the evaluator),
   while untrusted model code runs in Process B (the isolated sandboxed child).
"""

import json
import logging
import os
import stat
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from research.ast_guard import check_source
    from research.sandbox import (
        get_sandbox,
        is_sandbox_supported,
        probe_system_boundary,
    )
else:
    try:
        from research.ast_guard import check_source
    except ImportError:
        from ast_guard import check_source

    try:
        from research.sandbox import (
            get_sandbox,
            is_sandbox_supported,
            probe_system_boundary,
        )
    except ImportError:
        from sandbox import (
            get_sandbox,
            is_sandbox_supported,
            probe_system_boundary,
        )


_SANDBOX_PROBE_LOCK = threading.Lock()
_SANDBOX_PROBE_CACHE: tuple[bool, str] | None = None


def reset_sandbox_probe_cache() -> None:
    """Clears the cached OS sandbox capability probe result (primarily for tests)."""
    global _SANDBOX_PROBE_CACHE
    with _SANDBOX_PROBE_LOCK:
        _SANDBOX_PROBE_CACHE = None


def _ensure_os_sandbox_ready() -> tuple[bool, str]:
    """
    Verifies once per process that the host OS sandbox is supported and passes
    its live behavioural containment probe. Fails closed if unavailable.
    """
    global _SANDBOX_PROBE_CACHE
    with _SANDBOX_PROBE_LOCK:
        if _SANDBOX_PROBE_CACHE is not None:
            return _SANDBOX_PROBE_CACHE

        if not is_sandbox_supported():
            _SANDBOX_PROBE_CACHE = (
                False,
                f"OS sandbox unavailable: unsupported platform '{sys.platform}'",
            )
            return _SANDBOX_PROBE_CACHE

        try:
            ok, reason = probe_system_boundary()
        except Exception as e:
            _SANDBOX_PROBE_CACHE = (
                False,
                f"OS sandbox unavailable: boundary probe raised {type(e).__name__}: {e}",
            )
            return _SANDBOX_PROBE_CACHE

        if not ok:
            _SANDBOX_PROBE_CACHE = (
                False,
                f"OS sandbox unavailable: {reason}",
            )
            return _SANDBOX_PROBE_CACHE

        _SANDBOX_PROBE_CACHE = (True, reason)
        return _SANDBOX_PROBE_CACHE


WORKER_SCRIPT = """
import io
import json
import os
import socket
import sys

try:
    import _socket
except Exception:
    _socket = None

# 1. Scrub inherited host environment variables (defense in depth for platforms
#    whose OS sandbox inherits the parent environment block, e.g. Win32 CreateProcessW)
_work_dir_init = os.path.dirname(os.path.abspath(__file__))
_safe_env_keys = {
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "PATH",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PYTHONIOENCODING",
    "LANG",
}
for _env_key in list(os.environ.keys()):
    if _env_key.upper() not in _safe_env_keys:
        os.environ.pop(_env_key, None)
os.environ["PATH"] = os.path.dirname(sys.executable)
os.environ["TEMP"] = _work_dir_init
os.environ["TMP"] = _work_dir_init
os.environ["TMPDIR"] = _work_dir_init
os.environ["PYTHONIOENCODING"] = "utf-8"

# 2. Defense-in-depth socket interception inside the OS-sandboxed worker
def _blocked_socket(*args, **kwargs):
    raise PermissionError("Network access is blocked in sandbox")
socket.socket = _blocked_socket
if _socket is not None:
    try:
        _socket.socket = _blocked_socket
    except Exception:
        pass

# 3. Helper serialization routines (support tuples and infinities)
def deserialize(val):
    if isinstance(val, dict):
        if "__tuple__" in val and len(val) == 1:
            return tuple(deserialize(x) for x in val["__tuple__"])
        if "__inf__" in val and len(val) == 1:
            return float("inf") if val["__inf__"] > 0 else float("-inf")
        return {k: deserialize(v) for k, v in val.items()}
    if isinstance(val, list):
        return [deserialize(x) for x in val]
    return val

def serialize(val):
    if isinstance(val, tuple):
        return {"__tuple__": [serialize(x) for x in val]}
    if isinstance(val, list):
        return [serialize(x) for x in val]
    if isinstance(val, dict):
        return {k: serialize(v) for k, v in val.items()}
    if isinstance(val, float):
        if val == float("inf"):
            return {"__inf__": 1}
        if val == float("-inf"):
            return {"__inf__": -1}
    return val

def _emit(out_stream, payload):
    out_stream.write(json.dumps(payload) + "\\n")
    out_stream.flush()

def main():
    real_stdout = sys.stdout
    work_dir = os.path.dirname(os.path.abspath(__file__))
    req_path = os.path.join(work_dir, "request.json")
    sol_path = os.path.join(work_dir, "solution.py")

    # Read request payload before executing untrusted solution code
    try:
        with open(req_path, "r", encoding="utf-8") as f:
            req_raw = f.read()
    except Exception as e:
        _emit(real_stdout, {"status": "error", "error": f"Failed to read request payload: {e}"})
        return

    if not req_raw.strip():
        _emit(real_stdout, {"status": "error", "error": "Empty input"})
        return

    try:
        req = json.loads(req_raw)
    except Exception as e:
        _emit(real_stdout, {"status": "error", "error": f"JSON parse error: {e}"})
        return

    # Load solution with stdout captured so model print() calls do not corrupt JSON output
    scope = {}
    sys.stdout = io.StringIO()
    try:
        with open(sol_path, "r", encoding="utf-8") as f:
            code = f.read()
        compiled = compile(code, "solution.py", "exec")
        exec(compiled, scope)
    except Exception as e:
        sys.stdout = real_stdout
        _emit(real_stdout, {"status": "compile_error", "error": f"{type(e).__name__}: {e}"})
        return
    finally:
        sys.stdout = real_stdout

    op = req.get("op", "call")
    entry_point = req.get("entry_point")

    if entry_point not in scope:
        _emit(real_stdout, {"status": "not_found", "error": f"Entry point '{entry_point}' not defined in output."})
        return

    if op == "check":
        _emit(real_stdout, {"status": "ok"})
        return

    target = scope[entry_point]

    sys.stdout = io.StringIO()
    try:
        if op == "call":
            args = deserialize(req.get("args", []))
            kwargs = deserialize(req.get("kwargs", {}))
            result = target(*args, **kwargs)
            sys.stdout = real_stdout
            _emit(real_stdout, {"status": "ok", "result": serialize(result)})
        elif op == "class_ops":
            instance = None
            results = []
            for step in req.get("steps", []):
                m_name = step.get("method")
                m_args = deserialize(step.get("args", []))
                m_kwargs = deserialize(step.get("kwargs", {}))
                if m_name == "__init__":
                    instance = target(*m_args, **m_kwargs)
                    results.append(True)
                else:
                    if instance is None:
                        raise RuntimeError("Instance not initialized")
                    m = getattr(instance, m_name)
                    if callable(m):
                        res = m(*m_args, **m_kwargs)
                    else:
                        res = m
                    results.append(serialize(res))
            sys.stdout = real_stdout
            _emit(real_stdout, {"status": "ok", "results": results})
        else:
            sys.stdout = real_stdout
            _emit(real_stdout, {"status": "error", "error": f"Unknown op: {op}"})
    except Exception as e:
        sys.stdout = real_stdout
        _emit(real_stdout, {"status": "runtime_error", "error": f"{type(e).__name__}: {e}"})
    finally:
        sys.stdout = real_stdout

if __name__ == "__main__":
    main()
"""


def _serialize_arg(val: Any) -> Any:
    if isinstance(val, tuple):
        return {"__tuple__": [_serialize_arg(x) for x in val]}
    if isinstance(val, list):
        return [_serialize_arg(x) for x in val]
    if isinstance(val, dict):
        return {k: _serialize_arg(v) for k, v in val.items()}
    if isinstance(val, float):
        if val == float("inf"):
            return {"__inf__": 1}
        if val == float("-inf"):
            return {"__inf__": -1}
    return val


def _deserialize_res(val: Any) -> Any:
    if isinstance(val, dict):
        if "__tuple__" in val and len(val) == 1:
            return tuple(_deserialize_res(x) for x in val["__tuple__"])
        if "__inf__" in val and len(val) == 1:
            return float("inf") if val["__inf__"] > 0 else float("-inf")
        return {k: _deserialize_res(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_deserialize_res(x) for x in val]
    return val


def get_scrubbed_env(tmp_dir: str) -> dict[str, str]:
    """Returns a minimal clean environment with no user tokens, API keys, or project paths."""
    env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
        "SystemDrive": os.environ.get("SystemDrive", "C:"),
        "PATH": os.path.dirname(sys.executable),
        "TEMP": tmp_dir,
        "TMP": tmp_dir,
        "PYTHONIOENCODING": "utf-8",
    }
    return env


def _parse_worker_json(stdout: str) -> dict[str, Any] | None:
    """Parses the JSON response emitted by worker.py from SandboxResult.stdout."""
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    # Fallback when stderr is merged into stdout (e.g., Win32 anonymous pipe)
    for line in reversed(raw.splitlines()):
        candidate = line.strip()
        if candidate.startswith("{") and candidate.endswith("}"):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return None


def invoke_isolated_worker(
    tmp_dir: str,
    payload: dict[str, Any],
    timeout_sec: float = 2.0,
) -> tuple[bool, Any, str]:
    """
    Executes a single invocation inside the OS-enforced sandbox (Linux bwrap or Win32 AppContainer).
    Returns: (success: bool, result_or_none: Any, error_message: str)
    """
    sandbox_ok, sandbox_msg = _ensure_os_sandbox_ready()
    if not sandbox_ok:
        return False, None, sandbox_msg

    worker_script_path = os.path.join(tmp_dir, "worker.py")
    request_path = os.path.join(tmp_dir, "request.json")

    try:
        with open(request_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as e:
        return (
            False,
            None,
            f"Failed to stage worker request payload: {type(e).__name__}: {e}",
        )

    sandbox = None
    try:
        sandbox = get_sandbox(
            scratch_dir=tmp_dir,
            timeout_sec=timeout_sec,
            max_processes=1,
        )
        sandbox.setup()
        result = sandbox.execute(worker_script_path)
    except Exception as e:
        return False, None, f"OS sandbox execution error: {type(e).__name__}: {e}"
    finally:
        if sandbox is not None:
            try:
                sandbox.cleanup()
            except Exception:
                pass

    if result.status == "timeout":
        return (
            False,
            None,
            f"Execution timed out ({timeout_sec}s hard limit exceeded; subprocess killed)",
        )

    if result.status == "memory_limit":
        return False, None, "Execution exceeded sandbox memory limit"

    response = _parse_worker_json(result.stdout)
    if response is None:
        err = (
            (result.stderr or "").strip()
            or (result.stdout or "").strip()
            or "Empty output from worker"
        )
        return False, None, f"Worker process crashed: {err[:300]}"

    status = response.get("status")
    if status == "ok":
        if "results" in response:
            return True, [_deserialize_res(r) for r in response["results"]], ""
        return True, _deserialize_res(response.get("result")), ""
    elif status in ("compile_error", "not_found", "runtime_error", "error"):
        return False, None, response.get("error", f"Worker returned status '{status}'")
    else:
        return False, None, f"Unknown worker status: {status}"


class SubprocessFunctionProxy:
    """A callable proxy that dispatches function calls to an isolated sandboxed worker."""

    def __init__(self, tmp_dir: str, entry_point: str, timeout_sec: float = 2.0):
        self.tmp_dir = tmp_dir
        self.entry_point = entry_point
        self.timeout_sec = timeout_sec

    def __call__(self, *args, **kwargs) -> Any:
        payload = {
            "op": "call",
            "entry_point": self.entry_point,
            "args": [_serialize_arg(a) for a in args],
            "kwargs": {k: _serialize_arg(v) for k, v in kwargs.items()},
        }
        success, result, err = invoke_isolated_worker(
            self.tmp_dir, payload, self.timeout_sec
        )
        if not success:
            raise RuntimeError(err)
        return result


class SubprocessClassProxy:
    """A proxy class for tasks defining a class (e.g. CircularBuffer)."""

    def __init__(self, tmp_dir: str, entry_point: str, timeout_sec: float = 2.0):
        self.tmp_dir = tmp_dir
        self.entry_point = entry_point
        self.timeout_sec = timeout_sec

    def execute_steps(self, steps: list[dict[str, Any]]) -> list[Any]:
        payload = {
            "op": "class_ops",
            "entry_point": self.entry_point,
            "steps": [
                {
                    "method": s.get("method"),
                    "args": [_serialize_arg(a) for a in s.get("args", [])],
                    "kwargs": {
                        k: _serialize_arg(v) for k, v in s.get("kwargs", {}).items()
                    },
                }
                for s in steps
            ],
        }
        success, results, err = invoke_isolated_worker(
            self.tmp_dir, payload, self.timeout_sec
        )
        if not success:
            raise RuntimeError(err)
        return results


def run_isolated_task_eval(
    code_str: str,
    entry_point: str,
    test_evaluator_fn: Any,
    timeout_sec: float = 2.0,
) -> tuple[bool, str]:
    """
    Evaluates untrusted model code against a hidden test evaluator in an OS-enforced sandbox.

    1. Verifies OS sandbox availability fail-closed (cached per process).
    2. Runs Tier-1 AST pre-check (`ast_guard.check_source`) before staging files.
    3. Creates a dedicated TemporaryDirectory and stages solution.py / worker.py.
    4. Runs compile & entry-point check inside the OS sandbox.
    5. Evaluates test_evaluator_fn using SubprocessFunctionProxy / SubprocessClassProxy.
    6. Cleanly destroys temporary sandbox directory.
    """
    sandbox_ok, sandbox_msg = _ensure_os_sandbox_ready()
    if not sandbox_ok:
        return False, sandbox_msg

    guard_report = check_source(code_str)
    if not guard_report.ok:
        details = "; ".join(str(v) for v in guard_report.violations)
        if any(v.rule == "syntax" for v in guard_report.violations):
            return False, f"SyntaxError: {details}"
        return False, f"AST guard rejected code: {details}"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        # Write solution
        sol_path = os.path.join(tmp_dir, "solution.py")
        with open(sol_path, "w", encoding="utf-8") as f:
            f.write(code_str)

        worker_path = os.path.join(tmp_dir, "worker.py")
        with open(worker_path, "w", encoding="utf-8") as f:
            f.write(WORKER_SCRIPT)

        # Pre-check compilation and entry point existence in OS sandbox
        compile_payload = {"op": "check", "entry_point": entry_point}
        success, _, err = invoke_isolated_worker(
            tmp_dir, compile_payload, timeout_sec=max(1.5, timeout_sec)
        )
        if not success:
            return False, err

        # Evaluate against the test function
        try:
            if entry_point == "CircularBuffer":
                proxy_cls = SubprocessClassProxy(
                    tmp_dir, entry_point, timeout_sec=timeout_sec
                )
                outcome = test_evaluator_fn(proxy_cls)
            else:
                proxy_fn = SubprocessFunctionProxy(
                    tmp_dir, entry_point, timeout_sec=timeout_sec
                )
                outcome = test_evaluator_fn(proxy_fn)

            if outcome is True:
                return True, "Passed"
            else:
                return False, "Hidden test assertion returned False"
        except Exception as e:
            return False, f"Test failure: {e}"


# ---------------------------------------------------------------------------
# Interactive Chat Studio Snippet Runner (Fail-Closed OS Sandbox)
# ---------------------------------------------------------------------------

INTERACTIVE_DEFAULT_TIMEOUT_SEC = 60.0
INTERACTIVE_MAX_TIMEOUT_SEC = 60.0
INTERACTIVE_DEFAULT_MEMORY_MB = 1024.0
INTERACTIVE_DEFAULT_MAX_OUTPUT_BYTES = 65_536
_INTERACTIVE_RESULT_FILENAME = "_hugur_result.json"
_INTERACTIVE_RESULT_MAX_BYTES = 950_000

INTERACTIVE_WORKER_SCRIPT = r'''
import ast
import base64
import io
import json
import os
import socket
import sys
import traceback

try:
    import _socket
except Exception:
    _socket = None

# 1. Scrub inherited host environment variables (defense in depth)
_work_dir_init = os.path.dirname(os.path.abspath(__file__))
_safe_env_keys = {
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "PATH",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PYTHONIOENCODING",
    "LANG",
}
for _env_key in list(os.environ.keys()):
    if _env_key.upper() not in _safe_env_keys:
        os.environ.pop(_env_key, None)

os.environ["PATH"] = os.path.dirname(sys.executable)
os.environ["TEMP"] = _work_dir_init
os.environ["TMP"] = _work_dir_init
os.environ["TMPDIR"] = _work_dir_init
os.environ["HOME"] = _work_dir_init
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["MPLBACKEND"] = "Agg"
os.environ["MPLCONFIGDIR"] = _work_dir_init
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"

# 2. Defense-in-depth socket interception inside the OS-sandboxed worker
def _blocked_socket(*args, **kwargs):
    raise PermissionError("Network access is blocked in sandbox")


socket.socket = _blocked_socket
if _socket is not None:
    try:
        _socket.socket = _blocked_socket
    except Exception:
        pass


class _BoundedTeeStream:
    """Captures up to max_bytes while also flushing bounded output to real stream
    so partial STDOUT/STDERR is preserved if the OS sandbox kills the process
    on timeout or user Stop."""

    def __init__(self, real_stream, max_bytes):
        self._real = real_stream
        self._max_bytes = max(1024, int(max_bytes))
        self._buf = []
        self._written_bytes = 0
        self.truncated = False

    def write(self, data):
        if not isinstance(data, str):
            data = str(data)
        if not data:
            return 0
        if self._written_bytes >= self._max_bytes:
            self.truncated = True
            return len(data)
        raw = data.encode("utf-8", errors="replace")
        remaining = self._max_bytes - self._written_bytes
        if len(raw) > remaining:
            piece = raw[:remaining].decode("utf-8", errors="replace")
            self._buf.append(piece)
            self._written_bytes = self._max_bytes
            self.truncated = True
            try:
                self._real.write(piece)
                self._real.flush()
            except Exception:
                pass
            return len(data)
        self._buf.append(data)
        self._written_bytes += len(raw)
        try:
            self._real.write(data)
            self._real.flush()
        except Exception:
            pass
        return len(data)

    def flush(self):
        try:
            self._real.flush()
        except Exception:
            pass

    def getvalue(self):
        return "".join(self._buf)


def _capture_matplotlib_figures(max_figures=6, max_total_b64_bytes=700_000):
    images = []
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return images
    total_b64 = 0
    try:
        fignums = list(plt.get_fignums())[:max_figures]
        for num in fignums:
            fig = plt.figure(num)
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=120, bbox_inches="tight")
            png_bytes = buf.getvalue()
            if not png_bytes:
                continue
            b64 = base64.b64encode(png_bytes).decode("ascii")
            if total_b64 + len(b64) > max_total_b64_bytes:
                break
            total_b64 += len(b64)
            images.append({"mime": "image/png", "data_b64": b64})
        plt.close("all")
    except Exception:
        pass
    return images


def _format_result(val, max_chars=16384):
    if val is None:
        return None
    try:
        text = repr(val)
    except Exception as e:
        text = f"<unrepr-able {type(val).__name__}: {e}>"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... [result truncated]"
    return text


def _write_result_file(work_dir, payload):
    result_path = os.path.join(work_dir, "_hugur_result.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(payload, f)


def main():
    work_dir = os.path.dirname(os.path.abspath(__file__))
    req_path = os.path.join(work_dir, "request.json")
    snippet_path = os.path.join(work_dir, "snippet.py")

    max_output_bytes = 65536
    try:
        with open(req_path, "r", encoding="utf-8") as f:
            req = json.loads(f.read() or "{}")
        if isinstance(req, dict) and isinstance(req.get("max_output_bytes"), int):
            max_output_bytes = max(1024, min(req["max_output_bytes"], 262144))
    except Exception:
        pass

    try:
        with open(snippet_path, "r", encoding="utf-8") as f:
            code = f.read()
    except Exception as e:
        _write_result_file(
            work_dir,
            {
                "status": "error",
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "error": f"Failed to read snippet: {type(e).__name__}: {e}",
            },
        )
        return

    real_stdout = sys.stdout
    real_stderr = sys.stderr
    cap_stdout = _BoundedTeeStream(real_stdout, max_output_bytes)
    cap_stderr = _BoundedTeeStream(real_stderr, max_output_bytes)

    status = "ok"
    result_text = None
    error_text = ""
    images = []

    sys.stdout = cap_stdout
    sys.stderr = cap_stderr
    try:
        tree = ast.parse(code, filename="<snippet>", mode="exec")
        trailing_expr = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            trailing_expr = tree.body.pop()

        scope = {"__name__": "__main__"}
        if tree.body:
            exec_code = compile(tree, "<snippet>", "exec")
            exec(exec_code, scope)
        if trailing_expr is not None:
            eval_node = ast.Expression(body=trailing_expr.value)
            ast.fix_missing_locations(eval_node)
            eval_code = compile(eval_node, "<snippet>", "eval")
            val = eval(eval_code, scope)
            result_text = _format_result(val)
    except SyntaxError as e:
        status = "syntax_error"
        error_text = f"SyntaxError: {e.msg} (line {e.lineno or 0})"
        cap_stderr.write(traceback.format_exc())
    except BaseException as e:
        status = "error"
        error_text = f"{type(e).__name__}: {e}"
        cap_stderr.write(traceback.format_exc())
    finally:
        images = _capture_matplotlib_figures()
        sys.stdout = real_stdout
        sys.stderr = real_stderr

    _write_result_file(
        work_dir,
        {
            "status": status,
            "stdout": cap_stdout.getvalue(),
            "stderr": cap_stderr.getvalue(),
            "stdout_truncated": cap_stdout.truncated,
            "stderr_truncated": cap_stderr.truncated,
            "result": result_text,
            "images": images,
            "error": error_text,
        },
    )


if __name__ == "__main__":
    main()
'''


def _read_regular_result_json(
    tmp_dir: str, filename: str = _INTERACTIVE_RESULT_FILENAME
) -> dict[str, Any] | None:
    """Safely reads the worker JSON output file without following symlinks."""
    path = os.path.join(tmp_dir, filename)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    try:
        if os.path.islink(path):
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        remaining = _INTERACTIVE_RESULT_MAX_BYTES
        while remaining > 0:
            data = os.read(fd, min(65536, remaining))
            if not data:
                break
            chunks.append(data)
            remaining -= len(data)
        raw = b"".join(chunks).decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
    finally:
        os.close(fd)


def _sandbox_engine_name() -> str:
    if sys.platform == "win32":
        return "appcontainer"
    if sys.platform.startswith("linux"):
        return "bubblewrap"
    return "unavailable"


def run_interactive_python(
    code_str: str,
    *,
    timeout_sec: float = INTERACTIVE_DEFAULT_TIMEOUT_SEC,
    memory_mb: float = INTERACTIVE_DEFAULT_MEMORY_MB,
    max_output_bytes: int = INTERACTIVE_DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: threading.Event | None = None,
    profile: str = "chat_execution",
) -> dict[str, Any]:
    """
    Executes an interactive Chat Studio Python snippet inside the fail-closed OS sandbox.

    Enforces:
    1. Fail-closed OS sandbox readiness via ``_ensure_os_sandbox_ready()`` (no host fallback).
    2. Tier-1 AST pre-check via ``ast_guard.check_source(code_str, profile=profile)``.
    3. Tier-2 OS isolation (Linux bwrap ``--unshare-net`` / Windows AppContainer + Job Objects)
       with timeout, memory ceiling, ``max_processes=1``, bounded STDOUT/STDERR, and scratch cleanup.
    4. Captures STDOUT, STDERR, trailing AST expression RESULT, and matplotlib Agg PNG figures.
    """
    started = time.monotonic()
    engine = _sandbox_engine_name()
    bounded_timeout = max(1.0, min(float(timeout_sec), INTERACTIVE_MAX_TIMEOUT_SEC))
    bounded_output = max(1024, min(int(max_output_bytes), 262_144))

    def _elapsed_ms() -> int:
        return max(0, int(round((time.monotonic() - started) * 1000)))

    sandbox_ok, sandbox_msg = _ensure_os_sandbox_ready()
    if not sandbox_ok:
        return {
            "ok": False,
            "status": "sandbox_unavailable",
            "stdout": "",
            "stderr": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "result": None,
            "images": [],
            "elapsed_ms": _elapsed_ms(),
            "sandbox_engine": "unavailable",
            "error": sandbox_msg,
            "violations": [],
        }

    guard_report = check_source(code_str, profile=profile)
    if not guard_report.ok:
        violation_lines = [str(v) for v in guard_report.violations]
        details = "; ".join(violation_lines)
        is_syntax = any(v.rule == "syntax" for v in guard_report.violations)
        return {
            "ok": False,
            "status": "syntax_error" if is_syntax else "blocked",
            "stdout": "",
            "stderr": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "result": None,
            "images": [],
            "elapsed_ms": _elapsed_ms(),
            "sandbox_engine": engine,
            "error": (
                f"SyntaxError: {details}"
                if is_syntax
                else f"AST guard blocked snippet: {details}"
            ),
            "violations": violation_lines,
        }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        snippet_path = os.path.join(tmp_dir, "snippet.py")
        worker_path = os.path.join(tmp_dir, "interactive_worker.py")
        request_path = os.path.join(tmp_dir, "request.json")

        try:
            with open(snippet_path, "w", encoding="utf-8") as f:
                f.write(code_str)
            with open(worker_path, "w", encoding="utf-8") as f:
                f.write(INTERACTIVE_WORKER_SCRIPT)
            with open(request_path, "w", encoding="utf-8") as f:
                json.dump({"max_output_bytes": bounded_output}, f)
        except Exception as e:
            return {
                "ok": False,
                "status": "error",
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": f"Failed to stage sandbox files: {type(e).__name__}: {e}",
                "violations": [],
            }

        sandbox = None
        try:
            sandbox = get_sandbox(
                memory_mb=memory_mb,
                timeout_sec=bounded_timeout,
                scratch_dir=tmp_dir,
                max_output_bytes=bounded_output,
                max_processes=1,
            )
            sandbox.setup()
            sb_result = sandbox.execute(worker_path, cancel_event=cancel_event)
        except Exception as e:
            return {
                "ok": False,
                "status": "error",
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": f"OS sandbox execution error: {type(e).__name__}: {e}",
                "violations": [],
            }
        finally:
            if sandbox is not None:
                try:
                    sandbox.cleanup()
                except OSError as cleanup_exc:
                    logging.getLogger(__name__).debug(
                        "OS sandbox cleanup failed: %s", cleanup_exc
                    )

        if sb_result.status == "terminated":
            return {
                "ok": False,
                "status": "terminated",
                "stdout": sb_result.stdout or "",
                "stderr": sb_result.stderr or "",
                "stdout_truncated": len((sb_result.stdout or "").encode("utf-8"))
                >= bounded_output,
                "stderr_truncated": len((sb_result.stderr or "").encode("utf-8"))
                >= bounded_output,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": "Execution stopped by user.",
                "violations": [],
            }

        if sb_result.status == "timeout":
            return {
                "ok": False,
                "status": "timeout",
                "stdout": sb_result.stdout or "",
                "stderr": sb_result.stderr or "",
                "stdout_truncated": len((sb_result.stdout or "").encode("utf-8"))
                >= bounded_output,
                "stderr_truncated": len((sb_result.stderr or "").encode("utf-8"))
                >= bounded_output,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": f"Execution timed out ({bounded_timeout:g}s limit exceeded; sandboxed process terminated).",
                "violations": [],
            }

        if sb_result.status == "memory_limit":
            return {
                "ok": False,
                "status": "memory_limit",
                "stdout": sb_result.stdout or "",
                "stderr": sb_result.stderr or "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": "Execution exceeded sandbox memory limit.",
                "violations": [],
            }

        payload = _read_regular_result_json(tmp_dir)
        if payload is None:
            raw_err = (sb_result.stderr or sb_result.stdout or "").strip()
            return {
                "ok": False,
                "status": "error",
                "stdout": sb_result.stdout or "",
                "stderr": sb_result.stderr or "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": _elapsed_ms(),
                "sandbox_engine": engine,
                "error": (
                    f"Sandboxed worker exited unexpectedly: {raw_err[:300]}"
                    if raw_err
                    else "Sandboxed worker exited without producing output."
                ),
                "violations": [],
            }

        raw_images = payload.get("images")
        safe_images: list[dict[str, str]] = []
        if isinstance(raw_images, list):
            for item in raw_images[:6]:
                if (
                    isinstance(item, dict)
                    and item.get("mime") == "image/png"
                    and isinstance(item.get("data_b64"), str)
                    and item["data_b64"]
                ):
                    safe_images.append(
                        {"mime": "image/png", "data_b64": item["data_b64"]}
                    )

        worker_status = str(payload.get("status") or "error")
        return {
            "ok": worker_status == "ok",
            "status": worker_status,
            "stdout": str(payload.get("stdout") or ""),
            "stderr": str(payload.get("stderr") or ""),
            "stdout_truncated": bool(payload.get("stdout_truncated")),
            "stderr_truncated": bool(payload.get("stderr_truncated")),
            "result": payload.get("result")
            if isinstance(payload.get("result"), str)
            else None,
            "images": safe_images,
            "elapsed_ms": _elapsed_ms(),
            "sandbox_engine": engine,
            "error": str(payload.get("error") or ""),
            "violations": [],
        }
