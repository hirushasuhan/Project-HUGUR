# ruff: noqa: E402
"""Multi-agent team orchestration, office control, tickets, hiring, and routines controllers."""

from __future__ import annotations

import os
import secrets
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..events import (
    _bridge_event_bus,
)
from ..lazy import (
    BudgetPolicy,
    _cowork_orchestrator,
    append_log,
    resolve_agent_mentions,
)
from ..logging_store import (
    _log,
)
from ..models_service import (
    SKILLS_CATALOG,
    ensure_ollama_server,
    get_all_installed_local_models,
)
from ..presets import (
    _TEAM_CANCEL_EVENTS,
    _TEAM_RUNS,
    _TEAM_RUNS_LOCK,
    _backlog_ticket_board,
    _office_control,
    _remove_office_agent,
    _skill_learner,
)
from ..state import runtime_state
from ..system_service import (
    _build_idle_office_state,
    _store_team_run_snapshot,
)


def handle_team_roster(handler: Any) -> None:
    try:
        from research.multi_agent import TeamRoleModelRegistry
    except ImportError:
        from multi_agent import TeamRoleModelRegistry  # type: ignore[no-redef]
    reg = TeamRoleModelRegistry()
    reg.load_saved_config()
    local_models, _ = get_all_installed_local_models()
    model_names = [m["name"] for m in local_models]
    org_roster = _office_control.load_org_roster()
    roster = []
    seen_roles = set()
    for role, title in reg.ROLE_TITLES.items():
        seen_roles.add(role)
        org_meta = org_roster.get(role, {})
        curr_model = reg.role_models.get(role, "")
        prefs = reg.ROLE_PREFERENCES.get(role, [])
        icon = reg.ROLE_ICONS.get(role, "")
        desc = {
            "project_manager": "Analyzes goals, creates WBS sprint plans, and coordinates team deliverables.",
            "explorer": "Scouts codebase using read-only regex/glob search, extracting symbol definitions and file:line citations.",
            "planner": "Designs architectural boundaries, component interfaces, and identifies critical implementation files.",
            "senior_developer": "Designs architecture, core logic, 3D/canvas math, algorithms, and code synthesis.",
            "specialist_developer": "Synthesizes UI components, canvas textures, shaders, and Web Audio synthesizers.",
            "qa_engineer": "Audits generated code for syntax errors, control mapping, safety, and playability.",
            "debugger": "Scientific runtime hypothesis testing (H1-H5), NDJSON log verification, and auto-cleanup.",
        }.get(role, "")
        roster.append(
            {
                "role": role,
                "title": str(org_meta.get("title") or title),
                "badge": str(org_meta.get("badge") or ""),
                "icon": icon,
                "current_model": curr_model,
                "preferred_models": prefs,
                "description": desc,
                "reports_to": org_meta.get("reports_to"),
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": str(org_meta.get("lifecycle_state") or "active"),
                "custom": False,
            }
        )
    for role, org_meta in org_roster.items():
        if role in seen_roles:
            continue
        roster.append(
            {
                "role": role,
                "title": str(org_meta.get("title") or role.replace("_", " ").title()),
                "badge": str(org_meta.get("badge") or "Specialist"),
                "icon": "✨",
                "current_model": reg.role_models.get("specialist_developer", ""),
                "preferred_models": reg.ROLE_PREFERENCES.get(
                    "specialist_developer", []
                ),
                "description": str(
                    org_meta.get("charter") or "Custom hired specialist on org roster."
                ),
                "reports_to": org_meta.get("reports_to") or "project_manager",
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": str(org_meta.get("lifecycle_state") or "active"),
                "custom": True,
            }
        )
    handler._send_json(
        {
            "success": True,
            "roster": roster,
            "org_chart": org_roster,
            "available_models": model_names,
        }
    )


def handle_team_assign(handler: Any, body: dict[str, Any]) -> None:
    role = body.get("role", "").strip()
    model = body.get("model", "").strip()
    if not role or not model:
        handler._send_json({"error": "Role and model name required."}, status=400)
        return
    try:
        from research.multi_agent import TeamRoleModelRegistry
    except ImportError:
        from multi_agent import TeamRoleModelRegistry  # type: ignore[no-redef]
    reg = TeamRoleModelRegistry()
    ok, msg = reg.set_role_model(role, model, persist=True)
    handler._send_json({"success": ok, "message": msg, "role": role, "model": model})


def handle_team_status(
    handler, query_params: dict[str, list[str]] | None = None
) -> None:
    from .diagnostics import build_team_status_payload

    qp = query_params or {}
    run_id = (qp.get("run_id", [""])[0] or "").strip()
    task_id = (qp.get("task_id", [""])[0] or "").strip()
    handler._send_json(
        build_team_status_payload(handler, run_id=run_id, task_id=task_id)
    )


def handle_team_office_control(
    handler, query_params: dict[str, list[str]] | None = None
) -> None:
    qp = query_params or {}
    proj_q = (qp.get("project_dir", [""])[0] or "").strip()
    ws = Path(proj_q).resolve() if proj_q and Path(proj_q).is_dir() else None
    ctrl = _office_control.snapshot()
    skills_list = []
    try:
        skills_list = [
            {
                "id": s.get("id") or s.get("name"),
                "name": s.get("name") or s.get("id"),
                "category": s.get("category", "Built-in"),
            }
            for s in (SKILLS_CATALOG or [])
            if isinstance(s, dict)
        ]
    except Exception:
        skills_list = []
    b_cfg = ctrl.get("budget_config") or {}
    budget_snap = BudgetPolicy(
        calls_limit=int(b_cfg.get("calls_limit", 28)),
        token_budget=int(b_cfg.get("token_budget", 120_000)),
    ).snapshot()
    handler._send_json(
        {
            "success": True,
            "org_chart": ctrl.get("org_chart", {}),
            "budget": budget_snap,
            "budget_config": b_cfg,
            "tickets": _backlog_ticket_board.snapshot(),
            "routines": ctrl.get("routines", []),
            "para_memory": ctrl.get("para", {}),
            "available_skills": skills_list,
            "workspace_mtime": _office_control.compute_workspace_mtime(ws)
            if ws
            else 0.0,
        }
    )


def handle_team_ticket(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "JSON object required."}, status=400
        )
        return
    action = str(body.get("action") or "create").strip().lower()
    ticket_id = str(body.get("ticket_id") or "").strip().upper()
    if action == "create":
        title = str(body.get("title") or "").strip()
        if not title:
            handler._send_json(
                {"success": False, "error": "Ticket title is required."}, status=400
            )
            return
        tk = _backlog_ticket_board.create_ticket(
            title=title,
            assignee_role=str(body.get("assignee_role") or "senior_developer").strip(),
            description=str(body.get("description") or "").strip(),
            priority=str(body.get("priority") or "medium").strip().lower(),
            parent_id=str(body.get("parent_id") or "").strip() or None,
            blocked_by=body.get("blocked_by")
            if isinstance(body.get("blocked_by"), list)
            else None,
        )
        handler._send_json(
            {
                "success": True,
                "ticket": tk.to_dict(),
                "tickets": _backlog_ticket_board.snapshot(),
            }
        )
        return
    if not ticket_id:
        handler._send_json(
            {"success": False, "error": "ticket_id is required."}, status=400
        )
        return
    if action == "checkout":
        owner = str(body.get("agent_role") or body.get("owner") or "").strip()
        if not owner:
            handler._send_json(
                {"success": False, "error": "agent_role is required for checkout."},
                status=400,
            )
            return
        ok, code, msg = _backlog_ticket_board.checkout_ticket(
            ticket_id, agent_role=owner, run_id=str(body.get("run_id") or "manual")
        )
        handler._send_json(
            {
                "success": ok,
                "status_code": code,
                "message": msg,
                "tickets": _backlog_ticket_board.snapshot(),
            },
            status=200 if ok else code,
        )
        return
    if action == "update":
        ok, woken, msg = _backlog_ticket_board.update_ticket(
            ticket_id,
            status=body.get("status"),
            comment=str(body.get("comment") or ""),
            author_role=str(body.get("author_role") or "board"),
            artifacts=body.get("artifacts")
            if isinstance(body.get("artifacts"), list)
            else None,
            release_checkout=bool(body.get("release_checkout", True)),
        )
        handler._send_json(
            {
                "success": ok,
                "woken_ids": woken,
                "message": msg,
                "tickets": _backlog_ticket_board.snapshot(),
            },
            status=200 if ok else 400,
        )
        return
    if action == "add_blocker":
        blocker_id = str(body.get("blocker_id") or "").strip().upper()
        ok, msg = _backlog_ticket_board.add_blocker(ticket_id, blocker_id)
        handler._send_json(
            {
                "success": ok,
                "message": msg,
                "tickets": _backlog_ticket_board.snapshot(),
            },
            status=200 if ok else 400,
        )
        return
    handler._send_json(
        {"success": False, "error": f"Unknown ticket action: {action}"}, status=400
    )


def handle_team_hire(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "JSON object required."}, status=400
        )
        return
    action = str(body.get("action") or "hire").strip().lower()
    role = str(body.get("role") or "").strip()
    if not role:
        handler._send_json(
            {"success": False, "error": "role identifier is required."}, status=400
        )
        return
    if action in ("pause", "resume"):
        state = "paused" if action == "pause" else "ready"
        res = _office_control.set_agent_lifecycle(role, state)
        if not res.get("success"):
            handler._send_json(
                {
                    "success": False,
                    "error": res.get("error", "Lifecycle update failed."),
                },
                status=400,
            )
            return
        entry = res.get("agent") or {}
        with _TEAM_RUNS_LOCK:
            latest_team_id = runtime_state.team_latest_run_id
            if latest_team_id and latest_team_id in _TEAM_RUNS:
                r_map = _TEAM_RUNS[latest_team_id].get("roles") or {}
                if entry.get("role") in r_map:
                    r_map[entry["role"]]["lifecycle_state"] = state
                    if state == "paused":
                        r_map[entry["role"]]["status"] = "PAUSED"
                    elif r_map[entry["role"]].get("status") == "PAUSED":
                        r_map[entry["role"]]["status"] = "WAITING"
    elif action in ("hire", "update"):
        res = _office_control.hire_or_update_agent(
            role=role,
            title=str(body.get("title") or "").strip(),
            charter=str(body.get("charter") or "").strip(),
            reports_to=body.get("reports_to", "project_manager"),
            desired_skills=body.get("desired_skills")
            if isinstance(body.get("desired_skills"), list)
            else None,
            lifecycle_state=body.get("lifecycle_state"),
        )
        if not res.get("success"):
            handler._send_json(
                {"success": False, "error": res.get("error", "Hire failed.")},
                status=400,
            )
            return
        entry = res.get("agent") or {}
    elif action == "remove":
        role_slug = role.strip().lower()
        roster_snap = _office_control.load_org_roster()
        roster_entry = roster_snap.get(role_slug) or {}
        role_is_working = False
        with _TEAM_RUNS_LOCK:
            for run_snap in _TEAM_RUNS.values():
                if str(run_snap.get("status") or "").upper() != "RUNNING":
                    continue
                r_map = run_snap.get("roles") or {}
                r_state = r_map.get(role_slug)
                is_paused = (
                    isinstance(r_state, dict)
                    and (
                        r_state.get("lifecycle_state") == "paused"
                        or str(r_state.get("status") or "").upper() == "PAUSED"
                    )
                ) or roster_entry.get("lifecycle_state") == "paused"
                if is_paused:
                    continue
                if (
                    isinstance(r_state, dict)
                    and str(r_state.get("status") or "").upper() == "WORKING"
                ) or run_snap.get("active_role") == role_slug:
                    role_is_working = True
                    break
        if role_is_working:
            handler._send_json(
                {
                    "success": False,
                    "error": f"Role '{role_slug}' is currently working. Pause the desk before removing it.",
                },
                status=409,
            )
            return
        res = _remove_office_agent(_office_control, role_slug)
        if not res.get("success"):
            handler._send_json(
                {"success": False, "error": res.get("error", "Remove failed.")},
                status=400,
            )
            return
        entry = res.get("agent") or {}
        with _TEAM_RUNS_LOCK:
            latest_team_id = runtime_state.team_latest_run_id
            if latest_team_id and latest_team_id in _TEAM_RUNS:
                latest_run = _TEAM_RUNS[latest_team_id]
                r_map = latest_run.get("roles")
                if isinstance(r_map, dict):
                    r_map.pop(role_slug, None)
                    for other_state in r_map.values():
                        if (
                            isinstance(other_state, dict)
                            and other_state.get("reports_to") == role_slug
                        ):
                            other_state["reports_to"] = "project_manager"
                latest_org = latest_run.get("org_chart")
                if isinstance(latest_org, dict):
                    latest_org.pop(role_slug, None)
                    for other_cfg in latest_org.values():
                        if (
                            isinstance(other_cfg, dict)
                            and other_cfg.get("reports_to") == role_slug
                        ):
                            other_cfg["reports_to"] = "project_manager"
                if latest_run.get("active_role") == role_slug:
                    latest_run["active_role"] = "project_manager"
    else:
        handler._send_json(
            {"success": False, "error": f"Unknown hire action: {action}"},
            status=400,
        )
        return
    handler._send_json(
        {
            "success": True,
            "agent": entry,
            "org_chart": _office_control.load_org_roster(),
        }
    )


def handle_team_budget(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "JSON object required."}, status=400
        )
        return
    calls_lim = body.get("calls_limit")
    token_bud = body.get("token_budget")
    try:
        saved = _office_control.save_budget_config(
            calls_limit=int(calls_lim) if calls_lim is not None else None,
            token_budget=int(token_bud) if token_bud is not None else None,
        )
        policy = BudgetPolicy(
            calls_limit=int(saved["calls_limit"]),
            token_budget=int(saved["token_budget"]),
        )
        handler._send_json(
            {"success": True, "budget_config": saved, "budget": policy.snapshot()}
        )
    except (TypeError, ValueError) as exc:
        handler._send_json(
            {"success": False, "error": f"Invalid budget values: {exc}"}, status=400
        )


def handle_team_routine(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "JSON object required."}, status=400
        )
        return
    action = str(body.get("action") or "create").strip().lower()
    if action == "create":
        title = str(body.get("title") or "").strip()
        if not title:
            handler._send_json(
                {"success": False, "error": "Routine title is required."},
                status=400,
            )
            return
        prompt = str(body.get("prompt") or title).strip()
        res = _office_control.create_routine(
            title=title,
            prompt=prompt,
            assignee_role=str(body.get("assignee_role") or "qa_engineer").strip(),
            action=str(body.get("routine_action") or "sprint").strip(),
            cadence=str(body.get("cadence") or "daily").strip(),
            activity_gated=bool(
                body.get("activity_gated", body.get("require_workspace_activity", True))
            ),
        )
        handler._send_json(res, status=200 if res.get("success") else 400)
        return
    rid = str(body.get("routine_id") or "").strip()
    if not rid:
        handler._send_json(
            {"success": False, "error": "routine_id is required."}, status=400
        )
        return
    if action == "toggle":
        res = _office_control.toggle_routine(rid, status=body.get("status"))
        handler._send_json(res, status=200 if res.get("success") else 404)
        return
    if action == "trigger_check":
        ws_str = str(body.get("project_dir") or "").strip()
        ws: Path | None = Path(ws_str) if ws_str else None
        res = _office_control.check_and_mark_routine_due(
            rid, workspace_dir=ws, force=bool(body.get("force", False))
        )
        ok_rt = res.get("routine") is not None
        handler._send_json(
            {"success": ok_rt, **res, "routines": _office_control.load_routines()},
            status=200 if ok_rt else 404,
        )
        return
    handler._send_json(
        {"success": False, "error": f"Unknown routine action: {action}"}, status=400
    )


def handle_team_cancel(handler: Any, body: dict[str, Any]) -> None:
    run_id = str(body.get("run_id") or "").strip()
    snap: dict[str, Any] = {}
    ev = None
    with _TEAM_RUNS_LOCK:
        target_id = run_id or runtime_state.team_latest_run_id
        ev = _TEAM_CANCEL_EVENTS.get(target_id) if target_id else None
        if ev is not None and hasattr(ev, "set"):
            ev.set()
        entry = _TEAM_RUNS.get(target_id) if target_id else None
        if entry is not None:
            if entry.get("status") == "RUNNING":
                entry["status"] = "CANCELLED"
            entry["error"] = "Sprint stopped by user."
            ar = entry.get("active_role") or "project_manager"
            roles = entry.get("roles") or {}
            if ar in roles and roles[ar].get("status") in ("WORKING", "WAITING"):
                roles[ar]["status"] = "ERROR"
                roles[ar]["current_task"] = "Stopped by user."
                th = roles[ar].setdefault("thoughts", [])
                th.append("Sprint stopped by user.")
            snap = {k: v for k, v in entry.items() if not str(k).startswith("_")}
    if snap:
        _bridge_event_bus.publish(
            "office", {"success": True, "run_id": target_id, **snap}
        )
    handler._send_json(
        {
            "success": True,
            "run_id": target_id,
            "cancelled": bool(ev is not None or snap),
            **snap,
        }
    )


def _sync_cowork_sprint_completion(
    run_id: str,
    cowork_task_id: str,
    res: dict[str, Any],
    payload: dict[str, Any],
    ok_sprint: bool,
) -> None:
    """Propagate completed or failed team sprint status back to the Cowork orchestrator."""
    try:
        code_updates = res.get("code_updates")
        artifacts = list(code_updates.keys()) if isinstance(code_updates, dict) else []
        if ok_sprint:
            deliverables: list[dict[str, str]] = [
                {
                    "name": os.path.basename(str(art).replace("\\", "/")) or str(art),
                    "path": str(art),
                    "type": "file",
                }
                for art in artifacts
            ]
            qa_verdict_raw = str(res.get("qa_verdict") or "").strip()
            qa_first_line = next(
                (line.strip() for line in qa_verdict_raw.splitlines() if line.strip()),
                "",
            )
            if len(qa_first_line) > 160:
                qa_first_line = qa_first_line[:157] + "..."
            qa_status = (qa_first_line or "QA verification completed").rstrip(".")
            summary = (
                f"Sprint completed with {len(artifacts)} file artifact(s). "
                f"QA status: {qa_status}."
            )
            _cowork_orchestrator.complete_task(
                cowork_task_id,
                summary=summary,
                deliverables=deliverables,
            )
        else:
            _cowork_orchestrator.update_task_progress(
                cowork_task_id,
                message=f"Sprint ended with status {payload['status']}: {res.get('error') or 'aborted'}",
                sender="Project Manager",
            )
    except Exception as exc:
        _log.warning(
            "[TeamSprint:%s] Post-sprint Cowork update failed for task %s: %s",
            run_id,
            cowork_task_id,
            exc,
            exc_info=True,
        )
        append_log(
            f"[TeamSprint:{run_id}] Post-sprint Cowork update failed for task {cowork_task_id}: "
            f"{type(exc).__name__}: {exc}"
        )


def handle_team_run(handler: Any, body: dict[str, Any]) -> None:
    task = body.get("task", "").strip()
    ticket_id = str(body.get("ticket_id") or "").strip().upper()
    if not task and ticket_id:
        bt = _backlog_ticket_board.get_ticket(ticket_id)
        if bt is not None:
            task = f"{bt.title}\n{bt.description}".strip()
    project_dir_str = body.get("project_dir", "").strip()
    runbook = body.get("runbook", "auto").strip() or "auto"
    requested_model = str(body.get("model") or "").strip() or None
    async_mode = bool(body.get("async_mode", False))
    cowork_task_id = str(body.get("cowork_task_id") or "").strip()
    if not task:
        handler._send_json(
            {"error": "Task description is required for AI Team sprint."},
            status=400,
        )
        return

    ensure_ollama_server()

    p_dir = (
        Path(project_dir_str).resolve()
        if project_dir_str and Path(project_dir_str).is_dir()
        else None
    )
    run_id = f"team_{secrets.token_hex(6)}"
    cancel_ev = threading.Event()

    try:
        from research.multi_agent import MultiAgentTeam, TeamRoleModelRegistry
    except ImportError:
        from multi_agent import (  # type: ignore[no-redef]
            MultiAgentTeam,
            TeamRoleModelRegistry,
        )

    team_registry = TeamRoleModelRegistry(model_override=requested_model)

    mention_team = resolve_agent_mentions(task)
    learned_team_ctx, applied_team_skills = _skill_learner.build_skills_context(
        mention_team.cleaned_prompt or task,
        base_catalog=SKILLS_CATALOG,
        max_chars=1400,
    )
    applied_agency = [
        {
            "id": ma.get("id"),
            "name": f"@{ma.get('short_alias') or ma.get('id')} ({ma.get('name')})",
            "category": ma.get("category", "Agency Agent"),
            "usage_count": 1,
            "auto_learned": False,
            "is_agency_agent": True,
        }
        for ma in mention_team.matched_agents
    ]
    all_applied_skills = list(applied_team_skills) + applied_agency

    init_snap = _build_idle_office_state(registry=team_registry)
    init_snap.update(
        {
            "run_id": run_id,
            "task": task,
            "cowork_task_id": cowork_task_id,
            "status": "RUNNING",
            "overall_progress_pct": 4,
            "active_role": "project_manager",
        }
    )
    with _TEAM_RUNS_LOCK:
        _TEAM_CANCEL_EVENTS[run_id] = cancel_ev
    _store_team_run_snapshot(run_id, init_snap)

    def _execute_sprint() -> dict[str, Any]:
        messages_log: list[str] = []

        def _team_output(msg: str) -> None:
            messages_log.append(str(msg))

        def _on_office_event(snap: dict[str, Any]) -> None:
            snap["task"] = task
            snap["cowork_task_id"] = cowork_task_id
            snap["raw_log"] = "\n".join(messages_log[-60:])
            deliv = snap.pop("deliverables", None)
            if isinstance(deliv, dict):
                for dk, dv in deliv.items():
                    if dv:
                        snap[dk] = dv
            _store_team_run_snapshot(run_id, snap)
            if cowork_task_id:
                active_r = snap.get("active_role") or "project_manager"
                r_info = (snap.get("roles") or {}).get(active_r, {})
                cur_t = r_info.get("current_task") or ""
                if cur_t:
                    _cowork_orchestrator.update_task_progress(
                        cowork_task_id,
                        message=f"[{snap.get('overall_progress_pct', 0)}% · {active_r}] {cur_t}",
                        sender=str(r_info.get("title") or active_r),
                    )

        try:
            team = MultiAgentTeam(
                model_name=requested_model,
                output_fn=_team_output,
                event_callback=_on_office_event,
                cancel_event=cancel_ev,
                control_plane=_office_control,
                registry=team_registry,
            )
            res = team.run_collaborative_workflow(
                task_prompt=task,
                active_project_dir=p_dir,
                deep_think=True,
                max_quality_rounds=3,
                runbook=runbook,
                learned_skills_context=learned_team_ctx,
                summoned_agents=mention_team.matched_agents,
            )
        except Exception as exc:
            err_txt = f"{type(exc).__name__}: {exc}"
            append_log(f"[TeamSprint:{run_id}] Background execution failed: {err_txt}")
            fail_payload = {
                "run_id": run_id,
                "success": False,
                "error": err_txt,
                "status": "CANCELLED" if cancel_ev.is_set() else "FAILED",
                "raw_log": "\n".join(messages_log[-60:]),
            }
            _store_team_run_snapshot(run_id, fail_payload)
            return fail_payload

        fipa_events = [
            {
                "id": m.msg_id,
                "sender": m.sender_role,
                "sender_model": m.sender_model,
                "recipient": m.recipient_role,
                "performative": m.performative,
                "content": m.content,
                "timestamp": m.timestamp,
            }
            for m in getattr(team, "conversation_log", [])
        ]
        office_snap = res.get("office_state") or team.get_office_snapshot()
        ok_sprint = not bool(res.get("error"))
        payload = {
            "run_id": run_id,
            "success": ok_sprint,
            "error": res.get("error"),
            "status": "COMPLETED"
            if ok_sprint
            else ("CANCELLED" if cancel_ev.is_set() else "FAILED"),
            "overall_progress_pct": 100
            if ok_sprint
            else office_snap.get("overall_progress_pct", 0),
            "active_role": office_snap.get("active_role", "project_manager"),
            "current_handoff": office_snap.get("current_handoff"),
            "execution_policy": office_snap.get("execution_policy", {}),
            "roles": office_snap.get("roles", {}),
            "tickets": res.get("tickets") or office_snap.get("tickets") or {},
            "budget": res.get("budget") or office_snap.get("budget") or {},
            "org_chart": office_snap.get("org_chart")
            or _office_control.load_org_roster(),
            "office_state": office_snap,
            "task": task,
            "cowork_task_id": cowork_task_id,
            "plan": res.get("plan", ""),
            "specialist_assets": res.get("specialist_assets", ""),
            "code_updates": res.get("code_updates", {}),
            "qa_verdict": res.get("qa_verdict", ""),
            "explorer_findings": res.get("explorer_findings", ""),
            "citations": res.get("citations", []),
            "critical_files": res.get("critical_files", []),
            "debug_report": res.get("debug_report", {}),
            "nexus_runbook": res.get("nexus_runbook"),
            "learned_skill": res.get("learned_skill"),
            "summoned_agents": res.get("summoned_agents", []),
            "applied_skills": all_applied_skills,
            "messages": fipa_events,
            "raw_log": "\n".join(messages_log),
        }
        _store_team_run_snapshot(
            run_id,
            {k: v for k, v in payload.items() if k != "office_state"},
        )
        if cowork_task_id:
            _sync_cowork_sprint_completion(
                run_id, cowork_task_id, res, payload, ok_sprint
            )
        return payload

    if async_mode:
        t = threading.Thread(
            target=_execute_sprint, name=f"HUGURTeam-{run_id}", daemon=True
        )
        t.start()
        handler._send_json(
            {
                "success": True,
                "async": True,
                "run_id": run_id,
                "status": "RUNNING",
                "overall_progress_pct": 4,
                "active_role": "project_manager",
                "execution_policy": init_snap["execution_policy"],
                "roles": init_snap["roles"],
            }
        )
        return

    payload = _execute_sprint()
    handler._send_json(payload)


def dispatch_async_team_task(
    handler,
    project_dir_str: str,
    async_mode: bool,
    run_id_prefix: str,
    task_label: str,
    thread_prefix: str,
    workflow_fn: Callable[[Any, Path | None], dict[str, Any]],
    result_fields_fn: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    ensure_ollama_server()
    p_dir = (
        Path(project_dir_str).resolve()
        if project_dir_str and Path(project_dir_str).is_dir()
        else None
    )
    try:
        from research.multi_agent import MultiAgentTeam
    except ImportError:
        from multi_agent import MultiAgentTeam  # type: ignore[no-redef]

    if not async_mode:
        team = MultiAgentTeam()
        res = workflow_fn(team, p_dir)
        handler._send_json({"success": True, **res})
        return

    run_id = f"{run_id_prefix}_{secrets.token_hex(6)}"
    cancel_ev = threading.Event()
    init_snap = _build_idle_office_state()
    init_snap.update(
        {
            "run_id": run_id,
            "task": task_label,
            "status": "RUNNING",
            "overall_progress_pct": 6,
            "active_role": "project_manager",
        }
    )
    with _TEAM_RUNS_LOCK:
        _TEAM_CANCEL_EVENTS[run_id] = cancel_ev
    _store_team_run_snapshot(run_id, init_snap)

    def _run_task() -> None:
        logs: list[str] = []

        def _on_evt(snap: dict[str, Any]) -> None:
            snap["task"] = task_label
            deliv = snap.pop("deliverables", None)
            if isinstance(deliv, dict):
                snap.update({k: v for k, v in deliv.items() if v})
            _store_team_run_snapshot(run_id, snap)

        try:
            team = MultiAgentTeam(
                output_fn=lambda m: logs.append(str(m)),
                event_callback=_on_evt,
                cancel_event=cancel_ev,
            )
            res = workflow_fn(team, p_dir)
            off = res.get("office_state") or team.get_office_snapshot()
            _store_team_run_snapshot(
                run_id,
                {
                    "run_id": run_id,
                    "success": True,
                    "status": "CANCELLED" if cancel_ev.is_set() else "COMPLETED",
                    "overall_progress_pct": 100,
                    "active_role": off.get("active_role", "project_manager"),
                    "current_handoff": off.get("current_handoff"),
                    "roles": off.get("roles", {}),
                    **result_fields_fn(res),
                    "messages": [
                        {
                            "id": m.msg_id,
                            "sender": m.sender_role,
                            "sender_model": m.sender_model,
                            "recipient": m.recipient_role,
                            "performative": m.performative,
                            "content": m.content,
                            "timestamp": m.timestamp,
                        }
                        for m in team.conversation_log
                    ],
                    "raw_log": "\n".join(logs),
                },
            )
        except Exception as exc:
            _store_team_run_snapshot(
                run_id,
                {
                    "run_id": run_id,
                    "success": False,
                    "status": "FAILED",
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )

    threading.Thread(
        target=_run_task, name=f"{thread_prefix}-{run_id}", daemon=True
    ).start()
    handler._send_json({"success": True, "async": True, "run_id": run_id, **init_snap})


def handle_team_explore(handler: Any, body: dict[str, Any]) -> None:
    query = body.get("query", "").strip()
    project_dir_str = body.get("project_dir", "").strip()
    async_mode = bool(body.get("async_mode", False))
    if not query:
        handler._send_json({"error": "Exploration query required."}, status=400)
        return
    dispatch_async_team_task(
        handler,
        project_dir_str=project_dir_str,
        async_mode=async_mode,
        run_id_prefix="explore",
        task_label=f"Scout: {query}",
        thread_prefix="HUGURScout",
        workflow_fn=lambda team, p_dir: team.run_code_exploration(
            query=query, project_dir=p_dir
        ),
        result_fields_fn=lambda res: {
            "explorer_findings": res.get("findings", ""),
            "citations": res.get("citations", []),
            "scanned_files": res.get("scanned_files", []),
        },
    )


def handle_team_plan(handler: Any, body: dict[str, Any]) -> None:
    task = body.get("task", "").strip()
    project_dir_str = body.get("project_dir", "").strip()
    if not task:
        handler._send_json({"error": "Task required for planning."}, status=400)
        return
    ensure_ollama_server()
    p_dir = (
        Path(project_dir_str).resolve()
        if project_dir_str and Path(project_dir_str).is_dir()
        else None
    )
    try:
        from research.multi_agent import MultiAgentTeam
    except ImportError:
        from multi_agent import MultiAgentTeam  # type: ignore[no-redef]
    team = MultiAgentTeam()
    res = team.run_implementation_planning(task_prompt=task, project_dir=p_dir)
    handler._send_json({"success": True, **res})


def handle_team_debug(handler: Any, body: dict[str, Any]) -> None:
    bug = body.get("bug", "").strip()
    project_dir_str = body.get("project_dir", "").strip()
    test_cmd = body.get("test_cmd", "").strip()
    async_mode = bool(body.get("async_mode", False))
    if not bug:
        handler._send_json(
            {"error": "Bug description required for debugging."}, status=400
        )
        return
    dispatch_async_team_task(
        handler,
        project_dir_str=project_dir_str,
        async_mode=async_mode,
        run_id_prefix="debug",
        task_label=f"Debug: {bug}",
        thread_prefix="HUGURDebug",
        workflow_fn=lambda team, p_dir: team.run_debug_workflow(
            bug_description=bug, project_dir=p_dir, test_cmd=test_cmd or None
        ),
        result_fields_fn=lambda res: {
            "debug_report": res,
            "code_updates": res.get("code_updates", {}),
            "qa_verdict": res.get("qa_verdict", ""),
        },
    )
