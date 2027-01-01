# ruff: noqa: E402
"""Bridge workspace route policies, origin/token auth, and boundary guards."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

sys.dont_write_bytecode = True

from .lazy import (
    _MAX_PARSE_FILE_BODY,
    _MAX_REQUEST_BODY,
    _MAX_SESSION_IMPORT_BODY,
    HardwareTelemetry,
    McpAppsHostManager,
    WorkspaceGraphBridge,
    _connected_folders_mgr,
    _LazySingletonProxy,
    agent_trace_otel,
    compute_adaptive_context_budget,
    memory_optimizer,
    model_resource_manager,
    workspace_guard,
)
from .logging_store import _log


def _ensure_auth_domain_modules(*names: str) -> None:
    bridge_pkg = sys.modules.get(__package__ or "")
    if bridge_pkg is not None:
        ensure_fn = getattr(bridge_pkg, "ensure_domain_modules", None)
        if callable(ensure_fn):
            ensure_fn(*names)


def _mcp_tool_refresh_hw(_args: dict[str, Any]) -> dict[str, Any]:
    _ensure_auth_domain_modules("events", "models_service")
    from .events import _get_shared_deep_hardware_snapshot
    from .models_service import (
        _get_active_sidecar_manager,
        get_all_installed_local_models,
    )

    fresh = bool((_args or {}).get("fresh"))
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
    mgr = _get_active_sidecar_manager()
    sidecar_tel = mgr.get_llama_runtime_telemetry(timeout=0.5)
    local_models, _ = get_all_installed_local_models()
    fit_mat = model_resource_manager.build_model_fit_matrix(
        local_models, hw_snapshot=snap
    )
    return {
        **snap,
        "sidecar_slots": sidecar_tel.get("slots", []),
        "fit_matrix": fit_mat[:8],
    }


def _mcp_tool_reclaim_mem(_args: dict[str, Any]) -> dict[str, Any]:
    _ensure_auth_domain_modules("models_service")
    from .models_config import _invalidate_deep_hardware_snapshot_cache
    from .singletons import _get_active_sidecar_manager

    try:
        return memory_optimizer.prepare_memory_for_engine(
            "manual", sidecar_mgr=_get_active_sidecar_manager()
        )
    finally:
        _invalidate_deep_hardware_snapshot_cache()


def _create_mcp_apps_host() -> Any:
    host = McpAppsHostManager()
    host.register_tool(
        "refresh_hardware_deep_status", destructive=False, handler=_mcp_tool_refresh_hw
    )
    host.register_tool(
        "reclaim_idle_memory", destructive=True, handler=_mcp_tool_reclaim_mem
    )
    return host


_mcp_apps_host = _LazySingletonProxy(_create_mcp_apps_host)
_trace_collector = _LazySingletonProxy(
    lambda: agent_trace_otel.TraceCollector()  # noqa: PLW0108  # Late lookup preserves lazy module proxy and monkeypatching
)


class _WorkspaceAccessError(PermissionError):
    """Raised when a workspace path fails centralized workspace_guard checks."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = int(status_code)
        self.message = str(message)


def _resolve_registered_workspace(
    candidate_path: str,
    *,
    require_existing_dir: bool = True,
) -> tuple[Path | None, int, str | None]:
    """Resolve candidate_path via workspace_guard against registered projects and connected folders."""
    _ensure_auth_domain_modules("models_service")
    from .models_config import load_projects_data

    return workspace_guard.resolve_registered_workspace(
        candidate_path,
        load_projects_fn=load_projects_data,
        connected_folders_mgr=_connected_folders_mgr,
        require_existing_dir=require_existing_dir,
    )


class WorkspaceRoutePolicy(NamedTuple):
    """Declarative workspace boundary policy for a bridge HTTP API route."""

    mode: str  # "workspace" | "registration" | "model_root" | "workspace_free"
    param_names: tuple[str, ...] = ()
    require_existing_dir: bool = True
    nested_param_paths: tuple[tuple[str, ...], ...] = ()
    error_extra: tuple[tuple[str, Any], ...] = ()
    require_absolute: bool = False
    required_param_names: tuple[str, ...] = ()
    allow_canonical_root_alias: bool = False


_DEFAULT_WORKSPACE_PARAM_NAMES: tuple[str, ...] = (
    "project_dir",
    "workspace_dir",
    "folder",
    "project_path",
    "path",
)
_WORKSPACE_FREE_POLICY = WorkspaceRoutePolicy(mode="workspace_free")


BRIDGE_API_WORKSPACE_POLICIES: dict[tuple[str, str], WorkspaceRoutePolicy] = {
    # --- GET routes: workspace-validated ---
    ("GET", "/api/projects/files"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("path",), error_extra=(("files", ()),)
    ),
    ("GET", "/api/projects/file/content"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("path",)
    ),
    ("GET", "/api/team/office_control"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("GET", "/api/graph/overview"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/skills"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/skills/read"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/mcp/prompts"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/prompts"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/skills/learned"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("GET", "/api/github/status"): WorkspaceRoutePolicy(
        mode="workspace",
        param_names=("project_path",),
        required_param_names=("project_path",),
    ),
    ("GET", "/api/github/ci"): WorkspaceRoutePolicy(
        mode="workspace",
        param_names=("project_path",),
        required_param_names=("project_path",),
    ),
    ("GET", "/api/github/prs"): WorkspaceRoutePolicy(
        mode="workspace",
        param_names=("project_path",),
        required_param_names=("project_path",),
    ),
    # --- GET routes: workspace-free ---
    ("GET", "/api/health"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/audio/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/security/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/events/stream"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/installed-models"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/recommended"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/search"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/hf_files"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/gguf_roots"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cloud/config"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/projects"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/team/roster"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/team/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/supervisor/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp_apps/list"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp_apps/resource"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/weather"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/search"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/search/config"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/search/config"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/search/test"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/list"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/config_json"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/registry"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/tools"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/resources"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp/firewall"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/context/budget"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/finetune/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/desktop/capabilities"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/desktop/dev_server_status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/tools/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/plugins/list"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/agents/catalog"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/diagnostics"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/desktop/dev_servers"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/github/config"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/runbooks"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/doctor"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/hardware"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/capabilities"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hardware/deep_status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hardware/model_fit_matrix"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/traces/recent"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/traces/detail"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/finetune/telemetry"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/sidecars"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/logs"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/logs/stream"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/diagnostics/bundle"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/diagnostics/export"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/memory_status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/runtime_stream"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/storage"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/preflight_fit"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/models/load_config"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/system/preflight"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/utils/select_folder"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/tasks"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/tasks/graph"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/folders"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/memory"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/cowork/voice"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/chat/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/chat/stream"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/chat/jobs"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/update/check"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/update/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/sessions"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/local-server/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/local-server/logs"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/rag/collections"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/rag/status"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/rag/settings"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/presets"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/presets/export"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hub/search"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hub/model_detail"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hub/watch_folders"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/hub/queue"): _WORKSPACE_FREE_POLICY,
    # --- POST routes: workspace-validated ---
    ("POST", "/api/chat"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/chat/submit"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/projects/validate_path"): WorkspaceRoutePolicy(
        mode="workspace",
        param_names=("path",),
        require_existing_dir=False,
        required_param_names=("path",),
    ),
    ("POST", "/api/projects/set_active"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("path",)
    ),
    ("POST", "/api/projects/file/save"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("path",)
    ),
    ("POST", "/api/team/run"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/team/explore"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/team/plan"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/team/debug"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/team/routine"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/graph/query"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/graph/affected"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/graph/reflect"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/antigravity/run"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/desktop/open_preview"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_dir",)
    ),
    ("POST", "/api/mcp_apps/call"): WorkspaceRoutePolicy(
        mode="workspace", nested_param_paths=(("arguments", "project_path"),)
    ),
    ("POST", "/api/skills/optimize"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/plugins/runtime"): WorkspaceRoutePolicy(
        mode="workspace",
        param_names=("project_path",),
        required_param_names=("project_path",),
    ),
    ("POST", "/api/plugins/delete"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/skills/preview_distill"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/skills/save_distilled"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/skills/update"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/skills/learn_from_chat"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/cowork/tasks/create"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("workspace_dir", "folder")
    ),
    # --- POST routes: explicit workspace registration ---
    ("POST", "/api/projects/save"): WorkspaceRoutePolicy(
        mode="registration", param_names=("path",), require_existing_dir=False
    ),
    ("POST", "/api/cowork/folders/connect"): WorkspaceRoutePolicy(
        mode="registration", param_names=("path",), require_existing_dir=True
    ),
    ("POST", "/api/hub/watch_folders"): WorkspaceRoutePolicy(
        mode="registration", param_names=("path",), require_existing_dir=False
    ),
    ("POST", "/api/models/pull"): WorkspaceRoutePolicy(
        mode="registration",
        param_names=("path",),
        require_existing_dir=False,
        require_absolute=True,
    ),
    ("POST", "/api/models/storage"): WorkspaceRoutePolicy(
        mode="registration",
        param_names=("path",),
        require_existing_dir=False,
        require_absolute=True,
    ),
    # --- POST routes: workspace-free ---
    ("POST", "/api/chat/abort"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/stop"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/compare/merge"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/followups"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/sessions/promote"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/sessions/ephemeral/close"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/title"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/parse_file"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/attach_url"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/attachments/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/execute-python"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/chat/execute-python/stop"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/audio/transcriptions"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/audio/speech"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/audio/install_stt"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/recommended/refresh"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/import_gguf"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/switch"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/eject"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/models/load_config"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/save_model"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/delete_model"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/add_key"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/remove_key"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/test_connection"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cloud/discover_models"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/image/generate"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/image/save_as"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/projects/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/assign"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/cancel"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/supervisor/stop"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/ticket"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/hire"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/budget"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/team/para_memory"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/skills/toggle"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/settings/toggle"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/factcheck"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/utils/select_folder"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/utils/select_file"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/control_toggle"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/state"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/confirm_action"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/stop_dev_server"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/open_url"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/abort"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/desktop/verify_webapp"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/openui/tool_call"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/save"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/vault_secret"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/config_json"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/probe"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/import"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/toggle"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/connect"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/call_tool"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/resource_read"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/mcp/elicitation_check"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/finetune/dataset"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/finetune/build_splits"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/finetune/generate"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/finetune/run"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/hardware/tune_profile"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/eval/replay_compare"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/plugins/save"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/agents/activate"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/system/optimize_memory"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/run_auto"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/progress"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/complete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/pause"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/resume"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/cancel"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/folders/disconnect"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/memory/save"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/memory/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/memory/clear"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/github/token"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/voice/analyze"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/voice/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/council"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/cowork/tasks/handoff"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/check"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/download"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/apply"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/simulate_test"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/pause"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/resume"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/update/cancel"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/tools/detect"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/tools/humanize"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/tools/grammar"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/tools/plagiarism"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/tools/extract_file"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/local-server/start"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/local-server/stop"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/local-server/config"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/local-server/logs/clear"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/collections"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/collections/rename"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/collections/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/collections/upload"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/documents/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/settings"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/reindex"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/hub/reindex"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/hub/queue"): WorkspaceRoutePolicy(
        mode="model_root", param_names=("target_dir",), require_existing_dir=False
    ),
    ("POST", "/api/prompts"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/prompts/delete"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/prompts/import"): WorkspaceRoutePolicy(
        mode="workspace", param_names=("project_path",)
    ),
    ("POST", "/api/sessions/import"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/sessions/archive-all"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/sessions/unarchive-all"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/presets"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/presets/import"): _WORKSPACE_FREE_POLICY,
    # --- DELETE routes: model-root-validated and workspace-free ---
    ("DELETE", "/api/models/gguf_roots"): WorkspaceRoutePolicy(
        mode="model_root",
        param_names=("path",),
        require_existing_dir=False,
        allow_canonical_root_alias=True,
    ),
    ("DELETE", "/api/rag/collections"): _WORKSPACE_FREE_POLICY,
}

_BRIDGE_ROUTE_BODY_LIMITS: dict[tuple[str, str], int] = {
    ("POST", "/api/chat/parse_file"): _MAX_PARSE_FILE_BODY,
    ("POST", "/api/sessions/import"): _MAX_SESSION_IMPORT_BODY,
}

_BRIDGE_ROUTE_BODY_LIMIT_ATTRS: dict[tuple[str, str], str] = {
    ("POST", "/api/chat/parse_file"): "_MAX_PARSE_FILE_BODY",
    ("POST", "/api/sessions/import"): "_MAX_SESSION_IMPORT_BODY",
}

_VALID_BRIDGE_ROUTE_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_VALID_WORKSPACE_POLICY_MODES = frozenset(
    {"workspace", "registration", "model_root", "workspace_free"}
)


class BridgeRouteSpec(NamedTuple):
    """Declarative specification binding an /api/ route to its handler, workspace policy, and body limit."""

    method: str
    path: str
    handler: str
    policy: WorkspaceRoutePolicy
    is_prefix: bool = False
    path_predicate: Callable[[str], bool] | None = None
    max_body_bytes: int = _MAX_REQUEST_BODY
    parse_body: bool = False
    max_body_bytes_attr: str | None = None


class BridgeRouteRegistry:
    """Stdlib-only declarative registry for desktop bridge HTTP /api/ routes.

    Enforces at registration time that every route declares a valid HTTP verb,
    an explicit ``WorkspaceRoutePolicy``, and a positive body limit.
    """

    def __init__(self) -> None:
        self._exact: dict[tuple[str, str], BridgeRouteSpec] = {}
        self._prefix: list[BridgeRouteSpec] = []

    def register(self, spec: BridgeRouteSpec) -> None:
        method_upper = str(spec.method or "").upper()
        if method_upper not in _VALID_BRIDGE_ROUTE_METHODS:
            raise ValueError(
                f"Unsupported HTTP method in route registry: {spec.method!r}"
            )
        if (
            not isinstance(spec.path, str)
            or not spec.path.startswith("/api/")
            or spec.path == "/api/"
        ):
            raise ValueError(
                f"Bridge API route path must start with '/api/': {spec.path!r}"
            )
        if not isinstance(spec.handler, str) or not spec.handler.strip():
            raise ValueError(
                f"Bridge API route {method_upper} {spec.path} must declare a handler name."
            )
        if not isinstance(spec.policy, WorkspaceRoutePolicy):
            raise TypeError(
                f"Bridge API route {method_upper} {spec.path} must declare a WorkspaceRoutePolicy."
            )
        if spec.policy.mode not in _VALID_WORKSPACE_POLICY_MODES:
            raise ValueError(
                f"Invalid WorkspaceRoutePolicy mode {spec.policy.mode!r} for {method_upper} {spec.path}."
            )
        if spec.policy.mode in ("workspace", "registration", "model_root") and not (
            spec.policy.param_names or spec.policy.nested_param_paths
        ):
            raise ValueError(
                f"Route {method_upper} {spec.path} with mode={spec.policy.mode!r} "
                "must declare param_names or nested_param_paths."
            )
        if int(spec.max_body_bytes) <= 0:
            raise ValueError(
                f"Route {method_upper} {spec.path} must declare a positive max_body_bytes."
            )

        normalized = spec._replace(method=method_upper)
        if normalized.is_prefix:
            self._prefix.append(normalized)
        else:
            key = (method_upper, normalized.path)
            if key in self._exact:
                raise ValueError(f"Duplicate bridge API route registration: {key}")
            self._exact[key] = normalized

    def resolve(self, method: str, path: str) -> BridgeRouteSpec | None:
        method_upper = method.upper()
        direct = self._exact.get((method_upper, path))
        if direct is not None:
            return direct
        for spec in self._prefix:
            if spec.method == method_upper and path.startswith(spec.path):
                if spec.path_predicate is None or spec.path_predicate(path):
                    return spec
        return None

    def get_policy(self, method: str, path: str) -> WorkspaceRoutePolicy | None:
        spec = self.resolve(method, path)
        if spec is not None:
            return spec.policy
        return None

    def exact_routes(self) -> dict[tuple[str, str], BridgeRouteSpec]:
        return dict(self._exact)

    def prefix_routes(self) -> tuple[BridgeRouteSpec, ...]:
        return tuple(self._prefix)

    def all_routes(self) -> tuple[BridgeRouteSpec, ...]:
        return tuple(self._exact.values()) + tuple(self._prefix)

    def export_exact_policies(self) -> dict[tuple[str, str], WorkspaceRoutePolicy]:
        return {key: spec.policy for key, spec in self._exact.items()}

    def export_prefix_policies(
        self,
    ) -> tuple[tuple[str, str, WorkspaceRoutePolicy], ...]:
        seen: dict[tuple[str, str], WorkspaceRoutePolicy] = {}
        ordered: list[tuple[str, str, WorkspaceRoutePolicy]] = []
        for spec in self._prefix:
            key = (spec.method, spec.path)
            if key in seen:
                if seen[key] != spec.policy:
                    raise ValueError(
                        f"Conflicting prefix policies for {key}: {seen[key]!r} vs {spec.policy!r}"
                    )
                continue
            seen[key] = spec.policy
            ordered.append((spec.method, spec.path, spec.policy))
        return tuple(ordered)


_EXACT_ROUTE_HANDLER_OVERRIDES: dict[tuple[str, str], tuple[str, bool]] = {
    ("DELETE", "/api/models/gguf_roots"): ("_handle_delete_gguf_roots", True),
    ("DELETE", "/api/rag/collections"): ("_handle_delete_rag_collection", False),
}

_PREFIX_BRIDGE_ROUTE_SPECS: tuple[BridgeRouteSpec, ...] = (
    # GET prefix routes
    BridgeRouteSpec(
        method="GET",
        path="/api/sessions/",
        handler="_dispatch_registered_get_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: p.endswith("/dag"),
    ),
    BridgeRouteSpec(
        method="GET",
        path="/api/chat/attachments/",
        handler="_dispatch_registered_get_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
    ),
    BridgeRouteSpec(
        method="GET",
        path="/api/presets/",
        handler="_dispatch_registered_get_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
    ),
    BridgeRouteSpec(
        method="GET",
        path="/api/local-server/logs/",
        handler="_dispatch_registered_get_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
    ),
    # POST prefix routes
    BridgeRouteSpec(
        method="POST",
        path="/api/sessions/",
        handler="_dispatch_registered_post_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: p.endswith("/archive"),
        parse_body=True,
    ),
    BridgeRouteSpec(
        method="POST",
        path="/api/sessions/",
        handler="_dispatch_registered_post_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: p.endswith("/clone"),
        parse_body=True,
    ),
    BridgeRouteSpec(
        method="POST",
        path="/api/sessions/",
        handler="_dispatch_registered_post_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: p.endswith("/branches/switch"),
        parse_body=True,
    ),
    BridgeRouteSpec(
        method="POST",
        path="/api/sessions/",
        handler="_dispatch_registered_post_route",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: p.endswith("/branches/fork"),
        parse_body=True,
    ),
    # PUT prefix routes
    BridgeRouteSpec(
        method="PUT",
        path="/api/presets/",
        handler="_handle_preset_put",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        parse_body=True,
    ),
    # PATCH prefix routes
    BridgeRouteSpec(
        method="PATCH",
        path="/api/sessions/",
        handler="_dispatch_session_turn_patch",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: "/turns/" in p,
        parse_body=True,
    ),
    BridgeRouteSpec(
        method="PATCH",
        path="/api/sessions/",
        handler="_dispatch_session_branch_patch",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: "/branches/" in p,
        parse_body=True,
    ),
    # DELETE prefix routes
    BridgeRouteSpec(
        method="DELETE",
        path="/api/sessions/",
        handler="_dispatch_session_turn_delete",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: "/turns/" in p,
    ),
    BridgeRouteSpec(
        method="DELETE",
        path="/api/sessions/",
        handler="_dispatch_session_branch_delete",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
        path_predicate=lambda p: "/branches/" in p,
    ),
    BridgeRouteSpec(
        method="DELETE",
        path="/api/presets/",
        handler="_handle_preset_delete",
        policy=_WORKSPACE_FREE_POLICY,
        is_prefix=True,
    ),
)


def _build_bridge_api_route_registry(
    exact_policies: dict[tuple[str, str], WorkspaceRoutePolicy],
    prefix_specs: tuple[BridgeRouteSpec, ...],
) -> BridgeRouteRegistry:
    registry = BridgeRouteRegistry()
    for (method, path), policy in exact_policies.items():
        if (method, path) in _EXACT_ROUTE_HANDLER_OVERRIDES:
            handler_name, parse_body = _EXACT_ROUTE_HANDLER_OVERRIDES[(method, path)]
        elif method == "GET":
            handler_name, parse_body = "_dispatch_registered_get_route", False
        elif method == "POST":
            handler_name, parse_body = "_dispatch_registered_post_route", True
        else:
            raise ValueError(
                f"No handler mapping declared for exact route {(method, path)!r}."
            )
        registry.register(
            BridgeRouteSpec(
                method=method,
                path=path,
                handler=handler_name,
                policy=policy,
                is_prefix=False,
                max_body_bytes=_BRIDGE_ROUTE_BODY_LIMITS.get(
                    (method, path), _MAX_REQUEST_BODY
                ),
                parse_body=parse_body,
                max_body_bytes_attr=_BRIDGE_ROUTE_BODY_LIMIT_ATTRS.get(
                    (method, path), "_MAX_REQUEST_BODY"
                ),
            )
        )
    for spec in prefix_specs:
        registered_spec = (
            spec._replace(max_body_bytes_attr="_MAX_REQUEST_BODY")
            if (
                spec.max_body_bytes_attr is None
                and spec.max_body_bytes == _MAX_REQUEST_BODY
            )
            else spec
        )
        registry.register(registered_spec)
    return registry


BRIDGE_API_ROUTE_REGISTRY: BridgeRouteRegistry = _build_bridge_api_route_registry(
    BRIDGE_API_WORKSPACE_POLICIES, _PREFIX_BRIDGE_ROUTE_SPECS
)
BRIDGE_API_WORKSPACE_POLICIES = BRIDGE_API_ROUTE_REGISTRY.export_exact_policies()
BRIDGE_API_WORKSPACE_PREFIX_POLICIES: tuple[
    tuple[str, str, WorkspaceRoutePolicy], ...
] = BRIDGE_API_ROUTE_REGISTRY.export_prefix_policies()


def get_bridge_route_workspace_policy(
    method: str, path: str
) -> WorkspaceRoutePolicy | None:
    """Return the declared WorkspaceRoutePolicy for (method, path), or None if unmapped."""
    return BRIDGE_API_ROUTE_REGISTRY.get_policy(method, path)


def _get_workspace_graph_bridge(project_path: str) -> WorkspaceGraphBridge | None:
    """Returns a cached WorkspaceGraphBridge for registered local workspace roots (T49)."""
    if os.environ.get("HUGUR_GRAPHIFY_ENABLE", "1").strip() == "0":
        return None
    raw = str(project_path or "").strip()
    if not raw:
        return None
    resolved, ws_status, ws_err = _resolve_registered_workspace(
        raw, require_existing_dir=True
    )
    if resolved is None:
        raise _WorkspaceAccessError(
            ws_status,
            ws_err
            or "Access denied: path is outside registered project workspaces and connected folders.",
        )
    key = workspace_guard._norm_key(resolved)
    _ensure_auth_domain_modules("events")
    from .events import _GRAPH_BRIDGE_CACHE, _GRAPH_BRIDGE_LOCK

    with _GRAPH_BRIDGE_LOCK:
        bridge = _GRAPH_BRIDGE_CACHE.get(key)
        if bridge is None:
            if len(_GRAPH_BRIDGE_CACHE) >= 8:
                _GRAPH_BRIDGE_CACHE.pop(next(iter(_GRAPH_BRIDGE_CACHE)))
            bridge = WorkspaceGraphBridge(resolved)
            _GRAPH_BRIDGE_CACHE[key] = bridge
        return bridge


def _get_adaptive_budget(is_cloud: bool, deep_mode: bool, has_project: bool):
    tier = "BALANCED"
    try:
        snap = HardwareTelemetry(cpu_sample_ms=10).get_system_snapshot()
        budget_obj = (
            snap.get("budget")
            if isinstance(snap, dict)
            else getattr(snap, "budget", None)
        )
        tier = getattr(budget_obj, "compute_tier", None) or "BALANCED"
    except Exception:
        _log.debug(
            "_get_adaptive_budget (line 992) suppressed exception", exc_info=True
        )
    return compute_adaptive_context_budget(
        tier=tier,
        is_cloud=is_cloud,
        deep_mode=deep_mode,
        has_project=has_project,
    )
