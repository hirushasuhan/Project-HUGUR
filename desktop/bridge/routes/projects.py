# ruff: noqa: E402
"""Bridge HTTP route handlers for the `projects` domain namespace."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_adaptive_budget
from ..controllers.projects import (
    handle_project_delete,
    handle_project_file_content,
    handle_project_file_save,
    handle_project_files,
    handle_project_save,
    handle_project_set_active,
    handle_projects_list,
)
from ..lazy import asdict, is_cloud_model
from ..logging_store import _log
from ..models_service import get_current_model
from ..router import RouteContext, RouteRegistry


def get_projects(self: Any, ctx: RouteContext) -> None:
    handle_projects_list(self)


def get_projects_files(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_project_files(self, query_params)


def get_projects_file_content(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_project_file_content(self, query_params)


def get_context_budget(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    m_name = query_params.get("model", [get_current_model()])[0] or get_current_model()
    b = _get_adaptive_budget(
        is_cloud=is_cloud_model(m_name), deep_mode=False, has_project=False
    )
    self._send_json({"success": True, "budget": asdict(b)})


def post_projects_validate_path(self: Any, ctx: RouteContext) -> None:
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


def post_projects_save(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_project_save(self, body)


def post_projects_set_active(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_project_set_active(self, body)


def post_projects_delete(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_project_delete(self, body)


def post_projects_file_save(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_project_file_save(self, body)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `projects` routes on the central RouteRegistry."""
    registry.register("GET", "/api/projects", get_projects, namespace="projects")
    registry.register(
        "GET", "/api/projects/files", get_projects_files, namespace="projects"
    )
    registry.register(
        "GET",
        "/api/projects/file/content",
        get_projects_file_content,
        namespace="projects",
    )
    registry.register(
        "GET", "/api/context/budget", get_context_budget, namespace="projects"
    )
    registry.register(
        "POST",
        "/api/projects/validate_path",
        post_projects_validate_path,
        namespace="projects",
    )
    registry.register(
        "POST", "/api/projects/save", post_projects_save, namespace="projects"
    )
    registry.register(
        "POST",
        "/api/projects/set_active",
        post_projects_set_active,
        namespace="projects",
    )
    registry.register(
        "POST", "/api/projects/delete", post_projects_delete, namespace="projects"
    )
    registry.register(
        "POST", "/api/projects/file/save", post_projects_file_save, namespace="projects"
    )
