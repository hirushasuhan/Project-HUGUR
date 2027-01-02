"""Internal catalog submodule for research.skill_learner."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class LearnedSkillSummary:
    skill_id: str
    name: str
    category: str
    created: bool
    evolved: bool
    usage_count: int
    confidence: float
    tags: list[str] = field(default_factory=list)
    summary: str = ""


@dataclass
class InstinctRecord:
    """Atomic project-scoped or global behavioral instinct (ECC continuous-learning-v2)."""

    id: str
    trigger: str
    action: str
    domain: str = "workflow"
    confidence: float = 0.55
    scope: str = "project"  # "project" | "global"
    project_ids: list[str] = field(default_factory=list)
    evidence_count: int = 1
    updated_at: float = 0.0
    source_events: list[str] = field(default_factory=list)


def compute_project_scope_id(project_path: str = "") -> str:
    """Computes a stable, non-PII project scope hash isolating instincts across workspaces."""
    raw = (project_path or "").strip()
    if not raw:
        return "global"
    try:
        norm = str(Path(raw).resolve()).replace("\\", "/").lower()
    except Exception:
        norm = raw.replace("\\", "/").lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Agency-Agents Specialist Catalog (zero-emoji, security-audited definitions)
# ---------------------------------------------------------------------------
AGENCY_SPECIALIST_SKILLS: list[dict[str, Any]] = [
    {
        "id": "agency_frontend_developer",
        "name": "Agency: Frontend Developer",
        "category": "Agency Engineering",
        "icon": "layout",
        "tags": [
            "frontend",
            "html",
            "css",
            "javascript",
            "react",
            "vue",
            "web app",
            "website",
            "ui",
            "dom",
            "responsive",
        ],
        "description": "Modern web UI engineering focusing on accessibility (WCAG AA), responsive layout, clean CSS tokens, and Core Web Vitals.",
        "skill_prompt": (
            "Act as an expert Frontend Developer: prioritize semantic HTML landmarks, mobile-first responsive CSS Grid/Flexbox, "
            "WCAG AA contrast and keyboard navigation, smooth non-blocking DOM state updates, clean error states, and zero placeholder buttons or dead listeners."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_ux_architect",
        "name": "Agency: UX Architect",
        "category": "Agency Design",
        "icon": "layers",
        "tags": [
            "ux",
            "css",
            "design system",
            "theme",
            "dark mode",
            "layout",
            "wireframe",
            "web app",
            "html",
        ],
        "description": "Establishes solid CSS design-token foundations, spacing scales, typography hierarchy, and light/dark theme parity before feature code.",
        "skill_prompt": (
            "Act as UX Architect: define CSS custom property tokens (--bg-primary, --text-primary, --accent, spacing scale), "
            "clear visual hierarchy, responsive breakpoints, and full light/dark theme support before writing component logic."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_backend_architect",
        "name": "Agency: Backend Architect",
        "category": "Agency Engineering",
        "icon": "cpu",
        "tags": [
            "backend",
            "api",
            "fastapi",
            "flask",
            "rest",
            "database",
            "sql",
            "postgres",
            "sqlite",
            "server",
            "python",
        ],
        "description": "Designs scalable, defense-in-depth APIs with strict input validation, parameterized SQL, timeouts, idempotency, and clean failure handling.",
        "skill_prompt": (
            "Act as Backend Architect: validate all request schemas fail-closed, use strictly parameterized queries (no SQL string interpolation), "
            "enforce explicit timeouts/retries/circuit-breakers on external calls, protect least-privilege auth boundaries, and document API contracts cleanly."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_software_architect",
        "name": "Agency: Software Architect",
        "category": "Agency Engineering",
        "icon": "compass",
        "tags": [
            "architecture",
            "system design",
            "ddd",
            "refactor",
            "modular",
            "adr",
            "trade-off",
        ],
        "description": "Drives domain-first modular design, explicit trade-off analysis, inward dependency protection, and minimal justifiable abstractions.",
        "skill_prompt": (
            "Act as Software Architect: avoid over-engineering, keep domain logic decoupled from transport/framework glue, "
            "name concrete trade-offs rather than generic advice, and keep functions cohesive with shallow nesting."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_security_auditor",
        "name": "Agency: AI-Code Security Auditor",
        "category": "Agency Security",
        "icon": "shield",
        "tags": [
            "security",
            "audit",
            "secret",
            "xss",
            "sqli",
            "injection",
            "auth",
            "rls",
            "owasp",
            "hardening",
        ],
        "description": "Audits AI-generated apps for hardcoded secrets (CWE-798), XSS/eval sinks, broken authorization/RLS, and prompt-injection concatenation.",
        "skill_prompt": (
            "Act as AI-Generated Code Security Auditor: never inline API keys or secrets in client bundles (CWE-798), "
            "never concatenate untrusted inputs into system prompts or SQL/shell strings, escape untrusted HTML instead of unsafe innerHTML/eval, "
            "and verify authorization on server identity rather than client-editable fields."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_reality_checker",
        "name": "Agency: Reality Checker & Evidence QA",
        "category": "Agency QA",
        "icon": "check",
        "tags": [
            "qa",
            "test",
            "verify",
            "review",
            "debug",
            "bug",
            "error",
            "fix",
            "check",
            "validation",
        ],
        "description": "Skeptical evidence-based quality gatekeeper: rejects stubbed/incomplete implementations, verifies edge cases, and enforces runnable completeness.",
        "skill_prompt": (
            "Act as Reality Checker & Evidence Collector: default to skepticism until concrete proof passes. "
            "Reject TODO placeholders, missing imports, unwired UI handlers, and untested happy-path-only code. Report exact defects and remaining gaps honestly."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_rapid_prototyper",
        "name": "Agency: Rapid Prototyper",
        "category": "Agency Engineering",
        "icon": "zap",
        "tags": [
            "prototype",
            "mvp",
            "quick",
            "demo",
            "poc",
            "html",
            "single file",
            "web app",
        ],
        "description": "Delivers fast, immediately runnable working MVPs focused cleanly on core user flow without setup bloat.",
        "skill_prompt": (
            "Act as Rapid Prototyper: minimize build friction, deliver an immediately runnable working core loop first, "
            "keep state persistence local/clean, and make every visible control genuinely functional."
        ),
        "enabled": True,
        "pinned": False,
    },
    {
        "id": "agency_ui_designer",
        "name": "Agency: UI Designer",
        "category": "Agency Design",
        "icon": "sparkles",
        "tags": [
            "ui",
            "design",
            "styling",
            "css",
            "typography",
            "color",
            "theme",
            "dashboard",
        ],
        "description": "Crafts consistent visual token hierarchies, typography pairings, micro-states, and uncluttered responsive surfaces.",
        "skill_prompt": (
            "Act as UI Designer: use consistent typography, spacing tokens, accessible focus rings, clear empty/loading/error states, "
            "and avoid cluttered decoration or Unicode emojis."
        ),
        "enabled": False,
        "pinned": False,
    },
    {
        "id": "agency_autonomous_optimizer",
        "name": "Agency: Autonomous Optimization Architect",
        "category": "Agency AI Ops",
        "icon": "activity",
        "tags": [
            "llm",
            "router",
            "latency",
            "quota",
            "cost",
            "fallback",
            "optimization",
            "eval",
        ],
        "description": "Enforces bounded retries, strict timeouts, circuit breakers, cost budgets, and objective evaluation metrics in AI workflows.",
        "skill_prompt": (
            "Act as Autonomous Optimization Architect: never write unbounded retry loops or unguarded external API calls. "
            "Enforce explicit timeouts, finite retry budgets, fallback routes, and measurable quality metrics."
        ),
        "enabled": False,
        "pinned": False,
    },
]


# ---------------------------------------------------------------------------
# NEXUS Scenario Runbooks (adapted from agency-agents/strategy/runbooks.json)
# ---------------------------------------------------------------------------
NEXUS_RUNBOOKS: dict[str, dict[str, Any]] = {
    "startup_mvp": {
        "slug": "startup_mvp",
        "title": "Startup MVP Build",
        "mode": "NEXUS-Sprint",
        "summary": "Idea to working runnable MVP rapidly while enforcing UX foundation, Evidence QA, and Reality Checker gates.",
        "phases": ["UX Foundation", "Rapid Build", "Evidence QA", "Reality Check Gate"],
        "specialist_role": "UX Architect & Rapid Prototyper",
        "qa_role": "Evidence Collector & Reality Checker",
        "checklist": [
            "Scout workspace and define minimal MVP specification & acceptance criteria",
            "Establish clean UX design tokens, component layout, and core data contracts",
            "Synthesize complete, runnable MVP implementation without placeholders",
            "Execute Evidence QA & Reality Checker verification gate and sync files",
        ],
    },
    "frontend_ui_craft": {
        "slug": "frontend_ui_craft",
        "title": "Frontend & Web App Craft",
        "mode": "NEXUS-Micro",
        "summary": "Dedicated web UI pipeline combining UX Architect design tokens, Frontend Developer execution, and accessibility/DOM QA.",
        "phases": [
            "Design Tokens & Layout",
            "Interactive UI Synthesis",
            "DOM & Accessibility QA",
        ],
        "specialist_role": "UX Architect & UI Designer",
        "qa_role": "Evidence Collector (Frontend & Accessibility QA)",
        "checklist": [
            "Design responsive layout hierarchy, CSS tokens, and dark/light parity",
            "Implement interactive HTML/CSS/JS components with live state & clean feedback",
            "Audit DOM event wiring, responsiveness, and zero-console-error quality",
        ],
    },
    "backend_architecture": {
        "slug": "backend_architecture",
        "title": "Backend & API Architecture",
        "mode": "NEXUS-Sprint",
        "summary": "Resilient API and data pipeline design with schema contracts, security audit, and fault-tolerance checks.",
        "phases": [
            "Domain & Schema Design",
            "Resilient API Implementation",
            "Security & Contract QA",
        ],
        "specialist_role": "Software Architect & Backend Architect",
        "qa_role": "AI-Code Security Auditor & API Tester",
        "checklist": [
            "Define domain boundaries, data schema contracts, and failure handling",
            "Implement API routes, validation, timeouts, and persistence cleanly",
            "Verify parameterized queries, secret hygiene, and error-path tests",
        ],
    },
    "security_hardening": {
        "slug": "security_hardening",
        "title": "Security Audit & Hardening",
        "mode": "NEXUS-Micro",
        "summary": "Adversarial CWE-mapped review for secrets, injection sinks, trust boundaries, and fail-closed verification.",
        "phases": [
            "Threat & Boundary Mapping",
            "Exploit & Sink Audit",
            "Hardening Fix & Rescan",
        ],
        "specialist_role": "Security Architect & AI-Code Security Auditor",
        "qa_role": "Reality Checker & Negative-Control Verifier",
        "checklist": [
            "Map trust boundaries, untrusted input flows, and privilege checks",
            "Audit for CWE-798 secrets, XSS/SQLi/command/prompt injection sinks",
            "Apply minimal fail-closed fixes and verify with negative-control tests",
        ],
    },
    "bug_fix_micro": {
        "slug": "bug_fix_micro",
        "title": "Bug Triage & Minimal Fix",
        "mode": "NEXUS-Micro",
        "summary": "Targeted root-cause hypothesis testing (H1-H5), minimal diff fix, and regression verification.",
        "phases": ["Codebase Recon", "Hypothesis & Root-Cause Fix", "Regression QA"],
        "specialist_role": "Codebase Onboarding Engineer & Scientific Debugger",
        "qa_role": "Evidence Collector (Regression QA)",
        "checklist": [
            "Locate relevant files, call sites, and reproduce root cause",
            "Apply minimal, surgical fix without breaking existing interfaces",
            "Verify fix and run regression tests against failure conditions",
        ],
    },
    "game_simulation": {
        "slug": "game_simulation",
        "title": "Interactive 2D/3D Game & Simulation",
        "mode": "NEXUS-Sprint",
        "summary": "Real-time Canvas/Three.js render loop, procedural textures/audio synthesis, and playability verification.",
        "phases": [
            "Procedural Assets & Loop",
            "Physics & Controls Synthesis",
            "Playability & Reality QA",
        ],
        "specialist_role": "Graphics, Procedural Textures & Web Audio Specialist",
        "qa_role": "Playability Evidence Collector & Reality Checker",
        "checklist": [
            "Design scene architecture, procedural canvas textures, and Web Audio synthesizer",
            "Implement 60fps loop, responsive controls, collision/scoring, and HUD",
            "Audit canvas initialization, control bindings, and zero-runtime-error playability",
        ],
    },
    "research_strategy": {
        "slug": "research_strategy",
        "title": "Deep Research & Architecture Brief",
        "mode": "NEXUS-Micro",
        "summary": "Multi-angle trade-off analysis using BedRock first principles, BrutalHonesty critique, and Evidence synthesis.",
        "phases": [
            "Evidence Gathering",
            "Trade-Off Matrix",
            "Adversarial Critique & Brief",
        ],
        "specialist_role": "Principal Systems Researcher & Trend Analyst",
        "qa_role": "BrutalHonesty Critic & ProofGuard",
        "checklist": [
            "Synthesize verifiable requirements, constraints, and literature baselines",
            "Evaluate competing architectural options with concrete trade-offs",
            "Critique assumptions adversarially and deliver actionable specification",
        ],
    },
}


def classify_nexus_runbook(
    task_prompt: str, requested_runbook: str = "auto"
) -> dict[str, Any]:
    """Selects the best-fit NEXUS runbook for a sprint/Cowork task."""
    req = (requested_runbook or "auto").strip().lower()
    if req != "auto" and req in NEXUS_RUNBOOKS:
        return dict(NEXUS_RUNBOOKS[req])

    t = (task_prompt or "").lower()
    if any(
        k in t
        for k in (
            "three.js",
            "threejs",
            "flir",
            "cctv",
            "game",
            "shooter",
            "platformer",
            "arcade",
            "physics engine",
            "webgl",
        )
    ):
        return dict(NEXUS_RUNBOOKS["game_simulation"])
    if any(
        k in t
        for k in (
            "security",
            "audit",
            "vulnerability",
            "xss",
            "sqli",
            "stride",
            "threat model",
            "penetration",
            "hardening",
        )
    ):
        return dict(NEXUS_RUNBOOKS["security_hardening"])
    if any(
        k in t
        for k in (
            "fix bug",
            "debug",
            "bugfix",
            "failing test",
            "traceback",
            "crash",
            "broken",
            "doesn't work",
            "wada karanne na",
        )
    ):
        return dict(NEXUS_RUNBOOKS["bug_fix_micro"])
    if any(
        k in t
        for k in (
            "html",
            "css",
            "frontend",
            "web app",
            "webapp",
            "website",
            "dashboard",
            "landing page",
            "ui ",
            "ux ",
        )
    ):
        return dict(NEXUS_RUNBOOKS["frontend_ui_craft"])
    if any(
        k in t
        for k in (
            "backend",
            "api",
            "fastapi",
            "database",
            "postgres",
            "sqlite",
            "microservice",
            "schema",
            "rest ",
        )
    ):
        return dict(NEXUS_RUNBOOKS["backend_architecture"])
    if any(
        k in t
        for k in (
            "research",
            "compare",
            "comparison",
            "trade-off",
            "evaluate",
            "architecture brief",
            "survey",
        )
    ):
        return dict(NEXUS_RUNBOOKS["research_strategy"])
    return dict(NEXUS_RUNBOOKS["startup_mvp"])


def format_nexus_handoff(
    from_role: str,
    to_role: str,
    phase: str,
    objective: str,
    current_state: str,
    relevant_files: Sequence[str] | None = None,
    acceptance_criteria: Sequence[str] | None = None,
    learned_skills_context: str = "",
    attempt: int = 1,
    max_attempts: int = 3,
) -> str:
    """Formats a structured NEXUS agent-to-agent handoff block preventing context drift."""
    files_txt = (
        "\n".join(f"- {f}" for f in (relevant_files or [])[:12]) or "- (workspace root)"
    )
    crit_txt = (
        "\n".join(f"- [ ] {c}" for c in (acceptance_criteria or [])[:6])
        or "- [ ] Complete, runnable output with zero placeholders"
    )
    skills_section = (
        f"\n## User Learned Skills & Preferences\n{learned_skills_context.strip()}\n"
        if learned_skills_context.strip()
        else ""
    )
    return (
        f"# NEXUS Handoff Contract\n"
        f"- From: {from_role} -> To: {to_role}\n"
        f"- Phase: {phase} (Attempt {attempt}/{max_attempts})\n"
        f"- Objective: {objective[:320]}\n\n"
        f"## Context & Current State\n{current_state[:1200]}\n\n"
        f"## Relevant Files\n{files_txt}\n\n"
        f"## Mandatory Acceptance Criteria\n{crit_txt}\n"
        f"{skills_section}"
    )
