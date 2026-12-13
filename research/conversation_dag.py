"""Topic-Branched Conversation DAG & Secret-Screened Session Persistence (Phase 1 / Plan 03).

Replaces flat linear history windows with a topic-scoped DAG (`TopicBranch` + `ChatTurnNode`)
so mid-chat unrelated side-questions spawn isolated branches without contaminating ongoing
engineering or research threads, while retaining seamless branch resumption.

Security (`T48`): All persisted branch labels, conclusions, and turn contents pass through
`ingest.scan_secret_content` (fail-closed rejection) and `ingest.defang_envelope_markers`
before atomic JSON serialization.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
            last_active_at=time.time(),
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
        target.last_active_at = time.time()
        self.active_topic_id = topic_id
        return target

    def append_turn(
        self,
        topic_id: str,
        role: str,
        content: str,
        distilled_conclusion: str = "",
        touched_files: Optional[Sequence[str]] = None,
        key_entities: Optional[Sequence[str]] = None,
        uses_workspace: Optional[bool] = None,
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

        parent_id = branch.turn_ids[-1] if branch.turn_ids else None
        entities = (
            list(key_entities)
            if key_entities
            else _extract_topic_salience_terms(safe_content, max_terms=6)
        )
        turn = ChatTurnNode(
            turn_id=f"turn_{uuid.uuid4().hex[:10]}",
            parent_turn_id=parent_id,
            topic_id=topic_id,
            role=role_norm,
            content=safe_content,
            distilled_conclusion=safe_conclusion,
            key_entities=entities[:8],
            touched_files=[str(f) for f in (touched_files or ())][:12],
            created_at=time.time(),
        )
        self.turns[turn.turn_id] = turn
        branch.turn_ids.append(turn.turn_id)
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
        tid = topic_id or self.active_topic_id
        if not tid or tid not in self.branches:
            return []
        branch = self.branches[tid]
        out: List[Dict[str, str]] = []
        for turn_id in branch.turn_ids[-max(1, max_turns) :]:
            node = self.turns.get(turn_id)
            if node and node.content:
                out.append({"role": node.role, "content": node.content})
        return out

    def list_branch_cards(self) -> List[Dict[str, Any]]:
        cards: List[Dict[str, Any]] = []
        for tid, b in sorted(
            self.branches.items(), key=lambda kv: kv[1].last_active_at, reverse=True
        ):
            cards.append(
                {
                    "topic_id": tid,
                    "label": b.label,
                    "status": b.status,
                    "domain": b.domain,
                    "turn_count": len(b.turn_ids),
                    "uses_workspace": b.uses_workspace,
                    "centroid_terms": b.centroid_terms[:6],
                    "summary": b.branch_summary[:180],
                }
            )
        return cards

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": 1,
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
        for tid, raw_b in (payload.get("branches") or {}).items():
            if isinstance(raw_b, dict):
                dag.branches[tid] = TopicBranch(
                    topic_id=str(raw_b.get("topic_id") or tid),
                    label=str(raw_b.get("label") or "Topic"),
                    status=str(raw_b.get("status") or "dormant"),
                    parent_topic_id=raw_b.get("parent_topic_id"),
                    domain=str(raw_b.get("domain") or "general_knowledge"),
                    centroid_terms=list(raw_b.get("centroid_terms") or []),
                    turn_ids=list(raw_b.get("turn_ids") or []),
                    branch_summary=str(raw_b.get("branch_summary") or ""),
                    uses_workspace=bool(raw_b.get("uses_workspace", False)),
                    last_active_at=float(raw_b.get("last_active_at") or 0.0),
                )
        for tid, raw_t in (payload.get("turns") or {}).items():
            if isinstance(raw_t, dict):
                dag.turns[tid] = ChatTurnNode(
                    turn_id=str(raw_t.get("turn_id") or tid),
                    parent_turn_id=raw_t.get("parent_turn_id"),
                    topic_id=str(raw_t.get("topic_id") or ""),
                    role=str(raw_t.get("role") or "user"),
                    content=str(raw_t.get("content") or ""),
                    distilled_conclusion=str(raw_t.get("distilled_conclusion") or ""),
                    key_entities=list(raw_t.get("key_entities") or []),
                    touched_files=list(raw_t.get("touched_files") or []),
                    created_at=float(raw_t.get("created_at") or 0.0),
                )
        if dag.active_topic_id not in dag.branches and dag.branches:
            dag.active_topic_id = next(iter(dag.branches))
        return dag

    def save(self, sessions_dir: Path) -> Path:
        base = Path(sessions_dir).resolve()
        base.mkdir(parents=True, exist_ok=True)
        target = (base / f"{self.session_id}_dag.json").resolve()
        if not target.is_relative_to(base) or ingest._is_symlink_or_reparse(
            str(target)
        ):
            raise ValueError("Unsafe DAG session path rejected.")
        payload = self.to_dict()
        # Re-screen serialized snapshot fail-closed before touching disk (T48)
        raw_json = json.dumps(payload, indent=2, ensure_ascii=False)
        secret_hit = ingest.scan_secret_content(raw_json)
        if secret_hit:
            raise ValueError(f"Blocked secret-bearing DAG write ({secret_hit}).")
        with _DAG_LOCK:
            tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(raw_json, encoding="utf-8")
            os.replace(tmp, target)
        return target

    @classmethod
    def load(cls, sessions_dir: Path, session_id: str) -> "ConversationDAG":
        clean_sid = (
            re.sub(r"[^a-zA-Z0-9_\-]", "_", (session_id or "default").strip())
            or "default"
        )
        base = Path(sessions_dir).resolve()
        target = (base / f"{clean_sid}_dag.json").resolve()
        if (
            not target.is_relative_to(base)
            or ingest._is_symlink_or_reparse(str(target))
            or not target.is_file()
        ):
            return cls(session_id=clean_sid)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return cls.from_dict(payload, session_id=clean_sid)
        except Exception:
            pass
        return cls(session_id=clean_sid)
