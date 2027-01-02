"""Internal persistence submodule for research.conversation_dag."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research import ingest
from research._conversation_dag_pkg.core import _ConversationDAGCoreMixin
from research._conversation_dag_pkg.models import (
    _DAG_LOCK,
    MAX_WAL_REPLAY_BYTES,
    ChatTurnNode,
    TopicBranch,
    _RecordMap,
    _TrackedList,
)
from research.atomic_io import atomic_write_text


class _ConversationDAGPersistenceMixin(_ConversationDAGCoreMixin):
    """Serialization, WAL, and disk persistence mixin for ConversationDAG."""

    @classmethod
    def from_legacy_messages(
        cls,
        session_id: str,
        messages: Sequence[dict[str, Any]],
        title: str = "",
    ) -> Any:
        """Lazily migrates a legacy flat session message list into a ConversationDAG."""
        dag = cls(session_id=session_id)
        if not messages:
            return dag
        first_user_text = ""
        for item in messages:
            if isinstance(item, dict):
                role = str(
                    item.get("role") or ("user" if item.get("is_user") else "assistant")
                ).lower()
                txt = str(item.get("content") or item.get("text") or "").strip()
                if role == "user" and txt:
                    first_user_text = txt
                    break
        raw_label = (title or "").strip()
        if raw_label in ("", "Conversation", "New Conversation"):
            raw_label = first_user_text[:60] or "Main Conversation"
        try:
            branch = dag.spawn_branch(label=raw_label)
        except ValueError:
            branch = dag.spawn_branch(label="Main Conversation")

        for item in messages:
            if not isinstance(item, dict):
                continue
            role = str(
                item.get("role") or ("user" if item.get("is_user") else "assistant")
            ).lower()
            if role not in ("user", "assistant"):
                continue
            txt = str(item.get("content") or item.get("text") or "").strip()
            if not txt:
                continue
            try:
                dag.append_turn(branch.topic_id, role, txt)
            except ValueError:
                # Skip secret-bearing legacy turns fail-closed (T48)
                continue
        return dag

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 2,
            "session_id": self.session_id,
            "active_topic_id": self.active_topic_id,
            "branches": {tid: b.to_dict() for tid, b in self.branches.items()},
            "turns": {tid: t.to_dict() for tid, t in self.turns.items()},
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any], session_id: str = "default") -> Any:
        dag = cls(session_id=str(payload.get("session_id") or session_id))
        dag.active_topic_id = payload.get("active_topic_id")
        max_ts = 0.0
        for tid, raw_b in (payload.get("branches") or {}).items():
            if isinstance(raw_b, dict):
                turn_ids = list(raw_b.get("turn_ids") or [])
                active_leaf = raw_b.get("active_leaf_turn_id") or (
                    turn_ids[-1] if turn_ids else None
                )
                sel_children = raw_b.get("selected_children")
                last_active = float(raw_b.get("last_active_at") or 0.0)
                if last_active > max_ts:
                    max_ts = last_active
                dag.branches[tid] = TopicBranch(
                    topic_id=str(raw_b.get("topic_id") or tid),
                    label=str(raw_b.get("label") or "Topic"),
                    status=str(raw_b.get("status") or "dormant"),
                    parent_topic_id=raw_b.get("parent_topic_id"),
                    domain=str(raw_b.get("domain") or "general_knowledge"),
                    centroid_terms=list(raw_b.get("centroid_terms") or []),
                    turn_ids=turn_ids,
                    branch_summary=str(raw_b.get("branch_summary") or ""),
                    uses_workspace=bool(raw_b.get("uses_workspace", False)),
                    last_active_at=last_active,
                    root_turn_id=raw_b.get("root_turn_id"),
                    active_leaf_turn_id=active_leaf,
                    selected_children=dict(sel_children)
                    if isinstance(sel_children, dict)
                    else {},
                )
        for tid, raw_t in (payload.get("turns") or {}).items():
            if isinstance(raw_t, dict):
                created_at = float(raw_t.get("created_at") or 0.0)
                updated_at = (
                    float(raw_t["updated_at"])
                    if raw_t.get("updated_at") is not None
                    else None
                )
                if created_at > max_ts:
                    max_ts = created_at
                if updated_at is not None and updated_at > max_ts:
                    max_ts = updated_at
                node = ChatTurnNode(
                    turn_id=str(raw_t.get("turn_id") or tid),
                    parent_turn_id=raw_t.get("parent_turn_id"),
                    topic_id=str(raw_t.get("topic_id") or ""),
                    role=str(raw_t.get("role") or "user"),
                    content=str(raw_t.get("content") or ""),
                    distilled_conclusion=str(raw_t.get("distilled_conclusion") or ""),
                    key_entities=list(raw_t.get("key_entities") or []),
                    touched_files=list(raw_t.get("touched_files") or []),
                    created_at=created_at,
                    updated_at=updated_at,
                    edited=bool(raw_t.get("edited", False)),
                    model=str(raw_t.get("model") or ""),
                    compare_group_id=str(raw_t.get("compare_group_id") or ""),
                    compare_telemetry=dict(raw_t["compare_telemetry"])
                    if isinstance(raw_t.get("compare_telemetry"), dict)
                    else None,
                )
                dag.turns[tid] = node
                dag._index_turn(tid, node.parent_turn_id)
        dag._last_timestamp = max_ts
        if dag.active_topic_id not in dag.branches and dag.branches:
            dag.active_topic_id = next(iter(dag.branches))
        for b in dag.branches.values():
            dag._sync_branch_path(b)
        return dag

    @staticmethod
    def _clean_session_id(session_id: str) -> str:
        return (
            re.sub(r"[^a-zA-Z0-9_\-]", "_", (session_id or "default").strip())
            or "default"
        )

    @classmethod
    def wal_path(cls, sessions_dir: Path, session_id: str) -> Path:
        clean_sid = cls._clean_session_id(session_id)
        raw_sessions_dir = Path(sessions_dir)
        if ingest._is_symlink_or_reparse(str(raw_sessions_dir)):
            raise ValueError("Unsafe DAG WAL session path rejected.")
        base = raw_sessions_dir.resolve()
        raw_target = base / f"{clean_sid}_dag.wal.jsonl"
        if ingest._is_symlink_or_reparse(str(raw_target)):
            raise ValueError("Unsafe DAG WAL session path rejected.")
        target = raw_target.resolve()
        if not target.is_relative_to(base):
            raise ValueError("Unsafe DAG WAL session path rejected.")
        return target

    def _collect_and_screen_dirty_records(
        self, *, allow_branch_patches: bool = False
    ) -> tuple[
        list[tuple[str, str, str]],
        list[tuple[str, str]],
        list[tuple[str, str, str]],
    ]:
        """Screens metadata plus dirty/unverified branches and turns fail-closed (T48).

        Returns `(staged_full_branches, staged_branch_patches, staged_turns)` without
        mutating clean flags so failures remain strictly fail-closed.
        """
        meta_json = self._serialize_compact(
            {"session_id": self.session_id, "active_topic_id": self.active_topic_id}
        )
        meta_hit = ingest.scan_secret_content(meta_json)
        if meta_hit:
            raise ValueError(f"Blocked secret-bearing DAG write ({meta_hit}).")

        staged_branches: list[tuple[str, str, str]] = []
        staged_branch_patches: list[tuple[str, str]] = []
        for tid in list(self._dirty_branch_ids):
            branch = self.branches.get(tid)
            if branch is None:
                continue
            if allow_branch_patches and branch.__dict__.get(
                "_wal_base_persisted", False
            ):
                patch_dict = {
                    "topic_id": branch.topic_id,
                    "label": branch.label,
                    "status": branch.status,
                    "parent_topic_id": branch.parent_topic_id,
                    "domain": branch.domain,
                    "centroid_terms": list(branch.centroid_terms),
                    "branch_summary": branch.branch_summary,
                    "uses_workspace": branch.uses_workspace,
                    "last_active_at": branch.last_active_at,
                    "root_turn_id": branch.root_turn_id,
                    "active_leaf_turn_id": branch.active_leaf_turn_id,
                    "append_turn_ids": list(
                        branch.__dict__.get("_wal_appended_turn_ids") or ()
                    ),
                    "put_selected_children": dict(
                        branch.__dict__.get("_wal_put_selected_children") or {}
                    ),
                }
                p_json = self._serialize_compact(patch_dict)
                secret_hit = ingest.scan_secret_content(p_json)
                if secret_hit:
                    raise ValueError(
                        f"Blocked secret-bearing DAG write ({secret_hit})."
                    )
                staged_branch_patches.append((tid, p_json))
                continue

            b_json = self._serialize_compact(branch.to_dict())
            b_digest = self._record_digest(b_json)
            if self._verified_branch_digests.get(
                tid
            ) != b_digest or branch.__dict__.get("_dirty", True):
                secret_hit = ingest.scan_secret_content(b_json)
                if secret_hit:
                    raise ValueError(
                        f"Blocked secret-bearing DAG write ({secret_hit})."
                    )
            staged_branches.append((tid, b_json, b_digest))

        staged_turns: list[tuple[str, str, str]] = []
        for tid in list(self._dirty_turn_ids):
            turn = self.turns.get(tid)
            if turn is None:
                continue
            t_json = self._serialize_compact(turn.to_dict())
            t_digest = self._record_digest(t_json)
            if self._verified_turn_digests.get(tid) != t_digest or turn.__dict__.get(
                "_dirty", True
            ):
                secret_hit = ingest.scan_secret_content(t_json)
                if secret_hit:
                    raise ValueError(
                        f"Blocked secret-bearing DAG write ({secret_hit})."
                    )
            staged_turns.append((tid, t_json, t_digest))

        return staged_branches, staged_branch_patches, staged_turns

    def _commit_staged_clean(
        self,
        staged_branches: Sequence[tuple[str, str, str]],
        staged_turns: Sequence[tuple[str, str, str]],
        staged_branch_patches: Sequence[tuple[str, str]] = (),
    ) -> None:
        for tid, b_json, b_digest in staged_branches:
            branch = self.branches.get(tid)
            if branch is not None:
                branch._mark_clean(b_json, b_digest, wal_base_persisted=True)
            self._verified_branch_digests[tid] = b_digest
            self._verified_branch_ids.add(tid)
            self._dirty_branch_ids.discard(tid)
        for tid, _p_json in staged_branch_patches:
            branch = self.branches.get(tid)
            if branch is not None:
                branch._mark_clean(None, None, wal_base_persisted=True)
            self._verified_branch_ids.add(tid)
            self._dirty_branch_ids.discard(tid)
        for tid, t_json, t_digest in staged_turns:
            turn = self.turns.get(tid)
            if turn is not None:
                turn._mark_clean(t_json, t_digest)
            self._verified_turn_digests[tid] = t_digest
            self._verified_turn_ids.add(tid)
            self._dirty_turn_ids.discard(tid)
        self._deleted_branch_ids.clear()
        self._deleted_turn_ids.clear()
        self._meta_dirty = False

    def append_wal_delta(
        self,
        sessions_dir: Path,
        *,
        flat_records: dict[str, dict[str, Any]] | None = None,
        title: str | None = None,
        updated_at: str | None = None,
    ) -> tuple[Path, int]:
        """Appends one secret-screened O(1) JSONL delta entry to `{session_id}_dag.wal.jsonl`."""
        raw_sessions_dir = Path(sessions_dir)
        if ingest._is_symlink_or_reparse(str(raw_sessions_dir)):
            raise ValueError("Unsafe DAG WAL session path rejected.")
        base = raw_sessions_dir.resolve()
        raw_wal = base / f"{self.session_id}_dag.wal.jsonl"
        if ingest._is_symlink_or_reparse(str(raw_wal)):
            raise ValueError("Unsafe DAG WAL session path rejected.")
        wal = raw_wal.resolve()
        if not wal.is_relative_to(base):
            raise ValueError("Unsafe DAG WAL session path rejected.")

        (
            staged_branches,
            staged_branch_patches,
            staged_turns,
        ) = self._collect_and_screen_dirty_records(allow_branch_patches=True)

        parts: list[str] = [
            f'"v":1,"session_id":{json.dumps(self.session_id, ensure_ascii=False)}',
            f'"active_topic_id":{json.dumps(self.active_topic_id, ensure_ascii=False)}',
        ]
        if staged_branches:
            b_str = ",".join(
                f"{json.dumps(tid, ensure_ascii=False)}:{b_json}"
                for tid, b_json, _ in staged_branches
            )
            parts.append(f'"branches":{{{b_str}}}')
        if staged_branch_patches:
            bp_str = ",".join(
                f"{json.dumps(tid, ensure_ascii=False)}:{p_json}"
                for tid, p_json in staged_branch_patches
            )
            parts.append(f'"branch_patches":{{{bp_str}}}')
        if self._deleted_branch_ids:
            parts.append(
                f'"deleted_branches":{self._serialize_compact(sorted(self._deleted_branch_ids))}'
            )
        if staged_turns:
            t_str = ",".join(
                f"{json.dumps(tid, ensure_ascii=False)}:{t_json}"
                for tid, t_json, _ in staged_turns
            )
            parts.append(f'"turns":{{{t_str}}}')
        if self._deleted_turn_ids:
            parts.append(
                f'"deleted_turns":{self._serialize_compact(sorted(self._deleted_turn_ids))}'
            )
        if flat_records:
            parts.append(f'"flat_records":{self._serialize_compact(flat_records)}')
        if title is not None:
            parts.append(f'"title":{json.dumps(title, ensure_ascii=False)}')
        if updated_at is not None:
            parts.append(f'"updated_at":{json.dumps(updated_at, ensure_ascii=False)}')

        line = "{" + ",".join(parts) + "}\n"
        wal_secret_hit = ingest.scan_secret_content(line)
        if wal_secret_hit:
            raise ValueError(
                f"Blocked secret-bearing DAG WAL write ({wal_secret_hit})."
            )
        line_bytes = line.encode("utf-8")
        base.mkdir(parents=True, exist_ok=True)

        with _DAG_LOCK:
            for attempt in range(4):
                try:
                    with open(wal, "ab") as fh:
                        fh.write(line_bytes)
                        fh.flush()
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.02 * (attempt + 1))

        self._commit_staged_clean(staged_branches, staged_turns, staged_branch_patches)
        return wal, len(line_bytes)

    def save(self, sessions_dir: Path, *, remove_wal: bool = True) -> Path:
        raw_sessions_dir = Path(sessions_dir)
        if ingest._is_symlink_or_reparse(str(raw_sessions_dir)):
            raise ValueError("Unsafe DAG session path rejected.")
        base = raw_sessions_dir.resolve()
        raw_target = base / f"{self.session_id}_dag.json"
        if ingest._is_symlink_or_reparse(str(raw_target)):
            raise ValueError("Unsafe DAG session path rejected.")
        target = raw_target.resolve()
        if not target.is_relative_to(base):
            raise ValueError("Unsafe DAG session path rejected.")
        base.mkdir(parents=True, exist_ok=True)

        staged_branches, _, staged_turns = self._collect_and_screen_dirty_records(
            allow_branch_patches=False
        )
        staged_branch_map = {tid: b_json for tid, b_json, _ in staged_branches}
        staged_turn_map = {tid: t_json for tid, t_json, _ in staged_turns}

        branch_entries: list[tuple[str, str]] = []
        for tid, branch in self.branches.items():
            b_json = staged_branch_map.get(tid)
            if b_json is None:
                b_json = branch.__dict__.get("_cached_json")
                if b_json is None:
                    b_json = self._serialize_compact(branch.to_dict())
                    branch._mark_clean(b_json)
            branch_entries.append((tid, b_json))

        turn_entries: list[tuple[str, str]] = []
        for tid, turn in self.turns.items():
            t_json = staged_turn_map.get(tid)
            if t_json is None:
                t_json = turn.__dict__.get("_cached_json")
                if t_json is None:
                    t_json = self._serialize_compact(turn.to_dict())
                    turn._mark_clean(t_json)
            turn_entries.append((tid, t_json))

        # Assemble compact v2 JSON payload without re-serializing clean records
        header = self._serialize_compact(
            {
                "version": 2,
                "session_id": self.session_id,
                "active_topic_id": self.active_topic_id,
            }
        )[:-1]
        branches_str = ",".join(
            f"{json.dumps(tid, ensure_ascii=False)}:{b_json}"
            for tid, b_json in branch_entries
        )
        turns_str = ",".join(
            f"{json.dumps(tid, ensure_ascii=False)}:{t_json}"
            for tid, t_json in turn_entries
        )
        raw_json = f'{header},"branches":{{{branches_str}}},"turns":{{{turns_str}}}}}'

        with _DAG_LOCK:
            atomic_write_text(target, raw_json)

            if remove_wal:
                try:
                    wal = self.wal_path(base, self.session_id)
                    if wal.is_file():
                        for attempt in range(4):
                            try:
                                wal.unlink(missing_ok=True)
                                break
                            except PermissionError:
                                if attempt == 3:
                                    break
                                time.sleep(0.02 * (attempt + 1))
                except (ValueError, OSError):
                    pass

        self._commit_staged_clean(staged_branches, staged_turns)
        # Drop stale verified digests for deleted records
        self._verified_branch_digests = {
            tid: d
            for tid, d in self._verified_branch_digests.items()
            if tid in self.branches
        }
        self._verified_turn_digests = {
            tid: d
            for tid, d in self._verified_turn_digests.items()
            if tid in self.turns
        }
        self._verified_branch_ids = set(self.branches.keys())
        self._verified_turn_ids = set(self.turns.keys())
        return target

    def _apply_wal_entry(
        self,
        entry: dict[str, Any],
        flat_records_out: dict[str, dict[str, Any]] | None = None,
        wal_meta_out: dict[str, Any] | None = None,
    ) -> None:
        """Applies one parsed WAL delta entry onto this DAG in place."""
        max_ts = self._last_timestamp

        for tid in entry.get("deleted_turns") or ():
            tid_s = str(tid)
            old = self.turns.get(tid_s)
            if old is not None:
                pkey = self._parent_key(old.parent_turn_id)
                children = self._children_by_parent.get(pkey)
                if children is not None:
                    children[:] = [c for c in children if c != tid_s]
                    if not children:
                        self._children_by_parent.pop(pkey, None)
            self._children_by_parent.pop(tid_s, None)
            self._turn_order.pop(tid_s, None)
            if isinstance(self.turns, _RecordMap):
                self.turns._del_unchecked(tid_s)
            else:
                self.turns.pop(tid_s, None)
            if flat_records_out is not None:
                flat_records_out.pop(tid_s, None)

        for bid in entry.get("deleted_branches") or ():
            bid_s = str(bid)
            if isinstance(self.branches, _RecordMap):
                self.branches._del_unchecked(bid_s)
            else:
                self.branches.pop(bid_s, None)

        for tid, raw_t in (entry.get("turns") or {}).items():
            if not isinstance(raw_t, dict):
                continue
            tid_s = str(raw_t.get("turn_id") or tid)
            old = self.turns.get(tid_s)
            if old is not None:
                old_pkey = self._parent_key(old.parent_turn_id)
                old_children = self._children_by_parent.get(old_pkey)
                if old_children is not None:
                    old_children[:] = [c for c in old_children if c != tid_s]
                    if not old_children:
                        self._children_by_parent.pop(old_pkey, None)
            created_at = float(raw_t.get("created_at") or 0.0)
            updated_at = (
                float(raw_t["updated_at"])
                if raw_t.get("updated_at") is not None
                else None
            )
            if created_at > max_ts:
                max_ts = created_at
            if updated_at is not None and updated_at > max_ts:
                max_ts = updated_at
            node = ChatTurnNode(
                turn_id=tid_s,
                parent_turn_id=raw_t.get("parent_turn_id"),
                topic_id=str(raw_t.get("topic_id") or ""),
                role=str(raw_t.get("role") or "user"),
                content=str(raw_t.get("content") or ""),
                distilled_conclusion=str(raw_t.get("distilled_conclusion") or ""),
                key_entities=list(raw_t.get("key_entities") or []),
                touched_files=list(raw_t.get("touched_files") or []),
                created_at=created_at,
                updated_at=updated_at,
                edited=bool(raw_t.get("edited", False)),
                model=str(raw_t.get("model") or ""),
                compare_group_id=str(raw_t.get("compare_group_id") or ""),
                compare_telemetry=dict(raw_t["compare_telemetry"])
                if isinstance(raw_t.get("compare_telemetry"), dict)
                else None,
            )
            if isinstance(self.turns, _RecordMap):
                self.turns._set_clean_unchecked(tid_s, node)
            else:
                self.turns[tid_s] = node
            self._index_turn(tid_s, node.parent_turn_id)

        for bid, raw_b in (entry.get("branches") or {}).items():
            if not isinstance(raw_b, dict):
                continue
            bid_s = str(raw_b.get("topic_id") or bid)
            turn_ids = list(raw_b.get("turn_ids") or [])
            active_leaf = raw_b.get("active_leaf_turn_id") or (
                turn_ids[-1] if turn_ids else None
            )
            sel_children = raw_b.get("selected_children")
            last_active = float(raw_b.get("last_active_at") or 0.0)
            if last_active > max_ts:
                max_ts = last_active
            branch = TopicBranch(
                topic_id=bid_s,
                label=str(raw_b.get("label") or "Topic"),
                status=str(raw_b.get("status") or "dormant"),
                parent_topic_id=raw_b.get("parent_topic_id"),
                domain=str(raw_b.get("domain") or "general_knowledge"),
                centroid_terms=list(raw_b.get("centroid_terms") or []),
                turn_ids=turn_ids,
                branch_summary=str(raw_b.get("branch_summary") or ""),
                uses_workspace=bool(raw_b.get("uses_workspace", False)),
                last_active_at=last_active,
                root_turn_id=raw_b.get("root_turn_id"),
                active_leaf_turn_id=active_leaf,
                selected_children=dict(sel_children)
                if isinstance(sel_children, dict)
                else {},
            )
            if isinstance(self.branches, _RecordMap):
                self.branches._set_clean_unchecked(bid_s, branch)
            else:
                self.branches[bid_s] = branch

        for bid, raw_p in (entry.get("branch_patches") or {}).items():
            if not isinstance(raw_p, dict):
                continue
            bid_s = str(raw_p.get("topic_id") or bid)
            last_active = float(raw_p.get("last_active_at") or 0.0)
            if last_active > max_ts:
                max_ts = last_active
            existing_b = self.branches.get(bid_s)
            if existing_b is not None:
                object.__setattr__(
                    existing_b, "label", str(raw_p.get("label") or existing_b.label)
                )
                object.__setattr__(
                    existing_b, "status", str(raw_p.get("status") or existing_b.status)
                )
                object.__setattr__(
                    existing_b, "parent_topic_id", raw_p.get("parent_topic_id")
                )
                object.__setattr__(
                    existing_b, "domain", str(raw_p.get("domain") or existing_b.domain)
                )
                object.__setattr__(
                    existing_b,
                    "centroid_terms",
                    _TrackedList(
                        list(raw_p.get("centroid_terms") or ()),
                        existing_b._mark_dirty,
                    ),
                )
                object.__setattr__(
                    existing_b,
                    "branch_summary",
                    str(raw_p.get("branch_summary") or ""),
                )
                object.__setattr__(
                    existing_b,
                    "uses_workspace",
                    bool(raw_p.get("uses_workspace", existing_b.uses_workspace)),
                )
                object.__setattr__(existing_b, "last_active_at", last_active)
                object.__setattr__(
                    existing_b, "root_turn_id", raw_p.get("root_turn_id")
                )
                object.__setattr__(
                    existing_b,
                    "active_leaf_turn_id",
                    raw_p.get("active_leaf_turn_id"),
                )
                append_ids = raw_p.get("append_turn_ids") or ()
                if append_ids:
                    if len(existing_b.turn_ids) > 64:
                        present = set(existing_b.turn_ids)
                        for app_tid in append_ids:
                            app_tid_s = str(app_tid)
                            if app_tid_s not in present:
                                list.append(existing_b.turn_ids, app_tid_s)
                                present.add(app_tid_s)
                    else:
                        for app_tid in append_ids:
                            app_tid_s = str(app_tid)
                            if app_tid_s not in existing_b.turn_ids:
                                list.append(existing_b.turn_ids, app_tid_s)
                put_sel = raw_p.get("put_selected_children")
                if isinstance(put_sel, dict):
                    for pk, cid in put_sel.items():
                        dict.__setitem__(
                            existing_b.selected_children, str(pk), str(cid)
                        )
            else:
                turn_ids = [str(x) for x in (raw_p.get("append_turn_ids") or ())]
                sel_children = raw_p.get("put_selected_children")
                branch = TopicBranch(
                    topic_id=bid_s,
                    label=str(raw_p.get("label") or "Topic"),
                    status=str(raw_p.get("status") or "dormant"),
                    parent_topic_id=raw_p.get("parent_topic_id"),
                    domain=str(raw_p.get("domain") or "general_knowledge"),
                    centroid_terms=list(raw_p.get("centroid_terms") or []),
                    turn_ids=turn_ids,
                    branch_summary=str(raw_p.get("branch_summary") or ""),
                    uses_workspace=bool(raw_p.get("uses_workspace", False)),
                    last_active_at=last_active,
                    root_turn_id=raw_p.get("root_turn_id"),
                    active_leaf_turn_id=raw_p.get("active_leaf_turn_id")
                    or (turn_ids[-1] if turn_ids else None),
                    selected_children=dict(sel_children)
                    if isinstance(sel_children, dict)
                    else {},
                )
                if isinstance(self.branches, _RecordMap):
                    self.branches._set_clean_unchecked(bid_s, branch)
                else:
                    self.branches[bid_s] = branch

        if "active_topic_id" in entry:
            object.__setattr__(self, "active_topic_id", entry.get("active_topic_id"))

        self._last_timestamp = max_ts

        if flat_records_out is not None and isinstance(entry.get("flat_records"), dict):
            for tid, rec in entry["flat_records"].items():
                if isinstance(rec, dict):
                    flat_records_out[str(tid)] = dict(rec)

        if wal_meta_out is not None:
            if entry.get("title"):
                wal_meta_out["title"] = str(entry["title"])
            if entry.get("updated_at"):
                wal_meta_out["updatedAt"] = str(entry["updated_at"])

    @classmethod
    def load_with_wal_metadata(
        cls,
        sessions_dir: Path,
        session_id: str,
        *,
        max_wal_bytes: int = MAX_WAL_REPLAY_BYTES,
    ) -> tuple[Any, dict[str, dict[str, Any]], dict[str, Any], int, int]:
        """Loads `{session_id}_dag.json` and replays `{session_id}_dag.wal.jsonl`.

        Returns `(dag, wal_flat_records, wal_meta, wal_entry_count, wal_byte_size)`.
        Incomplete or corrupted trailing WAL lines are safely ignored.
        WAL files exceeding `max_wal_bytes` fail closed without unbounded memory reads.
        """
        clean_sid = cls._clean_session_id(session_id)
        raw_sessions_dir = Path(sessions_dir)
        if ingest._is_symlink_or_reparse(str(raw_sessions_dir)):
            return cls(session_id=clean_sid), {}, {}, 0, 0
        base = raw_sessions_dir.resolve()
        raw_target = base / f"{clean_sid}_dag.json"
        if ingest._is_symlink_or_reparse(str(raw_target)):
            return cls(session_id=clean_sid), {}, {}, 0, 0
        target = raw_target.resolve()
        if not target.is_relative_to(base):
            return cls(session_id=clean_sid), {}, {}, 0, 0

        dag = cls(session_id=clean_sid)
        if target.is_file():
            try:
                payload = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    dag = cls.from_dict(payload, session_id=clean_sid)
            except Exception:
                dag = cls(session_id=clean_sid)

        flat_records: dict[str, dict[str, Any]] = {}
        wal_meta: dict[str, Any] = {}
        wal_entries = 0
        wal_bytes = 0

        try:
            wal = cls.wal_path(base, clean_sid)
        except ValueError:
            wal = None

        if wal is not None and wal.is_file():
            try:
                cap = max(1, int(max_wal_bytes))
                raw_bytes: bytes | None = None
                with open(wal, "rb") as fh:
                    st_size = os.fstat(fh.fileno()).st_size
                    if st_size > cap:
                        wal_bytes = st_size
                    else:
                        chunk = fh.read(cap + 1)
                        if len(chunk) > cap:
                            wal_bytes = len(chunk)
                        else:
                            raw_bytes = chunk
                            wal_bytes = len(chunk)
                if raw_bytes is not None:
                    raw_text = raw_bytes.decode("utf-8", errors="replace")
                    for line in raw_text.splitlines():
                        stripped = line.strip()
                        if not stripped:
                            continue
                        try:
                            entry = json.loads(stripped)
                        except json.JSONDecodeError:
                            # Crash-safe recovery: ignore incomplete/corrupted trailing WAL line
                            break
                        if isinstance(entry, dict):
                            dag._apply_wal_entry(
                                entry,
                                flat_records_out=flat_records,
                                wal_meta_out=wal_meta,
                            )
                            wal_entries += 1
            except OSError:
                pass

        if dag.active_topic_id not in dag.branches and dag.branches:
            object.__setattr__(dag, "active_topic_id", next(iter(dag.branches)))
        for b in dag.branches.values():
            dag._sync_branch_path(b)
        dag._seed_verified_digests()
        return dag, flat_records, wal_meta, wal_entries, wal_bytes

    @classmethod
    def load(cls, sessions_dir: Path, session_id: str) -> Any:
        dag, _, _, _, _ = cls.load_with_wal_metadata(sessions_dir, session_id)
        return dag
