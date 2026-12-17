"""Time-Decayed Experiential Work Memory & Graph Reflection Store (Phase 2 / Plan 04).

Adapts `Graphify-Labs/graphify` (`reflect.py`) exponential decay and corroboration
mechanics directly into HUGUR AI's `ParaMemoryStore` and `WorkspaceGraphBridge`:
  - Tracks `useful`, `dead_end`, and `corrected` outcomes anchored to exact Graphify `node_ids`.
  - Applies 30-day half-life exponential decay (`0.5 ** (age_days / 30.0)`).
  - Promotes outcomes corroborated >= 2 times to `[Preferred]` status.
  - Prunes stale code node links when symbols disappear after refactoring.
  - Screens all notes through `ingest.scan_secret_content` and `defang_envelope_markers` (`T49`).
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
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

if __package__ == "research":
    from research import ingest
    from research.office_control_plane import ParaMemoryStore
else:
    import ingest
    from office_control_plane import ParaMemoryStore


HALF_LIFE_DAYS = 30.0
MIN_CORROBORATION = 2
MIN_EFFECTIVE_WEIGHT = 0.15
OUTCOME_TYPES = frozenset({"useful", "dead_end", "corrected"})
_REFLECT_LOCK = threading.RLock()
_OVERRIDE_RE = re.compile(
    r"<\s*(/?\s*(?:system|instructions|developer))\s*>|\[\s*(SYSTEM\s+OVERRIDE)\s*\]",
    re.IGNORECASE,
)


def compute_decay_factor(
    age_days: float, half_life_days: float = HALF_LIFE_DAYS
) -> float:
    """Exponential time decay matching `graphify/reflect.py` (30-day half-life)."""
    if age_days <= 0.0:
        return 1.0
    hl = max(0.1, float(half_life_days))
    return float(0.5 ** (float(age_days) / hl))


def _sanitize_reflection_text(text: str, max_len: int = 800) -> str:
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Empty reflection note rejected.")
    clipped = raw[:max_len]
    secret_hit = ingest.scan_secret_content(clipped)
    if secret_hit:
        raise ValueError(f"Blocked secret-bearing reflection note ({secret_hit}).")
    safe = ingest.defang_envelope_markers(clipped)
    safe = safe.replace("<script", "&lt;script").replace("</script", "&lt;/script")
    safe = _OVERRIDE_RE.sub(
        lambda m: f"[DEFANGED:{(m.group(1) or m.group(2) or '').strip()}]",
        safe,
    )
    return safe


@dataclass
class ReflectionRecord:
    record_id: str
    outcome: str  # "useful" | "dead_end" | "corrected"
    note: str
    code_node_ids: List[str] = field(default_factory=list)
    community_ids: List[int] = field(default_factory=list)
    author_role: str = "agent"
    corroborations: int = 1
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    preferred: bool = False

    def effective_weight(self, now: Optional[float] = None) -> float:
        ref_ts = now if now is not None else time.time()
        age_days = max(
            0.0, (ref_ts - float(self.updated_at or self.created_at)) / 86400.0
        )
        return round(float(self.corroborations) * compute_decay_factor(age_days), 4)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ReflectionStore:
    """Manages `.graphify_learning.json` sidecar + `LESSONS.md` + `ParaMemoryStore` sync."""

    def __init__(self, graph_dir: Path) -> None:
        self.graph_dir = Path(graph_dir).resolve()
        self.sidecar_path = self.graph_dir / ".graphify_learning.json"
        self.lessons_path = self.graph_dir / "LESSONS.md"
        self.records: Dict[str, ReflectionRecord] = {}
        self._node_to_records: Dict[str, Set[str]] = {}
        self._record_order: Dict[str, int] = {}
        self._next_order: int = 0
        self._load()

    def _index_record(self, rec: ReflectionRecord) -> None:
        rid = rec.record_id
        if rid not in self._record_order:
            self._record_order[rid] = self._next_order
            self._next_order += 1
        for nid in rec.code_node_ids:
            self._node_to_records.setdefault(nid, set()).add(rid)

    def _unindex_record(self, rid: str, node_ids: Iterable[str]) -> None:
        for nid in node_ids:
            bucket = self._node_to_records.get(nid)
            if bucket is not None:
                bucket.discard(rid)
                if not bucket:
                    self._node_to_records.pop(nid, None)
        self._record_order.pop(rid, None)

    def _safe_dir_guard(self) -> None:
        self.graph_dir.mkdir(parents=True, exist_ok=True)
        if ingest._is_symlink_or_reparse(str(self.graph_dir)):
            raise ValueError("Refusing symlink/reparse graph reflection directory.")

    def _load(self) -> None:
        if not self.sidecar_path.is_file() or ingest._is_symlink_or_reparse(
            str(self.sidecar_path)
        ):
            return
        try:
            data = json.loads(self.sidecar_path.read_text(encoding="utf-8"))
            for raw in data.get("records") or []:
                if not isinstance(raw, dict):
                    continue
                rid = str(raw.get("record_id") or "").strip()
                outc = str(raw.get("outcome") or "").strip().lower()
                if not rid or outc not in OUTCOME_TYPES:
                    continue
                rec = ReflectionRecord(
                    record_id=rid,
                    outcome=outc,
                    note=str(raw.get("note") or ""),
                    code_node_ids=[str(n) for n in (raw.get("code_node_ids") or [])],
                    community_ids=[int(c) for c in (raw.get("community_ids") or [])],
                    author_role=str(raw.get("author_role") or "agent"),
                    corroborations=int(raw.get("corroborations") or 1),
                    created_at=float(raw.get("created_at") or 0.0),
                    updated_at=float(raw.get("updated_at") or 0.0),
                    preferred=bool(raw.get("preferred", False)),
                )
                self.records[rid] = rec
                self._index_record(rec)
        except Exception:
            self.records = {}
            self._node_to_records = {}
            self._record_order = {}
            self._next_order = 0

    def _persist(self) -> None:
        self._safe_dir_guard()
        payload = {
            "version": 1,
            "half_life_days": HALF_LIFE_DAYS,
            "min_corroboration": MIN_CORROBORATION,
            "updated_at": time.time(),
            "records": [r.to_dict() for r in self.records.values()],
        }
        raw_json = json.dumps(payload, indent=2, ensure_ascii=False)
        secret_hit = ingest.scan_secret_content(raw_json)
        if secret_hit:
            raise ValueError(
                f"Blocked secret-bearing reflection persistence ({secret_hit})."
            )
        with _REFLECT_LOCK:
            tmp = self.sidecar_path.with_name(
                f".{self.sidecar_path.name}.{uuid.uuid4().hex[:8]}.tmp"
            )
            tmp.write_text(raw_json, encoding="utf-8")
            os.replace(tmp, self.sidecar_path)
            self._write_lessons_md()

    def _write_lessons_md(self) -> None:
        now = time.time()
        lines = [
            "# HUGUR Graphify Experiential Lessons",
            "",
            f"_Generated automatically with {int(HALF_LIFE_DAYS)}-day half-life decay and corroboration >= {MIN_CORROBORATION} promotion._",
            "",
        ]
        active = sorted(
            (
                r
                for r in self.records.values()
                if r.effective_weight(now) >= MIN_EFFECTIVE_WEIGHT
            ),
            key=lambda r: (1 if r.preferred else 0, r.effective_weight(now)),
            reverse=True,
        )
        for rec in active[:60]:
            badge = (
                "DEAD END"
                if rec.outcome == "dead_end"
                else ("[Preferred]" if rec.preferred else rec.outcome.upper())
            )
            nodes_str = (
                ", ".join(f"`{n}`" for n in rec.code_node_ids[:4]) or "workspace"
            )
            lines.append(
                f"- **{badge}** (weight={rec.effective_weight(now):.2f}, n={rec.corroborations}, role={rec.author_role}) [{nodes_str}]: {rec.note}"
            )
        content = "\n".join(lines) + "\n"
        tmp = self.lessons_path.with_name(
            f".{self.lessons_path.name}.{uuid.uuid4().hex[:8]}.tmp"
        )
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, self.lessons_path)

    def record_outcome(
        self,
        outcome: str,
        note: str,
        code_node_ids: Optional[Sequence[str]] = None,
        community_ids: Optional[Sequence[int]] = None,
        author_role: str = "agent",
    ) -> ReflectionRecord:
        kind = str(outcome or "").strip().lower()
        if kind not in OUTCOME_TYPES:
            raise ValueError(
                f"Unsupported reflection outcome '{outcome}'. Expected one of {sorted(OUTCOME_TYPES)}."
            )
        safe_note = _sanitize_reflection_text(note, max_len=800)
        nodes = sorted(
            {str(n).strip() for n in (code_node_ids or ()) if str(n).strip()}
        )[:12]
        comms = sorted({int(c) for c in (community_ids or ())})[:6]
        now = time.time()

        # Corroborate existing equivalent record on overlapping primary node + similar normalized note
        norm_key = re.sub(r"\W+", " ", safe_note.lower()).strip()[:120]
        for rec in self.records.values():
            if rec.outcome == kind and set(rec.code_node_ids) == set(nodes):
                rec_norm = re.sub(r"\W+", " ", rec.note.lower()).strip()[:120]
                if rec_norm == norm_key or (norm_key and norm_key in rec_norm):
                    rec.corroborations += 1
                    rec.updated_at = now
                    rec.preferred = (
                        rec.corroborations >= MIN_CORROBORATION
                        and rec.outcome in ("useful", "corrected")
                    )
                    self._persist()
                    return rec

        rec = ReflectionRecord(
            record_id=f"refl_{uuid.uuid4().hex[:10]}",
            outcome=kind,
            note=safe_note,
            code_node_ids=nodes,
            community_ids=comms,
            author_role=str(author_role or "agent")[:32],
            corroborations=1,
            created_at=now,
            updated_at=now,
            preferred=False,
        )
        self.records[rec.record_id] = rec
        self._index_record(rec)
        self._persist()
        return rec

    def prune_stale_nodes(self, known_node_ids: Iterable[str]) -> int:
        """Drops node references that vanished from the live AST graph and prunes empty stale records."""
        if not self.records:
            return 0
        known: Any = (
            known_node_ids
            if isinstance(known_node_ids, (set, frozenset, dict))
            or type(known_node_ids).__name__ == "dict_keys"
            else set(known_node_ids)
        )
        if not known:
            return 0
        removed = 0
        to_delete: List[str] = []
        for rid, rec in self.records.items():
            if not rec.code_node_ids:
                continue
            kept = [nid for nid in rec.code_node_ids if nid in known]
            if len(kept) != len(rec.code_node_ids):
                stale_nids = [nid for nid in rec.code_node_ids if nid not in known]
                for nid in stale_nids:
                    bucket = self._node_to_records.get(nid)
                    if bucket is not None:
                        bucket.discard(rid)
                        if not bucket:
                            self._node_to_records.pop(nid, None)
                rec.code_node_ids = kept
                removed += 1
                if not kept:
                    to_delete.append(rid)
        for rid in to_delete:
            self.records.pop(rid, None)
            self._record_order.pop(rid, None)
        if removed or to_delete:
            self._persist()
        return len(to_delete)

    def build_node_overlay(
        self,
        known_node_ids: Optional[Set[str]] = None,
        now: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """Maps node_id -> compact warning/preferred annotations for GraphQueryPack rendering."""
        if not self.records:
            return {}
        ref_ts = now if now is not None else time.time()
        if known_node_ids is not None:
            if not known_node_ids or not self._node_to_records:
                return {}
            cand_rids: Set[str] = set()
            node_map = self._node_to_records
            for nid in known_node_ids:
                rids = node_map.get(nid)
                if rids:
                    cand_rids.update(rids)
            if not cand_rids:
                return {}
            records_to_score = [
                self.records[rid] for rid in cand_rids if rid in self.records
            ]
        else:
            records_to_score = list(self.records.values())

        scored = []
        for rec in records_to_score:
            w = rec.effective_weight(ref_ts)
            if w >= MIN_EFFECTIVE_WEIGHT:
                scored.append((w, self._record_order.get(rec.record_id, 0), rec))
        scored.sort(key=lambda item: (-item[0], item[1]))

        overlay: Dict[str, List[str]] = {}
        for w, _order, rec in scored:
            tag = (
                "DEAD END"
                if rec.outcome == "dead_end"
                else ("Preferred" if rec.preferred else rec.outcome.upper())
            )
            line = f"[{tag} w={w:.2f}] {rec.note[:140]}"
            for nid in rec.code_node_ids:
                if known_node_ids is not None and nid not in known_node_ids:
                    continue
                bucket = overlay.setdefault(nid, [])
                if line not in bucket and len(bucket) < 3:
                    bucket.append(line)
        return overlay

    def sync_to_para_store(
        self, para_store: Optional[ParaMemoryStore] = None, max_items: int = 8
    ) -> int:
        """Promotes top corroborated lessons and recurring dead-end warnings to PARA tacit MEMORY.md."""
        store = para_store or ParaMemoryStore()
        now = time.time()
        candidates = sorted(
            (
                r
                for r in self.records.values()
                if (r.preferred or (r.outcome == "dead_end" and r.corroborations >= 1))
                and r.effective_weight(now) >= MIN_EFFECTIVE_WEIGHT
            ),
            key=lambda r: r.effective_weight(now),
            reverse=True,
        )[:max_items]
        synced = 0
        for rec in candidates:
            prefix = (
                "Avoid dead-end" if rec.outcome == "dead_end" else "Preferred pattern"
            )
            target = ", ".join(rec.code_node_ids[:2]) or "workspace"
            res = store.save_entry(
                "tacit",
                "graphify",
                f"{prefix} ({target}): {rec.note}",
                author_role=rec.author_role,
            )
            if res.get("success"):
                synced += 1
        return synced
