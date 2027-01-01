# ruff: noqa: E402
"""Bridge HTTP route handlers for the `cowork` domain namespace."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import _agent_executor
from ..events import (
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


def get_cowork_runbooks(self: Any, ctx: RouteContext) -> None:
    self._send_json({"success": True, "runbooks": list(NEXUS_RUNBOOKS.values())})


def get_cowork_tasks(self: Any, ctx: RouteContext) -> None:
    tasks = _cowork_orchestrator.list_tasks(limit=30)
    self._send_json({"success": True, "tasks": [asdict(t) for t in tasks]})


def get_cowork_tasks_graph(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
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


def get_cowork_folders(self: Any, ctx: RouteContext) -> None:
    folders = _connected_folders_mgr.list_folders()
    self._send_json({"success": True, "folders": [asdict(f) for f in folders]})


def get_cowork_memory(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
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


def get_cowork_voice(self: Any, ctx: RouteContext) -> None:
    profile = _stylometry_analyzer.load_profile()
    self._send_json(
        {
            "success": True,
            "profile": asdict(profile) if profile else None,
        }
    )


def post_cowork_tasks_create(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_tasks_run_auto(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    tid = body.get("task_id", "").strip()
    mode = body.get("mode", "team")
    _agent_executor.submit(_run_cowork_background_loop, tid, mode)
    self._send_json({"success": True, "task_id": tid, "status": "running"})


def post_cowork_tasks_progress(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_tasks_complete(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    tid = body.get("task_id", "").strip()
    summary = body.get("summary", "").strip()
    deliv = body.get("deliverables", [])
    ok_c = _cowork_orchestrator.complete_task(tid, summary=summary, deliverables=deliv)
    if ok_c:
        _publish_cowork_event(tid, action="complete")
    task = _cowork_orchestrator.get_task(tid) if not ok_c else None
    reason = (
        str(task.error_message or "").strip()
        if task is not None
        else "Task was not found or is not running."
    ) or "Task could not be completed in its current state."
    self._send_json(
        {
            "success": ok_c,
            "task_id": tid,
            **({"error": reason[:170]} if not ok_c else {}),
        },
        status=200 if ok_c else 409,
    )


def post_cowork_tasks_pause(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_tasks_resume(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_tasks_cancel(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_folders_connect(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_folders_disconnect(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_memory_save(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_memory_delete(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_memory_clear(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_voice_analyze(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_voice_delete(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_council(self: Any, ctx: RouteContext) -> None:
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


def post_cowork_tasks_handoff(self: Any, ctx: RouteContext) -> None:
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
    registry.register(
        "GET", "/api/cowork/runbooks", get_cowork_runbooks, namespace="cowork"
    )
    registry.register("GET", "/api/cowork/tasks", get_cowork_tasks, namespace="cowork")
    registry.register(
        "GET", "/api/cowork/tasks/graph", get_cowork_tasks_graph, namespace="cowork"
    )
    registry.register(
        "GET", "/api/cowork/folders", get_cowork_folders, namespace="cowork"
    )
    registry.register(
        "GET", "/api/cowork/memory", get_cowork_memory, namespace="cowork"
    )
    registry.register("GET", "/api/cowork/voice", get_cowork_voice, namespace="cowork")
    registry.register(
        "POST", "/api/cowork/tasks/create", post_cowork_tasks_create, namespace="cowork"
    )
    registry.register(
        "POST",
        "/api/cowork/tasks/run_auto",
        post_cowork_tasks_run_auto,
        namespace="cowork",
    )
    registry.register(
        "POST",
        "/api/cowork/tasks/progress",
        post_cowork_tasks_progress,
        namespace="cowork",
    )
    registry.register(
        "POST",
        "/api/cowork/tasks/complete",
        post_cowork_tasks_complete,
        namespace="cowork",
    )
    registry.register(
        "POST", "/api/cowork/tasks/pause", post_cowork_tasks_pause, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/resume", post_cowork_tasks_resume, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/tasks/cancel", post_cowork_tasks_cancel, namespace="cowork"
    )
    registry.register(
        "POST",
        "/api/cowork/folders/connect",
        post_cowork_folders_connect,
        namespace="cowork",
    )
    registry.register(
        "POST",
        "/api/cowork/folders/disconnect",
        post_cowork_folders_disconnect,
        namespace="cowork",
    )
    registry.register(
        "POST", "/api/cowork/memory/save", post_cowork_memory_save, namespace="cowork"
    )
    registry.register(
        "POST",
        "/api/cowork/memory/delete",
        post_cowork_memory_delete,
        namespace="cowork",
    )
    registry.register(
        "POST", "/api/cowork/memory/clear", post_cowork_memory_clear, namespace="cowork"
    )
    registry.register(
        "POST",
        "/api/cowork/voice/analyze",
        post_cowork_voice_analyze,
        namespace="cowork",
    )
    registry.register(
        "POST", "/api/cowork/voice/delete", post_cowork_voice_delete, namespace="cowork"
    )
    registry.register(
        "POST", "/api/cowork/council", post_cowork_council, namespace="cowork"
    )
    registry.register(
        "POST",
        "/api/cowork/tasks/handoff",
        post_cowork_tasks_handoff,
        namespace="cowork",
    )
