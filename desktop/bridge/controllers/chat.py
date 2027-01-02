# ruff: noqa: E402
"""Chat HTTP controllers extracted from PAIBridgeHandler."""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import _chat_job_manager
from ..chat_pipeline import execute_chat_pipeline_sync
from ..chat_pipeline_context import is_ephemeral_request as _is_ephemeral_request
from ..chat_pipeline_post import (
    _FOLLOWUP_DEFAULT_TIMEOUT_SEC,
    _FOLLOWUP_MAX_SUGGESTIONS,
    _extract_compare_telemetry,
    _generate_chat_followups,
    _persist_chat_turn_and_enrich,
    _should_queue_local_compare_models,
)
from ..contracts import validate_sse_event
from ..events import _CHAT_SSE_LOCK, _MAX_CHAT_SSE_CLIENTS, _is_socket_closed
from ..lazy import (
    _DAG_UNSET,
    append_log,
    ephemeral_policy,
    is_cloud_model,
    is_internet_enabled,
)
from ..logging_store import _log
from ..models_service import get_current_model
from ..state import runtime_state
from ..system_service import (
    _TITLE_GENERATION_TIMEOUT_S,
    _generate_chat_title_with_llm,
)

_DEFAULT_EXECUTE_CHAT_PIPELINE_SYNC = execute_chat_pipeline_sync


def _run_chat_pipeline_sync(
    handler: Any, body: dict[str, Any], task_id: str | None = None
) -> dict[str, Any]:
    """Invoke patched chat_controller.execute_chat_pipeline_sync or handler._execute_chat_pipeline_sync."""
    if execute_chat_pipeline_sync is not _DEFAULT_EXECUTE_CHAT_PIPELINE_SYNC:
        if task_id is None:
            return execute_chat_pipeline_sync(body)
        return execute_chat_pipeline_sync(body, task_id=task_id)
    fn = getattr(handler, "_execute_chat_pipeline_sync", None)
    if callable(fn):
        if task_id is None:
            return fn(body)  # type: ignore[no-any-return]
        return fn(body, task_id=task_id)  # type: ignore[no-any-return]
    return execute_chat_pipeline_sync(body, task_id=task_id)


def handle_chat(handler: Any, body: dict[str, Any]) -> None:
    """Execute chat completion synchronously."""
    res = _run_chat_pipeline_sync(handler, body)
    session_id = str(body.get("session_id") or "").strip()
    is_ephemeral = _is_ephemeral_request(body)
    if res.get("success") and session_id and not is_ephemeral:
        prompt = str(body.get("prompt") or "").strip()
        user_rec = {
            "role": "user",
            "text": prompt,
            "timestamp": time.strftime("%I:%M %p"),
        }
        _persist_chat_turn_and_enrich(session_id, body, res, user_rec)
    status = 200 if res.get("success", True) else 400
    handler._send_json(res, status=status)


def handle_chat_stream(handler: Any, task_id: str, offset: int = 0) -> None:
    """Stream chat job events (phase, think, token, done, error, aborted) over SSE."""
    if not task_id:
        handler._send_json({"success": False, "error": "task_id required"}, status=400)
        return
    with _chat_job_manager.lock:
        job_exists = task_id in _chat_job_manager.jobs
    if not job_exists:
        handler._send_json(
            {"success": False, "error": f"Job not found: {task_id}"}, status=404
        )
        return

    with _CHAT_SSE_LOCK:
        at_capacity = runtime_state.active_chat_sse_clients >= _MAX_CHAT_SSE_CLIENTS
        if not at_capacity:
            runtime_state.adjust_chat_sse_clients(1)
    if at_capacity:
        handler._send_json(
            {"success": False, "error": "Too many active chat streams"},
            status=429,
        )
        return

    def _build_terminal_ev(
        job_obj: dict[str, Any], status_val: str | None
    ) -> tuple[str, dict[str, Any]]:
        if status_val == "completed":
            return ("done", {"result": job_obj.get("result") or {}})
        if status_val == "aborted":
            return (
                "aborted",
                {
                    "error": job_obj.get("error") or "Task stopped by user",
                    "partial_text": job_obj.get("partial_text") or "",
                    "partial_thinking": job_obj.get("partial_thinking") or "",
                },
            )
        return ("error", {"error": job_obj.get("error") or "Execution failed"})

    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        cursor = max(0, int(offset))
        while not getattr(handler.server, "_BaseServer__shutdown_request", False):
            if _is_socket_closed(getattr(handler, "connection", None)):
                break
            batch: list[tuple[int, dict[str, Any]]] = []
            terminal = False
            terminal_ev: tuple[str, dict[str, Any]] | None = None
            disconnected = False
            with _chat_job_manager.cond:
                job = _chat_job_manager.jobs.get(task_id)
                if not job:
                    break
                events = job.get("events") or []
                while cursor < len(events):
                    batch.append((cursor, events[cursor]))
                    cursor += 1
                st = job.get("status")
                if not batch and st in ("completed", "error", "aborted"):
                    terminal = True
                    terminal_ev = _build_terminal_ev(job, st)
                elif not batch:
                    deadline = time.monotonic() + 15.0
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        _chat_job_manager.cond.wait(timeout=min(0.25, remaining))
                        job = _chat_job_manager.jobs.get(task_id)
                        if not job:
                            disconnected = True
                            break
                        events = job.get("events") or []
                        while cursor < len(events):
                            batch.append((cursor, events[cursor]))
                            cursor += 1
                        st = job.get("status")
                        if batch or st in ("completed", "error", "aborted"):
                            break
                        if getattr(
                            handler.server, "_BaseServer__shutdown_request", False
                        ) or _is_socket_closed(getattr(handler, "connection", None)):
                            disconnected = True
                            break
                    if (
                        not disconnected
                        and not batch
                        and st in ("completed", "error", "aborted")
                    ):
                        terminal = True
                        terminal_ev = _build_terminal_ev(job, st)

            if disconnected:
                break

            try:
                if not batch and not terminal:
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    continue

                for idx, ev in batch:
                    ev_type = str(ev.get("type") or "message")
                    ev_obj = ev.get("data") or {}
                    validate_sse_event(ev_type, ev_obj, stream="/api/chat/stream")
                    ev_data = json.dumps(ev_obj, ensure_ascii=False)
                    frame = f"id: {idx}\nevent: {ev_type}\ndata: {ev_data}\n\n".encode()
                    handler.wfile.write(frame)
                    handler.wfile.flush()
                    if ev_type in ("done", "error", "aborted"):
                        return

                if terminal and terminal_ev is not None:
                    t_type, t_payload = terminal_ev
                    validate_sse_event(t_type, t_payload, stream="/api/chat/stream")
                    frame = f"id: {cursor}\nevent: {t_type}\ndata: {json.dumps(t_payload, ensure_ascii=False)}\n\n".encode()
                    handler.wfile.write(frame)
                    handler.wfile.flush()
                    return
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                return
            except (TypeError, ValueError, RuntimeError) as exc:
                _log.warning(
                    "[ChatSSE] Failed serializing or framing SSE event for task %s: %s",
                    task_id,
                    exc,
                    exc_info=True,
                )
                return
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return
    finally:
        with _CHAT_SSE_LOCK:
            runtime_state.adjust_chat_sse_clients(-1)


def handle_chat_submit(handler: Any, body: dict[str, Any]) -> None:
    """Submit a background chat job (single model, in-place continue, or 2-4 model compare)."""
    raw_models = body.get("models")
    if raw_models is not None:
        handle_chat_compare_submit(handler, body, raw_models)
        return

    task_id = f"chat_{uuid.uuid4().hex[:10]}"
    session_id = body.get("session_id") or ("session_" + str(int(time.time() * 1000)))
    prompt = str(body.get("prompt") or "").strip()
    model = body.get("model") or get_current_model()
    compare_group_id = str(body.get("compare_group_id") or "").strip()
    is_ephemeral = _is_ephemeral_request(body)
    if is_ephemeral and session_id:
        ephemeral_policy.register_ephemeral_session(session_id)
    continue_turn_id = str(body.get("continue_turn_id") or "").strip()

    existing_turn_text = ""
    continue_parent_user_turn_id: str | None = None
    continue_topic_id = ""
    pipeline_body: dict[str, Any] = dict(body)

    if continue_turn_id:
        if (
            len(continue_turn_id) > 128
            or ".." in continue_turn_id
            or "/" in continue_turn_id
            or "\\" in continue_turn_id
            or "\x00" in continue_turn_id
        ):
            handler._send_json(
                {"success": False, "error": "Invalid continue_turn_id."}, status=400
            )
            return
        if _chat_job_manager.has_active_job_for_session(session_id):
            handler._send_json(
                {
                    "success": False,
                    "error": "A response is already generating for this conversation.",
                },
                status=409,
            )
            return
        try:
            with _chat_job_manager.get_session_lock(session_id):
                dag = _chat_job_manager.load_or_migrate_session_dag(
                    session_id, persist_if_migrated=False
                )
                target_turn = dag.turns.get(continue_turn_id)
        except Exception as exc:
            handler._send_json(
                {"success": False, "error": f"Failed to load session turn: {exc}"},
                status=400,
            )
            return
        if target_turn is None:
            handler._send_json(
                {
                    "success": False,
                    "error": f"Assistant turn not found: {continue_turn_id}",
                },
                status=404,
            )
            return
        if getattr(target_turn, "role", "") != "assistant":
            handler._send_json(
                {
                    "success": False,
                    "error": "continue_turn_id must reference an assistant turn.",
                },
                status=400,
            )
            return
        existing_turn_text = str(getattr(target_turn, "content", "") or "")
        continue_parent_user_turn_id = getattr(target_turn, "parent_turn_id", None)
        continue_topic_id = str(getattr(target_turn, "topic_id", "") or "")
        tail_excerpt = existing_turn_text[-1600:]
        pipeline_body["prompt"] = (
            "Continue your previous assistant response seamlessly from the exact point "
            "where it stopped. Do not repeat any text that was already written, and do "
            "not add any preamble.\n\n"
            f"Existing response ending:\n{tail_excerpt}"
        )
        pipeline_body["parent_turn_id"] = continue_turn_id
        if continue_topic_id:
            pipeline_body["topic_id"] = continue_topic_id
        if not prompt:
            prompt = "Continue"

    user_rec = {
        "role": "user",
        "text": prompt,
        "timestamp": time.strftime("%I:%M %p"),
    }
    _chat_job_manager.register_job(
        task_id,
        session_id,
        prompt,
        model,
        user_rec,
        compare_group_id=compare_group_id,
        ephemeral=is_ephemeral,
        continue_turn_id=continue_turn_id,
        continue_prefix=existing_turn_text,
    )

    def _async_worker() -> None:
        with ephemeral_policy.ephemeral_context(is_ephemeral, session_id):
            _async_worker_body()

    def _async_worker_body() -> None:
        t0 = time.monotonic()
        try:
            cur_job = _chat_job_manager.get_job(task_id)
            if cur_job and cur_job.get("status") == "aborted":
                return
            _chat_job_manager.update_job(
                task_id,
                phase=(
                    "Continuing response in place..."
                    if continue_turn_id
                    else "Gathering sources & reasoning in background..."
                ),
            )
            res = _run_chat_pipeline_sync(handler, pipeline_body, task_id=task_id)
            cur_job = _chat_job_manager.get_job(task_id)
            if cur_job and cur_job.get("status") == "aborted":
                return
            if res.get("success"):
                if not _chat_job_manager.claim_turn_persistence(task_id):
                    return
                elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                if compare_group_id:
                    res["compare_group_id"] = compare_group_id
                    res["compare_telemetry"] = _extract_compare_telemetry(
                        res, elapsed_ms
                    )
                if not res.get("finish_reason"):
                    inf_tel = res.get("inference_telemetry")
                    tel_reason = (
                        str(inf_tel.get("finish_reason") or "").strip().lower()
                        if isinstance(inf_tel, dict)
                        else ""
                    )
                    res["finish_reason"] = (
                        tel_reason
                        if tel_reason
                        in ("stop", "length", "tool_calls", "context_length_reached")
                        else "stop"
                    )
                if continue_turn_id:
                    appended_text = str(res.get("response") or "")
                    combined_text = existing_turn_text + appended_text
                    res["response"] = combined_text
                    res["continuation_delta"] = appended_text
                    res["continued_turn_id"] = continue_turn_id
                    res["assistant_turn_id"] = continue_turn_id
                    if continue_parent_user_turn_id:
                        res["user_turn_id"] = continue_parent_user_turn_id
                    if not is_ephemeral:
                        with _chat_job_manager.get_session_lock(session_id):
                            dag = _chat_job_manager.load_or_migrate_session_dag(
                                session_id, persist_if_migrated=False
                            )
                            dag.edit_turn_in_place(continue_turn_id, combined_text)
                            _chat_job_manager.persist_session_mutation(session_id, dag)
                            tree_snap = dag.serialize_tree_response(include_turns=False)
                            res["dag_active_path"] = tree_snap.get("active_path", [])
                            res["topic_routing"] = {
                                "decision": "same_topic",
                                "topic_id": continue_topic_id
                                or dag.active_topic_id
                                or "",
                                "branches": tree_snap.get("branches", []),
                            }
                elif not is_ephemeral:
                    _persist_chat_turn_and_enrich(
                        session_id, body, res, user_rec, fallback_model=model
                    )
                _chat_job_manager.update_job(
                    task_id, status="completed", phase="Done", result=res
                )
                _chat_job_manager.emit_event(task_id, "done", {"result": res})
            else:
                err_txt = res.get("error", "Execution failed")
                _chat_job_manager.update_job(
                    task_id, status="error", phase="Failed", error=err_txt
                )
                _chat_job_manager.emit_event(task_id, "error", {"error": err_txt})
        except Exception as exc:
            append_log(f"[AsyncChatWorker] Job {task_id} failed: {exc}")
            _chat_job_manager.update_job(
                task_id, status="error", phase="Failed", error=str(exc)
            )
            _chat_job_manager.emit_event(task_id, "error", {"error": str(exc)})

    _chat_job_manager.executor.submit(_async_worker)
    handler._send_json(
        {
            "success": True,
            "task_id": task_id,
            "session_id": session_id,
            "ephemeral": is_ephemeral,
            "status": "running",
        }
    )


def _run_compare_model_worker(
    *,
    handler: Any,
    tid_w: str,
    model_w: str,
    body_w: dict[str, Any],
    needs_lock: bool,
    local_vram_lock: threading.Lock | None,
    is_ephemeral: bool,
    session_id: str,
    compare_group_id: str,
    shared_user_turn_id: str,
    resolved_topic_id: str,
) -> None:
    t0 = time.monotonic()
    try:
        if _chat_job_manager.is_job_aborted(tid_w):
            return
        if needs_lock and local_vram_lock is not None:
            _chat_job_manager.update_job(
                tid_w,
                phase="Queued (VRAM safety) — waiting for local GPU headroom...",
            )
            _chat_job_manager.emit_event(
                tid_w,
                "phase",
                {"phase": "Queued (VRAM safety) — waiting for local GPU headroom..."},
            )
            with local_vram_lock:
                if _chat_job_manager.is_job_aborted(tid_w):
                    return
                t0 = time.monotonic()
                _chat_job_manager.update_job(
                    tid_w, phase=f"Generating with {model_w}..."
                )
                _chat_job_manager.emit_event(
                    tid_w, "phase", {"phase": f"Generating with {model_w}..."}
                )
                res = _run_chat_pipeline_sync(handler, body_w, task_id=tid_w)
        else:
            _chat_job_manager.update_job(tid_w, phase=f"Generating with {model_w}...")
            res = _run_chat_pipeline_sync(handler, body_w, task_id=tid_w)

        if _chat_job_manager.is_job_aborted(tid_w):
            return
        if res.get("success"):
            if not _chat_job_manager.claim_turn_persistence(tid_w):
                return
            elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
            tel = _extract_compare_telemetry(res, elapsed_ms)
            res["model"] = res.get("model") or model_w
            res["compare_group_id"] = compare_group_id
            res["compare_telemetry"] = tel
            res["latency_ms"] = tel["latency_ms"]
            res["tokens_per_sec"] = tel["tokens_per_sec"]
            if is_ephemeral:
                res["user_turn_id"] = shared_user_turn_id
                res["assistant_turn_id"] = f"tmp_asst_{uuid.uuid4().hex[:10]}"
            else:
                assistant_rec = {
                    "role": "assistant",
                    "text": res.get("response", ""),
                    "thinking": res.get("thinking", ""),
                    "grounding": res.get("grounding", []),
                    "factcheck": res.get("factcheck"),
                    "topic_id": resolved_topic_id,
                    "model": res["model"],
                    "compare_group_id": compare_group_id,
                    "compare_telemetry": tel,
                    "inference_telemetry": res.get("inference_telemetry"),
                    "context_telemetry": res.get("context_telemetry"),
                    "timestamp": time.strftime("%I:%M %p"),
                }
                sib_meta = _chat_job_manager.save_compare_sibling_turn(
                    session_id,
                    shared_user_turn_id,
                    assistant_rec,
                    topic_id=resolved_topic_id,
                    compare_group_id=compare_group_id,
                    compare_telemetry=tel,
                    select_if_first=True,
                )
                if sib_meta:
                    res["user_turn_id"] = sib_meta.get(
                        "user_turn_id", shared_user_turn_id
                    )
                    res["assistant_turn_id"] = sib_meta.get("assistant_turn_id")
                    res["assistant_sibling_count"] = sib_meta.get(
                        "assistant_sibling_count", 1
                    )
                    res["dag_active_path"] = sib_meta.get("active_path", [])
                    res["topic_routing"] = {
                        "decision": "same_topic",
                        "topic_id": sib_meta.get("topic_id", resolved_topic_id),
                        "branches": sib_meta.get("branches", []),
                    }
            _chat_job_manager.update_job(
                tid_w, status="completed", phase="Done", result=res
            )
            _chat_job_manager.emit_event(tid_w, "done", {"result": res})
        else:
            err_txt = res.get("error", "Execution failed")
            _chat_job_manager.update_job(
                tid_w, status="error", phase="Failed", error=err_txt
            )
            _chat_job_manager.emit_event(tid_w, "error", {"error": err_txt})
    except Exception as exc:
        append_log(f"[CompareChatWorker] Job {tid_w} failed: {exc}")
        _chat_job_manager.update_job(
            tid_w, status="error", phase="Failed", error=str(exc)
        )
        _chat_job_manager.emit_event(tid_w, "error", {"error": str(exc)})


def handle_chat_compare_submit(
    handler: Any, body: dict[str, Any], raw_models: Any
) -> None:
    """Submit a 2-4 model inline compare turn backed by ConversationDAG sibling turns."""
    if not isinstance(raw_models, list):
        handler._send_json(
            {
                "success": False,
                "error": "Field 'models' must be a list of 2 to 4 model identifiers.",
            },
            status=400,
        )
        return

    cleaned_models: list[str] = []
    seen_models: set[str] = set()
    for item in raw_models:
        m_str = str(item or "").strip()
        if not m_str:
            continue
        key = m_str.lower()
        if key not in seen_models:
            seen_models.add(key)
            cleaned_models.append(m_str)

    if len(cleaned_models) < 2 or len(cleaned_models) > 4:
        handler._send_json(
            {
                "success": False,
                "error": "Compare mode requires between 2 and 4 unique models.",
            },
            status=400,
        )
        return

    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        handler._send_json(
            {"success": False, "error": "Prompt is required for compare mode."},
            status=400,
        )
        return

    if not is_internet_enabled():
        cloud_requested = [m for m in cleaned_models if is_cloud_model(m)]
        if cloud_requested:
            handler._send_json(
                {
                    "success": False,
                    "error": f"Cloud model(s) disabled in Offline Air-Gap mode: {', '.join(cloud_requested)}",
                },
                status=403,
            )
            return

    session_id = body.get("session_id") or ("session_" + str(int(time.time() * 1000)))
    is_ephemeral = _is_ephemeral_request(body)
    if is_ephemeral and session_id:
        ephemeral_policy.register_ephemeral_session(session_id)
    compare_group_id = f"cmp_{uuid.uuid4().hex[:10]}"
    user_rec = {
        "role": "user",
        "text": prompt,
        "timestamp": time.strftime("%I:%M %p"),
        "compare_group_id": compare_group_id,
    }

    dag_parent = body.get("parent_turn_id") if "parent_turn_id" in body else _DAG_UNSET
    req_topic_id = str(body.get("topic_id") or "").strip()
    if is_ephemeral:
        shared_user_turn_id = f"tmp_turn_{uuid.uuid4().hex[:10]}"
        resolved_topic_id = req_topic_id or "topic_ephemeral"
    else:
        try:
            user_dag_meta = _chat_job_manager.save_compare_user_turn(
                session_id,
                user_rec,
                parent_turn_id=dag_parent,
                topic_id=req_topic_id,
                compare_group_id=compare_group_id,
                workspace_attached=bool(body.get("project_path")),
            )
        except ValueError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=400)
            return
        shared_user_turn_id = str(user_dag_meta.get("user_turn_id") or "")
        resolved_topic_id = str(user_dag_meta.get("topic_id") or req_topic_id)

    queue_local_seq = _should_queue_local_compare_models(cleaned_models)
    local_vram_lock = threading.Lock() if queue_local_seq else None
    tasks_out: list[dict[str, Any]] = []
    local_seen = 0

    for m_name in cleaned_models:
        task_id = f"chat_{uuid.uuid4().hex[:10]}"
        is_local = not bool(is_cloud_model(m_name))
        is_queued = bool(queue_local_seq and is_local and local_seen > 0)
        if is_local:
            local_seen += 1

        _chat_job_manager.register_job(
            task_id,
            session_id,
            prompt,
            m_name,
            user_rec,
            compare_group_id=compare_group_id,
            shared_user_turn_id=shared_user_turn_id,
            ephemeral=is_ephemeral,
        )
        tasks_out.append(
            {
                "task_id": task_id,
                "model": m_name,
                "queued": is_queued,
                "is_cloud": not is_local,
            }
        )

        model_body = dict(body)
        model_body.pop("models", None)
        model_body["model"] = m_name
        model_body["session_id"] = session_id
        model_body["parent_turn_id"] = shared_user_turn_id
        model_body["topic_id"] = resolved_topic_id
        model_body["compare_group_id"] = compare_group_id
        model_body["is_council_mode"] = False
        model_body["pc_control_mode"] = False
        if is_ephemeral:
            model_body["ephemeral"] = True

        needs_lock = bool(queue_local_seq and is_local)

        def _submit_fn(
            tid_w: str = task_id,
            model_w: str = m_name,
            body_w: dict[str, Any] = model_body,
            nl: bool = needs_lock,
        ) -> None:
            with ephemeral_policy.ephemeral_context(is_ephemeral, session_id):
                _run_compare_model_worker(
                    handler=handler,
                    tid_w=tid_w,
                    model_w=model_w,
                    body_w=body_w,
                    needs_lock=nl,
                    local_vram_lock=local_vram_lock,
                    is_ephemeral=is_ephemeral,
                    session_id=session_id,
                    compare_group_id=compare_group_id,
                    shared_user_turn_id=shared_user_turn_id,
                    resolved_topic_id=resolved_topic_id,
                )

        _chat_job_manager.executor.submit(_submit_fn)

    handler._send_json(
        {
            "success": True,
            "compare_group_id": compare_group_id,
            "user_turn_id": shared_user_turn_id,
            "topic_id": resolved_topic_id,
            "session_id": session_id,
            "ephemeral": is_ephemeral,
            "queued_local_sequential": queue_local_seq,
            "tasks": tasks_out,
            "status": "running",
        }
    )


def handle_chat_compare_merge(handler: Any, body: dict[str, Any]) -> None:
    """Synthesize existing compare column outputs using ModelCouncilRunner."""
    session_id = str(body.get("session_id") or "").strip()
    compare_group_id = str(body.get("compare_group_id") or "").strip()
    user_turn_id = str(body.get("user_turn_id") or "").strip()
    prompt = str(body.get("prompt") or "").strip()
    raw_responses = body.get("responses")
    is_ephemeral = _is_ephemeral_request(body)

    collected: dict[str, str] = {}
    resolved_topic_id = ""
    resolved_user_turn_id = user_turn_id

    if not is_ephemeral and session_id and (compare_group_id or user_turn_id):
        try:
            dag = _chat_job_manager.load_or_migrate_session_dag(session_id)
            if resolved_user_turn_id and resolved_user_turn_id in dag.turns:
                u_node = dag.turns[resolved_user_turn_id]
                if not prompt:
                    prompt = u_node.content
                resolved_topic_id = u_node.topic_id
            for node in sorted(dag.turns.values(), key=lambda t: t.created_at):
                if node.role != "assistant" or node.model == "Model Council (Merged)":
                    continue
                matches_group = bool(
                    compare_group_id and node.compare_group_id == compare_group_id
                )
                matches_parent = bool(
                    resolved_user_turn_id
                    and node.parent_turn_id == resolved_user_turn_id
                )
                if matches_group or matches_parent:
                    label = node.model or node.turn_id
                    if node.content.strip():
                        collected[label] = node.content.strip()
                    if not resolved_user_turn_id and node.parent_turn_id:
                        resolved_user_turn_id = node.parent_turn_id
                    if not resolved_topic_id and node.topic_id:
                        resolved_topic_id = node.topic_id
            if (
                not prompt
                and resolved_user_turn_id
                and resolved_user_turn_id in dag.turns
            ):
                prompt = dag.turns[resolved_user_turn_id].content
        except Exception as exc:
            _log.debug(
                "handle_chat_compare_merge DAG lookup failed: %s", exc, exc_info=True
            )

    if len(collected) < 2 and isinstance(raw_responses, dict):
        for k, v in raw_responses.items():
            mk = str(k or "").strip()
            mv = str(v or "").strip()
            if mk and mv:
                collected[mk] = mv

    if len(collected) < 2:
        handler._send_json(
            {
                "success": False,
                "error": "At least 2 completed model responses are required to merge with Council.",
            },
            status=400,
        )
        return

    try:
        try:
            from research.council import ModelCouncilRunner
        except ImportError:
            from council import ModelCouncilRunner  # type: ignore[import-not-found,no-redef]
        runner = ModelCouncilRunner()
        c_res = runner.synthesize_existing(
            prompt=prompt or "Compare model responses", responses=collected
        )
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    except Exception as exc:
        append_log(f"[CompareMerge] Council synthesis failed: {exc}")
        handler._send_json(
            {"success": False, "error": f"Council synthesis failed: {exc}"}, status=500
        )
        return

    council_payload = {
        "models": c_res.models,
        "synthesis": c_res.synthesis,
        "formatted_markdown": c_res.formatted_markdown,
        "agreements": c_res.agreements,
        "disagreements": c_res.disagreements,
        "unique_discoveries": c_res.unique_discoveries,
        "confidence": c_res.confidence,
    }

    merged_turn_id = ""
    if not is_ephemeral and session_id and resolved_user_turn_id:
        try:
            sib_meta = _chat_job_manager.save_compare_sibling_turn(
                session_id,
                resolved_user_turn_id,
                {
                    "role": "assistant",
                    "text": c_res.synthesis,
                    "model": "Model Council (Merged)",
                    "compare_group_id": compare_group_id,
                    "council_result": council_payload,
                    "timestamp": time.strftime("%I:%M %p"),
                },
                topic_id=resolved_topic_id,
                compare_group_id=compare_group_id,
                compare_telemetry={"merged_council": True, "models": c_res.models},
                select_if_first=False,
            )
            merged_turn_id = str(sib_meta.get("assistant_turn_id") or "")
        except Exception as exc:
            _log.debug(
                "handle_chat_compare_merge DAG persist skipped: %s", exc, exc_info=True
            )

    handler._send_json(
        {
            "success": True,
            "compare_group_id": compare_group_id,
            "user_turn_id": resolved_user_turn_id,
            "merged_turn_id": merged_turn_id,
            "council_result": council_payload,
        }
    )


def handle_chat_followups(handler: Any, body: dict[str, Any]) -> None:
    """Generate 3-4 concise follow-up suggestions for a completed chat turn."""
    if not isinstance(body, dict):
        handler._send_json({"success": False, "error": "Invalid JSON body"}, status=400)
        return
    user_prompt = str(body.get("user_prompt") or "").strip()
    assistant_response = str(body.get("assistant_response") or "").strip()
    if not user_prompt or not assistant_response:
        handler._send_json(
            {
                "success": False,
                "error": "user_prompt and assistant_response are required",
            },
            status=400,
        )
        return
    result = _generate_chat_followups(
        user_prompt=user_prompt,
        assistant_response=assistant_response,
        model=str(body.get("model") or "").strip(),
        max_suggestions=body.get("max_suggestions", _FOLLOWUP_MAX_SUGGESTIONS),
        timeout=body.get("timeout", _FOLLOWUP_DEFAULT_TIMEOUT_SEC),
    )
    handler._send_json(result)


def handle_promote_chat_session(handler: Any, body: dict[str, Any]) -> None:
    """Promote an in-memory temporary chat session to persistent disk storage."""
    if not isinstance(body, dict):
        handler._send_json({"success": False, "error": "Invalid JSON body"}, status=400)
        return
    session_id = str(body.get("session_id") or "").strip()
    if not session_id:
        handler._send_json(
            {"success": False, "error": "session_id is required"}, status=400
        )
        return
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        handler._send_json(
            {"success": False, "error": "messages must be a list"}, status=400
        )
        return
    try:
        result = _chat_job_manager.promote_ephemeral_session(
            session_id,
            messages,
            title=str(body.get("title") or "").strip(),
            created_at=str(
                body.get("created_at") or body.get("createdAt") or ""
            ).strip(),
            updated_at=str(
                body.get("updated_at") or body.get("updatedAt") or ""
            ).strip(),
        )
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    except Exception as exc:
        append_log(f"[SessionPromote] Failed to promote session {session_id}: {exc}")
        handler._send_json(
            {"success": False, "error": "Failed to promote temporary chat session"},
            status=500,
        )
        return
    handler._send_json(result, status=200)


def handle_close_ephemeral_session(handler: Any, body: dict[str, Any]) -> None:
    """Clear memory-only attachments and unregister a discarded ephemeral chat session."""
    if not isinstance(body, dict):
        handler._send_json({"success": False, "error": "Invalid JSON body"}, status=400)
        return
    session_id = str(body.get("session_id") or "").strip()
    if not session_id:
        handler._send_json(
            {"success": False, "error": "session_id is required"}, status=400
        )
        return
    try:
        result = _chat_job_manager.close_ephemeral_session(session_id)
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    handler._send_json(result, status=200)


def handle_chat_title(handler: Any, body: dict[str, Any]) -> None:
    """Generate and optionally persist a concise AI title for a chat session."""
    if not isinstance(body, dict):
        handler._send_json({"success": False, "error": "Invalid JSON body"}, status=400)
        return

    session_id = str(body.get("session_id") or "").strip()
    raw_messages = body.get("messages")
    requested_model = str(body.get("model") or "").strip()
    active_model = str(body.get("active_model") or "").strip()
    force = bool(body.get("force", False))
    ephemeral = bool(body.get("ephemeral", False))

    if raw_messages is not None and not isinstance(raw_messages, list):
        handler._send_json(
            {"success": False, "error": "messages must be a list"}, status=400
        )
        return

    messages: list[dict[str, Any]] = (
        list(raw_messages[:20]) if isinstance(raw_messages, list) else []
    )
    session_doc: dict[str, Any] | None = None
    if session_id:
        try:
            _chat_job_manager._validate_session_id(session_id)
        except ValueError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=400)
            return
        if not ephemeral:
            try:
                loaded = _chat_job_manager.load_flat_session(session_id)
                if isinstance(loaded, dict):
                    session_doc = loaded
            except Exception:
                _log.debug("handle_chat_title load_flat_session failed", exc_info=True)
        if session_doc and bool(session_doc.get("titleEdited")) and not force:
            handler._send_json(
                {
                    "success": True,
                    "session_id": session_id,
                    "title": str(session_doc.get("title") or "Conversation"),
                    "skipped_edited": True,
                    "persisted": False,
                    "fallback": False,
                    "source": "existing",
                },
                status=200,
            )
            return
        if (
            not messages
            and session_doc
            and isinstance(session_doc.get("messages"), list)
        ):
            messages = list(session_doc["messages"][:20])

    if not messages:
        handler._send_json(
            {"success": False, "error": "Conversation messages are required"},
            status=400,
        )
        return

    gen = _generate_chat_title_with_llm(
        messages,
        requested_model=requested_model,
        active_model=active_model,
        timeout=_TITLE_GENERATION_TIMEOUT_S,
    )
    final_title = str(gen.get("title") or "New Conversation")
    persisted = False
    skipped_edited = False

    if session_id and not ephemeral:
        try:
            upd = _chat_job_manager.update_session_title(
                session_id,
                final_title,
                force=force,
                title_edited=False if force else None,
            )
            persisted = bool(upd.get("updated"))
            skipped_edited = bool(upd.get("skipped_edited"))
            if skipped_edited and upd.get("title"):
                final_title = str(upd["title"])
        except Exception:
            _log.debug("handle_chat_title update_session_title failed", exc_info=True)

    handler._send_json(
        {
            "success": True,
            "session_id": session_id,
            "title": final_title,
            "model": str(gen.get("model") or ""),
            "source": str(gen.get("source") or "heuristic"),
            "fallback": bool(gen.get("fallback", False)),
            "persisted": persisted,
            "skipped_edited": skipped_edited,
        },
        status=200,
    )
