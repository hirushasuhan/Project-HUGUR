# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `cowork` domain namespace."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import (
    _agent_executor,
    _extract_cowork_str,
    _extract_cowork_str_list,
    _publish_cowork_event,
)
from ..lazy import (
    NEXUS_RUNBOOKS,
    ThoughtGraph,
    _auto_memory_mgr,
    _auto_memory_mod,
    _connected_folders_mgr,
    _cowork_orchestrator,
    asdict,
)
from ..models_service import is_memory_enabled
from ..presets import _council_runner, _stylometry_analyzer
from ..router import RouteContext, RouteRegistry
from ..system_service import _run_cowork_background_loop


def _get_route_42(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "runbooks": list(NEXUS_RUNBOOKS.values())})


def _get_route_69(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tasks = _cowork_orchestrator.list_tasks(limit=30)
    self._send_json({"success": True, "tasks": [asdict(t) for t in tasks]})


def _get_route_70(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = query_params.get("task_id", [""])[0].strip()
    task = _cowork_orchestrator.get_task(tid)
    if not task:
        self._send_json(
            {"success": False, "error": f"Task not found: {tid}"}, status=404
        )
    elif task.graph_path and Path(task.graph_path).exists():
        try:
            g = ThoughtGraph.load(Path(task.graph_path))
            self._send_json(
                {
                    "success": True,
                    "task_id": tid,
                    "graph": g.to_dict(),
                    "mermaid": g.to_mermaid(),
                }
            )
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=500)
    else:
        self._send_json({"success": True, "task_id": tid, "graph": None, "mermaid": ""})


def _get_route_71(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    folders = _connected_folders_mgr.list_folders()
    self._send_json({"success": True, "folders": [asdict(f) for f in folders]})


def _get_route_72(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m_type = query_params.get("type", [None])[0]
    mems = _auto_memory_mgr.list_all(mem_type=m_type)
    serializable = {k: [asdict(e) for e in v] for k, v in mems.items()}
    self._send_json(
        {
            "success": True,
            "memory": serializable,
            "memory_enabled": is_memory_enabled(),
        }
    )


def _get_route_73(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    profile = _stylometry_analyzer.load_profile()
    self._send_json(
        {
            "success": True,
            "profile": asdict(profile) if profile else None,
        }
    )


def _post_route_185(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    title = body.get("title", "Cowork Task").strip()
    goal = body.get("goal", "").strip()
    folder = body.get("workspace_dir") or body.get("folder", "")
    items = body.get("checklist", [])
    exec_mode = body.get("mode", "team").strip() or "team"
    runbook = body.get("runbook", "auto").strip() or "auto"
    task_model = str(body.get("model") or "").strip()
    auto_run = bool(body.get("auto_run", False))
    task = _cowork_orchestrator.start_task(
        title=title,
        goal=goal,
        workspace_dir=folder,
        checklist_items=items,
        mode=exec_mode,
        runbook=runbook,
        model_name=task_model,
    )
    _publish_cowork_event(task.task_id, action="create")
    if auto_run:
        _agent_executor.submit(_run_cowork_background_loop, task.task_id, exec_mode)
    self._send_json({"success": True, "task": asdict(task)})


def _post_route_186(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = body.get("task_id", "").strip()
    mode = body.get("mode", "team")
    _agent_executor.submit(_run_cowork_background_loop, tid, mode)
    self._send_json({"success": True, "task_id": tid, "status": "running"})


def _post_route_187(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = body.get("task_id", "").strip()
    msg = body.get("message", "").strip()
    step_id = body.get("completed_step_id")
    ok_p = _cowork_orchestrator.update_task_progress(
        tid, message=msg, completed_step_id=step_id
    )
    if ok_p:
        _publish_cowork_event(tid, action="progress")
    self._send_json({"success": ok_p, "task_id": tid})


def _post_route_188(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = body.get("task_id", "").strip()
    summary = body.get("summary", "").strip()
    deliv = body.get("deliverables", [])
    ok_c = _cowork_orchestrator.complete_task(tid, summary=summary, deliverables=deliv)
    if ok_c:
        _publish_cowork_event(tid, action="complete")
    self._send_json({"success": ok_c, "task_id": tid})


def _post_route_189(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = body.get("task_id", "").strip()
    reason = body.get("reason", "Paused by user.").strip()
    ok_p = _cowork_orchestrator.pause_task(tid, reason=reason)
    if ok_p:
        _publish_cowork_event(tid, action="pause")
    self._send_json(
        {
            "success": ok_p,
            "task_id": tid,
            "status": "PAUSED" if ok_p else "NOT_FOUND",
        }
    )


def _post_route_190(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid = body.get("task_id", "").strip()
    resumed = _cowork_orchestrator.resume_task(tid)
    if resumed:
        _publish_cowork_event(tid, action="resume")
        _agent_executor.submit(_run_cowork_background_loop, tid, resumed.mode or "team")
        self._send_json(
            {
                "success": True,
                "task_id": tid,
                "status": resumed.status,
                "task": asdict(resumed),
            }
        )
    else:
        self._send_json(
            {"success": False, "error": f"Cannot resume task: {tid}"},
            status=404,
        )


def _post_route_191(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid, tid_err = _extract_cowork_str(body, "task_id", required=True)
    reason, reason_err = _extract_cowork_str(
        body, "reason", required=False, default="Cancelled by user."
    )
    if tid_err or reason_err:
        self._send_json({"success": False, "error": tid_err or reason_err}, status=400)
    else:
        ok_x = _cowork_orchestrator.cancel_task(
            tid, reason=reason or "Cancelled by user."
        )
        if ok_x:
            _publish_cowork_event(tid, action="cancel")
            self._send_json(
                {
                    "success": True,
                    "task_id": tid,
                    "status": "CANCELLED",
                }
            )
        else:
            self._send_json(
                {
                    "success": False,
                    "task_id": tid,
                    "status": "NOT_FOUND",
                    "error": f"Task not found: {tid}",
                }
            )


def _post_route_192(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    host_p, path_err = _extract_cowork_str(body, "path", required=True)
    name, name_err = _extract_cowork_str(body, "name", required=False, default="")
    if path_err or name_err:
        self._send_json({"success": False, "error": path_err or name_err}, status=400)
    else:
        try:
            cf = _connected_folders_mgr.connect_folder(
                host_p, name=name if name else None
            )
            self._send_json({"success": True, "folder": asdict(cf)})
        except Exception as e:
            self._send_json({"success": False, "error": str(e)}, status=400)


def _post_route_193(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    fid, fid_err = _extract_cowork_str(body, "folder_id", required=True)
    if fid_err:
        self._send_json({"success": False, "error": fid_err}, status=400)
    else:
        ok_dc = _connected_folders_mgr.disconnect_folder(fid)
        if ok_dc:
            self._send_json({"success": True, "folder_id": fid})
        else:
            self._send_json(
                {
                    "success": False,
                    "folder_id": fid,
                    "error": f"Folder not found: {fid}",
                }
            )


def _post_route_194(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    mt, mt_err = _extract_cowork_str(
        body, "mem_type", required=False, default="user", allow_null=False
    )
    k, k_err = _extract_cowork_str(body, "key", required=True)
    c, c_err = _extract_cowork_str(body, "content", required=True)
    src, src_err = _extract_cowork_str(body, "source", required=False, default="user")
    if mt_err or k_err or c_err or src_err:
        self._send_json(
            {
                "success": False,
                "error": mt_err or k_err or c_err or src_err,
            },
            status=400,
        )
    else:
        try:
            entry = _auto_memory_mgr.save(
                mem_type=mt or "user", key=k, content=c, source=src or "user"
            )
            self._send_json({"success": True, "entry": asdict(entry)})
        except ValueError as exc:
            self._send_json(
                {"success": False, "error": str(exc)},
                status=400,
            )


def _post_route_195(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    mt, mt_err = _extract_cowork_str(
        body, "mem_type", required=False, default="user", allow_null=False
    )
    k, k_err = _extract_cowork_str(body, "key", required=True)
    if mt_err or k_err:
        self._send_json({"success": False, "error": mt_err or k_err}, status=400)
    else:
        ok_d = _auto_memory_mgr.delete(mem_type=mt or "user", key=k)
        if ok_d:
            self._send_json({"success": True, "key": k})
        else:
            self._send_json(
                {
                    "success": False,
                    "key": k,
                    "error": f"Memory entry not found: {k}",
                }
            )


def _post_route_196(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    mt, mt_err = _extract_cowork_str(
        body, "mem_type", required=False, default="", allow_null=True
    )
    if mt_err:
        self._send_json({"success": False, "error": mt_err}, status=400)
    else:
        clean_mt = (mt or "").strip() or None
        valid_types = tuple(_auto_memory_mod.VALID_MEMORY_TYPES)
        if clean_mt is not None and clean_mt not in valid_types:
            self._send_json(
                {
                    "success": False,
                    "error": f"Invalid memory type: {clean_mt}",
                },
                status=400,
            )
        else:
            _auto_memory_mgr.clear(clean_mt)
            self._send_json(
                {
                    "success": True,
                    "cleared": clean_mt or "all",
                }
            )


def _post_route_197(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    samples = body.get("samples", [])
    tone = body.get("tone")
    if not samples:
        self._send_json(
            {"success": False, "error": "Samples list cannot be empty."},
            status=400,
        )
    else:
        prof = _stylometry_analyzer.analyze_samples(samples, preferred_tone=tone)
        saved_p = _stylometry_analyzer.save_profile(prof)
        self._send_json(
            {"success": True, "profile": asdict(prof), "path": str(saved_p)}
        )


def _post_route_198(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    ok_del = _stylometry_analyzer.delete_profile()
    if ok_del:
        self._send_json({"success": True})
    else:
        self._send_json(
            {
                "success": False,
                "error": "No writing style profile found to reset.",
            }
        )


def _post_route_199(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    c_prompt = body.get("prompt", "").strip()
    c_models = body.get("models")
    if not c_prompt:
        self._send_json(
            {"success": False, "error": "Prompt cannot be empty."}, status=400
        )
    else:
        try:
            c_res = _council_runner.run(prompt=c_prompt, models=c_models)
            self._send_json({"success": True, "result": asdict(c_res)})
        except Exception as e:
            self._send_json({"success": False, "error": str(e)}, status=500)


def _post_route_200(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tid, tid_err = _extract_cowork_str(body, "task_id", required=True)
    decisions, dec_err = _extract_cowork_str_list(body, "decisions")
    risks, risk_err = _extract_cowork_str_list(body, "risks")
    verified, ver_err = _extract_cowork_str_list(body, "verified")
    val_err = tid_err or dec_err or risk_err or ver_err
    if val_err:
        self._send_json({"success": False, "error": val_err}, status=400)
    else:
        handoff = _cowork_orchestrator.generate_author_handoff(
            task_id=tid,
            decisions=decisions,
            risks=risks,
            verified_commands=verified,
        )
        if handoff:
            self._send_json({"success": True, "task_id": tid, "handoff": handoff})
        else:
            self._send_json(
                {"success": False, "error": f"Task not found: {tid}"},
                status=404,
            )


def register_routes(registry: RouteRegistry) -> None:
    """Register all `cowork` routes on the central RouteRegistry."""
    registry.register("GET", "/api/cowork/runbooks", _get_route_42, namespace="cowork")
    registry.register("GET", "/api/cowork/tasks", _get_route_69, namespace="cowork")
    registry.register(
        "GET", "/api/cowork/tasks/graph", _get_route_70, namespace="cowork"
    )
    registry.register("GET", "/api/cowork/folders", _get_route_71, namespace="cowork")
    registry.register("GET", "/api/cowork/memory", _get_route_72, namespace="cowork")
    registry.register("GET", "/api/cowork/voice", _get_route_73, namespace="cowork")
    registry.register(
        "POST", "/api/cowork/tasks/create", _post_route_185, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/run_auto", _post_route_186, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/progress", _post_route_187, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/complete", _post_route_188, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/pause", _post_route_189, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/resume", _post_route_190, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/cancel", _post_route_191, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/folders/connect", _post_route_192, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/folders/disconnect", _post_route_193, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/memory/save", _post_route_194, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/memory/delete", _post_route_195, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/memory/clear", _post_route_196, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/voice/analyze", _post_route_197, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/voice/delete", _post_route_198, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/council", _post_route_199, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/handoff", _post_route_200, namespace="cowork"
    )
