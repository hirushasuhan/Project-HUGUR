"""Rust core binary discovery, handshake, persistent worker, and response parsing."""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from research.subprocess_win32 import no_window_kwargs
from research.updater_errors import UpdateRejected
from research.value_codec import CodecError

logger = logging.getLogger("pai.core_bridge")


def _env_first(primary: str, legacy: str, default: str | None = None) -> str | None:
    val = os.environ.get(primary)
    if val is not None and val != "":
        return val
    val = os.environ.get(legacy)
    if val is not None and val != "":
        return val
    return default


def compute_repo_vectors_hash() -> str:
    """Computes SHA-256 over canonical conformance vector files in the repository."""
    research_dir = Path(__file__).resolve().parent.parent
    base_dir = research_dir / "conformance"
    vector_files = [
        "tier_policy_vectors.json",
        "url_policy_vectors.json",
        "ingest_vectors.json",
        "verify_loop_vectors.json",
        "ed25519_vectors.json",
    ]
    h = hashlib.sha256()
    for vf in vector_files:
        p = base_dir / vf
        if p.exists():
            with open(p, "rb") as f:
                content = f.read().replace(b"\r\n", b"\n")
                h.update(vf.encode("utf-8"))
                h.update(content)
    return h.hexdigest()


MAX_REQUEST_BYTES = 16 * 1024 * 1024  # 16 MiB

_pai_core_ext: Any = None
try:
    from research import pai_core_ext as _loaded_pai_core_ext

    _pai_core_ext = _loaded_pai_core_ext
except ImportError:
    _pai_core_ext = None

_CORE_BIN_CACHE: str | None = None
_CORE_BIN_HASH_CACHE: tuple[str, int, int, int, int, int, str] | None = None
_CORE_BIN_NOT_FOUND: bool = False


def _get_or_compute_binary_hash(bin_path: str) -> str:
    """Computes and caches the lowercase SHA-256 digest of bin_path validated by (path, dev, ino, size, mtime_ns, ctime_ns)."""
    global _CORE_BIN_HASH_CACHE
    with open(bin_path, "rb") as bf:
        st = os.fstat(bf.fileno())
        cache_key = (
            bin_path,
            st.st_dev,
            st.st_ino,
            st.st_size,
            st.st_mtime_ns,
            st.st_ctime_ns,
        )
        cached = _CORE_BIN_HASH_CACHE
        if cached is not None and cached[:6] == cache_key:
            return cached[6]
        h = hashlib.sha256(bf.read()).hexdigest().lower()
    _CORE_BIN_HASH_CACHE = (*cache_key, h)
    return h


def reset_core_binary_cache() -> None:
    """Resets the core binary location cache, hash cache, native extension cache, negative lookup cache, and persistent worker."""
    global _CORE_BIN_CACHE, _CORE_BIN_HASH_CACHE, _CORE_BIN_NOT_FOUND
    _CORE_BIN_CACHE = None
    _CORE_BIN_HASH_CACHE = None
    _CORE_BIN_NOT_FOUND = False
    _shutdown_bridge_worker()
    if _pai_core_ext is not None:
        _pai_core_ext.reset_native_ext_cache()


def get_core_binary_hash() -> str | None:
    """Computes and caches the SHA-256 digest of the active pai-core binary (Finding AX)."""

    try:
        bin_path = find_core_binary()

        if bin_path and os.path.isfile(bin_path):
            return _get_or_compute_binary_hash(bin_path)

    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Failed to compute pai-core binary SHA-256 hash: %s", exc)

    return None


class CoreBridgeUnavailableError(RuntimeError):
    """Raised when PAI_USE_RUST_CORE is requested but pai-core binary is unavailable or cannot execute."""

    pass


class BridgeProtocolError(CoreBridgeUnavailableError):
    """Raised when IPC communication with the pai-core bridge fails due to protocol or serialization errors."""

    pass


def check_handshake(binary_path: str) -> dict[str, Any]:
    """

    Performs handshake with pai-core binary, verifying protocol, platform,

    vector count, and compiled vector set hash.

    """

    req_json = json.dumps({"op": "handshake"})

    try:
        proc = subprocess.run(
            [binary_path, "--bridge"],
            **no_window_kwargs(
                {
                    "input": req_json.encode("utf-8"),
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "timeout": 5,
                }
            ),
            check=False,
        )

    except Exception as exc:
        raise CoreBridgeUnavailableError(
            f"Failed to execute '{binary_path}' for handshake: {exc}"
        ) from exc

    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()

        raise CoreBridgeUnavailableError(
            f"pai-core handshake failed with exit code {proc.returncode}: {err_msg}"
        )

    stdout_str = proc.stdout.decode("utf-8", errors="replace").strip()

    try:
        resp = json.loads(stdout_str)

    except Exception as exc:
        raise CoreBridgeUnavailableError(
            f"pai-core handshake returned invalid JSON: {stdout_str[:100]}"
        ) from exc

    if not isinstance(resp, dict) or resp.get("status") != "ok":
        raise CoreBridgeUnavailableError(f"pai-core handshake rejected: {resp}")

    result = resp.get("result", {})

    if not isinstance(result, dict) or result.get("protocol_version") != 1:
        raise CoreBridgeUnavailableError(
            f"Incompatible pai-core protocol version: {result}"
        )

    # Verify compiled vector-set hash against current repo vector files

    repo_vectors_hash = compute_repo_vectors_hash()

    binary_vectors_hash = result.get("conformance_vectors_hash")

    if binary_vectors_hash != repo_vectors_hash:
        raise CoreBridgeUnavailableError(
            f"pai-core binary was built with outdated vector set or source: "
            f"binary={binary_vectors_hash} vs repo={repo_vectors_hash}. "
            f"Run `cargo build --release --manifest-path core/Cargo.toml`."
        )

    # Attach verified binary SHA-256 digest to handshake result (Finding AX)

    try:
        if os.path.isfile(binary_path):
            result["binary_hash"] = _get_or_compute_binary_hash(binary_path)

    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Failed to compute binary hash during handshake for %s: %s",
            binary_path,
            exc,
        )

    return result


def _verify_pinned_binary_hash(bin_path: str) -> None:
    """Verifies binary SHA-256 matches HUGUR_CORE_SHA256 or PAI_CORE_SHA256 env var if set (cached by path/mtime/pin)."""

    pinned = _env_first("HUGUR_CORE_SHA256", "PAI_CORE_SHA256")

    if pinned:
        pinned = pinned.strip().lower()

        try:
            actual = _get_or_compute_binary_hash(bin_path)

        except OSError as exc:
            raise CoreBridgeUnavailableError(
                f"hugur-core/pai-core binary at '{bin_path}' could not be hashed: {exc}"
            ) from exc

        if actual != pinned:
            raise CoreBridgeUnavailableError(
                f"hugur-core/pai-core binary at '{bin_path}' failed pinned SHA-256 check: "
                f"expected {pinned}, got {actual}"
            )


def find_core_binary() -> str:
    """
    Locates the platform-compatible hugur-core (or legacy pai-core) binary.
    By default:
      - Checks explicit HUGUR_CORE_BIN or PAI_CORE_BIN environment variable if set.
      - Checks repository build locations: core/target/{release,debug}.
    System PATH lookup (shutil.which) requires explicit opt-in via HUGUR_CORE_ALLOW_PATH=1 or PAI_CORE_ALLOW_PATH=1.
    Validates pinned hash if HUGUR_CORE_SHA256 or PAI_CORE_SHA256 is set.
    Caches negative lookup in _CORE_BIN_NOT_FOUND to avoid repeated filesystem scans.
    """
    global _CORE_BIN_CACHE, _CORE_BIN_NOT_FOUND
    if _CORE_BIN_NOT_FOUND:
        raise CoreBridgeUnavailableError(
            "hugur-core / pai-core binary not found (cached lookup failure)"
        )

    if _CORE_BIN_CACHE is not None:
        if "HUGUR_CORE_SHA256" in os.environ or "PAI_CORE_SHA256" in os.environ:
            _verify_pinned_binary_hash(_CORE_BIN_CACHE)
        return _CORE_BIN_CACHE

    root_dir = Path(__file__).resolve().parent.parent.parent
    is_windows = sys.platform == "win32"
    bin_names = (
        ["hugur-core.exe", "pai-core.exe"] if is_windows else ["hugur-core", "pai-core"]
    )

    # 1. Explicit path override
    explicit_bin = _env_first("HUGUR_CORE_BIN", "PAI_CORE_BIN")
    if explicit_bin:
        p = Path(explicit_bin).resolve()
        if p.is_file() and os.access(p, os.X_OK):
            candidate_str = str(p)
            try:
                _verify_pinned_binary_hash(candidate_str)
                check_handshake(candidate_str)
                _CORE_BIN_CACHE = candidate_str
                _CORE_BIN_NOT_FOUND = False
                return _CORE_BIN_CACHE
            except Exception as exc:
                _CORE_BIN_NOT_FOUND = True
                raise CoreBridgeUnavailableError(
                    f"Explicit HUGUR_CORE_BIN/PAI_CORE_BIN='{explicit_bin}' failed validation: {exc}"
                ) from exc
        else:
            _CORE_BIN_NOT_FOUND = True
            raise CoreBridgeUnavailableError(
                f"Configured HUGUR_CORE_BIN/PAI_CORE_BIN='{explicit_bin}' does not exist or is not executable"
            )

    # 2. Repository build locations (prefer hugur-core, fallback to pai-core)
    candidates: list[Path] = []
    for target_dir in ("release", "debug"):
        for bname in bin_names:
            candidates.append(root_dir / "core" / "target" / target_dir / bname)

    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            candidate_str = str(c)
            _verify_pinned_binary_hash(candidate_str)
            try:
                check_handshake(candidate_str)
                _CORE_BIN_CACHE = candidate_str
                _CORE_BIN_NOT_FOUND = False
                return _CORE_BIN_CACHE
            except Exception as e:
                logger.debug("Candidate %s failed handshake: %s", candidate_str, e)
                continue

    # 3. System PATH lookup (opt-in only via HUGUR_CORE_ALLOW_PATH=1 or PAI_CORE_ALLOW_PATH=1)
    allow_path = (
        _env_first("HUGUR_CORE_ALLOW_PATH", "PAI_CORE_ALLOW_PATH", "0") or "0"
    ).lower() in ("1", "true", "yes")
    if allow_path:
        on_path = None
        for bname in bin_names:
            on_path = shutil.which(bname.replace(".exe", "")) or (
                shutil.which(bname) if is_windows else None
            )
            if on_path:
                break
        if on_path and os.access(on_path, os.X_OK):
            _verify_pinned_binary_hash(on_path)
            try:
                check_handshake(on_path)
                _CORE_BIN_CACHE = on_path
                _CORE_BIN_NOT_FOUND = False
                return _CORE_BIN_CACHE
            except Exception as e:
                logger.debug("PATH candidate %s failed handshake: %s", on_path, e)

    _CORE_BIN_NOT_FOUND = True
    msg = (
        f"Could not find compatible '{bin_names[0]}' or '{bin_names[1]}' binary in repository core/target/{{release,debug}}"
        f"{' or on PATH' if allow_path else ''}. "
        "Run `cargo build --release --manifest-path core/Cargo.toml` on this platform first."
    )
    raise CoreBridgeUnavailableError(msg)


class _BridgeWorker:
    """
    Thread-safe persistent NDJSON stdio worker for `hugur-core --bridge-stream`.
    Reuses one child process per Python process, enforces a per-call timeout budget,
    and terminates/reaps the child fail-closed on timeout, crash, or framing errors.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._binary: str | None = None
        self._resp_queue: queue.Queue[tuple[bytes | None, Exception | None]] | None = (
            None
        )
        self._reader_thread: threading.Thread | None = None
        self._write_queue: (
            queue.Queue[tuple[bytes, threading.Event, list[Exception | None]] | None]
            | None
        ) = None
        self._writer_thread: threading.Thread | None = None

    @property
    def pid(self) -> int | None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc.pid
            return None

    @staticmethod
    def _writer_loop(
        stdin_pipe: Any,
        write_queue: queue.Queue[
            tuple[bytes, threading.Event, list[Exception | None]] | None
        ],
    ) -> None:
        while True:
            item = write_queue.get()
            if item is None:
                return
            frame, done_event, err_box = item
            try:
                view = memoryview(frame)
                written_total = 0
                while written_total < len(view):
                    n = stdin_pipe.write(view[written_total:])
                    if not n:
                        raise BrokenPipeError(
                            "Short write to pai-core bridge worker stdin"
                        )
                    written_total += n
                stdin_pipe.flush()
            except Exception as exc:
                err_box[0] = exc
                done_event.set()
                return
            done_event.set()

    @staticmethod
    def _reader_loop(
        stdout_pipe: Any,
        resp_queue: queue.Queue[tuple[bytes | None, Exception | None]],
    ) -> None:
        buf = bytearray()
        try:
            while True:
                chunk = stdout_pipe.read(65536)
                if not chunk:
                    if buf:
                        resp_queue.put((bytes(buf), None))
                        buf.clear()
                    resp_queue.put((b"", None))
                    return
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl == -1:
                        break
                    line = bytes(buf[:nl])
                    del buf[: nl + 1]
                    resp_queue.put((line, None))
        except Exception as exc:
            resp_queue.put((None, exc))

    def _collect_stderr_locked(self, proc: subprocess.Popen) -> str:
        if proc.stderr is None or proc.poll() is None:
            return ""
        try:
            data = proc.stderr.read(4096)
            if isinstance(data, bytes):
                return data.decode("utf-8", errors="replace").strip()
            return str(data).strip()
        except Exception:
            return ""

    def _close_locked(self, force_kill: bool = False) -> str:

        proc = self._proc

        reader_thread = self._reader_thread

        writer_thread = self._writer_thread

        write_queue = self._write_queue

        self._proc = None

        self._binary = None

        self._resp_queue = None

        self._reader_thread = None

        self._write_queue = None

        self._writer_thread = None

        if proc is None:
            return ""

        if force_kill:
            # Kill the child first so the OS closes the pipe read end and unblocks any

            # stalled stdin write in the daemon writer thread on both Linux and Windows.

            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()

                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=1.0)

            if write_queue is not None:
                with contextlib.suppress(queue.Full):
                    write_queue.put_nowait(None)

        else:
            if write_queue is not None:
                with contextlib.suppress(queue.Full):
                    write_queue.put_nowait(None)

            if (
                writer_thread is not None
                and writer_thread is not threading.current_thread()
            ):
                with contextlib.suppress(RuntimeError):
                    writer_thread.join(timeout=0.5)

            if proc.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    proc.stdin.close()

            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.0)

                except (OSError, subprocess.SubprocessError):
                    with contextlib.suppress(OSError):
                        proc.terminate()

                    try:
                        proc.wait(timeout=0.5)

                    except (OSError, subprocess.SubprocessError):
                        with contextlib.suppress(OSError):
                            proc.kill()

                        with contextlib.suppress(OSError, subprocess.SubprocessError):
                            proc.wait(timeout=1.0)

        err_msg = ""

        if proc.poll() is not None:
            err_msg = self._collect_stderr_locked(proc)

        if (
            writer_thread is not None
            and writer_thread is not threading.current_thread()
        ):
            with contextlib.suppress(RuntimeError):
                writer_thread.join(timeout=1.0)

        if (
            reader_thread is not None
            and reader_thread is not threading.current_thread()
        ):
            with contextlib.suppress(RuntimeError):
                reader_thread.join(timeout=1.0)

        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()

        return err_msg

    def close(self) -> None:
        with self._lock:
            self._close_locked(force_kill=False)

    def _spawn_locked(self, binary: str) -> None:
        try:
            proc = subprocess.Popen(
                [binary, "--bridge-stream"],
                **no_window_kwargs(
                    {
                        "stdin": subprocess.PIPE,
                        "stdout": subprocess.PIPE,
                        "stderr": subprocess.PIPE,
                        "bufsize": 0,
                    }
                ),
            )
        except Exception as exc:
            raise BridgeProtocolError(
                f"pai-core bridge failed to spawn worker: {exc}"
            ) from exc

        resp_queue: queue.Queue[tuple[bytes | None, Exception | None]] = queue.Queue()
        reader_thread = threading.Thread(
            target=self._reader_loop,
            args=(proc.stdout, resp_queue),
            name="pai-core-bridge-reader",
            daemon=True,
        )
        write_queue: queue.Queue[
            tuple[bytes, threading.Event, list[Exception | None]] | None
        ] = queue.Queue(maxsize=1)
        writer_thread = threading.Thread(
            target=self._writer_loop,
            args=(proc.stdin, write_queue),
            name="pai-core-bridge-writer",
            daemon=True,
        )
        reader_thread.start()
        writer_thread.start()
        self._proc = proc
        self._binary = binary
        self._resp_queue = resp_queue
        self._reader_thread = reader_thread
        self._write_queue = write_queue
        self._writer_thread = writer_thread

    def request(
        self, binary: str, req_bytes: bytes, op: str, timeout: float = 10.0
    ) -> dict[str, Any]:
        with self._lock:
            deadline = time.monotonic() + timeout

            if self._proc is not None:
                if self._binary != binary:
                    self._close_locked(force_kill=False)
                else:
                    rc = self._proc.poll()
                    if rc is not None:
                        err_msg = self._collect_stderr_locked(self._proc)
                        self._close_locked(force_kill=True)
                        raise BridgeProtocolError(
                            f"pai-core bridge worker exited unexpectedly (exit code {rc}): {err_msg}"
                        )

            if self._proc is None:
                self._spawn_locked(binary)

            proc = self._proc
            resp_queue = self._resp_queue
            write_queue = self._write_queue
            writer_thread = self._writer_thread
            assert (
                proc is not None
                and proc.stdin is not None
                and resp_queue is not None
                and write_queue is not None
                and writer_thread is not None
            )

            # Reject any pre-existing unread frames in resp_queue before sending a new request.
            try:
                resp_queue.get_nowait()
            except queue.Empty:
                pass
            else:
                self._close_locked(force_kill=True)
                raise BridgeProtocolError(
                    f"pai-core bridge worker had unexpected unread response frame before op '{op}'"
                )

            if not writer_thread.is_alive():
                err_msg = self._close_locked(force_kill=True)
                detail = f" ({err_msg})" if err_msg else ""
                raise BridgeProtocolError(
                    f"pai-core bridge writer thread is not running for op '{op}'{detail}"
                )

            frame = req_bytes + b"\n"
            done_event = threading.Event()
            err_box: list[Exception | None] = [None]

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._close_locked(force_kill=True)
                raise TimeoutError(f"pai-core bridge timed out for op '{op}'")

            try:
                write_queue.put((frame, done_event, err_box), timeout=remaining)
            except queue.Full as exc:
                self._close_locked(force_kill=True)
                raise TimeoutError(f"pai-core bridge timed out for op '{op}'") from exc

            remaining = deadline - time.monotonic()
            if remaining <= 0 or not done_event.wait(timeout=remaining):
                self._close_locked(force_kill=True)
                raise TimeoutError(f"pai-core bridge timed out for op '{op}'")

            if err_box[0] is not None:
                write_exc = err_box[0]
                err_msg = self._close_locked(force_kill=True)
                detail = f" ({err_msg})" if err_msg else ""
                raise BridgeProtocolError(
                    f"pai-core bridge write failed for op '{op}': {write_exc}{detail}"
                ) from write_exc

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._close_locked(force_kill=True)
                raise TimeoutError(f"pai-core bridge timed out for op '{op}'")

            try:
                line_bytes, read_exc = resp_queue.get(timeout=remaining)
            except queue.Empty as exc:
                self._close_locked(force_kill=True)
                raise TimeoutError(f"pai-core bridge timed out for op '{op}'") from exc

            if read_exc is not None:
                err_msg = self._close_locked(force_kill=True)
                detail = f" ({err_msg})" if err_msg else ""
                raise BridgeProtocolError(
                    f"pai-core bridge read failed for op '{op}': {read_exc}{detail}"
                ) from read_exc

            if not line_bytes:
                rc = proc.poll()
                if rc is None:
                    try:
                        rc = proc.wait(timeout=0.5)
                    except Exception:
                        rc = None
                err_msg = self._close_locked(force_kill=True)
                if rc is not None and rc != 0:
                    raise BridgeProtocolError(
                        f"pai-core bridge failed (exit code {rc}): {err_msg}"
                    )
                raise BridgeProtocolError(
                    f"pai-core bridge returned empty output for op '{op}'"
                )

            stdout_str = line_bytes.decode("utf-8", errors="replace").strip()
            if not stdout_str:
                self._close_locked(force_kill=True)
                raise BridgeProtocolError(
                    f"pai-core bridge returned empty output for op '{op}'"
                )

            try:
                resp = json.loads(stdout_str)
            except Exception as exc:
                self._close_locked(force_kill=True)
                raise BridgeProtocolError(
                    f"pai-core bridge returned invalid JSON: {stdout_str[:200]}"
                ) from exc

            if not isinstance(resp, dict):
                self._close_locked(force_kill=True)
                raise TypeError(
                    f"pai-core bridge response must be a JSON object, got {type(resp).__name__}"
                )

            status = resp.get("status")
            if status not in ("ok", "error"):
                self._close_locked(force_kill=True)
                raise BridgeProtocolError(f"Unexpected bridge status '{status}'")

            return resp


_BRIDGE_WORKER = _BridgeWorker()


def _shutdown_bridge_worker() -> None:
    """Cleanly shuts down and reaps the persistent bridge worker process."""
    _BRIDGE_WORKER.close()


def get_bridge_worker_pid() -> int | None:
    """Returns the active persistent bridge worker PID, or None if not running."""
    return _BRIDGE_WORKER.pid


atexit.register(_shutdown_bridge_worker)


def _parse_bridge_response(resp: Any) -> Any:
    """Validates a decoded bridge JSON response object and raises typed errors on failure."""
    if not isinstance(resp, dict):
        raise TypeError(
            f"pai-core bridge response must be a JSON object, got {type(resp).__name__}"
        )

    status = resp.get("status")
    if status == "error":
        err_text = resp.get("error", "Unknown error from Rust core")
        err_type = resp.get("error_type", "")
        if err_type == "CodecError":
            raise CodecError(err_text)
        if err_type == "UpdateRejected":
            raise UpdateRejected(err_text)
        if err_type == "JsonParseError":
            raise BridgeProtocolError(f"Rust core bridge JSON error: {err_text}")
        raise ValueError(f"Rust core bridge error ({err_type}): {err_text}")

    if status != "ok":
        raise BridgeProtocolError(f"Unexpected bridge status '{status}'")

    return resp.get("result")


def _get_native_ext(binary_path: str | None = None) -> Any:
    """Returns the verified in-process NativeCoreExt instance if available, else None."""
    if _pai_core_ext is None:
        return None
    try:
        return _pai_core_ext.load_native_ext(
            sibling_binary_path=binary_path,
            vectors_hash_fn=compute_repo_vectors_hash,
        )
    except _pai_core_ext.NativeExtensionError as exc:
        raise CoreBridgeUnavailableError(str(exc)) from exc
