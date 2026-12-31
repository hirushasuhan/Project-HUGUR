"""
Personal Agentic AI - Rust Core Integration Bridge (Slice 3).

Stateless IPC JSON bridge between Python and pai-core binary.
Flags:
- HUGUR_USE_RUST_CORE / PAI_USE_RUST_CORE: os.environ flag ("1" by default, "0" to disable).
- HUGUR_REQUIRE_RUST_CORE / PAI_REQUIRE_RUST_CORE: os.environ flag ("0" by default, "1" to fail closed when the binary is missing or fails handshake).
- HUGUR_RUST_FALLBACK_PYTHON / PAI_RUST_FALLBACK_PYTHON: os.environ kill-switch ("0" by default, "1" to force pure Python reference mode).
- HUGUR_SHADOW_COMPARE / PAI_SHADOW_COMPARE: shadow differential comparison flag ("1" by default).
When disabled (or in default-on mode when the binary is missing and strict flags are unset),
pure Python reference implementations are used.
When enabled, calls Rust hugur-core / pai-core --bridge via JSON-in/JSON-out over stdin/stdout,
re-parses every statement with ast.parse, defensively re-validates all shapes,
and runs in shadow mode comparing with Python reference to refuse on differential mismatch.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import logging
import os
import subprocess  # noqa: F401  # compatibility surface for differential tests
from collections.abc import Iterator
from typing import Any

from research._bridge_pkg import (
    telemetry as _br_telemetry,
)
from research._bridge_pkg import (
    worker as _br_worker,
)
from research._bridge_pkg.telemetry import (
    _CURRENT_TELEMETRY_DRIVER as _CURRENT_TELEMETRY_DRIVER,
)
from research._bridge_pkg.telemetry import (
    _CURRENT_TELEMETRY_SOURCE as _CURRENT_TELEMETRY_SOURCE,
)
from research._bridge_pkg.telemetry import (
    _DISCREPANCY_LOG_PATH_CACHE as _DISCREPANCY_LOG_PATH_CACHE,
)
from research._bridge_pkg.telemetry import (
    _LOG_WRITE_FAILURES_COUNT as _LOG_WRITE_FAILURES_COUNT,
)
from research._bridge_pkg.telemetry import (
    _SHADOW_COMPARISONS_COUNT as _SHADOW_COMPARISONS_COUNT,
)
from research._bridge_pkg.telemetry import (
    _SHADOW_DISCREPANCIES as _SHADOW_DISCREPANCIES,
)
from research._bridge_pkg.telemetry import (
    REQUIRED_CLI_OP_QUOTAS as REQUIRED_CLI_OP_QUOTAS,
)
from research._bridge_pkg.telemetry import (
    REQUIRED_DISTINCT_CLI_INPUTS as REQUIRED_DISTINCT_CLI_INPUTS,
)
from research._bridge_pkg.telemetry import (
    REQUIRED_DISTINCT_INPUTS as REQUIRED_DISTINCT_INPUTS,
)
from research._bridge_pkg.telemetry import (
    REQUIRED_TOTAL_CLI_COMPARISONS as REQUIRED_TOTAL_CLI_COMPARISONS,
)
from research._bridge_pkg.telemetry import (
    REQUIRED_WINDOW_SECONDS as REQUIRED_WINDOW_SECONDS,
)
from research._bridge_pkg.telemetry import (
    _format_iso as _format_iso,
)
from research._bridge_pkg.telemetry import (
    _get_discrepancy_log_path as _get_discrepancy_log_path,
)
from research._bridge_pkg.telemetry import (
    _get_write_failure_marker_paths as _get_write_failure_marker_paths,
)
from research._bridge_pkg.telemetry import (
    _invalidate_discrepancy_log_path_cache as _invalidate_discrepancy_log_path_cache,
)
from research._bridge_pkg.telemetry import (
    _record_durable_write_failure as _record_durable_write_failure,
)
from research._bridge_pkg.telemetry import (
    archive_shadow_log as archive_shadow_log,
)
from research._bridge_pkg.telemetry import (
    clear_shadow_log as clear_shadow_log,
)
from research._bridge_pkg.telemetry import (
    get_shadow_discrepancies as get_shadow_discrepancies,
)
from research._bridge_pkg.telemetry import (
    get_shadow_discrepancy_count as get_shadow_discrepancy_count,
)
from research._bridge_pkg.telemetry import (
    get_shadow_stats as get_shadow_stats,
)
from research._bridge_pkg.telemetry import (
    get_shadow_telemetry_summary as get_shadow_telemetry_summary,
)
from research._bridge_pkg.telemetry import (
    get_telemetry_source as get_telemetry_source,
)
from research._bridge_pkg.telemetry import (
    is_telemetry_driver as is_telemetry_driver,
)
from research._bridge_pkg.telemetry import (
    record_shadow_comparison as record_shadow_comparison,
)
from research._bridge_pkg.telemetry import (
    record_shadow_discrepancy as record_shadow_discrepancy,
)
from research._bridge_pkg.telemetry import (
    reset_discrepancy_warning as reset_discrepancy_warning,
)
from research._bridge_pkg.telemetry import (
    reset_shadow_discrepancies as reset_shadow_discrepancies,
)
from research._bridge_pkg.telemetry import (
    set_telemetry_driver as set_telemetry_driver,
)
from research._bridge_pkg.telemetry import (
    set_telemetry_source as set_telemetry_source,
)
from research._bridge_pkg.worker import (
    _BRIDGE_WORKER as _BRIDGE_WORKER,
)
from research._bridge_pkg.worker import (
    _CORE_BIN_CACHE as _CORE_BIN_CACHE,
)
from research._bridge_pkg.worker import (
    _CORE_BIN_HASH_CACHE as _CORE_BIN_HASH_CACHE,
)
from research._bridge_pkg.worker import (
    _CORE_BIN_NOT_FOUND as _CORE_BIN_NOT_FOUND,
)
from research._bridge_pkg.worker import (
    MAX_REQUEST_BYTES as MAX_REQUEST_BYTES,
)
from research._bridge_pkg.worker import (
    BridgeProtocolError as BridgeProtocolError,
)
from research._bridge_pkg.worker import (
    CoreBridgeUnavailableError as CoreBridgeUnavailableError,
)
from research._bridge_pkg.worker import (
    _BridgeWorker as _BridgeWorker,
)
from research._bridge_pkg.worker import (
    _get_native_ext as _get_native_ext,
)
from research._bridge_pkg.worker import (
    _get_or_compute_binary_hash as _get_or_compute_binary_hash,
)
from research._bridge_pkg.worker import (
    _pai_core_ext as _pai_core_ext,
)
from research._bridge_pkg.worker import (
    _parse_bridge_response as _parse_bridge_response,
)
from research._bridge_pkg.worker import (
    _shutdown_bridge_worker as _shutdown_bridge_worker,
)
from research._bridge_pkg.worker import (
    _verify_pinned_binary_hash as _verify_pinned_binary_hash,
)
from research._bridge_pkg.worker import (
    check_handshake as check_handshake,
)
from research._bridge_pkg.worker import (
    compute_repo_vectors_hash as compute_repo_vectors_hash,
)
from research._bridge_pkg.worker import (
    find_core_binary as find_core_binary,
)
from research._bridge_pkg.worker import (
    get_bridge_worker_pid as get_bridge_worker_pid,
)
from research._bridge_pkg.worker import (
    get_core_binary_hash as get_core_binary_hash,
)
from research._bridge_pkg.worker import (
    reset_core_binary_cache as reset_core_binary_cache,
)
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._verify_loop_pkg.contracts import (
    extract_example_assertions as py_extract_example_assertions,
)
from research._verify_loop_pkg.contracts import (
    verify_verdict_frame as py_verify_verdict_frame,
)
from research.ingest import (
    DEFAULT_JUNK_DIR_PATTERNS,
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_FILE_COUNT,
    DEFAULT_MAX_FILE_SIZE,
    DEFAULT_MAX_LINE_LENGTH,
    DEFAULT_MAX_REJECTIONS_PER_REASON,
    DEFAULT_MAX_TOTAL_BYTES,
    DEFAULT_MAX_TOTAL_REJECTIONS,
    DEFAULT_SECRET_DENY_PATTERNS,
    IngestedItem,
    IngestionRejection,
    IngestionReport,
    _has_lone_surrogates,
    _is_invalid_filename,
    assemble_untrusted_context,  # noqa: F401
    format_untrusted_context,  # noqa: F401
    generate_envelope_nonce,  # noqa: F401
)
from research.ingest import (
    defang_envelope_markers as py_defang_envelope_markers,
)
from research.ingest import (
    get_ingest_limits as py_get_ingest_limits,
)
from research.ingest import (
    ingest_file as py_ingest_file,
)
from research.ingest import (
    ingest_folder as py_ingest_folder,
)
from research.ingest import (
    is_junk_dir as py_is_junk_dir,
)
from research.ingest import (
    is_secret_file as py_is_secret_file,
)
from research.ingest import (
    sanitize_header as py_sanitize_header,
)
from research.ingest import (
    sanitize_terminal_output as py_sanitize_terminal_output,
)
from research.ingest import (
    sanitize_text_content as py_sanitize_text_content,
)
from research.ingest import (
    scan_secret_content as py_scan_secret_content,
)
from research.ingest import (
    wrap_untrusted_envelope as py_wrap_untrusted_envelope,
)
from research.value_codec import (
    CodecError,
)
from research.value_codec import (
    decode_envelope_json as py_decode_envelope_json,
)
from research.value_codec import (
    decode_value as py_decode_value,
)

logger = logging.getLogger("pai.core_bridge")


def _env_first(primary: str, legacy: str, default: str | None = None) -> str | None:
    val = os.environ.get(primary)
    if val is not None and val != "":
        return val
    val = os.environ.get(legacy)
    if val is not None and val != "":
        return val
    return default


PAI_USE_RUST_CORE = (
    _env_first("HUGUR_USE_RUST_CORE", "PAI_USE_RUST_CORE", "1") or "1"
).lower() in ("1", "true", "yes")
PAI_RUST_FALLBACK_PYTHON = (
    _env_first("HUGUR_RUST_FALLBACK_PYTHON", "PAI_RUST_FALLBACK_PYTHON", "0") or "0"
).lower() in ("1", "true", "yes")
PAI_SHADOW_COMPARE = (
    _env_first("HUGUR_SHADOW_COMPARE", "PAI_SHADOW_COMPARE", "1") or "1"
).lower() in ("1", "true", "yes")
HUGUR_USE_RUST_CORE = PAI_USE_RUST_CORE
HUGUR_RUST_FALLBACK_PYTHON = PAI_RUST_FALLBACK_PYTHON
HUGUR_SHADOW_COMPARE = PAI_SHADOW_COMPARE

_FALLBACK_WARNING_EMITTED = False

_BRIDGE_ATTR_NAMES: tuple[str, ...] = (
    "PAI_USE_RUST_CORE",
    "PAI_RUST_FALLBACK_PYTHON",
    "PAI_SHADOW_COMPARE",
    "HUGUR_USE_RUST_CORE",
    "HUGUR_RUST_FALLBACK_PYTHON",
    "HUGUR_SHADOW_COMPARE",
)

_BRIDGE_ENV_NAMES: tuple[str, ...] = (
    "PAI_USE_RUST_CORE",
    "HUGUR_USE_RUST_CORE",
    "PAI_RUST_FALLBACK_PYTHON",
    "HUGUR_RUST_FALLBACK_PYTHON",
    "PAI_SHADOW_COMPARE",
    "HUGUR_SHADOW_COMPARE",
    "PAI_REQUIRE_RUST_CORE",
    "HUGUR_REQUIRE_RUST_CORE",
)


@contextlib.contextmanager
def scoped_bridge_flags(
    *,
    use_rust_core: bool | None = None,
    fallback_python: bool | None = None,
    shadow_compare: bool | None = None,
    require_rust_core: bool | None = None,
) -> Iterator[None]:
    """
    Context manager that saves and restores bridge module flags
    (PAI_USE_RUST_CORE, PAI_RUST_FALLBACK_PYTHON, PAI_SHADOW_COMPARE,
    and their HUGUR_* aliases) along with their corresponding environment
    variables on exit.
    """
    global PAI_USE_RUST_CORE, PAI_RUST_FALLBACK_PYTHON, PAI_SHADOW_COMPARE
    global HUGUR_USE_RUST_CORE, HUGUR_RUST_FALLBACK_PYTHON, HUGUR_SHADOW_COMPARE

    saved_attrs = {name: globals()[name] for name in _BRIDGE_ATTR_NAMES}
    saved_env = {name: os.environ.get(name) for name in _BRIDGE_ENV_NAMES}
    try:
        if use_rust_core is not None:
            flag = bool(use_rust_core)
            PAI_USE_RUST_CORE = flag
            HUGUR_USE_RUST_CORE = flag
            os.environ["PAI_USE_RUST_CORE"] = "1" if flag else "0"
            os.environ.pop("HUGUR_USE_RUST_CORE", None)

        if fallback_python is not None:
            flag = bool(fallback_python)
            PAI_RUST_FALLBACK_PYTHON = flag
            HUGUR_RUST_FALLBACK_PYTHON = flag
            os.environ["PAI_RUST_FALLBACK_PYTHON"] = "1" if flag else "0"
            os.environ.pop("HUGUR_RUST_FALLBACK_PYTHON", None)

        if shadow_compare is not None:
            flag = bool(shadow_compare)
            PAI_SHADOW_COMPARE = flag
            HUGUR_SHADOW_COMPARE = flag
            os.environ["PAI_SHADOW_COMPARE"] = "1" if flag else "0"
            os.environ.pop("HUGUR_SHADOW_COMPARE", None)

        if require_rust_core is not None:
            if require_rust_core:
                os.environ["PAI_REQUIRE_RUST_CORE"] = "1"
                os.environ.pop("HUGUR_REQUIRE_RUST_CORE", None)
            else:
                os.environ.pop("PAI_REQUIRE_RUST_CORE", None)
                os.environ.pop("HUGUR_REQUIRE_RUST_CORE", None)

        yield
    finally:
        for name, val in saved_attrs.items():
            globals()[name] = val
        for name, val in saved_env.items():
            if val is not None:
                os.environ[name] = val
            else:
                os.environ.pop(name, None)


def reset_fallback_warning() -> None:
    """Resets the single-warning gate for graceful fallback logging."""
    global _FALLBACK_WARNING_EMITTED
    _FALLBACK_WARNING_EMITTED = False


def is_python_fallback_forced() -> bool:
    """Returns True if the 1-release fallback to Python is active via kill switch."""
    if PAI_RUST_FALLBACK_PYTHON or HUGUR_RUST_FALLBACK_PYTHON:
        return True
    env = os.environ
    if (
        "HUGUR_RUST_FALLBACK_PYTHON" not in env
        and "PAI_RUST_FALLBACK_PYTHON" not in env
    ):
        return False
    return (
        _env_first("HUGUR_RUST_FALLBACK_PYTHON", "PAI_RUST_FALLBACK_PYTHON", "0") or "0"
    ).lower() in ("1", "true", "yes")


def is_rust_core_required() -> bool:
    """Returns True if strict fail-closed Rust core execution is required via env."""
    return (
        _env_first("HUGUR_REQUIRE_RUST_CORE", "PAI_REQUIRE_RUST_CORE", "0") or "0"
    ).lower() in ("1", "true", "yes")


def is_core_binary_available() -> bool:
    """Checks whether a valid pai-core binary exists and passes handshake."""
    if _br_worker._CORE_BIN_NOT_FOUND:
        return False

    try:
        bin_path = find_core_binary()

        return bool(bin_path)

    except Exception:
        return False


def get_bridge_mode() -> str:
    """
    Returns the active bridge operational mode description using the same
    precedence as is_rust_core_enabled():
    - 'forced fallback (kill-switch)': PAI_RUST_FALLBACK_PYTHON active
    - 'required (fail-closed)': HUGUR_REQUIRE_RUST_CORE / PAI_REQUIRE_RUST_CORE active
    - 'explicitly-enabled': PAI_USE_RUST_CORE explicitly '1'/'true'/'yes' in env
    - 'explicitly-disabled': PAI_USE_RUST_CORE explicitly '0'/'false' in env or module flag False
    - 'default-on': binary exists and handshake succeeds by default
    - 'binary-missing fallback': defaulted to on, but binary missing/invalid
    """
    if is_python_fallback_forced():
        return "forced fallback (kill-switch)"

    if is_rust_core_required():
        return "required (fail-closed)"

    env_val = _env_first("HUGUR_USE_RUST_CORE", "PAI_USE_RUST_CORE")
    if env_val is not None:
        if env_val.lower() in ("1", "true", "yes"):
            return "explicitly-enabled"
        return "explicitly-disabled"

    if PAI_USE_RUST_CORE is False:
        return "explicitly-disabled"

    if is_core_binary_available():
        return "default-on"
    return "binary-missing fallback"


def is_rust_core_enabled() -> bool:
    """
    Returns True if Rust core should be used for execution.
    Precedence (consistent with get_bridge_mode()):
    1. If kill-switch HUGUR_RUST_FALLBACK_PYTHON / PAI_RUST_FALLBACK_PYTHON=1 is set -> False (pure Python).
    2. If HUGUR_REQUIRE_RUST_CORE / PAI_REQUIRE_RUST_CORE is '1'/'true'/'yes' in env -> True (strict fail-closed).
    3. If HUGUR_USE_RUST_CORE / PAI_USE_RUST_CORE is set in env -> True for '1'/'true'/'yes', else False.
    4. If PAI_USE_RUST_CORE module flag is False -> False (pure Python).
    5. If binary exists and passes handshake -> True (default-on).
    6. Otherwise -> False (graceful fallback to pure Python with single warning).
    """
    global _FALLBACK_WARNING_EMITTED
    if is_python_fallback_forced():
        return False

    if is_rust_core_required():
        return True

    env_val = _env_first("HUGUR_USE_RUST_CORE", "PAI_USE_RUST_CORE")
    if env_val is not None:
        return env_val.lower() in ("1", "true", "yes")

    if PAI_USE_RUST_CORE is False:
        return False

    if is_core_binary_available():
        return True

    if not _FALLBACK_WARNING_EMITTED:
        _FALLBACK_WARNING_EMITTED = True
        logger.warning(
            "hugur-core / pai-core binary not found or failed handshake; gracefully falling back to pure Python reference mode."
        )
    return False


def is_shadow_compare_enabled() -> bool:
    """Returns True if shadow comparison against the Python reference is enabled."""
    env = os.environ
    if "HUGUR_SHADOW_COMPARE" in env or "PAI_SHADOW_COMPARE" in env:
        env_val = _env_first("HUGUR_SHADOW_COMPARE", "PAI_SHADOW_COMPARE")
        if env_val is not None:
            return env_val.lower() in ("1", "true", "yes")
    return bool(PAI_SHADOW_COMPARE)


def _try_native_fast_path(
    ext: Any, op: str, kwargs: dict[str, Any]
) -> tuple[bool, Any]:
    """
    Dispatches lightweight policy primitives directly through zero-JSON C-ABI entrypoints
    when `kwargs` exactly match the strict schema. Any unknown/invalid kwargs fall through
    to `ext.bridge_call_json(...)` so serde's `deny_unknown_fields` and type errors remain exact.
    """
    n = len(kwargs)
    if op == "is_secret_file" and n == 1:
        p = kwargs.get("path")
        if type(p) is str:
            return True, ext.is_secret_file(p)
    elif op == "is_junk_dir" and n == 1:
        d = kwargs.get("dirname")
        if type(d) is str:
            return True, ext.is_junk_dir(d)
    elif op == "sanitize_header" and n == 1:
        h = kwargs.get("header")
        if type(h) is str:
            return True, ext.sanitize_header(h)
    elif op == "sanitize_terminal_output" and n == 1:
        t = kwargs.get("text")
        if type(t) is str:
            return True, ext.sanitize_terminal_output(t)
    elif op == "scan_secret_content" and n in (1, 2):
        t = kwargs.get("text")
        if type(t) is str:
            if n == 1:
                return True, ext.scan_secret_content(t, None)
            if "file_path" in kwargs:
                fp = kwargs["file_path"]
                if fp is None or type(fp) is str:
                    return True, ext.scan_secret_content(t, fp)
    elif op == "sanitize_text_content" and n in (1, 2):
        t = kwargs.get("text")
        if type(t) is str:
            if n == 1:
                return True, ext.sanitize_text_content(t, 4096)
            if "max_line_length" in kwargs:
                ml = kwargs["max_line_length"]
                if type(ml) is int and 1 <= ml <= 1_000_000:
                    return True, ext.sanitize_text_content(t, ml)
    elif op == "defang_envelope_markers" and n in (1, 2):
        t = kwargs.get("text")
        if type(t) is str:
            if n == 1:
                return True, ext.defang_envelope_markers(t, None)
            if "nonce" in kwargs:
                nc = kwargs["nonce"]
                if nc is None or type(nc) is str:
                    return True, ext.defang_envelope_markers(t, nc)
    elif op == "wrap_untrusted_envelope" and n in (2, 3):
        c = kwargs.get("content")
        nc = kwargs.get("nonce")
        if type(c) is str and type(nc) is str:
            if n == 2:
                return True, ext.wrap_untrusted_envelope(c, None, nc)
            if "header" in kwargs:
                hd = kwargs["header"]
                if hd is None or type(hd) is str:
                    return True, ext.wrap_untrusted_envelope(c, hd, nc)
    elif op == "verify_ed25519" and n == 3:
        pk = kwargs.get("public_key_hex")
        msg = kwargs.get("message_hex")
        sig = kwargs.get("signature_hex")
        if type(pk) is str and type(msg) is str and type(sig) is str:
            return True, ext.verify_ed25519_hex(pk, msg, sig)
    return False, None


def call_core_bridge(op: str, **kwargs: Any) -> Any:
    """
    Executes a single Rust policy request.
    Prefers the verified in-process native extension (`pai_core_ext`) when available,
    falling back to the persistent `hugur-core --bridge-stream` worker.
    Enforces 16 MiB payload size cap, strict shape validation, and fail-closed error propagation.
    """
    binary = find_core_binary()

    # Use in-process native extension when available and find_core_binary returned a real cached binary
    # (preserves subprocess fallback when tests mock find_core_binary to a dummy path).
    if binary == _br_worker._CORE_BIN_CACHE:
        ext = _get_native_ext(binary_path=binary)
        if ext is not None:
            handled, fast_res = _try_native_fast_path(ext, op, kwargs)
            if handled:
                return fast_res
            payload = {"op": op, **kwargs}
            try:
                req_json = json.dumps(payload, ensure_ascii=False)
                req_bytes = req_json.encode("utf-8")
            except Exception as exc:
                raise BridgeProtocolError(
                    f"Failed to serialize bridge payload: {exc}"
                ) from exc
            if len(req_bytes) > MAX_REQUEST_BYTES:
                raise ValueError(
                    f"Request payload size ({len(req_bytes)} bytes) exceeds maximum limit of 16 MiB"
                )
            try:
                raw_out = ext.bridge_call_json(req_bytes)
            except Exception as exc:
                raise BridgeProtocolError(
                    f"Native extension bridge call failed: {exc}"
                ) from exc
            if not raw_out:
                raise BridgeProtocolError(
                    f"pai-core native extension returned empty output for op '{op}'"
                )
            try:
                resp = json.loads(raw_out.decode("utf-8", errors="replace"))
            except Exception as exc:
                raise BridgeProtocolError(
                    f"pai-core native extension returned invalid JSON: {raw_out[:200]!r}"
                ) from exc
            return _parse_bridge_response(resp)

    payload = {"op": op, **kwargs}
    try:
        req_json = json.dumps(payload, ensure_ascii=False)
        req_bytes = req_json.encode("utf-8")
    except Exception as exc:
        raise BridgeProtocolError(f"Failed to serialize bridge payload: {exc}") from exc

    if len(req_bytes) > MAX_REQUEST_BYTES:
        raise ValueError(
            f"Request payload size ({len(req_bytes)} bytes) exceeds maximum limit of 16 MiB"
        )

    resp = _BRIDGE_WORKER.request(binary, req_bytes, op=op, timeout=10.0)
    return _parse_bridge_response(resp)


# ============================================================================
# Ingest Primitives (with Rust Bridge & Defensive Verification)
# ============================================================================


def is_secret_file(file_path: str) -> bool:
    if not is_rust_core_enabled():
        return py_is_secret_file(file_path)
    if _is_invalid_filename(file_path):
        return py_is_secret_file(file_path)
    res = call_core_bridge("is_secret_file", path=file_path)
    if not isinstance(res, bool):
        raise TypeError(
            f"is_secret_file expected bool from bridge, got {type(res).__name__}"
        )
    return res


def is_junk_dir(dirname: str) -> bool:
    if not is_rust_core_enabled():
        return py_is_junk_dir(dirname)
    if _is_invalid_filename(dirname):
        return py_is_junk_dir(dirname)
    res = call_core_bridge("is_junk_dir", dirname=dirname)
    if not isinstance(res, bool):
        raise TypeError(
            f"is_junk_dir expected bool from bridge, got {type(res).__name__}"
        )
    return res


def scan_secret_content(text: str, file_path: str | None = None) -> str | None:
    if not is_rust_core_enabled():
        return py_scan_secret_content(text, file_path=file_path)
    if _has_lone_surrogates(text) or (
        file_path is not None and _is_invalid_filename(file_path)
    ):
        return py_scan_secret_content(text, file_path=file_path)
    kwargs: dict[str, Any] = {"text": text}
    if file_path is not None:
        kwargs["file_path"] = file_path
    res = call_core_bridge("scan_secret_content", **kwargs)
    if res is not None and not isinstance(res, str):
        raise TypeError(
            f"scan_secret_content expected str or None, got {type(res).__name__}"
        )
    if is_shadow_compare_enabled():
        record_shadow_comparison("scan_secret_content")
        try:
            py_res = py_scan_secret_content(text, file_path=file_path)
            if py_res != res:
                record_shadow_discrepancy(
                    "scan_secret_content",
                    f"Python={py_res!r} vs Rust={res!r}",
                )
                # Stricter outcome wins: if either implementation detected a secret, report it
                return py_res if py_res is not None else res
        except Exception as exc:
            record_shadow_discrepancy(
                "scan_secret_content",
                f"Python shadow comparison exception: {exc}",
            )
    return res


def sanitize_terminal_output(text: str) -> str:
    if not is_rust_core_enabled():
        return py_sanitize_terminal_output(text)
    res = call_core_bridge("sanitize_terminal_output", text=text)
    if not isinstance(res, str):
        raise TypeError(
            f"sanitize_terminal_output expected str, got {type(res).__name__}"
        )
    return res


def sanitize_text_content(raw_utf8: str, max_line_length: int = 4096) -> str:
    if max_line_length <= 0 or max_line_length > 1_000_000:
        raise ValueError(
            f"max_line_length must be between 1 and 1000000, got {max_line_length}"
        )
    if not is_rust_core_enabled():
        return py_sanitize_text_content(
            raw_utf8.encode("utf-8"), max_line_length=max_line_length
        )
    res = call_core_bridge(
        "sanitize_text_content", text=raw_utf8, max_line_length=max_line_length
    )
    if not isinstance(res, str):
        raise TypeError(f"sanitize_text_content expected str, got {type(res).__name__}")
    return res


def sanitize_header(header: str) -> str:
    if not is_rust_core_enabled():
        return py_sanitize_header(header)
    res = call_core_bridge("sanitize_header", header=header)
    if not isinstance(res, str):
        raise TypeError(f"sanitize_header expected str, got {type(res).__name__}")
    return res


def defang_envelope_markers(text: str, nonce: str | None = None) -> str:
    if not is_rust_core_enabled():
        return py_defang_envelope_markers(text, nonce=nonce)
    kwargs: dict[str, Any] = {"text": text}
    if nonce is not None:
        kwargs["nonce"] = nonce
    res = call_core_bridge("defang_envelope_markers", **kwargs)
    if not isinstance(res, str):
        raise TypeError(
            f"defang_envelope_markers expected str, got {type(res).__name__}"
        )
    return res


def wrap_untrusted_envelope(
    content: str, header: str | None = None, nonce: str = ""
) -> str:
    if not is_rust_core_enabled():
        return py_wrap_untrusted_envelope(content, header=header, nonce=nonce)
    kwargs: dict[str, Any] = {"content": content, "nonce": nonce}
    if header is not None:
        kwargs["header"] = header
    res = call_core_bridge("wrap_untrusted_envelope", **kwargs)
    if not isinstance(res, str):
        raise TypeError(
            f"wrap_untrusted_envelope expected str, got {type(res).__name__}"
        )
    return res


def get_ingest_limits() -> dict[str, Any]:
    if not is_rust_core_enabled():
        return py_get_ingest_limits()
    res = call_core_bridge("get_ingest_limits")
    if not isinstance(res, dict):
        raise TypeError(f"get_ingest_limits expected dict, got {type(res).__name__}")
    return res


# ============================================================================
# Codec & Verify Loop Primitives (with Defensive Verification & Shadow Mode)
# ============================================================================


def decode_envelope_json(raw_json: str) -> Any:
    """
    Decodes a tagged envelope JSON string.
    When PAI_USE_RUST_CORE is active, delegates strict parsing and envelope validation
    to Rust, receiving a canonical tagged envelope, which is then defensively decoded
    to Python types using `py_decode_value`.
    """
    if not is_rust_core_enabled():
        return py_decode_envelope_json(raw_json)

    # Call Rust bridge
    envelope = call_core_bridge("decode_envelope_json", raw_json=raw_json)
    if not isinstance(envelope, dict):
        raise CodecError(
            f"Bridge returned non-dictionary envelope: {type(envelope).__name__}"
        )

    # Defensive decode in Python
    return py_decode_value(envelope)


def _validate_verdict_result_shape(res: Any) -> dict[str, Any]:
    """Validates the exact closed schema and value types of VerificationResult."""
    if not isinstance(res, dict):
        raise TypeError(f"verdict result must be a dict, got {type(res).__name__}")
    required_keys = {
        "passed",
        "status",
        "error_type",
        "discovered",
        "executed",
        "failed",
        "errors",
    }
    if set(res.keys()) != required_keys:
        raise ValueError(
            f"verdict result keys mismatch: expected {required_keys}, got {set(res.keys())}"
        )
    if not isinstance(res["passed"], bool):
        raise TypeError(f"'passed' must be bool, got {type(res['passed']).__name__}")
    if not isinstance(res["status"], str):
        raise TypeError(f"'status' must be str, got {type(res['status']).__name__}")
    if res["error_type"] is not None and not isinstance(res["error_type"], str):
        raise TypeError(
            f"'error_type' must be Optional[str], got {type(res['error_type']).__name__}"
        )
    for k in ("discovered", "executed", "failed", "errors"):
        if not isinstance(res[k], int) or isinstance(res[k], bool):
            raise TypeError(f"'{k}' must be int, got {type(res[k]).__name__}")
    return res


def verify_verdict_frame(
    comb_out: str,
    parent_nonce: str,
    parent_hmac_key: str,
    expected_test_ids: tuple[str, ...] = (),
    exit_code: int = 0,
    res_status: str = "ok",
    expected_test_hash: str | None = None,
) -> dict[str, Any]:
    """
    Verifies an authenticated verdict frame.
    When PAI_USE_RUST_CORE is active:
    - Runs in shadow mode comparing Rust bridge output directly with Python reference
    - Defensively validates the return dictionary shape
    - Logs and refuses (returns fail-closed INTEGRITY_VIOLATION) on any difference
    """
    if not is_rust_core_enabled():
        return py_verify_verdict_frame(
            comb_out=comb_out,
            parent_nonce=parent_nonce,
            parent_hmac_key=parent_hmac_key,
            expected_test_ids=expected_test_ids,
            exit_code=exit_code,
            res_status=res_status,
            expected_test_hash=expected_test_hash,
        )

    bridge_kwargs: dict[str, Any] = {
        "comb_out": comb_out,
        "parent_nonce": parent_nonce,
        "parent_hmac_key": parent_hmac_key,
        "expected_test_ids": list(expected_test_ids),
        "exit_code": exit_code,
        "res_status": res_status,
    }
    if expected_test_hash is not None:
        bridge_kwargs["expected_test_hash"] = expected_test_hash

    if not is_shadow_compare_enabled():
        raw_bridge_res = call_core_bridge("verify_verdict_frame", **bridge_kwargs)
        return _validate_verdict_result_shape(raw_bridge_res)

    py_res = py_verify_verdict_frame(
        comb_out=comb_out,
        parent_nonce=parent_nonce,
        parent_hmac_key=parent_hmac_key,
        expected_test_ids=expected_test_ids,
        exit_code=exit_code,
        res_status=res_status,
        expected_test_hash=expected_test_hash,
    )

    content_digest: str | None = None
    try:
        content_digest = hashlib.sha256(comb_out.encode("utf-8")).hexdigest()
    except Exception as exc:
        logger.warning("Failed to compute verify_verdict_frame content_digest: %s", exc)
    record_shadow_comparison("verify_verdict_frame", content_digest=content_digest)

    try:
        raw_bridge_res = call_core_bridge("verify_verdict_frame", **bridge_kwargs)
        bridge_res = _validate_verdict_result_shape(raw_bridge_res)
    except CoreBridgeUnavailableError:
        raise
    except Exception as exc:
        record_shadow_discrepancy(
            "verify_verdict_frame",
            f"Bridge invocation exception: {exc}",
            exception=type(exc).__name__,
        )
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "VerdictBridgeExecutionError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    if bridge_res != py_res:
        record_shadow_discrepancy(
            "verify_verdict_frame",
            f"Verdict mismatch between Python reference and Rust bridge: py={py_res!r} vs rust={bridge_res!r}",
            py_res=py_res,
            rust_res=bridge_res,
        )
        # Release N discrepancy policy: deny-wins on verification mismatch
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "VerdictDifferentialMismatchError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    return bridge_res


def extract_example_assertions(
    prompt: str, entry_point: str | None = None
) -> list[str]:
    """
    Extracts canonical assertions from example docstring section.
    When PAI_USE_RUST_CORE is active:
    - Runs in shadow mode comparing Rust bridge output against Python reference.
    - If pai-core binary is unavailable or fails handshake, raises CoreBridgeUnavailableError.
    - Re-parses every single returned statement from Rust with ast.parse.
    - Defensively validates that every statement is an assert or assignment.
    - If Rust differs from Python or bridge call throws, records the discrepancy and falls back to Python reference.
    """
    if not is_rust_core_enabled():
        return py_extract_example_assertions(prompt, entry_point=entry_point)

    kwargs: dict[str, Any] = {"prompt": prompt}
    if entry_point is not None:
        kwargs["entry_point"] = entry_point

    if not is_shadow_compare_enabled():
        raw_stmts = call_core_bridge("extract_example_assertions", **kwargs)
        if not isinstance(raw_stmts, list):
            return []
        verified_stmts: list[str] = []
        for s in raw_stmts:
            if not isinstance(s, str):
                continue
            try:
                tree = ast.parse(s)
                if len(tree.body) != 1:
                    continue
                stmt = tree.body[0]
                if not isinstance(stmt, (ast.Assert, ast.Assign)):
                    continue
                verified_stmts.append(s)
            except SyntaxError:
                continue
        if not any(s.startswith("assert ") for s in verified_stmts):
            return []
        return verified_stmts

    py_stmts = py_extract_example_assertions(prompt, entry_point=entry_point)
    record_shadow_comparison("extract_example_assertions")

    try:
        raw_stmts = call_core_bridge("extract_example_assertions", **kwargs)
    except CoreBridgeUnavailableError:
        raise
    except Exception as exc:
        record_shadow_discrepancy(
            "extract_example_assertions",
            f"Bridge invocation exception: {exc}",
            exception=type(exc).__name__,
        )
        return py_stmts

    if not isinstance(raw_stmts, list):
        record_shadow_discrepancy(
            "extract_example_assertions",
            f"Bridge returned non-list: {type(raw_stmts).__name__}",
        )
        return py_stmts

    verified_stmts = []
    for s in raw_stmts:
        if not isinstance(s, str):
            continue
        try:
            tree = ast.parse(s)
            if len(tree.body) != 1:
                continue
            stmt = tree.body[0]
            if not isinstance(stmt, (ast.Assert, ast.Assign)):
                continue
            verified_stmts.append(s)
        except SyntaxError:
            continue

    if not any(s.startswith("assert ") for s in verified_stmts):
        rust_final: list[str] = []
    else:
        rust_final = verified_stmts

    if rust_final != py_stmts:
        record_shadow_discrepancy(
            "extract_example_assertions",
            f"Example assertion mismatch: py={py_stmts!r} vs rust={rust_final!r}",
            py_stmts=py_stmts,
            rust_stmts=rust_final,
        )
        # Release N discrepancy policy: return authoritative Python reference on mismatch
        return py_stmts

    return rust_final


# ============================================================================
# Crypto & Updater Primitives (Slice 4)
# ============================================================================


def verify_ed25519(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """
    Verifies an Ed25519 signature over `message` with `public_key`.
    When PAI_USE_RUST_CORE is active (and fallback not forced), Rust core is authoritative.
    When PAI_SHADOW_COMPARE is active, shadow comparison against Python reference is performed.

    NOTE (Finding O): This bridge wrapper is maintained for vector conformance and differential
    testing; it is not called directly by product code during release updates. In production:
    - The Python path (`Updater.verify_release`) verifies signatures directly via `ed25519_ref`.
    - The Rust path (`Updater.verify_release` via bridge `verify_release`) verifies signatures
      internally inside the Rust core engine.
    """
    from research import ed25519_ref

    if not is_rust_core_enabled():
        return ed25519_ref.verify(public_key, message, signature)

    find_core_binary()

    try:
        rust_ver = call_core_bridge(
            "verify_ed25519",
            public_key_hex=public_key.hex(),
            message_hex=message.hex(),
            signature_hex=signature.hex(),
        )
    except (CoreBridgeUnavailableError, BridgeProtocolError):
        raise
    except Exception as exc:
        record_shadow_discrepancy(
            "verify_ed25519",
            f"Bridge invocation exception: {exc}",
            exception=type(exc).__name__,
        )
        raise BridgeProtocolError(f"Bridge invocation exception: {exc}") from exc

    if not isinstance(rust_ver, bool):
        record_shadow_discrepancy(
            "verify_ed25519",
            f"Bridge returned non-bool: {type(rust_ver).__name__}",
        )
        raise BridgeProtocolError(
            f"Bridge returned non-bool: {type(rust_ver).__name__}"
        )

    if is_shadow_compare_enabled():
        record_shadow_comparison("verify_ed25519")
        py_ver = ed25519_ref.verify(public_key, message, signature)
        if py_ver != rust_ver:
            record_shadow_discrepancy(
                "verify_ed25519",
                f"Ed25519 verification mismatch: py={py_ver} vs rust={rust_ver}",
                py_res=py_ver,
                rust_res=rust_ver,
            )
            # Release N discrepancy policy: deny-wins on verification mismatch
            return False

    return rust_ver


def verify_release(
    release_dir: str,
    trust_config_json: str,
    expected_product: str = "pai-core",
    check_rollback: bool = True,
    highest_seen_version: str | None = None,
) -> dict[str, Any]:
    """
    Verifies a release directory via pai-core bridge.
    Raises UpdateRejected on verification failure.
    """
    find_core_binary()
    return call_core_bridge(
        "verify_release",
        release_dir=os.path.abspath(release_dir),
        trust_root_json=trust_config_json,
        expected_product=expected_product,
        check_rollback=check_rollback,
        highest_seen_version=highest_seen_version,
    )


# ============================================================================
# Ingestion Primitives (Slice 5)
# ============================================================================


def ingest_file(
    file_path: str,
    root_path: str | None = None,
    max_file_size: int = DEFAULT_MAX_FILE_SIZE,
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH,
    deny_patterns: tuple[str, ...] = DEFAULT_SECRET_DENY_PATTERNS,
) -> tuple[IngestedItem | None, IngestionRejection | None]:
    """
    Safely ingests a single file.
    When PAI_USE_RUST_CORE is active (and fallback not forced), Rust core is authoritative.
    When PAI_SHADOW_COMPARE is active, shadow comparison against Python reference is performed.
    """
    if max_line_length <= 0 or max_line_length > 1_000_000:
        raise ValueError("max_line_length must be between 1 and 1000000")
    if max_file_size <= 0 or max_file_size > 100_000_000:
        raise ValueError("max_file_size must be between 1 and 100000000")

    if not is_rust_core_enabled():
        return py_ingest_file(
            file_path=file_path,
            root_path=root_path,
            max_file_size=max_file_size,
            max_line_length=max_line_length,
            deny_patterns=deny_patterns,
        )

    # Fast-path check for lone surrogates or unencodable paths that cannot cross the bridge.
    # Return Python reference fast-path rejection directly before bridge lookup.
    f_str = str(file_path)
    r_str = str(root_path) if root_path is not None else None
    if (
        _is_invalid_filename(f_str)
        or _is_invalid_filename(os.path.basename(f_str))
        or (r_str is not None and _is_invalid_filename(r_str))
    ):
        return py_ingest_file(
            file_path=file_path,
            root_path=root_path,
            max_file_size=max_file_size,
            max_line_length=max_line_length,
            deny_patterns=deny_patterns,
        )

    find_core_binary()

    bridge_kwargs: dict[str, Any] = {
        "file_path": f_str,
        "max_file_size": max_file_size,
        "max_line_length": max_line_length,
    }
    if root_path is not None:
        bridge_kwargs["root_path"] = root_path
    if deny_patterns != DEFAULT_SECRET_DENY_PATTERNS:
        bridge_kwargs["deny_patterns"] = list(deny_patterns)

    try:
        raw_res = call_core_bridge("ingest_file", **bridge_kwargs)
        raw_item = raw_res.get("item")
        raw_rej = raw_res.get("rejection")
        rust_item = IngestedItem(**raw_item) if raw_item else None
        rust_rej = IngestionRejection(**raw_rej) if raw_rej else None
    except (CoreBridgeUnavailableError, ValueError, BridgeProtocolError):
        raise
    except Exception as exc:
        record_shadow_discrepancy(
            "ingest_file",
            f"Bridge invocation exception: {exc}",
            exception=type(exc).__name__,
        )
        raise BridgeProtocolError(f"Bridge invocation exception: {exc}") from exc

    if is_shadow_compare_enabled():
        content_digest: str | None = None
        if (
            rust_item is not None
            and isinstance(rust_item.sha256, str)
            and rust_item.sha256
        ):
            content_digest = rust_item.sha256
        else:
            try:
                with open(file_path, "rb") as f_in:
                    content_digest = hashlib.sha256(f_in.read()).hexdigest()
            except Exception as exc:
                logger.warning(
                    "Failed to compute ingest_file content_digest for %s: %s",
                    file_path,
                    exc,
                )
        record_shadow_comparison("ingest_file", content_digest=content_digest)
        py_item, py_rej = py_ingest_file(
            file_path=file_path,
            root_path=root_path,
            max_file_size=max_file_size,
            max_line_length=max_line_length,
            deny_patterns=deny_patterns,
        )
        if (rust_item != py_item) or (rust_rej != py_rej):
            record_shadow_discrepancy(
                "ingest_file",
                f"Ingest file mismatch: py=({py_item!r}, {py_rej!r}) vs rust=({rust_item!r}, {rust_rej!r})",
                py_item=py_item.to_dict() if py_item else None,
                rust_item=rust_item.to_dict() if rust_item else None,
                py_rej=py_rej.to_dict() if py_rej else None,
                rust_rej=rust_rej.to_dict() if rust_rej else None,
            )
            # Stricter outcome: if either side rejected the file, return the rejection
            if py_rej is not None or rust_rej is not None:
                return None, (py_rej or rust_rej)
            # Otherwise return authoritative Python reference
            return py_item, py_rej

    return rust_item, rust_rej


def ingest_folder(
    folder_path: str,
    max_file_size: int = DEFAULT_MAX_FILE_SIZE,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_file_count: int = DEFAULT_MAX_FILE_COUNT,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_line_length: int = DEFAULT_MAX_LINE_LENGTH,
    deny_patterns: tuple[str, ...] = DEFAULT_SECRET_DENY_PATTERNS,
    junk_patterns: tuple[str, ...] = DEFAULT_JUNK_DIR_PATTERNS,
    include_junk: bool = False,
    max_rejections_per_reason: int = DEFAULT_MAX_REJECTIONS_PER_REASON,
    max_total_rejections: int = DEFAULT_MAX_TOTAL_REJECTIONS,
) -> IngestionReport:
    """
    Safely ingests a folder tree.
    When PAI_USE_RUST_CORE is active (and fallback not forced), Rust core is authoritative.
    When PAI_SHADOW_COMPARE is active, shadow comparison against Python reference is performed.
    """
    if max_line_length <= 0 or max_line_length > 1_000_000:
        raise ValueError("max_line_length must be between 1 and 1000000")
    if max_file_size <= 0 or max_file_size > 100_000_000:
        raise ValueError("max_file_size must be between 1 and 100000000")
    if max_total_bytes <= 0 or max_total_bytes > 1_000_000_000:
        raise ValueError("max_total_bytes must be between 1 and 1000000000")
    if max_file_count <= 0 or max_file_count > 1_000_000:
        raise ValueError("max_file_count must be between 1 and 1000000")
    if max_depth <= 0 or max_depth > 64:
        raise ValueError("max_depth must be between 1 and 64")
    if max_rejections_per_reason <= 0 or max_rejections_per_reason > 10_000:
        raise ValueError("max_rejections_per_reason must be between 1 and 10000")
    if max_total_rejections <= 0 or max_total_rejections > 50_000:
        raise ValueError("max_total_rejections must be between 1 and 50000")

    if not is_rust_core_enabled():
        return py_ingest_folder(
            folder_path=folder_path,
            max_file_size=max_file_size,
            max_total_bytes=max_total_bytes,
            max_file_count=max_file_count,
            max_depth=max_depth,
            max_line_length=max_line_length,
            deny_patterns=deny_patterns,
            junk_patterns=junk_patterns,
            include_junk=include_junk,
            max_rejections_per_reason=max_rejections_per_reason,
            max_total_rejections=max_total_rejections,
        )

    find_core_binary()

    bridge_kwargs: dict[str, Any] = {
        "folder_path": str(folder_path),
        "max_file_size": max_file_size,
        "max_total_bytes": max_total_bytes,
        "max_file_count": max_file_count,
        "max_depth": max_depth,
        "max_line_length": max_line_length,
        "include_junk": include_junk,
        "max_rejections_per_reason": max_rejections_per_reason,
        "max_total_rejections": max_total_rejections,
    }
    if deny_patterns != DEFAULT_SECRET_DENY_PATTERNS:
        bridge_kwargs["deny_patterns"] = list(deny_patterns)
    if junk_patterns != DEFAULT_JUNK_DIR_PATTERNS:
        bridge_kwargs["junk_patterns"] = list(junk_patterns)

    try:
        raw_res = call_core_bridge("ingest_folder", **bridge_kwargs)
        rust_items = [IngestedItem(**it) for it in raw_res.get("items", [])]
        rust_rejections = [
            IngestionRejection(**rej) for rej in raw_res.get("rejections", [])
        ]
        rust_report = IngestionReport(
            root=raw_res.get("root", ""),
            items=rust_items,
            rejections=rust_rejections,
            total_bytes=raw_res.get("total_bytes", 0),
            total_files=raw_res.get("total_files", 0),
            limits=raw_res.get("limits", {}),
            rejection_counts=raw_res.get("rejection_counts", {}),
            rejections_capped=raw_res.get("rejections_capped", False),
        )
    except (CoreBridgeUnavailableError, ValueError, BridgeProtocolError):
        raise
    except Exception as exc:
        record_shadow_discrepancy(
            "ingest_folder",
            f"Bridge invocation exception: {exc}",
            exception=type(exc).__name__,
        )
        raise BridgeProtocolError(f"Bridge invocation exception: {exc}") from exc

    if is_shadow_compare_enabled():
        content_digest: str | None = None
        try:
            h = hashlib.sha256()
            for it in sorted(rust_items, key=lambda x: x.path):
                h.update(it.path.encode("utf-8"))
                if it.sha256:
                    h.update(it.sha256.encode("utf-8"))
                elif it.text:
                    h.update(it.text.encode("utf-8"))
            content_digest = h.hexdigest()
        except Exception as exc:
            logger.warning(
                "Failed to compute ingest_folder content_digest for %s: %s",
                folder_path,
                exc,
            )
        record_shadow_comparison("ingest_folder", content_digest=content_digest)
        py_report = py_ingest_folder(
            folder_path=folder_path,
            max_file_size=max_file_size,
            max_total_bytes=max_total_bytes,
            max_file_count=max_file_count,
            max_depth=max_depth,
            max_line_length=max_line_length,
            deny_patterns=deny_patterns,
            junk_patterns=junk_patterns,
            include_junk=include_junk,
            max_rejections_per_reason=max_rejections_per_reason,
            max_total_rejections=max_total_rejections,
        )
        py_dict = py_report.to_dict()
        rust_dict = rust_report.to_dict()
        if py_dict != rust_dict:
            record_shadow_discrepancy(
                "ingest_folder",
                f"Ingest folder report mismatch: total_files (py={py_report.total_files} vs rust={rust_report.total_files}), total_bytes (py={py_report.total_bytes} vs rust={rust_report.total_bytes})",
                py_report=py_dict,
                rust_report=rust_dict,
            )
            # Release N discrepancy policy: return authoritative Python reference on mismatch
            return py_report

    return rust_report


_enable_facade_sync(
    __name__,
    (_br_telemetry, _br_worker),
    live_attrs={
        "_CORE_BIN_CACHE": _br_worker,
        "_CORE_BIN_HASH_CACHE": _br_worker,
        "_CORE_BIN_NOT_FOUND": _br_worker,
        "_PINNED_BIN_VERIFIED_CACHE": _br_worker,
        "_pai_core_ext": _br_worker,
        "_CURRENT_TELEMETRY_DRIVER": _br_telemetry,
        "_CURRENT_TELEMETRY_SOURCE": _br_telemetry,
        "_DISCREPANCY_LOG_PATH_CACHE": _br_telemetry,
        "_LOG_WRITE_FAILURES_COUNT": _br_telemetry,
        "_SHADOW_COMPARISONS_COUNT": _br_telemetry,
        "_SHADOW_DISCREPANCIES": _br_telemetry,
        "_DISCREPANCY_WARNING_EMITTED": _br_telemetry,
    },
)
