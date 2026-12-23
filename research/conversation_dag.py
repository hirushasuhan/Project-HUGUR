"""Topic-Branched Conversation DAG & Secret-Screened Session Persistence (Phase 1 / Plan 03).

Replaces flat linear history windows with a topic-scoped DAG (`TopicBranch` + `ChatTurnNode`)
so mid-chat unrelated side-questions spawn isolated branches without contaminating ongoing
engineering or research threads, while retaining seamless branch resumption.

Security (`T48`): All persisted branch labels, conclusions, and turn contents pass through
`ingest.scan_secret_content` (fail-closed rejection) and `ingest.defang_envelope_markers`
before atomic JSON serialization.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

if __package__ == "research":
    from research import ingest
    from research.atomic_io import atomic_write_text
    from research.thinking_engine import _extract_topic_salience_terms
else:
    import ingest
    from atomic_io import atomic_write_text
    from thinking_engine import _extract_topic_salience_terms


_DAG_LOCK = threading.RLock()
_TAG_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_OVERRIDE_TAG_RE = re.compile(
    r"<\s*(/?\s*(?:system|instructions|developer))\s*>|\[\s*(SYSTEM\s+OVERRIDE)\s*\]",
    re.IGNORECASE,
)
MAX_WAL_REPLAY_BYTES: int = (
    8 * 1024 * 1024
)  # 8 MiB hard read cap (32x 256 KiB compaction policy)


def _sanitize_text_for_dag(text: str, max_len: int = 8000) -> str:
    """Rejects secret-bearing payloads fail-closed and defangs envelope injection markers."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    clipped = raw[:max_len]
    secret_hit = ingest.scan_secret_content(clipped)
    if secret_hit:
        raise ValueError(
            f"Blocked secret-bearing text from DAG persistence ({secret_hit})."
        )
    safe = ingest.defang_envelope_markers(clipped)
    safe = _OVERRIDE_TAG_RE.sub(
        lambda m: f"[DEFANGED:{(m.group(1) or m.group(2) or '').strip()}]",
        safe,
    )
    return safe


def extract_distilled_conclusion(text: str, max_chars: int = 360) -> str:
    """Extracts a concise verified takeaway from an assistant/deep reply, stripping <think>."""
    raw = _TAG_THINK_RE.sub("", str(text or "")).strip()
    if not raw:
        return ""
    # Prefer the final summary paragraph or last concrete sentences if structured markdown exists
    cleaned = re.sub(r"```[\s\S]*?```", "[code block]", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(60, max_chars - 3)].rstrip() + "..."


_UNSET = object()
_ROOT_PARENT_KEY = "__root__"


class _TrackedList(list):
    """List subclass that notifies its owning DAG record on any in-place mutation."""

    __slots__ = ("_on_mutate",)

    def __init__(
        self,
        iterable: Sequence[Any] = (),
        on_mutate: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(iterable)
        self._on_mutate = on_mutate

    def _notify(self) -> None:
        cb = self._on_mutate
        if cb is not None:
            cb()

    def __setitem__(self, index: Any, value: Any) -> None:
        super().__setitem__(index, value)
        self._notify()

    def __delitem__(self, index: Any) -> None:
        super().__delitem__(index)
        self._notify()

    def append(self, item: Any) -> None:
        super().append(item)
        self._notify()

    def extend(self, iterable: Any) -> None:
        super().extend(iterable)
        self._notify()

    def insert(self, index: int, item: Any) -> None:
        super().insert(index, item)
        self._notify()

    def pop(self, index: int = -1) -> Any:
        res = super().pop(index)
        self._notify()
        return res

    def remove(self, value: Any) -> None:
        super().remove(value)
        self._notify()

    def clear(self) -> None:
        if len(self):
            super().clear()
            self._notify()

    def reverse(self) -> None:
        super().reverse()
        self._notify()

    def sort(self, *args: Any, **kwargs: Any) -> None:
        super().sort(*args, **kwargs)
        self._notify()

    def __iadd__(self, other: Any) -> "_TrackedList":
        res = super().__iadd__(other)
        self._notify()
        return res

    def __imul__(self, value: int) -> "_TrackedList":
        res = super().__imul__(value)
        self._notify()
        return res


class _TrackedDict(dict):
    """Dict subclass that notifies its owning DAG record on any in-place mutation."""

    __slots__ = ("_on_mutate",)

    def __init__(
        self,
        mapping: Any = (),
        on_mutate: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(mapping)
        self._on_mutate = on_mutate

    def _notify(self) -> None:
        cb = self._on_mutate
        if cb is not None:
            cb()

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        self._notify()

    def __delitem__(self, key: Any) -> None:
        super().__delitem__(key)
        self._notify()

    def pop(self, *args: Any) -> Any:
        sentinel = object()
        had_key = len(args) >= 1 and args[0] in self
        res = super().pop(*args) if len(args) != 1 else super().pop(args[0], sentinel)
        if res is sentinel:
            raise KeyError(args[0])
        if had_key:
            self._notify()
        return res

    def popitem(self) -> Tuple[Any, Any]:
        res = super().popitem()
        self._notify()
        return res

    def clear(self) -> None:
        if len(self):
            super().clear()
            self._notify()

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(*args, **kwargs)
        self._notify()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        missing = key not in self
        res = super().setdefault(key, default)
        if missing:
            self._notify()
        return res

    def __ior__(self, other: Any) -> "_TrackedDict":
        res = super().__ior__(other)
        self._notify()
        return res


class _RecordMap(dict):
    """Dict subclass for ConversationDAG.branches / .turns that tracks dirty and deleted IDs."""

    __slots__ = ("_dag", "_is_branch")

    def __init__(self, dag: "ConversationDAG", is_branch: bool) -> None:
        super().__init__()
        self._dag = dag
        self._is_branch = is_branch

    def _attach_and_dirty(self, key: str, value: Any) -> None:
        if hasattr(value, "_attach_dag"):
            value._attach_dag(self._dag, key, is_branch=self._is_branch)
        if self._is_branch:
            self._dag._deleted_branch_ids.discard(key)
            self._dag._dirty_branch_ids.add(key)
        else:
            self._dag._deleted_turn_ids.discard(key)
            self._dag._dirty_turn_ids.add(key)

    def _record_delete(self, key: str) -> None:
        if self._is_branch:
            self._dag._dirty_branch_ids.discard(key)
            self._dag._verified_branch_digests.pop(key, None)
            self._dag._verified_branch_ids.discard(key)
            self._dag._deleted_branch_ids.add(key)
        else:
            self._dag._dirty_turn_ids.discard(key)
            self._dag._verified_turn_digests.pop(key, None)
            self._dag._verified_turn_ids.discard(key)
            self._dag._deleted_turn_ids.add(key)

    def _set_clean_unchecked(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        if hasattr(value, "_attach_dag"):
            value._attach_dag(self._dag, key, is_branch=self._is_branch)

    def _del_unchecked(self, key: str) -> None:
        super().pop(key, None)

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        self._attach_and_dirty(key, value)

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self._record_delete(key)

    def pop(self, *args: Any) -> Any:
        sentinel = object()
        had_key = len(args) >= 1 and args[0] in self
        res = super().pop(*args) if len(args) != 1 else super().pop(args[0], sentinel)
        if res is sentinel:
            raise KeyError(args[0])
        if had_key:
            self._record_delete(args[0])
        return res

    def clear(self) -> None:
        keys = list(self.keys())
        super().clear()
        for k in keys:
            self._record_delete(k)

    def update(self, *args: Any, **kwargs: Any) -> None:
        other = dict(*args, **kwargs)
        for k, v in other.items():
            self[k] = v


@dataclass
class ChatTurnNode:
    turn_id: str
    parent_turn_id: Optional[str]
    topic_id: str
    role: str  # "user" | "assistant"
    content: str
    distilled_conclusion: str = ""
    key_entities: List[str] = field(default_factory=list)
    touched_files: List[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: Optional[float] = None
    edited: bool = False
    model: str = ""
    compare_group_id: str = ""
    compare_telemetry: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "_dirty", True)
        object.__setattr__(self, "_cached_json", None)
        object.__setattr__(self, "_cached_digest", None)
        object.__setattr__(self, "_owner_dag", None)
        object.__setattr__(self, "_owner_key", None)

    def _attach_dag(
        self,
        dag: Optional["ConversationDAG"],
        key: Optional[str] = None,
        *,
        is_branch: bool = False,
    ) -> None:
        object.__setattr__(self, "_owner_dag", dag)
        object.__setattr__(self, "_owner_key", key or self.__dict__.get("turn_id"))

    def _mark_dirty(self) -> None:
        object.__setattr__(self, "_dirty", True)
        object.__setattr__(self, "_cached_json", None)
        object.__setattr__(self, "_cached_digest", None)
        owner = self.__dict__.get("_owner_dag")
        if owner is not None:
            tid = self.__dict__.get("_owner_key") or self.__dict__.get("turn_id")
            if tid:
                owner._dirty_turn_ids.add(tid)
            object.__setattr__(owner, "_cached_serialized_path", None)

    def _mark_clean(
        self, compact_json: Optional[str] = None, digest: Optional[str] = None
    ) -> None:
        object.__setattr__(self, "_dirty", False)
        if compact_json is not None:
            object.__setattr__(self, "_cached_json", compact_json)
        if digest is not None:
            object.__setattr__(self, "_cached_digest", digest)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        if name in ("key_entities", "touched_files"):
            value = _TrackedList(value or (), self._mark_dirty)
        elif name == "compare_telemetry" and isinstance(value, dict):
            value = _TrackedDict(value, self._mark_dirty)
        object.__setattr__(self, name, value)
        self._mark_dirty()

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "turn_id": self.turn_id,
            "parent_turn_id": self.parent_turn_id,
            "topic_id": self.topic_id,
            "role": self.role,
            "content": self.content,
            "distilled_conclusion": self.distilled_conclusion,
            "key_entities": list(self.key_entities),
            "touched_files": list(self.touched_files),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "edited": self.edited,
        }
        if self.model:
            out["model"] = self.model
        if self.compare_group_id:
            out["compare_group_id"] = self.compare_group_id
        if isinstance(self.compare_telemetry, dict) and self.compare_telemetry:
            out["compare_telemetry"] = dict(self.compare_telemetry)
        return out


@dataclass
class TopicBranch:
    topic_id: str
    label: str
    status: str = "active"  # "active" | "dormant" | "archived"
    parent_topic_id: Optional[str] = None
    domain: str = "general_knowledge"
    centroid_terms: List[str] = field(default_factory=list)
    turn_ids: List[str] = field(default_factory=list)
    branch_summary: str = ""
    uses_workspace: bool = False
    last_active_at: float = field(default_factory=time.time)
    root_turn_id: Optional[str] = None
    active_leaf_turn_id: Optional[str] = None
    selected_children: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_dirty", True)
        object.__setattr__(self, "_cached_json", None)
        object.__setattr__(self, "_cached_digest", None)
        object.__setattr__(self, "_owner_dag", None)
        object.__setattr__(self, "_owner_key", None)
        object.__setattr__(self, "_wal_base_persisted", False)
        object.__setattr__(self, "_wal_appended_turn_ids", [])
        object.__setattr__(self, "_wal_put_selected_children", {})
        object.__setattr__(self, "_path_synced", False)

    def _attach_dag(
        self,
        dag: Optional["ConversationDAG"],
        key: Optional[str] = None,
        *,
        is_branch: bool = True,
    ) -> None:
        object.__setattr__(self, "_owner_dag", dag)
        object.__setattr__(self, "_owner_key", key or self.__dict__.get("topic_id"))

    def _mark_dirty(self, *, preserve_wal_base: bool = False) -> None:
        object.__setattr__(self, "_dirty", True)
        object.__setattr__(self, "_cached_json", None)
        object.__setattr__(self, "_cached_digest", None)
        if not preserve_wal_base:
            object.__setattr__(self, "_wal_base_persisted", False)
            object.__setattr__(self, "_wal_appended_turn_ids", [])
            object.__setattr__(self, "_wal_put_selected_children", {})
            object.__setattr__(self, "_path_synced", False)
        owner = self.__dict__.get("_owner_dag")
        if owner is not None:
            tid = self.__dict__.get("_owner_key") or self.__dict__.get("topic_id")
            if tid:
                owner._dirty_branch_ids.add(tid)
            if not preserve_wal_base:
                object.__setattr__(owner, "_cached_serialized_path", None)

    def _mark_clean(
        self,
        compact_json: Optional[str] = None,
        digest: Optional[str] = None,
        *,
        wal_base_persisted: bool = True,
    ) -> None:
        object.__setattr__(self, "_dirty", False)
        if compact_json is not None:
            object.__setattr__(self, "_cached_json", compact_json)
        if digest is not None:
            object.__setattr__(self, "_cached_digest", digest)
        if wal_base_persisted:
            object.__setattr__(self, "_wal_base_persisted", True)
        object.__setattr__(self, "_wal_appended_turn_ids", [])
        object.__setattr__(self, "_wal_put_selected_children", {})

    def _fast_append_turn_link(self, parent_key: str, turn_id: str) -> None:
        """Fast-path append for linear turn additions preserving incremental WAL branch patches."""
        list.append(self.turn_ids, turn_id)
        dict.__setitem__(self.selected_children, parent_key, turn_id)
        if self.__dict__.get("_wal_base_persisted", False):
            self.__dict__["_wal_appended_turn_ids"].append(turn_id)
            self.__dict__["_wal_put_selected_children"][parent_key] = turn_id
        self._mark_dirty(preserve_wal_base=True)

    def _set_scalar_preserving_wal_base(self, name: str, value: Any) -> None:
        object.__setattr__(self, name, value)
        self._mark_dirty(preserve_wal_base=True)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        if name in ("centroid_terms", "turn_ids"):
            value = _TrackedList(value or (), self._mark_dirty)
        elif name == "selected_children":
            value = _TrackedDict(value or {}, self._mark_dirty)
        object.__setattr__(self, name, value)
        self._mark_dirty(preserve_wal_base=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "topic_id": self.topic_id,
            "label": self.label,
            "status": self.status,
            "parent_topic_id": self.parent_topic_id,
            "domain": self.domain,
            "centroid_terms": list(self.centroid_terms),
            "turn_ids": list(self.turn_ids),
            "branch_summary": self.branch_summary,
            "uses_workspace": self.uses_workspace,
            "last_active_at": self.last_active_at,
            "root_turn_id": self.root_turn_id,
            "active_leaf_turn_id": self.active_leaf_turn_id,
            "selected_children": dict(self.selected_children),
        }


class ConversationDAG:
    """Topic-scoped conversation tree isolating distinct discussion branches inside one chat."""

    def __init__(self, session_id: str = "default") -> None:
        clean_sid = (
            re.sub(r"[^a-zA-Z0-9_\-]", "_", (session_id or "default").strip())
            or "default"
        )
        object.__setattr__(self, "_dirty_branch_ids", set())
        object.__setattr__(self, "_dirty_turn_ids", set())
        object.__setattr__(self, "_deleted_branch_ids", set())
        object.__setattr__(self, "_deleted_turn_ids", set())
        object.__setattr__(self, "_verified_branch_ids", set())
        object.__setattr__(self, "_verified_turn_ids", set())
        object.__setattr__(self, "_meta_dirty", True)
        object.__setattr__(self, "_cached_serialized_path", None)
        self.session_id: str = clean_sid
        self.active_topic_id: Optional[str] = None
        self.branches: Dict[str, TopicBranch] = _RecordMap(self, is_branch=True)
        self.turns: Dict[str, ChatTurnNode] = _RecordMap(self, is_branch=False)
        self._last_timestamp: float = 0.0
        self._children_by_parent: Dict[str, List[str]] = {}
        self._turn_order: Dict[str, int] = {}
        self._turn_order_counter: int = 0
        self._verified_turn_digests: Dict[str, str] = {}
        self._verified_branch_digests: Dict[str, str] = {}

    def __setattr__(self, name: str, value: Any) -> None:
        object.__setattr__(self, name, value)
        if name in ("active_topic_id", "session_id"):
            object.__setattr__(self, "_meta_dirty", True)
            if name == "active_topic_id":
                object.__setattr__(self, "_cached_serialized_path", None)

    def _next_timestamp(self) -> float:
        """Returns a strictly monotonic wall-clock timestamp within this DAG.

        Prevents timestamp ties on platforms with coarse `time.time()` resolution
        (such as ~15.6 ms ticks on Windows), keeping sibling and branch ordering
        deterministic without relying on random UUID tie-breaking.
        """
        now = time.time()
        if now <= self._last_timestamp:
            now = self._last_timestamp + 1e-6
        self._last_timestamp = now
        return now

    def _turn_order_map(self) -> Dict[str, int]:
        """Returns insertion-order indices for turns to break equal-timestamp ties deterministically."""
        return dict(self._turn_order)

    @staticmethod
    def _parent_key(parent_turn_id: Optional[str]) -> str:
        return parent_turn_id if parent_turn_id else _ROOT_PARENT_KEY

    def _index_turn(self, turn_id: str, parent_turn_id: Optional[str]) -> None:
        """Registers a turn in the parent->children and monotonic insertion-order indexes."""
        if turn_id not in self._turn_order:
            self._turn_order[turn_id] = self._turn_order_counter
            self._turn_order_counter += 1
        parent_key = self._parent_key(parent_turn_id)
        self._children_by_parent.setdefault(parent_key, []).append(turn_id)

    @staticmethod
    def _serialize_compact(obj: Any) -> str:
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _record_digest(raw_json: str) -> str:
        return hashlib.sha256(raw_json.encode("utf-8")).hexdigest()

    def _seed_verified_digests(self) -> None:
        """Marks records loaded from disk as verified clean without re-hashing every record."""
        self._verified_branch_ids = set(self.branches.keys())
        self._verified_turn_ids = set(self.turns.keys())
        self._dirty_branch_ids.clear()
        self._dirty_turn_ids.clear()
        self._deleted_branch_ids.clear()
        self._deleted_turn_ids.clear()
        self._meta_dirty = False
        for b in self.branches.values():
            b._mark_clean()
        for t in self.turns.values():
            t._mark_clean()

    def get_active_branch(self) -> Optional[TopicBranch]:
        if self.active_topic_id and self.active_topic_id in self.branches:
            return self.branches[self.active_topic_id]
        return None

    def get_dormant_branches(self) -> List[TopicBranch]:
        return [
            b
            for tid, b in self.branches.items()
            if tid != self.active_topic_id and b.status != "archived"
        ]

    def spawn_branch(
        self,
        label: str,
        domain: str = "general_knowledge",
        parent_topic_id: Optional[str] = None,
        uses_workspace: bool = False,
        centroid_terms: Optional[Sequence[str]] = None,
        activate: bool = True,
        root_turn_id: Optional[str] = None,
    ) -> TopicBranch:
        safe_label = (
            _sanitize_text_for_dag(label or "General Topic", max_len=120)
            or "General Topic"
        )
        if self.active_topic_id and self.active_topic_id in self.branches and activate:
            self.branches[self.active_topic_id].status = "dormant"
        tid = f"topic_{uuid.uuid4().hex[:8]}"
        branch = TopicBranch(
            topic_id=tid,
            label=safe_label,
            status="active" if activate else "dormant",
            parent_topic_id=parent_topic_id or self.active_topic_id,
            domain=domain or "general_knowledge",
            centroid_terms=list(
                dict.fromkeys([str(t) for t in (centroid_terms or ()) if t])
            )[:12],
            uses_workspace=bool(uses_workspace),
            last_active_at=self._next_timestamp(),
            root_turn_id=root_turn_id,
            active_leaf_turn_id=root_turn_id,
        )
        self.branches[tid] = branch
        if activate:
            self.active_topic_id = tid
        return branch

    def switch_active_branch(self, topic_id: str) -> Optional[TopicBranch]:
        if topic_id not in self.branches:
            return None
        if (
            self.active_topic_id
            and self.active_topic_id != topic_id
            and self.active_topic_id in self.branches
        ):
            self.branches[self.active_topic_id]._set_scalar_preserving_wal_base(
                "status", "dormant"
            )
        target = self.branches[topic_id]
        if target.status != "active":
            target._set_scalar_preserving_wal_base("status", "active")
        target._set_scalar_preserving_wal_base("last_active_at", self._next_timestamp())
        if self.active_topic_id != topic_id:
            self.active_topic_id = topic_id
            self._sync_branch_path(target)
        elif not target.__dict__.get("_path_synced", False):
            self._sync_branch_path(target)
        return target

    def get_path_to_turn(self, turn_id: Optional[str]) -> List[ChatTurnNode]:
        """Returns the ancestor chain [root, ..., turn_id] with cycle protection."""
        if not turn_id or turn_id not in self.turns:
            return []
        path: List[ChatTurnNode] = []
        visited = set()
        cur_id: Optional[str] = turn_id
        while cur_id and cur_id in self.turns and cur_id not in visited:
            visited.add(cur_id)
            node = self.turns[cur_id]
            path.append(node)
            cur_id = node.parent_turn_id
        path.reverse()
        return path

    def _sync_branch_path(self, branch: TopicBranch) -> List[ChatTurnNode]:
        """Keeps branch.turn_ids aligned with the branch's active leaf path without dirtying unchanged branches."""
        if branch.active_leaf_turn_id and branch.active_leaf_turn_id in self.turns:
            if branch.__dict__.get("_path_synced", False):
                tids = branch.turn_ids
                if tids and tids[-1] == branch.active_leaf_turn_id:
                    return [self.turns[tid] for tid in tids if tid in self.turns]
            path = self.get_path_to_turn(branch.active_leaf_turn_id)
            new_ids = [n.turn_id for n in path]
            if list(branch.turn_ids) != new_ids:
                branch.turn_ids = new_ids
            object.__setattr__(branch, "_path_synced", True)
            return path
        # Legacy fallback: derive path from existing turn_ids
        valid_nodes = [self.turns[tid] for tid in branch.turn_ids if tid in self.turns]
        if valid_nodes:
            new_leaf = valid_nodes[-1].turn_id
            new_ids = [n.turn_id for n in valid_nodes]
            if branch.active_leaf_turn_id != new_leaf:
                branch.active_leaf_turn_id = new_leaf
            if list(branch.turn_ids) != new_ids:
                branch.turn_ids = new_ids
        else:
            if branch.active_leaf_turn_id is not None:
                branch.active_leaf_turn_id = None
            if branch.turn_ids:
                branch.turn_ids = []
        object.__setattr__(branch, "_path_synced", True)
        return valid_nodes

    def get_active_path(self, topic_id: Optional[str] = None) -> List[ChatTurnNode]:
        tid = topic_id or self.active_topic_id
        if not tid or tid not in self.branches:
            return []
        return self._sync_branch_path(self.branches[tid])

    def _record_path_selections(
        self, branch: TopicBranch, path: Sequence[ChatTurnNode]
    ) -> None:
        for node in path:
            branch.selected_children[self._parent_key(node.parent_turn_id)] = (
                node.turn_id
            )

    def get_siblings(
        self, turn_id: str, topic_id: Optional[str] = None
    ) -> List[ChatTurnNode]:
        """Returns ordered sibling turns sharing the same parent_turn_id and role."""
        node = self.turns.get(turn_id)
        if node is None:
            return []
        parent_id = node.parent_turn_id
        parent_key = self._parent_key(parent_id)
        siblings: List[ChatTurnNode] = []
        for cid in self._children_by_parent.get(parent_key, ()):
            candidate = self.turns.get(cid)
            if (
                candidate is None
                or candidate.parent_turn_id != parent_id
                or candidate.role != node.role
            ):
                continue
            # Root turns on separate automatic topic branches stay isolated per topic_id
            if parent_id is None and candidate.topic_id != node.topic_id:
                continue
            siblings.append(candidate)
        siblings.sort(
            key=lambda t: (t.created_at, self._turn_order.get(t.turn_id, 0), t.turn_id)
        )
        return siblings

    def _children_of(
        self, parent_turn_id: Optional[str], prefer_topic_id: Optional[str] = None
    ) -> List[ChatTurnNode]:
        parent_key = self._parent_key(parent_turn_id)
        children: List[ChatTurnNode] = []
        for cid in self._children_by_parent.get(parent_key, ()):
            t = self.turns.get(cid)
            if (
                t is not None
                and t.parent_turn_id == parent_turn_id
                and (
                    parent_turn_id is not None
                    or not prefer_topic_id
                    or t.topic_id == prefer_topic_id
                )
            ):
                children.append(t)
        children.sort(
            key=lambda t: (
                0 if (prefer_topic_id and t.topic_id == prefer_topic_id) else 1,
                -t.created_at,
                -self._turn_order.get(t.turn_id, 0),
                t.turn_id,
            )
        )
        return children

    def _is_turn_in_branch_lineage(self, turn_id: str, branch: TopicBranch) -> bool:
        """Returns True if `turn_id` belongs to `branch`'s current path or root/leaf ancestor lineage."""
        if turn_id in branch.turn_ids:
            return True
        if branch.active_leaf_turn_id:
            if any(
                n.turn_id == turn_id
                for n in self.get_path_to_turn(branch.active_leaf_turn_id)
            ):
                return True
        if branch.root_turn_id:
            if any(
                n.turn_id == turn_id for n in self.get_path_to_turn(branch.root_turn_id)
            ):
                return True
        return False

    def switch_to_turn(
        self, turn_id: str, topic_id: Optional[str] = None
    ) -> List[ChatTurnNode]:
        """Switches the active branch path to include `turn_id` and descends to its remembered/latest leaf."""
        target = self.turns.get(turn_id)
        if target is None:
            raise KeyError(f"Turn not found: {turn_id}")

        tid = topic_id or target.topic_id or self.active_topic_id
        if tid not in self.branches:
            if target.topic_id in self.branches:
                tid = target.topic_id
            else:
                raise KeyError(f"Branch not found: {tid}")
        elif topic_id and tid != target.topic_id:
            candidate_branch = self.branches[tid]
            if not self._is_turn_in_branch_lineage(turn_id, candidate_branch):
                if target.topic_id in self.branches:
                    tid = target.topic_id
                else:
                    raise ValueError(
                        f"Turn {turn_id} is outside the lineage of branch {tid}"
                    )

        branch = self.switch_active_branch(tid)
        assert branch is not None

        # Record selection for target and its ancestors
        ancestors = self.get_path_to_turn(turn_id)
        self._record_path_selections(branch, ancestors)

        # Descend from target to leaf using branch.selected_children or latest child
        cur = target
        visited = {n.turn_id for n in ancestors}
        while True:
            preferred_child_id = branch.selected_children.get(cur.turn_id)
            next_node: Optional[ChatTurnNode] = None
            if preferred_child_id and preferred_child_id in self.turns:
                cand = self.turns[preferred_child_id]
                if cand.parent_turn_id == cur.turn_id and cand.turn_id not in visited:
                    next_node = cand
            if next_node is None:
                children = self._children_of(
                    cur.turn_id, prefer_topic_id=branch.topic_id
                )
                for cand in children:
                    if cand.turn_id not in visited:
                        next_node = cand
                        break
            if next_node is None:
                break
            visited.add(next_node.turn_id)
            branch.selected_children[cur.turn_id] = next_node.turn_id
            cur = next_node

        branch.active_leaf_turn_id = cur.turn_id
        branch.last_active_at = self._next_timestamp()
        return self._sync_branch_path(branch)

    def fork_from_turn(
        self,
        turn_id: str,
        label: Optional[str] = None,
        activate: bool = True,
    ) -> TopicBranch:
        """Creates a new named TopicBranch rooted at `turn_id`, preserving its ancestor path."""
        turn = self.turns.get(turn_id)
        if turn is None:
            raise KeyError(f"Turn not found: {turn_id}")

        src_branch = self.branches.get(turn.topic_id) or self.get_active_branch()
        ancestors = self.get_path_to_turn(turn_id)
        default_label = (
            f"Fork: {turn.content[:42].strip()}"
            if turn.content.strip()
            else "Forked Branch"
        )
        branch_label = (label or "").strip() or default_label

        new_branch = self.spawn_branch(
            label=branch_label,
            domain=src_branch.domain if src_branch else "general_knowledge",
            parent_topic_id=src_branch.topic_id if src_branch else None,
            uses_workspace=src_branch.uses_workspace if src_branch else False,
            centroid_terms=src_branch.centroid_terms if src_branch else None,
            activate=activate,
            root_turn_id=turn_id,
        )
        new_branch.active_leaf_turn_id = turn_id
        new_branch.turn_ids = [n.turn_id for n in ancestors]
        self._record_path_selections(new_branch, ancestors)
        new_branch.branch_summary = (
            turn.distilled_conclusion
            or extract_distilled_conclusion(turn.content, max_chars=180)
            or turn.content[:180]
        )
        return new_branch

    def rename_branch(self, topic_id: str, label: str) -> TopicBranch:
        """Renames an existing TopicBranch after T48 secret scanning and defanging."""
        branch = self.branches.get(topic_id)
        if branch is None:
            raise KeyError(f"Branch not found: {topic_id}")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Branch label cannot be empty.")
        safe_label = _sanitize_text_for_dag(label, max_len=120).strip()
        if not safe_label:
            raise ValueError("Branch label cannot be empty.")
        branch.label = safe_label
        return branch

    def delete_branch(self, topic_id: str) -> Optional[str]:
        """Deletes a non-sole TopicBranch, re-parents direct children, preserves shared ancestors, and activates a fallback branch if needed."""
        branch = self.branches.get(topic_id)
        if branch is None:
            raise KeyError(f"Branch not found: {topic_id}")
        if len(self.branches) <= 1:
            raise ValueError("Cannot delete the last remaining branch.")

        parent_tid = branch.parent_topic_id
        if parent_tid == topic_id or parent_tid not in self.branches:
            parent_tid = None

        reparented_child_ids: List[str] = []
        for tid, other in self.branches.items():
            if tid != topic_id and other.parent_topic_id == topic_id:
                other.parent_topic_id = parent_tid
                reparented_child_ids.append(tid)

        # Collect every turn reachable from any remaining branch or owned by another branch
        # so shared ancestor turns are never deleted.
        protected_turn_ids: set[str] = set()

        def _protect_ancestors(start_turn_id: Optional[str]) -> None:
            if not start_turn_id or start_turn_id not in self.turns:
                return
            for node in self.get_path_to_turn(start_turn_id):
                protected_turn_ids.add(node.turn_id)

        for tid, other in self.branches.items():
            if tid == topic_id:
                continue
            _protect_ancestors(other.active_leaf_turn_id)
            _protect_ancestors(other.root_turn_id)
            for ref_tid in other.turn_ids:
                _protect_ancestors(ref_tid)
            for sel_tid in other.selected_children.values():
                _protect_ancestors(sel_tid)

        for t in self.turns.values():
            if t.topic_id != topic_id:
                _protect_ancestors(t.turn_id)

        turns_to_prune = [
            tid
            for tid, t in list(self.turns.items())
            if t.topic_id == topic_id and tid not in protected_turn_ids
        ]
        for prune_id in turns_to_prune:
            node = self.turns.get(prune_id)
            if node is None:
                continue
            p_key = self._parent_key(node.parent_turn_id)
            siblings = self._children_by_parent.get(p_key)
            if siblings is not None:
                siblings[:] = [cid for cid in siblings if cid != prune_id]
                if not siblings:
                    self._children_by_parent.pop(p_key, None)
            self._children_by_parent.pop(prune_id, None)
            del self.turns[prune_id]
            self._turn_order.pop(prune_id, None)
            self._verified_turn_digests.pop(prune_id, None)

        del self.branches[topic_id]
        self._verified_branch_digests.pop(topic_id, None)

        # Determine fallback active branch if deleting the active branch
        if (
            self.active_topic_id == topic_id
            or self.active_topic_id not in self.branches
        ):
            if parent_tid and parent_tid in self.branches:
                fallback_id = parent_tid
            else:
                fallback_id = max(
                    self.branches.values(),
                    key=lambda b: (b.last_active_at, b.topic_id),
                ).topic_id
            self.switch_active_branch(fallback_id)

        # Re-home any protected shared ancestor turns that still reference the deleted topic_id
        rehome_topic_id = (
            parent_tid
            if (parent_tid and parent_tid in self.branches)
            else (
                reparented_child_ids[0]
                if (reparented_child_ids and reparented_child_ids[0] in self.branches)
                else self.active_topic_id
            )
        )
        if rehome_topic_id and rehome_topic_id in self.branches:
            for t in self.turns.values():
                if t.topic_id == topic_id:
                    t.topic_id = rehome_topic_id

        object.__setattr__(self, "_cached_serialized_path", None)
        return self.active_topic_id

    def edit_turn_in_place(self, turn_id: str, new_content: str) -> ChatTurnNode:
        """Edits a turn's content in place after T48 secret scanning and defanging."""
        turn = self.turns.get(turn_id)
        if turn is None:
            raise KeyError(f"Turn not found: {turn_id}")
        safe_content = _sanitize_text_for_dag(new_content, max_len=16000)
        if not safe_content:
            raise ValueError("Turn content cannot be empty.")

        turn.content = safe_content
        turn.edited = True
        turn.updated_at = self._next_timestamp()
        turn.key_entities = _extract_topic_salience_terms(safe_content, max_terms=6)[:8]
        if turn.role == "assistant":
            turn.distilled_conclusion = extract_distilled_conclusion(safe_content)
        else:
            turn.distilled_conclusion = ""

        # Refresh branch summary if this turn is the active leaf or latest assistant turn
        branch = self.branches.get(turn.topic_id)
        if branch is not None:
            branch.last_active_at = turn.updated_at
            if turn.role == "assistant" and (
                branch.active_leaf_turn_id == turn_id or not branch.branch_summary
            ):
                branch.branch_summary = turn.distilled_conclusion or safe_content[:180]
            elif turn.role == "user" and not branch.branch_summary:
                branch.branch_summary = safe_content[:220]
        return turn

    def delete_turn(self, turn_id: str) -> Optional[str]:
        """Deletes a single turn and re-parents its direct children to the deleted turn's parent."""
        turn = self.turns.get(turn_id)
        if turn is None:
            raise KeyError(f"Turn not found: {turn_id}")

        parent_id = turn.parent_turn_id
        parent_key = self._parent_key(parent_id)

        # Remove deleted turn from its parent's child list and re-parent its direct children
        parent_children = self._children_by_parent.get(parent_key)
        if parent_children is not None:
            parent_children[:] = [cid for cid in parent_children if cid != turn_id]

        child_ids = self._children_by_parent.pop(turn_id, [])
        reparented_children: List[ChatTurnNode] = []
        for cid in child_ids:
            candidate = self.turns.get(cid)
            if candidate is not None and candidate.parent_turn_id == turn_id:
                candidate.parent_turn_id = parent_id
                reparented_children.append(candidate)
                if parent_children is None:
                    parent_children = self._children_by_parent.setdefault(
                        parent_key, []
                    )
                parent_children.append(cid)
        if parent_children is not None and not parent_children:
            self._children_by_parent.pop(parent_key, None)

        reparented_children.sort(
            key=lambda t: (t.created_at, self._turn_order.get(t.turn_id, 0), t.turn_id)
        )

        # Remove the turn before syncing branch paths
        del self.turns[turn_id]
        self._turn_order.pop(turn_id, None)
        self._verified_turn_digests.pop(turn_id, None)

        for branch in self.branches.values():
            selected_child_of_deleted = branch.selected_children.pop(turn_id, None)
            if branch.selected_children.get(parent_key) == turn_id:
                if (
                    selected_child_of_deleted
                    and selected_child_of_deleted in self.turns
                ):
                    branch.selected_children[parent_key] = selected_child_of_deleted
                elif reparented_children:
                    branch.selected_children[parent_key] = reparented_children[
                        -1
                    ].turn_id
                else:
                    # Fall back to another remaining sibling under parent_id if any
                    remaining_siblings = [
                        t
                        for cid in self._children_by_parent.get(parent_key, ())
                        if (t := self.turns.get(cid)) is not None
                        and t.parent_turn_id == parent_id
                        and (parent_id is not None or t.topic_id == branch.topic_id)
                    ]
                    if remaining_siblings:
                        remaining_siblings.sort(
                            key=lambda t: (
                                t.created_at,
                                self._turn_order.get(t.turn_id, 0),
                                t.turn_id,
                            )
                        )
                        branch.selected_children[parent_key] = remaining_siblings[
                            -1
                        ].turn_id
                    else:
                        branch.selected_children.pop(parent_key, None)

            if branch.root_turn_id == turn_id:
                branch.root_turn_id = parent_id
            if branch.active_leaf_turn_id == turn_id:
                if (
                    selected_child_of_deleted
                    and selected_child_of_deleted in self.turns
                ):
                    branch.active_leaf_turn_id = selected_child_of_deleted
                elif reparented_children:
                    branch.active_leaf_turn_id = reparented_children[-1].turn_id
                else:
                    branch.active_leaf_turn_id = parent_id

            if turn_id in branch.turn_ids:
                branch.turn_ids = [tid for tid in branch.turn_ids if tid != turn_id]
            self._sync_branch_path(branch)

        return parent_id

    def append_turn(
        self,
        topic_id: str,
        role: str,
        content: str,
        distilled_conclusion: str = "",
        touched_files: Optional[Sequence[str]] = None,
        key_entities: Optional[Sequence[str]] = None,
        uses_workspace: Optional[bool] = None,
        parent_turn_id: Any = _UNSET,
        model: str = "",
        compare_group_id: str = "",
        compare_telemetry: Optional[Dict[str, Any]] = None,
        select_as_active: bool = True,
    ) -> ChatTurnNode:
        role_norm = "user" if str(role).lower() == "user" else "assistant"
        safe_content = _sanitize_text_for_dag(content, max_len=16000)
        safe_conclusion = (
            _sanitize_text_for_dag(distilled_conclusion, max_len=450)
            if distilled_conclusion
            else (
                extract_distilled_conclusion(safe_content)
                if role_norm == "assistant"
                else ""
            )
        )
        branch = self.branches.get(topic_id)
        if branch is None:
            branch = self.spawn_branch(label=safe_content[:60] or "Topic")
            topic_id = branch.topic_id

        prev_leaf_id = branch.active_leaf_turn_id
        if parent_turn_id is _UNSET:
            resolved_parent_id = prev_leaf_id or (
                branch.turn_ids[-1] if branch.turn_ids else None
            )
        else:
            raw_pid = str(parent_turn_id).strip() if parent_turn_id is not None else ""
            resolved_parent_id = (
                raw_pid if (raw_pid and raw_pid in self.turns) else None
            )

        entities = (
            list(key_entities)
            if key_entities
            else _extract_topic_salience_terms(safe_content, max_terms=6)
        )
        safe_model = str(model or "").strip()[:128]
        safe_compare_gid = str(compare_group_id or "").strip()[:128]
        safe_compare_tel = (
            dict(compare_telemetry)
            if isinstance(compare_telemetry, dict) and compare_telemetry
            else None
        )
        turn = ChatTurnNode(
            turn_id=f"turn_{uuid.uuid4().hex[:10]}",
            parent_turn_id=resolved_parent_id,
            topic_id=topic_id,
            role=role_norm,
            content=safe_content,
            distilled_conclusion=safe_conclusion,
            key_entities=entities[:8],
            touched_files=[str(f) for f in (touched_files or ())][:12],
            created_at=self._next_timestamp(),
            model=safe_model,
            compare_group_id=safe_compare_gid,
            compare_telemetry=safe_compare_tel,
        )
        self.turns[turn.turn_id] = turn
        self._index_turn(turn.turn_id, resolved_parent_id)
        can_fast_append = (
            select_as_active
            and resolved_parent_id == prev_leaf_id
            and (
                (
                    resolved_parent_id is not None
                    and bool(branch.turn_ids)
                    and branch.turn_ids[-1] == resolved_parent_id
                )
                or (resolved_parent_id is None and not branch.turn_ids)
            )
        )
        parent_key = self._parent_key(resolved_parent_id)
        if not select_as_active:
            object.__setattr__(self, "_cached_serialized_path", None)
        elif can_fast_append:
            branch._set_scalar_preserving_wal_base("active_leaf_turn_id", turn.turn_id)
            branch._fast_append_turn_link(parent_key, turn.turn_id)
            object.__setattr__(branch, "_path_synced", True)
        else:
            branch.active_leaf_turn_id = turn.turn_id
            path = self._sync_branch_path(branch)
            self._record_path_selections(branch, path)
            object.__setattr__(self, "_cached_serialized_path", None)
        branch._set_scalar_preserving_wal_base("last_active_at", turn.created_at)
        if uses_workspace is True and not branch.uses_workspace:
            branch._set_scalar_preserving_wal_base("uses_workspace", True)

        # Update rolling centroid entities without duplicates
        if len(branch.centroid_terms) < 16:
            seen = {t.lower() for t in branch.centroid_terms}
            added_centroid = False
            for ent in entities:
                if ent.lower() not in seen and len(branch.centroid_terms) < 16:
                    seen.add(ent.lower())
                    list.append(branch.centroid_terms, ent)
                    added_centroid = True
            if added_centroid:
                branch._mark_dirty(preserve_wal_base=True)

        if safe_conclusion:
            branch._set_scalar_preserving_wal_base("branch_summary", safe_conclusion)
        elif role_norm == "user" and not branch.branch_summary:
            branch._set_scalar_preserving_wal_base("branch_summary", safe_content[:220])

        # Maintain O(1) cached serialized active path on linear appends
        cached_path = self.__dict__.get("_cached_serialized_path")
        if (
            can_fast_append
            and cached_path is not None
            and cached_path[0] == topic_id
            and len(self._children_by_parent.get(parent_key, ())) == 1
        ):
            item = turn.to_dict()
            item["sibling_index"] = 0
            item["sibling_count"] = 1
            item["sibling_ids"] = [turn.turn_id]
            cached_path[1].append(item)
        elif cached_path is not None:
            object.__setattr__(self, "_cached_serialized_path", None)
        return turn

    def get_branch_history(
        self, topic_id: Optional[str] = None, max_turns: int = 16
    ) -> List[Dict[str, str]]:
        path = self.get_active_path(topic_id=topic_id)
        if not path:
            return []
        out: List[Dict[str, str]] = []
        for node in path[-max(1, max_turns) :]:
            if node and node.content:
                out.append({"role": node.role, "content": node.content})
        return out

    def get_history_for_parent(
        self,
        parent_turn_id: Optional[str],
        *,
        include_parent: bool = True,
        max_turns: int = 16,
    ) -> List[Dict[str, str]]:
        """Builds model history along the ancestor chain up to `parent_turn_id`."""
        if not parent_turn_id or parent_turn_id not in self.turns:
            return []
        path = self.get_path_to_turn(parent_turn_id)
        if not include_parent and path:
            path = path[:-1]
        return [
            {"role": node.role, "content": node.content}
            for node in path[-max(1, max_turns) :]
            if node.content
        ]

    def list_branch_cards(self) -> List[Dict[str, Any]]:
        cards: List[Dict[str, Any]] = []
        for tid, b in sorted(
            self.branches.items(), key=lambda kv: kv[1].last_active_at, reverse=True
        ):
            if b.__dict__.get("_path_synced", False):
                turn_count = len(b.turn_ids)
            else:
                turn_count = len(self._sync_branch_path(b))
            cards.append(
                {
                    "topic_id": tid,
                    "label": b.label,
                    "status": "active" if tid == self.active_topic_id else b.status,
                    "domain": b.domain,
                    "turn_count": turn_count,
                    "uses_workspace": b.uses_workspace,
                    "centroid_terms": b.centroid_terms[:6],
                    "summary": b.branch_summary[:180],
                    "root_turn_id": b.root_turn_id,
                    "active_leaf_turn_id": b.active_leaf_turn_id,
                    "parent_topic_id": b.parent_topic_id,
                }
            )
        return cards

    def serialize_tree_response(self, *, include_turns: bool = False) -> Dict[str, Any]:
        """Serializes the active path with sibling metadata and branch cards for the UI."""
        cached_path = self.__dict__.get("_cached_serialized_path")
        active_tid = self.active_topic_id
        if (
            cached_path is not None
            and active_tid is not None
            and cached_path[0] == active_tid
        ):
            serialized_path = list(cached_path[1])
        else:
            active_path = self.get_active_path()
            serialized_path = []
            for node in active_path:
                siblings = self.get_siblings(node.turn_id, topic_id=active_tid)
                sibling_ids = [s.turn_id for s in siblings]
                try:
                    sibling_index = sibling_ids.index(node.turn_id)
                except ValueError:
                    sibling_index = 0
                    sibling_ids = [node.turn_id]
                item = node.to_dict()
                item["sibling_index"] = sibling_index
                item["sibling_count"] = len(sibling_ids)
                item["sibling_ids"] = sibling_ids
                serialized_path.append(item)
            if active_tid is not None:
                object.__setattr__(
                    self, "_cached_serialized_path", (active_tid, list(serialized_path))
                )
        out: Dict[str, Any] = {
            "success": True,
            "session_id": self.session_id,
            "active_topic_id": active_tid,
            "branches": self.list_branch_cards(),
            "active_path": serialized_path,
            "turn_count": len(self.turns),
            "has_turns": bool(self.turns),
        }
        if include_turns:
            out["turns"] = {tid: t.to_dict() for tid, t in self.turns.items()}
        return out

    @classmethod
    def from_legacy_messages(
        cls,
        session_id: str,
        messages: Sequence[Dict[str, Any]],
        title: str = "",
    ) -> "ConversationDAG":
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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": 2,
            "session_id": self.session_id,
            "active_topic_id": self.active_topic_id,
            "branches": {tid: b.to_dict() for tid, b in self.branches.items()},
            "turns": {tid: t.to_dict() for tid, t in self.turns.items()},
        }

    @classmethod
    def from_dict(
        cls, payload: Dict[str, Any], session_id: str = "default"
    ) -> "ConversationDAG":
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
    ) -> Tuple[
        List[Tuple[str, str, str]],
        List[Tuple[str, str]],
        List[Tuple[str, str, str]],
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

        staged_branches: List[Tuple[str, str, str]] = []
        staged_branch_patches: List[Tuple[str, str]] = []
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

        staged_turns: List[Tuple[str, str, str]] = []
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
        staged_branches: Sequence[Tuple[str, str, str]],
        staged_turns: Sequence[Tuple[str, str, str]],
        staged_branch_patches: Sequence[Tuple[str, str]] = (),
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
        flat_records: Optional[Dict[str, Dict[str, Any]]] = None,
        title: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> Tuple[Path, int]:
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

        parts: List[str] = [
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

        branch_entries: List[Tuple[str, str]] = []
        for tid, branch in self.branches.items():
            b_json = staged_branch_map.get(tid)
            if b_json is None:
                b_json = branch.__dict__.get("_cached_json")
                if b_json is None:
                    b_json = self._serialize_compact(branch.to_dict())
                    branch._mark_clean(b_json)
            branch_entries.append((tid, b_json))

        turn_entries: List[Tuple[str, str]] = []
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
        entry: Dict[str, Any],
        flat_records_out: Optional[Dict[str, Dict[str, Any]]] = None,
        wal_meta_out: Optional[Dict[str, Any]] = None,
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
    ) -> Tuple["ConversationDAG", Dict[str, Dict[str, Any]], Dict[str, Any], int, int]:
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

        flat_records: Dict[str, Dict[str, Any]] = {}
        wal_meta: Dict[str, Any] = {}
        wal_entries = 0
        wal_bytes = 0

        try:
            wal = cls.wal_path(base, clean_sid)
        except ValueError:
            wal = None

        if wal is not None and wal.is_file():
            try:
                cap = max(1, int(max_wal_bytes))
                raw_bytes: Optional[bytes] = None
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
    def load(cls, sessions_dir: Path, session_id: str) -> "ConversationDAG":
        dag, _, _, _, _ = cls.load_with_wal_metadata(sessions_dir, session_id)
        return dag
