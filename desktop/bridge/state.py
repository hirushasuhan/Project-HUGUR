"""Shared, lock-guarded runtime state for the HUGUR Desktop Loopback Bridge.

Centralizes mutable cross-module runtime flags, diagnostics, and SSE client
counters into a single ``BridgeRuntimeState`` container so every bridge domain
module, route handler, and the ``desktop.bridge_server`` compatibility facade
observe the exact same live values without module-level ``global`` rebinding.
"""

from __future__ import annotations

import os
import sys
import threading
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


class BridgeRuntimeState:
    """Thread-safe container for mutable cross-module bridge runtime state."""

    def __init__(self, *, port: int | None = None) -> None:
        self._lock = threading.RLock()
        self._desktop_control_enabled: bool = False
        self._last_ollama_status_message: str = ""
        self._last_ollama_switch_result: dict[str, Any] | None = None
        self._team_latest_run_id: str = ""
        self._supervisor_latest_run_id: str = ""
        self._port: int = _default_bridge_port() if port is None else int(port)
        self._active_chat_sse_clients: int = 0
        self._active_runtime_sse_clients: int = 0
        self._active_hub_queue_sse_clients: int = 0
        self._hardware_cache: dict[str, Any] | None = None
        self._hardware_cache_ts: float = 0.0
        self._bridge_server_file: str | None = None

    @property
    def desktop_control_enabled(self) -> bool:
        with self._lock:
            return self._desktop_control_enabled

    @desktop_control_enabled.setter
    def desktop_control_enabled(self, value: bool) -> None:
        with self._lock:
            self._desktop_control_enabled = bool(value)

    @property
    def last_ollama_status_message(self) -> str:
        with self._lock:
            return self._last_ollama_status_message

    @last_ollama_status_message.setter
    def last_ollama_status_message(self, value: str) -> None:
        with self._lock:
            self._last_ollama_status_message = str(value)

    @property
    def last_ollama_switch_result(self) -> dict[str, Any] | None:
        with self._lock:
            return self._last_ollama_switch_result

    @last_ollama_switch_result.setter
    def last_ollama_switch_result(self, value: dict[str, Any] | None) -> None:
        with self._lock:
            self._last_ollama_switch_result = value

    @property
    def team_latest_run_id(self) -> str:
        with self._lock:
            return self._team_latest_run_id

    @team_latest_run_id.setter
    def team_latest_run_id(self, value: str) -> None:
        with self._lock:
            self._team_latest_run_id = str(value)

    @property
    def supervisor_latest_run_id(self) -> str:
        with self._lock:
            return self._supervisor_latest_run_id

    @supervisor_latest_run_id.setter
    def supervisor_latest_run_id(self, value: str) -> None:
        with self._lock:
            self._supervisor_latest_run_id = str(value)

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    @port.setter
    def port(self, value: int) -> None:
        with self._lock:
            self._port = int(value)

    @property
    def active_chat_sse_clients(self) -> int:
        with self._lock:
            return self._active_chat_sse_clients

    @active_chat_sse_clients.setter
    def active_chat_sse_clients(self, value: int) -> None:
        with self._lock:
            self._active_chat_sse_clients = max(0, int(value))

    def adjust_chat_sse_clients(self, delta: int) -> int:
        with self._lock:
            self._active_chat_sse_clients = max(
                0, self._active_chat_sse_clients + int(delta)
            )
            return self._active_chat_sse_clients

    @property
    def active_runtime_sse_clients(self) -> int:
        with self._lock:
            return self._active_runtime_sse_clients

    @active_runtime_sse_clients.setter
    def active_runtime_sse_clients(self, value: int) -> None:
        with self._lock:
            self._active_runtime_sse_clients = max(0, int(value))

    def adjust_runtime_sse_clients(self, delta: int) -> int:
        with self._lock:
            self._active_runtime_sse_clients = max(
                0, self._active_runtime_sse_clients + int(delta)
            )
            return self._active_runtime_sse_clients

    @property
    def active_hub_queue_sse_clients(self) -> int:
        with self._lock:
            return self._active_hub_queue_sse_clients

    @active_hub_queue_sse_clients.setter
    def active_hub_queue_sse_clients(self, value: int) -> None:
        with self._lock:
            self._active_hub_queue_sse_clients = max(0, int(value))

    def adjust_hub_queue_sse_clients(self, delta: int) -> int:
        with self._lock:
            self._active_hub_queue_sse_clients = max(
                0, self._active_hub_queue_sse_clients + int(delta)
            )
            return self._active_hub_queue_sse_clients

    @property
    def hardware_cache(self) -> dict[str, Any] | None:
        with self._lock:
            return self._hardware_cache

    @hardware_cache.setter
    def hardware_cache(self, value: dict[str, Any] | None) -> None:
        with self._lock:
            self._hardware_cache = value

    @property
    def hardware_cache_ts(self) -> float:
        with self._lock:
            return self._hardware_cache_ts

    @hardware_cache_ts.setter
    def hardware_cache_ts(self, value: float) -> None:
        with self._lock:
            self._hardware_cache_ts = float(value)

    @property
    def bridge_server_file(self) -> str | None:
        with self._lock:
            return self._bridge_server_file

    @bridge_server_file.setter
    def bridge_server_file(self, value: str | None) -> None:
        with self._lock:
            self._bridge_server_file = str(value) if value else None


# Single shared runtime state instance for the desktop bridge process.
runtime_state = BridgeRuntimeState()

# Mapping from legacy module-level global names to BridgeRuntimeState attributes.
RUNTIME_STATE_ATTR_MAP: dict[str, str] = {
    "_desktop_control_enabled": "desktop_control_enabled",
    "_LAST_OLLAMA_STATUS_MESSAGE": "last_ollama_status_message",
    "_LAST_OLLAMA_SWITCH_RESULT": "last_ollama_switch_result",
    "_TEAM_LATEST_RUN_ID": "team_latest_run_id",
    "_SUPERVISOR_LATEST_RUN_ID": "supervisor_latest_run_id",
    "PORT": "port",
    "_ACTIVE_CHAT_SSE_CLIENTS": "active_chat_sse_clients",
    "_ACTIVE_RUNTIME_SSE_CLIENTS": "active_runtime_sse_clients",
    "_ACTIVE_HUB_QUEUE_SSE_CLIENTS": "active_hub_queue_sse_clients",
    "_HARDWARE_CACHE": "hardware_cache",
    "_HARDWARE_CACHE_TS": "hardware_cache_ts",
    "_BRIDGE_SERVER_FILE": "bridge_server_file",
}
