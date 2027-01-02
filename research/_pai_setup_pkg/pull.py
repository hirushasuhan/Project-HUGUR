"""Internal pull submodule for research.pai_setup."""

from __future__ import annotations

import collections
import http.client
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from research import net_guard  # noqa: E402
from research._pai_setup_pkg.hardware import (
    DownloadCancelledError,
    ModelPullError,
    logger,
)
from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_SUBJECT as OLLAMA_EXPECTED_SUBJECT,
)
from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_THUMBPRINT as OLLAMA_EXPECTED_THUMBPRINT,
)
from research.authenticode_verifier import (  # noqa: E402
    OllamaVerificationError as OllamaVerificationError,
)
from research.authenticode_verifier import (  # noqa: E402
    SetupError as SetupError,
)
from research.authenticode_verifier import (  # noqa: E402
    verify_authenticode_publisher as verify_authenticode_publisher,
)

# -----------------------------------------------------------------------------
# Ollama Detection and Local Verification (§4, Findings CC, CH, DQ)
# -----------------------------------------------------------------------------
OLLAMA_DEFAULT_URL = "http://127.0.0.1:11434"


def probe_ollama_daemon(
    endpoint: str | None = None,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """
    Probes whether Ollama daemon is running locally and returns status/version.
    Enforces loopback-only probe and direct connection bypassing HTTP proxy (Finding CH).
    """
    if endpoint is None:
        env_host = os.environ.get("OLLAMA_HOST")
        if env_host:
            # Validate loopback to prevent SSRF
            parsed = urllib.parse.urlparse(
                env_host if "://" in env_host else f"http://{env_host}"
            )
            host = parsed.hostname or ""
            if host in ("127.0.0.1", "localhost", "::1"):
                endpoint = f"http://{host}:{parsed.port or 11434}"
            else:
                logger.warning(
                    "Non-loopback OLLAMA_HOST %r ignored for security; falling back to 127.0.0.1",
                    env_host,
                )
                endpoint = OLLAMA_DEFAULT_URL
        else:
            endpoint = OLLAMA_DEFAULT_URL

    try:
        from research.service_manager import fetch_ollama_version

        body = fetch_ollama_version(
            endpoint,
            timeout=timeout,
            headers={"User-Agent": "PAI-Setup/1.0"},
        )
        return {
            "running": True,
            "version": body.get("version", "unknown"),
            "endpoint": endpoint,
        }
    except Exception as exc:
        logger.debug("Ignoring ollama daemon probe error: %s", exc)

    return {"running": False, "version": None, "endpoint": endpoint}


# verify_authenticode_publisher is imported and re-exported from research.authenticode_verifier.


# -----------------------------------------------------------------------------
# Milestone P4: Download Engine, Resume, Cancel & Progress (§6, Appendix C)
# -----------------------------------------------------------------------------
class CancelToken:
    """Thread-safe cancellation token for model downloads (§6, Milestone P4)."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()


class PullProgressTracker:
    """
    Aggregates Ollama model layer pull progress (§6, Appendix C).
    Calculates completed bytes, total bytes, rolling speed, ETA, and overall percent.
    """

    def __init__(
        self,
        model_id: str,
        known_total_bytes: int | None = None,
        speed_window_sec: float = 3.0,
    ) -> None:
        self.model_id = model_id
        self.known_total_bytes = known_total_bytes
        self.speed_window_sec = speed_window_sec
        # Layer tracking by digest: {digest: {"completed": bytes, "total": bytes}}
        self.layers: dict[str, dict[str, int]] = {}
        # History for rolling speed calculation: deque of (timestamp, total_completed)
        self.history: collections.deque[tuple[float, int]] = collections.deque()
        self.start_time = time.time()
        self.last_status = "connecting"
        self.is_verifying = False
        self.is_done = False

    def update_layer(
        self,
        digest: str | None,
        completed: int | None,
        total: int | None,
        status: str,
    ) -> None:
        now = time.time()
        self.last_status = status
        if "verifying" in status.lower():
            self.is_verifying = True

        if digest:
            if digest not in self.layers:
                self.layers[digest] = {"completed": 0, "total": 0}
            if completed is not None:
                self.layers[digest]["completed"] = completed
            if total is not None:
                self.layers[digest]["total"] = total

        total_comp = self.total_completed
        self.history.append((now, total_comp))
        while self.history and (now - self.history[0][0]) > self.speed_window_sec:
            self.history.popleft()

    @property
    def total_completed(self) -> int:
        if not self.layers:
            return 0
        return sum(l["completed"] for l in self.layers.values())  # noqa: E741

    @property
    def total_expected(self) -> int:
        # Finding CN: Prefer layer totals when reported by daemon stream;
        # use catalog known_total_bytes strictly as an initial estimate before layers arrive.
        layer_sum = 0
        if self.layers:
            layer_sum = sum(
                layer.get("total", 0)
                for layer in self.layers.values()
                if layer.get("total", 0) > 0
            )

        if self.known_total_bytes and self.known_total_bytes > 0:
            return max(self.known_total_bytes, layer_sum)
        if layer_sum > 0:
            return layer_sum
        return max(self.total_completed, 1)

    @property
    def percent(self) -> float:
        tot = self.total_expected
        if tot <= 0:
            return 0.0
        return min(100.0, (self.total_completed / tot) * 100.0)

    @property
    def bytes_per_sec(self) -> int:
        if len(self.history) < 2:
            return 0
        t0, b0 = self.history[0]
        t1, b1 = self.history[-1]
        dt = t1 - t0
        db = b1 - b0
        if dt <= 0.001 or db < 0:
            return 0
        return int(db / dt)

    @property
    def eta_sec(self) -> int | None:
        speed = self.bytes_per_sec
        if speed <= 0:
            return None
        rem_bytes = max(0, self.total_expected - self.total_completed)
        return int(rem_bytes / speed)


def format_bytes_human(num_bytes: int) -> str:
    """Formats raw byte counts into human-readable strings."""
    if num_bytes >= 1024**3:
        return f"{num_bytes / (1024**3):.2f} GB"
    if num_bytes >= 1024**2:
        return f"{num_bytes / (1024**2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def format_eta_human(eta_sec: int | None) -> str:
    """Formats ETA seconds into human-readable minutes and seconds."""
    if eta_sec is None:
        return "--:--"
    m, s = divmod(eta_sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}h {m}m"
    return f"{m}m {s:02d}s"


class ConsoleProgressBar:
    """
    Renders console progress bar according to §6:
    - Width-aware, single redrawn line (\\r), no flicker when isatty.
    - Prints every 5% threshold when piped or redirected (not a TTY).
    """

    def __init__(self, model_id: str, is_tty: bool | None = None):
        self.model_id = model_id
        self.is_tty = sys.stdout.isatty() if is_tty is None else is_tty
        self.last_pct_logged = -1
        self.last_line_len = 0

    def update(self, tracker: PullProgressTracker) -> None:
        pct = tracker.percent
        comp_str = format_bytes_human(tracker.total_completed)
        tot_str = format_bytes_human(tracker.total_expected)
        speed_str = (
            f"{format_bytes_human(tracker.bytes_per_sec)}/s"
            if tracker.bytes_per_sec > 0
            else "--/s"
        )
        eta_str = format_eta_human(tracker.eta_sec)
        status = tracker.last_status

        if self.is_tty:
            cols = shutil.get_terminal_size((80, 20)).columns
            prefix = f"{self.model_id}: "
            stats = f" {pct:5.1f}% ({comp_str}/{tot_str}) {speed_str} ETA {eta_str}"
            rem_cols = max(10, cols - len(prefix) - len(stats) - 2)
            filled = int((pct / 100.0) * rem_cols)
            bar_chars = "=" * max(0, filled - 1) + (
                ">"
                if filled > 0 and filled < rem_cols
                else ("=" if filled == rem_cols else "")
            )
            bar = f"[{bar_chars.ljust(rem_cols)}]"
            line = f"{prefix}{bar}{stats}"
            if len(line) > cols:
                line = line[:cols]
            padding = " " * max(0, self.last_line_len - len(line))
            sys.stdout.write(f"\r{line}{padding}")
            sys.stdout.flush()
            self.last_line_len = len(line)
        else:
            pct_int = int(pct)
            bucket = pct_int - (pct_int % 5)
            if bucket > self.last_pct_logged and bucket <= 100:
                self.last_pct_logged = bucket
                print(
                    f"[{self.model_id}] {bucket:3d}% ({comp_str}/{tot_str}) - {speed_str} - ETA {eta_str} - {status}",
                    flush=True,
                )

    def finish(self, success: bool = True, message: str = "") -> None:
        if self.is_tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        else:
            if success:
                print(f"[{self.model_id}] Download complete (100%).", flush=True)
            else:
                print(f"[{self.model_id}] Download failed: {message}", flush=True)


def normalize_digest(digest: str | None) -> str | None:
    """
    Finding CT: Normalizes a manifest digest for deterministic cryptographic comparison.
    Strips leading 'sha256:', surrounding whitespace, and converts to lowercase hex.
    Returns 64-character lowercase hex string if valid, else None.
    """
    if not digest or not isinstance(digest, str):
        return None
    d = digest.strip().lower()
    if d.startswith("sha256:"):
        d = d[7:].strip()
    if len(d) == 64 and all(c in "0123456789abcdef" for c in d):
        return d
    return None


def query_ollama_model_digest(
    endpoint: str, model_id: str, timeout: float = 5.0
) -> str | None:
    """
    Finding CN, CT: Queries Ollama daemon for the manifest digest of a model.
    Authoritative endpoint: GET /api/tags
    Real Ollama /api/tags response schema (https://docs.ollama.com/api/tags.md):
      {
        "models": [
          {
            "name": "qwen2.5:0.5b",
            "model": "qwen2.5:0.5b",
            "modified_at": "...",
            "size": 397750176,
            "digest": "67dae4a5d3f745e691ec5f7957d1fa183b06385d83637e100c4366e6c1e33d26",
            "details": {...}
          }
        ]
      }
    Note: Ollama /api/tags returns bare 64-character hex strings without 'sha256:' prefix.
    Note: /api/show does NOT provide a top-level manifest digest (only metadata/details).
    """
    clean_ep = endpoint.rstrip("/")
    try:
        from research.service_manager import fetch_ollama_tags

        data = fetch_ollama_tags(
            clean_ep,
            timeout=timeout,
            headers={"User-Agent": "PAI-Setup/1.0"},
        )
        models = data.get("models", [])
        target_tags = {model_id}
        if ":" not in model_id:
            target_tags.add(f"{model_id}:latest")
        elif model_id.endswith(":latest"):
            target_tags.add(model_id[:-7])

        for m in models:
            name = m.get("name", "")
            mod_name = m.get("model", "")
            if name in target_tags or mod_name in target_tags:
                raw_digest = m.get("digest")
                if raw_digest and isinstance(raw_digest, str):
                    return raw_digest.strip()
    except Exception as e:
        logger.debug("Failed to query /api/tags for model digest: %s", e)

    return None


def delete_ollama_model(endpoint: str, model_id: str, timeout: float = 10.0) -> bool:
    """
    Finding CN, CX: Purges a model from Ollama daemon on manifest digest mismatch.
    Sends DELETE /api/delete with {"name": model_id}.
    Note: If a model with this name existed prior to the pull, it will be deleted.
    """
    clean_ep = str(endpoint or "").rstrip("/")
    url = f"{clean_ep}/api/delete"
    try:
        if not net_guard.is_loopback_url(url):
            raise net_guard.UrlRejected(
                f"Non-loopback Ollama endpoint rejected: {clean_ep}"
            )
        net_guard.validate_url(url, allow_loopback=True)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            net_guard.NoRedirect(),
        )
        req = urllib.request.Request(
            url,
            data=json.dumps({"name": model_id}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "PAI-Setup/1.0"},
            method="DELETE",
        )
        with opener.open(req, timeout=timeout) as resp:
            return resp.status in (200, 204)
    except Exception as e:
        logger.warning("Failed to delete model %s from Ollama: %s", model_id, e)
        return False


def _sleep_with_cancel_check(
    duration_sec: float, cancel_token: CancelToken | None
) -> None:
    """
    Finding CO: Sleeps with responsive cancel token checks during retry backoff intervals.
    """
    end_time = time.time() + duration_sec
    while time.time() < end_time:
        if cancel_token and cancel_token.is_cancelled():
            raise DownloadCancelledError(
                "Download cancelled by user during retry backoff"
            )
        time.sleep(min(0.05, max(0.001, end_time - time.time())))


def pull_model_stream(
    model_id: str,
    endpoint: str | None = None,
    total_bytes: int | None = None,
    expected_manifest_digest: str | None = None,
    allow_unverified: bool = False,
    cancel_token: CancelToken | None = None,
    emitter: ProgressEmitter | None = None,
    show_console_bar: bool = True,
    max_retries: int = 3,
    initial_backoff_sec: float = 0.5,
    read_timeout: float = 15.0,
) -> dict[str, Any]:
    """
    Executes streaming model download via Ollama pull API (POST /api/pull).
    Features (§6, Milestones P4, Findings CO, CN, CR, CT, CU, CX):
      - Emits NDJSON progress events (Appendix C): download_start, progress, verifying, done, error.
      - Width-aware console progress bar with speed, ETA, and layer aggregation.
      - Post-pull manifest digest verification against signed catalog (Findings CN, CT, CU).
        Normalized comparisons (stripping sha256: prefix and lowercase) prevent false mismatches (Finding CT).
        Missing digest from daemon fails closed with DIGEST_UNAVAILABLE for catalog models unless allow_unverified is True (Finding CU).
        On true digest mismatch, the model is purged via DELETE /api/delete with warning and DIGEST_MISMATCH raised (Findings CN, CX).
      - Immediate failure on HTTP 4xx errors without retry; connection and 5xx retried with backoff (Finding CX).
      - Resilient error handling and exponential backoff retry on network failures or premature EOF (Finding CO).
      - Handles socket cut/incomplete exceptions (IncompleteRead, RemoteDisconnected, OSError).
      - Thread-safe cancellation via CancelToken with responsive backoff wait checking (Finding CV).
      - Error detection: DISK_FULL, REGISTRY_ERROR, DIGEST_MISMATCH, DIGEST_UNAVAILABLE, MODEL_NOT_FOUND, CLIENT_ERROR, CANCELLED, PULL_FAILED.
    """
    if not net_guard.is_internet_enabled():
        msg = "Internet access is disabled (Offline Mode active). Enable Internet to pull Ollama models."
        if emitter:
            emitter.emit("error", model=model_id, code="OFFLINE_MODE", message=msg)
        if show_console_bar:
            ConsoleProgressBar(model_id=model_id).finish(success=False, message=msg)
        raise ModelPullError("OFFLINE_MODE", msg)

    if endpoint is None:
        env_host = os.environ.get("OLLAMA_HOST")
        if env_host:
            parsed = urllib.parse.urlparse(
                env_host if "://" in env_host else f"http://{env_host}"
            )
            host = parsed.hostname or ""
            if host in ("127.0.0.1", "localhost", "::1"):
                endpoint = f"http://{host}:{parsed.port or 11434}"
            else:
                endpoint = OLLAMA_DEFAULT_URL
        else:
            endpoint = OLLAMA_DEFAULT_URL

    url = f"{endpoint.rstrip('/')}/api/pull"
    try:
        if not net_guard.is_loopback_url(url):
            raise net_guard.UrlRejected(
                f"Non-loopback Ollama endpoint rejected: {endpoint}"
            )
        net_guard.validate_url(url, allow_loopback=True)
    except net_guard.UrlRejected as exc:
        msg = f"Invalid Ollama pull endpoint '{endpoint}': {exc}"
        if emitter:
            emitter.emit("error", model=model_id, code="INVALID_ENDPOINT", message=msg)
        if show_console_bar:
            ConsoleProgressBar(model_id=model_id).finish(success=False, message=msg)
        raise ModelPullError("INVALID_ENDPOINT", msg) from exc

    tracker = PullProgressTracker(model_id=model_id, known_total_bytes=total_bytes)
    bar = ConsoleProgressBar(model_id=model_id) if show_console_bar else None

    if emitter:
        emitter.emit(
            "download_start", model=model_id, total_bytes=tracker.total_expected
        )

    retries_left = max_retries
    backoff = initial_backoff_sec
    verifying_emitted = False

    while True:
        if cancel_token and cancel_token.is_cancelled():
            if emitter:
                emitter.emit(
                    "error",
                    model=model_id,
                    code="CANCELLED",
                    message="Download cancelled by user",
                )
            if bar:
                bar.finish(success=False, message="Cancelled")
            raise DownloadCancelledError(
                f"Model download '{model_id}' was cancelled by user"
            )

        try:
            req_data = json.dumps({"name": model_id, "stream": True}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=req_data,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "PAI-Setup/1.0",
                },
                method="POST",
            )
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                net_guard.NoRedirect(),
            )

            with opener.open(req, timeout=read_timeout) as resp:
                if resp.status != 200:
                    raise ModelPullError(
                        "PULL_FAILED", f"Ollama daemon returned HTTP {resp.status}"
                    )

                for line_bytes in resp:
                    if cancel_token and cancel_token.is_cancelled():
                        if emitter:
                            emitter.emit(
                                "error",
                                model=model_id,
                                code="CANCELLED",
                                message="Download cancelled by user",
                            )
                        if bar:
                            bar.finish(success=False, message="Cancelled")
                        raise DownloadCancelledError(
                            f"Model download '{model_id}' was cancelled by user"
                        )

                    line_str = line_bytes.decode("utf-8", errors="replace").strip()
                    if not line_str:
                        continue

                    try:
                        chunk = json.loads(line_str)
                    except json.JSONDecodeError:
                        continue

                    if "error" in chunk:
                        err_msg = chunk["error"]
                        code = "PULL_FAILED"
                        err_lower = err_msg.lower()
                        if "space" in err_lower or "disk full" in err_lower:
                            code = "DISK_FULL"
                        elif "not found" in err_lower or "manifest" in err_lower:
                            code = "REGISTRY_ERROR"

                        if emitter:
                            emitter.emit(
                                "error", model=model_id, code=code, message=err_msg
                            )
                        if bar:
                            bar.finish(success=False, message=err_msg)
                        raise ModelPullError(code, err_msg)

                    status = chunk.get("status", "")
                    digest = chunk.get("digest")
                    total = chunk.get("total")
                    completed = chunk.get("completed")

                    tracker.update_layer(digest, completed, total, status)

                    if tracker.is_verifying and not verifying_emitted:
                        verifying_emitted = True
                        if emitter:
                            emitter.emit("verifying", model=model_id)

                    if emitter:
                        emitter.emit(
                            "progress",
                            model=model_id,
                            completed=tracker.total_completed,
                            total=tracker.total_expected,
                            bytes_per_sec=tracker.bytes_per_sec,
                            eta_sec=tracker.eta_sec,
                            status=status,
                        )

                    if bar:
                        bar.update(tracker)

                    if status.lower() == "success":
                        tracker.is_done = True
                        break

            # Check if stream finished successfully
            if tracker.is_done:
                # Finding CN, CT, CU: Post-pull manifest digest verification against signed catalog
                if expected_manifest_digest:
                    raw_actual = query_ollama_model_digest(endpoint, model_id)
                    actual_norm = normalize_digest(raw_actual)
                    expected_norm = normalize_digest(expected_manifest_digest)

                    if not actual_norm:
                        # Finding CU: Fail-closed if daemon does not report a valid digest for a catalog model
                        if allow_unverified:
                            msg = (
                                f"WARNING: Ollama daemon did not return a manifest digest for catalog model '{model_id}' "
                                f"via /api/tags. Verification skipped because --allow-unverified-model was specified."
                            )
                            logger.warning(msg)
                            if emitter:
                                emitter.emit("warning", model=model_id, message=msg)
                            print(f"\n{msg}", file=sys.stderr)
                        else:
                            err_msg = (
                                f"Ollama daemon did not return a manifest digest for catalog model '{model_id}' via /api/tags. "
                                f"Cannot verify against signed catalog digest ('{expected_manifest_digest}'). "
                                f"Model retained on disk; pass --allow-unverified-model to skip verification (fail-closed, Finding CU)."
                            )
                            if emitter:
                                emitter.emit(
                                    "error",
                                    model=model_id,
                                    code="DIGEST_UNAVAILABLE",
                                    message=err_msg,
                                )
                            if bar:
                                bar.finish(success=False, message="Digest unavailable")
                            # Model is NOT deleted (left in place for user)
                            raise ModelPullError("DIGEST_UNAVAILABLE", err_msg)
                    elif expected_norm and actual_norm != expected_norm:
                        # Finding CT, CX: Manifest digest mismatch -> purge model with prominent warning
                        warn_purge = (
                            f"WARNING: Manifest digest mismatch for '{model_id}' "
                            f"(expected {expected_manifest_digest}, got {raw_actual}). "
                            f"Deleting downloaded model '{model_id}' from Ollama daemon to prevent execution of unverified weights. "
                            f"Note: If a model with this name existed prior to this pull, it will be removed."
                        )
                        logger.warning(warn_purge)
                        print(f"\n{warn_purge}", file=sys.stderr)
                        delete_ollama_model(endpoint, model_id)

                        mismatch_msg = (
                            f"Model manifest digest mismatch for '{model_id}': "
                            f"expected '{expected_manifest_digest}', got '{raw_actual}'. Purged from daemon."
                        )
                        if emitter:
                            emitter.emit(
                                "error",
                                model=model_id,
                                code="DIGEST_MISMATCH",
                                message=mismatch_msg,
                            )
                        if bar:
                            bar.finish(success=False, message="Digest mismatch")
                        raise ModelPullError("DIGEST_MISMATCH", mismatch_msg)
                    else:
                        logger.info(
                            "Manifest digest verified successfully for '%s' (%s)",
                            model_id,
                            actual_norm,
                        )

                if emitter:
                    emitter.emit("done", model=model_id)
                if bar:
                    bar.finish(success=True)
                return {
                    "model": model_id,
                    "completed_bytes": tracker.total_completed,
                    "status": "done",
                }

            # Finding CO: Stream ended without success or error (e.g. daemon stopped or restarted)
            retries_left -= 1
            if retries_left < 0:
                msg = f"Pull stream for model '{model_id}' terminated prematurely without success confirmation after {max_retries} retries"
                if emitter:
                    emitter.emit(
                        "error", model=model_id, code="NETWORK_ERROR", message=msg
                    )
                if bar:
                    bar.finish(success=False, message=msg)
                raise ModelPullError("NETWORK_ERROR", msg)

            logger.warning(
                "Pull stream for %s closed before completion; retrying with backoff (retries left: %d)",
                model_id,
                retries_left,
            )
            _sleep_with_cancel_check(backoff, cancel_token)
            backoff *= 2.0

        except net_guard.UrlRejected as exc:
            msg = f"Ollama pull blocked by net_guard policy: {exc}"
            if emitter:
                emitter.emit(
                    "error", model=model_id, code="REDIRECT_BLOCKED", message=msg
                )
            if bar:
                bar.finish(success=False, message=msg)
            raise ModelPullError("REDIRECT_BLOCKED", msg) from exc

        except urllib.error.HTTPError as err:
            if cancel_token and cancel_token.is_cancelled():
                raise DownloadCancelledError(
                    f"Model download '{model_id}' was cancelled by user"
                ) from err
            # Finding CX: 4xx client errors fail immediately without retrying!
            if 400 <= err.code < 500:
                body = ""
                try:
                    body = err.read().decode("utf-8", errors="replace").strip()
                except Exception as read_exc:
                    logger.debug("Ignoring pull error body read error: %s", read_exc)
                if err.code == 404:
                    code = "MODEL_NOT_FOUND"
                    msg = f"Model '{model_id}' was not found on remote registry (HTTP 404)"
                else:
                    code = "CLIENT_ERROR"
                    msg = (
                        f"Ollama daemon returned HTTP {err.code}: {err.reason} ({body})"
                        if body
                        else f"Ollama daemon returned HTTP {err.code}: {err.reason}"
                    )
                if emitter:
                    emitter.emit("error", model=model_id, code=code, message=msg)
                if bar:
                    bar.finish(success=False, message=msg)
                raise ModelPullError(code, msg) from err

            # 5xx server errors: retry with backoff
            retries_left -= 1
            if retries_left < 0:
                msg = f"Ollama daemon returned server error HTTP {err.code} after {max_retries} retries"
                if emitter:
                    emitter.emit(
                        "error", model=model_id, code="SERVER_ERROR", message=msg
                    )
                if bar:
                    bar.finish(success=False, message=msg)
                raise ModelPullError("SERVER_ERROR", msg) from err

            logger.warning(
                "Ollama daemon HTTP error %d pulling %s; retrying in %.2fs (retries left: %d)",
                err.code,
                model_id,
                backoff,
                retries_left,
            )
            _sleep_with_cancel_check(backoff, cancel_token)
            backoff *= 2.0

        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionResetError,
            http.client.IncompleteRead,
            http.client.RemoteDisconnected,
            OSError,
        ) as e:
            if cancel_token and cancel_token.is_cancelled():
                raise DownloadCancelledError(
                    f"Model download '{model_id}' was cancelled by user"
                ) from e
            retries_left -= 1
            if retries_left < 0:
                msg = f"Network connection lost after {max_retries} retries: {e}"
                if emitter:
                    emitter.emit(
                        "error", model=model_id, code="NETWORK_ERROR", message=msg
                    )
                if bar:
                    bar.finish(success=False, message=msg)
                raise ModelPullError("NETWORK_ERROR", msg) from e

            logger.warning(
                "Network interruption pulling %s: %s; retrying in %.2fs (retries left: %d)",
                model_id,
                e,
                backoff,
                retries_left,
            )
            _sleep_with_cancel_check(backoff, cancel_token)
            backoff *= 2.0


class ProgressEmitter:
    """Emits newline-delimited JSON events to stdout conforming to Appendix C."""

    # P3 and P4 supported event types (§6, Appendix C)
    SUPPORTED_EVENTS = {
        "survey",
        "ollama_status",
        "fit",
        "download_start",
        "progress",
        "verifying",
        "done",
        "error",
    }

    def __init__(self, enabled: bool = False):
        self.enabled = enabled

    def emit(self, event_type: str, **kwargs: Any) -> None:
        if not self.enabled:
            return
        payload = {"event": event_type, **kwargs}
        print(json.dumps(payload, ensure_ascii=False), flush=True)
