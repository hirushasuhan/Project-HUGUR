"""Virtual Software Office Control Plane for HUGUR AI.

Applies organizational orchestration patterns studied from Paperclip (`paperclipai/paperclip`):
  1. Org Chart & Lifecycle (`OrgRoster`): reporting lines, AGENTS.md-style
     charters, per-role attached skills, custom specialist hiring, and independent pause holds.
  2. Atomic Ticket Board (`SprintTicket`, `TicketBoard`): goal ancestry, single-assignee
     atomic checkout (conflict fails closed), dependency blockers (`blocked_by`) with
     cycle detection, wake reasons, and first-class work products.
  3. Budget Guardrails (`BudgetPolicy`): per-sprint & per-role step/token ceilings with
     80% warning alert and 100% automatic pause hold to prevent runaway loops.
  4. Scheduled Routines (`OfficeControlPlane`): recurring office tasks with
     workspace mtime activity-gating so idle projects waste zero compute.
  5. File-based PARA Organizational Memory (`ParaMemoryStore`): Projects, Areas, Resources,
     Archives, daily notes (`YYYY-MM-DD.md`), and tacit lessons (`MEMORY.md`), screened
     with secret scanning and envelope defanging before persistence.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from research import ingest
    from research.atomic_io import (
        atomic_write_json as _shared_atomic_write_json,
    )
    from research.atomic_io import (
        atomic_write_text as _shared_atomic_write_text,
    )
except ModuleNotFoundError:
    import ingest
    from atomic_io import (
        atomic_write_json as _shared_atomic_write_json,
    )
    from atomic_io import (
        atomic_write_text as _shared_atomic_write_text,
    )


_LOCK = threading.RLock()

TICKET_STATUSES = frozenset(
    {"todo", "in_progress", "in_review", "done", "blocked", "cancelled"}
)
TICKET_PRIORITIES = frozenset({"critical", "high", "medium", "low"})
LIFECYCLE_STATES = frozenset({"ready", "working", "paused", "blocked", "terminated"})
PARA_CATEGORIES = frozenset(
    {"projects", "areas", "resources", "archives", "tacit", "daily"}
)
ROUTINE_CADENCES = frozenset({"manual", "hourly", "daily", "weekly"})
VALID_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{1,47}$")


def _default_office_dir() -> Path:
    env_dir = (
        os.environ.get("HUGUR_OFFICE_DIR") or os.environ.get("PAI_CONFIG_DIR") or ""
    ).strip()
    if env_dir:
        return Path(env_dir) / "office"
    return Path.home() / ".pai" / "office"


def _atomic_write_json(target: Path, payload: Any) -> None:
    _shared_atomic_write_json(target, payload, indent=2, ensure_ascii=False)


def _atomic_write_text(target: Path, text: str) -> None:
    _shared_atomic_write_text(target, text)


def _sanitize_durable_text(text: str, max_len: int = 4000) -> Tuple[bool, str, str]:
    """Screen text with secret scanner and defang envelope/HTML injection markers."""
    raw = str(text or "").strip()
    if not raw:
        return False, "", "Empty content rejected."
    clipped = raw[:max_len]
    hit = ingest.scan_secret_content(clipped)
    if hit:
        return (
            False,
            "",
            f"Blocked durable persistence: potential secret detected ({hit}).",
        )
    safe = ingest.defang_envelope_markers(clipped)
    safe = safe.replace("<script", "&lt;script").replace("</script", "&lt;/script")
    safe = re.sub(
        r"<\s*(/?\s*(?:system|instructions|developer))\s*>|\[\s*(SYSTEM\s+OVERRIDE)\s*\]",
        lambda m: f"[DEFANGED:{(m.group(1) or m.group(2) or '').strip()}]",
        safe,
        flags=re.IGNORECASE,
    )
    return True, safe, ""


def default_org_roster() -> Dict[str, Dict[str, Any]]:
    """Return baseline 7-role Software Office Org Chart with reporting lines & charters."""
    return {
        "project_manager": {
            "role": "project_manager",
            "title": "Product & Project Manager",
            "badge": "PM",
            "reports_to": "user",
            "charter": "Owns goal decomposition, ticket assignment, dependency management, budget discipline, and final sprint sign-off.",
            "desired_skills": ["first-reader", "scope-creep-detector"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "explorer": {
            "role": "explorer",
            "title": "Codebase Scout & Explorer",
            "badge": "EX",
            "reports_to": "project_manager",
            "charter": "Performs fast read-only symbol discovery, architecture mapping, and workspace health checks with cited paths.",
            "desired_skills": ["commit-archaeologist", "first-reader"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "planner": {
            "role": "planner",
            "title": "Software Architect & Planner",
            "badge": "AR",
            "reports_to": "project_manager",
            "charter": "Produces Work Breakdown Structures, critical file lists, schema contracts, and risk boundaries before coding starts.",
            "desired_skills": ["thinking-out-loud", "advisor-orchestrator-worker"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "specialist_developer": {
            "role": "specialist_developer",
            "title": "UI, Canvas & Domain Specialist",
            "badge": "SP",
            "reports_to": "senior_developer",
            "charter": "Designs responsive UI layouts, shaders, procedural audio, and clean modular frontend/domain helpers.",
            "desired_skills": ["frontend-ui-craft"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "senior_developer": {
            "role": "senior_developer",
            "title": "Principal Software Engineer",
            "badge": "SD",
            "reports_to": "project_manager",
            "charter": "Implements complete, modular, runnable application code with explicit edge-case guards and clean helper reuse.",
            "desired_skills": ["dependency-doctor", "scope-creep-detector"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "qa_engineer": {
            "role": "qa_engineer",
            "title": "Lead QA & Reality Checker",
            "badge": "QA",
            "reports_to": "project_manager",
            "charter": "Audits syntax, static security CWEs, functional invariants, and rejects stub/incomplete deliverables.",
            "desired_skills": ["rag-failure-diagnostics"],
            "lifecycle_state": "ready",
            "custom": False,
        },
        "debugger": {
            "role": "debugger",
            "title": "Runtime Debug Specialist",
            "badge": "DB",
            "reports_to": "senior_developer",
            "charter": "Forms falsifiable hypotheses for failing behavior, proposes minimal fixes, and escalates blocking domain issues cleanly.",
            "desired_skills": ["commit-archaeologist"],
            "lifecycle_state": "ready",
            "custom": False,
        },
    }


@dataclass
class SprintTicket:
    """Atomic unit of assignable work with Paperclip checkout locks & dependency blockers."""

    ticket_id: str
    title: str
    description: str = ""
    status: str = "todo"  # todo | in_progress | in_review | done | blocked | cancelled
    priority: str = "medium"
    assignee_role: str = "senior_developer"
    parent_id: Optional[str] = None
    goal_title: str = ""
    checked_out_by: Optional[str] = None
    checkout_run_id: Optional[str] = None
    wake_reason: str = "assigned"
    blocked_by: List[str] = field(default_factory=list)
    artifacts: List[str] = field(default_factory=list)
    comments: List[Dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TicketBoard:
    """Thread-safe ticket board supporting atomic checkout, blockers, and cycle prevention."""

    def __init__(self, goal_title: str = "", run_id: str = "") -> None:
        self.goal_title = (goal_title or "").strip()
        self.run_id = (run_id or f"run_{uuid.uuid4().hex[:8]}").strip()
        self._seq = 0
        self._tickets: Dict[str, SprintTicket] = {}
        self._lock = threading.RLock()

    def get_ticket(self, ticket_id: str) -> Optional[SprintTicket]:
        with self._lock:
            return self._tickets.get(ticket_id)

    def create_ticket(
        self,
        title: str,
        assignee_role: str = "senior_developer",
        description: str = "",
        priority: str = "medium",
        parent_id: Optional[str] = None,
        blocked_by: Optional[List[str]] = None,
        wake_reason: str = "assigned",
    ) -> SprintTicket:
        clean_title = (title or "Untitled sprint task").strip()[:200]
        prio = priority.lower().strip() if priority else "medium"
        if prio not in TICKET_PRIORITIES:
            prio = "medium"
        role = (assignee_role or "senior_developer").strip().lower()
        with self._lock:
            self._seq += 1
            tid = f"HUG-{self._seq}"
            blockers = [
                b for b in (blocked_by or []) if b in self._tickets and b != tid
            ]
            status = (
                "blocked"
                if any(self._tickets[b].status != "done" for b in blockers)
                else "todo"
            )
            t = SprintTicket(
                ticket_id=tid,
                title=clean_title,
                description=(description or "").strip()[:2000],
                status=status,
                priority=prio,
                assignee_role=role,
                parent_id=parent_id if parent_id in self._tickets else None,
                goal_title=self.goal_title,
                wake_reason=wake_reason,
                blocked_by=blockers,
            )
            self._tickets[tid] = t
            return t

    def add_blocker(self, ticket_id: str, blocker_id: str) -> Tuple[bool, str]:
        with self._lock:
            if ticket_id not in self._tickets or blocker_id not in self._tickets:
                return False, "Ticket or blocker ID not found."
            if ticket_id == blocker_id:
                return False, "Self-blocking dependency rejected."
            visited = set()
            stack = [blocker_id]
            while stack:
                cur = stack.pop()
                if cur == ticket_id:
                    return False, "Circular blocker dependency rejected."
                if cur in visited:
                    continue
                visited.add(cur)
                stack.extend(self._tickets[cur].blocked_by)
            t = self._tickets[ticket_id]
            if blocker_id not in t.blocked_by:
                t.blocked_by.append(blocker_id)
            if self._tickets[blocker_id].status != "done" and t.status not in (
                "done",
                "cancelled",
            ):
                t.status = "blocked"
            t.updated_at = time.time()
            return True, f"{ticket_id} now blocked by {blocker_id}."

    def checkout_ticket(
        self, ticket_id: str, agent_role: str, run_id: Optional[str] = None
    ) -> Tuple[bool, int, str]:
        """Atomically claim a ticket for a single agent role (409 conflict if owned elsewhere)."""
        role = (agent_role or "").strip().lower()
        rid = (run_id or self.run_id).strip()
        with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None:
                return False, 404, f"Ticket '{ticket_id}' not found."
            if t.status == "blocked":
                unresolved = [
                    b
                    for b in t.blocked_by
                    if b in self._tickets and self._tickets[b].status != "done"
                ]
                if unresolved:
                    return (
                        False,
                        409,
                        f"Ticket '{ticket_id}' is blocked by: {', '.join(unresolved)}.",
                    )
            if t.checked_out_by and (
                t.checked_out_by != role
                or (t.checkout_run_id and t.checkout_run_id != rid)
            ):
                return (
                    False,
                    409,
                    f"409 Conflict: Ticket '{ticket_id}' is already checked out by '{t.checked_out_by}'.",
                )
            t.checked_out_by = role
            t.checkout_run_id = rid
            if t.status in ("todo", "blocked"):
                t.status = "in_progress"
            t.updated_at = time.time()
            return True, 200, f"Checked out '{ticket_id}' cleanly for {role}."

    def update_ticket(
        self,
        ticket_id: str,
        status: Optional[str] = None,
        comment: str = "",
        author_role: str = "system",
        artifacts: Optional[List[str]] = None,
        release_checkout: bool = True,
    ) -> Tuple[bool, List[str], str]:
        """Update ticket disposition, append provenance comment, and wake unblocked dependents."""
        woken_ids: List[str] = []
        with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None:
                return False, woken_ids, f"Ticket '{ticket_id}' not found."
            if status is not None:
                st = status.lower().strip()
                if st not in TICKET_STATUSES:
                    return False, woken_ids, f"Invalid status '{status}'."
                t.status = st
            if comment and comment.strip():
                t.comments.append(
                    {
                        "author": author_role,
                        "body": comment.strip()[:800],
                        "run_id": self.run_id,
                        "timestamp": time.time(),
                    }
                )
                t.comments = t.comments[-12:]
            if artifacts:
                for a in artifacts:
                    if a and a not in t.artifacts:
                        t.artifacts.append(str(a)[:180])
            if release_checkout and t.status in (
                "done",
                "in_review",
                "blocked",
                "cancelled",
            ):
                t.checked_out_by = None
                t.checkout_run_id = None
            t.updated_at = time.time()

            if t.status == "done":
                for other in self._tickets.values():
                    if other.status == "blocked" and ticket_id in other.blocked_by:
                        still_blocked = any(
                            b in self._tickets and self._tickets[b].status != "done"
                            for b in other.blocked_by
                        )
                        if not still_blocked:
                            other.status = "todo"
                            other.wake_reason = "issue_blockers_resolved"
                            other.updated_at = time.time()
                            woken_ids.append(other.ticket_id)
            return True, woken_ids, f"Updated {ticket_id} -> {t.status}."

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            rows = [asdict(t) for t in self._tickets.values()]
            counts = {
                st: 0 for st in ("todo", "in_progress", "in_review", "done", "blocked")
            }
            for t in self._tickets.values():
                if t.status in counts:
                    counts[t.status] += 1
            return {
                "goal_title": self.goal_title,
                "run_id": self.run_id,
                "total": len(rows),
                "counts": counts,
                "tickets": rows,
            }


@dataclass
class BudgetPolicy:
    """Paperclip-style call/token budget tracker with 80% warning and 100% auto-pause hold."""

    calls_limit: int = 28
    token_budget: int = 120_000
    calls_used: int = 0
    est_tokens_used: int = 0
    role_usage: Dict[str, Dict[str, int]] = field(default_factory=dict)
    paused_hold: bool = False
    hold_reason: str = ""

    def record_usage(
        self, role: str, prompt_chars: int = 0, output_chars: int = 0
    ) -> Dict[str, Any]:
        self.calls_used += 1
        est_tok = max(64, (max(0, prompt_chars) + max(0, output_chars)) // 4)
        self.est_tokens_used += est_tok
        entry = self.role_usage.setdefault(role, {"calls": 0, "tokens": 0})
        entry["calls"] += 1
        entry["tokens"] += est_tok
        if (
            self.calls_used >= self.calls_limit
            or self.est_tokens_used >= self.token_budget
        ):
            self.paused_hold = True
            self.hold_reason = (
                f"Budget ceiling reached ({self.calls_used}/{self.calls_limit} steps, "
                f"~{self.est_tokens_used:,}/{self.token_budget:,} tokens). Resume or raise cap to continue."
            )
        return self.snapshot()

    def utilization_pct(self) -> int:
        call_pct = (self.calls_used / max(1, self.calls_limit)) * 100.0
        tok_pct = (self.est_tokens_used / max(1, self.token_budget)) * 100.0
        return min(100, int(round(max(call_pct, tok_pct))))

    def status_label(self) -> str:
        if self.paused_hold or self.utilization_pct() >= 100:
            return "paused_100"
        if self.utilization_pct() >= 80:
            return "warning_80"
        return "healthy"

    def can_admit(self, critical: bool = False) -> Tuple[bool, str]:
        if (
            self.paused_hold
            or self.calls_used >= self.calls_limit
            or self.est_tokens_used >= self.token_budget
        ):
            return (
                False,
                self.hold_reason or "Sprint paused: budget limit (100%) reached.",
            )
        if self.utilization_pct() >= 80 and not critical:
            return True, "Above 80% budget — prioritizing critical tasks only."
        return True, ""

    def raise_limits(
        self,
        calls_limit: Optional[int] = None,
        token_budget: Optional[int] = None,
        resume: bool = True,
    ) -> None:
        if calls_limit is not None:
            self.calls_limit = max(4, min(200, int(calls_limit)))
        if token_budget is not None:
            self.token_budget = max(4000, min(2_000_000, int(token_budget)))
        if (
            resume
            and self.calls_used < self.calls_limit
            and self.est_tokens_used < self.token_budget
        ):
            self.paused_hold = False
            self.hold_reason = ""

    def snapshot(self) -> Dict[str, Any]:
        return {
            "calls_used": self.calls_used,
            "calls_limit": self.calls_limit,
            "est_tokens_used": self.est_tokens_used,
            "token_budget": self.token_budget,
            "utilization_pct": self.utilization_pct(),
            "status": self.status_label(),
            "paused_hold": self.paused_hold,
            "hold_reason": self.hold_reason,
            "role_usage": dict(self.role_usage),
        }


class ParaMemoryStore:
    """Three-layer file-based PARA memory (`life/`, `memory/YYYY-MM-DD.md`, `MEMORY.md`)."""

    def __init__(self, office_dir: Optional[Path] = None) -> None:
        self.base_dir = Path(office_dir) if office_dir else _default_office_dir()
        self.para_dir = self.base_dir / "para"
        self.life_dir = self.para_dir / "life"
        self.daily_dir = self.para_dir / "memory"
        self.tacit_file = self.para_dir / "MEMORY.md"

    def ensure_structure(self) -> None:
        for sub in ("projects", "areas", "resources", "archives"):
            (self.life_dir / sub).mkdir(parents=True, exist_ok=True)
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        if not self.tacit_file.exists():
            _atomic_write_text(
                self.tacit_file,
                "# Organizational Tacit Knowledge (HUGUR AI Office)\n\n"
                "- Prefer clean, modular functions without duplicate logic.\n"
                "- Run syntax & unit verification before closing QA tickets.\n",
            )

    def save_entry(
        self, category: str, name: str, content: str, author_role: str = "user"
    ) -> Dict[str, Any]:
        self.ensure_structure()
        cat = (category or "").strip().lower()
        if cat not in PARA_CATEGORIES:
            return {"success": False, "error": f"Invalid PARA category '{category}'."}

        ok, safe_content, err = _sanitize_durable_text(content, max_len=2400)
        if not ok:
            return {"success": False, "error": err}

        _, safe_name, _ = _sanitize_durable_text(name or "general", max_len=64)
        slug = re.sub(r"[^a-z0-9_\-]+", "-", safe_name.lower()).strip("-") or "general"

        with _LOCK:
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            if cat == "daily":
                day_str = datetime.datetime.now().strftime("%Y-%m-%d")
                fpath = self.daily_dir / f"{day_str}.md"
                prev = (
                    fpath.read_text(encoding="utf-8")
                    if fpath.is_file()
                    else f"# Office Daily Timeline - {day_str}\n\n"
                )
                _atomic_write_text(
                    fpath,
                    prev.rstrip() + f"\n- [{stamp}] ({author_role}) {safe_content}\n",
                )
                return {
                    "success": True,
                    "category": cat,
                    "path": str(fpath),
                    "slug": day_str,
                }

            if cat == "tacit":
                prev = (
                    self.tacit_file.read_text(encoding="utf-8")
                    if self.tacit_file.is_file()
                    else ""
                )
                line = f"- [{stamp}] ({author_role}) {safe_content}"
                if line not in prev:
                    _atomic_write_text(
                        self.tacit_file, prev.rstrip() + "\n" + line + "\n"
                    )
                return {
                    "success": True,
                    "category": cat,
                    "path": str(self.tacit_file),
                    "slug": "MEMORY",
                }

            entity_dir = (self.life_dir / cat / slug).resolve()
            if not entity_dir.is_relative_to(self.life_dir.resolve()):
                return {"success": False, "error": "Blocked unsafe PARA entity path."}
            entity_dir.mkdir(parents=True, exist_ok=True)
            summary_path = entity_dir / "summary.md"
            facts_path = entity_dir / "facts.json"

            facts: List[Dict[str, Any]] = []
            if facts_path.is_file():
                try:
                    facts = json.loads(facts_path.read_text(encoding="utf-8"))
                    if not isinstance(facts, list):
                        facts = []
                except Exception:
                    facts = []
            facts.append(
                {
                    "id": f"fact_{len(facts) + 1}",
                    "status": "active",
                    "author": author_role,
                    "timestamp": stamp,
                    "text": safe_content,
                }
            )
            facts = facts[-30:]
            _atomic_write_json(facts_path, facts)

            summary_lines = [f"# {slug.replace('-', ' ').title()} ({cat})", ""]
            for item in facts[-8:]:
                summary_lines.append(
                    f"- [{item.get('timestamp', '')}] ({item.get('author', 'team')}) {item.get('text', '')}"
                )
            _atomic_write_text(summary_path, "\n".join(summary_lines) + "\n")
            return {
                "success": True,
                "category": cat,
                "slug": slug,
                "path": str(summary_path),
            }

    def get_summary(self, max_items_per_layer: int = 8) -> Dict[str, Any]:
        self.ensure_structure()
        out: Dict[str, Any] = {
            "projects": [],
            "areas": [],
            "resources": [],
            "archives": [],
            "tacit": [],
            "daily": [],
        }
        for cat in ("projects", "areas", "resources", "archives"):
            cdir = self.life_dir / cat
            if not cdir.is_dir():
                continue
            for ent in sorted(
                cdir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
            )[:max_items_per_layer]:
                if not ent.is_dir():
                    continue
                sum_file = ent / "summary.md"
                txt = (
                    sum_file.read_text(encoding="utf-8")[:500]
                    if sum_file.is_file()
                    else ""
                )
                out[cat].append({"slug": ent.name, "summary": txt.strip()})
        if self.tacit_file.is_file():
            lines = [
                ln.strip("- ").strip()
                for ln in self.tacit_file.read_text(encoding="utf-8").splitlines()
                if ln.strip().startswith("- ")
            ]
            out["tacit"] = lines[-max_items_per_layer:]
        for df in sorted(self.daily_dir.glob("*.md"), reverse=True)[:3]:
            out["daily"].append(
                {
                    "date": df.stem,
                    "excerpt": df.read_text(encoding="utf-8")[-500:].strip(),
                }
            )
        return out

    def format_context_for_role(self, project_name: str = "") -> str:
        """Return compact organizational memory block for agent prompts."""
        snap = self.get_summary(max_items_per_layer=4)
        chunks: List[str] = []
        if snap["tacit"]:
            chunks.append(
                "Tacit Rules:\n" + "\n".join(f"- {x}" for x in snap["tacit"][-4:])
            )
        proj_slug = re.sub(r"[^a-z0-9_\-]+", "-", (project_name or "").lower()).strip(
            "-"
        )
        if proj_slug:
            for item in snap["projects"]:
                if item["slug"] == proj_slug and item["summary"]:
                    chunks.append(
                        f"Project Memory ({proj_slug}):\n{item['summary'][:400]}"
                    )
                    break
        return "\n\n".join(chunks).strip()


class OfficeControlPlane:
    """Persistent coordinator for Org Chart, Budget Caps, Scheduled Routines, and PARA Memory."""

    def __init__(self, office_dir: Optional[Path] = None) -> None:
        self.base_dir = Path(office_dir) if office_dir else _default_office_dir()
        self.org_file = self.base_dir / "org_chart.json"
        self.routines_file = self.base_dir / "routines.json"
        self.budget_file = self.base_dir / "budget_config.json"
        self._org_roster_cache: Optional[Dict[str, Dict[str, Any]]] = None
        self._org_roster_cache_sig: Optional[Tuple[bool, int, int]] = None
        self.para = ParaMemoryStore(self.base_dir)
        self.para.ensure_structure()

    @property
    def para_memory(self) -> ParaMemoryStore:
        return self.para

    def _stat_org_file(self) -> Tuple[bool, int, int]:
        try:
            st = self.org_file.stat()
            return (True, int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return (False, 0, 0)

    @staticmethod
    def _clone_roster(roster: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        return {
            role: {
                **cfg,
                "desired_skills": list(cfg.get("desired_skills") or []),
            }
            for role, cfg in roster.items()
        }

    def load_org_roster(self) -> Dict[str, Dict[str, Any]]:
        with _LOCK:
            sig = self._stat_org_file()
            if self._org_roster_cache is not None and self._org_roster_cache_sig == sig:
                return self._clone_roster(self._org_roster_cache)

            base = default_org_roster()
            if sig[0]:
                try:
                    raw = json.loads(self.org_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for role, cfg in raw.items():
                            if not isinstance(cfg, dict):
                                continue
                            if role in base:
                                merged = {**base[role], **cfg}
                                if (
                                    merged.get("lifecycle_state")
                                    not in LIFECYCLE_STATES
                                ):
                                    merged["lifecycle_state"] = "ready"
                                base[role] = merged
                            elif VALID_SLUG_RE.match(role):
                                cfg_copy = dict(cfg)
                                cfg_copy["role"] = role
                                cfg_copy["custom"] = True
                                if (
                                    cfg_copy.get("lifecycle_state")
                                    not in LIFECYCLE_STATES
                                ):
                                    cfg_copy["lifecycle_state"] = "ready"
                                base[role] = cfg_copy
                except Exception:
                    pass
            self._org_roster_cache = self._clone_roster(base)
            self._org_roster_cache_sig = sig
            return self._clone_roster(self._org_roster_cache)

    def _save_org_roster(self, roster: Dict[str, Dict[str, Any]]) -> None:
        with _LOCK:
            _atomic_write_json(self.org_file, roster)
            self._org_roster_cache = None
            self._org_roster_cache_sig = None

    def hire_or_update_agent(
        self,
        role: str,
        title: str = "",
        charter: str = "",
        reports_to: str = "project_manager",
        desired_skills: Optional[List[str]] = None,
        lifecycle_state: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_role = (role or "").strip().lower()
        if raw_role in ("all", "coordinator") or not VALID_SLUG_RE.match(raw_role):
            return {
                "success": False,
                "error": "Invalid or reserved agent role slug (use 2-48 lowercase letters/digits/_/-).",
            }
        slug = raw_role
        roster = self.load_org_roster()
        if reports_to and reports_to != "user" and reports_to not in roster:
            reports_to = "project_manager"
        if reports_to == slug:
            return {"success": False, "error": "Agent cannot report to itself."}

        existing = roster.get(slug, {})
        new_title = (
            title or existing.get("title") or slug.replace("_", " ").title()
        ).strip()[:80]
        new_charter = (
            charter
            or existing.get("charter")
            or f"Specialist agent owning {new_title}."
        ).strip()
        ok_ch, safe_charter, err_ch = _sanitize_durable_text(new_charter, max_len=600)
        if not ok_ch:
            return {"success": False, "error": err_ch}

        if desired_skills is not None:
            clean_skills = [
                re.sub(r"[^a-zA-Z0-9_\-/:.]", "", str(s).strip())
                for s in desired_skills
                if str(s).strip()
            ][:12]
        else:
            clean_skills = list(existing.get("desired_skills", []))

        state = lifecycle_state or existing.get("lifecycle_state") or "ready"
        if state not in LIFECYCLE_STATES:
            state = "ready"

        entry = {
            "role": slug,
            "title": new_title,
            "badge": (existing.get("badge") or slug[:2].upper()),
            "reports_to": reports_to or existing.get("reports_to") or "project_manager",
            "charter": safe_charter,
            "desired_skills": clean_skills,
            "lifecycle_state": state,
            "custom": bool(slug not in default_org_roster()),
        }
        roster[slug] = entry
        self._save_org_roster(roster)
        return {"success": True, "agent": entry, "roster": roster}

    def set_agent_lifecycle(self, role: str, lifecycle_state: str) -> Dict[str, Any]:
        st = (lifecycle_state or "").strip().lower()
        if st == "active":
            st = "ready"
        if st not in LIFECYCLE_STATES:
            return {
                "success": False,
                "error": f"Unsupported lifecycle state '{lifecycle_state}'.",
            }
        roster = self.load_org_roster()
        if role not in roster:
            return {"success": False, "error": f"Unknown office role '{role}'."}
        roster[role]["lifecycle_state"] = st
        self._save_org_roster(roster)
        return {"success": True, "agent": roster[role]}

    def remove_agent(self, role: str) -> Dict[str, Any]:
        slug = (role or "").strip().lower()
        if not slug or not VALID_SLUG_RE.match(slug):
            return {
                "success": False,
                "error": "Invalid agent role slug.",
            }
        defaults = default_org_roster()
        if slug in defaults:
            return {
                "success": False,
                "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
            }
        roster = self.load_org_roster()
        if slug not in roster:
            return {"success": False, "error": f"Unknown office role '{slug}'."}
        if not roster[slug].get("custom"):
            return {
                "success": False,
                "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
            }
        removed = roster.pop(slug)
        reassigned_reports: List[str] = []
        for other_role, cfg in roster.items():
            if cfg.get("reports_to") == slug:
                cfg["reports_to"] = "project_manager"
                reassigned_reports.append(other_role)
        self._save_org_roster(roster)
        return {
            "success": True,
            "agent": removed,
            "roster": roster,
            "reassigned_reports": reassigned_reports,
        }

    def load_budget_config(self) -> Dict[str, int]:
        cfg = {"calls_limit": 28, "token_budget": 120_000}
        with _LOCK:
            if self.budget_file.is_file():
                try:
                    raw = json.loads(self.budget_file.read_text(encoding="utf-8"))
                    cfg["calls_limit"] = max(
                        4, min(200, int(raw.get("calls_limit", 28)))
                    )
                    cfg["token_budget"] = max(
                        4000, min(2_000_000, int(raw.get("token_budget", 120_000)))
                    )
                except Exception:
                    pass
        return cfg

    def save_budget_config(
        self, calls_limit: Optional[int] = None, token_budget: Optional[int] = None
    ) -> Dict[str, int]:
        cfg = self.load_budget_config()
        if calls_limit is not None:
            cfg["calls_limit"] = max(4, min(200, int(calls_limit)))
        if token_budget is not None:
            cfg["token_budget"] = max(4000, min(2_000_000, int(token_budget)))
        with _LOCK:
            _atomic_write_json(self.budget_file, cfg)
        return cfg

    def load_routines(self) -> List[Dict[str, Any]]:
        defaults = [
            {
                "id": "rtn_security_audit",
                "title": "Workspace CWE & Secret Security Audit",
                "prompt": "Audit the workspace for OWASP/CWE defects, unsafe eval, traversal, and secret hygiene.",
                "assignee_role": "qa_engineer",
                "action": "debug",
                "cadence": "daily",
                "status": "paused",
                "activity_gated": True,
                "last_workspace_mtime": 0.0,
                "last_run_at": 0.0,
                "run_count": 0,
            },
            {
                "id": "rtn_codebase_health",
                "title": "Architecture & Dependency Health Check",
                "prompt": "Scout active workspace architecture, check dependency manifests, and identify technical debt.",
                "assignee_role": "explorer",
                "action": "explore",
                "cadence": "weekly",
                "status": "paused",
                "activity_gated": True,
                "last_workspace_mtime": 0.0,
                "last_run_at": 0.0,
                "run_count": 0,
            },
        ]
        with _LOCK:
            if not self.routines_file.is_file():
                _atomic_write_json(self.routines_file, defaults)
                return defaults
            try:
                raw = json.loads(self.routines_file.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    return raw
            except Exception:
                pass
        return defaults

    def _save_routines(self, routines: List[Dict[str, Any]]) -> None:
        with _LOCK:
            _atomic_write_json(self.routines_file, routines)

    def create_routine(
        self,
        title: str,
        prompt: str,
        assignee_role: str = "project_manager",
        action: str = "sprint",
        cadence: str = "daily",
        activity_gated: bool = True,
    ) -> Dict[str, Any]:
        ok_t, safe_t, err_t = _sanitize_durable_text(title, max_len=140)
        ok_p, safe_p, err_p = _sanitize_durable_text(prompt, max_len=1000)
        if not ok_t:
            return {"success": False, "error": err_t}
        if not ok_p:
            return {"success": False, "error": err_p}
        cad = cadence if cadence in ROUTINE_CADENCES else "daily"
        act = action if action in ("sprint", "explore", "debug") else "sprint"
        routines = self.load_routines()
        item = {
            "id": f"rtn_{uuid.uuid4().hex[:8]}",
            "title": safe_t,
            "prompt": safe_p,
            "assignee_role": (assignee_role or "project_manager").strip().lower(),
            "action": act,
            "cadence": cad,
            "status": "active",
            "activity_gated": bool(activity_gated),
            "last_workspace_mtime": 0.0,
            "last_run_at": 0.0,
            "run_count": 0,
        }
        routines.append(item)
        self._save_routines(routines)
        return {"success": True, "routine": item, "routines": routines}

    def toggle_routine(
        self, routine_id: str, status: Optional[str] = None
    ) -> Dict[str, Any]:
        routines = self.load_routines()
        for r in routines:
            if r.get("id") == routine_id:
                if status in ("active", "paused", "archived"):
                    r["status"] = status
                else:
                    r["status"] = "paused" if r.get("status") == "active" else "active"
                self._save_routines(routines)
                return {"success": True, "routine": r, "routines": routines}
        return {"success": False, "error": f"Routine '{routine_id}' not found."}

    @staticmethod
    def compute_workspace_mtime(workspace_dir: Optional[Path]) -> float:
        """Safely compute latest file modification timestamp inside workspace (non-symlink)."""
        if not workspace_dir or not workspace_dir.is_dir():
            return 0.0
        base = workspace_dir.resolve()
        latest = 0.0
        scanned = 0
        for root, dirs, files in os.walk(base):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".")
                and d not in ("node_modules", "__pycache__", "target", "dist", "build")
            ]
            for fn in files:
                p = Path(root) / fn
                if ingest._is_symlink_or_reparse(str(p)):
                    continue
                try:
                    st = p.stat()
                    if st.st_mtime > latest:
                        latest = float(st.st_mtime)
                except OSError:
                    pass
                scanned += 1
                if scanned >= 250:
                    return latest
        return latest

    def check_and_mark_routine_due(
        self,
        routine_id: str,
        workspace_dir: Optional[Path] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Paperclip activity gate: skip execution if workspace has zero changes since last run."""
        routines = self.load_routines()
        target = next((r for r in routines if r.get("id") == routine_id), None)
        if target is None:
            return {"allowed": False, "reason": f"Routine '{routine_id}' not found."}
        if target.get("status") == "archived":
            return {"allowed": False, "reason": "Routine is archived."}

        cur_mtime = self.compute_workspace_mtime(workspace_dir)
        last_mtime = float(target.get("last_workspace_mtime") or 0.0)
        if (
            not force
            and target.get("activity_gated", True)
            and last_mtime > 0.0
            and cur_mtime <= last_mtime
        ):
            return {
                "allowed": False,
                "skipped_quiet": True,
                "reason": "Skipped by Paperclip activity gate: no workspace modifications since last run.",
                "routine": target,
            }

        target["last_workspace_mtime"] = cur_mtime
        target["last_run_at"] = time.time()
        target["run_count"] = int(target.get("run_count") or 0) + 1
        self._save_routines(routines)
        return {"allowed": True, "skipped_quiet": False, "routine": target}

    def snapshot(self) -> Dict[str, Any]:
        return {
            "org_chart": self.load_org_roster(),
            "budget_config": self.load_budget_config(),
            "routines": self.load_routines(),
            "para": self.para.get_summary(),
        }
