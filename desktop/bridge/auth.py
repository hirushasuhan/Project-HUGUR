# ruff: noqa: E402, F821
"""Bridge workspace route policies, origin/token auth, and boundary guards."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Tuple

sys.dont_write_bytecode = True

from .lazy import _LazySingletonProxy, agent_trace_otel


def _mcp_tool_refresh_hw(_args: Dict[str, Any]) -> Dict[str, Any]:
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


def _mcp_tool_reclaim_mem(_args: Dict[str, Any]) -> Dict[str, Any]:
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
_trace_collector = _LazySingletonProxy(lambda: agent_trace_otel.TraceCollector())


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
) -> Tuple[Optional[Path], int, Optional[str]]:
    """Resolve candidate_path via workspace_guard against registered projects and connected folders."""
    return workspace_guard.resolve_registered_workspace(
        candidate_path,
        load_projects_fn=load_projects_data,
        connected_folders_mgr=_connected_folders_mgr,
        require_existing_dir=require_existing_dir,
    )


class WorkspaceRoutePolicy(NamedTuple):
    """Declarative workspace boundary policy for a bridge HTTP API route."""

    mode: str  # "workspace" | "registration" | "model_root" | "workspace_free"
    param_names: Tuple[str, ...] = ()
    require_existing_dir: bool = True
    nested_param_paths: Tuple[Tuple[str, ...], ...] = ()
    error_extra: Tuple[Tuple[str, Any], ...] = ()
    require_absolute: bool = False
    required_param_names: Tuple[str, ...] = ()


_DEFAULT_WORKSPACE_PARAM_NAMES: Tuple[str, ...] = (
    "project_dir",
    "workspace_dir",
    "folder",
    "project_path",
    "path",
)
_WORKSPACE_FREE_POLICY = WorkspaceRoutePolicy(mode="workspace_free")


BRIDGE_API_WORKSPACE_POLICIES: Dict[Tuple[str, str], WorkspaceRoutePolicy] = {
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
    ("GET", "/api/mcp_apps/list"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/mcp_apps/resource"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/weather"): _WORKSPACE_FREE_POLICY,
    ("GET", "/api/search"): _WORKSPACE_FREE_POLICY,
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
    ("POST", "/api/audio/transcriptions"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/audio/speech"): _WORKSPACE_FREE_POLICY,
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
    ("POST", "/api/rag/collections/delete"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/collections/upload"): _WORKSPACE_FREE_POLICY,
    ("POST", "/api/rag/documents/delete"): _WORKSPACE_FREE_POLICY,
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
}

BRIDGE_API_WORKSPACE_PREFIX_POLICIES: Tuple[
    Tuple[str, str, WorkspaceRoutePolicy], ...
] = (
    ("GET", "/api/sessions/", _WORKSPACE_FREE_POLICY),
    ("POST", "/api/sessions/", _WORKSPACE_FREE_POLICY),
    ("GET", "/api/chat/attachments/", _WORKSPACE_FREE_POLICY),
    ("GET", "/api/presets/", _WORKSPACE_FREE_POLICY),
    ("PUT", "/api/presets/", _WORKSPACE_FREE_POLICY),
    ("DELETE", "/api/presets/", _WORKSPACE_FREE_POLICY),
    ("GET", "/api/local-server/logs/", _WORKSPACE_FREE_POLICY),
)


def get_bridge_route_workspace_policy(
    method: str, path: str
) -> Optional[WorkspaceRoutePolicy]:
    """Return the declared WorkspaceRoutePolicy for (method, path), or None if unmapped."""
    method_upper = method.upper()
    direct = BRIDGE_API_WORKSPACE_POLICIES.get((method_upper, path))
    if direct is not None:
        return direct
    for p_method, prefix, policy in BRIDGE_API_WORKSPACE_PREFIX_POLICIES:
        if p_method == method_upper and path.startswith(prefix):
            return policy
    return None


def _get_workspace_graph_bridge(project_path: str) -> Optional[WorkspaceGraphBridge]:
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
