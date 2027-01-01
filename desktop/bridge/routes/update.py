# ruff: noqa: E402
"""Bridge HTTP route handlers for the `update` domain namespace."""

from __future__ import annotations

import sys
from typing import Any

sys.dont_write_bytecode = True

from ..router import RouteContext, RouteRegistry
from ..updater import _is_simulated_update_allowed, _update_manager


def get_update_check(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    channel = query_params.get("channel", ["stable"])[0]
    force = query_params.get("force", ["false"])[0].lower() == "true"
    res = _update_manager.check_for_updates(channel=channel, force=force)
    self._send_json(res)


def get_update_status(self: Any, ctx: RouteContext) -> None:
    self._send_json(_update_manager.get_status())


def post_update_check(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    channel = body.get("channel", "stable") if body else "stable"
    force = bool(body.get("force", False)) if body else False
    res = _update_manager.check_for_updates(channel=channel, force=force)
    self._send_json(res)


def post_update_download(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    target_v = (
        (body.get("target_version") or body.get("latest_version")) if body else None
    )
    dl_url = body.get("download_url") if body else None
    manifest_url = body.get("manifest_url") if body else None
    sig_url = body.get("signature_url") if body else None
    is_sim = bool(body.get("is_simulated", False)) if body else False
    res = _update_manager.start_download(
        target_version=target_v,
        download_url=dl_url,
        manifest_url=manifest_url,
        signature_url=sig_url,
        is_simulated=is_sim,
    )
    http_status = 200
    if isinstance(res, dict) and not res.get("success"):
        if res.get("code") == "simulated_disabled":
            http_status = 403
        elif res.get("code") == "missing_download_url":
            http_status = 403 if not _is_simulated_update_allowed() else 400
    self._send_json(res, status=http_status)


def post_update_apply(self: Any, ctx: RouteContext) -> None:
    res = _update_manager.apply_update()
    http_status = (
        403
        if isinstance(res, dict)
        and not res.get("success")
        and res.get("code") == "simulated_disabled"
        else 200
    )
    self._send_json(res, status=http_status)


def post_update_simulate_test(self: Any, ctx: RouteContext) -> None:
    res = _update_manager.simulate_test_update()
    http_status = (
        403
        if isinstance(res, dict)
        and not res.get("success")
        and res.get("code") == "simulated_disabled"
        else 200
    )
    self._send_json(res, status=http_status)


def post_update_pause(self: Any, ctx: RouteContext) -> None:
    res = _update_manager.pause_download()
    self._send_json(res)


def post_update_resume(self: Any, ctx: RouteContext) -> None:
    res = _update_manager.resume_download()
    self._send_json(res)


def post_update_cancel(self: Any, ctx: RouteContext) -> None:
    res = _update_manager.cancel_download()
    self._send_json(res)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `update` routes on the central RouteRegistry."""
    registry.register("GET", "/api/update/check", get_update_check, namespace="update")
    registry.register(
        "GET", "/api/update/status", get_update_status, namespace="update"
    )
    registry.register(
        "POST", "/api/update/check", post_update_check, namespace="update"
    )
    registry.register(
        "POST", "/api/update/download", post_update_download, namespace="update"
    )
    registry.register(
        "POST", "/api/update/apply", post_update_apply, namespace="update"
    )
    registry.register(
        "POST",
        "/api/update/simulate_test",
        post_update_simulate_test,
        namespace="update",
    )
    registry.register(
        "POST", "/api/update/pause", post_update_pause, namespace="update"
    )
    registry.register(
        "POST", "/api/update/resume", post_update_resume, namespace="update"
    )
    registry.register(
        "POST", "/api/update/cancel", post_update_cancel, namespace="update"
    )
