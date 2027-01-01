# ruff: noqa: E402
"""Bridge HTTP route handlers for the `agents` domain namespace."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import _chat_job_manager
from ..chat_pipeline import _execute_local_ollama_query, _is_ephemeral_request
from ..controllers.skills_runtime import (
    handle_antigravity_run,
    handle_antigravity_status,
    handle_antigravity_stop,
    handle_skill_toggle,
    handle_skills_list,
)
from ..controllers.team import (
    handle_team_assign,
    handle_team_budget,
    handle_team_cancel,
    handle_team_debug,
    handle_team_explore,
    handle_team_hire,
    handle_team_office_control,
    handle_team_plan,
    handle_team_roster,
    handle_team_routine,
    handle_team_run,
    handle_team_status,
    handle_team_ticket,
)
from ..controllers.team_para import handle_team_para_memory
from ..lazy import (
    AGENCY_SPECIALIST_SKILLS,
    NEXUS_RUNBOOKS,
    _cowork_orchestrator,
    activate_agent_as_skill,
    asdict,
    get_agency_agent,
    list_agency_divisions,
    load_agency_catalog,
    query_cloud_ai,
    resolve_local_virtual_model,
    sanitize_skill_slug,
    search_agency_agents,
    workspace_guard,
)
from ..logging_store import _log
from ..models_service import (
    get_all_installed_local_models,
    get_current_model,
    is_ollama_running,
    load_plugins_list,
)
from ..presets import (
    _ensure_agency_presets_seeded_once,
    _mcp_hub,
    _plugin_mgr,
    _skill_learner,
)
from ..prompts import get_plugins_config_path
from ..router import RouteContext, RouteRegistry
from ..system_service import _can_route_model_via_cloud


def get_team_roster(self: Any, ctx: RouteContext) -> None:
    handle_team_roster(self)


def get_team_status(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_team_status(self, query_params)


def get_team_office_control(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    handle_team_office_control(self, query_params)


def get_skills(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    _ensure_agency_presets_seeded_once()
    handle_skills_list(self, query_params)


def get_skills_read(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    _ensure_agency_presets_seeded_once()
    sid = query_params.get("id", [""])[0].strip()
    proj_q = query_params.get("project_path", [""])[0].strip()
    detail = (
        _plugin_mgr.read_skill_bundle_detail(
            sid, project_path=proj_q, include_external=True
        )
        if sid
        else None
    )
    if detail is None:
        self._send_json(
            {"success": False, "error": f"Skill '{sid}' not found."}, status=404
        )
    else:
        self._send_json({"success": True, "skill": detail})


def get_plugins_list(self: Any, ctx: RouteContext) -> None:
    plugins = load_plugins_list()
    self._send_json({"success": True, "plugins": plugins})


def get_skills_learned(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    _ensure_agency_presets_seeded_once()
    proj_q = query_params.get("project_path", [""])[0]
    self._send_json(
        {
            "success": True,
            "skills": _skill_learner.list_learned_skills(),
            "instincts": _skill_learner.list_instincts(project_path=proj_q),
            "agency_presets": AGENCY_SPECIALIST_SKILLS,
            "runbooks": list(NEXUS_RUNBOOKS.values()),
        }
    )


def get_agents_catalog(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    agent_id = query_params.get("id", [""])[0].strip()
    if agent_id:
        ag = get_agency_agent(agent_id)
        if ag is None:
            self._send_json(
                {
                    "success": False,
                    "error": f"Unknown agency agent: {agent_id}",
                },
                status=404,
            )
        else:
            self._send_json({"success": True, "agent": ag})
    else:
        q_str = query_params.get("q", [""])[0]
        div_str = query_params.get("division", [""])[0]
        try:
            lim = int(query_params.get("limit", ["600"])[0] or "600")
        except ValueError:
            lim = 600
        full_list = load_agency_catalog()
        matched_list = search_agency_agents(query=q_str, division=div_str, limit=lim)
        compact = [
            {
                "id": a.get("id"),
                "short_alias": a.get("short_alias") or a.get("id"),
                "name": a.get("name"),
                "division": a.get("division"),
                "category": a.get("category"),
                "description": a.get("description"),
                "vibe": a.get("vibe"),
                "nexus_role": a.get("nexus_role"),
                "tags": a.get("tags", []),
                "ecc_aliases": a.get("ecc_aliases", []),
                "merged_sources": a.get("merged_sources", []),
            }
            for a in matched_list
        ]
        self._send_json(
            {
                "success": True,
                "total": len(full_list),
                "divisions": list_agency_divisions(),
                "agents": compact,
            }
        )


def post_team_assign(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_assign(self, body)


def post_team_run(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_run(self, body)


def post_team_cancel(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_cancel(self, body)


def post_team_explore(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_explore(self, body)


def post_team_plan(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_plan(self, body)


def post_team_debug(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_debug(self, body)


def post_team_ticket(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_ticket(self, body)


def post_team_hire(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_hire(self, body)


def post_team_budget(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_budget(self, body)


def post_team_routine(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_routine(self, body)


def post_team_para_memory(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_team_para_memory(self, body)


def post_skills_toggle(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    _ensure_agency_presets_seeded_once()
    handle_skill_toggle(self, body)


def post_antigravity_run(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_antigravity_run(self, body)


def post_skills_optimize(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    if _is_ephemeral_request(body):
        self._send_json(
            {
                "success": False,
                "error": "Ephemeral sessions cannot optimize persistent skills.",
            },
            status=400,
        )
        return
    _ensure_agency_presets_seeded_once()
    skill_id = str(body.get("skill_id") or "").strip()
    proj_p = str(body.get("project_path") or "").strip()
    scenarios = (
        body.get("scenarios") if isinstance(body.get("scenarios"), list) else None
    )
    criteria = body.get("criteria") if isinstance(body.get("criteria"), list) else None
    try:
        rounds = max(1, min(int(body.get("max_rounds") or 2), 4))
        call_budget = max(1, min(int(body.get("max_model_calls") or 64), 128))
    except (TypeError, ValueError, OverflowError):
        self._send_json(
            {"success": False, "error": "Invalid optimizer budget."}, status=400
        )
        return
    active_m = get_current_model()
    local_m_list, _ = get_all_installed_local_models()
    inst_names = [m["name"] for m in local_m_list]

    def _opt_llm(sys_p: str, usr_p: str) -> tuple[bool, str]:
        comb = f"{sys_p}\n\n{usr_p}"
        if _can_route_model_via_cloud(active_m):
            ok_c, rep_c = query_cloud_ai(prompt=comb, model=active_m, temperature=0.2)
            if ok_c and rep_c:
                return True, rep_c
        if inst_names:
            tgt = (
                active_m
                if active_m in inst_names
                else resolve_local_virtual_model(active_m, inst_names)
            )
            return _execute_local_ollama_query(tgt, comb, temperature=0.2, num_ctx=4096)
        return False, ""

    opt_res = _skill_learner.optimize_skill_with_autoresearch(
        skill_id=skill_id,
        llm_fn=_opt_llm,
        scenarios=scenarios,
        criteria=criteria,
        max_rounds=rounds,
        project_path=proj_p,
        held_out_scenarios=(
            body.get("held_out_scenarios")
            if isinstance(body.get("held_out_scenarios"), list)
            else None
        ),
        max_model_calls=call_budget,
        apply_changes=body.get("apply_changes") is True,
    )
    self._send_json(opt_res, status=200 if opt_res.get("success") else 400)


def post_plugins_save(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    p_name = body.get("name", "").strip()
    p_desc = body.get("description", "").strip()
    p_cat = body.get("category", "Custom Extensions").strip()
    p_skill = str(body.get("skill_prompt") or "").strip()
    if not p_name:
        self._send_json(
            {"success": False, "error": "Plugin name is required."}, status=400
        )
    else:
        p_id = re.sub(r"[^a-z0-9_]+", "_", p_name.lower()).strip("_")
        new_plug = {
            "id": p_id,
            "name": p_name,
            "description": p_desc or "Custom agentic plugin extension.",
            "category": p_cat,
            "skill_prompt": p_skill,
            "slash_commands": body.get("slash_commands")
            if isinstance(body.get("slash_commands"), list)
            else [],
            "mcp_servers": body.get("mcp_servers")
            if isinstance(body.get("mcp_servers"), list)
            else [],
            "icon": "zap",
            "enabled": True,
        }
        ok_p, scan_res = _plugin_mgr.save_plugin(
            new_plug, save_bundle_dir=bool(body.get("save_bundle_dir", False))
        )
        if not ok_p:
            self._send_json(
                {
                    "success": False,
                    "error": "Plugin rejected by PluginScanner security policy.",
                    "scan": scan_res.to_dict(),
                },
                status=400,
            )
            return
        new_plug["trust_score"] = scan_res.trust_score
        new_plug["trust_badge"] = scan_res.trust_badge
        self._send_json(
            {
                "success": True,
                "plugin": new_plug,
                "scan": scan_res.to_dict(),
                "plugins": load_plugins_list(),
            }
        )


def post_plugins_delete(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    p_id = body.get("id", "").strip()
    proj_p = str(body.get("project_path") or "").strip()
    resolved_ws: Path | None = Path(proj_p) if proj_p else None
    cfg_p = get_plugins_config_path()
    curr = []
    if cfg_p.is_file():
        try:
            curr = json.loads(cfg_p.read_text(encoding="utf-8"))
        except Exception:
            curr = []
    filtered = [x for x in curr if x.get("id") != p_id]
    try:
        cfg_p.write_text(json.dumps(filtered, indent=2), encoding="utf-8")
        if p_id:
            safe_pid = re.sub(r"[^a-zA-Z0-9_\-]", "_", p_id)
            bundle_dir = _plugin_mgr.bundles_dir / safe_pid
            if bundle_dir.is_dir():
                shutil.rmtree(bundle_dir, ignore_errors=True)
            if resolved_ws is not None and p_id.startswith("proj_"):
                slug_part = sanitize_skill_slug(p_id[len("proj_") :].replace("_", "-"))
                ws_skill_dir = resolved_ws / ".hugur" / "skills" / slug_part
                if ws_skill_dir.is_dir() and not workspace_guard.has_symlink_component(
                    ws_skill_dir, root=resolved_ws
                ):
                    try:
                        if ws_skill_dir.resolve().is_relative_to(resolved_ws):
                            shutil.rmtree(ws_skill_dir, ignore_errors=True)
                    except Exception:
                        _log.debug(
                            "PAIBridgeHandler.do_POST (line 5763) suppressed exception",
                            exc_info=True,
                        )
        self._send_json(
            {"success": True, "plugins": load_plugins_list(project_path=proj_p)}
        )
    except Exception as e:
        self._send_json({"success": False, "error": str(e)}, status=500)


def post_skills_preview_distill(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    _ensure_agency_presets_seeded_once()
    u_prompt = str(body.get("prompt") or "").strip()
    a_reply = str(body.get("response") or "").strip()
    sess_id = str(body.get("session_id") or "").strip()
    task_id = str(body.get("task_id") or "").strip()
    proj_p = str(body.get("project_path") or "").strip()
    scope_val = str(body.get("scope") or "global").strip().lower()
    hist = body.get("history") if isinstance(body.get("history"), list) else None
    use_llm = bool(body.get("use_llm", True))

    task_summary = None
    if task_id:
        t_obj = _cowork_orchestrator._tasks.get(task_id)
        if t_obj is not None:
            task_summary = asdict(t_obj)
            if not proj_p and t_obj.workspace_dir:
                resolved_ws = self._resolve_workspace_or_send_error(
                    str(t_obj.workspace_dir), require_existing_dir=True
                )
                if resolved_ws is None:
                    return
                proj_p = str(resolved_ws)
    if not hist and sess_id and not task_summary:
        hist = _chat_job_manager.load_session_history(sess_id, max_messages=12)

    llm_helper = None
    if use_llm:
        active_m = get_current_model()
        local_m_list, _ = get_all_installed_local_models()
        inst_names = [m["name"] for m in local_m_list]
        can_cloud = _can_route_model_via_cloud(active_m)
        if can_cloud or (inst_names and is_ollama_running()):

            def _distill_llm(sys_p: str, usr_p: str) -> tuple[bool, str]:
                comb = f"{sys_p}\n\n{usr_p}"
                if can_cloud:
                    ok_c, rep_c = query_cloud_ai(
                        prompt=comb, model=active_m, temperature=0.2
                    )
                    if ok_c and rep_c:
                        return True, rep_c
                if inst_names and is_ollama_running():
                    tgt = (
                        active_m
                        if active_m in inst_names
                        else resolve_local_virtual_model(active_m, inst_names)
                    )
                    return _execute_local_ollama_query(
                        tgt, comb, temperature=0.2, num_ctx=4096
                    )
                return False, ""

            llm_helper = _distill_llm

    draft_res = _skill_learner.distill_workflow_draft(
        prompt=u_prompt,
        response=a_reply,
        history=hist,
        task_summary=task_summary,
        project_path=proj_p,
        scope=scope_val,
        llm_fn=llm_helper,
    )
    self._send_json(draft_res, status=200 if draft_res.get("success") else 400)


def post_skills_save_distilled(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    _ensure_agency_presets_seeded_once()
    proj_p = str(body.get("project_path") or "").strip()
    scope_val = str(body.get("scope") or "global").strip().lower()
    if scope_val == "project" and not proj_p:
        self._send_json(
            {"success": False, "error": "Path cannot be empty."},
            status=400,
        )
        return
    res_save = _skill_learner.save_distilled_skill(
        skill_id=str(body.get("id") or "").strip(),
        name=str(body.get("name") or "").strip(),
        slug=str(body.get("slug") or "").strip(),
        description=str(body.get("description") or "").strip(),
        skill_md=str(body.get("skill_md") or "").strip(),
        category=str(body.get("category") or "Workflow Skill").strip(),
        tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
        scope=scope_val,
        project_path=proj_p,
    )
    if res_save.get("success"):
        res_save["plugins"] = load_plugins_list(project_path=proj_p)
    self._send_json(res_save, status=200 if res_save.get("success") else 400)


def post_skills_update(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    _ensure_agency_presets_seeded_once()
    sid = str(body.get("id") or "").strip()
    new_md = str(body.get("skill_md") or "").strip()
    proj_p = str(body.get("project_path") or "").strip()
    req_scope = str(body.get("scope") or "").strip().lower()
    if req_scope == "project" and not proj_p:
        self._send_json(
            {"success": False, "error": "Path cannot be empty."},
            status=400,
        )
        return
    existing = (
        _plugin_mgr.read_skill_bundle_detail(
            sid, project_path=proj_p, include_external=True
        )
        if sid
        else None
    )
    if not existing:
        self._send_json(
            {"success": False, "error": f"Skill '{sid}' not found."}, status=404
        )
    else:
        target_scope = (
            str(body.get("scope") or existing.get("scope") or "global").strip().lower()
        )
        if (
            existing.get("workspace_source")
            and existing["workspace_source"] != ".hugur/skills"
        ):
            # Promoting/updating an external workspace skill writes a trusted copy to .hugur/skills
            target_scope = "project" if proj_p else "global"
        if target_scope == "project" and not proj_p:
            self._send_json(
                {
                    "success": False,
                    "error": "Registered workspace project_path is required for project scope.",
                },
                status=400,
            )
            return
        req_tags = body.get("tags")
        submitted_tags = (
            req_tags if isinstance(req_tags, list) else (existing.get("tags") or [])
        )
        upd_res = _skill_learner.save_distilled_skill(
            skill_id=existing.get("id", sid),
            name=str(body.get("name") or existing.get("name") or sid),
            slug=str(body.get("slug") or existing.get("slug") or sid),
            description=str(
                body.get("description") or existing.get("description") or ""
            ),
            skill_md=new_md,
            category=str(
                body.get("category") or existing.get("category") or "Workflow Skill"
            ),
            tags=submitted_tags,
            scope=target_scope,
            project_path=proj_p,
        )
        if upd_res.get("success"):
            upd_res["plugins"] = load_plugins_list(project_path=proj_p)
        self._send_json(upd_res, status=200 if upd_res.get("success") else 400)


def post_skills_learn_from_chat(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    _ensure_agency_presets_seeded_once()
    u_prompt = str(body.get("prompt") or "").strip()
    a_reply = str(body.get("response") or "").strip()
    sess_id = str(body.get("session_id") or "").strip()
    proj_p = str(body.get("project_path") or "").strip()
    is_eph_skill = _is_ephemeral_request(body)
    if is_eph_skill:
        self._send_json(
            {
                "success": False,
                "error": "Cannot persist learned skills from an ephemeral chat session.",
            },
            status=400,
        )
    elif not u_prompt or not a_reply:
        self._send_json(
            {
                "success": False,
                "error": "Prompt and response required to learn a skill.",
            },
            status=400,
        )
    else:
        learned = _skill_learner.learn_from_chat_turn(
            u_prompt,
            a_reply,
            session_id=sess_id,
            project_path=proj_p,
            force_save=True,
            ephemeral=is_eph_skill,
        )
        if learned is None:
            self._send_json(
                {
                    "success": False,
                    "error": "Skill rejected (secret material or unsafe content detected).",
                },
                status=400,
            )
        else:
            self._send_json(
                {
                    "success": True,
                    "learned_skill": asdict(learned),
                    "plugins": load_plugins_list(),
                }
            )


def post_agents_activate(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    agent_id = body.get("id", "").strip()
    enabled_flag = bool(body.get("enabled", True))
    ok_act, msg_act, plug_obj = activate_agent_as_skill(
        agent_id, _plugin_mgr, enabled=enabled_flag
    )
    if not ok_act:
        self._send_json({"success": False, "error": msg_act}, status=400)
    else:
        self._send_json(
            {
                "success": True,
                "message": msg_act,
                "plugin": plug_obj,
                "plugins": load_plugins_list(),
            }
        )


def _get_route_supervisor_status(self: Any, ctx: RouteContext) -> None:
    handle_antigravity_status(self, ctx.query_params)


def _post_route_supervisor_stop(self: Any, ctx: RouteContext) -> None:
    handle_antigravity_stop(self, ctx.body or {})


def _post_plugin_runtime(self: Any, ctx: RouteContext) -> None:
    from research import plugin_runtime

    body = ctx.body or {}
    raw_project = body.get("project_path")
    if not isinstance(raw_project, str) or not raw_project.strip():
        self._send_json(
            {"success": False, "error": "A registered project is required."}, status=400
        )
        return
    project = self._resolve_workspace_or_send_error(raw_project)
    if project is None:
        return
    if _is_ephemeral_request(body):
        self._send_json(
            {
                "success": False,
                "error": "Plugin execution is unavailable in ephemeral sessions.",
            },
            status=400,
        )
        return
    try:
        name = body.get("plugin", "")
        if not isinstance(name, str):
            raise ValueError("Invalid plugin name")
        action = body.get("action", "servers")
        if action == "servers":
            result = {
                "servers": plugin_runtime.registered_mcp_servers(str(project), name)
            }
        elif action in {"connect", "hook"}:
            if body.get("confirm") is not True:
                self._send_json(
                    {
                        "success": False,
                        "error": "Plugin execution requires confirmation.",
                    },
                    status=403,
                )
                return
            root, identity = plugin_runtime.load_registered_plugin(project, name)
            import hashlib

            digest = hashlib.sha256(
                json.dumps(identity, sort_keys=True).encode()
            ).hexdigest()
            if body.get("approved_digest") != digest:
                raise ValueError(
                    "Plugin approval version differs from the active version"
                )
            if action == "connect":
                result = {
                    "servers": plugin_runtime.connect_plugin_mcp(
                        str(project),
                        name,
                        _mcp_hub,
                        lambda _: True,
                        approved_digest=digest,
                    )
                }
            else:
                payload = body.get("payload", {})
                if not isinstance(payload, dict):
                    raise ValueError("Hook payload must be an object")
                result = plugin_runtime.run_plugin_hooks(
                    str(project),
                    name,
                    body.get("event", ""),
                    payload,
                    approved_digest=digest,
                    confirm_fn=lambda _: True,
                )
        else:
            raise ValueError("Unknown plugin runtime action")
        self._send_json({"success": True, **result})
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `agents` routes on the central RouteRegistry."""
    registry.register(
        "POST", "/api/plugins/runtime", _post_plugin_runtime, namespace="agents"
    )
    registry.register("GET", "/api/team/roster", get_team_roster, namespace="agents")
    registry.register("GET", "/api/team/status", get_team_status, namespace="agents")
    registry.register(
        "GET",
        "/api/cowork/supervisor/status",
        _get_route_supervisor_status,
        namespace="agents",
    )
    registry.register(
        "GET", "/api/team/office_control", get_team_office_control, namespace="agents"
    )
    registry.register("GET", "/api/skills", get_skills, namespace="agents")
    registry.register("GET", "/api/skills/read", get_skills_read, namespace="agents")
    registry.register("GET", "/api/plugins/list", get_plugins_list, namespace="agents")
    registry.register(
        "GET", "/api/skills/learned", get_skills_learned, namespace="agents"
    )
    registry.register(
        "GET", "/api/agents/catalog", get_agents_catalog, namespace="agents"
    )
    registry.register("POST", "/api/team/assign", post_team_assign, namespace="agents")
    registry.register("POST", "/api/team/run", post_team_run, namespace="agents")
    registry.register("POST", "/api/team/cancel", post_team_cancel, namespace="agents")
    registry.register(
        "POST", "/api/team/explore", post_team_explore, namespace="agents"
    )
    registry.register("POST", "/api/team/plan", post_team_plan, namespace="agents")
    registry.register("POST", "/api/team/debug", post_team_debug, namespace="agents")
    registry.register("POST", "/api/team/ticket", post_team_ticket, namespace="agents")
    registry.register("POST", "/api/team/hire", post_team_hire, namespace="agents")
    registry.register("POST", "/api/team/budget", post_team_budget, namespace="agents")
    registry.register(
        "POST", "/api/team/routine", post_team_routine, namespace="agents"
    )
    registry.register(
        "POST", "/api/team/para_memory", post_team_para_memory, namespace="agents"
    )
    registry.register(
        "POST", "/api/skills/toggle", post_skills_toggle, namespace="agents"
    )
    registry.register(
        "POST", "/api/antigravity/run", post_antigravity_run, namespace="agents"
    )
    registry.register(
        "POST",
        "/api/cowork/supervisor/stop",
        _post_route_supervisor_stop,
        namespace="agents",
    )
    registry.register(
        "POST", "/api/skills/optimize", post_skills_optimize, namespace="agents"
    )
    registry.register(
        "POST", "/api/plugins/save", post_plugins_save, namespace="agents"
    )
    registry.register(
        "POST", "/api/plugins/delete", post_plugins_delete, namespace="agents"
    )
    registry.register(
        "POST",
        "/api/skills/preview_distill",
        post_skills_preview_distill,
        namespace="agents",
    )
    registry.register(
        "POST",
        "/api/skills/save_distilled",
        post_skills_save_distilled,
        namespace="agents",
    )
    registry.register(
        "POST", "/api/skills/update", post_skills_update, namespace="agents"
    )
    registry.register(
        "POST",
        "/api/skills/learn_from_chat",
        post_skills_learn_from_chat,
        namespace="agents",
    )
    registry.register(
        "POST", "/api/agents/activate", post_agents_activate, namespace="agents"
    )
