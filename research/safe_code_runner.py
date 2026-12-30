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
import os
import sys
import tempfile
import threading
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
