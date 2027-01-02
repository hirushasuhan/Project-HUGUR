# ruff: noqa: E402
"""Session import, cloning, persistence, and title management mixin for ChatJobManager."""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _trace_collector
from .lazy import (
    _DAG_UNSET,
    ConversationDAG,
    SemanticTopicRouter,
    _conversation_dag_mod,
    agent_trace_otel,
    append_log,
    ephemeral_policy,
    extract_distilled_conclusion,
    get_attachment_vault,
)
from .logging_store import _log
from .title_utils import (
    _TITLE_MAX_LEN,
    _build_heuristic_chat_title,
    _sanitize_generated_title,
)


class _CachedSessionEntry:
    """Stat-validated in-memory cache entry for an active ConversationDAG session."""

    __slots__ = (
        "dag",
        "dag_stat",
        "wal_stat",
        "flat_stat",
        "flat_meta",
        "flat_records",
        "wal_entry_count",
        "wal_byte_size",
    )

    def __init__(
        self,
        dag: ConversationDAG,
        *,
        dag_stat: tuple[int, int, int] | None = None,
        wal_stat: tuple[int, int, int] | None = None,
        flat_stat: tuple[int, int, int] | None = None,
        flat_meta: dict[str, Any] | None = None,
        flat_records: dict[str, dict[str, Any]] | None = None,
        wal_entry_count: int = 0,
        wal_byte_size: int = 0,
    ) -> None:
        self.dag = dag
        self.dag_stat = dag_stat
        self.wal_stat = wal_stat
        self.flat_stat = flat_stat
        self.flat_meta: dict[str, Any] = dict(flat_meta) if flat_meta else {}
        self.flat_records: dict[str, dict[str, Any]] = (
            {str(k): dict(v) for k, v in flat_records.items()} if flat_records else {}
        )
        self.wal_entry_count = int(wal_entry_count)
        self.wal_byte_size = int(wal_byte_size)


class _ChatJobSessionMixin:
    """Mixin implementing session import, cloning, archiving, persistence, and titling."""

    # Declared for static type checking; provided by ChatJobManager.
    _lock: Any
    _jobs: dict[str, Any]
    _sessions_dir: Path
    _active_session_lock: Any
    _active_session_ids: set[str]
    _session_cache: Any
    _ephemeral_sessions: dict[str, Any]
    _session_index_lock: Any
    _session_index_dir: Path | None
    _session_index: dict[str, Any] | None
    _session_index_stat: tuple[int, int, int] | None

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def build_dag_from_import_item(
        self, session_id: str, item: dict[str, Any]
    ) -> tuple[ConversationDAG, dict[str, dict[str, Any]], dict[str, Any]]:
        """Converts an imported HUGUR, Open WebUI, or ChatGPT session payload into a ConversationDAG."""
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
        raw_nested = item.get("chat")
        nested_chat: dict[str, Any] = raw_nested if isinstance(raw_nested, dict) else {}
        raw_title = (
            item.get("title") or nested_chat.get("title") or "Imported Conversation"
        )
        title = str(raw_title).strip() or "Imported Conversation"
        created_at = self._normalize_import_iso_ts(
            item.get("createdAt")
            or item.get("created_at")
            or item.get("create_time")
            or nested_chat.get("timestamp"),
            now_iso,
        )
        updated_at = self._normalize_import_iso_ts(
            item.get("updatedAt")
            or item.get("updated_at")
            or item.get("update_time")
            or created_at,
            created_at,
        )
        tags = self._extract_import_tags(item, nested_chat)
        meta_overrides: dict[str, Any] = {
            "title": title,
            "force_title": True,
            "createdAt": created_at,
            "updatedAt": updated_at,
            "pinned": bool(item.get("pinned", False)),
            "titleEdited": bool(item.get("titleEdited", True)),
            "tags": tags,
        }

        # 1. ChatGPT mapping tree
        mapping = item.get("mapping")
        if isinstance(mapping, dict) and mapping:
            dag, turn_records = self._build_dag_from_tree_map(
                session_id,
                title,
                mapping,
                item.get("current_node"),
                mode="chatgpt",
            )
            return dag, turn_records, meta_overrides

        # 2. Open WebUI history.messages tree
        history_obj = (
            nested_chat.get("history")
            if isinstance(nested_chat.get("history"), dict)
            else (
                item.get("history") if isinstance(item.get("history"), dict) else None
            )
        )
        if (
            isinstance(history_obj, dict)
            and isinstance(history_obj.get("messages"), dict)
            and history_obj["messages"]
        ):
            dag, turn_records = self._build_dag_from_tree_map(
                session_id,
                title,
                history_obj["messages"],
                history_obj.get("currentId"),
                mode="open_webui",
            )
            return dag, turn_records, meta_overrides

        # 3. Flat messages list (HUGUR native single/backup or Open WebUI flat messages)
        raw_messages = item.get("messages")
        if not isinstance(raw_messages, list) and isinstance(
            nested_chat.get("messages"), list
        ):
            raw_messages = nested_chat.get("messages")
        if not isinstance(raw_messages, list):
            raw_messages = []

        dag = ConversationDAG(session_id)
        turn_records = {}
        main_branch = dag.spawn_branch(
            label=title[:120] or "Imported Chat", activate=True
        )
        prev_tid: str | None = None
        for msg in raw_messages:
            if not isinstance(msg, dict):
                continue
            raw_role = (
                str(msg.get("role") or ("user" if msg.get("is_user") else "assistant"))
                .strip()
                .lower()
            )
            if raw_role == "system":
                continue
            role_norm = "user" if raw_role == "user" else "assistant"
            raw_text = (
                msg.get("text")
                if msg.get("text") is not None
                else (msg.get("content") or "")
            )
            text = str(raw_text).strip()
            if not text:
                continue
            turn = dag.append_turn(
                main_branch.topic_id,
                role_norm,
                text,
                parent_turn_id=prev_tid,
            )
            extra_rec: dict[str, Any] = {}
            for keep_key in ("timestamp", "thinking", "model", "sources"):
                if msg.get(keep_key) is not None:
                    extra_rec[keep_key] = msg[keep_key]
            if extra_rec:
                turn_records[turn.turn_id] = extra_rec
            prev_tid = turn.turn_id

        return dag, turn_records, meta_overrides

    def import_sessions_batch(
        self,
        sessions: list[dict[str, Any]],
        *,
        conflict_mode: str = "skip",
    ) -> dict[str, Any]:
        """Validates, converts, and persists imported sessions under `self.sessions_dir`."""
        mode = str(conflict_mode or "skip").strip().lower()
        if mode not in ("skip", "keep_both", "overwrite"):
            raise ValueError(
                "Invalid conflict_mode. Expected 'skip', 'keep_both', or 'overwrite'."
            )
        if not isinstance(sessions, list) or len(sessions) == 0:
            raise ValueError("At least one session is required for import.")
        if len(sessions) > 500:
            raise ValueError(
                "Import batch exceeds maximum of 500 sessions per request."
            )

        # Pre-validate all session IDs fail-closed before writing anything to disk
        validated_items: list[tuple[str, dict[str, Any]]] = []
        for idx, item in enumerate(sessions):
            if not isinstance(item, dict):
                raise ValueError(f"Session entry at index {idx} must be an object.")
            if str(item.get("type") or "").strip().lower() == "folder":
                continue
            raw_id = item.get("id") or item.get("conversation_id")
            if raw_id is None or not str(raw_id).strip():
                raw_id = f"import_{uuid.uuid4().hex[:10]}"
            clean_sid = self._validate_session_id(str(raw_id))
            validated_items.append((clean_sid, item))

        imported_results: list[dict[str, Any]] = []
        skipped_results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for clean_sid, item in validated_items:
            exists = self._session_exists_on_disk(clean_sid)
            target_sid = clean_sid
            if exists:
                if mode == "skip":
                    skipped_results.append(
                        {"id": clean_sid, "reason": "duplicate_skipped"}
                    )
                    continue
                if mode == "keep_both":
                    target_sid = self._allocate_unique_session_id(clean_sid)
                elif mode == "overwrite":
                    self.invalidate_session_cache(clean_sid)

            try:
                dag, turn_records, meta_overrides = self.build_dag_from_import_item(
                    target_sid, item
                )
                self.persist_session_mutation(
                    target_sid,
                    dag,
                    turn_records=turn_records if turn_records else None,
                    force_compact=True,
                    meta_overrides=meta_overrides,
                    replace_existing_flat=True,
                )
                imported_results.append(
                    {
                        "original_id": clean_sid,
                        "id": target_sid,
                        "title": meta_overrides.get("title") or "Imported Conversation",
                        "tags": list(meta_overrides.get("tags") or []),
                        "message_count": len(dag.get_active_path()),
                        "branch_count": max(1, len(dag.branches)),
                    }
                )
            except ValueError as exc:
                errors.append({"id": clean_sid, "error": str(exc)})

        return {
            "success": len(errors) == 0 or len(imported_results) > 0,
            "conflict_mode": mode,
            "imported": imported_results,
            "skipped": skipped_results,
            "errors": errors,
            "imported_count": len(imported_results),
            "skipped_count": len(skipped_results),
            "error_count": len(errors),
        }

    def clone_session(
        self,
        source_session_id: str,
        *,
        up_to_turn_id: str | None = None,
        title: str | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any] | None:
        """Clones a full session or splits history up to `up_to_turn_id` into a new standalone session.

        Returns None if the source session does not exist on disk.
        Raises KeyError if `up_to_turn_id` is not found in the source DAG.
        Raises ValueError on invalid session_id or turn_id.
        """
        clean_src = self._validate_session_id(source_session_id)
        clean_turn_id: str | None = None
        if up_to_turn_id is not None:
            if not isinstance(up_to_turn_id, str):
                raise ValueError("Field 'up_to_turn_id' must be a string.")
            stripped_tid = up_to_turn_id.strip()
            if stripped_tid:
                if (
                    ".." in stripped_tid
                    or "/" in stripped_tid
                    or "\\" in stripped_tid
                    or "\x00" in stripped_tid
                ):
                    raise ValueError("Invalid up_to_turn_id.")
                clean_turn_id = stripped_tid

        ts_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ")

        with self.get_session_lock(clean_src):
            if not self._session_exists_on_disk(clean_src):
                return None

            src_dag = self.load_or_migrate_session_dag(
                clean_src, persist_if_migrated=False
            )
            cached = self._get_cached_entry_locked(clean_src)
            src_flat = self.load_flat_session(clean_src)

            if clean_turn_id is not None:
                if clean_turn_id not in src_dag.turns:
                    raise KeyError(f"Turn not found: {clean_turn_id}")
                source_turns = src_dag.get_path_to_turn(clean_turn_id)
            else:
                source_turns = src_dag.get_active_path()

            flat_by_turn: dict[str, dict[str, Any]] = {}
            if isinstance(src_flat, dict) and isinstance(
                src_flat.get("messages"), list
            ):
                for msg in src_flat["messages"]:
                    if isinstance(msg, dict):
                        tid_key = str(msg.get("turn_id") or "").strip()
                        if tid_key:
                            flat_by_turn[tid_key] = dict(msg)
            if cached is not None and isinstance(cached.flat_records, dict):
                for tid_key, rec in cached.flat_records.items():
                    if isinstance(rec, dict):
                        merged = dict(flat_by_turn.get(str(tid_key), {}))
                        merged.update(rec)
                        flat_by_turn[str(tid_key)] = merged

            src_title = ""
            if isinstance(src_flat, dict) and isinstance(src_flat.get("title"), str):
                src_title = src_flat["title"].strip()
            if (
                not src_title
                and cached is not None
                and isinstance(cached.flat_meta.get("title"), str)
            ):
                src_title = cached.flat_meta["title"].strip()
            if not src_title:
                src_title = "Conversation"

            src_tags = self._normalize_chat_tags(
                src_flat.get("tags") if isinstance(src_flat, dict) else []
            )

            # Snapshot copied turn tuples before releasing the source lock
            copied_nodes: list[tuple[str, str, dict[str, Any]]] = []
            for node in source_turns:
                src_meta = flat_by_turn.get(node.turn_id, {})
                extra_rec: dict[str, Any] = {"source_turn_id": node.turn_id}
                for keep_key in ("thinking", "model", "sources", "timestamp"):
                    if src_meta.get(keep_key) is not None:
                        extra_rec[keep_key] = src_meta[keep_key]
                if "timestamp" not in extra_rec and getattr(node, "timestamp", None):
                    extra_rec["timestamp"] = node.timestamp
                copied_nodes.append((node.role, node.content, extra_rec))

        suffix = " (Split)" if clean_turn_id is not None else " (Copy)"
        if isinstance(title, str) and title.strip():
            new_title = title.strip()[:_TITLE_MAX_LEN]
        else:
            max_base = max(1, _TITLE_MAX_LEN - len(suffix))
            new_title = f"{src_title[:max_base].rstrip()}{suffix}"

        target_sid = self._allocate_unique_session_id(clean_src)
        new_dag = ConversationDAG(session_id=target_sid)
        main_branch = new_dag.spawn_branch(
            label=new_title[:120] or "Main", activate=True
        )
        turn_records: dict[str, dict[str, Any]] = {}
        prev_tid: str | None = None
        for role, content, extra_rec in copied_nodes:
            turn = new_dag.append_turn(
                main_branch.topic_id,
                role,
                content,
                parent_turn_id=prev_tid,
            )
            if extra_rec:
                turn_records[turn.turn_id] = extra_rec
            prev_tid = turn.turn_id

        meta_overrides: dict[str, Any] = {
            "title": new_title,
            "force_title": True,
            "titleEdited": True,
            "pinned": False,
            "archived": False,
            "archivedAt": None,
            "createdAt": ts_iso,
            "updatedAt": ts_iso,
            "tags": src_tags,
        }
        self.persist_session_mutation(
            target_sid,
            new_dag,
            turn_records=turn_records if turn_records else None,
            force_compact=True,
            meta_overrides=meta_overrides,
            replace_existing_flat=True,
        )
        flat_payload = self._build_flat_session_payload(
            target_sid,
            new_dag,
            turn_records=turn_records if turn_records else None,
            meta_overrides=meta_overrides,
            now_iso=ts_iso,
        )
        return {
            "success": True,
            "source_session_id": clean_src,
            "up_to_turn_id": clean_turn_id,
            "session": flat_payload,
            "dag": new_dag.serialize_tree_response(include_turns=True),
        }

    def compact_all_sessions(self) -> int:
        """Compacts all sessions with uncompacted WAL entries in `self.sessions_dir`."""
        base = self.sessions_dir.resolve()
        sids: set[str] = set()
        with self._session_cache_guard:
            for (cached_base, clean_sid), entry in list(self._session_cache.items()):
                if cached_base == base and entry.wal_entry_count > 0:
                    sids.add(clean_sid)
        try:
            if base.is_dir():
                for wf in base.glob("*_dag.wal.jsonl"):
                    name = wf.name
                    if name.endswith("_dag.wal.jsonl"):
                        raw_sid = name[: -len("_dag.wal.jsonl")]
                        if raw_sid:
                            sids.add(raw_sid)
        except OSError:
            _log.debug("compact_all_sessions glob failed", exc_info=True)

        compacted = 0
        for sid in sorted(sids):
            try:
                self.compact_session(sid)
                compacted += 1
            except Exception:
                _log.debug(
                    "compact_all_sessions failed for session %s", sid, exc_info=True
                )
        return compacted

    def shutdown(self) -> None:
        """Compacts uncompacted session journals and shuts down the worker pool."""
        try:
            self.compact_all_sessions()
        except Exception:
            _log.debug("ChatJobManager.shutdown compaction failed", exc_info=True)
        self.executor.shutdown(wait=False)

    def load_flat_session(self, session_id: str) -> dict[str, Any] | None:
        """Reads a flat session snapshot overlaid with any uncompacted WAL entries."""
        clean_sid = self._validate_session_id(session_id)
        with self.get_session_lock(clean_sid):
            base = self.sessions_dir.resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            wal_path = (base / f"{clean_sid}_dag.wal.jsonl").resolve()
            if not flat_path.is_relative_to(base) or not wal_path.is_relative_to(base):
                return None

            existing_data: dict[str, Any] | None = None
            if flat_path.is_file():
                try:
                    parsed = json.loads(flat_path.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        existing_data = parsed
                except Exception:
                    _log.debug(
                        "ChatJobManager.load_flat_session flat read failed",
                        exc_info=True,
                    )

            if not wal_path.is_file():
                if isinstance(existing_data, dict):
                    normalized = dict(existing_data)
                    is_arch = bool(normalized.get("archived", False))
                    normalized["archived"] = is_arch
                    raw_at = normalized.get("archivedAt")
                    normalized["archivedAt"] = (
                        str(raw_at)
                        if is_arch and isinstance(raw_at, str) and raw_at.strip()
                        else None
                    )
                    return normalized
                return existing_data

            dag = self.load_or_migrate_session_dag(clean_sid)
            cached = self._get_cached_entry_locked(clean_sid)
            flat_records = cached.flat_records if cached is not None else None
            flat_meta = cached.flat_meta if cached is not None else None
            sid_out = (
                str(existing_data.get("id"))
                if isinstance(existing_data, dict) and existing_data.get("id")
                else session_id
            )
            return self._build_flat_session_payload(
                sid_out,
                dag,
                existing_data=existing_data,
                turn_records=flat_records,
                meta_overrides=flat_meta,
            )

    def cancel_session_jobs(self, session_id: str) -> int:
        """Cancels any active/queued generation jobs belonging to `session_id`."""
        clean_sid = self._validate_session_id(session_id)
        matching_task_ids: list[str] = []
        with self.lock:
            for tid, job in self.jobs.items():
                if not isinstance(job, dict):
                    continue
                job_sid = str(job.get("session_id") or "").strip()
                if not job_sid:
                    continue
                try:
                    clean_job_sid = self._validate_session_id(job_sid)
                except ValueError:
                    continue
                if clean_job_sid == clean_sid and job.get("status") not in (
                    "completed",
                    "error",
                    "aborted",
                ):
                    matching_task_ids.append(tid)
        cancelled = 0
        for tid in matching_task_ids:
            if self.cancel_job(tid):
                cancelled += 1
        return cancelled

    def _list_session_ids_on_disk(self) -> list[str]:
        """Lists unique session IDs backed by flat JSON or WAL files in `sessions_dir`."""
        seen: set[str] = set()
        if not self.sessions_dir.is_dir():
            return []
        for f in self.sessions_dir.glob("*.json"):
            if f.name.endswith("_dag.json") or f.name.startswith("."):
                continue
            if f.stem:
                seen.add(f.stem)
        for wf in self.sessions_dir.glob("*_dag.wal.jsonl"):
            if wf.name.startswith("."):
                continue
            sid = wf.name[: -len("_dag.wal.jsonl")]
            if sid:
                seen.add(sid)
        return sorted(seen)

    def set_session_archived(
        self,
        session_id: str,
        *,
        archived: bool | None = None,
        now_iso: str | None = None,
    ) -> tuple[dict[str, Any], int] | None:
        """Sets or toggles archive metadata on a flat session JSON without deleting messages/attachments."""
        clean_sid = self._validate_session_id(session_id)
        ts_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.get_session_lock(clean_sid):
            base = self.sessions_dir.resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            wal_path = (base / f"{clean_sid}_dag.wal.jsonl").resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            if (
                not flat_path.is_relative_to(base)
                or not wal_path.is_relative_to(base)
                or not dag_path.is_relative_to(base)
            ):
                raise ValueError("Invalid session_id.")
            if (
                not flat_path.is_file()
                and not wal_path.is_file()
                and not dag_path.is_file()
            ):
                return None

            def _load_snapshot() -> dict[str, Any]:
                snap = self.load_flat_session(clean_sid)
                if not isinstance(snap, dict):
                    dag = self.load_or_migrate_session_dag(clean_sid)
                    snap = self._build_flat_session_payload(
                        clean_sid, dag, now_iso=ts_iso
                    )
                return snap

            loaded = _load_snapshot()

            current_archived = bool(loaded.get("archived", False))
            target_archived = (
                (not current_archived) if archived is None else bool(archived)
            )
            cancelled_jobs = 0
            if target_archived:
                cancelled_jobs = self.cancel_session_jobs(clean_sid)
                if cancelled_jobs > 0:
                    loaded = _load_snapshot()

            updated = dict(loaded)
            updated["archived"] = target_archived
            if target_archived:
                existing_at = updated.get("archivedAt")
                updated["archivedAt"] = (
                    str(existing_at)
                    if current_archived
                    and isinstance(existing_at, str)
                    and existing_at.strip()
                    else ts_iso
                )
            else:
                updated["archivedAt"] = None

            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_json(flat_path, updated)
            self.invalidate_session_cache(clean_sid)
            self._upsert_session_index_entry(clean_sid, updated)
            return updated, cancelled_jobs

    def archive_all_sessions(self, *, now_iso: str | None = None) -> tuple[int, int]:
        """Archives every non-archived session on disk, cancelling active jobs first."""
        ts_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ")
        archived_count = 0
        cancelled_total = 0
        active_items, _ = self.list_session_summaries(status="active")
        for sid, _summary in active_items:
            try:
                res = self.set_session_archived(sid, archived=True, now_iso=ts_iso)
                if res is not None:
                    archived_count += 1
                    cancelled_total += res[1]
            except Exception:
                _log.debug(
                    "ChatJobManager.archive_all_sessions skipped session %s",
                    sid,
                    exc_info=True,
                )
        return archived_count, cancelled_total

    def unarchive_all_sessions(self) -> int:
        """Restores every archived session on disk back to active status."""
        unarchived_count = 0
        archived_items, _ = self.list_session_summaries(status="archived")
        for sid, _summary in archived_items:
            try:
                res = self.set_session_archived(sid, archived=False)
                if res is not None:
                    unarchived_count += 1
            except Exception:
                _log.debug(
                    "ChatJobManager.unarchive_all_sessions skipped session %s",
                    sid,
                    exc_info=True,
                )
        return unarchived_count

    def save_compare_user_turn(
        self,
        session_id: str,
        user_record: dict[str, Any],
        *,
        parent_turn_id: Any = _DAG_UNSET,
        topic_id: str = "",
        compare_group_id: str = "",
        workspace_attached: bool = False,
    ) -> dict[str, Any]:
        """Persists one shared user ChatTurnNode for a multi-model compare turn (fail-closed on secrets)."""
        clean_sid = self._validate_session_id(session_id)
        u_txt = str(user_record.get("text") or user_record.get("content") or "").strip()
        if not u_txt:
            raise ValueError("Prompt text is required for compare turn.")
        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            dag = self.load_or_migrate_session_dag(session_id)
            tid = str(topic_id or "").strip()
            if not tid or tid not in dag.branches:
                if (
                    parent_turn_id is not _DAG_UNSET
                    and parent_turn_id
                    and str(parent_turn_id) in dag.turns
                ):
                    tid = dag.turns[str(parent_turn_id)].topic_id
                elif dag.active_topic_id and dag.active_topic_id in dag.branches:
                    tid = dag.active_topic_id
                else:
                    dec, dag = SemanticTopicRouter().route(
                        u_txt,
                        dag=dag,
                        has_project=bool(workspace_attached),
                    )
                    dag.session_id = clean_sid
                    tid = dec.target_topic_id
            if tid in dag.branches:
                dag.switch_active_branch(tid)
            u_turn = dag.append_turn(
                tid,
                "user",
                u_txt,
                uses_workspace=bool(workspace_attached),
                parent_turn_id=_conversation_dag_mod._UNSET
                if parent_turn_id is _DAG_UNSET
                else parent_turn_id,
                compare_group_id=compare_group_id,
            )
            self.persist_session_mutation(
                session_id, dag, turn_records={u_turn.turn_id: dict(user_record)}
            )
            tree_snap = dag.serialize_tree_response(include_turns=False)
            return {
                "topic_id": tid,
                "user_turn_id": u_turn.turn_id,
                "branches": tree_snap.get("branches", []),
                "active_path": tree_snap.get("active_path", []),
            }

    def save_compare_sibling_turn(
        self,
        session_id: str,
        user_turn_id: str,
        assistant_record: dict[str, Any],
        *,
        topic_id: str = "",
        compare_group_id: str = "",
        compare_telemetry: dict[str, Any] | None = None,
        select_if_first: bool = True,
    ) -> dict[str, Any]:
        """Attaches an assistant sibling ChatTurnNode to the shared user turn in ConversationDAG."""
        clean_sid = self._validate_session_id(session_id)
        a_txt = str(
            assistant_record.get("text") or assistant_record.get("content") or ""
        ).strip()
        if not a_txt:
            return {}
        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            dag = self.load_or_migrate_session_dag(session_id)
            if user_turn_id not in dag.turns:
                return {}
            u_turn = dag.turns[user_turn_id]
            tid = str(topic_id or u_turn.topic_id or dag.active_topic_id or "").strip()
            if not tid or tid not in dag.branches:
                tid = u_turn.topic_id
            existing_children = [
                t
                for t in dag.turns.values()
                if t.parent_turn_id == user_turn_id and t.role == "assistant"
            ]
            should_select = bool(select_if_first and len(existing_children) == 0)
            a_turn = dag.append_turn(
                tid,
                "assistant",
                a_txt,
                distilled_conclusion=extract_distilled_conclusion(a_txt),
                uses_workspace=bool(assistant_record.get("workspace_attached")),
                parent_turn_id=user_turn_id,
                model=str(assistant_record.get("model") or ""),
                compare_group_id=str(
                    compare_group_id or assistant_record.get("compare_group_id") or ""
                ),
                compare_telemetry=compare_telemetry,
                select_as_active=should_select,
            )
            rec_copy = dict(assistant_record)
            rec_copy["compare_group_id"] = str(
                compare_group_id or assistant_record.get("compare_group_id") or ""
            )
            if compare_telemetry:
                rec_copy["compare_telemetry"] = dict(compare_telemetry)
            self.persist_session_mutation(
                session_id, dag, turn_records={a_turn.turn_id: rec_copy}
            )
            tree_snap = dag.serialize_tree_response(include_turns=False)
            a_sibs = dag.get_siblings(a_turn.turn_id, topic_id=tid)
            return {
                "topic_id": tid,
                "user_turn_id": user_turn_id,
                "assistant_turn_id": a_turn.turn_id,
                "assistant_sibling_count": len(a_sibs),
                "sibling_ids": [s.turn_id for s in a_sibs],
                "branches": tree_snap.get("branches", []),
                "active_path": tree_snap.get("active_path", []),
            }

    def save_turn_to_session_disk(
        self,
        session_id: str,
        user_record: dict[str, Any],
        assistant_record: dict[str, Any],
        *,
        parent_turn_id: Any = _DAG_UNSET,
        topic_id: str = "",
        regenerate: bool = False,
    ) -> dict[str, Any]:
        if ephemeral_policy.is_ephemeral_active(session_id):
            return {}
        dag_meta: dict[str, Any] = {}
        try:
            clean_sid = self._validate_session_id(session_id)
            with self.get_session_lock(clean_sid):
                self.sessions_dir.mkdir(parents=True, exist_ok=True)
                # Load or lazily migrate DAG BEFORE mutating session files so first-turn writes are not duplicated
                preloaded_dag: ConversationDAG | None = None
                try:
                    preloaded_dag = self.load_or_migrate_session_dag(session_id)
                except Exception:
                    preloaded_dag = None

                u_txt = str(
                    user_record.get("text") or user_record.get("content") or ""
                ).strip()
                a_txt = str(
                    assistant_record.get("text")
                    or assistant_record.get("content")
                    or ""
                ).strip()

                if u_txt and a_txt:
                    # Sync topic-scoped ConversationDAG (fail-closed on secrets per T48)
                    try:
                        dag = (
                            preloaded_dag
                            if preloaded_dag is not None
                            else ConversationDAG.load(self.sessions_dir, session_id)
                        )
                        tid = str(
                            topic_id or assistant_record.get("topic_id") or ""
                        ).strip()
                        if not tid or tid not in dag.branches:
                            if (
                                parent_turn_id is not _DAG_UNSET
                                and parent_turn_id
                                and str(parent_turn_id) in dag.turns
                            ):
                                tid = dag.turns[str(parent_turn_id)].topic_id
                            elif (
                                dag.active_topic_id
                                and dag.active_topic_id in dag.branches
                                and (regenerate or parent_turn_id is not _DAG_UNSET)
                            ):
                                tid = dag.active_topic_id
                            else:
                                dec, dag = SemanticTopicRouter().route(
                                    u_txt,
                                    dag=dag,
                                    has_project=bool(
                                        assistant_record.get("workspace_attached")
                                    ),
                                )
                                dag.session_id = clean_sid
                                tid = dec.target_topic_id

                        if tid in dag.branches:
                            dag.switch_active_branch(tid)

                        turn_records: dict[str, dict[str, Any]] = {}
                        if (
                            regenerate
                            and parent_turn_id is not _DAG_UNSET
                            and parent_turn_id
                            and str(parent_turn_id) in dag.turns
                        ):
                            u_turn = dag.turns[str(parent_turn_id)]
                            a_turn = dag.append_turn(
                                tid,
                                "assistant",
                                a_txt,
                                distilled_conclusion=extract_distilled_conclusion(
                                    a_txt
                                ),
                                uses_workspace=bool(
                                    assistant_record.get("workspace_attached")
                                ),
                                parent_turn_id=u_turn.turn_id,
                                model=str(assistant_record.get("model") or ""),
                                compare_group_id=str(
                                    assistant_record.get("compare_group_id") or ""
                                ),
                                compare_telemetry=assistant_record.get(
                                    "compare_telemetry"
                                ),
                            )
                            turn_records[a_turn.turn_id] = dict(assistant_record)
                        else:
                            u_turn = dag.append_turn(
                                tid,
                                "user",
                                u_txt,
                                uses_workspace=bool(
                                    assistant_record.get("workspace_attached")
                                ),
                                parent_turn_id=_conversation_dag_mod._UNSET
                                if parent_turn_id is _DAG_UNSET
                                else parent_turn_id,
                            )
                            a_turn = dag.append_turn(
                                tid,
                                "assistant",
                                a_txt,
                                distilled_conclusion=extract_distilled_conclusion(
                                    a_txt
                                ),
                                uses_workspace=bool(
                                    assistant_record.get("workspace_attached")
                                ),
                                parent_turn_id=u_turn.turn_id,
                            )
                            turn_records[u_turn.turn_id] = dict(user_record)
                            turn_records[a_turn.turn_id] = dict(assistant_record)
                        self.persist_session_mutation(
                            session_id, dag, turn_records=turn_records
                        )

                        tree_snap = dag.serialize_tree_response(include_turns=False)
                        u_sibs = dag.get_siblings(u_turn.turn_id, topic_id=tid)
                        a_sibs = dag.get_siblings(a_turn.turn_id, topic_id=tid)
                        dag_meta = {
                            "topic_id": tid,
                            "user_turn_id": u_turn.turn_id,
                            "assistant_turn_id": a_turn.turn_id,
                            "user_sibling_count": len(u_sibs),
                            "assistant_sibling_count": len(a_sibs),
                            "branches": tree_snap.get("branches", []),
                            "active_path": tree_snap.get("active_path", []),
                        }
                        try:
                            ids = agent_trace_otel.TraceCollector.new_ids()
                            _trace_collector.record_span(
                                agent_trace_otel.TraceSpan(
                                    trace_id=ids["trace_id"],
                                    span_id=ids["span_id"],
                                    name="chat.turn",
                                    span_type="entry_point",
                                    capability_id="chat.general",
                                    conversation_id=clean_sid,
                                    topic_branch_id=tid or "main",
                                    status="ok",
                                    started_at=time.time(),
                                    model_id=str(assistant_record.get("model") or ""),
                                    intent=u_txt[:240],
                                    input_redacted=u_txt,
                                    output_redacted=a_txt,
                                )
                            )
                        except Exception:
                            _log.debug(
                                "ChatJobManager.save_turn_to_session_disk (line 910) suppressed exception",
                                exc_info=True,
                            )
                    except Exception:
                        self.invalidate_session_cache(clean_sid)
                        _log.debug(
                            "ChatJobManager.save_turn_to_session_disk (line 912) suppressed exception",
                            exc_info=True,
                        )
                else:
                    base = self.sessions_dir.resolve()
                    sess_file = (base / f"{clean_sid}.json").resolve()
                    if sess_file.is_relative_to(base):
                        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
                        data: dict[str, Any] = {
                            "id": session_id,
                            "title": "Conversation",
                            "createdAt": now_iso,
                            "updatedAt": now_iso,
                            "messages": [],
                        }
                        if sess_file.is_file():
                            try:
                                existing = json.loads(
                                    sess_file.read_text(encoding="utf-8")
                                )
                                if isinstance(existing, dict):
                                    data.update(existing)
                            except Exception:
                                _log.debug(
                                    "ChatJobManager.save_turn_to_session_disk (line 848) suppressed exception",
                                    exc_info=True,
                                )
                        data.setdefault("messages", [])
                        msgs = data["messages"]
                        if not regenerate:
                            if (
                                not msgs
                                or msgs[-1].get("text") != user_record.get("text")
                                or msgs[-1].get("role") != "user"
                            ):
                                msgs.append(user_record)
                        msgs.append(assistant_record)
                        data["updatedAt"] = now_iso
                        if not data.get("titleEdited") and (
                            data.get("title") in ("Conversation", "New Conversation")
                            or len(msgs) <= 2
                        ):
                            raw_u = user_record.get("text", "")
                            data["title"] = _build_heuristic_chat_title(
                                raw_u,
                                max_len=_TITLE_MAX_LEN,
                                default="Conversation",
                            )
                        self._atomic_write_json(sess_file, data)
                        self._upsert_session_index_entry(clean_sid, data)
        except Exception as e:
            append_log(f"[SessionDisk] Error auto-saving session {session_id}: {e}")
        return dag_meta

    def promote_ephemeral_session(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        *,
        title: str = "",
        created_at: str = "",
        updated_at: str = "",
    ) -> dict[str, Any]:
        """Atomically promotes an in-memory temporary chat session to disk storage.

        Writes `{session_id}_dag.json`, `{session_id}_dag.wal.jsonl`, and
        `{session_id}.json`, preserving turn order, timestamps, and model
        metadata without duplicating user messages.
        """
        clean_sid = self._validate_session_id(session_id)
        if not isinstance(messages, list):
            raise ValueError("messages must be a list")
        if len(messages) > 2000:
            raise ValueError("messages exceeds maximum supported length (2000)")

        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            base = self.sessions_dir.resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            wal_path = ConversationDAG.wal_path(base, clean_sid)
            if (
                not dag_path.is_relative_to(base)
                or not flat_path.is_relative_to(base)
                or not wal_path.is_relative_to(base)
            ):
                raise ValueError("Session path escapes sessions directory")

            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
            resolved_created = str(created_at or "").strip() or now_iso
            resolved_updated = str(updated_at or "").strip() or now_iso

            dag = ConversationDAG(session_id=clean_sid)
            branch = dag.spawn_branch(
                label=str(title or "Main").strip() or "Main", activate=True
            )
            tid = branch.topic_id

            turn_records: dict[str, dict[str, Any]] = {}
            normalized_messages: list[dict[str, Any]] = []
            parent_id: Any = None

            for raw_msg in messages:
                if not isinstance(raw_msg, dict):
                    continue
                role = str(raw_msg.get("role") or "").strip().lower()
                if role not in ("user", "assistant"):
                    continue
                text = str(raw_msg.get("text") or raw_msg.get("content") or "")
                rec: dict[str, Any] = dict(raw_msg)
                rec["role"] = role
                rec["text"] = text
                if not rec.get("timestamp"):
                    rec["timestamp"] = time.strftime("%I:%M %p")

                if text.strip():
                    distilled = (
                        extract_distilled_conclusion(text)
                        if role == "assistant"
                        else ""
                    )
                    turn = dag.append_turn(
                        tid,
                        role,
                        text,
                        distilled_conclusion=distilled,
                        uses_workspace=bool(rec.get("workspace_attached")),
                        parent_turn_id=parent_id,
                    )
                    parent_id = turn.turn_id
                    rec["dagTurnId"] = turn.turn_id
                    rec["topic_id"] = tid
                    turn_records[turn.turn_id] = dict(rec)
                normalized_messages.append(rec)

            resolved_title = str(title or "").strip()
            if resolved_title in (
                "",
                "Temporary Chat",
                "New Conversation",
                "Conversation",
            ):
                first_user_txt = next(
                    (
                        str(m.get("text") or "").strip()
                        for m in normalized_messages
                        if m.get("role") == "user" and str(m.get("text") or "").strip()
                    ),
                    "",
                )
                if first_user_txt:
                    resolved_title = _build_heuristic_chat_title(
                        first_user_txt,
                        max_len=_TITLE_MAX_LEN,
                        default="Conversation",
                    )
                else:
                    resolved_title = "New Conversation"

            # 1. Atomically write `{sid}_dag.json`
            dag.save(self.sessions_dir, remove_wal=False)

            # 2. Atomically write `{sid}.json` preserving exact message order & metadata
            flat_payload: dict[str, Any] = {
                "id": clean_sid,
                "title": resolved_title,
                "createdAt": resolved_created,
                "updatedAt": resolved_updated,
                "ephemeral": False,
                "messages": normalized_messages,
            }
            self._atomic_write_json(flat_path, flat_payload)

            # 3. Write WAL journal entry (`{sid}_dag.wal.jsonl`) so WAL persistence is initialized
            wal_file, written_bytes = dag.append_wal_delta(
                self.sessions_dir,
                flat_records=turn_records,
                title=resolved_title,
                updated_at=resolved_updated,
            )

            new_wal_stat = self._stat_sig(wal_file)
            entry = _CachedSessionEntry(
                dag,
                dag_stat=self._stat_sig(dag_path),
                wal_stat=new_wal_stat,
                flat_stat=self._stat_sig(flat_path),
                flat_meta={
                    "title": resolved_title,
                    "createdAt": resolved_created,
                    "updatedAt": resolved_updated,
                },
                flat_records=turn_records,
                wal_entry_count=1,
                wal_byte_size=(
                    new_wal_stat[1] if new_wal_stat is not None else written_bytes
                ),
            )
            self._store_cached_entry_locked(clean_sid, entry)
            self._upsert_session_index_entry(clean_sid, flat_payload)

            promoted_attachments = get_attachment_vault().promote_ephemeral_attachments(
                clean_sid
            )
            ephemeral_policy.unregister_ephemeral_session(clean_sid)

            tree_snap = dag.serialize_tree_response(include_turns=False)
            return {
                "success": True,
                "session_id": clean_sid,
                "title": resolved_title,
                "ephemeral": False,
                "promoted_messages": len(normalized_messages),
                "promoted_turns": len(dag.turns),
                "promoted_attachments": promoted_attachments,
                "topic_id": tid,
                "branches": tree_snap.get("branches", []),
                "active_path": tree_snap.get("active_path", []),
            }

    def close_ephemeral_session(self, session_id: str) -> dict[str, Any]:
        """Clear memory-only attachments and unregister an ephemeral session ID."""
        clean_sid = self._validate_session_id(session_id)
        removed_attachments = get_attachment_vault().clear_ephemeral_session(clean_sid)
        unregistered = ephemeral_policy.unregister_ephemeral_session(clean_sid)
        return {
            "success": True,
            "session_id": clean_sid,
            "removed_attachments": removed_attachments,
            "unregistered": unregistered,
        }

    def update_session_title(
        self,
        session_id: str,
        new_title: str,
        *,
        force: bool = False,
        title_edited: bool | None = None,
    ) -> dict[str, Any]:
        """Atomically updates a persisted session's title across flat JSON, WAL, and cache.

        Respects ``titleEdited`` when ``force`` is False so user-entered titles are never
        overwritten by background auto-titling.
        """

        clean_sid = self._validate_session_id(session_id)
        sanitized = _sanitize_generated_title(new_title, max_len=_TITLE_MAX_LEN)
        if not sanitized:
            return {"updated": False, "skipped_edited": False, "title": ""}

        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            base = self.sessions_dir.resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            wal_path = ConversationDAG.wal_path(base, clean_sid)
            if (
                not flat_path.is_relative_to(base)
                or not dag_path.is_relative_to(base)
                or not wal_path.is_relative_to(base)
            ):
                raise ValueError("Session path escapes sessions directory")

            existing: dict[str, Any] = {}
            if flat_path.exists():
                try:
                    loaded = json.loads(flat_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    _log.debug(
                        "ChatJobManager.update_session_title flat read failed",
                        exc_info=True,
                    )

            cached = self._get_cached_entry_locked(clean_sid)
            is_edited = bool(existing.get("titleEdited")) or bool(
                cached and cached.flat_meta.get("titleEdited")
            )
            if is_edited and not force:
                return {
                    "updated": False,
                    "skipped_edited": True,
                    "title": str(
                        existing.get("title")
                        or (cached.flat_meta.get("title") if cached else "")
                        or ""
                    ),
                }

            if not existing and not dag_path.exists():
                return {"updated": False, "skipped_edited": False, "title": sanitized}

            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
            if existing:
                existing["title"] = sanitized
                existing["updatedAt"] = now_iso
                if title_edited is not None:
                    existing["titleEdited"] = bool(title_edited)
                self._atomic_write_json(flat_path, existing)

            dag_msg_count: int | None = None
            if dag_path.exists():
                dag = (
                    cached.dag
                    if cached is not None
                    else ConversationDAG.load(self.sessions_dir, clean_sid)
                )
                if dag is not None:
                    dag_msg_count = len(dag.get_active_path())
                    wal_file, written_bytes = dag.append_wal_delta(
                        self.sessions_dir,
                        flat_records={},
                        title=sanitized,
                        updated_at=now_iso,
                    )
                    if cached is not None:
                        cached.flat_meta["title"] = sanitized
                        cached.flat_meta["updatedAt"] = now_iso
                        if title_edited is not None:
                            cached.flat_meta["titleEdited"] = bool(title_edited)
                        cached.flat_stat = self._stat_sig(flat_path)
                        new_wal_stat = self._stat_sig(wal_file)
                        cached.wal_stat = new_wal_stat
                        cached.wal_entry_count += 1
                        cached.wal_byte_size = (
                            new_wal_stat[1]
                            if new_wal_stat is not None
                            else (cached.wal_byte_size + written_bytes)
                        )
            elif cached is not None:
                cached.flat_meta["title"] = sanitized
                cached.flat_meta["updatedAt"] = now_iso
                if title_edited is not None:
                    cached.flat_meta["titleEdited"] = bool(title_edited)
                cached.flat_stat = self._stat_sig(flat_path)

            if existing:
                self._upsert_session_index_entry(
                    clean_sid, existing, message_count=dag_msg_count
                )
            else:
                title_overrides: dict[str, Any] = {
                    "title": sanitized,
                    "updatedAt": now_iso,
                }
                if title_edited is not None:
                    title_overrides["titleEdited"] = bool(title_edited)
                self._upsert_session_index_entry(
                    clean_sid,
                    summary_overrides=title_overrides,
                    message_count=dag_msg_count,
                )

            return {"updated": True, "skipped_edited": False, "title": sanitized}

    def load_session_history(
        self, session_id: str, max_messages: int = 20
    ) -> list[dict[str, str]]:
        """Hydrates prior conversation turns from disk (including uncompacted WAL entries)."""
        if not session_id:
            return []
        try:
            data = self.load_flat_session(session_id)
            if not isinstance(data, dict):
                return []
            msgs = data.get("messages") or []
            out: list[dict[str, str]] = []
            for item in msgs[-max_messages:]:
                if isinstance(item, dict):
                    role = item.get("role") or (
                        "user" if item.get("is_user") else "assistant"
                    )
                    txt = (item.get("content") or item.get("text") or "").strip()
                    if txt and role in ("user", "assistant"):
                        out.append({"role": role, "content": txt})
            return out
        except Exception:
            return []
