"""
Evaluation Harness for Milestone M2b Close-out (ADR-011 v2.1)
Measures verified code generation across repeat runs, computing pass@1, flips, and false-accept/false-reject rates.

Invariants:
1. Always executes through pai code's actual production pipeline (pai.main).
2. Verifies frozen dataset hashes at startup before running; refuses on mismatch.
3. Hidden reference tests (research/eval_sets/hidden_tests/test_coding_tasks.py) are strictly isolated and never passed into any prompt.
4. Hidden test grading executes strictly inside the OS sandbox with timeout, memory limit, and crash/hang resilience.
5. Records raw JSONL outputs allowing independent recomputation on hosts without local model servers.
6. Groups metrics per (arm, model) to prevent cross-arm flip contamination.
7. Explicitly passes temperature and seed, measures model digest and RAM delta (or null).
8. No claims of statistical significance at N=20 sample size.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import hmac
import io
import json
import logging
import os
import secrets
import shutil
import stat
import sys
import tempfile
import time
from typing import Any

_log = logging.getLogger(__name__)

_DIR = os.path.dirname(os.path.abspath(__file__))

if __package__:
    from . import pai
    from .eval_sets.hidden_tests.test_coding_tasks import HIDDEN_TESTS
    from .sandbox import get_sandbox
else:
    import pai  # type: ignore[no-redef]
    from eval_sets.hidden_tests.test_coding_tasks import (  # type: ignore[no-redef]
        HIDDEN_TESTS,
    )
    from sandbox import get_sandbox  # type: ignore[no-redef]


class EvalSetIntegrityError(Exception):
    """Raised when frozen eval set hash fails validation against eval_sets_hashes.json."""

    pass


@dataclasses.dataclass
class HiddenTestResult:
    passed: bool
    total_assertions: int
    passed_assertions: int
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "total_assertions": self.total_assertions,
            "passed_assertions": self.passed_assertions,
            "error": self.error,
        }


@dataclasses.dataclass
class EvalRecord:
    task_id: str
    task_name: str
    entry_point: str
    repeat_idx: int
    arm: str
    model: str
    model_digest: str | None
    temperature: float | None
    seed: int | None
    exit_code: int
    pai_verdict: str
    pass_at_1_zero_shot: bool
    pass_at_1_repair3: bool
    total_repairs: int
    iterations: int
    hidden_test_result: HiddenTestResult
    is_false_accept: bool
    is_false_reject: bool
    wall_time_sec: float
    host_ram_delta_mb: float | None
    staged_solution_path: str | None = None
    error_detail: str | None = None
    termination_stage: str | None = None
    is_infra_failure: bool = False
    generated_test_hash: str | None = None
    generated_test_preview: str | None = None
    stub_probe_failure: dict[str, Any] | None = None
    ast_violations: list[str] | None = None
    candidate_solution: str | None = None
    generated_test_code: str | None = None
    error_type: str | None = None
    failing_stub: str | None = None
    gate: str = "failed"
    unverified_staged: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "task_name": self.task_name,
            "entry_point": self.entry_point,
            "repeat_idx": self.repeat_idx,
            "arm": self.arm,
            "model": self.model,
            "model_digest": self.model_digest,
            "temperature": self.temperature,
            "seed": self.seed,
            "exit_code": self.exit_code,
            "pai_verdict": self.pai_verdict,
            "gate": self.gate,
            "unverified_staged": self.unverified_staged,
            "pass_at_1_zero_shot": self.pass_at_1_zero_shot,
            "pass_at_1_repair3": self.pass_at_1_repair3,
            "total_repairs": self.total_repairs,
            "iterations": self.iterations,
            "hidden_test_result": self.hidden_test_result.to_dict(),
            "is_false_accept": self.is_false_accept,
            "is_false_reject": self.is_false_reject,
            "wall_time_sec": round(self.wall_time_sec, 3),
            "host_ram_delta_mb": round(self.host_ram_delta_mb, 2)
            if self.host_ram_delta_mb is not None
            else None,
            "staged_solution_path": self.staged_solution_path,
            "error_detail": self.error_detail,
            "termination_stage": self.termination_stage,
            "is_infra_failure": self.is_infra_failure,
            "generated_test_hash": self.generated_test_hash,
            "generated_test_preview": self.generated_test_preview,
            "stub_probe_failure": self.stub_probe_failure,
            "ast_violations": self.ast_violations,
            "candidate_solution": self.candidate_solution,
            "generated_test_code": self.generated_test_code,
            "error_type": self.error_type,
            "failing_stub": self.failing_stub,
        }


def find_project_root() -> str:
    """Finds repository root directory containing docs/ and research/."""
    cur = os.path.abspath(_DIR)
    while cur and os.path.dirname(cur) != cur:
        if os.path.exists(
            os.path.join(cur, "docs", "evidence", "eval_sets_hashes.json")
        ):
            return cur
        cur = os.path.dirname(cur)
    return os.path.dirname(_DIR)


def query_model_digest(
    model_name: str, base_url: str | None = None, timeout: float = 5.0
) -> str | None:
    """
    Queries model digest from local model server /api/tags first (matching model_name),
    falling back to /api/show, or returns None.
    Does not use parent_model as digest.
    """
    try:
        from research.service_manager import (
            fetch_ollama_tags,
            ollama_loopback_request,
            validate_ollama_loopback_endpoint,
        )
    except ImportError:
        from service_manager import (
            fetch_ollama_tags,
            ollama_loopback_request,
            validate_ollama_loopback_endpoint,
        )

    url = base_url or os.environ.get("PAI_MODEL_URL", "http://127.0.0.1:11434")
    try:
        validate_ollama_loopback_endpoint(url)
    except Exception:
        return None

    try:
        # 1. Try /api/tags first which lists available models with their digests
        data = fetch_ollama_tags(
            url,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )
        models = data.get("models", [])
        # First pass: exact model_name match
        for m in models:
            if m.get("name", "") == model_name and m.get("digest"):
                return str(m["digest"])
        # Second pass: base name match when tag omitted
        for m in models:
            name = m.get("name", "")
            if (
                name.split(":")[0] == model_name or model_name.split(":")[0] == name
            ) and m.get("digest"):
                return str(m["digest"])
    except Exception:
        pass

    try:
        # 2. Fall back to /api/show for explicit model digest
        data = ollama_loopback_request(
            url,
            "/api/show",
            method="POST",
            payload={"name": model_name},
            timeout=timeout,
        )
        digest = data.get("digest")
        if digest:
            return str(digest)
    except Exception:
        pass

    return None


def verify_eval_set_hashes(
    hash_file_path: str | None = None,
    checked_files: list[str] | None = None,
) -> dict[str, str]:
    """
    Verifies that the hashes of frozen evaluation files match docs/evidence/eval_sets_hashes.json.
    Refuses to run and raises EvalSetIntegrityError if any hash mismatches or is missing.
    """
    root = find_project_root()
    if hash_file_path is None:
        hash_file_path = os.path.join(root, "docs", "evidence", "eval_sets_hashes.json")

    if not os.path.exists(hash_file_path):
        raise EvalSetIntegrityError(
            f"Frozen eval set hash registry not found: {hash_file_path}"
        )

    with open(hash_file_path, encoding="utf-8") as f:
        registry = json.load(f)

    file_hashes = registry.get("file_hashes_sha256", {})

    files_to_check = checked_files or [
        "research/eval_sets/coding_tasks.json",
        "research/eval_sets/hidden_tests/test_coding_tasks.py",
        "research/eval_sets/coding_tasks_singlish.json",
    ]

    verified = {}
    for rel_path in files_to_check:
        full_path = os.path.join(root, rel_path.replace("/", os.sep))
        if not os.path.exists(full_path):
            raise EvalSetIntegrityError(
                f"Eval set file missing from disk: {rel_path} ({full_path})"
            )

        expected_hash = file_hashes.get(rel_path.replace("\\", "/"))
        if not expected_hash:
            raise EvalSetIntegrityError(
                f"File '{rel_path}' is not registered in {hash_file_path}"
            )

        hasher = hashlib.sha256()
        with open(full_path, "rb") as f:
            content = f.read().replace(b"\r\n", b"\n")
            hasher.update(content)
        actual_hash = hasher.hexdigest()

        if actual_hash != expected_hash:
            raise EvalSetIntegrityError(
                f"Hash mismatch for '{rel_path}'! Expected {expected_hash}, got {actual_hash}. "
                "Frozen eval sets must not be modified."
            )
        verified[rel_path] = actual_hash

    return verified


def run_hidden_tests(
    task_id: str,
    entry_point: str,
    solution_path: str,
    memory_mb: float = 512.0,
    timeout_sec: float = 5.0,
) -> HiddenTestResult:
    """
    Executes hidden reference tests against staged solution.py INSIDE the OS sandbox
    using the two-process driver/worker split + HMAC-SHA256 authenticated verdict framing:
    1. Trusted Hidden Test Driver (_pai_hidden_driver.py): holds HIDDEN_TESTS, PAI_SESSION_NONCE,
       and PAI_HMAC_KEY; verifies hidden test file SHA-256; never imports or executes candidate code.
    2. Isolated Candidate Worker (_pai_hidden_worker.py): executes solution.py in a separate
       child process with close_fds=True and communicates strictly via _pai_codec JSON-RPC over pipes.
    3. Authenticated Verdict: parent verifies single ---PAI_VERDICT_START--- / ---PAI_VERDICT_END---
       frame, session nonce, and HMAC-SHA256 signature.
    """
    root = find_project_root()
    if task_id in HIDDEN_TESTS:
        tests_for_task = HIDDEN_TESTS.get(task_id, [])
        hidden_test_file = os.path.join(
            root, "research", "eval_sets", "hidden_tests", "test_coding_tasks.py"
        )
        test_filename = "test_coding_tasks.py"
        import_stmt = "from test_coding_tasks import HIDDEN_TESTS"
    else:
        try:
            from eval_sets.hidden_tests.test_coding_tasks_holdout import (
                HIDDEN_TESTS_HOLDOUT,
            )

            tests_for_task = HIDDEN_TESTS_HOLDOUT.get(task_id, [])
        except Exception:
            tests_for_task = []
        hidden_test_file = os.path.join(
            root,
            "research",
            "eval_sets",
            "hidden_tests",
            "test_coding_tasks_holdout.py",
        )
        test_filename = "test_coding_tasks_holdout.py"
        import_stmt = (
            "from test_coding_tasks_holdout import HIDDEN_TESTS_HOLDOUT as HIDDEN_TESTS"
        )

    if not os.path.exists(solution_path):
        return HiddenTestResult(
            passed=False,
            total_assertions=len(tests_for_task),
            passed_assertions=0,
            error=f"Staged solution file not found at: {solution_path}",
        )

    try:
        with open(solution_path, encoding="utf-8") as f:
            solution_code = f.read()
    except Exception as e:
        return HiddenTestResult(
            passed=False,
            total_assertions=len(tests_for_task),
            passed_assertions=0,
            error=f"Read error: {e}",
        )

    if not os.path.exists(hidden_test_file):
        return HiddenTestResult(
            passed=False,
            total_assertions=len(tests_for_task),
            passed_assertions=0,
            error=f"{test_filename} not found",
        )

    with open(hidden_test_file, encoding="utf-8") as f:
        hidden_test_code = f.read()

    expected_test_hash = hashlib.sha256(
        hidden_test_code.strip().encode("utf-8")
    ).hexdigest()
    parent_nonce = secrets.token_hex(32)
    parent_hmac_key = secrets.token_hex(32)

    sb = get_sandbox(
        memory_mb=memory_mb,
        timeout_sec=timeout_sec,
        max_processes=8,
    )
    sb.setup()

    try:
        # 1. Write solution.py into sandbox scratch
        sol_in_scratch = os.path.join(sb.scratch_dir, "solution.py")
        with open(sol_in_scratch, "w", encoding="utf-8") as f:
            f.write(solution_code)

        # 2. Write hidden test module into sandbox scratch and verify read-back hash
        test_in_scratch = os.path.join(sb.scratch_dir, test_filename)
        with open(test_in_scratch, "w", encoding="utf-8") as f:
            f.write(hidden_test_code)
        try:
            os.chmod(test_in_scratch, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass

        # 3. Copy _pai_codec.py into sandbox scratch
        codec_src = os.path.join(_DIR, "value_codec.py")
        codec_dst = os.path.join(sb.scratch_dir, "_pai_codec.py")
        shutil.copyfile(codec_src, codec_dst)
        try:
            os.chmod(codec_dst, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass

        # 4. Write Candidate Worker Process (_pai_hidden_worker.py)
        worker_code = f"""
import sys
import os
import json
import inspect

_ipc_out = sys.stdout
sys.stdout = sys.stderr

scratch_dir = os.path.dirname(os.path.abspath(__file__))
if scratch_dir not in sys.path:
    sys.path.insert(0, scratch_dir)

from _pai_codec import encode_value, decode_value, CodecError, EqualityHijackError

entry_point = {json.dumps(entry_point)}
sol_path = os.path.join(scratch_dir, "solution.py")
ns = {{"__name__": "__main__"}}
exec_error = None
try:
    with open(sol_path, "r", encoding="utf-8") as f:
        src = f.read()
    compiled = compile(src, sol_path, "exec")
    exec(compiled, ns)
except BaseException as e:
    exec_error = f"Execution error in solution: {{type(e).__name__}}: {{e}}"

fn_or_cls = ns.get(entry_point) if exec_error is None else None
if exec_error is not None:
    _ipc_out.write(json.dumps({{"status": "exec_error", "error": exec_error}}) + "\\n")
    _ipc_out.flush()
    os._exit(0)
elif fn_or_cls is None:
    _ipc_out.write(json.dumps({{"status": "missing_entry", "error": f"Entry point '{{entry_point}}' not found in solution"}}) + "\\n")
    _ipc_out.flush()
    os._exit(0)
else:
    _ipc_out.write(json.dumps({{"status": "ready"}}) + "\\n")
    _ipc_out.flush()

instances = {{}}
next_id = 1

while True:
    line = sys.stdin.readline()
    if not line:
        break
    try:
        req = json.loads(line)
    except Exception as e:
        _ipc_out.write(json.dumps({{"status": "error", "error_type": "ValueError", "error": f"Invalid JSON: {{e}}"}}) + "\\n")
        _ipc_out.flush()
        continue

    op = req.get("op")
    if op == "call":
        try:
            args = decode_value(req.get("args")) if req.get("args") is not None else []
            kwargs = decode_value(req.get("kwargs")) if req.get("kwargs") is not None else {{}}
            res = fn_or_cls(*args, **kwargs)
            if inspect.isclass(fn_or_cls) and isinstance(res, fn_or_cls):
                obj_id = next_id
                next_id += 1
                instances[obj_id] = res
                resp = {{"status": "instance", "obj_id": obj_id}}
            else:
                enc_res = encode_value(res)
                resp = {{"status": "ok", "result": enc_res}}
        except (EqualityHijackError, CodecError) as ce:
            resp = {{"status": "error", "error_type": "EqualityHijackError", "error": f"EqualityHijackError: {{ce}}"}}
        except BaseException as ex:
            resp = {{"status": "error", "error_type": type(ex).__name__, "error": str(ex)}}
        _ipc_out.write(json.dumps(resp) + "\\n")
        _ipc_out.flush()
    elif op == "call_method":
        obj_id = req.get("obj_id")
        method_name = req.get("method")
        if obj_id not in instances:
            resp = {{"status": "error", "error_type": "RuntimeError", "error": f"Unknown instance {{obj_id}}"}}
        else:
            obj = instances[obj_id]
            try:
                args = decode_value(req.get("args")) if req.get("args") is not None else []
                kwargs = decode_value(req.get("kwargs")) if req.get("kwargs") is not None else {{}}
                m_fn = getattr(obj, method_name)
                res = m_fn(*args, **kwargs)
                enc_res = encode_value(res)
                resp = {{"status": "ok", "result": enc_res}}
            except (EqualityHijackError, CodecError) as ce:
                resp = {{"status": "error", "error_type": "EqualityHijackError", "error": f"EqualityHijackError: {{ce}}"}}
            except BaseException as ex:
                resp = {{"status": "error", "error_type": type(ex).__name__, "error": str(ex)}}
        _ipc_out.write(json.dumps(resp) + "\\n")
        _ipc_out.flush()
    elif op == "exit":
        break
"""
        worker_path = os.path.join(sb.scratch_dir, "_pai_hidden_worker.py")
        with open(worker_path, "w", encoding="utf-8") as f:
            f.write(worker_code)
        try:
            os.chmod(worker_path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass

        # 5. Write Trusted Hidden Test Driver Process (_pai_hidden_driver.py)
        driver_code = f"""
import sys
import os
import json
import hashlib
import hmac
import subprocess
import builtins

scratch_dir = os.path.dirname(os.path.abspath(__file__))
if scratch_dir not in sys.path:
    sys.path.insert(0, scratch_dir)

from _pai_codec import encode_value, decode_value, CodecError, EqualityHijackError

if sys.platform.startswith("linux"):
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        libc.prctl(4, 0)
    except Exception:
        pass

parent_nonce = os.environ.pop("PAI_SESSION_NONCE", "")
parent_hmac_key = os.environ.pop("PAI_HMAC_KEY", "")
task_id = {json.dumps(task_id)}
entry_point = {json.dumps(entry_point)}
test_filename = {json.dumps(test_filename)}
expected_test_hash = {json.dumps(expected_test_hash)}

def _emit_verdict(passed, total_assertions, passed_assertions, error):
    payload = {{
        "session_nonce": parent_nonce,
        "passed": bool(passed),
        "total_assertions": int(total_assertions),
        "passed_assertions": int(passed_assertions),
        "error": error,
    }}
    canonical = json.dumps(payload, sort_keys=True).encode("utf-8")
    mac = hmac.new(parent_hmac_key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    signed = {{**payload, "mac": mac}}
    sys.stdout.write("\\n---PAI_VERDICT_START---\\n" + json.dumps(signed) + "\\n---PAI_VERDICT_END---\\n")
    sys.stdout.flush()
    os._exit(0)

# Verify hidden test file integrity inside sandbox before importing
with open(os.path.join(scratch_dir, test_filename), "r", encoding="utf-8") as f:
    actual_test_src = f.read()
actual_test_hash = hashlib.sha256(actual_test_src.strip().encode("utf-8")).hexdigest()
if actual_test_hash != expected_test_hash:
    _emit_verdict(False, 0, 0, f"Hidden test file hash mismatch inside sandbox: expected {{expected_test_hash}}, got {{actual_test_hash}}")

try:
    {import_stmt}
except Exception as e:
    _emit_verdict(False, 0, 0, f"Failed to load HIDDEN_TESTS: {{e}}")

tests = list(HIDDEN_TESTS.get(task_id, []))

py_exe = sys._base_executable if hasattr(sys, "_base_executable") else sys.executable
worker_env = {{"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}}

worker_proc = subprocess.Popen(
    [py_exe, "-I", "-B", "-s", os.path.join(scratch_dir, "_pai_hidden_worker.py")],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    close_fds=True,
    cwd=scratch_dir,
    env=worker_env,
    text=True,
    creationflags=(0x08000000 if sys.platform == "win32" else 0),
)

def _kill_worker():
    try:
        if worker_proc.poll() is None:
            try:
                worker_proc.stdin.write(json.dumps({{"op": "exit"}}) + "\\n")
                worker_proc.stdin.flush()
            except Exception:
                pass
            worker_proc.kill()
            worker_proc.wait(timeout=2.0)
    except Exception:
        pass

hs_line = worker_proc.stdout.readline()
if not hs_line:
    poll_rc = worker_proc.poll()
    _kill_worker()
    _emit_verdict(False, len(tests), 0, f"Candidate worker exited prematurely (exit code {{poll_rc}})")

try:
    hs = json.loads(hs_line)
except Exception as e:
    _kill_worker()
    _emit_verdict(False, len(tests), 0, f"Candidate worker invalid handshake: {{e}}")

if hs.get("status") != "ready":
    _kill_worker()
    _emit_verdict(False, len(tests), 0, hs.get("error", "Candidate worker initialization failed"))

def _send_rpc(req_dict):
    worker_proc.stdin.write(json.dumps(req_dict) + "\\n")
    worker_proc.stdin.flush()
    line = worker_proc.stdout.readline()
    if not line:
        poll_rc = worker_proc.poll()
        raise RuntimeError(f"Candidate worker terminated unexpectedly (exit code {{poll_rc}})")
    resp = json.loads(line)
    if resp.get("status") == "error":
        err_type = resp.get("error_type", "RuntimeError")
        err_msg = resp.get("error", "Candidate error")
        if err_type == "EqualityHijackError" or "EqualityHijackError" in err_msg:
            raise AssertionError(err_msg)
        exc_cls = getattr(builtins, err_type, RuntimeError)
        if not (isinstance(exc_cls, type) and issubclass(exc_cls, BaseException)):
            exc_cls = RuntimeError
        raise exc_cls(err_msg)
    return resp

class _InstanceProxy:
    def __init__(self, obj_id):
        self._obj_id = obj_id

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        def _method(*args, **kwargs):
            enc_args = encode_value(list(args))
            enc_kwargs = encode_value(dict(kwargs))
            resp = _send_rpc({{"op": "call_method", "obj_id": self._obj_id, "method": name, "args": enc_args, "kwargs": enc_kwargs}})
            return decode_value(resp.get("result"))
        return _method

def _proxy_entry(*args, **kwargs):
    enc_args = encode_value(list(args))
    enc_kwargs = encode_value(dict(kwargs))
    resp = _send_rpc({{"op": "call", "args": enc_args, "kwargs": enc_kwargs}})
    if resp.get("status") == "instance":
        return _InstanceProxy(resp.get("obj_id"))
    return decode_value(resp.get("result"))

passed_count = 0
for idx, test_fn in enumerate(tests):
    try:
        ok = test_fn(_proxy_entry)
    except BaseException as e:
        _kill_worker()
        _emit_verdict(False, len(tests), passed_count, f"Assertion #{{idx+1}} raised {{type(e).__name__}}: {{e}}")

    if ok is True:
        passed_count += 1
    else:
        _kill_worker()
        _emit_verdict(False, len(tests), passed_count, f"Assertion #{{idx+1}} returned False")

_kill_worker()
_emit_verdict(True, len(tests), len(tests), None)
"""
        driver_path = os.path.join(sb.scratch_dir, "_pai_hidden_driver.py")
        with open(driver_path, "w", encoding="utf-8") as f:
            f.write(driver_code)
        try:
            os.chmod(driver_path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        except Exception:
            pass

        # 6. Execute driver inside OS sandbox with HMAC key and nonce in private env
        res = sb.execute(
            driver_path,
            args=[],
            extra_env={
                "PAI_SESSION_NONCE": parent_nonce,
                "PAI_HMAC_KEY": parent_hmac_key,
            },
        )

        if res.exit_code != 0 or res.status == "timeout":
            return HiddenTestResult(
                passed=False,
                total_assertions=len(tests_for_task),
                passed_assertions=0,
                error=f"Sandbox execution failed: {res.status} (exit {res.exit_code}): {res.stderr.strip()[:200]}",
            )

        comb_out = res.stdout or ""
        start_count = comb_out.count("---PAI_VERDICT_START---")
        end_count = comb_out.count("---PAI_VERDICT_END---")

        if start_count != 1 or end_count != 1:
            return HiddenTestResult(
                passed=False,
                total_assertions=len(tests_for_task),
                passed_assertions=0,
                error=f"Integrity violation in hidden test runner: expected 1 verdict frame, got ({start_count} start, {end_count} end)",
            )

        try:
            payload_str = (
                comb_out.split("---PAI_VERDICT_START---", 1)[1]
                .split("---PAI_VERDICT_END---", 1)[0]
                .strip()
            )
            verdict_data = json.loads(payload_str)
        except Exception as e:
            return HiddenTestResult(
                passed=False,
                total_assertions=len(tests_for_task),
                passed_assertions=0,
                error=f"Unparseable verdict frame from hidden test runner: {e}",
            )

        received_mac = verdict_data.get("mac", "")
        payload_without_mac = {k: v for k, v in verdict_data.items() if k != "mac"}
        canonical_bytes = json.dumps(payload_without_mac, sort_keys=True).encode(
            "utf-8"
        )
        expected_mac = hmac.new(
            parent_hmac_key.encode("utf-8"), canonical_bytes, hashlib.sha256
        ).hexdigest()
        if not (received_mac and hmac.compare_digest(received_mac, expected_mac)):
            return HiddenTestResult(
                passed=False,
                total_assertions=len(tests_for_task),
                passed_assertions=0,
                error="INTEGRITY_VIOLATION: Hidden test verdict HMAC-SHA256 signature verification failed",
            )

        if verdict_data.get("session_nonce") != parent_nonce:
            return HiddenTestResult(
                passed=False,
                total_assertions=len(tests_for_task),
                passed_assertions=0,
                error="INTEGRITY_VIOLATION: Hidden test verdict session nonce mismatch",
            )

        return HiddenTestResult(
            passed=bool(verdict_data.get("passed", False)),
            total_assertions=int(verdict_data.get("total_assertions", 0)),
            passed_assertions=int(verdict_data.get("passed_assertions", 0)),
            error=verdict_data.get("error"),
        )
    finally:
        sb.cleanup()


def run_single_task_evaluation(
    task: dict[str, Any],
    arm: str,
    model_name: str,
    repeat_idx: int,
    timeout_sec: float = 10.0,
    memory_mb: float = 512.0,
    max_repairs: int = 3,
    model_timeout: float | None = None,
    temperature: float | None = 0.0,
    seed: int | None = 42,
    allow_unverified: bool = False,
) -> EvalRecord:
    """
    Executes a single coding task through the production 'pai code' pipeline,
    records staging output, measures wall clock and host RAM delta, and grades against hidden tests inside sandbox.
    """
    task_id = str(task["id"])
    task_name = str(task.get("name", task_id))
    entry_point = str(task.get("entry_point", task_name))
    task_prompt = str(task["prompt"])

    temp_out = tempfile.mkdtemp(prefix=f"pai_eval_{task_id}_r{repeat_idx}_")
    sol_path = os.path.join(temp_out, "solution.py")
    unverified_path = os.path.join(temp_out, "solution.unverified.py")

    cmd_args = [
        "code",
        task_prompt,
        "--out",
        temp_out,
        "--model",
        model_name,
        "--max-repairs",
        str(max_repairs),
        "--timeout",
        str(timeout_sec),
        "--memory-mb",
        str(memory_mb),
        "--json",
    ]
    if allow_unverified:
        cmd_args.append("--allow-unverified")
    if model_timeout is not None:
        cmd_args.extend(["--model-timeout", str(model_timeout)])
    if temperature is not None:
        cmd_args.extend(["--temperature", str(temperature)])
    if seed is not None:
        cmd_args.extend(["--seed", str(seed)])

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()

    # Measure RAM before
    ram_before: float | None = None
    try:
        if __package__:
            from .hardware_telemetry import HardwareTelemetry
        else:
            from hardware_telemetry import HardwareTelemetry  # type: ignore[no-redef]

        telem = HardwareTelemetry()
        ram_before = telem.get_system_snapshot().get("avail_ram_mb")
    except Exception:
        ram_before = None

    start_time = time.monotonic()
    try:
        with (
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            exit_code = pai.main(cmd_args)
    except Exception as e:
        exit_code = 99
        stderr_buf.write(f"Exception invoking pai.main: {e}\n")

    wall_time = time.monotonic() - start_time
    raw_stdout = stdout_buf.getvalue().strip()

    # Measure RAM after
    host_ram_delta: float | None = None
    if ram_before is not None:
        try:
            ram_after = telem.get_system_snapshot().get("avail_ram_mb")
            if ram_after is not None:
                host_ram_delta = round(abs(ram_before - ram_after), 2)
        except Exception:
            host_ram_delta = None

    # Parse JSON output from 'pai code --json'
    parsed_json: dict[str, Any] = {}
    if raw_stdout:
        lines = raw_stdout.split("\n")
        for i in range(len(lines)):
            candidate = "\n".join(lines[i:])
            try:
                parsed_json = json.loads(candidate)
                break
            except Exception:
                continue

    pai_passed = (exit_code == 0) and parsed_json.get("success", False)
    gate_val = (
        "passed"
        if (pai_passed and parsed_json.get("gate", "passed") == "passed")
        else "failed"
    )
    unverified_staged = bool(
        (not pai_passed)
        and (
            os.path.exists(unverified_path)
            or bool(parsed_json.get("staged_unverified_solution"))
        )
    )
    pai_verdict = "PASS" if pai_passed else "FAIL"
    pass_zshot = bool(parsed_json.get("pass_at_1_zero_shot", False))
    pass_rep3 = bool(parsed_json.get("pass_at_1_repair3", False))
    repairs_used = int(parsed_json.get("total_repairs", 0) or 0)
    iterations = int(parsed_json.get("iterations", 1) or 1)
    err_type = parsed_json.get("error")
    err_msg = parsed_json.get("detail") or stderr_buf.getvalue().strip() or None
    if err_type and err_msg:
        err_detail = f"{err_type}: {err_msg}"
    elif err_type:
        err_detail = err_type
    else:
        err_detail = err_msg

    # Determine termination stage and infra failure
    is_timeout = bool(parsed_json.get("is_timeout", False)) or (
        "timed out" in str(err_detail or "").lower()
    )
    is_infra_failure = (err_type == "GENERATOR_ERROR" and is_timeout) or (
        "http error 5" in str(err_detail or "").lower()
    )

    if pai_passed:
        termination_stage = "accepted_pass"
    elif is_infra_failure:
        termination_stage = "generator_timeout" if is_timeout else "infra_failure"
    elif err_type == "STUB_PROBE_FAILED":
        termination_stage = "pre_solution_stub_probe"
    elif err_type == "AST_SAFETY_VIOLATION":
        termination_stage = "pre_solution_ast_violation"
    elif err_type == "TEST_SUITE_INVALID":
        termination_stage = "pre_solution_test_invalid"
    elif "repair loop exhausted" in str(err_detail or "").lower():
        termination_stage = "repair_exhausted"
    else:
        termination_stage = err_type or "failed"

    # Generated test preview and hash
    gen_test_hash = parsed_json.get("test_hash")
    gen_test_preview = parsed_json.get("test_code_preview")
    if not gen_test_hash and parsed_json.get("test_code"):
        gen_test_hash = hashlib.sha256(
            parsed_json["test_code"].encode("utf-8")
        ).hexdigest()
        gen_test_preview = "\n".join(parsed_json["test_code"].splitlines()[:40])

    stub_fail_info = None
    failing_stub = parsed_json.get("failing_stub")
    if err_type == "STUB_PROBE_FAILED":
        stub_fail_info = {
            "failing_stub": failing_stub,
            "detail": parsed_json.get("detail"),
        }

    ast_violations = (
        parsed_json.get("violations") if err_type == "AST_SAFETY_VIOLATION" else None
    )
    cand_sol = parsed_json.get("candidate_solution")
    gen_test_code = parsed_json.get("test_code")

    # Grade against hidden reference tests INSIDE THE OS SANDBOX
    staged_sol = (
        parsed_json.get("staged_solution")
        or parsed_json.get("staged_unverified_solution")
        or (
            sol_path
            if os.path.exists(sol_path)
            else (unverified_path if os.path.exists(unverified_path) else None)
        )
    )
    if not staged_sol and cand_sol:
        try:
            with open(sol_path, "w", encoding="utf-8") as f:
                f.write(cand_sol)
            staged_sol = sol_path
        except Exception:
            pass

    if staged_sol and os.path.exists(staged_sol):
        hidden_res = run_hidden_tests(
            task_id=task_id,
            entry_point=entry_point,
            solution_path=staged_sol,
            memory_mb=memory_mb,
            timeout_sec=timeout_sec,
        )
    else:
        hidden_res = HiddenTestResult(
            passed=False,
            total_assertions=len(HIDDEN_TESTS.get(task_id, [])),
            passed_assertions=0,
            error="No staged solution produced",
        )

    # False-accept: pai code PASS, but hidden tests FAIL
    is_false_accept = bool(pai_passed and (not hidden_res.passed))

    # False-reject: pai code FAIL, but solution actually passes hidden tests
    is_false_reject = bool((not pai_passed) and hidden_res.passed)

    # Query model digest from model endpoint
    digest = query_model_digest(model_name)

    # Clean up temporary staging directory
    shutil.rmtree(temp_out, ignore_errors=True)

    return EvalRecord(
        task_id=task_id,
        task_name=task_name,
        entry_point=entry_point,
        repeat_idx=repeat_idx,
        arm=arm,
        model=model_name,
        model_digest=digest,
        temperature=temperature,
        seed=seed,
        exit_code=exit_code,
        pai_verdict=pai_verdict,
        pass_at_1_zero_shot=pass_zshot,
        pass_at_1_repair3=pass_rep3,
        total_repairs=repairs_used,
        iterations=iterations,
        hidden_test_result=hidden_res,
        is_false_accept=is_false_accept,
        is_false_reject=is_false_reject,
        wall_time_sec=wall_time,
        host_ram_delta_mb=host_ram_delta,
        staged_solution_path=None,
        error_detail=err_detail,
        termination_stage=termination_stage,
        is_infra_failure=is_infra_failure,
        generated_test_hash=gen_test_hash,
        generated_test_preview=gen_test_preview,
        stub_probe_failure=stub_fail_info,
        ast_violations=ast_violations,
        candidate_solution=cand_sol,
        generated_test_code=gen_test_code,
        error_type=err_type,
        failing_stub=failing_stub,
        gate=gate_val,
        unverified_staged=unverified_staged,
    )


def run_single_task_evaluation_gate_off(
    task: dict[str, Any],
    arm: str,
    model_name: str,
    repeat_idx: int,
    timeout_sec: float = 10.0,
    memory_mb: float = 512.0,
    model_timeout: float | None = None,
    temperature: float | None = 0.0,
    seed: int | None = 42,
) -> EvalRecord:
    """
    Executes a gate-off baseline evaluation for a single coding task:
    prompts the model directly for the solution without writing model self-tests,
    and grades directly inside the OS sandbox against the hidden reference tests.
    """
    task_id = str(task["id"])
    task_name = str(task.get("name", task_id))
    entry_point = str(task.get("entry_point", task_name))
    task_prompt = str(task["prompt"])

    # Measure RAM before
    ram_before: float | None = None
    try:
        if __package__:
            from .hardware_telemetry import HardwareTelemetry
        else:
            from hardware_telemetry import HardwareTelemetry  # type: ignore[no-redef]

        telem = HardwareTelemetry()
        ram_before = telem.get_system_snapshot().get("avail_ram_mb")
    except Exception:
        ram_before = None

    start_time = time.monotonic()

    sol_prompt = (
        f"Write a Python solution for the following task:\n{task_prompt}\n\n"
        "Requirements:\n"
        "- Implement all required functions and classes in module 'solution'.\n"
        f"- The solution must provide entry point '{entry_point}'.\n"
        "- Return ONLY the Python solution code enclosed in ```python ... ``` without explanations.\n"
    )

    temp_out = tempfile.mkdtemp(prefix=f"pai_eval_gateoff_{task_id}_r{repeat_idx}_")
    sol_path = os.path.join(temp_out, "solution.py")

    err_detail = None
    ast_violations = None
    termination_stage = "gate_off_eval"
    is_infra_failure = False
    sol_code = None

    try:
        raw_sol = pai.call_model_generate(
            model_name=model_name,
            prompt=sol_prompt,
            timeout=model_timeout,
            temperature=temperature,
            seed=seed,
        )
        sol_code = pai.extract_python_code(raw_sol)

        if __package__:
            from .ast_guard import check_source
        else:
            from ast_guard import check_source  # type: ignore[no-redef]

        guard_rep = check_source(sol_code)
        if not guard_rep.ok:
            ast_violations = [str(x) for x in guard_rep.violations]
            err_detail = f"AST_SAFETY_VIOLATION: {ast_violations}"
            termination_stage = "pre_solution_ast_violation"
            hidden_res = HiddenTestResult(
                passed=False,
                total_assertions=len(HIDDEN_TESTS.get(task_id, [])),
                passed_assertions=0,
                error=err_detail,
            )
        else:
            with open(sol_path, "w", encoding="utf-8") as f:
                f.write(sol_code)

            hidden_res = run_hidden_tests(
                task_id=task_id,
                entry_point=entry_point,
                solution_path=sol_path,
                memory_mb=memory_mb,
                timeout_sec=timeout_sec,
            )
            if hidden_res.passed:
                termination_stage = "accepted_pass"
            else:
                termination_stage = "hidden_test_failed"
                err_detail = hidden_res.error or "Hidden assertions failed"
    except Exception as e:
        is_timeout = "timeout" in str(e).lower() or "timed out" in str(e).lower()
        is_infra_failure = is_timeout or ("http error" in str(e).lower())
        termination_stage = "generator_timeout" if is_timeout else "infra_failure"
        err_detail = f"GENERATOR_ERROR: {e}"
        hidden_res = HiddenTestResult(
            passed=False,
            total_assertions=len(HIDDEN_TESTS.get(task_id, [])),
            passed_assertions=0,
            error=err_detail,
        )

    wall_time = time.monotonic() - start_time

    # Measure RAM after
    host_ram_delta: float | None = None
    if ram_before is not None:
        try:
            ram_after = telem.get_system_snapshot().get("avail_ram_mb")
            if ram_after is not None:
                host_ram_delta = round(abs(ram_before - ram_after), 2)
        except Exception:
            host_ram_delta = None

    shutil.rmtree(temp_out, ignore_errors=True)
    digest = query_model_digest(model_name)

    passed = hidden_res.passed
    err_type_val = None
    if not passed:
        if ast_violations:
            err_type_val = "AST_SAFETY_VIOLATION"
        elif "GENERATOR_ERROR" in str(err_detail or ""):
            err_type_val = "GENERATOR_ERROR"
        else:
            err_type_val = "HIDDEN_TEST_FAILED"

    return EvalRecord(
        task_id=task_id,
        task_name=task_name,
        entry_point=entry_point,
        repeat_idx=repeat_idx,
        arm=arm,
        model=model_name,
        model_digest=digest,
        temperature=temperature,
        seed=seed,
        exit_code=0 if passed else 1,
        pai_verdict="PASS" if passed else "FAIL",
        pass_at_1_zero_shot=passed,
        pass_at_1_repair3=passed,
        total_repairs=0,
        iterations=1,
        hidden_test_result=hidden_res,
        is_false_accept=False,
        is_false_reject=False,
        wall_time_sec=wall_time,
        host_ram_delta_mb=host_ram_delta,
        staged_solution_path=None,
        error_detail=err_detail,
        termination_stage=termination_stage,
        is_infra_failure=is_infra_failure,
        generated_test_hash=None,
        generated_test_preview=None,
        stub_probe_failure=None,
        ast_violations=ast_violations,
        candidate_solution=sol_code,
        generated_test_code=None,
        error_type=err_type_val,
        failing_stub=None,
        gate="passed" if passed else "failed",
    )


_GATE_SCOPE_NOTE = (
    "Candidate passed model-written tests and specification examples in sandbox "
    "(not formal verification; 2/62 benchmark mutants accepted across tuning+holdout)."
)


def _compute_group_metrics(
    records: list[EvalRecord], arm: str, model: str
) -> dict[str, Any]:
    """Computes aggregated evaluation metrics for a single (arm, model) group."""
    tasks = sorted(list({r.task_id for r in records}))
    repeats = sorted(list({r.repeat_idx for r in records}))
    num_tasks = len(tasks)
    num_repeats = len(repeats)

    per_repeat_stats = []
    for r_idx in repeats:
        r_recs = [r for r in records if r.repeat_idx == r_idx]
        total_r = len(r_recs)
        zshot_count = sum(1 for r in r_recs if r.pass_at_1_zero_shot)
        rep3_count = sum(1 for r in r_recs if r.pass_at_1_repair3)
        gate_passed_count = sum(
            1 for r in r_recs if r.gate == "passed" or r.pass_at_1_repair3
        )
        unverified_staged_count = sum(1 for r in r_recs if r.unverified_staged)
        unverified_hidden_pass_count = sum(
            1 for r in r_recs if r.unverified_staged and r.hidden_test_result.passed
        )
        fa_count = sum(1 for r in r_recs if r.is_false_accept)
        fr_count = sum(1 for r in r_recs if r.is_false_reject)
        hidden_pass_count = sum(1 for r in r_recs if r.hidden_test_result.passed)
        infra_count = sum(1 for r in r_recs if r.is_infra_failure)
        pre_sol_count = sum(
            1 for r in r_recs if (r.termination_stage or "").startswith("pre_solution_")
        )

        per_repeat_stats.append(
            {
                "repeat_idx": r_idx,
                "total_tasks": total_r,
                "gate_passed_count": gate_passed_count,
                "unverified_staged_count": unverified_staged_count,
                "unverified_hidden_pass_count": unverified_hidden_pass_count,
                "pass_at_1_zero_shot_count": zshot_count,
                "pass_at_1_zero_shot_rate": round(zshot_count / total_r, 4)
                if total_r
                else 0.0,
                "pass_at_1_repair3_count": rep3_count,
                "pass_at_1_repair3_rate": round(rep3_count / total_r, 4)
                if total_r
                else 0.0,
                "hidden_pass_count": hidden_pass_count,
                "hidden_pass_rate": round(hidden_pass_count / total_r, 4)
                if total_r
                else 0.0,
                "false_accept_count": fa_count,
                "false_accept_rate": round(fa_count / total_r, 4) if total_r else 0.0,
                "false_reject_count": fr_count,
                "false_reject_rate": round(fr_count / total_r, 4) if total_r else 0.0,
                "infra_failures_count": infra_count,
                "infra_failures_rate": round(infra_count / total_r, 4)
                if total_r
                else 0.0,
                "pre_solution_rejections_count": pre_sol_count,
                "pre_solution_rejections_rate": round(pre_sol_count / total_r, 4)
                if total_r
                else 0.0,
            }
        )

    # Across-repeats task flips (only valid within same arm/model group)
    flips_by_task = {}
    total_flips = 0
    for tid in tasks:
        tid_recs = sorted(
            [r for r in records if r.task_id == tid], key=lambda x: x.repeat_idx
        )
        statuses = [r.pass_at_1_repair3 for r in tid_recs]
        has_flip = len(set(statuses)) > 1
        flips_by_task[tid] = {
            "statuses": statuses,
            "flipped": has_flip,
        }
        if has_flip:
            total_flips += 1

    total_records = len(records)
    total_gate_passed = sum(
        1 for r in records if r.gate == "passed" or r.pass_at_1_repair3
    )
    total_unverified_staged = sum(1 for r in records if r.unverified_staged)
    total_unverified_hidden_pass = sum(
        1 for r in records if r.unverified_staged and r.hidden_test_result.passed
    )
    total_infra = sum(1 for r in records if r.is_infra_failure)
    total_pre_sol = sum(
        1 for r in records if (r.termination_stage or "").startswith("pre_solution_")
    )
    stages_breakdown: dict[str, int] = {}
    for r in records:
        stage = r.termination_stage or "unknown"
        stages_breakdown[stage] = stages_breakdown.get(stage, 0) + 1

    mean_zshot = (
        sum(s["pass_at_1_zero_shot_rate"] for s in per_repeat_stats)
        / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )
    mean_rep3 = (
        sum(s["pass_at_1_repair3_rate"] for s in per_repeat_stats)
        / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )
    mean_fa = (
        sum(s["false_accept_rate"] for s in per_repeat_stats) / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )
    mean_fr = (
        sum(s["false_reject_rate"] for s in per_repeat_stats) / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )
    (
        sum(s["infra_failures_rate"] for s in per_repeat_stats) / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )
    (
        sum(s["pre_solution_rejections_rate"] for s in per_repeat_stats)
        / len(per_repeat_stats)
        if per_repeat_stats
        else 0.0
    )

    return {
        "arm": arm,
        "model": model,
        "num_tasks": num_tasks,
        "num_repeats": num_repeats,
        "total_runs": total_records,
        "gate_passed_count": total_gate_passed,
        "gate_scope_note": _GATE_SCOPE_NOTE,
        "unverified_staged_count": total_unverified_staged,
        "unverified_hidden_pass_count": total_unverified_hidden_pass,
        "mean_pass_at_1_zero_shot": round(mean_zshot, 4),
        "mean_pass_at_1_repair3": round(mean_rep3, 4),
        "mean_false_accept_rate": round(mean_fa, 4),
        "mean_false_reject_rate": round(mean_fr, 4),
        "total_infra_failures": total_infra,
        "infra_failure_rate": round(total_infra / total_records, 4)
        if total_records
        else 0.0,
        "pre_solution_rejection_count": total_pre_sol,
        "pre_solution_rejection_rate": round(total_pre_sol / total_records, 4)
        if total_records
        else 0.0,
        "termination_stages_breakdown": stages_breakdown,
        "total_flipping_tasks": total_flips,
        "flipping_task_ids": [t for t, v in flips_by_task.items() if v["flipped"]],
        "per_repeat_breakdown": per_repeat_stats,
        "task_flip_details": flips_by_task,
        "significance_disclaimer": "N=20 sample size is descriptive; no claims of statistical significance are made (ADR-011).",
    }


def compute_eval_metrics(records: list[EvalRecord]) -> dict[str, Any]:
    """
    Computes summary metrics, per-repeat statistics, flips, and rates across evaluation records.
    Strictly groups records by (arm, model) to prevent flip calculation corruption across mixed runs.
    """
    if not records:
        return {"error": "No records provided"}

    grouped: dict[tuple[str, str], list[EvalRecord]] = {}
    for r in records:
        key = (r.arm, r.model)
        grouped.setdefault(key, []).append(r)

    group_results = {}
    for (arm, model), group_recs in grouped.items():
        key_name = f"{arm}/{model}"
        group_results[key_name] = _compute_group_metrics(group_recs, arm, model)

    if len(group_results) == 1:
        return list(group_results.values())[0]

    return {
        "is_mixed": True,
        "total_groups": len(group_results),
        "groups": group_results,
        "significance_disclaimer": "N=20 sample size is descriptive; no claims of statistical significance are made (ADR-011).",
    }


def compute_eval_metrics_from_jsonl(jsonl_path: str) -> dict[str, Any]:
    """Reads raw JSONL run records and computes aggregated metrics grouped by (arm, model)."""
    records = []
    with open(jsonl_path, encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                continue
            data = json.loads(line)
            h_data = data.get("hidden_test_result", {})
            h_res = HiddenTestResult(
                passed=h_data.get("passed", False),
                total_assertions=h_data.get("total_assertions", 0),
                passed_assertions=h_data.get("passed_assertions", 0),
                error=h_data.get("error"),
            )

            err_detail = data.get("error_detail")
            err_d = str(err_detail or "")
            is_infra = bool(data.get("is_infra_failure", False))
            if not is_infra and (
                "timed out" in err_d.lower() or "timeout" in err_d.lower()
            ):
                is_infra = True

            term_stage = data.get("termination_stage")
            if not term_stage:
                if data.get("pai_verdict") == "PASS":
                    term_stage = "accepted_pass"
                elif is_infra:
                    term_stage = "generator_timeout"
                elif "STUB_PROBE_FAILED" in err_d:
                    term_stage = "pre_solution_stub_probe"
                elif "AST_SAFETY_VIOLATION" in err_d:
                    term_stage = "pre_solution_ast_violation"
                elif "TEST_SUITE_INVALID" in err_d:
                    term_stage = "pre_solution_test_invalid"
                elif "repair loop exhausted" in err_d.lower():
                    term_stage = "repair_exhausted"
                else:
                    term_stage = "failed"

            raw_gate = data.get("gate")
            if raw_gate not in ("passed", "failed"):
                raw_gate = "passed" if (data.get("pai_verdict") == "PASS") else "failed"

            rec = EvalRecord(
                task_id=data["task_id"],
                task_name=data.get("task_name", data["task_id"]),
                entry_point=data.get("entry_point", data["task_id"]),
                repeat_idx=int(data["repeat_idx"]),
                arm=data.get("arm", "english"),
                model=data.get("model", "unknown"),
                model_digest=data.get("model_digest"),
                temperature=float(data["temperature"])
                if data.get("temperature") is not None
                else None,
                seed=int(data["seed"]) if data.get("seed") is not None else None,
                exit_code=int(data["exit_code"]),
                pai_verdict=data.get("pai_verdict", "FAIL"),
                pass_at_1_zero_shot=bool(data.get("pass_at_1_zero_shot", False)),
                pass_at_1_repair3=bool(data.get("pass_at_1_repair3", False)),
                total_repairs=int(data.get("total_repairs", 0)),
                iterations=int(data.get("iterations", 1)),
                hidden_test_result=h_res,
                is_false_accept=bool(data.get("is_false_accept", False)),
                is_false_reject=bool(data.get("is_false_reject", False)),
                wall_time_sec=float(data.get("wall_time_sec", 0.0)),
                host_ram_delta_mb=float(data["host_ram_delta_mb"])
                if data.get("host_ram_delta_mb") is not None
                else None,
                staged_solution_path=data.get("staged_solution_path"),
                error_detail=err_detail,
                termination_stage=term_stage,
                is_infra_failure=is_infra,
                generated_test_hash=data.get("generated_test_hash"),
                generated_test_preview=data.get("generated_test_preview"),
                stub_probe_failure=data.get("stub_probe_failure"),
                ast_violations=data.get("ast_violations"),
                gate=raw_gate,
                unverified_staged=bool(data.get("unverified_staged", False)),
            )
            records.append(rec)
    return compute_eval_metrics(records)


def run_eval_suite(
    tasks_file: str,
    arm: str,
    model_name: str,
    repeats: int = 3,
    out_jsonl_path: str | None = None,
    timeout_sec: float = 10.0,
    memory_mb: float = 512.0,
    max_repairs: int = 3,
    model_timeout: float | None = None,
    gate_off: bool = False,
    temperature: float | None = 0.0,
    seed: int | None = 42,
    verbose: bool = True,
    allow_unverified: bool = False,
) -> tuple[list[EvalRecord], dict[str, Any]]:
    """
    Executes complete evaluation suite across N repeats and saves raw JSONL records.
    Verifies frozen dataset hashes at startup.
    Supports gated production pipeline or gate-off baseline arm.
    """
    find_project_root()
    # 1. Startup hash verification
    verify_eval_set_hashes()

    # 2. Load tasks
    with open(tasks_file, encoding="utf-8") as f:
        tasks = json.load(f)

    if repeats < 1:
        raise ValueError(f"repeats must be >= 1, got {repeats}")

    is_gate_off = gate_off or arm.startswith("gate_off")

    all_records: list[EvalRecord] = []

    jsonl_file = None
    if out_jsonl_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_jsonl_path)), exist_ok=True)
        jsonl_file = open(out_jsonl_path, "w", encoding="utf-8")

    try:
        for r_idx in range(1, repeats + 1):
            if verbose:
                mode_str = "gate-off baseline" if is_gate_off else "gated pipeline"
                _log.info(
                    "=== Starting Repeat %s / %s (arm: %s, mode: %s, model: %s) ===",
                    r_idx,
                    repeats,
                    arm,
                    mode_str,
                    model_name,
                )
            for t_idx, task in enumerate(tasks, 1):
                tid = task["id"]
                if verbose:
                    _log.info(
                        "  [%s/%s] Evaluating %s (%s)...",
                        t_idx,
                        len(tasks),
                        tid,
                        task.get("name"),
                    )
                if is_gate_off:
                    rec = run_single_task_evaluation_gate_off(
                        task=task,
                        arm=arm,
                        model_name=model_name,
                        repeat_idx=r_idx,
                        timeout_sec=timeout_sec,
                        memory_mb=memory_mb,
                        model_timeout=model_timeout,
                        temperature=temperature,
                        seed=seed,
                    )
                else:
                    rec = run_single_task_evaluation(
                        task=task,
                        arm=arm,
                        model_name=model_name,
                        repeat_idx=r_idx,
                        timeout_sec=timeout_sec,
                        memory_mb=memory_mb,
                        max_repairs=max_repairs,
                        model_timeout=model_timeout,
                        temperature=temperature,
                        seed=seed,
                        allow_unverified=allow_unverified,
                    )
                all_records.append(rec)
                if verbose:
                    _log.info(
                        " %s (hidden: %s, %.1fs)",
                        rec.pai_verdict,
                        "PASS" if rec.hidden_test_result.passed else "FAIL",
                        rec.wall_time_sec,
                    )

                if jsonl_file:
                    jsonl_file.write(json.dumps(rec.to_dict()) + "\n")
                    jsonl_file.flush()
    finally:
        if jsonl_file:
            jsonl_file.close()

    metrics = compute_eval_metrics(all_records)
    return all_records, metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PAI Evaluation Harness (M2b)")
    parser.add_argument(
        "--run-eval", action="store_true", help="Execute evaluation run"
    )
    parser.add_argument(
        "--tasks", type=str, default=None, help="Path to coding tasks JSON file"
    )
    parser.add_argument(
        "--arm",
        type=str,
        default="english",
        choices=["english", "singlish", "gate_off_english", "gate_off_singlish"],
        help="Arm name",
    )
    parser.add_argument(
        "--gate-off",
        action="store_true",
        help="Run gate-off baseline (direct solution generation without model self-tests)",
    )
    parser.add_argument(
        "--allow-unverified",
        action="store_true",
        help="Pass --allow-unverified to pai code and report gate-passed vs unverified separately",
    )
    parser.add_argument(
        "--model", type=str, default="qwen2.5-coder:7b", help="Candidate model name"
    )
    parser.add_argument(
        "--repeats", type=int, default=3, help="Number of repeats (default: 3)"
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Generation temperature (default: 0.0)",
    )
    parser.add_argument(
        "--seed", type=int, default=42, help="Generation seed (default: 42)"
    )
    parser.add_argument(
        "--model-timeout",
        type=float,
        default=None,
        help="Model generation HTTP request timeout in seconds",
    )
    parser.add_argument(
        "--out-jsonl", type=str, default=None, help="Output path for raw JSONL records"
    )
    parser.add_argument(
        "--compute-metrics",
        type=str,
        default=None,
        help="Recompute metrics from raw JSONL file",
    )
    parser.add_argument(
        "--json", action="store_true", help="Output metrics summary in JSON format"
    )

    args = parser.parse_args(argv)

    if args.compute_metrics:
        if not os.path.exists(args.compute_metrics):
            _log.error("Error: JSONL file not found: %s", args.compute_metrics)
            return 1
        metrics = compute_eval_metrics_from_jsonl(args.compute_metrics)
        print(json.dumps(metrics, indent=2))
        return 0

    if args.run_eval:
        root = find_project_root()
        is_singlish = args.arm in ("singlish", "gate_off_singlish")
        default_tasks = (
            os.path.join(root, "research", "eval_sets", "coding_tasks_singlish.json")
            if is_singlish
            else os.path.join(root, "research", "eval_sets", "coding_tasks.json")
        )
        tasks_path = args.tasks or default_tasks
        out_jsonl = args.out_jsonl or os.path.join(
            root,
            "docs",
            "evidence",
            f"m2b_eval_runs_{args.arm}_{int(time.time())}.jsonl",
        )

        try:
            records, metrics = run_eval_suite(
                tasks_file=tasks_path,
                arm=args.arm,
                model_name=args.model,
                repeats=args.repeats,
                out_jsonl_path=out_jsonl,
                model_timeout=args.model_timeout,
                gate_off=args.gate_off,
                temperature=args.temperature,
                seed=args.seed,
                allow_unverified=args.allow_unverified,
            )
        except EvalSetIntegrityError as e:
            _log.error("FATAL: Frozen eval set integrity failure: %s", e)
            return 1
        except Exception as e:
            _log.error("Error running evaluation suite: %s", e)
            return 1

        _log.info("\n%s", "=" * 60)
        _log.info(
            "EVALUATION COMPLETE (%s ARM, %s REPEATS)", args.arm.upper(), args.repeats
        )
        _log.info("Raw data recorded: %s", out_jsonl)
        _log.info("=" * 60)
        if args.json:
            print(json.dumps(metrics, indent=2))
        else:
            if metrics.get("is_mixed"):
                _log.info(
                    "Mixed evaluation results across %s groups.",
                    metrics["total_groups"],
                )
                for grp, m in metrics["groups"].items():
                    _log.info(
                        "  Group %s: pass@1 (repair<=3): %.1f%%, flips: %s",
                        grp,
                        m["mean_pass_at_1_repair3"] * 100,
                        m["total_flipping_tasks"],
                    )
            else:
                _log.info("Total tasks evaluated : %s", metrics["num_tasks"])
                _log.info("Total runs            : %s", metrics["total_runs"])
                _log.info(
                    "Gate passed           : %s / %s",
                    metrics.get("gate_passed_count", 0),
                    metrics["total_runs"],
                )
                _log.info(
                    "Gate scope note       : %s", metrics.get("gate_scope_note", "")
                )
                _log.info(
                    "Unverified staged     : %s / %s (hidden pass: %s)",
                    metrics.get("unverified_staged_count", 0),
                    metrics["total_runs"],
                    metrics.get("unverified_hidden_pass_count", 0),
                )
                _log.info(
                    "pass@1 (zero-shot)    : %.1f%%",
                    metrics["mean_pass_at_1_zero_shot"] * 100,
                )
                _log.info(
                    "pass@1 (repair<=3)    : %.1f%%",
                    metrics["mean_pass_at_1_repair3"] * 100,
                )
                _log.info(
                    "False-accept rate     : %.1f%%",
                    metrics["mean_false_accept_rate"] * 100,
                )
                _log.info(
                    "False-reject rate     : %.1f%%",
                    metrics["mean_false_reject_rate"] * 100,
                )
                _log.info(
                    "Infra failure rate    : %.1f%% (%s runs)",
                    metrics.get("infra_failure_rate", 0.0) * 100,
                    metrics.get("total_infra_failures", 0),
                )
                _log.info(
                    "Pre-solution rejects  : %.1f%% (%s runs)",
                    metrics.get("pre_solution_rejection_rate", 0.0) * 100,
                    metrics.get("pre_solution_rejection_count", 0),
                )
                _log.info("Flipping tasks count  : %s", metrics["total_flipping_tasks"])
                _log.info(
                    "Significance note     : %s", metrics["significance_disclaimer"]
                )
        return 0

    parser.print_help()
    return 1


@dataclasses.dataclass
class CandidateEvalSpec:
    """Content-addressed response/agent candidate specification (ECC harness_eval pattern)."""

    config: dict[str, Any]
    trace_refs: list[str] = dataclasses.field(default_factory=list)
    evidence_refs: list[str] = dataclasses.field(default_factory=list)
    candidate_id: str = ""

    def __post_init__(self) -> None:
        normalized_cfg = json.dumps(self.config, sort_keys=True, separators=(",", ":"))
        normalized_traces = sorted(
            str(t).strip() for t in self.trace_refs if str(t).strip()
        )
        normalized_ev = sorted(
            str(e).strip() for e in self.evidence_refs if str(e).strip()
        )
        self.trace_refs = normalized_traces
        self.evidence_refs = normalized_ev
        payload = json.dumps(
            {
                "config": json.loads(normalized_cfg),
                "trace_refs": normalized_traces,
                "evidence_refs": normalized_ev,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        self.candidate_id = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def evaluate_response_benchmark(
    tasks: list[dict[str, Any]],
    runner_fn: Any,
    seeds: tuple[int, ...] = (42, 43, 44),
) -> dict[str, Any]:
    """Runs multi-seed response quality + latency evaluation across agent/chat benchmarks."""
    if not tasks or not seeds:
        return {
            "total_runs": 0,
            "passed_runs": 0,
            "pass_rate": 0.0,
            "avg_latency_ms": 0.0,
            "avg_tokens_est": 0.0,
            "consistency_rate": 0.0,
            "results": [],
        }

    records: list[dict[str, Any]] = []
    task_passes: dict[str, list[bool]] = {}
    for task in tasks:
        tid = str(task.get("id") or task.get("name") or len(task_passes))
        task_passes[tid] = []
        for seed in seeds:
            t0 = time.monotonic()
            ok = False
            reply = ""
            err = ""
            try:
                out = runner_fn(task, seed)
                if isinstance(out, dict):
                    reply = str(out.get("response") or "")
                    ok = bool(out.get("passed", False))
                elif isinstance(out, tuple) and len(out) >= 2:
                    ok, reply = bool(out[0]), str(out[1] or "")
                else:
                    reply = str(out or "")
                    ok = bool(reply.strip())
            except Exception as exc:
                err = str(exc)
            dt_ms = round((time.monotonic() - t0) * 1000.0, 2)
            # Check optional expected substring / forbidden substring assertions in task definition
            if ok and task.get("expected_substrings"):
                low_r = reply.lower()
                ok = all(str(s).lower() in low_r for s in task["expected_substrings"])
            if ok and task.get("forbidden_substrings"):
                low_r = reply.lower()
                ok = not any(
                    str(s).lower() in low_r for s in task["forbidden_substrings"]
                )

            tok_est = max(1, (len(reply) + 3) // 4) if reply else 0
            task_passes[tid].append(ok)
            records.append(
                {
                    "task_id": tid,
                    "seed": seed,
                    "passed": ok,
                    "latency_ms": dt_ms,
                    "tokens_est": tok_est,
                    "error": err,
                }
            )

    total = len(records)
    passed = sum(1 for r in records if r["passed"])
    consistent_tasks = sum(1 for vals in task_passes.values() if vals and all(vals))
    return {
        "total_runs": total,
        "passed_runs": passed,
        "pass_rate": round(passed / max(1, total), 4),
        "avg_latency_ms": round(
            sum(r["latency_ms"] for r in records) / max(1, total), 2
        ),
        "avg_tokens_est": round(
            sum(r["tokens_est"] for r in records) / max(1, total), 1
        ),
        "consistency_rate": round(consistent_tasks / max(1, len(task_passes)), 4),
        "results": records,
    }


def check_candidate_promotion_gate(
    candidate_metrics: dict[str, Any],
    baseline_metrics: dict[str, Any],
    min_pass_rate: float = 0.80,
    max_latency_ratio: float = 1.25,
) -> tuple[bool, str]:
    """Fail-closed gate rejecting agent/prompt changes that regress accuracy or blow latency."""
    cand_pass = float(candidate_metrics.get("pass_rate", 0.0) or 0.0)
    base_pass = float(baseline_metrics.get("pass_rate", 0.0) or 0.0)
    cand_lat = float(candidate_metrics.get("avg_latency_ms", 0.0) or 0.0)
    base_lat = float(baseline_metrics.get("avg_latency_ms", 0.0) or 0.0)

    if int(candidate_metrics.get("total_runs", 0) or 0) <= 0:
        return False, "REJECTED: Candidate has zero evaluation runs."
    if cand_pass < min_pass_rate:
        return (
            False,
            f"REJECTED: Candidate pass_rate {cand_pass:.2f} below floor {min_pass_rate:.2f}.",
        )
    if cand_pass + 1e-6 < base_pass - 0.02:
        return (
            False,
            f"REJECTED: Candidate pass_rate {cand_pass:.2f} regressed below baseline {base_pass:.2f}.",
        )
    if base_lat > 0 and cand_lat > base_lat * max_latency_ratio:
        return False, (
            f"REJECTED: Candidate avg_latency_ms {cand_lat:.1f}ms exceeded "
            f"{max_latency_ratio:.2f}x baseline ({base_lat:.1f}ms)."
        )
    return True, (
        f"PROMOTED: pass_rate={cand_pass:.2f} (baseline={base_pass:.2f}), "
        f"avg_latency_ms={cand_lat:.1f}, consistency={candidate_metrics.get('consistency_rate', 0.0):.2f}."
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
