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
from typing import Any, Dict, List, Optional, Sequence, Tuple

if __package__ == "research":
    from research import ingest
    from research.thinking_engine import _extract_topic_salience_terms
else:
    import ingest
    from thinking_engine import _extract_topic_salience_terms


_DAG_LOCK = threading.RLock()
_TAG_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_OVERRIDE_TAG_RE = re.compile(
    r"<\s*(/?\s*(?:system|instructions|developer))\s*>|\[\s*(SYSTEM\s+OVERRIDE)\s*\]",
    re.IGNORECASE,
)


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

    def to_dict(self) -> Dict[str, Any]:
        return {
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
        self.session_id: str = clean_sid
        self.active_topic_id: Optional[str] = None
        self.branches: Dict[str, TopicBranch] = {}
        self.turns: Dict[str, ChatTurnNode] = {}
        self._last_timestamp: float = 0.0
        self._children_by_parent: Dict[str, List[str]] = {}
        self._turn_order: Dict[str, int] = {}
        self._turn_order_counter: int = 0
        self._verified_turn_digests: Dict[str, str] = {}
        self._verified_branch_digests: Dict[str, str] = {}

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
        """Records digests for records already persisted on disk so incremental saves skip rescanning them."""
        self._verified_branch_digests = {
            tid: self._record_digest(self._serialize_compact(b.to_dict()))
            for tid, b in self.branches.items()
        }
        self._verified_turn_digests = {
            tid: self._record_digest(self._serialize_compact(t.to_dict()))
            for tid, t in self.turns.items()
        }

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
        if self.active_topic_id and self.active_topic_id in self.branches:
            self.branches[self.active_topic_id].status = "dormant"
        target = self.branches[topic_id]
        target.status = "active"
        target.last_active_at = self._next_timestamp()
        self.active_topic_id = topic_id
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
        """Keeps branch.turn_ids aligned with the branch's active leaf path."""
        if branch.active_leaf_turn_id and branch.active_leaf_turn_id in self.turns:
            path = self.get_path_to_turn(branch.active_leaf_turn_id)
            branch.turn_ids = [n.turn_id for n in path]
            return path
        # Legacy fallback: derive path from existing turn_ids
        valid_nodes = [self.turns[tid] for tid in branch.turn_ids if tid in self.turns]
        if valid_nodes:
            branch.active_leaf_turn_id = valid_nodes[-1].turn_id
            branch.turn_ids = [n.turn_id for n in valid_nodes]
        else:
            branch.active_leaf_turn_id = None
            branch.turn_ids = []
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
        )
        self.turns[turn.turn_id] = turn
        self._index_turn(turn.turn_id, resolved_parent_id)
        branch.active_leaf_turn_id = turn.turn_id
        can_fast_append = resolved_parent_id == prev_leaf_id and (
            (
                resolved_parent_id is not None
                and bool(branch.turn_ids)
                and branch.turn_ids[-1] == resolved_parent_id
            )
            or (resolved_parent_id is None and not branch.turn_ids)
        )
        if can_fast_append:
            branch.turn_ids.append(turn.turn_id)
            branch.selected_children[self._parent_key(resolved_parent_id)] = (
                turn.turn_id
            )
        else:
            path = self._sync_branch_path(branch)
            self._record_path_selections(branch, path)
        branch.last_active_at = turn.created_at
        if uses_workspace is True:
            branch.uses_workspace = True

        # Update rolling centroid entities without duplicates
        seen = {t.lower() for t in branch.centroid_terms}
        for ent in entities:
            if ent.lower() not in seen and len(branch.centroid_terms) < 16:
                seen.add(ent.lower())
                branch.centroid_terms.append(ent)

        if safe_conclusion:
            branch.branch_summary = safe_conclusion
        elif role_norm == "user" and not branch.branch_summary:
            branch.branch_summary = safe_content[:220]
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
            path = self._sync_branch_path(b)
            cards.append(
                {
                    "topic_id": tid,
                    "label": b.label,
                    "status": "active" if tid == self.active_topic_id else b.status,
                    "domain": b.domain,
                    "turn_count": len(path),
                    "uses_workspace": b.uses_workspace,
                    "centroid_terms": b.centroid_terms[:6],
                    "summary": b.branch_summary[:180],
                    "root_turn_id": b.root_turn_id,
                    "active_leaf_turn_id": b.active_leaf_turn_id,
                    "parent_topic_id": b.parent_topic_id,
                }
            )
        return cards

    def serialize_tree_response(self) -> Dict[str, Any]:
        """Serializes the active path with sibling metadata and branch cards for the UI."""
        active_path = self.get_active_path()
        serialized_path: List[Dict[str, Any]] = []
        for node in active_path:
            siblings = self.get_siblings(node.turn_id, topic_id=self.active_topic_id)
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
        return {
            "success": True,
            "session_id": self.session_id,
            "active_topic_id": self.active_topic_id,
            "branches": self.list_branch_cards(),
            "active_path": serialized_path,
            "turns": {tid: t.to_dict() for tid, t in self.turns.items()},
        }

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
                )
                dag.turns[tid] = node
                dag._index_turn(tid, node.parent_turn_id)
        dag._last_timestamp = max_ts
        if dag.active_topic_id not in dag.branches and dag.branches:
            dag.active_topic_id = next(iter(dag.branches))
        for b in dag.branches.values():
            dag._sync_branch_path(b)
        return dag

    def save(self, sessions_dir: Path) -> Path:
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

        # Screen top-level metadata fail-closed (T48)
        meta_json = self._serialize_compact(
            {"session_id": self.session_id, "active_topic_id": self.active_topic_id}
        )
        meta_hit = ingest.scan_secret_content(meta_json)
        if meta_hit:
            raise ValueError(f"Blocked secret-bearing DAG write ({meta_hit}).")

        # Incrementally screen only new or mutated branch and turn records (T48)
        branch_entries: List[Tuple[str, str]] = []
        new_branch_digests: Dict[str, str] = {}
        for tid, branch in self.branches.items():
            b_json = self._serialize_compact(branch.to_dict())
            b_digest = self._record_digest(b_json)
            if self._verified_branch_digests.get(tid) != b_digest:
                secret_hit = ingest.scan_secret_content(b_json)
                if secret_hit:
                    raise ValueError(
                        f"Blocked secret-bearing DAG write ({secret_hit})."
                    )
            new_branch_digests[tid] = b_digest
            branch_entries.append((tid, b_json))

        turn_entries: List[Tuple[str, str]] = []
        new_turn_digests: Dict[str, str] = {}
        for tid, turn in self.turns.items():
            t_json = self._serialize_compact(turn.to_dict())
            t_digest = self._record_digest(t_json)
            if self._verified_turn_digests.get(tid) != t_digest:
                secret_hit = ingest.scan_secret_content(t_json)
                if secret_hit:
                    raise ValueError(
                        f"Blocked secret-bearing DAG write ({secret_hit})."
                    )
            new_turn_digests[tid] = t_digest
            turn_entries.append((tid, t_json))

        # Assemble compact v2 JSON payload without re-serializing individual records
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

        self._verified_branch_digests = new_branch_digests
        self._verified_turn_digests = new_turn_digests

        with _DAG_LOCK:
            tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(raw_json, encoding="utf-8")
            for attempt in range(4):
                try:
                    os.replace(tmp, target)
                    break
                except PermissionError:
                    if attempt == 3:
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise
                    time.sleep(0.02 * (attempt + 1))
        return target

    @classmethod
    def load(cls, sessions_dir: Path, session_id: str) -> "ConversationDAG":
        clean_sid = (
            re.sub(r"[^a-zA-Z0-9_\-]", "_", (session_id or "default").strip())
            or "default"
        )
        raw_sessions_dir = Path(sessions_dir)
        if ingest._is_symlink_or_reparse(str(raw_sessions_dir)):
            return cls(session_id=clean_sid)
        base = raw_sessions_dir.resolve()
        raw_target = base / f"{clean_sid}_dag.json"
        if ingest._is_symlink_or_reparse(str(raw_target)):
            return cls(session_id=clean_sid)
        target = raw_target.resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return cls(session_id=clean_sid)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                dag = cls.from_dict(payload, session_id=clean_sid)
                dag._seed_verified_digests()
                return dag
        except Exception:
            pass
        return cls(session_id=clean_sid)
