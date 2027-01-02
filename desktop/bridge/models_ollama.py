# ruff: noqa: E402
"""Ollama daemon lifecycle, health/vision probe caches, async preload, and installed model scanning."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True


from .events import (
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
    _runtime_telemetry_broadcaster,
    _wake_runtime_lifecycle_waiters,
    register_preload_state_providers,
)
from .lazy import (
    LOCAL_IMAGE_MODEL_CATALOG,
    OLLAMA_LOOPBACK_ENDPOINT,
    SidecarRuntimeManager,
    _open_ollama_loopback,
    append_log,
    fetch_ollama_tags,
    get_user_config_path,
    is_cloud_model,
    load_user_config,
    memory_optimizer,
    model_resource_manager,
    platform_ops,
    probe_ollama_endpoint,
    set_active_cloud_model,
)
from .logging_store import _log
from .models_config import (
    _EMBEDDING_MODEL_TOKENS,
    _get_saved_hw_resource_profile,
    _lookup_saved_model_load_override,
    _model_names_match,
    get_external_gguf_roots,
    get_installed_image_models,
    get_known_storage_roots,
    get_model_storage_path,
    get_pai_config_path,
)
from .models_vision import (
    _has_cloud_vision_model_available,
    _invalidate_ollama_vision_cache,
    _prefetch_ollama_vision_capabilities,
    is_model_vision_capable,
)
from .singletons import _get_active_sidecar_manager, _gguf_indexer
from .state import runtime_state

_CURRENT_ACTIVE_MODEL: str = os.environ.get("PAI_ACTIVE_MODEL", "llama3.2:3b")


def get_current_model() -> str:
    return _CURRENT_ACTIVE_MODEL


def set_current_model(m: str) -> None:
    global _CURRENT_ACTIVE_MODEL
    _CURRENT_ACTIVE_MODEL = m
    os.environ["PAI_ACTIVE_MODEL"] = m
    if is_cloud_model(m):
        set_active_cloud_model(m)


_VIRTUAL_MODEL_PRESETS = {"auto", "auto:fast", "auto:smart", "fusion"}
_MODEL_PRELOAD_LOCK = threading.Lock()
_LOADING_MODEL_NAME: str | None = None
_LOADING_MODEL_RUNTIME: str | None = None
_LOADING_MODEL_STARTED_AT: float = 0.0
_LOADING_MODEL_TTL_SEC: float = 180.0
_LOADING_MODEL_GENERATION: int = 0
_PRELOAD_WORKER_ACTIVE: bool = False
_PRELOAD_WORKER_THREAD: threading.Thread | None = None
_PENDING_PRELOAD_REQUEST: tuple[int, str, str, Path | None, bool] | None = None
_PRELOAD_ERROR_STATE: dict[str, Any] | None = None


_VALID_PRELOAD_ERROR_CODES = frozenset(
    {"oom", "runtime_unreachable", "timeout", "model_not_found", "unknown"}
)


def _classify_preload_error(exc: Any, runtime: str = "") -> tuple[str, str]:
    """Classify a preload exception into (error_code, user_friendly_message)."""
    raw = str(exc or "").strip()
    if isinstance(exc, urllib.error.HTTPError):
        try:
            payload = json.loads(exc.read(4096).decode("utf-8", errors="replace"))
            if isinstance(payload, dict) and isinstance(payload.get("error"), str):
                raw = payload["error"].strip()[:400]
        except (OSError, ValueError, UnicodeError):
            pass
    low = raw.lower()
    rt_label = "Ollama" if runtime == "ollama" else (runtime or "Local runtime")

    if any(
        tok in low
        for tok in (
            "connection refused",
            "winerror 10061",
            "failed to establish a new connection",
            "cannot assign requested address",
            "remotedisconnected",
            "connection reset",
            "runtime unreachable",
        )
    ):
        return "runtime_unreachable", f"{rt_label} runtime unreachable on localhost."
    if any(tok in low for tok in ("timed out", "timeout")):
        return "timeout", f"Timed out waiting for {rt_label} to warm model weights."
    if any(
        tok in low
        for tok in (
            "out of memory",
            "cuda error",
            "insufficient memory",
            "requires more system memory",
            "not enough memory",
            "not enough gpu vram",
            "vram",
        )
    ):
        return "oom", "Not enough GPU VRAM or system RAM to load this model."
    if "404" in low or "not found" in low:
        return (
            "model_not_found",
            f"Model not found in {rt_label}. Re-install or verify the model tag.",
        )

    # Strip traceback frames and internal paths, keeping only a clean first line.
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    clean = ""
    for ln in lines:
        if ln.startswith(("Traceback ", 'File "', "During handling of")):
            continue
        clean = ln
        break
    if not clean:
        return "unknown", f"Failed to warm model in {rt_label}."
    if len(clean) > 180:
        clean = clean[:177].rstrip() + "..."
    return "unknown", clean


def _sanitize_preload_error_message(exc: Any, runtime: str = "") -> str:
    """Convert raw preload exceptions into concise, user-friendly plain language."""
    _, message = _classify_preload_error(exc, runtime=runtime)
    return message


def _build_preload_recovery_actions(
    model_name: str, runtime: str, error_code: str
) -> list[dict[str, Any]]:
    """Build bounded one-click recovery actions for OOM preload failures."""
    if error_code != "oom":
        return []

    eff_ctx: int | None = None
    eff_ngl: int | None = None
    saved_override: dict[str, Any] = {}
    try:
        cfg_d = load_user_config(get_user_config_path())
    except Exception:
        _log.debug(
            "_build_preload_recovery_actions load_user_config suppressed",
            exc_info=True,
        )
        cfg_d = {}

    _, saved_override = _lookup_saved_model_load_override(cfg_d, model_name)

    try:
        gguf_path, size_gb = _resolve_gguf_model_metadata(model_name)
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
        prof = _get_saved_hw_resource_profile()
        solved = model_resource_manager.solve_optimal_runtime_profile(
            model_name=model_name,
            weight_gb=size_gb,
            hw_snapshot=snap,
            gguf_path=gguf_path,
            profile=prof,
            overrides=saved_override or None,
        )
        arch_d = solved.get("arch") if isinstance(solved.get("arch"), dict) else {}
        total_layers = int(arch_d.get("num_layers") or 32)
        if solved.get("recommended_ctx_size") is not None:
            eff_ctx = int(solved["recommended_ctx_size"])
        if solved.get("offload_layers_actual") is not None:
            eff_ngl = int(solved["offload_layers_actual"])
        elif solved.get("n_gpu_layers") is not None:
            eff_ngl = min(total_layers, int(solved["n_gpu_layers"]))
    except Exception:
        _log.debug(
            "_build_preload_recovery_actions solve_optimal_runtime_profile fallback",
            exc_info=True,
        )

    if eff_ctx is None and isinstance(saved_override.get("ctx_size"), int):
        eff_ctx = int(saved_override["ctx_size"])
    if eff_ngl is None and isinstance(saved_override.get("n_gpu_layers"), int):
        eff_ngl = int(saved_override["n_gpu_layers"])

    actions: list[dict[str, Any]] = []
    if eff_ctx is not None and eff_ctx > 512:
        next_ctx = max(512, eff_ctx // 2)
        actions.append(
            {
                "id": "lower_context",
                "label": f"Retry with Lower Context ({next_ctx})",
                "overrides": {"ctx_size": next_ctx},
            }
        )
    if runtime != "ollama" and eff_ngl is not None and eff_ngl > 0:
        next_ngl = max(0, eff_ngl // 2)
        actions.append(
            {
                "id": "reduce_gpu_offload",
                "label": f"Offload Fewer Layers ({next_ngl})",
                "overrides": {"n_gpu_layers": next_ngl},
            }
        )
    actions.append(
        {
            "id": "open_load_settings",
            "label": "Open Load Settings",
        }
    )
    return actions


def _record_preload_error(
    model_name: str,
    runtime: str,
    error_message: Any,
    *,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Store structured preload failure state under _MODEL_PRELOAD_LOCK."""
    global _PRELOAD_ERROR_STATE
    classified_code, sanitized_msg = _classify_preload_error(
        error_message, runtime=runtime
    )
    resolved_code = (
        error_code if error_code in _VALID_PRELOAD_ERROR_CODES else classified_code
    )
    recovery_actions = _build_preload_recovery_actions(
        model_name, runtime, resolved_code
    )
    entry = {
        "model": model_name,
        "runtime": runtime,
        "error_code": resolved_code,
        "message": sanitized_msg,
        "recovery_actions": recovery_actions,
        "timestamp": round(time.time(), 3),
    }
    with _MODEL_PRELOAD_LOCK:
        _PRELOAD_ERROR_STATE = entry
    _wake_runtime_lifecycle_waiters()
    return {
        **entry,
        "recovery_actions": [
            {
                **act,
                **(
                    {"overrides": dict(act["overrides"])}
                    if isinstance(act.get("overrides"), dict)
                    else {}
                ),
            }
            for act in recovery_actions
        ],
    }


def _get_preload_error() -> dict[str, Any] | None:
    """Return the latest structured preload error, or None."""
    with _MODEL_PRELOAD_LOCK:
        if _PRELOAD_ERROR_STATE is None:
            return None
        entry = dict(_PRELOAD_ERROR_STATE)
        raw_actions = _PRELOAD_ERROR_STATE.get("recovery_actions")
        entry["recovery_actions"] = (
            [
                {
                    **act,
                    **(
                        {"overrides": dict(act["overrides"])}
                        if isinstance(act.get("overrides"), dict)
                        else {}
                    ),
                }
                for act in raw_actions
                if isinstance(act, dict)
            ]
            if isinstance(raw_actions, list)
            else []
        )
        return entry


def _clear_preload_error(
    expected_model: str | None = None,
    expected_runtime: str | None = None,
) -> bool:
    """Clear stored preload error unconditionally or when model/runtime matches."""
    global _PRELOAD_ERROR_STATE
    cleared = False
    with _MODEL_PRELOAD_LOCK:
        if _PRELOAD_ERROR_STATE is None:
            return False
        if expected_model is None and expected_runtime is None:
            _PRELOAD_ERROR_STATE = None
            cleared = True
        elif expected_model is not None:
            if _model_names_match(
                str(_PRELOAD_ERROR_STATE.get("model") or ""), expected_model
            ):
                _PRELOAD_ERROR_STATE = None
                cleared = True
        elif str(_PRELOAD_ERROR_STATE.get("runtime") or "") == expected_runtime:
            _PRELOAD_ERROR_STATE = None
            cleared = True
    if cleared:
        _wake_runtime_lifecycle_waiters()
    return cleared


def _build_memory_status_payload_dict(
    include_apps: bool = False,
    use_broadcaster_cache: bool = False,
) -> dict[str, Any]:
    """Build unified memory status payload shared by HTTP and SSE endpoints."""
    if not include_apps and use_broadcaster_cache:
        cached_snap = _runtime_telemetry_broadcaster.get_fresh_snapshot()
        if cached_snap is not None:
            cached_snap["loading_model"] = _get_loading_model()
            cached_snap["preload_error"] = _get_preload_error()
            return {"success": True, **cached_snap}
    st_mem = memory_optimizer.get_memory_optimizer_status(
        sidecar_mgr=_get_active_sidecar_manager(),
        include_top_apps=include_apps,
    )
    st_mem["loading_model"] = _get_loading_model()
    st_mem["preload_error"] = _get_preload_error()
    return {"success": True, **st_mem}


def _compute_memory_event_key(memory_payload: dict[str, Any]) -> tuple[Any, ...]:
    """Compute bounded change-detection key for SSE memory updates."""
    vram_used = memory_payload.get("vram_used_mb")
    vram_used_bucket = round(float(vram_used) / 64.0) if vram_used is not None else None
    preload_err = memory_payload.get("preload_error")
    preload_err_ts = (
        preload_err.get("timestamp") if isinstance(preload_err, dict) else None
    )
    return (
        round(float(memory_payload.get("avail_ram_mb") or 0) / 100.0),
        vram_used_bucket,
        tuple(memory_payload.get("active_engines") or ()),
        memory_payload.get("loading_model"),
        preload_err_ts,
    )


def _publish_memory_status_event() -> None:
    """Publish an immediate memory status event on _bridge_event_bus."""
    try:
        payload = _build_memory_status_payload_dict(include_apps=False)
        _bridge_event_bus.publish("memory", payload)
    except Exception:
        _log.debug("_publish_memory_status_event suppressed", exc_info=True)


def _get_loading_model() -> str | None:
    """Returns the model name currently warming into VRAM/RAM, or None."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    with _MODEL_PRELOAD_LOCK:
        if (
            _LOADING_MODEL_NAME
            and (time.time() - _LOADING_MODEL_STARTED_AT) > _LOADING_MODEL_TTL_SEC
        ):
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
        return _LOADING_MODEL_NAME


def _clear_loading_model(
    expected_model: str | None = None,
    expected_generation: int | None = None,
    expected_runtime: str | None = None,
) -> bool:
    """Clears loading_model state unconditionally or only if generation/model/runtime matches."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    global _LOADING_MODEL_GENERATION, _PENDING_PRELOAD_REQUEST
    with _MODEL_PRELOAD_LOCK:
        if expected_generation is not None:
            if _LOADING_MODEL_GENERATION != expected_generation:
                return False
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            return True
        if expected_model is None and expected_runtime is None:
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            _PENDING_PRELOAD_REQUEST = None
            _LOADING_MODEL_GENERATION += 1
            return True
        if expected_model is not None:
            if _LOADING_MODEL_NAME and _model_names_match(
                _LOADING_MODEL_NAME, expected_model
            ):
                _LOADING_MODEL_NAME = None
                _LOADING_MODEL_RUNTIME = None
                _LOADING_MODEL_STARTED_AT = 0.0
                _LOADING_MODEL_GENERATION += 1
                if _PENDING_PRELOAD_REQUEST and _model_names_match(
                    _PENDING_PRELOAD_REQUEST[1], expected_model
                ):
                    _PENDING_PRELOAD_REQUEST = None
                return True
            return False
        if _LOADING_MODEL_NAME and _LOADING_MODEL_RUNTIME == expected_runtime:
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            _LOADING_MODEL_GENERATION += 1
            if (
                _PENDING_PRELOAD_REQUEST
                and _PENDING_PRELOAD_REQUEST[2] == expected_runtime
            ):
                _PENDING_PRELOAD_REQUEST = None
            return True
        return False


def _resolve_local_model_runtime(
    model_name: str,
    sidecar_mgr: SidecarRuntimeManager | None = None,
) -> tuple[str, Path | None]:
    """Classifies model_name as ('ollama', None), ('llama.cpp', Path), or ('non_local', None)."""
    clean = (model_name or "").strip()
    image_tags = {
        "cloudflare-flux-schnell",
        "pollinations-flux",
        "hf-flux-schnell",
        "sd-turbo",
        "flux-1-schnell-q4",
    }
    if (
        not clean
        or clean.lower() in _VIRTUAL_MODEL_PRESETS
        or clean.lower() in image_tags
        or is_cloud_model(clean)
    ):
        return "non_local", None
    mgr = sidecar_mgr or _get_active_sidecar_manager()
    try:
        for entry in mgr.list_installed_gguf_models():
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                return "llama.cpp", p if p.is_file() else None
    except Exception as exc:
        append_log(
            f"[Preload] Failed to inspect installed GGUF models for '{clean}': {exc}"
        )
    if "ternary-bonsai" in clean.lower() or clean.lower().endswith(".gguf"):
        return "llama.cpp", None
    return "ollama", None


def _preload_local_model_worker(
    model_name: str,
    runtime: str,
    gguf_path: Path | None,
    force_restart: bool = False,
) -> None:
    """Background worker that warms local model weights into VRAM/RAM."""
    try:
        if runtime == "llama.cpp":
            mgr = _get_active_sidecar_manager()
            if force_restart:
                mgr.ensure_llama_server(
                    model_path=gguf_path,
                    timeout=90.0,
                    force_restart=True,
                )
            else:
                mgr.ensure_llama_server(
                    model_path=gguf_path,
                    timeout=90.0,
                )
        elif runtime == "ollama":
            payload = json.dumps(
                {"model": model_name, "prompt": "", "stream": False}
            ).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "HUGUR-Preload/1.0",
                },
                method="POST",
            )
            with _open_ollama_loopback(req, timeout=120.0):
                pass
    except Exception as exc:
        append_log(f"[Preload] Failed to warm model '{model_name}' ({runtime}): {exc}")
        raise


def _preload_coordinator_loop() -> None:
    """Single-flight bounded preload loop: runs one warm at a time and coalesces switches."""
    global _PRELOAD_WORKER_ACTIVE, _PRELOAD_WORKER_THREAD, _PENDING_PRELOAD_REQUEST
    try:
        while True:
            with _MODEL_PRELOAD_LOCK:
                req = _PENDING_PRELOAD_REQUEST
                _PENDING_PRELOAD_REQUEST = None
                if req is None:
                    _PRELOAD_WORKER_ACTIVE = False
                    _PRELOAD_WORKER_THREAD = None
                    return
                if len(req) == 5:
                    gen, model_name, runtime, gguf_path, force_restart = req
                else:
                    gen, model_name, runtime, gguf_path = req
                    force_restart = False
            _publish_memory_status_event()
            _wake_runtime_lifecycle_waiters()
            preload_failed = False
            preload_err = ""
            preload_err_code = "unknown"
            try:
                if force_restart:
                    _preload_local_model_worker(
                        model_name, runtime, gguf_path, force_restart=True
                    )
                else:
                    _preload_local_model_worker(model_name, runtime, gguf_path)
            except Exception as exc:
                preload_failed = True
                preload_err_code, preload_err = _classify_preload_error(
                    exc, runtime=runtime
                )
                append_log(
                    f"[Preload] Coordinator error for '{model_name}' ({runtime}): {exc}"
                )
            finally:
                if _clear_loading_model(expected_generation=gen):
                    if preload_failed:
                        _record_preload_error(
                            model_name,
                            runtime,
                            preload_err,
                            error_code=preload_err_code,
                        )
                        _runtime_lifecycle_mgr.mark_error(
                            f"Preload failed: {preload_err}", model_name=model_name
                        )
                    else:
                        _clear_preload_error()
                        _runtime_lifecycle_mgr.mark_resident(model_name, engine=runtime)
                    _publish_memory_status_event()
    finally:
        with _MODEL_PRELOAD_LOCK:
            _PRELOAD_WORKER_ACTIVE = False
            _PRELOAD_WORKER_THREAD = None


def _start_async_model_preload(model_name: str, force_restart: bool = False) -> bool:
    """Starts bounded single-flight async weight warming for a local Ollama or llama.cpp model."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    global _LOADING_MODEL_GENERATION, _PRELOAD_ERROR_STATE
    global _PRELOAD_WORKER_ACTIVE, _PRELOAD_WORKER_THREAD, _PENDING_PRELOAD_REQUEST
    runtime, gguf_path = _resolve_local_model_runtime(model_name)
    if runtime == "non_local":
        return False
    spawn_thread: threading.Thread | None = None
    with _MODEL_PRELOAD_LOCK:
        _PRELOAD_ERROR_STATE = None
        if (
            not force_restart
            and _PRELOAD_WORKER_ACTIVE
            and _LOADING_MODEL_NAME
            and _model_names_match(_LOADING_MODEL_NAME, model_name)
            and _PENDING_PRELOAD_REQUEST is None
        ):
            _LOADING_MODEL_STARTED_AT = time.time()
            return True
        _LOADING_MODEL_GENERATION += 1
        gen = _LOADING_MODEL_GENERATION
        _LOADING_MODEL_NAME = model_name
        _LOADING_MODEL_RUNTIME = runtime
        _LOADING_MODEL_STARTED_AT = time.time()
        _PENDING_PRELOAD_REQUEST = (
            gen,
            model_name,
            runtime,
            gguf_path,
            bool(force_restart),
        )
        if not _PRELOAD_WORKER_ACTIVE:
            _PRELOAD_WORKER_ACTIVE = True
            spawn_thread = threading.Thread(
                target=_preload_coordinator_loop,
                name="hugur_model_preload",
                daemon=True,
            )
            _PRELOAD_WORKER_THREAD = spawn_thread
    if spawn_thread is not None:
        try:
            spawn_thread.start()
        except Exception:
            with _MODEL_PRELOAD_LOCK:
                _PRELOAD_WORKER_ACTIVE = False
                _PRELOAD_WORKER_THREAD = None
                _PENDING_PRELOAD_REQUEST = None
                if _LOADING_MODEL_GENERATION == gen:
                    _LOADING_MODEL_NAME = None
                    _LOADING_MODEL_RUNTIME = None
                    _LOADING_MODEL_STARTED_AT = 0.0
            raise
    return True


_CURRENT_ACTIVE_OLLAMA_PATH: str | None = None
_OLLAMA_BOOT_LOCK = threading.Lock()
_OLLAMA_BOOT_THREAD: threading.Thread | None = None


def _get_ollama_service_manager():
    try:
        from research.service_manager import OllamaServiceManager
    except ImportError:
        from service_manager import OllamaServiceManager  # type: ignore[no-redef]
    return OllamaServiceManager.get_instance()


def get_last_ollama_status_message() -> str:
    """Return the latest actionable Ollama lifecycle status message (if any)."""
    return runtime_state.last_ollama_status_message


def _trigger_ollama_background_boot(timeout: float = 8.0) -> bool:
    """Start Ollama asynchronously in a single lock-guarded daemon thread.

    Returns True when a new boot thread is started, or False if one is already running.
    """
    global _OLLAMA_BOOT_THREAD
    with _OLLAMA_BOOT_LOCK:
        if _OLLAMA_BOOT_THREAD is not None and _OLLAMA_BOOT_THREAD.is_alive():
            return False

        def _boot_worker() -> None:
            try:
                ensure_ollama_server(timeout=timeout)
            except Exception:
                _log.debug("Background Ollama boot thread failed", exc_info=True)

        thread = threading.Thread(
            target=_boot_worker,
            name="hugur-ollama-boot",
            daemon=True,
        )
        _OLLAMA_BOOT_THREAD = thread
        thread.start()
        return True


_OLLAMA_PROBE_CACHE_LOCK = threading.Lock()
_OLLAMA_PROBE_CACHE_VALUE: bool | None = None
_OLLAMA_PROBE_CACHE_TS: float = 0.0
_OLLAMA_PROBE_INFLIGHT: bool = False
_OLLAMA_PROBE_GENERATION: int = 0
_OLLAMA_PROBE_TTL_SEC: float = 5.0
_OLLAMA_PROBE_STALE_MAX_SEC: float = 15.0


def _reset_ollama_probe_cache() -> None:
    """Clear the cached Ollama liveness probe state (used by tests)."""
    global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
    global _OLLAMA_PROBE_INFLIGHT, _OLLAMA_PROBE_GENERATION
    with _OLLAMA_PROBE_CACHE_LOCK:
        _OLLAMA_PROBE_CACHE_VALUE = None
        _OLLAMA_PROBE_CACHE_TS = 0.0
        _OLLAMA_PROBE_INFLIGHT = False
        _OLLAMA_PROBE_GENERATION += 1


def _check_ollama_online(timeout: float = 0.5) -> bool:
    """Fast loopback probe checking whether the local Ollama daemon is responding."""
    try:
        try:
            from research.service_manager import OllamaServiceManager
        except ImportError:
            from service_manager import OllamaServiceManager  # type: ignore[no-redef]
        return bool(OllamaServiceManager.get_instance().is_running(timeout=timeout))
    except Exception:
        _log.debug("_check_ollama_online probe failed", exc_info=True)
        return False


def _schedule_ollama_probe_refresh(timeout: float = 0.5) -> bool:
    """Trigger at most one background Ollama liveness probe (single-flight bounded)."""
    global _OLLAMA_PROBE_INFLIGHT
    with _OLLAMA_PROBE_CACHE_LOCK:
        if _OLLAMA_PROBE_INFLIGHT:
            return False
        _OLLAMA_PROBE_INFLIGHT = True
        gen = _OLLAMA_PROBE_GENERATION

    def _probe_worker() -> None:
        global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
        global _OLLAMA_PROBE_INFLIGHT
        online = False
        try:
            online = bool(_check_ollama_online(timeout=timeout))
        except Exception:
            _log.debug("Background Ollama health probe failed", exc_info=True)
            online = False
        finally:
            with _OLLAMA_PROBE_CACHE_LOCK:
                if _OLLAMA_PROBE_GENERATION == gen:
                    _OLLAMA_PROBE_CACHE_VALUE = online
                    _OLLAMA_PROBE_CACHE_TS = time.monotonic()
                    _OLLAMA_PROBE_INFLIGHT = False

    thread = threading.Thread(
        target=_probe_worker,
        name="hugur-ollama-probe",
        daemon=True,
    )
    try:
        thread.start()
    except Exception:
        with _OLLAMA_PROBE_CACHE_LOCK:
            if _OLLAMA_PROBE_GENERATION == gen:
                _OLLAMA_PROBE_INFLIGHT = False
        _log.debug("Failed to start background Ollama probe thread", exc_info=True)
        return False
    return True


def _get_ollama_health_state(
    *, allow_blocking: bool = True, timeout: float = 0.5
) -> tuple[bool, str]:
    """Return ``(ollama_online, probe_state)`` with bounded freshness semantics.

    When ``allow_blocking=True`` (used by direct ``GET /api/status``), runs a live
    probe and updates the shared cache.

    When ``allow_blocking=False`` (used by SSE snapshots and periodic refreshes),
    never blocks the SSE handler thread:
    - ``"pending"``: cold cache, single-flight background probe scheduled, fail-closed ``False``.
    - ``"fresh"``: cached probe within ``_OLLAMA_PROBE_TTL_SEC``.
    - ``"stale"``: cached probe within ``_OLLAMA_PROBE_STALE_MAX_SEC``; background refresh scheduled.
    - ``"expired"``: cached probe older than ``_OLLAMA_PROBE_STALE_MAX_SEC``; fail-closed ``False``,
      background refresh scheduled.
    """
    global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
    if allow_blocking:
        online = bool(_check_ollama_online(timeout=timeout))
        with _OLLAMA_PROBE_CACHE_LOCK:
            _OLLAMA_PROBE_CACHE_VALUE = online
            _OLLAMA_PROBE_CACHE_TS = time.monotonic()
        return online, "fresh"

    now = time.monotonic()
    with _OLLAMA_PROBE_CACHE_LOCK:
        cached_val = _OLLAMA_PROBE_CACHE_VALUE
        cached_ts = _OLLAMA_PROBE_CACHE_TS

    if cached_val is None:
        _schedule_ollama_probe_refresh(timeout=timeout)
        return False, "pending"

    age = max(0.0, now - cached_ts)
    if age < _OLLAMA_PROBE_TTL_SEC:
        return bool(cached_val), "fresh"

    _schedule_ollama_probe_refresh(timeout=timeout)
    if age < _OLLAMA_PROBE_STALE_MAX_SEC:
        return bool(cached_val), "stale"
    return False, "expired"


def _spawn_ollama_daemon(models_path: str, timeout: float = 8.0) -> bool:
    """Delegate Ollama service lifecycle to research.service_manager.OllamaServiceManager (FINDING-10)."""
    global _CURRENT_ACTIVE_OLLAMA_PATH
    target_dir = str(Path(models_path).resolve())
    os.environ["OLLAMA_MODELS"] = target_dir
    try:
        mgr = _get_ollama_service_manager()
        if mgr.is_running():
            _CURRENT_ACTIVE_OLLAMA_PATH = target_dir
            runtime_state.last_ollama_status_message = ""
            return True
        ok = mgr.start_service(readiness_timeout=timeout)
        if ok:
            _CURRENT_ACTIVE_OLLAMA_PATH = target_dir
            runtime_state.last_ollama_status_message = ""
        return ok
    except Exception as exc:
        msg = f"OllamaServiceManager delegation failed ({exc})."
        runtime_state.last_ollama_status_message = msg
        append_log(f"[Ollama] {msg}")
        return False


def is_ollama_running(timeout: float = 0.8) -> bool:
    """Fast, read-only loopback probe to check whether Ollama is listening on 127.0.0.1:11434."""
    for endpoint in (
        "http://127.0.0.1:11434/api/version",
        "http://127.0.0.1:11434/api/tags",
    ):
        try:
            req = urllib.request.Request(
                endpoint, headers={"User-Agent": "HUGUR-Desktop/1.5"}
            )
            with _open_ollama_loopback(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            _log.debug("is_ollama_running probe failed for %s", endpoint, exc_info=True)
    return False


def ensure_ollama_server(
    timeout: float = 8.0, custom_models_path: str | None = None
) -> bool:
    """Ensure Ollama daemon is running on 127.0.0.1:11434 pointing to desired models path."""
    global _CURRENT_ACTIVE_OLLAMA_PATH
    runtime_state.last_ollama_status_message = ""
    models_dir = custom_models_path or get_model_storage_path()
    resolved_models = str(Path(models_dir).resolve())
    runtime_state.last_ollama_switch_result = None

    # Check if Ollama is currently online
    is_online = probe_ollama_endpoint(
        str(OLLAMA_LOOPBACK_ENDPOINT),
        path="/api/version",
        timeout=1.0,
        headers={"User-Agent": "HUGUR-Desktop/1.5"},
    )
    if not is_online:
        is_online = probe_ollama_endpoint(
            str(OLLAMA_LOOPBACK_ENDPOINT),
            path="/api/tags",
            timeout=1.0,
            headers={"User-Agent": "HUGUR-Desktop/1.5"},
        )
        if not is_online:
            _log.debug("Ollama /api/tags probe failed")

    # If custom_models_path is provided and different from the currently running daemon path, stop & respawn it
    if is_online:
        if custom_models_path and _CURRENT_ACTIVE_OLLAMA_PATH != resolved_models:
            try:
                mgr = _get_ollama_service_manager()
            except Exception:
                mgr = None

            if (
                sys.platform.startswith("linux")
                and mgr is not None
                and callable(getattr(mgr, "switch_model_storage", None))
            ):
                try:
                    switch_res = mgr.switch_model_storage(
                        resolved_models, readiness_timeout=timeout
                    )
                    if isinstance(switch_res, dict):
                        runtime_state.last_ollama_switch_result = switch_res
                        if switch_res.get("ok"):
                            _CURRENT_ACTIVE_OLLAMA_PATH = resolved_models
                            return True
                        if switch_res.get("requires_remediation"):
                            runtime_state.last_ollama_status_message = str(
                                switch_res.get("remediation") or ""
                            )
                            return False
                except Exception as exc:
                    append_log(f"[Ollama] Linux storage switch failed ({exc}).")

            stopped, stop_msg = platform_ops.stop_ollama_for_storage_switch(
                mgr,
                resolved_models,
                port_release_timeout=5.0,
            )
            if not stopped:
                runtime_state.last_ollama_status_message = stop_msg
                append_log(f"[Ollama] {stop_msg}")
                _log.warning("[Ollama] %s", stop_msg)
                return False
            is_online = False
        else:
            _CURRENT_ACTIVE_OLLAMA_PATH = resolved_models

    if is_online:
        return True

    return _spawn_ollama_daemon(resolved_models, timeout=timeout)


def detect_local_embedding_model() -> str | None:
    """Return an installed local Ollama or GGUF embedding model name, or None."""
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            explicit = str(cfg.get("rag_embedding_model") or "").strip()
            if explicit:
                return explicit
    except Exception:
        _log.debug(
            "detect_local_embedding_model: failed reading desktop_config.json",
            exc_info=True,
        )

    try:
        models, _ = get_all_installed_local_models()
        for m in models:
            raw_name = str(m.get("name") or "").strip()
            low = raw_name.lower()
            if raw_name and any(tok in low for tok in _EMBEDDING_MODEL_TOKENS):
                return raw_name
    except Exception:
        _log.debug(
            "detect_local_embedding_model: failed scanning local models",
            exc_info=True,
        )
    return None


def get_local_rag_embedding_status() -> dict[str, Any]:
    """Return local embedding availability for the Documents & Collections UI."""
    model = detect_local_embedding_model()
    return {
        "available": bool(model),
        "model": model or "",
        "mode": "vector" if model else "fts5_bm25",
        "recommended_model": "nomic-embed-text",
    }


def _get_local_rag_embedding_model_name() -> str | None:
    """Return the active local embedding model name without running inference."""
    return detect_local_embedding_model()


_LOCAL_MODELS_CACHE_LOCK = threading.Lock()
_LOCAL_MODELS_CACHE: tuple[list[dict[str, Any]], bool] | None = None
_LOCAL_MODELS_CACHE_TS: float = 0.0
_LOCAL_MODELS_CACHE_TTL: float = 10.0
_LOCAL_MODELS_NEGATIVE_TTL: float = 3.0
_LOCAL_MODELS_INFLIGHT: threading.Event | None = None
_LOCAL_MODELS_GENERATION: int = 0
_LOCAL_MODELS_CACHE_INVALIDATORS: list[Callable[[], None]] = []


def _register_local_models_cache_invalidator(fn: Callable[[], None]) -> None:
    """Register an additional cache-invalidation callback invoked by invalidate_local_models_cache."""
    with _LOCAL_MODELS_CACHE_LOCK:
        if fn not in _LOCAL_MODELS_CACHE_INVALIDATORS:
            _LOCAL_MODELS_CACHE_INVALIDATORS.append(fn)


def invalidate_local_models_cache() -> None:
    """Invalidate cached local model discovery results so the next read rescans."""
    global _LOCAL_MODELS_CACHE, _LOCAL_MODELS_CACHE_TS, _LOCAL_MODELS_GENERATION
    with _LOCAL_MODELS_CACHE_LOCK:
        _LOCAL_MODELS_CACHE = None
        _LOCAL_MODELS_CACHE_TS = 0.0
        _LOCAL_MODELS_GENERATION += 1
        invalidators = list(_LOCAL_MODELS_CACHE_INVALIDATORS)
    _invalidate_ollama_vision_cache()
    for inv in invalidators:
        inv()


def _materialize_local_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return fresh shallow copies of cached model dicts with up-to-date is_active flags."""
    current = get_current_model()
    return [{**m, "is_active": m.get("name", "") == current} for m in models]


def _scan_installed_local_models() -> tuple[list[dict[str, Any]], bool]:
    """Scan local models from Ollama /api/tags, disk manifests (~/.ollama/models/manifests), and local image models."""
    models_dict: dict[str, dict[str, Any]] = {}
    ollama_online = False

    # 1. Probe Ollama live endpoint
    try:
        data = fetch_ollama_tags(
            str(OLLAMA_LOOPBACK_ENDPOINT),
            timeout=1.5,
            headers={"User-Agent": "HUGUR-Desktop/1.5"},
        )
        for m in data.get("models", []):
            name = m.get("name", "")
            if not name:
                continue
            size_gb = round(m.get("size", 0) / (1024**3), 2)
            models_dict[name.lower()] = {
                "name": name,
                "size_gb": size_gb,
                "modified_at": m.get("modified_at", ""),
                "is_active": False,
            }
        ollama_online = True
    except Exception:
        _log.debug(
            "get_all_installed_local_models (line 1633) suppressed exception",
            exc_info=True,
        )

    # 2. Disk manifest scanning across active configured directory + known persistent roots
    storage_path = get_model_storage_path()
    scan_cfg: dict[str, Any] = {}
    cfg_path = get_pai_config_path()
    if cfg_path.is_file():
        try:
            loaded_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded_cfg, dict):
                scan_cfg = loaded_cfg
        except Exception:
            _log.debug(
                "_scan_installed_local_models failed reading desktop_config.json",
                exc_info=True,
            )
    known_roots = get_known_storage_roots(cfg=scan_cfg)
    external_gguf_roots = get_external_gguf_roots(cfg=scan_cfg)
    manifest_dirs = [Path(storage_path) / "manifests"]
    for extra_r in known_roots:
        manifest_dirs.append(Path(extra_r) / "manifests")
    manifest_dirs.append(Path.home() / ".ollama" / "models" / "manifests")
    seen_dirs = set()
    for m_dir in manifest_dirs:
        try:
            m_res = m_dir.resolve()
            if m_res in seen_dirs or not m_res.is_dir():
                continue
            seen_dirs.add(m_res)
            blobs_dir = m_res.parent / "blobs"
            for f in m_res.rglob("*"):
                if f.is_file():
                    try:
                        rel = f.relative_to(m_res)
                        parts = rel.parts
                        if len(parts) >= 3:
                            model_name = parts[-2]
                            tag = parts[-1]
                            full_name = f"{model_name}:{tag}"
                            if full_name.lower() in models_dict:
                                continue
                            m_data = json.loads(f.read_text(encoding="utf-8"))
                            layers = m_data.get("layers", [])
                            # Grounding check: verify that model weight blobs actually exist on disk!
                            has_real_blobs = False
                            size_bytes = 0
                            for l in layers:  # noqa: E741
                                l_digest = l.get("digest", "")
                                l_size = l.get("size", 0)
                                size_bytes += l_size
                                if l_size > 50 * 1024 * 1024 and l_digest:
                                    clean_digest = l_digest.replace(":", "-")
                                    blob_path = blobs_dir / clean_digest
                                    if (
                                        blob_path.is_file()
                                        and blob_path.stat().st_size > 0
                                    ):
                                        has_real_blobs = True
                            if not has_real_blobs and layers:
                                continue
                            size_gb = round(size_bytes / (1024**3), 2)
                            m_time = time.strftime(
                                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.stat().st_mtime)
                            )
                            models_dict[full_name.lower()] = {
                                "name": full_name,
                                "size_gb": size_gb,
                                "modified_at": m_time,
                                "is_active": False,
                            }
                    except Exception:
                        _log.debug(
                            "get_all_installed_local_models (line 1684) suppressed exception",
                            exc_info=True,
                        )
        except Exception:
            _log.debug(
                "get_all_installed_local_models (line 1686) suppressed exception",
                exc_info=True,
            )

    if models_dict:
        _prefetch_ollama_vision_capabilities(
            models_dict.values(), allow_ollama_probe=ollama_online
        )
        for entry in models_dict.values():
            entry["supports_vision"] = is_model_vision_capable(
                entry["name"],
                allow_ollama_probe=ollama_online,
                model_meta=entry,
            )

    # 3. Merge locally installed image synthesis models (stable-diffusion.cpp GGUF/safetensors + free presets)
    active_sc = SidecarRuntimeManager(
        storage_root=storage_path,
        extra_roots=known_roots,
        external_gguf_roots=external_gguf_roots,
    )
    disk_img_models = active_sc.list_installed_local_image_models()
    disk_img_tags = {
        im.get("tag", "").lower() for im in disk_img_models if im.get("tag")
    }
    local_catalog_img_tags = {m["name"].lower() for m in LOCAL_IMAGE_MODEL_CATALOG}
    filtered_registered_imgs = [
        im
        for im in get_installed_image_models()
        if im.get("tag", "").lower() not in local_catalog_img_tags
        or im.get("tag", "").lower() in disk_img_tags
    ]
    for im in disk_img_models + filtered_registered_imgs:
        tag = im.get("tag", "")
        if tag and tag.lower() not in models_dict:
            models_dict[tag.lower()] = {
                "name": tag,
                "size_gb": im.get(
                    "size_gb",
                    0.0
                    if "pollinations" in tag.lower()
                    or "hf-flux" in tag.lower()
                    or "cloudflare" in tag.lower()
                    else 2.3,
                ),
                "modified_at": "",
                "is_active": False,
                "model_type": "image",
                "runtime": im.get("runtime", "stable-diffusion.cpp"),
                "category": im.get("category", "Image Synthesis (Local)"),
            }

    # 4. Merge local GGUF models (managed storage, linked external GGUF folders, and indexed watch folders) for llama.cpp sidecar
    for gm in active_sc.list_installed_gguf_models():
        gname = gm.get("name", "")
        if gname and gname.lower() not in models_dict:
            is_ext = bool(gm.get("is_external", False) or gm.get("external", False))
            gguf_entry: dict[str, Any] = {
                "name": gname,
                "path": gm.get("path", ""),
                "size_gb": gm.get("size_gb", 7.67),
                "file_size_gb": gm.get("file_size_gb", gm.get("size_gb", 7.67)),
                "modified_at": "",
                "is_active": False,
                "model_type": "text",
                "runtime": gm.get("runtime", "llama.cpp"),
                "quantization": gm.get("quantization") or "GGUF",
                "is_external": is_ext,
                "external": is_ext,
                "source_root": gm.get("source_root", ""),
                "mmproj_path": gm.get("mmproj_path", ""),
                "watch_folder": gm.get("watch_folder", ""),
                "category": gm.get(
                    "category", "Coding & Agentic Reasoning (Ternary 27B)"
                ),
            }
            if gm.get("arch"):
                gguf_entry["arch"] = gm["arch"]
            if gm.get("native_ctx"):
                gguf_entry["native_ctx"] = gm["native_ctx"]
            models_dict[gname.lower()] = gguf_entry

    model_list = sorted(list(models_dict.values()), key=lambda x: x["name"])
    return model_list, ollama_online


def get_all_installed_local_models(
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Return locally installed models and Ollama online status with TTL caching and single-flight coalescing."""
    global _LOCAL_MODELS_CACHE, _LOCAL_MODELS_CACHE_TS, _LOCAL_MODELS_INFLIGHT

    while True:
        wait_event: threading.Event | None = None
        cached_hit: tuple[list[dict[str, Any]], bool] | None = None
        with _LOCAL_MODELS_CACHE_LOCK:
            if not force_refresh and _LOCAL_MODELS_CACHE is not None:
                cached_models, cached_online = _LOCAL_MODELS_CACHE
                ttl = (
                    _LOCAL_MODELS_CACHE_TTL
                    if cached_online
                    else _LOCAL_MODELS_NEGATIVE_TTL
                )
                if (time.monotonic() - _LOCAL_MODELS_CACHE_TS) < ttl:
                    cached_hit = (cached_models, cached_online)
            if cached_hit is None:
                if _LOCAL_MODELS_INFLIGHT is not None:
                    wait_event = _LOCAL_MODELS_INFLIGHT
                else:
                    inflight_event = threading.Event()
                    _LOCAL_MODELS_INFLIGHT = inflight_event
                    scan_gen = _LOCAL_MODELS_GENERATION
                    break
        if cached_hit is not None:
            return _materialize_local_models(cached_hit[0]), cached_hit[1]
        if wait_event is not None:
            wait_event.wait()

    model_list: list[dict[str, Any]] = []
    ollama_online = False
    scan_ok = False
    try:
        model_list, ollama_online = _scan_installed_local_models()
        scan_ok = True
    finally:
        with _LOCAL_MODELS_CACHE_LOCK:
            if scan_ok and _LOCAL_MODELS_GENERATION == scan_gen:
                _LOCAL_MODELS_CACHE = (model_list, ollama_online)
                _LOCAL_MODELS_CACHE_TS = time.monotonic()
            if _LOCAL_MODELS_INFLIGHT is inflight_event:
                _LOCAL_MODELS_INFLIGHT = None
            inflight_event.set()

    return _materialize_local_models(model_list), ollama_online


def _resolve_gguf_model_metadata(model_name: str) -> tuple[Path | None, float]:
    """Resolves a local GGUF model name to (gguf_path, size_gb) across installed and indexed libraries."""
    clean = str(model_name or "").strip()
    if not clean:
        return None, 4.0
    try:
        mgr = _get_active_sidecar_manager()
        for entry in mgr.list_installed_gguf_models():
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                sz = float(entry.get("size_gb") or entry.get("file_size_gb") or 0.0)
                if sz <= 0.0 and p.is_file():
                    sz = max(0.1, round(p.stat().st_size / (1024**3), 2))
                return (p if p.is_file() else None), (sz if sz > 0.0 else 4.0)
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata installed lookup suppressed", exc_info=True
        )
    try:
        for entry in _gguf_indexer.list_indexed_models(include_fit=False):
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                sz = float(entry.get("size_gb") or 0.0)
                if sz <= 0.0 and p.is_file():
                    sz = max(0.1, round(p.stat().st_size / (1024**3), 2))
                return (p if p.is_file() else None), (sz if sz > 0.0 else 4.0)
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata indexed lookup suppressed", exc_info=True
        )
    try:
        local_models, _ = get_all_installed_local_models()
        for entry in local_models:
            if _model_names_match(str(entry.get("name") or ""), clean):
                p_raw = entry.get("path")
                p_opt: Path | None = Path(str(p_raw)) if p_raw else None
                sz = float(entry.get("size_gb") or entry.get("file_size_gb") or 0.0)
                if sz <= 0.0 and p_opt is not None and p_opt.is_file():
                    sz = max(0.1, round(p_opt.stat().st_size / (1024**3), 2))
                return (p_opt if (p_opt is not None and p_opt.is_file()) else None), (
                    sz if sz > 0.0 else 4.0
                )
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata local lookup suppressed", exc_info=True
        )
    return None, 4.0


def is_vision_model_installed() -> bool:
    """Returns True if any local or configured cloud multimodal vision model is available."""
    models, ollama_online = get_all_installed_local_models()
    for m in models:
        if m.get("supports_vision") is True:
            return True

    _prefetch_ollama_vision_capabilities(models, allow_ollama_probe=ollama_online)
    for m in models:
        name = m.get("name", "")
        if is_model_vision_capable(
            name, allow_ollama_probe=ollama_online, model_meta=m
        ):
            return True

    # Also allow image uploads when internet is enabled and a cloud vision model is configured
    return _has_cloud_vision_model_available()


def _read_loading_model_provider() -> str | None:
    return _get_loading_model()


def _read_preload_error_provider() -> dict[str, Any] | None:
    return _get_preload_error()


register_preload_state_providers(
    _read_loading_model_provider,
    _read_preload_error_provider,
)
