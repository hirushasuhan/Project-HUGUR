# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `projects` domain namespace."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_adaptive_budget
from ..lazy import asdict, is_cloud_model
from ..logging_store import _log
from ..models_service import get_current_model
from ..router import RouteContext, RouteRegistry


def _get_route_8(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_projects_list()


def _get_route_9(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_files(query_params)


def _get_route_10(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_file_content(query_params)


def _get_route_28(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m_name = query_params.get("model", [get_current_model()])[0] or get_current_model()
    b = _get_adaptive_budget(
        is_cloud=is_cloud_model(m_name), deep_mode=False, has_project=False
    )
    self._send_json({"success": True, "budget": asdict(b)})


def _post_route_110(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    resolved = Path(str(body.get("path") or "").strip())
    want_create = body.get("create") is True
    confirm_create = (body.get("confirm_create") is True) or (
        want_create and body.get("confirm") is True
    )
    if want_create and not confirm_create:
        self._send_json(
            {
                "success": False,
                "error": "Explicit creation confirmation required (confirm: true).",
            },
            status=403,
        )
    elif resolved.is_dir():
        self._send_json(
            {
                "success": True,
                "path": str(resolved),
                "name": resolved.name or "Workspace",
                "exists": True,
                "created": False,
            }
        )
    elif confirm_create:
        try:
            os.makedirs(resolved, exist_ok=True)
            self._send_json(
                {
                    "success": True,
                    "path": str(resolved),
                    "name": resolved.name or "Workspace",
                    "exists": True,
                    "created": True,
                }
            )
        except OSError:
            _log.debug("validate_path makedirs failed", exc_info=True)
            self._send_json(
                {
                    "success": False,
                    "error": "Failed to create directory.",
                },
                status=400,
            )
    else:
        self._send_json(
            {
                "success": True,
                "path": str(resolved),
                "name": resolved.name or "Workspace",
                "exists": False,
                "created": False,
            }
        )


def _post_route_125(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_save(body)


def _post_route_126(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_set_active(body)


def _post_route_127(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_delete(body)


def _post_route_128(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_project_file_save(body)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `projects` routes on the central RouteRegistry."""
    registry.register("GET", "/api/projects", _get_route_8, namespace="projects")
    registry.register("GET", "/api/projects/files", _get_route_9, namespace="projects")
    registry.register(
        "GET", "/api/projects/file/content", _get_route_10, namespace="projects"
    )
    registry.register("GET", "/api/context/budget", _get_route_28, namespace="projects")
    registry.register(
        "POST", "/api/projects/validate_path", _post_route_110, namespace="projects"
    )
    registry.register(
        "POST", "/api/projects/save", _post_route_125, namespace="projects"
    )
    registry.register(
        "POST", "/api/projects/set_active", _post_route_126, namespace="projects"
    )
    registry.register(
        "POST", "/api/projects/delete", _post_route_127, namespace="projects"
    )
    registry.register(
        "POST", "/api/projects/file/save", _post_route_128, namespace="projects"
    )
