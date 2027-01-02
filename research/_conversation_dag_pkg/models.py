"""Tracked containers, turn nodes, and topic branch models for research.conversation_dag."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from research import ingest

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
        on_mutate: Callable[[], None] | None = None,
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

    def insert(self, index: Any, item: Any) -> None:  # type: ignore[override]
        super().insert(index, item)
        self._notify()

    def pop(self, index: Any = -1) -> Any:  # type: ignore[override]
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

    def __iadd__(self, other: Any) -> _TrackedList:  # type: ignore[misc]
        res = super().__iadd__(other)
        self._notify()
        return res

    def __imul__(self, value: Any) -> _TrackedList:  # type: ignore[override,misc]
        res = super().__imul__(value)
        self._notify()
        return res


class _TrackedDict(dict):
    """Dict subclass that notifies its owning DAG record on any in-place mutation."""

    __slots__ = ("_on_mutate",)

    def __init__(
        self,
        mapping: Any = (),
        on_mutate: Callable[[], None] | None = None,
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

    def popitem(self) -> tuple[Any, Any]:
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

    def __ior__(self, other: Any) -> _TrackedDict:  # type: ignore[override,misc]
        res = super().__ior__(other)
        self._notify()
        return res


class _RecordMap(dict):
    """Dict subclass for ConversationDAG.branches / .turns that tracks dirty and deleted IDs."""

    __slots__ = ("_dag", "_is_branch")

    def __init__(self, dag: Any, is_branch: bool) -> None:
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
    parent_turn_id: str | None
    topic_id: str
    role: str  # "user" | "assistant"
    content: str
    distilled_conclusion: str = ""
    key_entities: list[str] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float | None = None
    edited: bool = False
    model: str = ""
    compare_group_id: str = ""
    compare_telemetry: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "_dirty", True)
        object.__setattr__(self, "_cached_json", None)
        object.__setattr__(self, "_cached_digest", None)
        object.__setattr__(self, "_owner_dag", None)
        object.__setattr__(self, "_owner_key", None)

    def _attach_dag(
        self,
        dag: Any,
        key: str | None = None,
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
        self, compact_json: str | None = None, digest: str | None = None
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

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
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
    parent_topic_id: str | None = None
    domain: str = "general_knowledge"
    centroid_terms: list[str] = field(default_factory=list)
    turn_ids: list[str] = field(default_factory=list)
    branch_summary: str = ""
    uses_workspace: bool = False
    last_active_at: float = field(default_factory=time.time)
    root_turn_id: str | None = None
    active_leaf_turn_id: str | None = None
    selected_children: dict[str, str] = field(default_factory=dict)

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
        dag: Any,
        key: str | None = None,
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
        compact_json: str | None = None,
        digest: str | None = None,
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

    def to_dict(self) -> dict[str, Any]:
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
