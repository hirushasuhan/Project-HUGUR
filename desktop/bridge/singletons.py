"""Shared lazy singleton managers and runtime coordination locks for the bridge."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .lazy import (  # noqa: E402
    MCPHubManager,
    MCPVaultManager,
    ModelCouncilRunner,
    OfficeControlPlane,
    PluginBundleManager,
    SidecarRuntimeManager,
    SkillDistiller,
    StylometryAnalyzer,
    TicketBoard,
    _LazySingletonProxy,
    _model_hub_mod,
    _office_control_plane_mod,
    is_internet_enabled,
)

_MODEL_STORAGE_ROOT_PROVIDER: Callable[[], Path] | None = None
_SIDECAR_ROOTS_SYNC_PROVIDER: Callable[[Any], None] | None = None


def register_model_storage_root_provider(provider: Callable[[], Path]) -> None:
    """Register the model storage path resolver to avoid upward imports."""
    global _MODEL_STORAGE_ROOT_PROVIDER
    _MODEL_STORAGE_ROOT_PROVIDER = provider


def register_sidecar_roots_sync_provider(provider: Callable[[Any], None]) -> None:
    """Register sidecar storage/external roots synchronization callback."""
    global _SIDECAR_ROOTS_SYNC_PROVIDER
    _SIDECAR_ROOTS_SYNC_PROVIDER = provider


def _resolve_model_storage_root() -> Path:
    if _MODEL_STORAGE_ROOT_PROVIDER is not None:
        return _MODEL_STORAGE_ROOT_PROVIDER()
    return Path.home() / ".pai" / "models"


def _get_active_sidecar_manager() -> Any:
    """Return the active LlamaSidecarManager singleton synchronized with configured storage roots."""
    if _SIDECAR_ROOTS_SYNC_PROVIDER is not None:
        _SIDECAR_ROOTS_SYNC_PROVIDER(_sidecar_mgr)
    return _sidecar_mgr


_stylometry_analyzer = _LazySingletonProxy(StylometryAnalyzer)
_council_runner = _LazySingletonProxy(ModelCouncilRunner)
_mcp_vault = _LazySingletonProxy(MCPVaultManager)
_mcp_hub = _LazySingletonProxy(
    lambda: MCPHubManager(
        vault=_mcp_vault._lazy_resolve(),
        offline_check_fn=lambda: is_internet_enabled(),  # noqa: PLW0108  # Late lookup preserves test monkeypatching of is_internet_enabled
    )
)
_plugin_mgr = _LazySingletonProxy(PluginBundleManager)
_skill_learner = _LazySingletonProxy(
    lambda: SkillDistiller(plugin_mgr=_plugin_mgr._lazy_resolve())
)
_office_control = _LazySingletonProxy(OfficeControlPlane)


def _remove_office_agent(office_control: Any, role: str) -> dict[str, Any]:
    """Remove a custom specialist role from the Virtual Office org chart."""
    slug = (role or "").strip().lower()
    valid_slug_re = _office_control_plane_mod.VALID_SLUG_RE
    if not slug or not valid_slug_re.match(slug):
        return {
            "success": False,
            "error": "Invalid agent role slug.",
        }
    defaults = _office_control_plane_mod.default_org_roster()
    if slug in defaults:
        return {
            "success": False,
            "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
        }
    roster = office_control.load_org_roster()
    if slug not in roster:
        return {"success": False, "error": f"Unknown office role '{slug}'."}
    if not roster[slug].get("custom"):
        return {
            "success": False,
            "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
        }
    removed = roster.pop(slug)
    reassigned_reports: list[str] = []
    for other_role, cfg in roster.items():
        if cfg.get("reports_to") == slug:
            cfg["reports_to"] = "project_manager"
            reassigned_reports.append(other_role)
    office_control._save_org_roster(roster)
    return {
        "success": True,
        "agent": removed,
        "roster": roster,
        "reassigned_reports": reassigned_reports,
    }


_backlog_ticket_board = _LazySingletonProxy(
    lambda: TicketBoard(goal_title="Office Task & Issue Queue")
)
_sidecar_mgr = _LazySingletonProxy(
    lambda: SidecarRuntimeManager()  # noqa: PLW0108  # Late lookup preserves test monkeypatching of SidecarRuntimeManager
)


class _DynamicGGUFIndexerProxy:
    """Delegates attribute lookups to the active module-level _gguf_indexer."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_gguf_indexer, name)


_gguf_indexer = _LazySingletonProxy(
    lambda: _model_hub_mod.LocalGGUFIndexer()  # noqa: PLW0108  # Late lookup preserves lazy module proxy and monkeypatching
)
_hub_download_mgr = _LazySingletonProxy(
    lambda: _model_hub_mod.HubDownloadManager(
        storage_root_fn=_resolve_model_storage_root,
        internet_enabled_fn=lambda: is_internet_enabled(),  # noqa: PLW0108  # Late lookup preserves test monkeypatching of is_internet_enabled
        indexer=_DynamicGGUFIndexerProxy(),
    )
)


_sync_chat_abort_event = threading.Event()
# Backwards-compatible alias for anonymous synchronous /api/chat aborts
# (background /api/chat/submit jobs use per-task events inside ChatJobManager).
_chat_abort_event = _sync_chat_abort_event
_TEAM_RUNS_LOCK = threading.Lock()
_TEAM_RUNS: dict[str, dict[str, Any]] = {}
_TEAM_CANCEL_EVENTS: dict[str, threading.Event] = {}
_SUPERVISOR_RUNS_LOCK = threading.Lock()
_SUPERVISOR_RUNS: dict[str, dict[str, Any]] = {}
_SUPERVISOR_CANCEL_EVENTS: dict[str, threading.Event] = {}
_SUPERVISOR_MAX_LOG_LINES = 200
_SUPERVISOR_MAX_RUNS = 50
_SUPERVISOR_MAX_LINE_CHARS = 500
_STATIC_PREVIEW_LOCK = threading.Lock()
_STATIC_PREVIEW_SERVERS: dict[str, dict[str, Any]] = {}


def _prune_supervisor_runs_locked() -> None:
    """Keep the in-memory supervisor run registry bounded by removing oldest terminal runs."""
    if len(_SUPERVISOR_RUNS) <= _SUPERVISOR_MAX_RUNS:
        return
    terminal_ids = [
        rid
        for rid, entry in sorted(
            _SUPERVISOR_RUNS.items(),
            key=lambda kv: float(kv[1].get("started_at", 0.0)),
        )
        if entry.get("status") not in ("RUNNING", "STOPPING")
    ]
    excess = len(_SUPERVISOR_RUNS) - _SUPERVISOR_MAX_RUNS
    for rid in terminal_ids[:excess]:
        _SUPERVISOR_RUNS.pop(rid, None)
        _SUPERVISOR_CANCEL_EVENTS.pop(rid, None)


def _append_supervisor_log(run_id: str, line: str, *, level: str = "info") -> None:
    """Append a bounded, single-line log entry to a supervisor run's in-memory ring buffer."""
    cleaned = str(line or "").replace("\r", "").strip()
    if not cleaned:
        return
    if len(cleaned) > _SUPERVISOR_MAX_LINE_CHARS:
        cleaned = cleaned[: _SUPERVISOR_MAX_LINE_CHARS - 3] + "..."
    ts_str = time.strftime("%H:%M:%S")
    with _SUPERVISOR_RUNS_LOCK:
        entry = _SUPERVISOR_RUNS.get(run_id)
        if entry is None:
            return
        logs = entry.setdefault("logs", [])
        logs.append({"ts": ts_str, "text": cleaned, "level": level})
        if len(logs) > _SUPERVISOR_MAX_LOG_LINES:
            del logs[:-_SUPERVISOR_MAX_LOG_LINES]
        entry["updated_at"] = time.time()


def _snapshot_supervisor_run(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe snapshot of a Continuous Supervisor run entry."""
    return {
        "run_id": str(entry.get("run_id") or ""),
        "task": str(entry.get("task") or ""),
        "project_dir": str(entry.get("project_dir") or ""),
        "use_team": bool(entry.get("use_team", True)),
        "status": str(entry.get("status") or "RUNNING"),
        "current_turn": int(entry.get("current_turn") or 0),
        "max_turns": int(entry.get("max_turns") or 6),
        "started_at": float(entry.get("started_at") or 0.0),
        "updated_at": float(entry.get("updated_at") or 0.0),
        "finished_at": entry.get("finished_at"),
        "error": str(entry.get("error") or ""),
        "summary": str(entry.get("summary") or ""),
        "logs": list(entry.get("logs") or []),
    }
