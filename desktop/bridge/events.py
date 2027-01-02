# ruff: noqa: E402
"""Bridge SSE event bus, runtime telemetry broadcaster, and hardware snapshot coordinator."""

from __future__ import annotations

import atexit
import copy
import errno
import json
import select
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from typing import Any

sys.dont_write_bytecode = True

_LOADING_MODEL_PROVIDER: Callable[[], str | None] | None = None
_PRELOAD_ERROR_PROVIDER: Callable[[], dict[str, Any] | None] | None = None


def register_preload_state_providers(
    loading_provider: Callable[[], str | None],
    error_provider: Callable[[], dict[str, Any] | None],
) -> None:
    """Register preload status readers from models_ollama without circular imports."""
    global _LOADING_MODEL_PROVIDER, _PRELOAD_ERROR_PROVIDER
    _LOADING_MODEL_PROVIDER = loading_provider
    _PRELOAD_ERROR_PROVIDER = error_provider


from .contracts import validate_sse_event
from .lazy import (
    WorkspaceGraphBridge,
    _cowork_orchestrator,
    _LazyModuleProxy,
    _LazySingletonProxy,
    _open_ollama_loopback,
    asdict,
    ephemeral_policy,
    hardware_deep_probe,
    list_available_cloud_models,
    memory_optimizer,
)
from .logging_store import _log
from .singletons import _get_active_sidecar_manager

_MAX_STATUS_SSE_CLIENTS = 16


def _is_socket_closed(sock: Any) -> bool:
    """Non-blocking EOF/error probe for a client socket without consuming buffered bytes."""
    if sock is None:
        return True
    if not hasattr(sock, "fileno") or not hasattr(sock, "recv"):
        return False
    try:
        if sock.fileno() < 0:
            return True
        readable, _, errored = select.select([sock], [], [sock], 0.0)
    except (OSError, ValueError, TypeError):
        return True
    if errored:
        return True
    if not readable:
        return False
    prev_timeout = None
    timeout_changed = False
    try:
        if hasattr(sock, "gettimeout") and hasattr(sock, "settimeout"):
            prev_timeout = sock.gettimeout()
            if prev_timeout != 0.0:
                sock.settimeout(0.0)
                timeout_changed = True
        flags = socket.MSG_PEEK | getattr(socket, "MSG_DONTWAIT", 0)
        data = sock.recv(1, flags)
        return data == b""
    except (BlockingIOError, InterruptedError):
        return False
    except OSError as exc:
        err_no = getattr(exc, "errno", None) or getattr(exc, "winerror", None)
        if err_no in (
            errno.EAGAIN,
            errno.EWOULDBLOCK,
            errno.EINTR,
            10035,  # WSAEWOULDBLOCK on Windows
        ):
            return False
        return True
    except Exception:
        return True
    finally:
        if timeout_changed:
            try:
                sock.settimeout(prev_timeout)
            except OSError:
                pass


class BridgeEventBus:
    """Thread-safe multiplexed SSE event bus for HUGUR Studio status push.

    Locks are never held across socket writes or flushes so slow or stalled
    SSE clients cannot block inference or background worker threads.
    """

    def __init__(
        self, max_events: int = 256, max_office_events_per_run: int = 8
    ) -> None:
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self._seq: int = 0
        self._events: deque = deque(maxlen=max_events)
        self._max_office_events_per_run: int = max(1, int(max_office_events_per_run))
        self._active_clients: int = 0
        self._closed: bool = False

    def publish(
        self, ev_type: str, data: dict[str, Any], background_eligible: bool = False
    ) -> int:
        if isinstance(data, dict):
            if data.get("ephemeral") is True:
                with self.lock:
                    return self._seq
            ev_sid = str(data.get("session_id") or "").strip()
            if ephemeral_policy.is_ephemeral_active(ev_sid):
                with self.lock:
                    return self._seq
        elif ephemeral_policy.is_ephemeral_active():
            with self.lock:
                return self._seq
        validate_sse_event(str(ev_type), data)
        with self.lock:
            self._seq += 1
            seq = self._seq
            if ev_type == "office" and isinstance(data, dict) and data.get("run_id"):
                target_run = data.get("run_id")
                same_run_seqs = [
                    e_seq
                    for e_seq, e_type, e_data, _ in self._events
                    if e_type == "office"
                    and isinstance(e_data, dict)
                    and e_data.get("run_id") == target_run
                ]
                keep_prior = max(0, self._max_office_events_per_run - 1)
                overflow = len(same_run_seqs) - keep_prior
                if overflow > 0:
                    drop_seqs = set(same_run_seqs[:overflow])
                    self._events = deque(
                        (item for item in self._events if item[0] not in drop_seqs),
                        maxlen=self._events.maxlen,
                    )
            self._events.append((seq, str(ev_type), data, bool(background_eligible)))
            self.cond.notify_all()
            return seq

    def acquire_client(
        self, max_clients: int = _MAX_STATUS_SSE_CLIENTS
    ) -> tuple[bool, int]:
        with self.lock:
            if self._active_clients >= max_clients:
                return False, self._seq
            self._active_clients += 1
            return True, self._seq

    def release_client(self) -> None:
        with self.lock:
            self._active_clients = max(0, self._active_clients - 1)

    def active_client_count(self) -> int:
        with self.lock:
            return self._active_clients

    def wait_for_events(
        self,
        after_seq: int,
        timeout: float = 15.0,
        background_only: bool = False,
    ) -> tuple[list[tuple[int, str, dict[str, Any]]], int, bool]:
        with self.cond:
            batch: list[tuple[int, str, dict[str, Any]]] = []
            next_seq = after_seq
            for seq, ev_type, payload, bg_ok in self._events:
                if seq > after_seq:
                    next_seq = max(next_seq, seq)
                    if not background_only or bg_ok:
                        batch.append((seq, ev_type, payload))
            if not batch and not self._closed:
                self.cond.wait(timeout=max(0.05, float(timeout)))
                for seq, ev_type, payload, bg_ok in self._events:
                    if seq > after_seq:
                        next_seq = max(next_seq, seq)
                        if not background_only or bg_ok:
                            batch.append((seq, ev_type, payload))
            return batch, next_seq, self._closed

    def close_all(self) -> None:
        with self.lock:
            self._closed = True
            self.cond.notify_all()

    def reset(self) -> None:
        with self.lock:
            self._closed = False


_bridge_event_bus = BridgeEventBus()


_GRAPH_BRIDGE_CACHE: dict[str, WorkspaceGraphBridge] = {}
_GRAPH_BRIDGE_LOCK = threading.RLock()
_runtime_lifecycle_mgr = _LazySingletonProxy(
    lambda: memory_optimizer.get_runtime_lifecycle_manager()  # noqa: PLW0108  # Late lookup preserves lazy module proxy and monkeypatching
)
_RUNTIME_SSE_LOCK = threading.Lock()
_MAX_RUNTIME_SSE_CLIENTS = 8
_RUNTIME_SSE_WAIT_SLICE_SEC = 0.5
_CHAT_SSE_LOCK = threading.Lock()
_MAX_CHAT_SSE_CLIENTS = 16
_HUB_QUEUE_SSE_LOCK = threading.Lock()
_MAX_HUB_QUEUE_SSE_CLIENTS = 8
_MODEL_SWITCH_SEQ_LOCK = threading.Lock()
_MODEL_SWITCH_SEQ = 0


def _wake_runtime_lifecycle_waiters() -> None:
    """Wakes any threads blocked in _runtime_lifecycle_mgr.wait_for_change."""
    try:
        mgr: Any
        if isinstance(_runtime_lifecycle_mgr, _LazySingletonProxy):
            mgr = _runtime_lifecycle_mgr._peek_resolved()
        else:
            mgr = _runtime_lifecycle_mgr
        if mgr is None:
            return
        wake_fn = getattr(mgr, "wake_waiters", None)
        if callable(wake_fn):
            wake_fn()
            return
        cond = getattr(mgr, "_cond", None)
        if cond is not None:
            with cond:
                cond.notify_all()
    except Exception:
        _log.debug(
            "_wake_runtime_lifecycle_waiters: failed to wake lifecycle waiters",
            exc_info=True,
        )


class RuntimeTelemetryBroadcaster:
    """Single-producer telemetry broadcaster shared across /api/system/runtime_stream clients.

    Starts sampling only when at least one subscriber is attached and stops cleanly once
    the subscriber count reaches zero. Never holds broadcaster locks across hardware probes
    or client socket writes/flushes.
    """

    def __init__(
        self,
        idle_interval_sec: float = 4.0,
        transition_interval_sec: float = 1.0,
        cache_max_age_sec: float = 5.0,
        max_buffered_frames: int = 16,
    ) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._idle_interval_sec = float(idle_interval_sec)
        self._transition_interval_sec = float(transition_interval_sec)
        self._cache_max_age_sec = float(cache_max_age_sec)
        self._subscribers: int = 0
        self._worker: threading.Thread | None = None
        self._worker_gen: int = 0
        self._closed: bool = False
        self._seq: int = 0
        self._session_seq_floor: int = 0
        self._frames: deque[tuple[int, bytes]] = deque(maxlen=max_buffered_frames)
        self._latest_snapshot: dict[str, Any] | None = None
        self._latest_snapshot_mono: float = 0.0
        self._latest_telemetry_frame: bytes | None = None
        self._latest_lifecycle_ver: int = 0
        self._latest_sig: tuple[Any, ...] | None = None

    def active_subscriber_count(self) -> int:
        with self._lock:
            return self._subscribers

    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def subscribe(self) -> bool:
        """Attaches a subscriber and starts the shared producer thread if needed."""
        with self._lock:
            if self._closed:
                return False
            self._subscribers += 1
            if self._worker is None or not self._worker.is_alive():
                self._worker_gen += 1
                gen = self._worker_gen
                self._session_seq_floor = self._seq
                self._latest_snapshot = None
                self._latest_snapshot_mono = 0.0
                self._latest_telemetry_frame = None
                self._latest_sig = None
                worker = threading.Thread(
                    target=self._producer_loop,
                    args=(gen,),
                    name="pai-runtime-telemetry-broadcaster",
                    daemon=True,
                )
                self._worker = worker
                worker.start()
            return True

    def unsubscribe(self) -> None:
        """Detaches a subscriber and stops the producer when subscriber count reaches zero."""
        should_wake = False
        with self._lock:
            self._subscribers = max(0, self._subscribers - 1)
            if self._subscribers == 0:
                should_wake = True
                self._cond.notify_all()
        if should_wake:
            _wake_runtime_lifecycle_waiters()

    def wait_for_initial(
        self, timeout: float = 0.5
    ) -> tuple[int | None, bytes | None, bool]:
        """Returns the current session's latest telemetry frame, waiting up to timeout."""
        with self._lock:
            if self._closed:
                return None, None, True
            if (
                self._latest_telemetry_frame is not None
                and self._seq > self._session_seq_floor
            ):
                return self._seq, self._latest_telemetry_frame, False
            self._cond.wait(timeout=max(0.05, float(timeout)))
            if self._closed:
                return None, None, True
            if (
                self._latest_telemetry_frame is not None
                and self._seq > self._session_seq_floor
            ):
                return self._seq, self._latest_telemetry_frame, False
            return None, None, False

    def wait_for_next(
        self, after_seq: int, timeout: float = 0.5
    ) -> tuple[list[bytes], int, bool]:
        """Waits for published frames newer than after_seq without holding locks during I/O."""
        with self._lock:
            if self._closed:
                return [], after_seq, True
            if self._seq <= after_seq:
                self._cond.wait(timeout=max(0.05, float(timeout)))
            if self._closed:
                return [], after_seq, True
            if self._seq <= after_seq:
                return [], after_seq, False
            if (
                self._frames
                and self._frames[0][0] > after_seq + 1
                and self._latest_telemetry_frame is not None
            ):
                return [self._latest_telemetry_frame], self._seq, False
            batch = [frame for seq, frame in self._frames if seq > after_seq]
            return batch, self._seq, False

    def get_fresh_snapshot(
        self, max_age_sec: float | None = None
    ) -> dict[str, Any] | None:
        """Returns a shallow copy of the latest cached snapshot if active and fresh."""
        ttl = (
            self._cache_max_age_sec
            if max_age_sec is None
            else max(0.0, float(max_age_sec))
        )
        cur_ver = _runtime_lifecycle_mgr.version
        with self._lock:
            if self._subscribers <= 0 or self._latest_snapshot is None:
                return None
            if (time.monotonic() - self._latest_snapshot_mono) > ttl:
                return None
            if self._latest_lifecycle_ver != cur_ver:
                return None
            return dict(self._latest_snapshot)

    def shutdown(self, wait_timeout: float = 1.0) -> None:
        """Stops the broadcaster producer thread cleanly on server/process shutdown."""
        with self._lock:
            self._closed = True
            worker = self._worker
            self._cond.notify_all()
        _wake_runtime_lifecycle_waiters()
        if (
            worker is not None
            and worker.is_alive()
            and worker is not threading.current_thread()
        ):
            worker.join(timeout=max(0.05, float(wait_timeout)))

    def reset(self) -> None:
        """Resets broadcaster state (primarily for test isolation)."""
        with self._lock:
            self._closed = False
            if self._subscribers == 0:
                self._latest_snapshot = None
                self._latest_snapshot_mono = 0.0
                self._latest_telemetry_frame = None
                self._latest_sig = None

    def _should_stop_locked(self, gen: int) -> bool:
        """Returns True and atomically clears self._worker if this producer should exit.

        Must be called while holding self._lock so a concurrent subscribe() cannot observe
        an exiting worker as still alive between lock release on break and finally.
        """
        if self._closed or self._subscribers <= 0 or self._worker_gen != gen:
            if self._worker_gen == gen:
                self._worker = None
            return True
        return False

    def _producer_loop(self, gen: int) -> None:
        first_tick = True
        last_ver = 0
        last_sig: tuple[Any, ...] | None = None
        try:
            while True:
                with self._lock:
                    if self._should_stop_locked(gen):
                        break

                active_transition = False
                new_ver = last_ver
                if not first_tick:
                    active_transition = _runtime_lifecycle_mgr.state in (
                        "LOADING",
                        "EVICTING",
                    )
                    wait_s = (
                        self._transition_interval_sec
                        if active_transition
                        else self._idle_interval_sec
                    )
                    new_ver = _runtime_lifecycle_mgr.wait_for_change(
                        last_ver, timeout=wait_s
                    )
                    with self._lock:
                        if self._should_stop_locked(gen):
                            break

                try:
                    sc_mgr = _get_active_sidecar_manager()
                    snap = _runtime_lifecycle_mgr.get_snapshot(sidecar_mgr=sc_mgr)
                except Exception:
                    _log.debug(
                        "RuntimeTelemetryBroadcaster snapshot probe failed",
                        exc_info=True,
                    )
                    time.sleep(0.25)
                    continue

                snap["loading_model"] = (
                    _LOADING_MODEL_PROVIDER()
                    if _LOADING_MODEL_PROVIDER is not None
                    else None
                )
                snap["preload_error"] = (
                    _PRELOAD_ERROR_PROVIDER()
                    if _PRELOAD_ERROR_PROVIDER is not None
                    else None
                )
                preload_err = snap.get("preload_error")
                preload_err_ts = (
                    preload_err.get("timestamp")
                    if isinstance(preload_err, dict)
                    else None
                )
                snap_ver = int(snap.get("version") or 0)
                cur_sig = (
                    snap.get("state"),
                    snap.get("active_model"),
                    snap.get("progress_pct"),
                    snap.get("vram_used_mb"),
                    snap.get("vram_total_mb"),
                    round(float(snap.get("avail_ram_mb") or 0.0) / 64.0),
                    tuple(snap.get("active_engines") or ()),
                    snap.get("loading_model"),
                    preload_err_ts,
                )
                validate_sse_event(
                    "telemetry", snap, stream="/api/system/runtime_stream"
                )
                telemetry_frame = f"event: telemetry\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n".encode()
                emit_telemetry = (
                    first_tick
                    or new_ver != last_ver
                    or snap_ver != last_ver
                    or active_transition
                    or cur_sig != last_sig
                )
                publish_frame = (
                    telemetry_frame if emit_telemetry else b": heartbeat\n\n"
                )
                last_ver = snap_ver if snap_ver > 0 else max(new_ver, last_ver)
                last_sig = cur_sig
                first_tick = False

                with self._lock:
                    if self._should_stop_locked(gen):
                        break
                    self._seq += 1
                    self._latest_snapshot = snap
                    self._latest_snapshot_mono = time.monotonic()
                    self._latest_telemetry_frame = telemetry_frame
                    self._latest_lifecycle_ver = last_ver
                    self._latest_sig = cur_sig
                    self._frames.append((self._seq, publish_frame))
                    self._cond.notify_all()
        finally:
            with self._lock:
                if self._worker_gen == gen:
                    self._worker = None
                self._cond.notify_all()


_runtime_telemetry_broadcaster = RuntimeTelemetryBroadcaster()


def _shutdown_runtime_telemetry_resources() -> None:
    """Cleanly shuts down the runtime telemetry broadcaster and probe worker pool."""
    try:
        _runtime_telemetry_broadcaster.shutdown(wait_timeout=1.0)
    except Exception:
        _log.debug(
            "_shutdown_runtime_telemetry_resources: failed to shut down broadcaster",
            exc_info=True,
        )
    try:
        mod: Any
        if isinstance(memory_optimizer, _LazyModuleProxy):
            mod = memory_optimizer._peek_resolved()
            if mod is None:
                mod = sys.modules.get("research.memory_optimizer") or sys.modules.get(
                    "memory_optimizer"
                )
        else:
            mod = memory_optimizer
        if mod is not None:
            shutdown_fn = getattr(mod, "shutdown_default_probe_pool", None)
            if callable(shutdown_fn):
                shutdown_fn(wait=False)
    except Exception:
        _log.debug(
            "_shutdown_runtime_telemetry_resources: failed to shut down probe pool",
            exc_info=True,
        )


atexit.register(_shutdown_runtime_telemetry_resources)


def _flush_graph_bridge_cache_on_shutdown() -> None:
    """Flushes any pending background graph snapshots for cached bridges on clean exit."""
    with _GRAPH_BRIDGE_LOCK:
        bridges = list(_GRAPH_BRIDGE_CACHE.values())
    for bridge in bridges:
        try:
            flush_fn = getattr(bridge, "flush_compaction", None)
            if callable(flush_fn):
                flush_fn(timeout=5.0)
        except Exception:
            _log.debug(
                "_flush_graph_bridge_cache_on_shutdown: failed to flush graph bridge",
                exc_info=True,
            )


atexit.register(_flush_graph_bridge_cache_on_shutdown)


def _is_cloud_or_auto_model_name(model_name: str) -> bool:
    low = (model_name or "").strip().lower()
    if not low or low == "auto" or low.startswith("cloud:"):
        return True
    try:
        for cm in list_available_cloud_models():
            cm_name = str(cm.get("model") or cm.get("model_name") or "").strip().lower()
            if cm_name == low:
                return True
    except Exception:
        _log.debug(
            "_is_cloud_or_auto_model_name: failed to query configured cloud models",
            exc_info=True,
        )
    return False


def _validate_model_name_param(model_name: str) -> tuple[bool, str]:
    """Rejects control characters or oversized model identifiers."""
    if len(model_name) > 200:
        return False, "Model name exceeds maximum length."
    if any(ord(c) < 32 or ord(c) == 127 for c in model_name):
        return False, "Control characters rejected in model name."
    return True, ""


def _trigger_local_model_load_lifecycle(model_name: str, preload: bool = True) -> None:
    """Emits RuntimeLifecycleManager transitions when switching to a local model."""
    global _MODEL_SWITCH_SEQ
    with _MODEL_SWITCH_SEQ_LOCK:
        _MODEL_SWITCH_SEQ += 1
        my_seq = _MODEL_SWITCH_SEQ

    if _is_cloud_or_auto_model_name(model_name):
        # Do not attempt Ollama preload for Auto or cloud models; reconcile existing local state
        _runtime_lifecycle_mgr.get_snapshot(sidecar_mgr=_get_active_sidecar_manager())
        return

    low = model_name.lower()
    engine = "llama.cpp" if ("gguf" in low or "bonsai" in low) else "ollama"
    _runtime_lifecycle_mgr.begin_load(
        model_name,
        engine=engine,
        progress_pct=15,
        message=f"Loading {model_name}...",
    )

    if not preload:
        _runtime_lifecycle_mgr.mark_resident(model_name, engine=engine)
        return

    def _warmup_worker() -> None:
        def _is_current() -> bool:
            with _MODEL_SWITCH_SEQ_LOCK:
                return _MODEL_SWITCH_SEQ == my_seq

        try:
            if not _is_current():
                return
            _runtime_lifecycle_mgr.update_load_progress(
                40, f"Checking {engine} residency for {model_name}..."
            )
            if engine == "ollama":
                loaded = memory_optimizer.list_loaded_ollama_models(timeout=0.8)
                if any(m.lower() == low for m in loaded):
                    if _is_current():
                        _runtime_lifecycle_mgr.update_load_progress(
                            90, f"{model_name} already resident in VRAM"
                        )
                        _runtime_lifecycle_mgr.mark_resident(
                            model_name, engine="ollama"
                        )
                    return
                if not _is_current():
                    return
                _runtime_lifecycle_mgr.update_load_progress(
                    65, f"Allocating weights for {model_name}..."
                )
                payload = json.dumps(
                    {"model": model_name, "prompt": "", "stream": False}
                ).encode("utf-8")
                req = urllib.request.Request(
                    "http://127.0.0.1:11434/api/generate",
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "HUGUR-Runtime/1.0",
                    },
                    method="POST",
                )
                with _open_ollama_loopback(req, timeout=25.0) as resp:
                    resp.read(4096)
                if _is_current():
                    _runtime_lifecycle_mgr.mark_resident(model_name, engine="ollama")
            else:
                if _is_current():
                    _runtime_lifecycle_mgr.mark_resident(model_name, engine=engine)
        except Exception as exc:
            if _is_current():
                _runtime_lifecycle_mgr.mark_error(
                    f"Load failed for {model_name}: {exc}", model_name=model_name
                )

    t = threading.Thread(
        target=_warmup_worker, name=f"hugur-model-load-{my_seq}", daemon=True
    )
    t.start()


class _DeepHardwareSnapshotCoordinator:
    """Thread-safe single-flight coordinator with a short monotonic TTL for deep hardware snapshots."""

    def __init__(self, ttl_sec: float = 1.5) -> None:
        self.ttl_sec = float(ttl_sec)
        self._lock = threading.Lock()
        self._cached_snap: dict[str, Any] | None = None
        self._cached_at: float = 0.0
        self._in_flight: dict[str, Any] | None = None
        self._generation: int = 0

    def get(self, *, cpu_sample_ms: int = 15, fresh: bool = False) -> dict[str, Any]:
        while True:
            waiter: dict[str, Any] | None = None
            is_leader = False
            start_gen = 0
            with self._lock:
                now = time.monotonic()
                if (
                    not fresh
                    and self._cached_snap is not None
                    and (now - self._cached_at) < self.ttl_sec
                ):
                    return copy.deepcopy(self._cached_snap)
                if not fresh and self._in_flight is not None:
                    waiter = self._in_flight
                elif self._in_flight is None:
                    start_gen = self._generation
                    waiter = {
                        "event": threading.Event(),
                        "result": None,
                        "error": None,
                    }
                    self._in_flight = waiter
                    is_leader = True
                else:
                    # fresh=True while another probe is already in-flight: run an independent live probe
                    start_gen = self._generation
                    is_leader = False
                    waiter = None

            if waiter is not None and not is_leader:
                waiter["event"].wait()
                if waiter["error"] is not None:
                    raise waiter["error"]
                if waiter["result"] is not None:
                    return copy.deepcopy(waiter["result"])
                continue

            if is_leader and waiter is not None:
                try:
                    snap = hardware_deep_probe.get_deep_hardware_snapshot(
                        cpu_sample_ms=cpu_sample_ms
                    )
                except BaseException as exc:
                    with self._lock:
                        waiter["error"] = exc
                        if self._in_flight is waiter:
                            self._in_flight = None
                        waiter["event"].set()
                    raise
                with self._lock:
                    if self._generation == start_gen:
                        self._cached_snap = copy.deepcopy(snap)
                        self._cached_at = time.monotonic()
                    waiter["result"] = snap
                    if self._in_flight is waiter:
                        self._in_flight = None
                    waiter["event"].set()
                return copy.deepcopy(snap)

            # Independent fresh probe path when another probe was already in-flight
            snap = hardware_deep_probe.get_deep_hardware_snapshot(
                cpu_sample_ms=cpu_sample_ms
            )
            with self._lock:
                if self._generation == start_gen:
                    self._cached_snap = copy.deepcopy(snap)
                    self._cached_at = time.monotonic()
            return copy.deepcopy(snap)

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._cached_snap = None
            self._cached_at = 0.0
            self._in_flight = None


_DEEP_HW_SNAPSHOT_COORDINATOR = _DeepHardwareSnapshotCoordinator(ttl_sec=1.5)


def _get_shared_deep_hardware_snapshot(
    cpu_sample_ms: int = 15, fresh: bool = False
) -> dict[str, Any]:
    return _DEEP_HW_SNAPSHOT_COORDINATOR.get(cpu_sample_ms=cpu_sample_ms, fresh=fresh)


def _extract_cowork_str(
    body: Any,
    field: str,
    *,
    required: bool = False,
    allow_null: bool = False,
    default: str = "",
) -> tuple[str, str | None]:
    """Safely extract and trim a string field from a Cowork JSON body."""
    if not isinstance(body, dict) or field not in body:
        if required:
            return "", f"Missing required field '{field}'."
        return default, None

    raw = body.get(field)
    if raw is None:
        if required or not allow_null:
            return "", f"Field '{field}' must be a non-empty string."
        return default, None

    if not isinstance(raw, str):
        return "", f"Field '{field}' must be a string."

    trimmed = raw.strip()
    if not trimmed:
        if required or not allow_null:
            return "", f"Field '{field}' must be a non-empty string."
        return default, None

    return trimmed, None


def _extract_cowork_str_list(body: Any, field: str) -> tuple[list[str], str | None]:
    """Safely extract an optional list of non-empty trimmed strings from a JSON body."""
    if not isinstance(body, dict) or field not in body or body.get(field) is None:
        return [], None

    raw = body.get(field)
    if not isinstance(raw, list):
        return [], f"Field '{field}' must be a list of strings."

    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return [], f"All items in '{field}' must be strings."
        trimmed = item.strip()
        if trimmed:
            result.append(trimmed)
    return result, None


def _publish_cowork_event(task_id: str, action: str = "update") -> None:
    """Publish a Cowork task state transition over the multiplexed SSE bus."""
    try:
        task_obj = _cowork_orchestrator.get_task(task_id) if task_id else None
        if task_obj is None:
            return
        task_dict = asdict(task_obj)
        st = str(task_dict.get("status") or "").upper()
        is_terminal = st in ("COMPLETED", "FAILED", "CANCELLED")
        _bridge_event_bus.publish(
            "cowork",
            {
                "action": action,
                "task_id": task_dict.get("task_id", task_id),
                "status": st,
                "title": task_dict.get("title", ""),
                "mode": task_dict.get("mode", ""),
                "task": task_dict,
            },
            background_eligible=is_terminal,
        )
    except Exception:
        _log.debug("_publish_cowork_event failed", exc_info=True)
