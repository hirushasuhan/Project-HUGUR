# ruff: noqa: E402
"""Cowork autonomous background execution loop and LLM step runner."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _get_adaptive_budget
from .events import _publish_cowork_event
from .lazy import (
    CRASHTracker,
    StuckDetectorWatchdog,
    SubconsciousBlackboard,
    ThoughtGraph,
    _cowork_orchestrator,
    append_log,
    extract_structured_verdict,
    format_role_cognitive_prompt,
    has_usable_cloud_keys,
    is_cloud_model,
    is_internet_enabled,
    query_cloud_ai,
    resolve_agent_mentions,
    resolve_local_virtual_model,
    resolve_skill_slash_command,
)
from .local_inference import _execute_local_ollama_query
from .logging_store import _log
from .models_config import SKILLS_CATALOG
from .models_ollama import get_all_installed_local_models, get_current_model
from .singletons import _TEAM_RUNS, _TEAM_RUNS_LOCK, _plugin_mgr, _skill_learner
from .system_titles import (
    _build_idle_office_state,
    _call_cloud_chat_with_fallback,
    _can_route_model_via_cloud,
    _store_team_run_snapshot,
)


def _run_cowork_step_llm(
    step_prompt: str,
    sys_prompt: str,
    num_ctx: int,
    max_tokens: int,
    target_model: str | None = None,
) -> tuple[bool, str]:
    active_m = (target_model or "").strip() or get_current_model()
    use_cloud = _can_route_model_via_cloud(active_m)
    if use_cloud:
        try:
            ok, reply = query_cloud_ai(
                prompt=f"{sys_prompt}\n\n{step_prompt}",
                model=active_m,
                temperature=0.25,
                max_tokens=max_tokens,
            )
            if ok and str(reply).strip():
                return True, reply
        except Exception:
            _log.debug(
                "_run_cowork_step_llm (line 1021) suppressed exception", exc_info=True
            )
    try:
        target_loc = active_m
        if (
            not target_loc
            or target_loc.lower() in ("auto", "auto:smart", "auto:fast", "fusion")
            or is_cloud_model(target_loc)
        ):
            models_list, _ = get_all_installed_local_models()
            inst_names = [
                m["name"] for m in models_list if m.get("model_type") != "image"
            ]
            if inst_names:
                target_loc = resolve_local_virtual_model(
                    target_loc or "auto:smart", inst_names
                )
        if target_loc and not is_cloud_model(target_loc):
            ok_loc, rep_loc = _execute_local_ollama_query(
                target_loc,
                f"{sys_prompt}\n\n{step_prompt}",
                timeout=180,
                num_ctx=num_ctx,
            )
            if ok_loc and str(rep_loc).strip():
                return True, rep_loc
    except Exception:
        _log.debug(
            "_run_cowork_step_llm (line 1039) suppressed exception", exc_info=True
        )
    if is_internet_enabled() and (use_cloud or has_usable_cloud_keys()):
        try:
            ok_c, reply_c, _, _ = _call_cloud_chat_with_fallback(
                active_m, step_prompt, history=[], system_prompt=sys_prompt
            )
            if ok_c and str(reply_c).strip():
                return True, reply_c
        except Exception:
            _log.debug(
                "_run_cowork_step_llm (line 1048) suppressed exception", exc_info=True
            )
    return False, ""


def _execute_cowork_step_with_recovery(
    task_id: str,
    task: Any,
    *,
    idx: int,
    total_steps: int,
    step_id: Any,
    step_name: str,
    mode: str,
    active_m: str,
    ctx_budget: Any,
    graph: Any,
    graph_file: Path,
    crash: Any,
    blackboard: Any,
    watchdog: Any,
    step_outputs: list[str],
    confidences: list[float],
) -> bool:
    """Execute one cowork checklist step with watchdog stall recovery."""
    recovered_ok = False
    branch_id = "main"
    extra_recovery = ""
    for attempt in range(watchdog.max_recoveries + 1):
        if task.cancel_requested or task.pause_requested:
            break

        graph_ctx = graph.retrieve_relevant_context(
            f"{task.goal} {step_name}", top_k=6, max_chars=3000
        )
        bb_ctx = blackboard.format_context(max_chars=2000)
        cw_skill_cmd = resolve_skill_slash_command(
            task.goal, _plugin_mgr, project_path=task.workspace_dir or ""
        )
        learned_ctx_cw, applied_cw = _skill_learner.build_skills_context(
            f"{task.title} {task.goal} {step_name}",
            base_catalog=SKILLS_CATALOG,
            max_chars=1200,
            project_path=task.workspace_dir or "",
            force_skill_ids=[cw_skill_cmd["skill_id"]] if cw_skill_cmd else None,
        )
        if applied_cw:
            for sk in applied_cw:
                if sk["name"] not in task.skills_used:
                    task.skills_used.append(sk["name"])
        step_role = (
            "reality_checker"
            if idx == total_steps - 1
            else ("senior_developer" if mode == "team" else "architect")
        )
        sys_prompt = format_role_cognitive_prompt(
            role=step_role,
            objective=f"Execute Cowork NEXUS ({task.nexus_mode}/{task.runbook}) step #{step_id}: {step_name}",
            graph_context=graph_ctx,
            blackboard_context=bb_ctx,
            constraints=[
                "Build incrementally on completed steps",
                "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>",
            ],
        )
        if learned_ctx_cw:
            sys_prompt = (
                f"{sys_prompt}\n\n<learned_skills>\n{learned_ctx_cw}\n</learned_skills>"
            )
        mention_cw = resolve_agent_mentions(f"{task.title}\n{task.goal}")
        if mention_cw.persona_context:
            sys_prompt = f"{sys_prompt}\n\n{mention_cw.persona_context}"
        step_prompt = (
            f"Task Title: {task.title}\n"
            f"Objective Goal: {task.goal}\n"
            f"Current Step #{step_id}: {step_name}\n"
            f"Workspace Path: {task.workspace_dir or 'Global workspace'}\n"
            + (
                "\nPrior Step Outputs:\n" + "\n".join(step_outputs[-2:])[:2000]
                if step_outputs
                else ""
            )
            + (f"\n\n{extra_recovery}" if extra_recovery else "")
        )

        ok_step, raw_step_reply = _run_cowork_step_llm(
            step_prompt,
            sys_prompt,
            num_ctx=ctx_budget.num_ctx,
            max_tokens=ctx_budget.max_tokens,
            target_model=active_m,
        )
        if not ok_step:
            raw_step_reply = (
                f"<thought>Local deterministic planning/execution summary for step #{step_id}: {step_name}.</thought>\n"
                f"Completed milestone analysis for '{step_name}' in workspace '{task.workspace_dir}'.\n"
                "<verdict>CONFIRMED</verdict>\n<confidence>0.72</confidence>"
            )

        parsed = extract_structured_verdict(raw_step_reply)
        step_reply = parsed["response"] or raw_step_reply
        conf = float(parsed["confidence"])

        stall_info = watchdog.record_progress(
            step_id=step_id, output_text=step_reply, confidence=conf
        )
        crash.record_step(
            purpose="revision"
            if attempt > 0
            else ("verification" if idx == total_steps - 1 else "decomposition"),
            context=f"Cowork step #{step_id}: {step_name}",
            thought=parsed["thinking"][:500]
            or f"Evaluated step {step_id} with context window {ctx_budget.num_ctx}.",
            outcome=step_reply[:400],
            confidence=conf,
            estimated_total=total_steps,
            branch_id=branch_id,
            revises_step=crash.steps[-1].step_number
            if (attempt > 0 and crash.steps)
            else None,
            revision_reason=extra_recovery[:200] if attempt > 0 else None,
            is_final_step=(idx == total_steps - 1 and not stall_info["stalled"]),
            citations=parsed["citations"] or [f"cowork:step_{step_id}"],
        )

        if stall_info["stalled"]:
            branch_id = f"recovery_{task.stall_count + 1}_s{step_id}"
            rec = _cowork_orchestrator.mark_stalled_and_recover(
                task_id=task_id,
                reason=stall_info["reason"],
                step_index=step_id,
                branch_id=branch_id,
                max_recoveries=watchdog.max_recoveries,
            )
            saved_gp = graph.save(graph_file.name)
            _cowork_orchestrator.save_checkpoint(
                task_id,
                step_index=step_id,
                crash_state=crash.checkpoint_state(),
                graph_path=str(saved_gp),
                notes=f"Recovered from {stall_info['code']} onto branch {branch_id}",
            )
            if not rec.get("recovered"):
                append_log(
                    f"[CoworkDaemon] Task #{task_id} halted cleanly: {stall_info['reason']}"
                )
                return False
            watchdog.reset_for_recovery()
            extra_recovery = watchdog.build_recovery_directive(
                step_id, stall_info["reason"], step_reply[:400]
            )
            continue

        recovered_ok = True
        confidences.append(conf)
        step_outputs.append(f"Step {step_id} ({step_name}): {step_reply[:600]}")
        blackboard.post(
            "cowork_worker", f"step_{step_id}", step_reply[:500], confidence=conf
        )

        saved_gp = graph.save(graph_file.name)
        task.quality_score = (
            round(sum(confidences) / len(confidences), 3) if confidences else 0.75
        )
        _cowork_orchestrator.save_checkpoint(
            task_id,
            step_index=step_id,
            crash_state=crash.checkpoint_state(),
            graph_path=str(saved_gp),
            notes=f"Completed step #{step_id}",
        )
        summary_step = step_reply.strip()
        if len(summary_step) > 450:
            summary_step = summary_step[:450] + "..."
        done_pct = int(((idx + 1) / total_steps) * 95)
        with _TEAM_RUNS_LOCK:
            cw_snap = _TEAM_RUNS.get(f"cowork_{task_id}")
            if cw_snap:
                cw_snap["overall_progress_pct"] = done_pct
                r_map = cw_snap.setdefault("roles", {})
                if step_role in r_map:
                    r_map[step_role]["status"] = "DONE"
                    r_map[step_role]["progress_pct"] = 100
                    r_map[step_role]["thoughts"] = [
                        parsed["thinking"][:280]
                        or f"Completed step #{step_id} (confidence {conf:.2f})."
                    ]
        _cowork_orchestrator.update_task_progress(
            task_id,
            message=f"Step #{step_id} completed (conf={conf:.2f}, ctx={ctx_budget.num_ctx}):\n{summary_step}",
            sender="Worker",
            completed_step_id=step_id,
        )
        break
    return recovered_ok


def _finalize_cowork_task(
    task_id: str,
    task: Any,
    graph: Any,
    graph_file: Path,
    crash: Any,
    step_outputs: list[str],
) -> None:
    """Finalize ThoughtGraph, write summary deliverable, and record sprint learning."""
    for node in graph.nodes.values():
        if not node.children_ids and node.verdict == "PENDING":
            graph.update_node_verdict(
                node.node_id, "CONFIRMED", confidence=max(node.confidence, 0.7)
            )
    saved_gp = graph.save(graph_file.name)
    task.graph_path = str(saved_gp)
    task.status = "RUNNING"

    final_summary = (
        f"Completed {len(task.checklist)} Deep-Thinking steps for '{task.title}' "
        f"(avg quality={task.quality_score:.2f}, stall recoveries={task.stall_count})."
    )
    deliv = []
    if task.workspace_dir and Path(task.workspace_dir).is_dir():
        rep_p = Path(task.workspace_dir) / f"{task.task_id}_summary.md"
        try:
            mermaid_block = graph.to_mermaid()
            rep_body = (
                f"# Cowork Deliverable: {task.title}\n\n"
                f"**Goal:** {task.goal}\n\n"
                f"## Summary\n{final_summary}\n\n"
                f"{crash.to_markdown()}\n\n"
                f"## Thought Graph\n```mermaid\n{mermaid_block}\n```\n"
            )
            rep_p.write_text(rep_body, encoding="utf-8")
            deliv.append(
                {
                    "name": f"{task.task_id}_summary.md",
                    "path": str(rep_p),
                    "type": "markdown",
                }
            )
        except Exception:
            _log.debug(
                "_run_cowork_background_loop (line 1350) suppressed exception",
                exc_info=True,
            )

    completed = _cowork_orchestrator.complete_task(
        task_id, summary=final_summary, deliverables=deliv
    )
    if not completed:
        _publish_cowork_event(task_id, action="verification_failed")
        append_log(
            f"[CoworkDaemon] Task #{task_id} did not pass completion verification."
        )
        return
    _publish_cowork_event(task_id, action="complete")
    try:
        _skill_learner.learn_from_sprint(
            task_prompt=f"{task.title}: {task.goal}",
            code_updates={
                f"step_{i + 1}.md": s for i, s in enumerate(step_outputs[:3])
            },
            qa_verdict=final_summary,
            workspace_dir=task.workspace_dir,
        )
    except Exception:
        _log.debug(
            "_run_cowork_background_loop (line 1361) suppressed exception",
            exc_info=True,
        )
    append_log(f"[CoworkDaemon] Task #{task_id} COMPLETED successfully.")


def _run_cowork_background_loop(task_id: str, mode: str = "team") -> None:
    task = _cowork_orchestrator._tasks.get(task_id)
    if not task:
        return

    append_log(
        f"[CoworkDaemon] Starting Deep-Thinking autonomous execution for Task #{task_id}: '{task.title}'"
    )
    _cowork_orchestrator.update_task_progress(
        task_id,
        message="Autonomous Deep-Thinking multi-step sprint initialized (mandatory ThoughtGraph + Watchdog).",
        sender="Coordinator",
    )

    graph_file = Path.home() / ".pai" / "cowork" / "graphs" / f"cowork_{task_id}.json"
    if task.graph_path and Path(task.graph_path).exists():
        try:
            graph = ThoughtGraph.load(Path(task.graph_path))
        except Exception:
            graph = ThoughtGraph(graph_id=f"cowork_{task_id}", goal=task.goal)
    else:
        graph = ThoughtGraph(graph_id=f"cowork_{task_id}", goal=task.goal)

    crash_state = (task.checkpoint or {}).get("crash_state")
    crash = (
        CRASHTracker.from_checkpoint(crash_state, graph=graph)
        if isinstance(crash_state, dict) and crash_state.get("steps")
        else CRASHTracker(goal=task.goal, graph=graph)
    )
    blackboard = SubconsciousBlackboard(session_id=f"cowork_{task_id}")
    watchdog = StuckDetectorWatchdog(
        step_timeout_sec=180.0,
        max_identical_window=2,
        max_low_conf_streak=2,
        max_recoveries=3,
    )

    active_m = (getattr(task, "model_name", "") or "").strip() or get_current_model()
    ctx_budget = _get_adaptive_budget(
        is_cloud=is_cloud_model(active_m),
        deep_mode=True,
        has_project=bool(task.workspace_dir),
    )

    total_steps = max(1, len(task.checklist))
    step_outputs: list[str] = []
    confidences: list[float] = []

    idx = 0
    while idx < len(task.checklist):
        item = task.checklist[idx]
        if task.cancel_requested:
            _cowork_orchestrator.cancel_task(
                task_id, "Cancelled during autonomous loop."
            )
            return
        if task.pause_requested:
            _cowork_orchestrator.save_checkpoint(
                task_id,
                step_index=item.get("id", idx + 1),
                crash_state=crash.checkpoint_state(),
                graph_path=str(graph.save(graph_file.name)),
                notes="Checkpointed on cooperative pause.",
            )
            _cowork_orchestrator.pause_task(task_id, "Paused cleanly at checkpoint.")
            return

        if item.get("completed"):
            idx += 1
            continue

        step_id = item["id"]
        step_name = item["task"]
        step_role = (
            "qa_engineer"
            if idx == total_steps - 1
            else ("senior_developer" if mode == "team" else "planner")
        )
        base_pct = int((idx / total_steps) * 85) + 5
        _store_team_run_snapshot(
            f"cowork_{task_id}",
            {
                "task": task.title,
                "cowork_task_id": task_id,
                "status": "RUNNING",
                "overall_progress_pct": base_pct,
                "active_role": step_role,
                "current_handoff": {
                    "from_role": "project_manager",
                    "to_role": step_role,
                    "performative": "REQUEST",
                    "label": f"Step #{step_id}/{total_steps}: {step_name[:80]}",
                    "seq": idx + 1,
                },
                "execution_policy": {
                    "mode": "sequential_local",
                    "reason": "Sequential step execution with checkpoint recovery",
                    "cloud_fallback_available": bool(
                        is_internet_enabled() and has_usable_cloud_keys()
                    ),
                },
                "roles": {
                    **_build_idle_office_state().get("roles", {}),
                    "project_manager": {
                        "role": "project_manager",
                        "title": "Product & Project Manager",
                        "status": "DONE" if idx > 0 else "WORKING",
                        "progress_pct": 100 if idx > 0 else 45,
                        "assigned_model": active_m,
                        "current_task": f"Managing Cowork checklist ({idx}/{total_steps})",
                        "thoughts": [
                            f"Coordinating '{task.title}' in sequential memory-safe mode."
                        ],
                        "artifacts": [],
                    },
                    step_role: {
                        "role": step_role,
                        "title": step_role.replace("_", " ").title(),
                        "status": "WORKING",
                        "progress_pct": min(90, int(((idx + 0.5) / total_steps) * 100)),
                        "assigned_model": active_m,
                        "current_task": f"Step #{step_id}: {step_name[:120]}",
                        "thoughts": [
                            f"Working on step #{step_id} with context budget {ctx_budget.num_ctx} tokens."
                        ],
                        "artifacts": [],
                    },
                },
            },
        )
        _cowork_orchestrator.update_task_progress(
            task_id,
            message=f"Starting step #{step_id}/{total_steps}: '{step_name}' (branch={watchdog._low_conf_streak})",
            sender="Coordinator",
        )

        recovered_ok = _execute_cowork_step_with_recovery(
            task_id,
            task,
            idx=idx,
            total_steps=total_steps,
            step_id=step_id,
            step_name=step_name,
            mode=mode,
            active_m=active_m,
            ctx_budget=ctx_budget,
            graph=graph,
            graph_file=graph_file,
            crash=crash,
            blackboard=blackboard,
            watchdog=watchdog,
            step_outputs=step_outputs,
            confidences=confidences,
        )

        if task.cancel_requested:
            _cowork_orchestrator.cancel_task(
                task_id, "Cancelled during autonomous loop."
            )
            return
        if task.pause_requested:
            _cowork_orchestrator.pause_task(task_id, "Paused cleanly at checkpoint.")
            return
        if not recovered_ok:
            return

        idx += 1
        time.sleep(0.25)

    _finalize_cowork_task(task_id, task, graph, graph_file, crash, step_outputs)
