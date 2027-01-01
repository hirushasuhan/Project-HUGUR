# ruff: noqa: E402
"""Bridge HTTP route handlers for the `diagnostics` domain namespace."""

from __future__ import annotations

import sys
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _trace_collector
from ..controllers.diagnostics import (
    handle_diagnostics_bundle,
    handle_diagnostics_export,
    handle_doctor,
    handle_events_stream,
    handle_logs_query,
    handle_logs_stream,
)
from ..lazy import (
    _pending_hitl_actions,
    _pending_hitl_lock,
    _resolved_hitl_actions,
    trajectory_evals,
)
from ..release_helpers import PAI_CURRENT_VERSION
from ..router import RouteContext, RouteRegistry
from ..system_service import _default_update_verification, _get_enriched_mcp_servers
from ..updater import _update_manager


def get_events_stream(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    mode = (query_params.get("mode", ["foreground"])[0] or "foreground").strip().lower()
    if mode not in ("foreground", "background"):
        mode = "foreground"
    handle_events_stream(self, mode=mode)


def get_doctor(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_doctor(self, query_params)


def get_traces_recent(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    cap_q = query_params.get("capability_id", [""])[0]
    conv_q = query_params.get("conversation_id", [""])[0]
    summary_mode = query_params.get("summary", [""])[0].strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if summary_mode:
        summary = _trace_collector.summarize_recent_spans(
            limit=60, capability_id=cap_q, conversation_id=conv_q
        )
        self._send_json({"success": True, "summary": summary, **summary})
    else:
        spans = _trace_collector.query_recent_spans(
            limit=60, capability_id=cap_q, conversation_id=conv_q
        )
        self._send_json({"success": True, "spans": spans})


def get_traces_detail(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    tid = query_params.get("trace_id", [""])[0].strip()
    spans = _trace_collector.get_trace_spans(tid) if tid else []
    traj = (
        {
            "outcome": trajectory_evals.evaluate_outcome(spans),
            "weakest_step": trajectory_evals.evaluate_weakest_step(spans),
            "efficiency": trajectory_evals.evaluate_efficiency(spans),
            "reference": trajectory_evals.evaluate_reference(spans),
        }
        if spans
        else {}
    )
    self._send_json(
        {"success": True, "trace_id": tid, "spans": spans, "trajectory": traj}
    )


def get_logs(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_logs_query(self, query_params)


def get_logs_stream(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_logs_stream(self, query_params)


def get_diagnostics_bundle(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_diagnostics_bundle(self, query_params)


def get_diagnostics_export(self: Any, ctx: RouteContext) -> None:
    handle_diagnostics_export(self)


def get_security_status(self: Any, ctx: RouteContext) -> None:
    with _pending_hitl_lock:
        pending_list = [dict(v) for v in _pending_hitl_actions.values()]
        resolved_map = {k: dict(v) for k, v in _resolved_hitl_actions.items()}
    recent_resolved = sorted(
        resolved_map.values(),
        key=lambda r: float(r.get("resolved_at") or 0.0),
        reverse=True,
    )[:25]
    upd_status = _update_manager.get_status()
    dl_state = upd_status.get("download_state") or {}
    cached_upd = upd_status.get("cached_update") or {}
    self._send_json(
        {
            "success": True,
            "pending_actions": pending_list,
            "resolved_actions": resolved_map,
            "recent_resolved": recent_resolved,
            "mcp_servers": _get_enriched_mcp_servers(),
            "update_verification": {
                "status": dl_state.get("status", "idle"),
                "current_version": upd_status.get(
                    "current_version", PAI_CURRENT_VERSION
                ),
                "target_version": dl_state.get("target_version")
                or cached_upd.get("latest_version")
                or upd_status.get("current_version"),
                "is_simulated": bool(dl_state.get("is_simulated", False)),
                "verification": dl_state.get("verification")
                or _default_update_verification(),
            },
        }
    )


def register_routes(registry: RouteRegistry) -> None:
    """Register all `diagnostics` routes on the central RouteRegistry."""
    registry.register(
        "GET", "/api/events/stream", get_events_stream, namespace="diagnostics"
    )
    registry.register_paths(
        "GET",
        ("/api/doctor", "/api/system/hardware"),
        get_doctor,
        namespace="diagnostics",
    )
    registry.register(
        "GET", "/api/traces/recent", get_traces_recent, namespace="diagnostics"
    )
    registry.register(
        "GET", "/api/traces/detail", get_traces_detail, namespace="diagnostics"
    )
    registry.register("GET", "/api/logs", get_logs, namespace="diagnostics")
    registry.register(
        "GET", "/api/logs/stream", get_logs_stream, namespace="diagnostics"
    )
    registry.register(
        "GET",
        "/api/diagnostics/bundle",
        get_diagnostics_bundle,
        namespace="diagnostics",
    )
    registry.register(
        "GET",
        "/api/diagnostics/export",
        get_diagnostics_export,
        namespace="diagnostics",
    )
    registry.register(
        "GET", "/api/security/status", get_security_status, namespace="diagnostics"
    )
