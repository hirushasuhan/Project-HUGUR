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

from .chat_jobs_sessions import _CachedSessionEntry, _ChatJobSessionMixin
from .events import (
    _bridge_event_bus,
)
from .lazy import (
    ConversationDAG,
    _atomic_io_mod,
    _create_thread_pool,
    _LazySingletonProxy,
    append_log,
    ephemeral_policy,
)
from .logging_store import _log
from .title_utils import (
    _TITLE_MAX_LEN,
    _build_heuristic_chat_title,
)


class ChatJobManager(_ChatJobSessionMixin):
    """Manages asynchronous background chat queries, live SSE streams, and session persistence.
    Allows long-running thinking, web grounding, model council, and inference
    to execute uninterrupted in the background even if the UI window is closed to tray.
    """

    _SESSION_INDEX_FILENAME = ".sessions_index.json"
    _SESSION_INDEX_VERSION = 1
    DEFAULT_SESSIONS_LIMIT = 200
    MAX_SESSIONS_LIMIT = 500
    _PUBLIC_SUMMARY_FIELDS: tuple[str, ...] = (
        "id",
        "title",
        "createdAt",
        "updatedAt",
        "archived",
        "archivedAt",
        "tags",
        "pinned",
        "titleEdited",
        "messageCount",
    )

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
        self._session_index_lock = threading.Lock()
        self._session_index_dir: Path | None = None
        self._session_index: dict[str, dict[str, Any]] | None = None
        self._session_index_fast: dict[
            str,
            tuple[
                tuple[int, int, int] | None,
                tuple[int, int, int] | None,
                dict[str, Any],
            ],
        ] = {}
        self._session_index_stat: tuple[int, int, int] | None = None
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

    @staticmethod
    def _stat_sig_to_list(sig: tuple[int, int, int] | None) -> list[int] | None:
        if sig is None:
            return None
        return [int(sig[0]), int(sig[1]), int(sig[2])]

    @staticmethod
    def _list_to_stat_sig(raw: Any) -> tuple[int, int, int] | None:
        if (
            isinstance(raw, (list, tuple))
            and len(raw) == 3
            and all(isinstance(v, int) and not isinstance(v, bool) for v in raw)
        ):
            return (int(raw[0]), int(raw[1]), int(raw[2]))
        return None

    @classmethod
    def _session_index_path(cls, base: Path) -> Path:
        return (base / cls._SESSION_INDEX_FILENAME).resolve()

    @classmethod
    def _extract_session_summary(
        cls,
        sid: str,
        data: dict[str, Any],
        *,
        message_count: int | None = None,
    ) -> dict[str, Any]:
        """Extracts canonical lightweight metadata summary from a flat session payload."""
        raw_id = data.get("id")
        sid_out = (
            str(raw_id).strip() if isinstance(raw_id, str) and raw_id.strip() else sid
        )
        raw_title = data.get("title")
        title_out = (
            str(raw_title).strip()
            if isinstance(raw_title, str) and raw_title.strip()
            else "Conversation"
        )
        raw_created = data.get("createdAt")
        created_out = str(raw_created) if isinstance(raw_created, str) else ""
        raw_updated = data.get("updatedAt")
        updated_out = str(raw_updated) if isinstance(raw_updated, str) else created_out
        is_arch = bool(data.get("archived", False))
        raw_arch_at = data.get("archivedAt")
        arch_at_out = (
            str(raw_arch_at)
            if is_arch and isinstance(raw_arch_at, str) and raw_arch_at.strip()
            else None
        )
        tags_out = cls._normalize_chat_tags(data.get("tags"))
        pinned_out = bool(data.get("pinned", False))
        title_edited_out = bool(data.get("titleEdited", False))
        if message_count is not None:
            msg_count = max(0, int(message_count))
        elif isinstance(data.get("messages"), list):
            msg_count = len(data["messages"])
        else:
            raw_mc = data.get("messageCount")
            msg_count = (
                max(0, int(raw_mc))
                if isinstance(raw_mc, int) and not isinstance(raw_mc, bool)
                else 0
            )
        return {
            "id": sid_out,
            "title": title_out,
            "createdAt": created_out,
            "updatedAt": updated_out,
            "archived": is_arch,
            "archivedAt": arch_at_out,
            "tags": tags_out,
            "pinned": pinned_out,
            "titleEdited": title_edited_out,
            "messageCount": msg_count,
        }

    @classmethod
    def _make_index_record(
        cls,
        summary: dict[str, Any],
        flat_stat: tuple[int, int, int] | None,
        wal_stat: tuple[int, int, int] | None,
    ) -> dict[str, Any]:
        rec = dict(summary)
        rec["flat_stat"] = cls._stat_sig_to_list(flat_stat)
        rec["wal_stat"] = cls._stat_sig_to_list(wal_stat)
        return rec

    @classmethod
    def _project_public_summary(cls, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(record.get("id") or ""),
            "title": str(record.get("title") or "Conversation"),
            "createdAt": str(record.get("createdAt") or ""),
            "updatedAt": str(record.get("updatedAt") or ""),
            "archived": bool(record.get("archived", False)),
            "archivedAt": (
                str(record["archivedAt"])
                if bool(record.get("archived", False))
                and isinstance(record.get("archivedAt"), str)
                and str(record["archivedAt"]).strip()
                else None
            ),
            "tags": list(record.get("tags") or []),
            "pinned": bool(record.get("pinned", False)),
            "titleEdited": bool(record.get("titleEdited", False)),
            "messageCount": max(0, int(record.get("messageCount") or 0)),
        }

    @classmethod
    def _is_valid_index_record(cls, rec: Any) -> bool:
        if not isinstance(rec, dict):
            return False
        for key in ("id", "title", "createdAt", "updatedAt"):
            if not isinstance(rec.get(key), str):
                return False
        if not isinstance(rec.get("archived"), bool):
            return False
        if rec.get("archivedAt") is not None and not isinstance(
            rec.get("archivedAt"), str
        ):
            return False
        if not isinstance(rec.get("tags"), list):
            return False
        if not isinstance(rec.get("pinned"), bool):
            return False
        if not isinstance(rec.get("titleEdited"), bool):
            return False
        mc = rec.get("messageCount")
        if not isinstance(mc, int) or isinstance(mc, bool) or mc < 0:
            return False
        for stat_key in ("flat_stat", "wal_stat"):
            val = rec.get(stat_key)
            if val is not None and cls._list_to_stat_sig(val) is None:
                return False
        return True

    def _load_index_locked(self, base: Path) -> tuple[dict[str, dict[str, Any]], bool]:
        """Loads or returns cached metadata index; caller must hold `_session_index_lock`.

        Returns `(entries_by_sid, needs_rewrite)` where `needs_rewrite` is True if the
        on-disk index file was missing, unreadable, corrupt, or had invalid entries.
        """
        index_path = self._session_index_path(base)
        disk_stat = self._stat_sig(index_path)
        if (
            self._session_index is not None
            and self._session_index_dir == base
            and disk_stat is not None
            and self._session_index_stat == disk_stat
        ):
            return self._session_index, False

        entries: dict[str, dict[str, Any]] = {}
        needs_rewrite = False
        if disk_stat is None:
            needs_rewrite = True
        else:
            try:
                raw = json.loads(index_path.read_text(encoding="utf-8"))
                if (
                    isinstance(raw, dict)
                    and raw.get("version") == self._SESSION_INDEX_VERSION
                    and isinstance(raw.get("sessions"), dict)
                ):
                    for sid_key, rec in raw["sessions"].items():
                        if (
                            isinstance(sid_key, str)
                            and sid_key
                            and self._is_valid_index_record(rec)
                        ):
                            entries[sid_key] = dict(rec)
                        else:
                            needs_rewrite = True
                else:
                    needs_rewrite = True
            except Exception:
                _log.debug(
                    "ChatJobManager._load_index_locked failed to parse index; scheduling rebuild",
                    exc_info=True,
                )
                entries = {}
                needs_rewrite = True

        self._session_index_dir = base
        self._session_index = entries
        self._session_index_fast = {
            sid_key: (
                self._list_to_stat_sig(rec.get("flat_stat")),
                self._list_to_stat_sig(rec.get("wal_stat")),
                self._project_public_summary(rec),
            )
            for sid_key, rec in entries.items()
        }
        self._session_index_stat = None if needs_rewrite else disk_stat
        return entries, needs_rewrite

    def _save_index_locked(
        self, base: Path, entries: dict[str, dict[str, Any]]
    ) -> None:
        """Atomically persists the session metadata index; caller must hold `_session_index_lock`."""
        index_path = self._session_index_path(base)
        if not index_path.is_relative_to(base):
            return
        try:
            base.mkdir(parents=True, exist_ok=True)
            payload: dict[str, Any] = {
                "version": self._SESSION_INDEX_VERSION,
                "sessions": entries,
            }
            self._atomic_write_json(index_path, payload)
            self._session_index_dir = base
            self._session_index = entries
            self._session_index_fast = {
                sid_key: (
                    self._list_to_stat_sig(rec.get("flat_stat")),
                    self._list_to_stat_sig(rec.get("wal_stat")),
                    self._project_public_summary(rec),
                )
                for sid_key, rec in entries.items()
            }
            self._session_index_stat = self._stat_sig(index_path)
        except Exception:
            _log.debug(
                "ChatJobManager._save_index_locked failed to write session index",
                exc_info=True,
            )

    def _upsert_session_index_entry(
        self,
        clean_sid: str,
        payload: dict[str, Any] | None = None,
        *,
        summary_overrides: dict[str, Any] | None = None,
        message_count: int | None = None,
    ) -> None:
        """Updates one session's metadata entry in `.sessions_index.json` atomically.

        Lock order: callers may hold `get_session_lock(clean_sid)` before calling this
        method; this method acquires `_session_index_lock` and never acquires per-session locks.
        """
        base = self.sessions_dir.resolve()
        flat_path = (base / f"{clean_sid}.json").resolve()
        wal_path = (base / f"{clean_sid}_dag.wal.jsonl").resolve()
        if not flat_path.is_relative_to(base) or not wal_path.is_relative_to(base):
            return
        flat_stat = self._stat_sig(flat_path)
        wal_stat = self._stat_sig(wal_path)
        if flat_stat is None and wal_stat is None:
            self.remove_session_from_index(clean_sid)
            return

        with self._session_index_lock:
            entries, _ = self._load_index_locked(base)
            if payload is not None:
                summary = self._extract_session_summary(
                    clean_sid, payload, message_count=message_count
                )
            else:
                existing = entries.get(clean_sid)
                if existing is None:
                    # Leave absent so next read reconciles full metadata from disk
                    return
                merged = self._project_public_summary(existing)
                if summary_overrides:
                    if summary_overrides.get("title"):
                        merged["title"] = (
                            str(summary_overrides["title"]).strip() or merged["title"]
                        )
                    if summary_overrides.get("createdAt"):
                        merged["createdAt"] = str(summary_overrides["createdAt"])
                    if summary_overrides.get("updatedAt"):
                        merged["updatedAt"] = str(summary_overrides["updatedAt"])
                    if "archived" in summary_overrides:
                        merged["archived"] = bool(summary_overrides["archived"])
                        if not merged["archived"]:
                            merged["archivedAt"] = None
                    if "archivedAt" in summary_overrides:
                        raw_at = summary_overrides["archivedAt"]
                        merged["archivedAt"] = (
                            str(raw_at)
                            if merged["archived"]
                            and isinstance(raw_at, str)
                            and raw_at.strip()
                            else None
                        )
                    if "tags" in summary_overrides:
                        merged["tags"] = self._normalize_chat_tags(
                            summary_overrides["tags"]
                        )
                    if "pinned" in summary_overrides:
                        merged["pinned"] = bool(summary_overrides["pinned"])
                    if "titleEdited" in summary_overrides:
                        merged["titleEdited"] = bool(summary_overrides["titleEdited"])
                if message_count is not None:
                    merged["messageCount"] = max(0, int(message_count))
                summary = merged
            entries[clean_sid] = self._make_index_record(summary, flat_stat, wal_stat)
            self._save_index_locked(base, entries)

    def remove_session_from_index(self, session_id: str) -> None:
        """Removes a session entry from `.sessions_index.json` atomically."""
        try:
            clean_sid = self._validate_session_id(session_id)
        except ValueError:
            return
        base = self.sessions_dir.resolve()
        with self._session_index_lock:
            entries, needs_rewrite = self._load_index_locked(base)
            removed = entries.pop(clean_sid, None) is not None
            if removed or (needs_rewrite and base.is_dir()):
                self._save_index_locked(base, entries)

    def _scan_session_disk_stats(
        self, base: Path
    ) -> dict[
        str,
        tuple[tuple[int, int, int] | None, tuple[int, int, int] | None, int],
    ]:
        """Scans `base` for session flat JSON and WAL files, returning stat signatures and sort mtime_ns."""
        if not base.is_dir():
            return {}
        flat_stats: dict[str, tuple[int, int, int]] = {}
        wal_stats: dict[str, tuple[int, int, int]] = {}
        try:
            with os.scandir(base) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    if name.endswith(".json"):
                        if name.endswith("_dag.json"):
                            continue
                        sid = name[: -len(".json")]
                        if not sid:
                            continue
                        try:
                            st = entry.stat()
                            flat_stats[sid] = (st.st_mtime_ns, st.st_size, st.st_ino)
                        except OSError:
                            _log.debug(
                                "ChatJobManager._scan_session_disk_stats flat stat failed",
                                exc_info=True,
                            )
                    elif name.endswith("_dag.wal.jsonl"):
                        sid = name[: -len("_dag.wal.jsonl")]
                        if not sid:
                            continue
                        try:
                            st = entry.stat()
                            wal_stats[sid] = (st.st_mtime_ns, st.st_size, st.st_ino)
                        except OSError:
                            _log.debug(
                                "ChatJobManager._scan_session_disk_stats WAL stat failed",
                                exc_info=True,
                            )
        except OSError:
            _log.debug(
                "ChatJobManager._scan_session_disk_stats scandir failed",
                exc_info=True,
            )
            return {}

        all_sids = set(flat_stats.keys()) | set(wal_stats.keys())
        result: dict[
            str,
            tuple[tuple[int, int, int] | None, tuple[int, int, int] | None, int],
        ] = {}
        for sid in all_sids:
            f_sig = flat_stats.get(sid)
            w_sig = wal_stats.get(sid)
            sort_ns = max(
                f_sig[0] if f_sig is not None else -1,
                w_sig[0] if w_sig is not None else -1,
            )
            result[sid] = (f_sig, w_sig, sort_ns)
        return result

    def list_session_summaries(
        self,
        *,
        status: str = "active",
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[tuple[str, dict[str, Any]]], int]:
        """Returns reconciled, filtered, sorted, paginated `(sid, summary)` tuples and total count.

        When the index is warm and all disk stat signatures match, this performs zero
        `load_flat_session` calls and reads zero session message bodies.
        """
        base = self.sessions_dir.resolve()
        disk_stats = self._scan_session_disk_stats(base)

        with self._session_index_lock:
            entries, needs_rewrite = self._load_index_locked(base)
            fast = self._session_index_fast
            stale_sids: list[str] = []
            for sid, (f_sig, w_sig, _sort_ns) in disk_stats.items():
                cached_fast = fast.get(sid)
                if (
                    cached_fast is None
                    or cached_fast[0] != f_sig
                    or cached_fast[1] != w_sig
                ):
                    stale_sids.append(sid)
            orphaned_sids = [sid for sid in entries if sid not in disk_stats]

            if not stale_sids and not orphaned_sids:
                if needs_rewrite and base.is_dir():
                    self._save_index_locked(base, entries)
                    fast = self._session_index_fast
                reconciled: dict[str, dict[str, Any]] = {
                    sid: fast[sid][2] for sid in disk_stats if sid in fast
                }
            else:
                reconciled = {}

        if stale_sids or orphaned_sids:
            # Refresh stale/missing sessions OUTSIDE `_session_index_lock` to preserve
            # lock ordering (`get_session_lock(sid)` -> `_session_index_lock`).
            refreshed: dict[str, dict[str, Any]] = {}
            failed_sids: set[str] = set()
            for sid in stale_sids:
                try:
                    loaded = self.load_flat_session(sid)
                    if isinstance(loaded, dict):
                        f_sig_now = self._stat_sig((base / f"{sid}.json").resolve())
                        w_sig_now = self._stat_sig(
                            (base / f"{sid}_dag.wal.jsonl").resolve()
                        )
                        summary = self._extract_session_summary(sid, loaded)
                        refreshed[sid] = self._make_index_record(
                            summary, f_sig_now, w_sig_now
                        )
                    else:
                        failed_sids.add(sid)
                except Exception:
                    failed_sids.add(sid)
                    _log.debug(
                        "ChatJobManager.list_session_summaries refresh failed for %s",
                        sid,
                        exc_info=True,
                    )

            with self._session_index_lock:
                entries, _ = self._load_index_locked(base)
                for sid in orphaned_sids:
                    if sid not in disk_stats:
                        entries.pop(sid, None)
                for sid in failed_sids:
                    entries.pop(sid, None)
                for sid, rec in refreshed.items():
                    entries[sid] = rec
                if base.is_dir():
                    self._save_index_locked(base, entries)
                reconciled = {
                    sid: self._project_public_summary(entries[sid])
                    for sid in disk_stats
                    if sid in entries
                }

        filtered: list[tuple[int, str, dict[str, Any]]] = []
        for sid, summary in reconciled.items():
            is_arch = bool(summary.get("archived", False))
            if status == "active" and is_arch:
                continue
            if status == "archived" and not is_arch:
                continue
            sort_ns = disk_stats[sid][2]
            filtered.append((sort_ns, sid, summary))

        filtered.sort(key=lambda item: item[0], reverse=True)
        total = len(filtered)
        start = max(0, int(offset))
        if limit is None:
            sliced = filtered[start:]
        else:
            end = start + max(0, int(limit))
            sliced = filtered[start:end]
        return [(sid, summary) for _sort_ns, sid, summary in sliced], total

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
                data["title"] = _build_heuristic_chat_title(
                    first_user,
                    max_len=_TITLE_MAX_LEN,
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
        update_index: bool = True,
    ) -> dict[str, Any] | None:
        """Mirrors the DAG's active path to `{session_id}.json` while preserving rich message metadata."""
        try:
            clean_sid = self._validate_session_id(session_id)
            with self.get_session_lock(clean_sid):
                self.sessions_dir.mkdir(parents=True, exist_ok=True)
                base = self.sessions_dir.resolve()
                sess_file = (base / f"{clean_sid}.json").resolve()
                if not sess_file.is_relative_to(base):
                    return None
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
                if update_index:
                    self._upsert_session_index_entry(clean_sid, data)
                return data
        except Exception as e:
            append_log(f"[SessionDisk] Error syncing flat session {session_id}: {e}")
            if raise_on_error:
                raise
            return None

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
            flat_payload = self.sync_flat_session_from_dag(
                session_id,
                dag,
                turn_records=merged_records if merged_records else None,
                meta_overrides=meta_overrides,
                replace_existing_flat=replace_existing_flat,
                raise_on_error=True,
                update_index=False,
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

            if isinstance(flat_payload, dict):
                self._upsert_session_index_entry(clean_sid, flat_payload)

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
                    title_update = _build_heuristic_chat_title(
                        first_user,
                        max_len=_TITLE_MAX_LEN,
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

            wal_summary_overrides: dict[str, Any] = {"updatedAt": now_iso}
            if title_update:
                wal_summary_overrides["title"] = title_update
            self._upsert_session_index_entry(
                clean_sid,
                summary_overrides=wal_summary_overrides,
                message_count=len(dag.get_active_path()),
            )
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


_chat_job_manager = _LazySingletonProxy(ChatJobManager)
_agent_executor = _LazySingletonProxy(
    lambda: _create_thread_pool(max_workers=4, thread_name_prefix="pai_agent_worker")
)
