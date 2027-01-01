# ruff: noqa: E402
"""Session archive, import, clone, and DAG branch/turn HTTP controllers."""

from __future__ import annotations

import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import _chat_job_manager
from ..logging_store import (
    _log,
)


def parse_session_dag_path(
    path: str,
) -> tuple[str | None, str | None, str | None]:
    """Parses `/api/sessions/<id>/<action>[/<turn_id>]` safely with path-traversal rejection."""
    raw_parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    if len(raw_parts) < 4 or raw_parts[0] != "api" or raw_parts[1] != "sessions":
        return None, None, None
    session_id = raw_parts[2]
    if (
        not session_id
        or ".." in session_id
        or "/" in session_id
        or "\\" in session_id
        or "\x00" in session_id
    ):
        return None, None, None
    if len(raw_parts) == 4 and raw_parts[3] == "dag":
        return session_id, "dag", None
    if len(raw_parts) == 4 and raw_parts[3] == "archive":
        return session_id, "archive", None
    if len(raw_parts) == 4 and raw_parts[3] == "clone":
        return session_id, "clone", None
    if len(raw_parts) == 5 and raw_parts[3] == "branches":
        segment = raw_parts[4]
        if segment in ("switch", "fork"):
            return session_id, f"branches/{segment}", None
        if (
            not segment
            or ".." in segment
            or "/" in segment
            or "\\" in segment
            or "\x00" in segment
        ):
            return None, None, None
        return session_id, "branches", segment
    if len(raw_parts) == 5 and raw_parts[3] == "turns":
        turn_id = raw_parts[4]
        if (
            not turn_id
            or ".." in turn_id
            or "/" in turn_id
            or "\\" in turn_id
            or "\x00" in turn_id
        ):
            return None, None, None
        return session_id, "turns", turn_id
    return None, None, None


def handle_session_import(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "Import payload must be a JSON object."},
            status=400,
        )
        return
    sessions = body.get("sessions")
    if not isinstance(sessions, list) or len(sessions) == 0:
        handler._send_json(
            {
                "success": False,
                "error": "Field 'sessions' must be a non-empty array.",
            },
            status=400,
        )
        return
    conflict_mode = str(body.get("conflict_mode") or "skip").strip().lower()
    try:
        result = _chat_job_manager.import_sessions_batch(
            sessions, conflict_mode=conflict_mode
        )
        status_code = (
            400
            if result.get("error_count", 0) > 0 and result.get("imported_count", 0) == 0
            else 200
        )
        handler._send_json(result, status=status_code)
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        _log.exception("Failed to import chat sessions")
        handler._send_json(
            {"success": False, "error": f"Failed to import sessions: {exc}"},
            status=500,
        )


def handle_session_archive(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, _ = parse_session_dag_path(path)
    if not session_id or action != "archive":
        handler._send_json(
            {"success": False, "error": "Invalid session archive route or ID."},
            status=400,
        )
        return
    if body is not None and not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "Request body must be a JSON object."},
            status=400,
        )
        return
    target_archived: bool | None = None
    if isinstance(body, dict) and "archived" in body:
        if not isinstance(body["archived"], bool):
            handler._send_json(
                {"success": False, "error": "Field 'archived' must be a boolean."},
                status=400,
            )
            return
        target_archived = body["archived"]
    try:
        res = _chat_job_manager.set_session_archived(
            session_id, archived=target_archived
        )
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    except Exception as exc:
        _log.exception("Failed to update session archive state")
        handler._send_json(
            {
                "success": False,
                "error": f"Failed to update session archive state: {exc}",
            },
            status=500,
        )
        return
    if res is None:
        handler._send_json(
            {"success": False, "error": "Session not found."}, status=404
        )
        return
    updated, cancelled_jobs = res
    handler._send_json(
        {
            "success": True,
            "session": updated,
            "archived": bool(updated.get("archived", False)),
            "archivedAt": updated.get("archivedAt"),
            "cancelled_jobs": cancelled_jobs,
        }
    )


def handle_sessions_archive_all(handler: Any) -> None:
    try:
        archived_count, cancelled_jobs = _chat_job_manager.archive_all_sessions()
        handler._send_json(
            {
                "success": True,
                "archived_count": archived_count,
                "cancelled_jobs": cancelled_jobs,
            }
        )
    except Exception as exc:
        _log.exception("Failed to archive all sessions")
        handler._send_json(
            {"success": False, "error": f"Failed to archive all sessions: {exc}"},
            status=500,
        )


def handle_sessions_unarchive_all(handler: Any) -> None:
    try:
        unarchived_count = _chat_job_manager.unarchive_all_sessions()
        handler._send_json(
            {
                "success": True,
                "unarchived_count": unarchived_count,
            }
        )
    except Exception as exc:
        _log.exception("Failed to unarchive all sessions")
        handler._send_json(
            {"success": False, "error": f"Failed to unarchive all sessions: {exc}"},
            status=500,
        )


def handle_session_dag_get(
    handler, path: str, query_params: dict[str, list[str]] | None = None
) -> None:
    session_id, action, _ = parse_session_dag_path(path)
    if not session_id or action != "dag":
        handler._send_json(
            {"success": False, "error": "Invalid session DAG path."}, status=400
        )
        return
    if query_params is None:
        query_params = urllib.parse.parse_qs(
            urllib.parse.urlparse(getattr(handler, "path", "") or "").query
        )
    include_turns_raw = (
        (query_params.get("include_turns", [""])[0] or "").strip().lower()
    )
    include_turns = include_turns_raw in ("1", "true", "yes")
    try:
        with _chat_job_manager.get_session_lock(session_id):
            dag = _chat_job_manager.load_or_migrate_session_dag(
                session_id, persist_if_migrated=False
            )
            resp = dag.serialize_tree_response(include_turns=include_turns)
        handler._send_json(resp)
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        handler._send_json(
            {"success": False, "error": f"Failed to load session DAG: {exc}"},
            status=500,
        )


def execute_session_dag_mutation(
    handler,
    session_id: str,
    mutate_fn: Callable[[Any], dict[str, Any] | None],
    error_prefix: str,
) -> None:
    try:
        with _chat_job_manager.get_session_lock(session_id):
            dag = _chat_job_manager.load_or_migrate_session_dag(
                session_id, persist_if_migrated=False
            )
            extra = mutate_fn(dag)
            if extra is None:
                return
            _chat_job_manager.persist_session_mutation(session_id, dag)
            resp = dag.serialize_tree_response()
            if extra:
                resp.update(extra)
        handler._send_json(resp)
    except KeyError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=404)
    except ValueError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json(
            {"success": False, "error": f"{error_prefix}: {exc}"},
            status=500,
        )


def handle_session_branch_switch(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, _ = parse_session_dag_path(path)
    if not session_id or action != "branches/switch":
        handler._send_json(
            {"success": False, "error": "Invalid branch switch path."}, status=400
        )
        return
    topic_id = str(body.get("topic_id") or "").strip()
    turn_id = str(body.get("turn_id") or "").strip()
    if not topic_id and not turn_id:
        handler._send_json(
            {"success": False, "error": "Either topic_id or turn_id is required."},
            status=400,
        )
        return
    not_found = False

    def _mutate(dag: Any) -> dict[str, Any] | None:
        nonlocal not_found
        if turn_id:
            dag.switch_to_turn(turn_id, topic_id=topic_id or None)
            return {}
        target = dag.switch_active_branch(topic_id)
        if target is None:
            not_found = True
            return None
        return {}

    execute_session_dag_mutation(
        handler, session_id, _mutate, error_prefix="Failed to switch branch"
    )
    if not_found:
        handler._send_json(
            {"success": False, "error": f"Branch not found: {topic_id}"},
            status=404,
        )


def handle_session_branch_fork(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, _ = parse_session_dag_path(path)
    if not session_id or action != "branches/fork":
        handler._send_json(
            {"success": False, "error": "Invalid branch fork path."}, status=400
        )
        return
    turn_id = str(body.get("turn_id") or "").strip()
    label = str(body.get("label") or "").strip()
    if not turn_id:
        handler._send_json(
            {"success": False, "error": "turn_id is required to fork a branch."},
            status=400,
        )
        return

    def _mutate(dag: Any) -> dict[str, Any]:
        new_branch = dag.fork_from_turn(turn_id, label=label or None, activate=True)
        return {"branch": new_branch.to_dict()}

    execute_session_dag_mutation(
        handler, session_id, _mutate, error_prefix="Failed to fork branch"
    )


def handle_session_clone(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, _ = parse_session_dag_path(path)
    if not session_id or action != "clone":
        handler._send_json(
            {"success": False, "error": "Invalid session clone route or ID."},
            status=400,
        )
        return
    if body is not None and not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "Request body must be a JSON object."},
            status=400,
        )
        return
    payload = body if isinstance(body, dict) else {}
    raw_mode = payload.get("mode")
    mode = "clone"
    if raw_mode is not None:
        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in {
            "split",
            "clone",
        }:
            handler._send_json(
                {
                    "success": False,
                    "error": "Field 'mode' must be 'split' or 'clone'.",
                },
                status=400,
            )
            return
        mode = raw_mode.strip().lower()
    raw_turn_id = payload.get("up_to_turn_id")
    if raw_turn_id is not None and not isinstance(raw_turn_id, str):
        handler._send_json(
            {"success": False, "error": "Field 'up_to_turn_id' must be a string."},
            status=400,
        )
        return
    clean_turn_id = raw_turn_id.strip() if isinstance(raw_turn_id, str) else ""
    if mode == "split" and not clean_turn_id:
        handler._send_json(
            {
                "success": False,
                "error": "Field 'up_to_turn_id' is required when mode is 'split'.",
            },
            status=400,
        )
        return
    raw_title = payload.get("title")
    if raw_title is not None and not isinstance(raw_title, str):
        handler._send_json(
            {"success": False, "error": "Field 'title' must be a string."},
            status=400,
        )
        return
    try:
        res = _chat_job_manager.clone_session(
            session_id,
            up_to_turn_id=clean_turn_id or None,
            title=raw_title,
        )
    except KeyError as exc:
        handler._send_json(
            {
                "success": False,
                "error": str(exc).strip("'\""),
                "error_code": "turn_not_found",
            },
            status=404,
        )
        return
    except ValueError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    except Exception as exc:
        _log.exception("Failed to clone chat session")
        handler._send_json(
            {"success": False, "error": f"Failed to clone session: {exc}"},
            status=500,
        )
        return
    if res is None:
        handler._send_json(
            {
                "success": False,
                "error": "Session not found.",
                "error_code": "session_not_found",
            },
            status=404,
        )
        return
    handler._send_json(res, status=200)


def handle_session_branch_patch(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, topic_id = parse_session_dag_path(path)
    if not session_id or action != "branches" or not topic_id:
        handler._send_json(
            {"success": False, "error": "Invalid branch rename path."}, status=400
        )
        return
    raw_label = body.get("label")
    label = str(raw_label) if raw_label is not None else ""
    if not label.strip():
        handler._send_json(
            {"success": False, "error": "Branch label is required."}, status=400
        )
        return
    try:
        with _chat_job_manager.get_session_lock(session_id):
            dag = _chat_job_manager.load_or_migrate_session_dag(
                session_id, persist_if_migrated=False
            )
            updated_branch = dag.rename_branch(topic_id, label)
            _chat_job_manager.persist_session_mutation(session_id, dag)
            resp = dag.serialize_tree_response()
            resp["branch"] = updated_branch.to_dict()
        handler._send_json(resp)
    except KeyError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=404)
    except ValueError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json(
            {"success": False, "error": f"Failed to rename branch: {exc}"},
            status=500,
        )


def handle_session_branch_delete(handler: Any, path: str) -> None:
    session_id, action, topic_id = parse_session_dag_path(path)
    if not session_id or action != "branches" or not topic_id:
        handler._send_json(
            {"success": False, "error": "Invalid branch delete path."}, status=400
        )
        return
    try:
        with _chat_job_manager.get_session_lock(session_id):
            dag = _chat_job_manager.load_or_migrate_session_dag(
                session_id, persist_if_migrated=False
            )
            active_after = dag.delete_branch(topic_id)
            _chat_job_manager.persist_session_mutation(session_id, dag)
            resp = dag.serialize_tree_response()
            resp["deleted_topic_id"] = topic_id
            resp["active_topic_id"] = active_after
        handler._send_json(resp)
    except KeyError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=404)
    except ValueError as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        _chat_job_manager.invalidate_session_cache(session_id)
        handler._send_json(
            {"success": False, "error": f"Failed to delete branch: {exc}"},
            status=500,
        )


def handle_session_turn_patch(handler: Any, path: str, body: dict[str, Any]) -> None:
    session_id, action, turn_id = parse_session_dag_path(path)
    if not session_id or action != "turns" or not turn_id:
        handler._send_json(
            {"success": False, "error": "Invalid turn edit path."}, status=400
        )
        return
    new_content = str(
        body.get("content")
        if body.get("content") is not None
        else body.get("text") or ""
    )
    if not new_content.strip():
        handler._send_json(
            {"success": False, "error": "Updated turn content is required."},
            status=400,
        )
        return

    def _mutate(dag: Any) -> dict[str, Any]:
        updated_turn = dag.edit_turn_in_place(turn_id, new_content)
        return {"turn": updated_turn.to_dict()}

    execute_session_dag_mutation(
        handler, session_id, _mutate, error_prefix="Failed to edit turn"
    )


def handle_session_turn_delete(handler: Any, path: str) -> None:
    session_id, action, turn_id = parse_session_dag_path(path)
    if not session_id or action != "turns" or not turn_id:
        handler._send_json(
            {"success": False, "error": "Invalid turn delete path."}, status=400
        )
        return

    def _mutate(dag: Any) -> dict[str, Any]:
        reparented_to = dag.delete_turn(turn_id)
        return {"deleted_turn_id": turn_id, "reparented_to": reparented_to}

    execute_session_dag_mutation(
        handler, session_id, _mutate, error_prefix="Failed to delete turn"
    )
