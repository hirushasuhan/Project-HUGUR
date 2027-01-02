"""Internal core submodule for research.conversation_dag."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from research._conversation_dag_pkg.models import (
    _ROOT_PARENT_KEY,
    _UNSET,
    ChatTurnNode,
    TopicBranch,
    _RecordMap,
    _sanitize_text_for_dag,
    extract_distilled_conclusion,
)
from research.thinking_engine import _extract_topic_salience_terms


class _ConversationDAGCoreMixin:
    """Branching, turn management, and traversal mixin for ConversationDAG."""

    _dirty_branch_ids: set[str]
    _dirty_turn_ids: set[str]
    _deleted_branch_ids: set[str]
    _deleted_turn_ids: set[str]
    if TYPE_CHECKING:

        def _mark_branch_dirty(self, branch_id: str) -> None: ...
        def _mark_turn_dirty(self, turn_id: str) -> None: ...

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
        self.active_topic_id: str | None = None
        self.branches: dict[str, TopicBranch] = _RecordMap(self, is_branch=True)
        self.turns: dict[str, ChatTurnNode] = _RecordMap(self, is_branch=False)
        self._last_timestamp: float = 0.0
        self._children_by_parent: dict[str, list[str]] = {}
        self._turn_order: dict[str, int] = {}
        self._turn_order_counter: int = 0
        self._verified_turn_digests: dict[str, str] = {}
        self._verified_branch_digests: dict[str, str] = {}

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

    def _turn_order_map(self) -> dict[str, int]:
        """Returns insertion-order indices for turns to break equal-timestamp ties deterministically."""
        return dict(self._turn_order)

    @staticmethod
    def _parent_key(parent_turn_id: str | None) -> str:
        return parent_turn_id if parent_turn_id else _ROOT_PARENT_KEY

    def _index_turn(self, turn_id: str, parent_turn_id: str | None) -> None:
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

    def get_active_branch(self) -> TopicBranch | None:
        if self.active_topic_id and self.active_topic_id in self.branches:
            return self.branches[self.active_topic_id]
        return None

    def get_dormant_branches(self) -> list[TopicBranch]:
        return [
            b
            for tid, b in self.branches.items()
            if tid != self.active_topic_id and b.status != "archived"
        ]

    def spawn_branch(
        self,
        label: str,
        domain: str = "general_knowledge",
        parent_topic_id: str | None = None,
        uses_workspace: bool = False,
        centroid_terms: Sequence[str] | None = None,
        activate: bool = True,
        root_turn_id: str | None = None,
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

    def switch_active_branch(self, topic_id: str) -> TopicBranch | None:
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

    def get_path_to_turn(self, turn_id: str | None) -> list[ChatTurnNode]:
        """Returns the ancestor chain [root, ..., turn_id] with cycle protection."""
        if not turn_id or turn_id not in self.turns:
            return []
        path: list[ChatTurnNode] = []
        visited = set()
        cur_id: str | None = turn_id
        while cur_id and cur_id in self.turns and cur_id not in visited:
            visited.add(cur_id)
            node = self.turns[cur_id]
            path.append(node)
            cur_id = node.parent_turn_id
        path.reverse()
        return path

    def _sync_branch_path(self, branch: TopicBranch) -> list[ChatTurnNode]:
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

    def get_active_path(self, topic_id: str | None = None) -> list[ChatTurnNode]:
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
        self, turn_id: str, topic_id: str | None = None
    ) -> list[ChatTurnNode]:
        """Returns ordered sibling turns sharing the same parent_turn_id and role."""
        node = self.turns.get(turn_id)
        if node is None:
            return []
        parent_id = node.parent_turn_id
        parent_key = self._parent_key(parent_id)
        siblings: list[ChatTurnNode] = []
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
        self, parent_turn_id: str | None, prefer_topic_id: str | None = None
    ) -> list[ChatTurnNode]:
        parent_key = self._parent_key(parent_turn_id)
        children: list[ChatTurnNode] = []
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
        self, turn_id: str, topic_id: str | None = None
    ) -> list[ChatTurnNode]:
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
            next_node: ChatTurnNode | None = None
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
        label: str | None = None,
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

    def delete_branch(self, topic_id: str) -> str | None:
        """Deletes a non-sole TopicBranch, re-parents direct children, preserves shared ancestors, and activates a fallback branch if needed."""
        branch = self.branches.get(topic_id)
        if branch is None:
            raise KeyError(f"Branch not found: {topic_id}")
        if len(self.branches) <= 1:
            raise ValueError("Cannot delete the last remaining branch.")

        parent_tid = branch.parent_topic_id
        if parent_tid == topic_id or parent_tid not in self.branches:
            parent_tid = None

        reparented_child_ids: list[str] = []
        for tid, other in self.branches.items():
            if tid != topic_id and other.parent_topic_id == topic_id:
                other.parent_topic_id = parent_tid
                reparented_child_ids.append(tid)

        # Collect every turn reachable from any remaining branch or owned by another branch
        # so shared ancestor turns are never deleted.
        protected_turn_ids: set[str] = set()

        def _protect_ancestors(start_turn_id: str | None) -> None:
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

    def delete_turn(self, turn_id: str) -> str | None:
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
        reparented_children: list[ChatTurnNode] = []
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
        touched_files: Sequence[str] | None = None,
        key_entities: Sequence[str] | None = None,
        uses_workspace: bool | None = None,
        parent_turn_id: Any = _UNSET,
        model: str = "",
        compare_group_id: str = "",
        compare_telemetry: dict[str, Any] | None = None,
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
        self, topic_id: str | None = None, max_turns: int = 16
    ) -> list[dict[str, str]]:
        path = self.get_active_path(topic_id=topic_id)
        if not path:
            return []
        out: list[dict[str, str]] = []
        for node in path[-max(1, max_turns) :]:
            if node and node.content:
                out.append({"role": node.role, "content": node.content})
        return out

    def get_history_for_parent(
        self,
        parent_turn_id: str | None,
        *,
        include_parent: bool = True,
        max_turns: int = 16,
    ) -> list[dict[str, str]]:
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

    def list_branch_cards(self) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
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

    def serialize_tree_response(self, *, include_turns: bool = False) -> dict[str, Any]:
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
        out: dict[str, Any] = {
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
