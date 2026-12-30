"""Centralized mutable runtime state store for the HUGUR Desktop Bridge.

All mutable runtime scalars and caches shared across ``desktop/bridge/`` modules
live on the single :data:`bridge_state` instance of :class:`BridgeState`, paired
with the ``threading.Lock`` objects that guard them.  This eliminates split-state
bugs caused by copying module globals by value across bridge submodules.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any

# Signed release slot invariant: never emit .pyc files under desktop/bridge/.
sys.dont_write_bytecode = True


def _default_bridge_port() -> int:
    raw = os.environ.get("HUGUR_BRIDGE_PORT") or os.environ.get(
        "PAI_BRIDGE_PORT", "8765"
    )
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 8765


def _default_active_model() -> str:
    return os.environ.get("PAI_ACTIVE_MODEL", "llama3.2:3b")


# Mapping from legacy module-level global names (34 total) to BridgeState field names.
LEGACY_STATE_ATTR_MAP: dict[str, str] = {
    "PORT": "port",
    "_ACTIVE_CHAT_SSE_CLIENTS": "active_chat_sse_clients",
    "_ACTIVE_HUB_QUEUE_SSE_CLIENTS": "active_hub_queue_sse_clients",
    "_ACTIVE_RUNTIME_SSE_CLIENTS": "active_runtime_sse_clients",
    "_CURRENT_ACTIVE_MODEL": "current_active_model",
    "_CURRENT_ACTIVE_OLLAMA_PATH": "current_active_ollama_path",
    "_HARDWARE_CACHE": "hardware_cache",
    "_HARDWARE_CACHE_TS": "hardware_cache_ts",
    "_LAST_OLLAMA_STATUS_MESSAGE": "last_ollama_status_message",
    "_LAST_OLLAMA_SWITCH_RESULT": "last_ollama_switch_result",
    "_LOADING_MODEL_GENERATION": "loading_model_generation",
    "_LOADING_MODEL_NAME": "loading_model_name",
    "_LOADING_MODEL_RUNTIME": "loading_model_runtime",
    "_LOADING_MODEL_STARTED_AT": "loading_model_started_at",
    "_LOCAL_MODELS_CACHE": "local_models_cache",
    "_LOCAL_MODELS_CACHE_TS": "local_models_cache_ts",
    "_LOCAL_MODELS_GENERATION": "local_models_generation",
    "_LOCAL_MODELS_INFLIGHT": "local_models_inflight",
    "_MEMORY_ENABLED": "memory_enabled",
    "_MODEL_SWITCH_SEQ": "model_switch_seq",
    "_OLLAMA_BOOT_THREAD": "ollama_boot_thread",
    "_OLLAMA_PROBE_CACHE_TS": "ollama_probe_cache_ts",
    "_OLLAMA_PROBE_CACHE_VALUE": "ollama_probe_cache_value",
    "_OLLAMA_PROBE_GENERATION": "ollama_probe_generation",
    "_OLLAMA_PROBE_INFLIGHT": "ollama_probe_inflight",
    "_OLLAMA_VISION_GENERATION": "ollama_vision_generation",
    "_PENDING_PRELOAD_REQUEST": "pending_preload_request",
    "_PRELOAD_ERROR_STATE": "preload_error_state",
    "_PRELOAD_WORKER_ACTIVE": "preload_worker_active",
    "_PRELOAD_WORKER_THREAD": "preload_worker_thread",
    "_PRESET_SEED_DONE": "preset_seed_done",
    "_SUPERVISOR_LATEST_RUN_ID": "supervisor_latest_run_id",
    "_TEAM_LATEST_RUN_ID": "team_latest_run_id",
    "_desktop_control_enabled": "desktop_control_enabled",
}


class BridgeState:
    """Single source of truth for mutable runtime state across ``desktop/bridge/``."""

    def __init__(self) -> None:
        # Thread-safety locks paired with the state groups they protect.
        # Locks are created once and preserved across reset() calls.
        self.port_lock = threading.Lock()
        self.desktop_control_lock = threading.Lock()
        self.runtime_sse_lock = threading.Lock()
        self.chat_sse_lock = threading.Lock()
        self.hub_queue_sse_lock = threading.Lock()
        self.model_switch_seq_lock = threading.Lock()
        self.active_model_lock = threading.Lock()
        self.model_preload_lock = threading.Lock()
        self.ollama_boot_lock = threading.Lock()
        self.ollama_probe_cache_lock = threading.Lock()
        self.ollama_vision_cache_lock = threading.Lock()
        self.local_models_cache_lock = threading.Lock()
        self.hardware_cache_lock = threading.Lock()
        self.memory_enabled_lock = threading.Lock()
        self.preset_seed_lock = threading.Lock()
        self.team_runs_lock = threading.Lock()
        self.supervisor_runs_lock = threading.Lock()

        # Server & PC Control Mode
        self.port: int = _default_bridge_port()
        self.desktop_control_enabled: bool = False

        # SSE client counters & model switch sequence
        self.active_runtime_sse_clients: int = 0
        self.active_chat_sse_clients: int = 0
        self.active_hub_queue_sse_clients: int = 0
        self.model_switch_seq: int = 0

        # Active model & memory preference
        self.current_active_model: str = _default_active_model()
        self.memory_enabled: bool = True

        # Model preload coordinator state (guarded by model_preload_lock)
        self.loading_model_name: str | None = None
        self.loading_model_runtime: str | None = None
        self.loading_model_started_at: float = 0.0
        self.loading_model_generation: int = 0
        self.preload_worker_active: bool = False
        self.preload_worker_thread: threading.Thread | None = None
        self.pending_preload_request: tuple[int, str, str, Path | None] | None = None
        self.preload_error_state: dict[str, Any] | None = None

        # Ollama daemon lifecycle & diagnostics (guarded by ollama_boot_lock)
        self.current_active_ollama_path: str | None = None
        self.ollama_boot_thread: threading.Thread | None = None
        self.last_ollama_status_message: str = ""
        self.last_ollama_switch_result: dict[str, Any] | None = None

        # Ollama liveness & vision probe caches
        self.ollama_probe_cache_value: bool | None = None
        self.ollama_probe_cache_ts: float = 0.0
        self.ollama_probe_inflight: bool = False
        self.ollama_probe_generation: int = 0
        self.ollama_vision_generation: int = 0

        # Local models scan cache (guarded by local_models_cache_lock)
        self.local_models_cache: tuple[list[dict[str, Any]], bool] | None = None
        self.local_models_cache_ts: float = 0.0
        self.local_models_generation: int = 0
        self.local_models_inflight: threading.Event | None = None

        # Hardware detection cache (guarded by hardware_cache_lock)
        self.hardware_cache: dict[str, Any] | None = None
        self.hardware_cache_ts: float = 0.0

        # Preset seeding & AI Team / Supervisor run tracking
        self.preset_seed_done: bool = False
        self.team_latest_run_id: str = ""
        self.supervisor_latest_run_id: str = ""

    def _default_for_field(self, field_name: str) -> Any:
        if field_name == "port":
            return _default_bridge_port()
        if field_name == "current_active_model":
            return _default_active_model()
        if field_name == "memory_enabled":
            return True
        if field_name in (
            "desktop_control_enabled",
            "preload_worker_active",
            "ollama_probe_inflight",
            "preset_seed_done",
        ):
            return False
        if field_name in (
            "active_runtime_sse_clients",
            "active_chat_sse_clients",
            "active_hub_queue_sse_clients",
            "model_switch_seq",
            "loading_model_generation",
            "ollama_probe_generation",
            "ollama_vision_generation",
            "local_models_generation",
        ):
            return 0
        if field_name in (
            "loading_model_started_at",
            "ollama_probe_cache_ts",
            "local_models_cache_ts",
            "hardware_cache_ts",
        ):
            return 0.0
        if field_name in (
            "last_ollama_status_message",
            "team_latest_run_id",
            "supervisor_latest_run_id",
        ):
            return ""
        if field_name in (
            "loading_model_name",
            "loading_model_runtime",
            "preload_worker_thread",
            "pending_preload_request",
            "preload_error_state",
            "current_active_ollama_path",
            "ollama_boot_thread",
            "last_ollama_switch_result",
            "ollama_probe_cache_value",
            "local_models_cache",
            "local_models_inflight",
            "hardware_cache",
        ):
            return None
        raise AttributeError(f"Unknown BridgeState field: {field_name!r}")

    def reset_field(self, field_name: str) -> None:
        """Restore a single state field to its default value."""
        setattr(self, field_name, self._default_for_field(field_name))

    def reset(self) -> None:
        """Restore all 34 mutable runtime state fields to default values.

        Lock instances are intentionally preserved so callers holding references
        to lock attributes remain synchronized.
        """
        with self.port_lock:
            self.port = _default_bridge_port()
        with self.desktop_control_lock:
            self.desktop_control_enabled = False
        with self.runtime_sse_lock:
            self.active_runtime_sse_clients = 0
        with self.chat_sse_lock:
            self.active_chat_sse_clients = 0
        with self.hub_queue_sse_lock:
            self.active_hub_queue_sse_clients = 0
        with self.model_switch_seq_lock:
            self.model_switch_seq = 0
        with self.active_model_lock:
            self.current_active_model = _default_active_model()
        with self.memory_enabled_lock:
            self.memory_enabled = True
        with self.model_preload_lock:
            self.loading_model_name = None
            self.loading_model_runtime = None
            self.loading_model_started_at = 0.0
            self.loading_model_generation = 0
            self.preload_worker_active = False
            self.preload_worker_thread = None
            self.pending_preload_request = None
            self.preload_error_state = None
        with self.ollama_boot_lock:
            self.current_active_ollama_path = None
            self.ollama_boot_thread = None
            self.last_ollama_status_message = ""
            self.last_ollama_switch_result = None
        with self.ollama_probe_cache_lock:
            self.ollama_probe_cache_value = None
            self.ollama_probe_cache_ts = 0.0
            self.ollama_probe_inflight = False
            self.ollama_probe_generation = 0
        with self.ollama_vision_cache_lock:
            self.ollama_vision_generation = 0
        with self.local_models_cache_lock:
            self.local_models_cache = None
            self.local_models_cache_ts = 0.0
            self.local_models_generation = 0
            self.local_models_inflight = None
        with self.hardware_cache_lock:
            self.hardware_cache = None
            self.hardware_cache_ts = 0.0
        with self.preset_seed_lock:
            self.preset_seed_done = False
        with self.team_runs_lock:
            self.team_latest_run_id = ""
        with self.supervisor_runs_lock:
            self.supervisor_latest_run_id = ""


bridge_state = BridgeState()
