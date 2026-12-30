# ruff: noqa: E402
"""Background chat job manager and bounded session cache."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _trace_collector
from .events import _bridge_event_bus
from .lazy import (
    _DAG_UNSET,
    ConversationDAG,
    SemanticTopicRouter,
    _atomic_io_mod,
    _conversation_dag_mod,
    _cowork_orchestrator,
    _create_thread_pool,
    _LazySingletonProxy,
    agent_trace_otel,
    append_log,
    asdict,
    ephemeral_policy,
    extract_distilled_conclusion,
    get_attachment_vault,
)
from .logging_store import _log


def _extract_cowork_str(
    body: Any,
    field: str,
    *,
    required: bool = False,
    default: str = "",
    allow_null: bool = True,
) -> tuple[str, str | None]:
    """Safely extract and trim a string field from a JSON request body.

    Returns ``(value, error_message)`` without raising ``AttributeError`` on
    ``None`` or non-string JSON values.
    """
    if not isinstance(body, dict) or field not in body:
        if required:
            return "", f"Missing required field '{field}'."
        return default, None

    raw = body.get(field)
    if raw is None:
        if required or not allow_null:
            return "", f"Field '{field}' must be a non-empty string."
        return default, None

    if not isinstance(raw, str):
        return "", f"Field '{field}' must be a string."

    trimmed = raw.strip()
    if not trimmed:
        if required or not allow_null:
            return "", f"Field '{field}' must be a non-empty string."
        return default, None

    return trimmed, None


def _extract_cowork_str_list(body: Any, field: str) -> tuple[list[str], str | None]:
    """Safely extract an optional list of non-empty trimmed strings from a JSON body."""
    if not isinstance(body, dict) or field not in body or body.get(field) is None:
        return [], None

    raw = body.get(field)
    if not isinstance(raw, list):
        return [], f"Field '{field}' must be a list of strings."

    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return [], f"All items in '{field}' must be strings."
        trimmed = item.strip()
        if trimmed:
            result.append(trimmed)
    return result, None


def _publish_cowork_event(task_id: str, action: str = "update") -> None:
    """Publish a Cowork task state transition over the multiplexed SSE bus."""
    try:
        task_obj = _cowork_orchestrator.get_task(task_id) if task_id else None
        if task_obj is None:
            return
        task_dict = asdict(task_obj)
        st = str(task_dict.get("status") or "").upper()
        is_terminal = st in ("COMPLETED", "FAILED", "CANCELLED")
        _bridge_event_bus.publish(
            "cowork",
            {
                "action": action,
                "task_id": task_dict.get("task_id", task_id),
                "status": st,
                "title": task_dict.get("title", ""),
                "mode": task_dict.get("mode", ""),
                "task": task_dict,
            },
            background_eligible=is_terminal,
        )
    except Exception:
        _log.debug("_publish_cowork_event failed", exc_info=True)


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


class ChatJobManager:
    """Manages asynchronous background chat queries, live SSE streams, and session persistence.
    Allows long-running thinking, web grounding, model council, and inference
    to execute uninterrupted in the background even if the UI window is closed to tray.
    """

    def __init__(self):
        self.jobs: dict[str, dict[str, Any]] = {}
        self._abort_events: dict[str, threading.Event] = {}
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self._session_locks_guard = threading.Lock()
        self._session_locks: dict[str, threading.RLock] = {}
        self._session_cache_guard = threading.Lock()
        self._session_cache: OrderedDict[tuple[Path, str], _CachedSessionEntry] = (
            OrderedDict()
        )
        self._session_cache_max_entries: int = 32
        self._wal_max_entries: int = 50
        self._wal_max_bytes: int = 256 * 1024
        self.sessions_dir = Path.home() / ".pai" / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.executor = _create_thread_pool(
            max_workers=4, thread_name_prefix="pai_chat_worker"
        )

    def get_session_lock(self, session_id: str) -> threading.RLock:
        """Returns a per-session reentrant lock keyed by validated session ID."""
        clean_sid = self._validate_session_id(session_id)
        with self._session_locks_guard:
            lock = self._session_locks.get(clean_sid)
            if lock is None:
                lock = threading.RLock()
                self._session_locks[clean_sid] = lock
            return lock

    @staticmethod
    def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
        """Atomically writes JSON to a dot-prefixed temp file in target.parent and replaces target."""
        _atomic_io_mod.atomic_write_json(target, payload, indent=2, ensure_ascii=False)

    def has_active_job_for_session(self, session_id: str) -> bool:
        """Return True if any running/queued chat job is currently active for session_id."""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        with self.lock:
            for job in self.jobs.values():
                if job.get("session_id") == sid and job.get("status") in (
                    "running",
                    "queued",
                    "pending",
                ):
                    return True
        return False

    def register_job(
        self,
        task_id: str,
        session_id: str,
        prompt: str,
        model: str,
        user_record: dict[str, Any] | None = None,
        *,
        compare_group_id: str = "",
        shared_user_turn_id: str = "",
        ephemeral: bool = False,
        continue_turn_id: str = "",
        continue_prefix: str = "",
    ) -> dict[str, Any]:
        is_eph = bool(ephemeral) or ephemeral_policy.is_ephemeral_active(session_id)
        if is_eph and session_id:
            ephemeral_policy.register_ephemeral_session(session_id)
        with self.lock:
            self._abort_events[task_id] = threading.Event()
            job = {
                "task_id": task_id,
                "session_id": session_id,
                "prompt": prompt,
                "model": model,
                "compare_group_id": str(compare_group_id or "").strip(),
                "shared_user_turn_id": str(shared_user_turn_id or "").strip(),
                "continue_turn_id": str(continue_turn_id or "").strip(),
                "continue_prefix": str(continue_prefix or ""),
                "ephemeral": is_eph,
                "status": "running",
                "phase": "Grounding and reasoning in background...",
                "created_at": time.time(),
                "updated_at": time.time(),
                "partial_text": "",
                "partial_thinking": "",
                "events": [],
                "result": None,
                "error": None,
                "terminal_published": False,
                "turn_persisted": False,
                "user_record": user_record
                or {
                    "role": "user",
                    "text": prompt,
                    "timestamp": time.strftime("%I:%M %p"),
                },
            }
            self.jobs[task_id] = job
            if len(self.jobs) > 100:
                oldest_key = min(
                    self.jobs.keys(), key=lambda k: self.jobs[k]["created_at"]
                )
                del self.jobs[oldest_key]
                self._abort_events.pop(oldest_key, None)
            self.cond.notify_all()
            return dict(job)

    def get_abort_event(self, task_id: str) -> threading.Event | None:
        with self.lock:
            return self._abort_events.get(task_id)

    def is_job_aborted(self, task_id: str) -> bool:
        with self.lock:
            ev = self._abort_events.get(task_id)
            if ev is not None and ev.is_set():
                return True
            job = self.jobs.get(task_id)
            return bool(job and job.get("status") == "aborted")

    def update_job(self, task_id: str, **kwargs) -> None:
        terminal_payload: dict[str, Any] | None = None
        with self.lock:
            if task_id in self.jobs:
                job = self.jobs[task_id]
                if job.get("status") == "aborted" and kwargs.get("status") != "aborted":
                    return
                job.update(kwargs)
                job["updated_at"] = time.time()
                st = job.get("status")
                if "phase" in kwargs and st == "running":
                    job["events"].append(
                        {
                            "type": "phase",
                            "data": {"phase": str(kwargs["phase"])},
                        }
                    )
                if st in ("completed", "error", "aborted") and not job.get(
                    "terminal_published"
                ):
                    job["terminal_published"] = True
                    is_eph = bool(
                        job.get("ephemeral")
                    ) or ephemeral_policy.is_ephemeral_active(
                        str(job.get("session_id") or "")
                    )
                    if not is_eph:
                        terminal_payload = {
                            "task_id": task_id,
                            "session_id": job.get("session_id", ""),
                            "status": st,
                            "prompt": job.get("prompt", ""),
                            "error": job.get("error"),
                        }
                self.cond.notify_all()
        if terminal_payload is not None:
            _bridge_event_bus.publish(
                "chat_job", terminal_payload, background_eligible=True
            )

    def emit_event(self, task_id: str, ev_type: str, data: dict[str, Any]) -> None:
        with self.lock:
            job = self.jobs.get(task_id)
            if not job:
                return
            ev_abort = self._abort_events.get(task_id)
            is_aborted = job.get("status") == "aborted" or (
                ev_abort is not None and ev_abort.is_set()
            )
            if is_aborted and ev_type != "aborted":
                return
            if ev_type == "reset":
                job["partial_text"] = ""
                job["partial_thinking"] = ""
            elif ev_type == "token":
                job["partial_text"] = job.get("partial_text", "") + str(
                    data.get("delta") or ""
                )
            elif ev_type == "think":
                job["partial_thinking"] = job.get("partial_thinking", "") + str(
                    data.get("delta") or ""
                )
            job.setdefault("events", []).append({"type": ev_type, "data": data})
            job["updated_at"] = time.time()
            self.cond.notify_all()

    def get_job(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            job = self.jobs.get(task_id)
            if not job:
                return None
            out = dict(job)
            events = out.pop("events", None) or []
            out["event_count"] = len(events)
            out.pop("terminal_published", None)
            out.pop("turn_persisted", None)
            return out

    def claim_turn_persistence(self, task_id: str) -> bool:
        """Atomically claim disk-persistence ownership for a running chat job.

        Returns True when the caller now owns persisting the turn to session disk,
        or False if the job is missing, already terminal/aborted, or already claimed.
        """
        with self.lock:
            job = self.jobs.get(task_id)
            if not job:
                return False
            ev_abort = self._abort_events.get(task_id)
            if job.get("status") in ("aborted", "completed", "error") or (
                ev_abort is not None and ev_abort.is_set()
            ):
                return False
            if job.get("turn_persisted"):
                return False
            job["turn_persisted"] = True
            return True

    def cancel_job(self, task_id: str) -> bool:
        persist_payload: tuple[str, dict[str, Any], dict[str, Any]] | None = None
        compare_persist_payload: tuple[str, str, dict[str, Any], str] | None = None
        continue_persist_payload: tuple[str, str, str, str, str, str] | None = None
        cancelled_payload: dict[str, Any] | None = None
        found = False
        with self.lock:
            job = self.jobs.get(task_id)
            if not job:
                return False
            status = job.get("status")
            if status == "aborted":
                return True
            if status in ("completed", "error") or job.get("turn_persisted"):
                return False
            ev_abort = self._abort_events.get(task_id)
            if ev_abort is not None:
                ev_abort.set()
            found = True
            job["turn_persisted"] = True
            partial_text = str(job.get("partial_text") or "")
            partial_thinking = str(job.get("partial_thinking") or "")
            continue_turn_id = str(job.get("continue_turn_id") or "").strip()
            continue_prefix = str(job.get("continue_prefix") or "")
            combined_partial_text = (
                (continue_prefix + partial_text) if continue_turn_id else partial_text
            )
            job["status"] = "aborted"
            job["phase"] = "Stopped by user"
            job["error"] = "Task stopped by user"
            job["updated_at"] = time.time()
            aborted_event_data: dict[str, Any] = {
                "error": "Task stopped by user",
                "partial_text": combined_partial_text,
                "partial_thinking": partial_thinking,
            }
            if continue_turn_id:
                aborted_event_data["continue_turn_id"] = continue_turn_id
                aborted_event_data["continue_prefix"] = continue_prefix
                aborted_event_data["continuation_delta"] = partial_text
            job.setdefault("events", []).append(
                {
                    "type": "aborted",
                    "data": aborted_event_data,
                }
            )
            is_eph = bool(job.get("ephemeral")) or ephemeral_policy.is_ephemeral_active(
                str(job.get("session_id") or "")
            )
            if not job.get("terminal_published"):
                job["terminal_published"] = True
                if not is_eph:
                    cancelled_payload = {
                        "task_id": task_id,
                        "session_id": job.get("session_id", ""),
                        "status": "aborted",
                        "prompt": job.get("prompt", ""),
                        "error": "Task stopped by user",
                        "partial_text": combined_partial_text,
                        "partial_thinking": partial_thinking,
                    }
                    if continue_turn_id:
                        cancelled_payload["continue_turn_id"] = continue_turn_id
                        cancelled_payload["continue_prefix"] = continue_prefix
                        cancelled_payload["continuation_delta"] = partial_text
            if not is_eph and job.get("session_id"):
                if continue_turn_id:
                    if partial_text.strip():
                        continue_persist_payload = (
                            str(job["session_id"]),
                            continue_turn_id,
                            partial_text,
                            partial_thinking,
                            task_id,
                            str(job.get("model") or ""),
                        )
                elif partial_text.strip() or partial_thinking.strip():
                    user_rec = dict(
                        job.get("user_record")
                        or {
                            "role": "user",
                            "text": job.get("prompt", ""),
                            "timestamp": time.strftime("%I:%M %p"),
                        }
                    )
                    assistant_rec = {
                        "role": "assistant",
                        "text": partial_text,
                        "thinking": partial_thinking,
                        "stopped": True,
                        "aborted": True,
                        "task_id": task_id,
                        "userPrompt": user_rec.get("text", job.get("prompt", "")),
                        "model": job.get("model", ""),
                        "timestamp": time.strftime("%I:%M %p"),
                    }
                    shared_user_turn_id = str(
                        job.get("shared_user_turn_id") or ""
                    ).strip()
                    compare_group_id = str(job.get("compare_group_id") or "").strip()
                    if shared_user_turn_id:
                        assistant_rec["compare_group_id"] = compare_group_id
                        compare_persist_payload = (
                            str(job["session_id"]),
                            shared_user_turn_id,
                            assistant_rec,
                            compare_group_id,
                        )
                    else:
                        persist_payload = (
                            str(job["session_id"]),
                            user_rec,
                            assistant_rec,
                        )
            self.cond.notify_all()
        if continue_persist_payload is not None:
            (
                c_sid,
                c_turn_id,
                c_delta,
                c_thinking,
                c_task_id,
                c_model,
            ) = continue_persist_payload
            try:
                with self.get_session_lock(c_sid):
                    dag = self.load_or_migrate_session_dag(
                        c_sid, persist_if_migrated=False
                    )
                    target_turn = dag.turns.get(c_turn_id)
                    if (
                        target_turn is not None
                        and getattr(target_turn, "role", "") == "assistant"
                    ):
                        current_content = str(getattr(target_turn, "content", "") or "")
                        combined_text = current_content + c_delta
                        dag.edit_turn_in_place(c_turn_id, combined_text)
                        turn_rec: dict[str, Any] = {
                            "role": "assistant",
                            "text": combined_text,
                            "stopped": True,
                            "aborted": True,
                            "task_id": c_task_id,
                            "model": c_model,
                            "timestamp": time.strftime("%I:%M %p"),
                        }
                        if c_thinking.strip():
                            turn_rec["thinking"] = c_thinking
                        self.persist_session_mutation(
                            c_sid,
                            dag,
                            turn_records={c_turn_id: turn_rec},
                        )
            except Exception as exc:
                append_log(
                    f"[SessionDisk] Error persisting cancelled continuation {c_turn_id} in {c_sid}: {exc}"
                )
        elif compare_persist_payload is not None:
            c_sid, c_user_turn_id, c_asst_rec, c_group_id = compare_persist_payload
            self.save_compare_sibling_turn(
                c_sid,
                c_user_turn_id,
                c_asst_rec,
                compare_group_id=c_group_id,
                select_if_first=True,
            )
        elif persist_payload is not None:
            self.save_turn_to_session_disk(*persist_payload)
        if cancelled_payload is not None:
            _bridge_event_bus.publish(
                "chat_job", cancelled_payload, background_eligible=True
            )
        return found

    def list_jobs(self) -> list[dict[str, Any]]:
        with self.lock:
            out = []
            for j in sorted(
                self.jobs.values(), key=lambda x: x["created_at"], reverse=True
            ):
                if j.get("ephemeral") or ephemeral_policy.is_ephemeral_active(
                    str(j.get("session_id") or "")
                ):
                    continue
                d = dict(j)
                events = d.pop("events", None) or []
                d["event_count"] = len(events)
                d.pop("terminal_published", None)
                d.pop("turn_persisted", None)
                out.append(d)
            return out

    @staticmethod
    def _validate_session_id(session_id: str) -> str:
        raw = str(session_id or "").strip()
        if not raw or ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw:
            raise ValueError("Invalid session_id.")
        clean_sid = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw)
        if not clean_sid:
            raise ValueError("Invalid session_id.")
        return clean_sid

    @staticmethod
    def _stat_sig(path: Path) -> tuple[int, int, int] | None:
        """Returns `(st_mtime_ns, st_size, st_ino)` for cache validation, or None if missing."""
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    def invalidate_session_cache(self, session_id: str | None = None) -> None:
        """Evicts one session (or all sessions) from the in-memory LRU cache."""
        with self._session_cache_guard:
            if session_id is None:
                self._session_cache.clear()
                return
            try:
                clean_sid = self._validate_session_id(session_id)
            except ValueError:
                return
            base = self.sessions_dir.resolve()
            self._session_cache.pop((base, clean_sid), None)

    def _get_cached_entry_locked(self, clean_sid: str) -> _CachedSessionEntry | None:
        """Returns a stat-validated cached entry; caller must hold `get_session_lock(clean_sid)`."""
        base = self.sessions_dir.resolve()
        cache_key = (base, clean_sid)
        dag_path = (base / f"{clean_sid}_dag.json").resolve()
        wal_path = (base / f"{clean_sid}_dag.wal.jsonl").resolve()
        flat_path = (base / f"{clean_sid}.json").resolve()
        dag_stat = self._stat_sig(dag_path)
        wal_stat = self._stat_sig(wal_path)
        with self._session_cache_guard:
            entry = self._session_cache.get(cache_key)
            if entry is None:
                return None
            if entry.dag_stat != dag_stat or entry.wal_stat != wal_stat:
                self._session_cache.pop(cache_key, None)
                return None
            if dag_stat is None and wal_stat is None:
                flat_stat = self._stat_sig(flat_path)
                if entry.flat_stat != flat_stat:
                    self._session_cache.pop(cache_key, None)
                    return None
            self._session_cache.move_to_end(cache_key)
            return entry

    def _store_cached_entry_locked(
        self, clean_sid: str, entry: _CachedSessionEntry
    ) -> None:
        """Stores or refreshes a session cache entry with bounded LRU eviction."""
        base = self.sessions_dir.resolve()
        cache_key = (base, clean_sid)
        with self._session_cache_guard:
            self._session_cache[cache_key] = entry
            self._session_cache.move_to_end(cache_key)
            limit = max(1, int(self._session_cache_max_entries))
            while len(self._session_cache) > limit:
                self._session_cache.popitem(last=False)

    def load_or_migrate_session_dag(
        self, session_id: str, persist_if_migrated: bool = False
    ) -> ConversationDAG:
        """Loads `{session_id}_dag.json` (+ WAL) from stat-validated cache or lazily migrates `{session_id}.json`."""
        clean_sid = self._validate_session_id(session_id)
        with self.get_session_lock(clean_sid):
            base = self.sessions_dir.resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            wal_path = (base / f"{clean_sid}_dag.wal.jsonl").resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            if not dag_path.is_relative_to(base) or not wal_path.is_relative_to(base):
                raise ValueError("Unsafe DAG session path rejected.")

            cached = self._get_cached_entry_locked(clean_sid)
            if cached is not None:
                if (
                    persist_if_migrated
                    and cached.dag_stat is None
                    and cached.wal_stat is None
                    and cached.dag.turns
                ):
                    cached.dag.save(self.sessions_dir)
                    cached.dag_stat = self._stat_sig(dag_path)
                return cached.dag

            if dag_path.is_file() or wal_path.is_file():
                (
                    dag,
                    wal_flat_records,
                    wal_meta,
                    wal_entries,
                    wal_bytes,
                ) = ConversationDAG.load_with_wal_metadata(self.sessions_dir, clean_sid)
                entry = _CachedSessionEntry(
                    dag,
                    dag_stat=self._stat_sig(dag_path),
                    wal_stat=self._stat_sig(wal_path),
                    flat_stat=self._stat_sig(flat_path),
                    flat_meta=wal_meta,
                    flat_records=wal_flat_records,
                    wal_entry_count=wal_entries,
                    wal_byte_size=wal_bytes,
                )
                self._store_cached_entry_locked(clean_sid, entry)
                return dag

            if flat_path.is_relative_to(base) and flat_path.is_file():
                try:
                    data = json.loads(flat_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        msgs = data.get("messages") or []
                        title = str(data.get("title") or "")
                        dag = ConversationDAG.from_legacy_messages(
                            clean_sid, msgs, title=title
                        )
                        if persist_if_migrated and dag.turns:
                            dag.save(self.sessions_dir)
                        entry = _CachedSessionEntry(
                            dag,
                            dag_stat=self._stat_sig(dag_path),
                            wal_stat=self._stat_sig(wal_path),
                            flat_stat=self._stat_sig(flat_path),
                            flat_meta={"title": title} if title else {},
                        )
                        self._store_cached_entry_locked(clean_sid, entry)
                        return dag
                except Exception:
                    _log.debug(
                        "ChatJobManager.load_or_migrate_session_dag suppressed exception",
                        exc_info=True,
                    )
            return ConversationDAG(session_id=clean_sid)

    _CHAT_TAG_MAX_LEN = 32
    _CHAT_TAGS_MAX_PER_SESSION = 20

    @classmethod
    def _normalize_chat_tag(cls, raw: Any) -> str:
        if not isinstance(raw, str):
            return ""
        slug = re.sub(r"\s+", "-", raw.strip().lower())
        slug = re.sub(r"[^a-z0-9._-]", "", slug)
        slug = re.sub(r"-{2,}", "-", slug).strip("-")
        if len(slug) > cls._CHAT_TAG_MAX_LEN:
            slug = slug[: cls._CHAT_TAG_MAX_LEN].rstrip("-")
        return slug

    @classmethod
    def _normalize_chat_tags(cls, raw_tags: Any) -> list[str]:
        if not isinstance(raw_tags, (list, tuple)):
            return []
        normalized: list[str] = []
        seen: set[str] = set()
        for entry in raw_tags:
            slug = cls._normalize_chat_tag(entry)
            if not slug or slug in seen:
                continue
            seen.add(slug)
            normalized.append(slug)
            if len(normalized) >= cls._CHAT_TAGS_MAX_PER_SESSION:
                break
        return normalized

    @classmethod
    def _extract_import_tags(
        cls, item: dict[str, Any], nested_chat: dict[str, Any] | None = None
    ) -> list[str]:
        raw_combined: list[Any] = []
        item_meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        if isinstance(item_meta.get("tags"), (list, tuple)):
            raw_combined.extend(item_meta["tags"])
        if isinstance(item.get("tags"), (list, tuple)):
            raw_combined.extend(item["tags"])
        if isinstance(nested_chat, dict):
            nested_meta = (
                nested_chat.get("meta")
                if isinstance(nested_chat.get("meta"), dict)
                else {}
            )
            if isinstance(nested_meta.get("tags"), (list, tuple)):
                raw_combined.extend(nested_meta["tags"])
            if isinstance(nested_chat.get("tags"), (list, tuple)):
                raw_combined.extend(nested_chat["tags"])
        return cls._normalize_chat_tags(raw_combined)

    @staticmethod
    def _build_flat_session_payload(
        session_id: str,
        dag: ConversationDAG,
        *,
        existing_data: dict[str, Any] | None = None,
        turn_records: dict[str, dict[str, Any]] | None = None,
        meta_overrides: dict[str, Any] | None = None,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Projects a DAG's active path onto a flat session dict preserving rich message metadata."""
        ts_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ")
        data: dict[str, Any] = {
            "id": session_id,
            "title": "Conversation",
            "createdAt": ts_iso,
            "updatedAt": ts_iso,
            "archived": False,
            "archivedAt": None,
            "tags": [],
            "messages": [],
        }
        if isinstance(existing_data, dict):
            data.update(existing_data)
        data["archived"] = bool(data.get("archived", False))
        raw_archived_at = data.get("archivedAt")
        data["archivedAt"] = (
            str(raw_archived_at)
            if data["archived"]
            and isinstance(raw_archived_at, str)
            and raw_archived_at.strip()
            else None
        )
        data["tags"] = ChatJobManager._normalize_chat_tags(data.get("tags"))

        existing_msgs = (
            data.get("messages") if isinstance(data.get("messages"), list) else []
        )
        by_turn_id: dict[str, dict[str, Any]] = {}
        by_role_text: dict[tuple[str, str], deque] = {}
        for msg in existing_msgs:
            if not isinstance(msg, dict):
                continue
            tid_key = str(msg.get("turn_id") or "").strip()
            if tid_key:
                by_turn_id[tid_key] = msg
            else:
                m_role = str(
                    msg.get("role") or ("user" if msg.get("is_user") else "assistant")
                ).strip()
                m_text = str(
                    msg.get("text")
                    if msg.get("text") is not None
                    else msg.get("content") or ""
                ).strip()
                by_role_text.setdefault((m_role, m_text), deque()).append(msg)

        active_path = dag.get_active_path()
        merged_messages: list[dict[str, Any]] = []
        for node in active_path:
            base_rec: dict[str, Any] = {}
            if node.turn_id in by_turn_id:
                base_rec = dict(by_turn_id[node.turn_id])
            else:
                fallback_queue = by_role_text.get((node.role, node.content.strip()))
                if fallback_queue:
                    base_rec = dict(fallback_queue.popleft())
            if (
                turn_records
                and node.turn_id in turn_records
                and isinstance(turn_records[node.turn_id], dict)
            ):
                base_rec.update(turn_records[node.turn_id])
            base_rec.update(
                {
                    "role": node.role,
                    "text": node.content,
                    "turn_id": node.turn_id,
                    "parent_turn_id": node.parent_turn_id,
                    "topic_id": node.topic_id,
                    "edited": bool(node.edited),
                }
            )
            merged_messages.append(base_rec)

        data["messages"] = merged_messages
        if isinstance(meta_overrides, dict):
            if meta_overrides.get("title") and (
                meta_overrides.get("force_title")
                or data.get("title")
                in (
                    None,
                    "",
                    "Conversation",
                    "New Conversation",
                )
            ):
                data["title"] = str(meta_overrides["title"])
            if meta_overrides.get("createdAt"):
                data["createdAt"] = str(meta_overrides["createdAt"])
            if meta_overrides.get("updatedAt"):
                data["updatedAt"] = str(meta_overrides["updatedAt"])
            else:
                data["updatedAt"] = ts_iso
            if "pinned" in meta_overrides:
                data["pinned"] = bool(meta_overrides["pinned"])
            if "titleEdited" in meta_overrides:
                data["titleEdited"] = bool(meta_overrides["titleEdited"])
            if "archived" in meta_overrides:
                is_archived = bool(meta_overrides["archived"])
                data["archived"] = is_archived
                if is_archived:
                    raw_at = meta_overrides.get("archivedAt")
                    data["archivedAt"] = (
                        str(raw_at)
                        if isinstance(raw_at, str) and raw_at.strip()
                        else (data.get("archivedAt") or ts_iso)
                    )
                else:
                    data["archivedAt"] = None
            elif "archivedAt" in meta_overrides:
                raw_at = meta_overrides.get("archivedAt")
                data["archivedAt"] = (
                    str(raw_at)
                    if data.get("archived")
                    and isinstance(raw_at, str)
                    and raw_at.strip()
                    else None
                )
            if "tags" in meta_overrides:
                data["tags"] = ChatJobManager._normalize_chat_tags(
                    meta_overrides["tags"]
                )
        else:
            data["updatedAt"] = ts_iso

        if (
            not data.get("titleEdited")
            and data.get("title") in ("Conversation", "New Conversation")
            and active_path
        ):
            first_user = next(
                (n.content for n in active_path if n.role == "user" and n.content),
                "",
            )
            if first_user:
                from . import system_service as _system_service

                data["title"] = _system_service._build_heuristic_chat_title(
                    first_user,
                    max_len=_system_service._TITLE_MAX_LEN,
                    default="Conversation",
                )
        return data

    def sync_flat_session_from_dag(
        self,
        session_id: str,
        dag: ConversationDAG,
        turn_records: dict[str, dict[str, Any]] | None = None,
        *,
        meta_overrides: dict[str, Any] | None = None,
        replace_existing_flat: bool = False,
        raise_on_error: bool = False,
    ) -> None:
        """Mirrors the DAG's active path to `{session_id}.json` while preserving rich message metadata."""
        try:
            clean_sid = self._validate_session_id(session_id)
            with self.get_session_lock(clean_sid):
                self.sessions_dir.mkdir(parents=True, exist_ok=True)
                base = self.sessions_dir.resolve()
                sess_file = (base / f"{clean_sid}.json").resolve()
                if not sess_file.is_relative_to(base):
                    return
                existing_data: dict[str, Any] | None = None
                if not replace_existing_flat and sess_file.is_file():
                    try:
                        parsed = json.loads(sess_file.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict):
                            existing_data = parsed
                    except Exception:
                        _log.debug(
                            "ChatJobManager.sync_flat_session_from_dag suppressed exception",
                            exc_info=True,
                        )

                data = self._build_flat_session_payload(
                    session_id,
                    dag,
                    existing_data=existing_data,
                    turn_records=turn_records,
                    meta_overrides=meta_overrides,
                )
                self._atomic_write_json(sess_file, data)
        except Exception as e:
            append_log(f"[SessionDisk] Error syncing flat session {session_id}: {e}")
            if raise_on_error:
                raise

    def compact_session(
        self,
        session_id: str,
        dag: ConversationDAG | None = None,
        *,
        turn_records: dict[str, dict[str, Any]] | None = None,
        meta_overrides: dict[str, Any] | None = None,
        replace_existing_flat: bool = False,
    ) -> bool:
        """Atomically compacts `{sid}_dag.json` and `{sid}.json`, removing WAL only after both succeed."""
        clean_sid = self._validate_session_id(session_id)
        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            base = self.sessions_dir.resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            flat_path = (base / f"{clean_sid}.json").resolve()
            wal_path = ConversationDAG.wal_path(base, clean_sid)

            cached = self._get_cached_entry_locked(clean_sid)
            if dag is None:
                if cached is not None:
                    dag = cached.dag
                else:
                    dag = self.load_or_migrate_session_dag(session_id)
                    cached = self._get_cached_entry_locked(clean_sid)

            merged_records: dict[str, dict[str, Any]] = (
                {}
                if replace_existing_flat
                else (dict(cached.flat_records) if cached is not None else {})
            )
            if turn_records:
                for tid, rec in turn_records.items():
                    if isinstance(rec, dict):
                        merged_records[str(tid)] = dict(rec)

            # 1. Atomically replace `{sid}_dag.json` without deleting WAL yet
            dag.save(self.sessions_dir, remove_wal=False)
            # 2. Atomically replace `{sid}.json`
            self.sync_flat_session_from_dag(
                session_id,
                dag,
                turn_records=merged_records if merged_records else None,
                meta_overrides=meta_overrides,
                replace_existing_flat=replace_existing_flat,
                raise_on_error=True,
            )
            # 3. Remove WAL only after both atomic snapshot replacements succeeded
            if wal_path.is_file():
                for attempt in range(4):
                    try:
                        wal_path.unlink(missing_ok=True)
                        break
                    except PermissionError:
                        if attempt == 3:
                            raise
                        time.sleep(0.02 * (attempt + 1))

            flat_meta = (
                dict(meta_overrides)
                if replace_existing_flat and isinstance(meta_overrides, dict)
                else (dict(cached.flat_meta) if cached is not None else {})
            )
            entry = _CachedSessionEntry(
                dag,
                dag_stat=self._stat_sig(dag_path),
                wal_stat=self._stat_sig(wal_path),
                flat_stat=self._stat_sig(flat_path),
                flat_meta=flat_meta,
                flat_records=merged_records,
                wal_entry_count=0,
                wal_byte_size=0,
            )
            self._store_cached_entry_locked(clean_sid, entry)
            return True

    def persist_session_mutation(
        self,
        session_id: str,
        dag: ConversationDAG,
        *,
        turn_records: dict[str, dict[str, Any]] | None = None,
        force_compact: bool = False,
        meta_overrides: dict[str, Any] | None = None,
        replace_existing_flat: bool = False,
    ) -> bool:
        """Persists a DAG mutation via O(1) WAL append, compacting when thresholds are reached.

        Returns True if compaction ran, False if appended to WAL only.
        """
        clean_sid = self._validate_session_id(session_id)
        with self.get_session_lock(clean_sid):
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            base = self.sessions_dir.resolve()
            dag_path = (base / f"{clean_sid}_dag.json").resolve()
            wal_path = ConversationDAG.wal_path(base, clean_sid)
            flat_path = (base / f"{clean_sid}.json").resolve()

            is_initial = (not dag_path.is_file()) and (not wal_path.is_file())
            if force_compact or is_initial:
                return self.compact_session(
                    session_id,
                    dag=dag,
                    turn_records=turn_records,
                    meta_overrides=meta_overrides,
                    replace_existing_flat=replace_existing_flat,
                )

            cached = self._get_cached_entry_locked(clean_sid)
            if cached is None:
                cached = _CachedSessionEntry(
                    dag,
                    dag_stat=self._stat_sig(dag_path),
                    wal_stat=self._stat_sig(wal_path),
                    flat_stat=self._stat_sig(flat_path),
                )
            else:
                cached.dag = dag

            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
            title_update: str | None = None
            if not cached.flat_meta.get("titleEdited") and cached.flat_meta.get(
                "title"
            ) in (
                None,
                "",
                "Conversation",
                "New Conversation",
            ):
                active_path = dag.get_active_path()
                first_user = next(
                    (n.content for n in active_path if n.role == "user" and n.content),
                    "",
                )
                if first_user:
                    from . import system_service as _system_service

                    title_update = _system_service._build_heuristic_chat_title(
                        first_user,
                        max_len=_system_service._TITLE_MAX_LEN,
                        default="Conversation",
                    )

            wal_file, written_bytes = dag.append_wal_delta(
                self.sessions_dir,
                flat_records=turn_records,
                title=title_update,
                updated_at=now_iso,
            )

            if turn_records:
                for tid, rec in turn_records.items():
                    if isinstance(rec, dict):
                        cached.flat_records[str(tid)] = dict(rec)
            cached.flat_meta["updatedAt"] = now_iso
            if title_update:
                cached.flat_meta["title"] = title_update
            cached.wal_entry_count += 1
            new_wal_stat = self._stat_sig(wal_file)
            cached.wal_stat = new_wal_stat
            cached.wal_byte_size = (
                new_wal_stat[1]
                if new_wal_stat is not None
                else (cached.wal_byte_size + written_bytes)
            )
            self._store_cached_entry_locked(clean_sid, cached)

            if cached.wal_entry_count >= max(
                1, int(self._wal_max_entries)
            ) or cached.wal_byte_size >= max(1, int(self._wal_max_bytes)):
                return self.compact_session(session_id, dag=dag)
            return False

    def _session_exists_on_disk(self, clean_sid: str) -> bool:
        base = self.sessions_dir.resolve()
        dag_path = (base / f"{clean_sid}_dag.json").resolve()
        flat_path = (base / f"{clean_sid}.json").resolve()
        wal_path = ConversationDAG.wal_path(base, clean_sid)
        return (
            (dag_path.is_relative_to(base) and dag_path.is_file())
            or (flat_path.is_relative_to(base) and flat_path.is_file())
            or (wal_path.is_relative_to(base) and wal_path.is_file())
        )

    def _allocate_unique_session_id(self, base_sid: str) -> str:
        clean_base = self._validate_session_id(base_sid)
        for idx in range(1, 1000):
            candidate = f"{clean_base}_copy_{idx}"
            if not self._session_exists_on_disk(candidate):
                return candidate
        return f"{clean_base}_{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _normalize_import_iso_ts(raw_val: Any, fallback_iso: str) -> str:
        if isinstance(raw_val, str) and raw_val.strip():
            return raw_val.strip()
        if isinstance(raw_val, (int, float)) and raw_val > 0:
            ts = float(raw_val)
            if ts > 1e12:
                ts = ts / 1000.0
            try:
                return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
            except (OverflowError, OSError, ValueError):
                return fallback_iso
        return fallback_iso

    @staticmethod
    def _extract_chatgpt_node_message(
        node_obj: Any,
    ) -> tuple[str, str, dict[str, Any]] | None:
        """Extracts (role, text, extra_record) from a ChatGPT mapping node, or None if skipped."""
        if not isinstance(node_obj, dict):
            return None
        msg = node_obj.get("message")
        if not isinstance(msg, dict):
            return None
        metadata = msg.get("metadata")
        if isinstance(metadata, dict) and metadata.get(
            "is_visually_hidden_from_conversation"
        ):
            return None
        author = msg.get("author")
        raw_role = (
            str(author.get("role") or "").strip().lower()
            if isinstance(author, dict)
            else str(msg.get("role") or "").strip().lower()
        )
        content = msg.get("content")
        text = ""
        if isinstance(content, dict):
            parts = content.get("parts")
            if isinstance(parts, list):
                collected: list[str] = []
                for part in parts:
                    if isinstance(part, str) and part.strip():
                        collected.append(part)
                    elif isinstance(part, dict):
                        p_text = part.get("text")
                        if isinstance(p_text, str) and p_text.strip():
                            collected.append(p_text)
                text = "\n".join(collected).strip()
            elif isinstance(content.get("text"), str):
                text = content["text"].strip()
            elif isinstance(content.get("result"), str):
                text = content["result"].strip()
        elif isinstance(content, str):
            text = content.strip()
        if not text:
            return None
        if raw_role in ("system", "tool") and not text:
            return None
        if raw_role == "system":
            # Skip ChatGPT system placeholder nodes from conversation turns
            return None
        role_norm = "user" if raw_role == "user" else "assistant"
        extra: dict[str, Any] = {}
        if msg.get("create_time") is not None:
            extra["timestamp"] = ChatJobManager._normalize_import_iso_ts(
                msg.get("create_time"), time.strftime("%Y-%m-%dT%H:%M:%SZ")
            )
        return role_norm, text, extra

    @staticmethod
    def _build_dag_from_tree_map(
        session_id: str,
        title: str,
        raw_nodes: dict[str, dict[str, Any]],
        current_node_id: str | None,
        *,
        mode: str,
    ) -> tuple[ConversationDAG, dict[str, dict[str, Any]]]:
        """Builds a ConversationDAG preserving parent-child branches from ChatGPT or Open WebUI trees."""
        valid_msgs: dict[str, tuple[str, str, dict[str, Any]]] = {}
        raw_parent: dict[str, str | None] = {}
        raw_children: dict[str, list[str]] = {}

        for nid, node in raw_nodes.items():
            if not isinstance(node, dict):
                continue
            sid_key = str(nid)
            if mode == "chatgpt":
                parent_id = node.get("parent")
                ch = node.get("children")
                extracted = ChatJobManager._extract_chatgpt_node_message(node)
            else:
                parent_id = node.get("parentId")
                ch = node.get("childrenIds")
                raw_role = str(node.get("role") or "").strip().lower()
                raw_content = node.get("content")
                text = (
                    raw_content.strip()
                    if isinstance(raw_content, str)
                    else str(raw_content or "").strip()
                )
                if not text or raw_role == "system":
                    extracted = None
                else:
                    role_norm = "user" if raw_role == "user" else "assistant"
                    extra: dict[str, Any] = {}
                    if node.get("timestamp") is not None:
                        extra["timestamp"] = ChatJobManager._normalize_import_iso_ts(
                            node.get("timestamp"), time.strftime("%Y-%m-%dT%H:%M:%SZ")
                        )
                    extracted = (role_norm, text, extra)
            raw_parent[sid_key] = str(parent_id) if parent_id is not None else None
            raw_children[sid_key] = (
                [str(c) for c in ch if c is not None] if isinstance(ch, list) else []
            )
            if extracted is not None:
                valid_msgs[sid_key] = extracted

        # Re-stitch valid nodes by skipping null/system placeholder ancestors
        def nearest_valid_ancestor(nid: str) -> str | None:
            seen_anc: set[str] = {nid}
            cur = raw_parent.get(nid)
            while cur and cur not in seen_anc:
                seen_anc.add(cur)
                if cur in valid_msgs:
                    return cur
                cur = raw_parent.get(cur)
            return None

        valid_parent: dict[str, str | None] = {}
        valid_children: dict[str, list[str]] = {nid: [] for nid in valid_msgs}
        roots: list[str] = []

        # Preserve order from raw_children traversal starting at raw roots
        ordered_raw: list[str] = []
        raw_roots = [
            nid
            for nid in raw_parent
            if not raw_parent.get(nid) or raw_parent.get(nid) not in raw_parent
        ]
        seen_order: set[str] = set()
        queue: deque = deque(raw_roots)
        while queue:
            cur = queue.popleft()
            if cur in seen_order:
                continue
            seen_order.add(cur)
            ordered_raw.append(cur)
            for child in raw_children.get(cur, ()):
                if child not in seen_order and child in raw_parent:
                    queue.append(child)
        for nid in raw_parent:
            if nid not in seen_order:
                ordered_raw.append(nid)

        for nid in ordered_raw:
            if nid not in valid_msgs:
                continue
            anc = nearest_valid_ancestor(nid)
            valid_parent[nid] = anc
            if anc is None:
                roots.append(nid)
            else:
                valid_children.setdefault(anc, []).append(nid)

        dag = ConversationDAG(session_id)
        turn_records: dict[str, dict[str, Any]] = {}
        if not valid_msgs:
            return dag, turn_records

        # Determine active leaf node
        active_leaf: str | None = None
        if current_node_id and str(current_node_id) in raw_parent:
            cur = str(current_node_id)
            seen_leaf: set[str] = set()
            while cur and cur not in seen_leaf:
                seen_leaf.add(cur)
                if cur in valid_msgs:
                    active_leaf = cur
                    break
                cur = raw_parent.get(cur)
        if active_leaf is None:
            # Pick deepest leaf from first root
            best_depth = -1
            stack: list[tuple[str, int]] = [(r, 0) for r in roots]
            visited_depth: set[str] = set()
            while stack:
                nid, depth = stack.pop()
                if nid in visited_depth:
                    continue
                visited_depth.add(nid)
                ch_list = valid_children.get(nid, [])
                if not ch_list and depth >= best_depth:
                    best_depth = depth
                    active_leaf = nid
                for child in ch_list:
                    stack.append((child, depth + 1))
            if active_leaf is None:
                active_leaf = next(iter(valid_msgs.keys()))

        # Build active path [root, ..., active_leaf]
        active_path: list[str] = []
        seen_ap: set[str] = set()
        cur_ap: str | None = active_leaf
        while cur_ap and cur_ap not in seen_ap and cur_ap in valid_msgs:
            seen_ap.add(cur_ap)
            active_path.append(cur_ap)
            cur_ap = valid_parent.get(cur_ap)
        active_path.reverse()
        active_path_set = set(active_path)

        main_label = (title or "Imported Chat").strip()[:120] or "Imported Chat"
        main_branch = dag.spawn_branch(label=main_label, activate=True)
        node_to_turn_id: dict[str, str] = {}

        prev_turn_id: str | None = None
        for nid in active_path:
            role, text, extra = valid_msgs[nid]
            turn = dag.append_turn(
                main_branch.topic_id,
                role,
                text,
                parent_turn_id=prev_turn_id,
            )
            node_to_turn_id[nid] = turn.turn_id
            if extra:
                turn_records[turn.turn_id] = dict(extra)
            prev_turn_id = turn.turn_id

        # Recursively add alternate branches as forked TopicBranches
        branch_counter = 1

        def populate_alt_subtree(
            start_nid: str,
            parent_dag_turn_id: str | None,
            visited_nodes: set[str],
        ) -> None:
            nonlocal branch_counter
            if start_nid in visited_nodes or start_nid not in valid_msgs:
                return
            branch_counter += 1
            first_role, first_text, _ = valid_msgs[start_nid]
            snippet = re.sub(r"\s+", " ", first_text).strip()[:36]
            alt_label = (
                f"Branch {branch_counter}: {snippet}"
                if snippet
                else f"Branch {branch_counter}"
            )
            if parent_dag_turn_id and parent_dag_turn_id in dag.turns:
                alt_branch = dag.fork_from_turn(
                    parent_dag_turn_id, label=alt_label, activate=False
                )
            else:
                alt_branch = dag.spawn_branch(label=alt_label, activate=False)

            cur_id: str | None = start_nid
            cur_parent_turn = parent_dag_turn_id
            while cur_id and cur_id not in visited_nodes and cur_id in valid_msgs:
                visited_nodes.add(cur_id)
                role, text, extra = valid_msgs[cur_id]
                t_node = dag.append_turn(
                    alt_branch.topic_id,
                    role,
                    text,
                    parent_turn_id=cur_parent_turn,
                )
                node_to_turn_id[cur_id] = t_node.turn_id
                if extra:
                    turn_records[t_node.turn_id] = dict(extra)
                cur_parent_turn = t_node.turn_id

                next_children = [
                    c for c in valid_children.get(cur_id, []) if c not in visited_nodes
                ]
                if not next_children:
                    break
                primary_next = next_children[0]
                for sibling_next in next_children[1:]:
                    populate_alt_subtree(sibling_next, cur_parent_turn, visited_nodes)
                cur_id = primary_next

        visited_all: set[str] = set(active_path_set)
        for nid in active_path:
            p_turn_id = node_to_turn_id.get(nid)
            for child_nid in valid_children.get(nid, []):
                if child_nid not in visited_all:
                    populate_alt_subtree(child_nid, p_turn_id, visited_all)

        for alt_root in roots:
            if alt_root not in visited_all:
                populate_alt_subtree(alt_root, None, visited_all)

        dag.switch_active_branch(main_branch.topic_id)
        return dag, turn_records

    def build_dag_from_import_item(
        self, session_id: str, item: dict[str, Any]
    ) -> tuple[ConversationDAG, dict[str, dict[str, Any]], dict[str, Any]]:
        """Converts an imported HUGUR, Open WebUI, or ChatGPT session payload into a ConversationDAG."""
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ")
        nested_chat = item.get("chat") if isinstance(item.get("chat"), dict) else {}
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
        turn_records: dict[str, dict[str, Any]] = {}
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

        from . import system_service as _system_service

        suffix = " (Split)" if clean_turn_id is not None else " (Copy)"
        if isinstance(title, str) and title.strip():
            new_title = title.strip()[: _system_service._TITLE_MAX_LEN]
        else:
            max_base = max(1, _system_service._TITLE_MAX_LEN - len(suffix))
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
            return updated, cancelled_jobs

    def archive_all_sessions(self, *, now_iso: str | None = None) -> tuple[int, int]:
        """Archives every non-archived session on disk, cancelling active jobs first."""
        ts_iso = now_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ")
        archived_count = 0
        cancelled_total = 0
        for sid in self._list_session_ids_on_disk():
            try:
                loaded = self.load_flat_session(sid)
                if not isinstance(loaded, dict) or bool(loaded.get("archived", False)):
                    continue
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
        for sid in self._list_session_ids_on_disk():
            try:
                loaded = self.load_flat_session(sid)
                if not isinstance(loaded, dict) or not bool(
                    loaded.get("archived", False)
                ):
                    continue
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
                            from . import system_service as _system_service

                            raw_u = user_record.get("text", "")
                            data["title"] = _system_service._build_heuristic_chat_title(
                                raw_u,
                                max_len=_system_service._TITLE_MAX_LEN,
                                default="Conversation",
                            )
                        self._atomic_write_json(sess_file, data)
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
                    from . import system_service as _system_service

                    resolved_title = _system_service._build_heuristic_chat_title(
                        first_user_txt,
                        max_len=_system_service._TITLE_MAX_LEN,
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
        from . import system_service as _system_service

        clean_sid = self._validate_session_id(session_id)
        sanitized = _system_service._sanitize_generated_title(
            new_title, max_len=_system_service._TITLE_MAX_LEN
        )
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

            if dag_path.exists():
                dag = (
                    cached.dag
                    if cached is not None
                    else ConversationDAG.load(self.sessions_dir, clean_sid)
                )
                if dag is not None:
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


_chat_job_manager = _LazySingletonProxy(lambda: ChatJobManager())
_agent_executor = _LazySingletonProxy(
    lambda: _create_thread_pool(max_workers=4, thread_name_prefix="pai_agent_worker")
)
