# ruff: noqa: E402
"""Bridge HTTP route handlers for the `presets` domain namespace."""

from __future__ import annotations

import sys
from typing import Any

sys.dont_write_bytecode = True

from ..lazy import _parse_preset_id_from_path
from ..presets import _assistant_preset_store
from ..prompts import _get_local_prompt_user_name, _prompt_template_store
from ..router import RouteContext, RouteRegistry


def get_prompts(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    proj_q = query_params.get("project_path", [""])[0].strip()
    templates, err = _prompt_template_store.list_templates(project_path=proj_q)
    if err:
        self._send_json({"success": False, "error": err}, status=403)
    else:
        self._send_json(
            {
                "success": True,
                "prompts": templates,
                "user_name": _get_local_prompt_user_name(),
                "workspace_path": proj_q,
            }
        )


def get_presets(self: Any, ctx: RouteContext) -> None:
    self._send_json(
        {
            "success": True,
            "presets": _assistant_preset_store.list_presets(),
        }
    )


def get_presets_export(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    preset_id_q = (query_params.get("id", [""])[0] or "").strip()
    try:
        exported = _assistant_preset_store.export_presets(preset_id=preset_id_q or None)
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)
        return
    if exported is None:
        self._send_json(
            {"success": False, "error": f"Preset not found: {preset_id_q}"},
            status=404,
        )
    else:
        self._send_json({"success": True, **exported})


def get_path_startswith_api_presets(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    preset_id = _parse_preset_id_from_path(path)
    if not preset_id:
        self._send_json({"success": False, "error": "Invalid preset id."}, status=400)
    else:
        preset = _assistant_preset_store.get_preset(preset_id)
        if preset is None:
            self._send_json(
                {"success": False, "error": f"Preset not found: {preset_id}"},
                status=404,
            )
        else:
            self._send_json({"success": True, "preset": preset})


def post_presets(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    try:
        created = _assistant_preset_store.create_preset(body)
        self._send_json({"success": True, "preset": created}, status=201)
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def post_presets_import(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    if not isinstance(body, dict):
        self._send_json(
            {
                "success": False,
                "error": "Import payload must be a JSON object.",
            },
            status=400,
        )
        return
    conflict_mode = str(body.get("conflict_mode") or body.get("mode") or "skip").strip()
    raw_import_payload = (
        body.get("payload")
        if "payload" in body
        else body.get("presets")
        if "presets" in body
        else body.get("models")
        if "models" in body
        else body.get("data")
        if "data" in body
        else body
    )
    try:
        result = _assistant_preset_store.import_presets(
            raw_import_payload, conflict_mode=conflict_mode
        )
        self._send_json(result, status=200)
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def post_prompts(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    proj_path = str(body.get("project_path") or "").strip()
    saved, err, code = _prompt_template_store.save_template(
        body or {}, project_path=proj_path
    )
    if err or saved is None:
        self._send_json(
            {"success": False, "error": err or "Failed to save prompt."},
            status=code,
        )
    else:
        self._send_json({"success": True, "prompt": saved}, status=code)


def post_prompts_delete(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    proj_path = str(body.get("project_path") or "").strip()
    ok_del, err, code = _prompt_template_store.delete_template(
        template_id=str(body.get("id") or ""),
        command=str(body.get("command") or ""),
        scope=str(body.get("scope") or "global"),
        project_path=proj_path,
    )
    if not ok_del:
        self._send_json(
            {"success": False, "error": err or "Prompt template not found."},
            status=code,
        )
    else:
        self._send_json({"success": True, "deleted": True}, status=200)


def post_prompts_import(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    proj_path = str(body.get("project_path") or "").strip()
    raw_prompts = (
        body.get("prompts")
        if "prompts" in body
        else body.get("templates")
        if "templates" in body
        else body.get("data")
    )
    res_payload, err, code = _prompt_template_store.import_templates(
        raw_items=raw_prompts,
        scope=str(body.get("scope") or "global"),
        project_path=proj_path,
        mode=str(body.get("mode") or "skip"),
    )
    if err or res_payload is None:
        self._send_json(
            {"success": False, "error": err or "Import failed."}, status=code
        )
    else:
        self._send_json(res_payload, status=code)


def put_path_startswith_api_presets(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    body = ctx.body
    preset_id = _parse_preset_id_from_path(path)
    if not preset_id:
        self._send_json({"success": False, "error": "Invalid preset id."}, status=400)
        return
    try:
        updated = _assistant_preset_store.update_preset(preset_id, body)
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)
        return
    if updated is None:
        self._send_json(
            {"success": False, "error": f"Preset not found: {preset_id}"},
            status=404,
        )
    else:
        self._send_json({"success": True, "preset": updated})


def delete_path_startswith_api_presets(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    preset_id = _parse_preset_id_from_path(path)
    if not preset_id:
        self._send_json({"success": False, "error": "Invalid preset id."}, status=400)
    else:
        ok_del = _assistant_preset_store.delete_preset(preset_id)
        self._send_json(
            {
                "success": ok_del,
                "error": None if ok_del else f"Preset not found: {preset_id}",
            },
            status=200 if ok_del else 404,
        )


def register_routes(registry: RouteRegistry) -> None:
    """Register all `presets` routes on the central RouteRegistry."""
    registry.register("GET", "/api/prompts", get_prompts, namespace="presets")
    registry.register("GET", "/api/presets", get_presets, namespace="presets")
    registry.register(
        "GET", "/api/presets/export", get_presets_export, namespace="presets"
    )
    registry.register(
        "GET",
        'path.startswith("/api/presets/")',
        get_path_startswith_api_presets,
        namespace="presets",
        matcher=lambda path: path.startswith("/api/presets/"),
    )
    registry.register("POST", "/api/presets", post_presets, namespace="presets")
    registry.register(
        "POST", "/api/presets/import", post_presets_import, namespace="presets"
    )
    registry.register("POST", "/api/prompts", post_prompts, namespace="presets")
    registry.register(
        "POST", "/api/prompts/delete", post_prompts_delete, namespace="presets"
    )
    registry.register(
        "POST", "/api/prompts/import", post_prompts_import, namespace="presets"
    )
    registry.register(
        "PUT",
        'path.startswith("/api/presets/")',
        put_path_startswith_api_presets,
        namespace="presets",
        matcher=lambda path: path.startswith("/api/presets/"),
    )
    registry.register(
        "DELETE",
        'path.startswith("/api/presets/")',
        delete_path_startswith_api_presets,
        namespace="presets",
        matcher=lambda path: path.startswith("/api/presets/"),
    )
