# ruff: noqa: E402
"""Bridge HTTP route handlers for the `system` domain namespace."""

from __future__ import annotations

import os
import sys
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..chat_pipeline_prep import run_pc_diagnostic_action
from ..contracts import (
    DesktopStateRequest,
    DesktopVerifyWebappRequest,
    validate_payload,
)
from ..controllers.diagnostics import handle_status
from ..controllers.skills_runtime import (
    handle_runtime_stream,
    handle_select_file,
    handle_select_folder,
    handle_system_preflight,
)
from ..controllers.tools import (
    handle_tools_detect,
    handle_tools_extract_file,
    handle_tools_grammar,
    handle_tools_humanize,
    handle_tools_plagiarism,
    handle_tools_status,
)
from ..events import (
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
)
from ..lazy import (
    DesktopController,
    DesktopOrchestrator,
    _desktop_abort_event,
    _LazySingletonProxy,
    _pending_hitl_actions,
    _pending_hitl_lock,
    _resolved_hitl_actions,
    _safe_asdict,
    find_ui_agent_binary,
    get_user_config_path,
    github_tools,
    is_cloud_model,
    is_factcheck_enabled,
    is_internet_enabled,
    load_user_config,
    memory_optimizer,
    model_resource_manager,
    net_guard,
    save_user_config,
    set_factcheck_enabled,
    set_internet_enabled,
    terminal_executor,
    webapp_verifier,
)
from ..logging_store import _log
from ..models_service import (
    _ALLOWED_HW_RESOURCE_PROFILES,
    _build_memory_status_payload_dict,
    _get_active_sidecar_manager,
    _get_loading_model,
    _get_preload_error,
    _invalidate_deep_hardware_snapshot_cache,
    _is_truthy_query_flag,
    _persist_privacy_preferences,
    _resolve_hw_resource_profile,
    _save_desktop_config,
    get_all_installed_local_models,
    get_current_model,
    is_memory_enabled,
    set_current_model,
    set_memory_enabled,
)
from ..openai_local import _openai_local_server
from ..router import RouteContext, RouteRegistry
from ..state import runtime_state
from ..system_service import (
    _build_desktop_model_callbacks,
    _record_resolved_hitl,
    _start_or_reuse_static_preview,
    _store_pending_hitl,
    get_system_capabilities,
)


def get_health(self: Any, ctx: RouteContext) -> None:
    self._send_json({"ok": True, "status": "ready"})


def get_status(self: Any, ctx: RouteContext) -> None:
    handle_status(self)


def get_desktop_capabilities(self: Any, ctx: RouteContext) -> None:
    ui_bin = find_ui_agent_binary()
    _, _, v_mode, v_model = _build_desktop_model_callbacks(get_current_model())
    self._send_json(
        {
            "success": True,
            "ui_agent_available": bool(ui_bin and ui_bin.is_file()),
            "control_enabled": runtime_state.desktop_control_enabled,
            "vision_mode": v_mode,
            "vision_model": v_model,
        }
    )


def get_desktop_dev_server_status(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    sid = (query_params.get("server_id", [""])[0] or "").strip()
    st = terminal_executor.get_dev_server_status(sid)
    self._send_json(st, status=200 if st.get("success") else 404)


def get_tools_status(self: Any, ctx: RouteContext) -> None:
    handle_tools_status(self)


def get_system_diagnostics(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    diag_kind = (query_params.get("kind", ["wifi"])[0] or "wifi").strip().lower()
    diag_payload = run_pc_diagnostic_action(
        {"kind": diag_kind, "command": query_params.get("cmd", [""])[0]}
    )
    self._send_json(diag_payload)


def get_desktop_dev_servers(self: Any, ctx: RouteContext) -> None:
    self._send_json({"success": True, "servers": terminal_executor.list_dev_servers()})


def get_system_capabilities_route(self: Any, ctx: RouteContext) -> None:
    self._send_json(get_system_capabilities())


def get_hardware_deep_status(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    fresh = _is_truthy_query_flag(query_params, "fresh")
    include_fit = _is_truthy_query_flag(query_params, "include_fit_matrix")
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
    mgr = _get_active_sidecar_manager()
    sidecar_tel = mgr.get_llama_runtime_telemetry(timeout=0.5)
    prof_val = _resolve_hw_resource_profile(query_params, fallback_to_saved=True)
    payload: dict[str, Any] = {
        "success": True,
        "deep_hardware": snap,
        "sidecar_telemetry": sidecar_tel,
        "profile": prof_val,
    }
    if include_fit:
        local_models, _ = get_all_installed_local_models()
        payload["fit_matrix"] = model_resource_manager.build_model_fit_matrix(
            local_models, hw_snapshot=snap, profile=prof_val
        )
    self._send_json(payload)


def get_hardware_model_fit_matrix(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    fresh = _is_truthy_query_flag(query_params, "fresh")
    prof = _resolve_hw_resource_profile(query_params, fallback_to_saved=True)
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
    local_models, _ = get_all_installed_local_models()
    saved_mlc: dict[str, dict[str, Any]] = {}
    try:
        raw_mlc = load_user_config(get_user_config_path()).get("model_load_configs")
        if isinstance(raw_mlc, dict):
            saved_mlc = raw_mlc
    except Exception:
        _log.debug(
            "/api/hardware/model_fit_matrix load_user_config suppressed",
            exc_info=True,
        )
    matrix = model_resource_manager.build_model_fit_matrix(
        local_models,
        hw_snapshot=snap,
        profile=prof,
        per_model_overrides=saved_mlc,
    )
    self._send_json({"success": True, "profile": prof, "matrix": matrix})


def get_system_sidecars(self: Any, ctx: RouteContext) -> None:
    self._send_json(
        {
            "success": True,
            **_get_active_sidecar_manager().sidecar_status_summary(),
        }
    )


def get_system_memory_status(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    inc_apps = query_params.get("apps", ["0"])[0] == "1"
    self._send_json(_build_memory_status_payload_dict(include_apps=inc_apps))


def get_system_runtime_stream(self: Any, ctx: RouteContext) -> None:
    handle_runtime_stream(self)


def get_system_preflight(self: Any, ctx: RouteContext) -> None:
    handle_system_preflight(self)


def get_utils_select_folder(self: Any, ctx: RouteContext) -> None:
    handle_select_folder(self, "Select Project Workspace Folder")


def post_settings_toggle(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    feature = body.get("feature", "")
    val = bool(body.get("value", False))
    if feature == "internet":
        set_internet_enabled(val)
        switched_to_local = False
        new_model = get_current_model()
        if not val:
            set_factcheck_enabled(False)
            cur_model = get_current_model()
            if is_cloud_model(cur_model) or cur_model in (
                "auto",
                "auto:fast",
                "auto:smart",
                "fusion",
            ):
                installed_local, _ = get_all_installed_local_models()
                installed_names = [
                    m.get("name") for m in installed_local if m.get("name")
                ]
                if installed_names:
                    new_model = str(installed_names[0])
                else:
                    new_model = "llama3.2:3b"
                set_current_model(new_model)
                switched_to_local = True
        _persist_privacy_preferences(is_internet_enabled(), is_factcheck_enabled())
        self._send_json(
            {
                "success": True,
                "internet_enabled": is_internet_enabled(),
                "factcheck_enabled": is_factcheck_enabled(),
                "active_model": new_model,
                "switched_to_local": switched_to_local,
            }
        )
    elif feature == "factcheck":
        if val and not is_internet_enabled():
            self._send_json(
                {
                    "success": False,
                    "error": "Cannot enable fact-checking while internet is disabled (Offline Mode active).",
                    "factcheck_enabled": False,
                },
                status=400,
            )
        else:
            set_factcheck_enabled(val)
            _persist_privacy_preferences(is_internet_enabled(), is_factcheck_enabled())
            self._send_json(
                {"success": True, "factcheck_enabled": is_factcheck_enabled()}
            )
    elif feature == "memory":
        prev_memory = is_memory_enabled()
        set_memory_enabled(val)
        if not _save_desktop_config({"memory_enabled": is_memory_enabled()}):
            set_memory_enabled(prev_memory)
            self._send_json(
                {
                    "success": False,
                    "error": "Failed to persist memory preference.",
                    "memory_enabled": is_memory_enabled(),
                },
                status=500,
            )
        else:
            self._send_json({"success": True, "memory_enabled": is_memory_enabled()})
    else:
        self._send_json(
            {"success": False, "error": f"Unknown feature: {feature}"},
            status=400,
        )


def post_utils_select_folder(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    dlg_title = str(
        body.get("title")
        if isinstance(body, dict) and body.get("title")
        else "Select Project Workspace Folder"
    )
    initial_path = str(
        body.get("initial_path")
        if isinstance(body, dict) and body.get("initial_path")
        else ""
    )
    handle_select_folder(self, dlg_title, initial_path=initial_path)


def post_utils_select_file(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    dlg_title = str(
        body.get("title")
        if isinstance(body, dict) and body.get("title")
        else "Select GGUF Model File"
    )
    initial_path = str(
        body.get("initial_path")
        if isinstance(body, dict) and body.get("initial_path")
        else ""
    )
    file_filter = str(
        body.get("filter")
        if isinstance(body, dict) and body.get("filter")
        else "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*"
    )
    handle_select_file(
        self, dlg_title, initial_path=initial_path, file_filter=file_filter
    )


def post_desktop_control_toggle(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    target_enabled = bool(body.get("enabled", False))
    if target_enabled and not body.get("confirm") and not body.get("confirmed"):
        self._send_json(
            {
                "success": False,
                "error": "Explicit confirmation required to enable PC Control Mode (confirm: true).",
            },
            status=403,
        )
        return
    runtime_state.desktop_control_enabled = target_enabled
    if not target_enabled:
        _desktop_abort_event.set()
    else:
        _desktop_abort_event.clear()
    self._send_json(
        {"success": True, "control_enabled": runtime_state.desktop_control_enabled}
    )


def post_desktop_state(self: Any, ctx: RouteContext) -> None:
    validated = getattr(ctx, "validated_body", None)
    req = (
        validated
        if isinstance(validated, DesktopStateRequest)
        else validate_payload(DesktopStateRequest, ctx.body or {})
    )
    if not runtime_state.desktop_control_enabled and not req.confirm:
        self._send_json(
            {"success": False, "error": "PC Control Mode is disabled."},
            status=403,
        )
        return
    try:
        ctrl = DesktopController(
            confirm=lambda _r: True, abort_event=_desktop_abort_event
        )
        st = ctrl.get_state(max_nodes=req.max_nodes)
        self._send_json({"success": True, "state": st})
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=500)


def post_desktop_confirm_action(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    action_id = str(body.get("action_id", "")).strip()
    approved = bool(body.get("approved", False))
    if not action_id:
        self._send_json(
            {"success": False, "error": "action_id is required."}, status=400
        )
        return
    with _pending_hitl_lock:
        if action_id in _pending_hitl_actions:
            if approved and not body.get("confirm") and not body.get("confirmed"):
                self._send_json(
                    {
                        "success": False,
                        "error": "Explicit confirm: true required.",
                    },
                    status=403,
                )
                return
            pending = _pending_hitl_actions.pop(action_id, None)
            resolved_prev = None
        else:
            pending = None
            resolved_prev = _resolved_hitl_actions.get(action_id)
    if pending is None:
        if resolved_prev is not None:
            self._send_json(
                {
                    "success": True,
                    "already_resolved": True,
                    "status": "already_resolved",
                    "previous_status": resolved_prev.get("status", "resolved"),
                    "summary": resolved_prev.get(
                        "summary", "This action has already been resolved."
                    ),
                    "resolution": resolved_prev,
                }
            )
            return
        self._send_json(
            {
                "success": False,
                "error": "Pending action not found or already resolved.",
            },
            status=404,
        )
        return
    if not approved:
        _record_resolved_hitl(
            action_id,
            pending,
            "cancelled",
            "Action cancelled by user.",
            approved=False,
        )
        self._send_json(
            {
                "success": True,
                "status": "cancelled",
                "summary": "Action cancelled by user.",
            }
        )
        return
    if pending.get("kind") == "github_action":
        gh_res = github_tools.execute_github_mutation(pending.get("spec") or {})
        gh_status = "completed" if gh_res.get("success") else "failed"
        gh_summary = (
            gh_res.get("summary") or gh_res.get("error") or "GitHub operation finished."
        )
        _record_resolved_hitl(
            action_id,
            pending,
            gh_status,
            gh_summary,
            approved=True,
            error=gh_res.get("error"),
        )
        self._send_json(
            {
                "success": bool(gh_res.get("success", False)),
                "status": gh_status,
                "summary": gh_summary,
                "markdown": gh_res.get("markdown") or "",
                "visual_data": gh_res if gh_res.get("success") else None,
                "error": gh_res.get("error"),
            }
        )
        return
    if pending.get("kind") == "terminal_command":
        spec = pending.get("spec") or {}
        staged_cmd = str(spec.get("command") or "").strip()
        custom_cmd = str(body.get("custom_command") or "").strip()
        sh_kind = str(spec.get("shell") or "powershell")
        cwd_val = spec.get("cwd") or None
        session_allow = bool(body.get("session_allow", False))
        if custom_cmd and custom_cmd != staged_cmd:
            tier, reason = terminal_executor.assess_terminal_command(
                sh_kind,
                custom_cmd,
                cwd=cwd_val,
            )
            if tier == "blocked":
                self._send_json(
                    {
                        "success": False,
                        "status": "blocked",
                        "blocked": True,
                        "error": reason or "Blocked unsafe terminal command.",
                        "summary": reason or "Blocked unsafe terminal command.",
                    },
                    status=403,
                )
                return
            new_action_id = f"term_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            restaged_pending = {
                "action_id": new_action_id,
                "kind": "terminal_command",
                "app": pending.get("app") or f"{sh_kind.upper()} Terminal",
                "step_description": f"Run `{custom_cmd}` in `{cwd_val or Path.cwd()}`",
                "spec": {
                    "command": custom_cmd,
                    "shell": sh_kind,
                    "cwd": str(cwd_val or ""),
                    "prefix": terminal_executor.extract_permission_prefix(custom_cmd),
                    "is_dev_server": terminal_executor.is_dev_server_command(
                        custom_cmd
                    ),
                },
            }
            _store_pending_hitl(restaged_pending)
            self._send_json(
                {
                    "success": True,
                    "status": "restaged",
                    "summary": f"Re-staged custom command for review: `{custom_cmd}`",
                    "session_allowed_prefix": "",
                    "pending_confirmation": restaged_pending,
                }
            )
            return
        cmd_to_run = str(spec.get("command") or "")
        tier, reason = terminal_executor.assess_terminal_command(
            sh_kind, cmd_to_run, cwd=cwd_val
        )
        if tier == "blocked":
            self._send_json(
                {
                    "success": False,
                    "status": "blocked",
                    "blocked": True,
                    "summary": reason,
                    "markdown": f"### Terminal Policy Block\n\n- **Reason**: {reason}",
                    "session_allowed_prefix": "",
                    "error": reason,
                },
                status=403,
            )
            return
        term_res = terminal_executor.run_terminal_task(
            command=cmd_to_run,
            shell_kind=sh_kind,
            cwd=cwd_val,
            approved=True,
        )
        allowed_prefix = ""
        if term_res.get("success") and session_allow and not term_res.get("blocked"):
            allowed_prefix = (
                terminal_executor.allow_prefix_for_session(
                    cwd_val,
                    cmd_to_run,
                    shell_kind=sh_kind,
                )
                or ""
            )
        term_status = "completed" if term_res.get("success") else "failed"
        term_summary = (
            term_res.get("summary")
            or term_res.get("error")
            or "Terminal task finished."
        )
        _record_resolved_hitl(
            action_id,
            pending,
            term_status,
            term_summary,
            approved=True,
            error=term_res.get("error"),
        )
        self._send_json(
            {
                "success": bool(term_res.get("success", False)),
                "status": term_status,
                "summary": term_summary,
                "markdown": term_res.get("markdown") or "",
                "visual_data": term_res,
                "session_allowed_prefix": allowed_prefix,
                "error": term_res.get("error"),
            }
        )
        return
    _desktop_abort_event.clear()
    ctrl = DesktopController(confirm=lambda _r: True, abort_event=_desktop_abort_event)
    orch = DesktopOrchestrator(controller=ctrl)
    res = orch.execute_confirmed_action(pending)
    _record_resolved_hitl(
        action_id,
        pending,
        res.status,
        res.summary,
        approved=True,
        error=res.error or None,
    )
    self._send_json(
        {
            "success": res.ok,
            "status": res.status,
            "summary": res.summary,
            "steps": res.steps,
            "error": res.error or None,
        }
    )


def post_desktop_stop_dev_server(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    sid = str(body.get("server_id") or "").strip()
    res_stop = terminal_executor.stop_dev_server(sid)
    self._send_json(res_stop, status=200 if res_stop.get("success") else 404)


def post_desktop_open_preview(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    req_url = str(body.get("url") or "").strip()
    proj_dir = str(body.get("project_dir") or "").strip()
    open_browser = bool(body.get("open_browser", True))
    inspect_only = bool(body.get("inspect", True))
    target_url = ""
    preview_info: dict[str, Any] = {}
    entry_file = ""
    if req_url:
        low_u = req_url.lower()
        if not (
            low_u.startswith("http://127.0.0.1:")
            or low_u.startswith("http://localhost:")
        ):
            self._send_json(
                {
                    "success": False,
                    "error": "Only local loopback preview URLs are permitted.",
                },
                status=403,
            )
            return
        try:
            parsed_preview, _ = net_guard.validate_url(req_url, allow_private=True)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
        try:
            preview_port = (
                parsed_preview.port
                if parsed_preview.port is not None
                else (443 if parsed_preview.scheme.lower() == "https" else 80)
            )
        except ValueError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
        srv_addr = getattr(getattr(self, "server", None), "server_address", None)
        extra_blocked: tuple[int, ...] = ()
        if isinstance(srv_addr, tuple) and len(srv_addr) >= 2:
            try:
                _bound_p = int(srv_addr[1])
                if 1 <= _bound_p <= 65535:
                    extra_blocked = (_bound_p,)
            except (TypeError, ValueError):
                pass
        forbid_port, forbid_reason = net_guard.is_forbidden_loopback_port(
            preview_port, extra_blocked_ports=extra_blocked
        )
        if forbid_port:
            self._send_json(
                {
                    "success": False,
                    "error": forbid_reason,
                },
                status=403,
            )
            return
        target_url = req_url
        if inspect_only:
            preview_info = terminal_executor.inspect_loopback_web_preview(
                target_url,
                extra_blocked_ports=extra_blocked,
            )
    elif proj_dir:
        st_res = _start_or_reuse_static_preview(proj_dir)
        if not st_res.get("success"):
            err_status = int(st_res.get("status_code") or 400)
            self._send_json(
                {
                    "success": False,
                    "error": str(st_res.get("error") or "Preview unavailable."),
                },
                status=err_status,
            )
            return
        target_url = st_res["url"]
        entry_file = str(st_res.get("entry_file") or "")
        preview_info = st_res.get("preview") or {}
    else:
        self._send_json(
            {
                "success": False,
                "error": "Provide a loopback url or project_dir.",
            },
            status=400,
        )
        return
    opened = False
    if open_browser and target_url and not preview_info.get("blocked"):
        try:
            opened = bool(webbrowser.open(target_url, new=2))
        except Exception:
            opened = False
        if (
            not opened
            and sys.platform == "win32"
            and target_url.lower().startswith(
                ("http://127.0.0.1:", "http://localhost:")
            )
        ):
            try:
                os.startfile(target_url)  # type: ignore[attr-defined]
                opened = True
            except Exception:
                opened = False
    self._send_json(
        {
            "success": True,
            "url": target_url,
            "entry_file": entry_file,
            "opened": opened,
            "preview": preview_info,
        }
    )


def post_desktop_open_url(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    raw_url = str(body.get("url") or "").strip()
    if not raw_url or len(raw_url) > 2048:
        self._send_json(
            {"success": False, "error": "Provide a valid http(s) URL."},
            status=400,
        )
        return
    low_u = raw_url.lower()
    if not (low_u.startswith("https://") or low_u.startswith("http://")):
        self._send_json(
            {
                "success": False,
                "error": "Only http:// and https:// URLs are permitted.",
            },
            status=403,
        )
        return
    if not is_internet_enabled():
        self._send_json(
            {
                "success": False,
                "error": "External browser links are disabled while Offline Mode is active.",
            },
            status=400,
        )
        return
    try:
        net_guard.validate_url(raw_url, allow_private=False)
    except Exception as exc:
        self._send_json(
            {"success": False, "error": f"Blocked unsafe URL: {exc}"},
            status=403,
        )
        return
    opened = False
    try:
        opened = bool(webbrowser.open(raw_url, new=2))
    except Exception:
        opened = False
    if not opened and sys.platform == "win32":
        try:
            os.startfile(raw_url)  # type: ignore[attr-defined]
            opened = True
        except Exception:
            opened = False
    self._send_json({"success": bool(opened), "url": raw_url, "opened": bool(opened)})


def post_desktop_abort(self: Any, ctx: RouteContext) -> None:
    _desktop_abort_event.set()
    with _pending_hitl_lock:
        _pending_hitl_actions.clear()
    self._send_json({"success": True, "aborted": True})


def post_desktop_verify_webapp(self: Any, ctx: RouteContext) -> None:
    validated = getattr(ctx, "validated_body", None)
    req = (
        validated
        if isinstance(validated, DesktopVerifyWebappRequest)
        else validate_payload(DesktopVerifyWebappRequest, ctx.body or {})
    )
    target_url = req.url.strip()
    srv_addr = getattr(getattr(self, "server", None), "server_address", None)
    extra_blocked_verify_list: list[int] = []
    if isinstance(srv_addr, tuple) and len(srv_addr) >= 2:
        try:
            _bound_p = int(srv_addr[1])
            if 1 <= _bound_p <= 65535:
                extra_blocked_verify_list.append(_bound_p)
        except (TypeError, ValueError):
            pass
    _openai_srv = (
        _openai_local_server._peek_resolved()
        if isinstance(_openai_local_server, _LazySingletonProxy)
        else _openai_local_server
    )
    if _openai_srv is not None and getattr(_openai_srv, "is_running", False):
        _openai_bound = getattr(_openai_srv, "_bound_port", None)
        if _openai_bound is not None:
            try:
                _openai_p = int(_openai_bound)
                if (
                    1 <= _openai_p <= 65535
                    and _openai_p not in extra_blocked_verify_list
                ):
                    extra_blocked_verify_list.append(_openai_p)
            except (TypeError, ValueError):
                pass
    extra_blocked_verify: tuple[int, ...] = tuple(extra_blocked_verify_list)
    rep = webapp_verifier.verify_live_webapp(
        target_url,
        timeout_sec=req.timeout_sec,
        capture_screenshot=req.capture_screenshot,
        extra_blocked_ports=extra_blocked_verify,
    )
    status_code = 200 if rep.engine != "blocked" else 400
    self._send_json(
        {"success": rep.ok, "report": _safe_asdict(rep)}, status=status_code
    )


def post_hardware_tune_profile(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    prof = str(body.get("profile") or "auto_balanced").strip().lower()
    if prof not in _ALLOWED_HW_RESOURCE_PROFILES:
        self._send_json(
            {
                "success": False,
                "error": f"Invalid profile; must be one of {_ALLOWED_HW_RESOURCE_PROFILES}",
            },
            status=400,
        )
    else:
        cfg_p = get_user_config_path()
        cfg_d = load_user_config(cfg_p)
        cfg_d["hw_resource_profile"] = prof
        save_user_config(cfg_d, cfg_p)
        self._send_json({"success": True, "profile": prof})


def post_system_optimize_memory(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    stop_all = bool(body.get("stop_all_engines", True))
    _runtime_lifecycle_mgr.begin_evict(
        target_engine="all", message="Optimizing RAM & VRAM..."
    )
    try:
        res_opt = memory_optimizer.prepare_memory_for_engine(
            target_engine="manual",
            sidecar_mgr=_get_active_sidecar_manager(),
            stop_all_sidecars=stop_all,
        )
    finally:
        _invalidate_deep_hardware_snapshot_cache()
    _runtime_lifecycle_mgr.mark_idle("Standby")
    res_opt["top_external_apps"] = memory_optimizer.get_top_external_memory_consumers(
        limit=5
    )
    res_opt["snapshot"] = _runtime_lifecycle_mgr.get_snapshot(
        sidecar_mgr=_get_active_sidecar_manager()
    )
    res_opt["loading_model"] = _get_loading_model()
    res_opt["preload_error"] = _get_preload_error()
    _bridge_event_bus.publish("memory", {"success": True, **res_opt})
    self._send_json({"success": True, **res_opt})


def post_tools_detect(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_tools_detect(self, body)


def post_tools_humanize(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_tools_humanize(self, body)


def post_tools_grammar(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_tools_grammar(self, body)


def post_tools_plagiarism(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_tools_plagiarism(self, body)


def post_tools_extract_file(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_tools_extract_file(self, body)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `system` routes on the central RouteRegistry."""
    registry.register("GET", "/api/health", get_health, namespace="system")
    registry.register("GET", "/api/status", get_status, namespace="system")
    registry.register(
        "GET", "/api/desktop/capabilities", get_desktop_capabilities, namespace="system"
    )
    registry.register(
        "GET",
        "/api/desktop/dev_server_status",
        get_desktop_dev_server_status,
        namespace="system",
    )
    registry.register("GET", "/api/tools/status", get_tools_status, namespace="system")
    registry.register(
        "GET", "/api/system/diagnostics", get_system_diagnostics, namespace="system"
    )
    registry.register(
        "GET", "/api/desktop/dev_servers", get_desktop_dev_servers, namespace="system"
    )
    registry.register(
        "GET",
        "/api/system/capabilities",
        get_system_capabilities_route,
        namespace="system",
    )
    registry.register(
        "GET", "/api/hardware/deep_status", get_hardware_deep_status, namespace="system"
    )
    registry.register(
        "GET",
        "/api/hardware/model_fit_matrix",
        get_hardware_model_fit_matrix,
        namespace="system",
    )
    registry.register(
        "GET", "/api/system/sidecars", get_system_sidecars, namespace="system"
    )
    registry.register(
        "GET", "/api/system/memory_status", get_system_memory_status, namespace="system"
    )
    registry.register(
        "GET",
        "/api/system/runtime_stream",
        get_system_runtime_stream,
        namespace="system",
    )
    registry.register(
        "GET", "/api/system/preflight", get_system_preflight, namespace="system"
    )
    registry.register(
        "GET", "/api/utils/select_folder", get_utils_select_folder, namespace="system"
    )
    registry.register(
        "POST", "/api/settings/toggle", post_settings_toggle, namespace="system"
    )
    registry.register(
        "POST", "/api/utils/select_folder", post_utils_select_folder, namespace="system"
    )
    registry.register(
        "POST", "/api/utils/select_file", post_utils_select_file, namespace="system"
    )
    registry.register(
        "POST",
        "/api/desktop/control_toggle",
        post_desktop_control_toggle,
        namespace="system",
    )
    registry.register(
        "POST",
        "/api/desktop/state",
        post_desktop_state,
        namespace="system",
        request_schema=DesktopStateRequest,
    )
    registry.register(
        "POST",
        "/api/desktop/confirm_action",
        post_desktop_confirm_action,
        namespace="system",
    )
    registry.register(
        "POST",
        "/api/desktop/stop_dev_server",
        post_desktop_stop_dev_server,
        namespace="system",
    )
    registry.register(
        "POST",
        "/api/desktop/open_preview",
        post_desktop_open_preview,
        namespace="system",
    )
    registry.register(
        "POST", "/api/desktop/open_url", post_desktop_open_url, namespace="system"
    )
    registry.register(
        "POST", "/api/desktop/abort", post_desktop_abort, namespace="system"
    )
    registry.register(
        "POST",
        "/api/desktop/verify_webapp",
        post_desktop_verify_webapp,
        namespace="system",
        request_schema=DesktopVerifyWebappRequest,
    )
    registry.register(
        "POST",
        "/api/hardware/tune_profile",
        post_hardware_tune_profile,
        namespace="system",
    )
    registry.register(
        "POST",
        "/api/system/optimize_memory",
        post_system_optimize_memory,
        namespace="system",
    )
    registry.register(
        "POST", "/api/tools/detect", post_tools_detect, namespace="system"
    )
    registry.register(
        "POST", "/api/tools/humanize", post_tools_humanize, namespace="system"
    )
    registry.register(
        "POST", "/api/tools/grammar", post_tools_grammar, namespace="system"
    )
    registry.register(
        "POST", "/api/tools/plagiarism", post_tools_plagiarism, namespace="system"
    )
    registry.register(
        "POST", "/api/tools/extract_file", post_tools_extract_file, namespace="system"
    )
