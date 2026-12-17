"""Self-Evolving Skill Learner, User Workflow Distiller & NEXUS Agency Engine.

Combines:
  1. Procedural Skill Distillation (SkillDistiller):
     - Automatically learns reusable engineering recipes, stacks, UI conventions,
       and user working preferences from everyday chats and Cowork/AI Team sprints.
     - Persists clean, deduplicated, incremental SKILL.md bundles under
       ~/.pai/plugins/learned_<domain>/ and evolves them across future sessions.
     - Scans every candidate skill fail-closed via PluginScanner + ingest.scan_secret_content.
  2. Agency-Agents Orchestration Patterns (inspired by msitarzewski/agency-agents):
     - NEXUS execution runbooks (NEXUS-Micro, NEXUS-Sprint, NEXUS-Full).
     - Standardized structured agent handoff contracts preventing context loss.
     - Pre-built security-audited Agency Specialist skills (Frontend Developer,
       Backend Architect, UX Architect, UI Designer, AI-Code Security Auditor,
       Reality Checker, Rapid Prototyper, Evidence Collector, Autonomous Optimizer).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

if __package__ == "research":
    from research import ingest
    from research.plugin_manager import (
        PluginBundleManager,
        PluginScanner,
        parse_skill_md_frontmatter,
        sanitize_skill_slug,
    )
else:
    import ingest
    from plugin_manager import (
        PluginBundleManager,
        PluginScanner,
        parse_skill_md_frontmatter,
        sanitize_skill_slug,
    )


@dataclass
class LearnedSkillSummary:
    skill_id: str
    name: str
    category: str
    created: bool
    evolved: bool
    usage_count: int
    confidence: float
    tags: List[str] = field(default_factory=list)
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
    project_ids: List[str] = field(default_factory=list)
    evidence_count: int = 1
    updated_at: float = 0.0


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
AGENCY_SPECIALIST_SKILLS: List[Dict[str, Any]] = [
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
NEXUS_RUNBOOKS: Dict[str, Dict[str, Any]] = {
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
) -> Dict[str, Any]:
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
    relevant_files: Optional[Sequence[str]] = None,
    acceptance_criteria: Optional[Sequence[str]] = None,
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


# ---------------------------------------------------------------------------
# Self-Evolving Workflow & Preference Skill Distiller
# ---------------------------------------------------------------------------
_SKILL_DOMAINS: List[Dict[str, Any]] = [
    {
        "slug": "learned_web_app_html",
        "name": "Learned: Web App & HTML/CSS/JS Workflow",
        "category": "Learned Workflow",
        "icon": "layout",
        "tags": [
            "web",
            "webapp",
            "html",
            "css",
            "javascript",
            "js",
            "website",
            "frontend",
            "dom",
            "dashboard",
            "page",
        ],
        "detect_re": re.compile(
            r"\b(html5?|css3?|javascript|web\s*app|webapp|website|webpage|landing\s*page|dashboard|frontend|index\.html|style\.css)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Build complete, responsive web apps with semantic HTML, modular CSS variables, accessible states, and verified interactive JS listeners.",
    },
    {
        "slug": "learned_python_backend",
        "name": "Learned: Python & API Engineering Workflow",
        "category": "Learned Workflow",
        "icon": "cpu",
        "tags": [
            "python",
            "fastapi",
            "flask",
            "api",
            "backend",
            "endpoint",
            "rest",
            "cli",
            "script",
            "json",
        ],
        "detect_re": re.compile(
            r"\b(python|fastapi|flask|django|uvicorn|pytest|unittest|rest\s*api|endpoint|backend\s*api|pyproject)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Write type-annotated Python with stdlib/explicit schemas, input validation, structured error responses, and runnable unit tests.",
    },
    {
        "slug": "learned_3d_game_canvas",
        "name": "Learned: Interactive Game & Canvas Workflow",
        "category": "Learned Workflow",
        "icon": "zap",
        "tags": [
            "game",
            "canvas",
            "threejs",
            "three.js",
            "webgl",
            "animation",
            "audio",
            "physics",
            "2d",
            "3d",
        ],
        "detect_re": re.compile(
            r"\b(three\.?js|webgl|canvas|requestanimationframe|game\s*loop|collision|sprite|web\s*audio|particle)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Structure games with clean delta-time loops, responsive keyboard/mouse handlers, synthesized procedural textures/audio, and clear HUD feedback.",
    },
    {
        "slug": "learned_database_sql",
        "name": "Learned: Database & SQL Modeling Workflow",
        "category": "Learned Workflow",
        "icon": "database",
        "tags": [
            "sql",
            "sqlite",
            "postgres",
            "postgresql",
            "mysql",
            "schema",
            "database",
            "query",
            "migration",
        ],
        "detect_re": re.compile(
            r"\b(sqlite|postgres(?:ql)?|mysql|sql|create\s+table|select\s+.+\s+from|index|migration|schema)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Use parameterized SQL queries exclusively, define normalized schemas with explicit indexes, and verify edge-case NULL/empty states.",
    },
    {
        "slug": "learned_debugging_qa",
        "name": "Learned: Debugging & Verification Pattern",
        "category": "Learned Workflow",
        "icon": "check",
        "tags": [
            "debug",
            "bug",
            "fix",
            "error",
            "traceback",
            "exception",
            "test",
            "qa",
            "regression",
        ],
        "detect_re": re.compile(
            r"\b(traceback|exception|debug|fix\s+(?:this|the)|regression|failing\s+test|syntaxerror|typeerror|nullpointer|failed\s+to\s+fetch)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Trace root cause from concrete error logs/reproducers first, apply minimal targeted patches, and add a negative-control test preventing recurrence.",
    },
    {
        "slug": "learned_rust_systems",
        "name": "Learned: Rust & Systems Engineering Workflow",
        "category": "Learned Workflow",
        "icon": "shield",
        "tags": ["rust", "cargo", "tauri", "crate", "clippy", "memory", "ffi", "sys"],
        "detect_re": re.compile(
            r"\b(rust|cargo\s+(?:build|test|check)|tauri|clippy|tokio|serde|impl\s+\w+)\b",
            re.IGNORECASE,
        ),
        "default_guidance": "Keep unsafe isolated, handle Result/Option cleanly without unwraps on external input, and verify with cargo test and clippy.",
    },
]


_TRIVIAL_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening|night)|ayubowan|kohomada|thanks?|thank\s+you|ok|okay|cool|nice|great)\W*$",
    re.IGNORECASE,
)

_STATION_IDENTITY_RE = re.compile(
    r"\b(?:what\s+model\s+(?:are|aye|r|is)\s+(?:you|u|this|running)|which\s+model\s+(?:are|is)\s+(?:you|running)|"
    r"who\s+(?:are|r)\s+you|what\s+(?:are|is)\s+you|oyage\s+model|oya\s+kawda|oyaa\s+kawda|what\s+is\s+hugur)\b",
    re.IGNORECASE,
)


def assess_workflow_worthiness(
    prompt: str,
    response: str,
    tool_trace: Optional[Sequence[Dict[str, Any]]] = None,
    history: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Determines whether a chat turn represents a repeatable workflow worthy of saving as a Skill."""
    u_txt = (prompt or "").strip()
    a_txt = (response or "").strip()
    if not u_txt or not a_txt:
        return {
            "worthy": False,
            "kind": "trivial",
            "score": 0,
            "reason": "Empty prompt or response.",
        }
    if ingest.scan_secret_content(f"{u_txt}\n{a_txt}") is not None:
        return {
            "worthy": False,
            "kind": "trivial",
            "score": 0,
            "reason": "Contains secret or credential patterns.",
        }
    if _TRIVIAL_GREETING_RE.match(u_txt):
        return {
            "worthy": False,
            "kind": "trivial",
            "score": 0,
            "reason": "Casual greeting or acknowledgement.",
        }

    has_code_block = "```" in a_txt and len(a_txt) >= 60
    has_tool_trace = bool(tool_trace and len(list(tool_trace)) > 0)
    numbered_steps = re.findall(
        r"(?m)^\s*(?:\d+[.)]|[-*]\s+\*\*Step|\#\#+\s+Step)", a_txt
    )
    bullet_lines = re.findall(r"(?m)^\s*[-*]\s+\S+", a_txt)
    has_steps = len(numbered_steps) >= 2 or (
        len(bullet_lines) >= 3 and len(a_txt) >= 240
    )
    has_cli_cmd = bool(
        re.search(
            r"\b(?:python|pytest|unittest|cargo|npm|npx|git|docker|pip|uv|uvicorn|fastapi|curl|powershell|netsh|SELECT\s+.+\s+FROM)\b",
            a_txt,
            re.IGNORECASE,
        )
    )
    has_build_or_fix = bool(
        re.search(
            r"\b(?:build|create|implement|design|refactor|fix|debug|deploy|configure|migrate|test|audit|workflow|script|api|schema|hadanna|hadamu|liyamu)\b",
            u_txt,
            re.IGNORECASE,
        )
    )
    has_pref_rule = bool(
        re.search(
            r"\b(?:always|never\s+use|from\s+now\s+on|prefer|hamadama|without\s+react|no\s+emoji)\b",
            u_txt,
            re.IGNORECASE,
        )
    )

    if (
        _STATION_IDENTITY_RE.search(u_txt)
        and not has_code_block
        and not has_tool_trace
        and not has_steps
    ):
        return {
            "worthy": False,
            "kind": "trivial",
            "score": 0,
            "reason": "Station status/identity reply.",
        }

    score = 0
    kind = "trivial"
    reasons: List[str] = []
    if has_code_block:
        score += 3 if (has_build_or_fix or len(a_txt) >= 140) else 2
        kind = "recipe"
        reasons.append("executable code artifact")
    if has_tool_trace:
        score += 3
        kind = "workflow"
        reasons.append("verified tool execution trace")
    if has_steps:
        score += 2
        if kind == "trivial":
            kind = "workflow"
        reasons.append("multi-step procedure")
    if has_cli_cmd and (has_build_or_fix or has_steps or len(a_txt) >= 180):
        score += 2
        if kind == "trivial":
            kind = "recipe"
        reasons.append("reproducible CLI/query recipe")
    if re.search(
        r"\b(?:debug|traceback|root\s+cause|fix|regression)\b",
        f"{u_txt}\n{a_txt}",
        re.I,
    ) and (has_code_block or has_cli_cmd or has_steps):
        score += 1
        kind = "debug_fix"
        reasons.append("root-cause fix pattern")
    if has_pref_rule:
        score += 2
        if kind == "trivial":
            kind = "habit"
        reasons.append("explicit working-style rule")
    if (
        history
        and len(list(history)) >= 4
        and (has_code_block or has_steps or has_cli_cmd)
    ):
        score += 1

    if score >= 2:
        return {
            "worthy": True,
            "kind": kind,
            "score": score,
            "reason": "Reusable " + ", ".join(reasons or ["procedural workflow"]),
        }
    return {
        "worthy": False,
        "kind": "trivial",
        "score": score,
        "reason": "Single-turn informational Q&A without reusable procedure.",
    }


def _generalize_workflow_literals(text: str, project_path: str = "") -> str:
    """Replaces host-specific paths, temp IDs, and ports with reusable skill placeholders."""
    out = str(text or "")
    if project_path:
        norm_p = project_path.strip().rstrip("/\\")
        if len(norm_p) > 3:
            out = re.sub(
                re.escape(norm_p), "<WORKSPACE_ROOT>", out, flags=re.IGNORECASE
            )
            out = re.sub(
                re.escape(norm_p.replace("\\", "/")),
                "<WORKSPACE_ROOT>",
                out,
                flags=re.IGNORECASE,
            )
    out = re.sub(r"[A-Za-z]:\\Users\\[^\\\s\"'`]+", "<USER_HOME>", out)
    out = re.sub(r"/(?:home|Users)/[^/\s\"'`]+", "<USER_HOME>", out)
    return out


def render_canonical_skill_md(
    *,
    name: str,
    slug: str,
    description: str,
    when_to_use: Sequence[str],
    inputs: Sequence[str],
    steps: Sequence[str],
    edge_cases: Sequence[str],
    verification: Sequence[str],
    scope: str = "global",
    source: str = "distilled-chat",
) -> str:
    """Renders an agentskills.io-compatible SKILL.md with YAML frontmatter and structured workflow sections."""
    clean_slug = sanitize_skill_slug(slug or name)
    clean_name = re.sub(r"[\r\n]+", " ", str(name or clean_slug)).strip()[:80]
    clean_desc = re.sub(r'[\r\n"]+', " ", str(description or "")).strip()[:320]
    when_lines = [
        f"- {re.sub(r'^[\\-\\*]\\s*', '', s).strip()}"
        for s in when_to_use
        if str(s).strip()
    ] or [f"- Use when handling tasks related to {clean_name}."]
    input_lines = [
        f"- {re.sub(r'^[\\-\\*]\\s*', '', s).strip()}" for s in inputs if str(s).strip()
    ] or [
        "- `<target>`: Primary file, module, endpoint, or goal to apply this workflow to."
    ]
    step_lines = [
        f"{idx}. {re.sub(r'^(?:\\d+[.)]|[-*])\\s*', '', s).strip()}"
        for idx, s in enumerate([x for x in steps if str(x).strip()], start=1)
    ] or [
        "1. Review target requirements and inspect workspace context before applying changes."
    ]
    edge_lines = [
        f"- {re.sub(r'^[\\-\\*]\\s*', '', s).strip()}"
        for s in edge_cases
        if str(s).strip()
    ] or [
        "- Validate inputs, permissions, and missing dependencies cleanly before execution."
    ]
    verify_lines = [
        f"- {re.sub(r'^[\\-\\*]\\s*', '', s).strip()}"
        for s in verification
        if str(s).strip()
    ] or [
        "- Run unit/syntax/integration verification after completion to confirm zero regressions."
    ]
    return "\n".join(
        [
            "---",
            f"name: {clean_slug}",
            f'description: "{clean_desc}"',
            f"scope: {scope}",
            f"slash_command: /{clean_slug}",
            f"source: {source}",
            "---",
            "",
            f"# {clean_name}",
            "",
            "## When to Use",
            *when_lines,
            "",
            "## Inputs & Parameters",
            *input_lines,
            "",
            "## Workflow Steps",
            *step_lines,
            "",
            "## Edge Cases & Error Handling",
            *edge_lines,
            "",
            "## Verification",
            *verify_lines,
        ]
    )


def _extract_concrete_techniques(user_prompt: str, assistant_reply: str) -> List[str]:
    """Extracts specific technical stack choices and user conventions observed in a turn."""
    combined = f"{user_prompt}\n{assistant_reply}"
    low = combined.lower()
    u_low = (user_prompt or "").lower()
    techniques: List[str] = []

    if re.search(r"<!doctype\s+html|<html\b", low):
        if "<style" in low and "<script" in low:
            techniques.append(
                "Supports clean self-contained single-file HTML/CSS/JS delivery when requested."
            )
        else:
            techniques.append(
                "Separates HTML structure, CSS variables/layout, and JS logic cleanly."
            )
    if "tailwind" in low:
        techniques.append("Tailwind CSS utility styling convention.")
    if "localstorage" in low:
        techniques.append("Persists client UI state cleanly via localStorage.")
    if (
        re.search(r"--[a-z0-9\-]+\s*:", low)
        or "dark mode" in low
        or "dark theme" in u_low
    ):
        techniques.append("Uses CSS design tokens with clean dark/light theme support.")
    if "addEventListener".lower() in low or "aria-" in low:
        techniques.append(
            "Uses explicit DOM event listeners and semantic accessibility attributes."
        )
    if "fastapi" in low:
        techniques.append(
            "Uses FastAPI route handlers with typed request/response validation."
        )
    if "unittest" in low or "pytest" in low:
        techniques.append("Includes runnable automated unit/regression tests.")
    if "fetch(" in low or "async def" in low:
        techniques.append(
            "Handles async I/O cleanly with explicit try/catch and error states."
        )
    if re.search(r"\b(no\s+emoji|without\s+emoji|emoji\s+(?:epa|ayin))\b", u_low):
        techniques.append(
            "Avoid Unicode emojis in generated UI; use clean SVG/text badges."
        )
    if re.search(r"\b(vanilla|plain|pure|no\s+framework|without\s+react)\b", u_low):
        techniques.append(
            "Prefer lightweight vanilla HTML/CSS/JS without heavy bundler overhead."
        )
    if re.search(r"\b(singlish|sinhala)\b", u_low) or re.search(
        r"\b(hadanna|hadamu|kiyanna|karanna|mokakda|thiyenawa)\b", u_low
    ):
        techniques.append(
            "Communicate workflow explanations clearly in user's Singlish/Sinhala style when prompted in it."
        )

    return techniques[:6]


class SkillDistiller:
    """Distills, evolves, and retrieves reusable skills from user chats and sprints."""

    def __init__(self, plugin_mgr: Optional[PluginBundleManager] = None) -> None:
        self.plugin_mgr = plugin_mgr or PluginBundleManager()
        self._instincts_lock = threading.RLock()
        self._instincts_cache: Optional[
            Tuple[str, Optional[Tuple[int, int, int]], List[Dict[str, Any]]]
        ] = None

    def ensure_agency_presets_seeded(self, enable_core: bool = True) -> int:
        """Seeds curated Agency Specialist skills as safe local bundles if not yet present."""
        existing = {p.get("id") for p in self.plugin_mgr.load_all_custom_plugins()}
        seeded = 0
        for preset in AGENCY_SPECIALIST_SKILLS:
            pid = preset["id"]
            if pid in existing:
                continue
            item = dict(preset)
            if not enable_core:
                item["enabled"] = False
            ok, _scan = self.plugin_mgr.save_plugin(item, save_bundle_dir=True)
            if ok:
                seeded += 1
        return seeded

    def _load_existing_bundle(self, skill_id: str) -> Optional[Dict[str, Any]]:
        for p in self.plugin_mgr.load_all_custom_plugins():
            if p.get("id") == skill_id:
                return p
        return None

    def _upsert_learned_skill(
        self,
        skill_id: str,
        name: str,
        category: str,
        icon: str,
        tags: List[str],
        new_notes: List[str],
        default_guidance: str,
        source_session_id: str = "",
        pinned: bool = False,
    ) -> Optional[LearnedSkillSummary]:
        """Creates or evolves a learned SKILL.md bundle after fail-closed security validation."""
        # Sanitize all notes & reject secrets fail-closed
        safe_notes: List[str] = []
        for note in new_notes:
            clean = re.sub(r"[\r\n]+", " ", str(note or "")).strip()
            if not clean or len(clean) < 6:
                continue
            if ingest.scan_secret_content(clean) is not None:
                continue
            clean = ingest.defang_envelope_markers(clean).replace("[[SRC:", "[ [SRC:")
            safe_notes.append(clean[:220])

        existing = self._load_existing_bundle(skill_id)
        evolved = existing is not None
        prev_usage = int((existing or {}).get("usage_count", 0) or 0)
        new_usage = prev_usage + 1
        prev_tags = [str(t) for t in ((existing or {}).get("tags") or [])]
        merged_tags = list(dict.fromkeys([t.lower() for t in (prev_tags + tags) if t]))[
            :18
        ]

        # Extract existing bullet points from previous SKILL.md if present
        existing_bullets: List[str] = []
        if existing and existing.get("skill_prompt"):
            for line in str(existing["skill_prompt"]).splitlines():
                line_s = line.strip()
                if (
                    line_s.startswith("- ")
                    and not line_s.startswith("- Use when ")
                    and not line_s.startswith("- Verify ")
                ):
                    existing_bullets.append(line_s[2:].strip())
                elif re.match(r"^\d+\.\s+", line_s):
                    existing_bullets.append(re.sub(r"^\d+\.\s+", "", line_s).strip())

        merged_bullets = list(dict.fromkeys(existing_bullets + safe_notes))
        if not merged_bullets:
            merged_bullets = [default_guidance]
        # Keep the skill dense and bounded (top 8 latest/core points)
        merged_bullets = merged_bullets[-8:]

        slug = sanitize_skill_slug(skill_id.replace("learned_", "").replace("_", "-"))
        desc = f"{default_guidance} Use when working on {name.replace('Learned: ', '').lower()} tasks (Refined across {new_usage} interaction(s))."
        skill_prompt = render_canonical_skill_md(
            name=name,
            slug=slug,
            description=desc[:240],
            when_to_use=[f"Use when the task involves: {', '.join(merged_tags[:6])}."],
            inputs=[
                "`<target>`: Workspace file, component, or query matching this workflow."
            ],
            steps=merged_bullets,
            edge_cases=[
                "Confirm zero hardcoded secrets or placeholders before finalizing output."
            ],
            verification=[
                "Run relevant tests or syntax checks for all modified files."
            ],
            scope="global",
            source="distilled-chat",
        )
        skill_md_compat = [f"# {name}", f"Core Practice: {default_guidance}"] + [
            f"- {b}" for b in merged_bullets
        ]
        _ = skill_md_compat

        manifest: Dict[str, Any] = {
            "id": skill_id,
            "slug": slug,
            "slash_command": f"/{slug}",
            "scope": "global",
            "name": name,
            "category": category,
            "icon": icon,
            "description": desc[:240],
            "tags": merged_tags,
            "auto_learned": True,
            "pinned": bool((existing or {}).get("pinned", pinned)),
            "enabled": bool((existing or {}).get("enabled", True)),
            "usage_count": new_usage,
            "last_session_id": source_session_id,
            "updated_at": time.time(),
            "skill_prompt": skill_prompt,
            "raw_skill_md": skill_prompt,
        }

        scan_res = PluginScanner.scan(manifest, skill_text=skill_prompt)
        if scan_res.blocked:
            return None

        ok, _ = self.plugin_mgr.save_plugin(manifest, save_bundle_dir=True)
        if not ok:
            return None

        conf = min(0.98, round(0.68 + 0.05 * min(new_usage, 6), 2))
        return LearnedSkillSummary(
            skill_id=skill_id,
            name=name,
            category=category,
            created=not evolved,
            evolved=evolved,
            usage_count=new_usage,
            confidence=conf,
            tags=merged_tags,
            summary="; ".join(merged_bullets[-2:])[:220],
        )

    def learn_from_chat_turn(
        self,
        user_prompt: str,
        assistant_reply: str,
        session_id: str = "",
        project_path: str = "",
        force_save: bool = False,
    ) -> Optional[LearnedSkillSummary]:
        """Evaluates a completed chat turn and distills/evolves a reusable skill if substantive."""
        u_txt = (user_prompt or "").strip()
        a_txt = (assistant_reply or "").strip()
        if not u_txt or not a_txt:
            return None
        # Reject secret-containing conversations fail-closed
        if (
            ingest.scan_secret_content(u_txt) is not None
            or ingest.scan_secret_content(a_txt) is not None
        ):
            return None

        combined = f"{u_txt}\n{a_txt}"
        has_code_or_build = "```" in a_txt or bool(
            re.search(
                r"\b(build|create|make|implement|design|refactor|fix|debug|hadanna|hadamu|liyamu)\b",
                u_txt,
                re.I,
            )
        )
        has_pref_signal = bool(
            re.search(
                r"\b(prefer|always|never|style|theme|vanilla|framework|no\s+emoji|singlish|sinhala)\b",
                u_txt,
                re.I,
            )
        )

        # Skip tiny trivial greetings/one-line Q&A unless force_save=True
        substantive_code = "```" in a_txt and len(a_txt) >= 40 and has_code_or_build
        if (
            not force_save
            and not substantive_code
            and not (has_code_or_build and len(a_txt) >= 160)
            and not has_pref_signal
        ):
            return None

        techniques = _extract_concrete_techniques(u_txt, a_txt)
        first_learned: Optional[LearnedSkillSummary] = None

        # 1. Domain Workflow Skill Evolution
        for spec in _SKILL_DOMAINS:
            if spec["detect_re"].search(combined):
                notes = list(techniques)
                task_hint = re.sub(r"[\r\n]+", " ", u_txt)[:110].strip()
                if task_hint:
                    notes.append(f"Proven workflow pattern from task: '{task_hint}'")
                res = self._upsert_learned_skill(
                    skill_id=spec["slug"],
                    name=spec["name"],
                    category=spec["category"],
                    icon=spec["icon"],
                    tags=list(spec["tags"]),
                    new_notes=notes,
                    default_guidance=spec["default_guidance"],
                    source_session_id=session_id,
                )
                if res and first_learned is None:
                    first_learned = res

        # 2. User Working-Style & Preference Skill (cross-cutting across all chats)
        style_notes = [
            t
            for t in techniques
            if any(
                k in t.lower()
                for k in (
                    "emoji",
                    "vanilla",
                    "singlish",
                    "sinhala",
                    "dark",
                    "self-contained",
                    "test",
                )
            )
        ]
        if has_pref_signal or style_notes:
            if not style_notes and has_pref_signal:
                clean_u = re.sub(r"[\r\n]+", " ", u_txt)[:140].strip()
                style_notes = [f"Honors user workflow directive: '{clean_u}'"]
            style_res = self._upsert_learned_skill(
                skill_id="learned_user_working_style",
                name="Learned: User Working Style & Habits",
                category="User Workflow Style",
                icon="user",
                tags=[
                    "style",
                    "preference",
                    "workflow",
                    "user",
                    "habit",
                    "web",
                    "code",
                    "chat",
                ],
                new_notes=style_notes,
                default_guidance="Adapt architecture, UI theme, language register (Sinhala/Singlish/English), and code structure to the user's demonstrated habits.",
                source_session_id=session_id,
                pinned=True,
            )
            for sn in style_notes[:2]:
                self.record_instinct(
                    trigger="chat and engineering response formatting",
                    action=sn,
                    domain="code-style",
                    project_path=project_path,
                    confidence_delta=0.2,
                )
            if style_res and first_learned is None:
                first_learned = style_res

        # Record project-scoped instinct for the top concrete workflow technique
        if techniques:
            dom = first_learned.skill_id if first_learned else "workflow"
            self.record_instinct(
                trigger=f"when handling {dom.replace('learned_', '').replace('_', ' ')} tasks",
                action=techniques[0],
                domain=dom,
                project_path=project_path,
                confidence_delta=0.15,
            )

        # 3. Fallback custom workflow capture if user explicitly requested save
        if force_save and first_learned is None:
            words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", u_txt)][:4]
            slug = "learned_custom_" + (
                "_".join(words) if words else str(int(time.time()))
            )
            snippet = re.sub(r"[\r\n]+", " ", a_txt)[:180].strip()
            first_learned = self._upsert_learned_skill(
                skill_id=slug[:48],
                name=f"Learned: {' '.join(words).title() or 'Custom Workflow'}",
                category="Learned Workflow",
                icon="zap",
                tags=words or ["workflow", "custom"],
                new_notes=[f"Task: {u_txt[:100]}", f"Approach: {snippet}"],
                default_guidance="Apply reusable pattern distilled directly from verified chat solution.",
                source_session_id=session_id,
            )

        return first_learned

    def distill_workflow_draft(
        self,
        prompt: str = "",
        response: str = "",
        history: Optional[Sequence[Dict[str, str]]] = None,
        task_summary: Optional[Dict[str, Any]] = None,
        project_path: str = "",
        scope: str = "global",
        source: str = "distilled-chat",
        llm_fn: Optional[Callable[[str, str], Tuple[bool, str]]] = None,
    ) -> Dict[str, Any]:
        """Distills a chat turn, multi-turn session, or completed Cowork task into an editable SKILL.md draft."""
        segments: List[str] = []
        primary_goal = (prompt or "").strip()
        primary_reply = (response or "").strip()

        if isinstance(task_summary, dict) and task_summary:
            t_title = str(task_summary.get("title") or "").strip()
            t_goal = str(task_summary.get("goal") or "").strip()
            t_chk = [
                f"- [{'x' if item.get('completed') else ' '}] {item.get('task', '')}"
                for item in (task_summary.get("checklist") or [])
                if isinstance(item, dict) and item.get("task")
            ]
            t_deliv = [
                str(d)
                for d in (task_summary.get("deliverables") or [])
                if str(d).strip()
            ]
            t_logs = [
                str(l.get("message") or l) if isinstance(l, dict) else str(l)
                for l in (task_summary.get("logs") or [])[-8:]  # noqa: E741
            ]
            primary_goal = primary_goal or f"{t_title}: {t_goal}".strip(": ")
            segments.append(
                "\n".join(
                    [f"Task Title: {t_title}", f"Objective: {t_goal}"]
                    + (["Checklist:", *t_chk] if t_chk else [])
                    + (
                        ["Deliverables:", *[f"- {d}" for d in t_deliv]]
                        if t_deliv
                        else []
                    )
                    + (
                        ["Execution Log:", *[f"- {x}" for x in t_logs]]
                        if t_logs
                        else []
                    )
                )
            )
            source = "distilled-cowork"

        if history and isinstance(history, Sequence):
            hist_lines: List[str] = []
            for h in list(history)[-12:]:
                if not isinstance(h, dict):
                    continue
                role = str(h.get("role") or "user").upper()
                content = str(h.get("content") or h.get("text") or "").strip()
                if content:
                    hist_lines.append(f"{role}: {content[:900]}")
                    if role == "USER" and not primary_goal:
                        primary_goal = content[:240]
            if hist_lines:
                segments.append("\n".join(hist_lines))
                if len(hist_lines) >= 3 and source == "distilled-chat":
                    source = "distilled-session"

        if primary_goal or primary_reply:
            segments.append(f"USER: {primary_goal}\nASSISTANT: {primary_reply}")

        raw_transcript = "\n\n".join(s for s in segments if s.strip()).strip()
        if not raw_transcript:
            return {
                "success": False,
                "error": "Provide a conversation turn, session history, or Cowork task to distill.",
            }

        # Fail-closed security checks before synthesis or storage
        if ingest.scan_secret_content(raw_transcript) is not None:
            return {
                "success": False,
                "error": "Rejected: Secret or credential pattern detected in source workflow.",
            }
        pre_scan = PluginScanner.scan(
            {"id": "draft_probe", "name": primary_goal[:60] or "Draft"},
            skill_text=raw_transcript,
        )
        if pre_scan.blocked:
            return {
                "success": False,
                "error": "Rejected: Unsafe instruction override or XSS/script pattern detected in source workflow.",
            }

        safe_transcript = _generalize_workflow_literals(
            ingest.defang_envelope_markers(raw_transcript).replace("[[SRC:", "[ [SRC:"),
            project_path=project_path,
        )

        # Infer baseline metadata deterministically
        matched_domain = next(
            (d for d in _SKILL_DOMAINS if d["detect_re"].search(safe_transcript)), None
        )
        techniques = _extract_concrete_techniques(
            primary_goal, primary_reply or safe_transcript
        )

        # Extract candidate steps from numbered lists or shell/code commands
        extracted_steps: List[str] = []
        for ln in (primary_reply or safe_transcript).splitlines():
            ls = ln.strip()
            if re.match(r"^\d+[.)]\s+\S+", ls):
                extracted_steps.append(re.sub(r"^\d+[.)]\s+", "", ls)[:220])
            elif re.match(r"^[-*]\s+\*\*[^*]+\*\*", ls):
                extracted_steps.append(ls[2:].strip()[:220])
        if not extracted_steps and isinstance(task_summary, dict):
            for item in task_summary.get("checklist") or []:
                if isinstance(item, dict) and item.get("task"):
                    extracted_steps.append(str(item["task"]).strip()[:220])
        for tech in techniques:
            if tech not in extracted_steps:
                extracted_steps.append(tech)
        if not extracted_steps:
            extracted_steps = [
                f"Analyze inputs and workspace structure for: {_generalize_workflow_literals(primary_goal[:140], project_path)}.",
                "Apply structured, dependency-minimal implementation following clean conventions.",
                "Verify behavior with syntax/unit/runtime checks before finalizing.",
            ]

        words = [
            w.lower()
            for w in re.findall(r"[a-zA-Z0-9]{3,}", primary_goal or safe_transcript)
            if w.lower()
            not in {
                "the",
                "and",
                "for",
                "with",
                "this",
                "that",
                "how",
                "what",
                "meka",
                "eka",
                "hadanna",
            }
        ][:4]
        default_slug = sanitize_skill_slug(
            "-".join(words)
            if words
            else (
                matched_domain["slug"].replace("learned_", "")
                if matched_domain
                else "custom-workflow"
            )
        )
        default_title = (
            " ".join(w.title() for w in default_slug.split("-"))[:64]
            or "Custom Workflow"
        )
        default_category = (
            matched_domain["category"] if matched_domain else "Workflow Skill"
        )
        default_tags = list(
            dict.fromkeys(
                (matched_domain["tags"][:5] if matched_domain else []) + words
            )
        )[:8] or ["workflow"]
        default_desc = f"Executes the {default_title} workflow. Use when the user asks to {' '.join(words[:4]) or 'repeat this workflow'}."

        meta = {
            "name": default_title,
            "slug": default_slug,
            "category": default_category,
            "description": default_desc,
            "tags": default_tags,
            "when_to_use": [
                f"Use when tasks require: {', '.join(default_tags[:5])}.",
                "Use when repeating the generalized procedure captured in Workflow Steps.",
            ],
            "inputs": [
                "`<WORKSPACE_ROOT>`: Target repository or directory if file edits apply.",
                "`<target>`: Specific module, endpoint, feature, or query supplied by the user.",
            ],
            "steps": extracted_steps[:7],
            "edge_cases": [
                "Avoid hardcoding environment-specific user paths, temporary tokens, or API keys.",
                "Degrade cleanly and report concrete blockers when required dependencies are missing.",
            ],
            "verification": [
                "Run relevant unit tests, syntax checks (`node --check` / `python -m unittest` / `cargo test`), or endpoint checks.",
            ],
        }

        used_llm = False
        if llm_fn is not None:
            sys_distill = (
                "You are an Agent Skills Distiller following the agentskills.io SKILL.md standard. "
                "Abstract the transcript below into a GENERAL, REUSABLE procedural workflow skill. "
                "Replace one-off literals/paths with clean parameter placeholders (<WORKSPACE_ROOT>, <target>). "
                "Reply ONLY with valid JSON having keys: name, slug (kebab-case <=48 chars), category, "
                "description (must include 'Use when ...'), tags (list of short strings), when_to_use (list), "
                "inputs (list), steps (list of ordered actionable strings), edge_cases (list), verification (list)."
            )
            usr_distill = f"Transcript:\n{safe_transcript[:4200]}"
            try:
                ok_llm, raw_llm = llm_fn(sys_distill, usr_distill)
                if ok_llm and raw_llm:
                    m_json = re.search(r"\{[\s\S]*\}", raw_llm)
                    if m_json:
                        parsed = json.loads(m_json.group(0))
                        if (
                            isinstance(parsed, dict)
                            and isinstance(parsed.get("steps"), list)
                            and parsed["steps"]
                        ):
                            if ingest.scan_secret_content(json.dumps(parsed)) is None:
                                meta["name"] = str(parsed.get("name") or meta["name"])[
                                    :80
                                ]
                                meta["slug"] = sanitize_skill_slug(
                                    str(parsed.get("slug") or meta["slug"])
                                )
                                meta["category"] = str(
                                    parsed.get("category") or meta["category"]
                                )[:48]
                                meta["description"] = str(
                                    parsed.get("description") or meta["description"]
                                )[:320]
                                if isinstance(parsed.get("tags"), list):
                                    meta["tags"] = [
                                        str(t).lower()[:32]
                                        for t in parsed["tags"]
                                        if str(t).strip()
                                    ][:10] or meta["tags"]
                                for k in (
                                    "when_to_use",
                                    "inputs",
                                    "steps",
                                    "edge_cases",
                                    "verification",
                                ):
                                    if isinstance(parsed.get(k), list) and parsed[k]:
                                        meta[k] = [
                                            str(x).strip()[:260]
                                            for x in parsed[k]
                                            if str(x).strip()
                                        ][:8]
                                used_llm = True
            except Exception:
                used_llm = False

        target_scope = "project" if (scope == "project" and project_path) else "global"
        skill_md = render_canonical_skill_md(
            name=meta["name"],
            slug=meta["slug"],
            description=meta["description"],
            when_to_use=meta["when_to_use"],
            inputs=meta["inputs"],
            steps=meta["steps"],
            edge_cases=meta["edge_cases"],
            verification=meta["verification"],
            scope=target_scope,
            source=source,
        )
        prefix = "proj_" if target_scope == "project" else "skill_"
        skill_id = f"{prefix}{meta['slug'].replace('-', '_')}"[:56]
        scan_res = PluginScanner.scan(
            {
                "id": skill_id,
                "name": meta["name"],
                "description": meta["description"],
                "category": meta["category"],
            },
            skill_text=skill_md,
        )
        if scan_res.blocked:
            return {
                "success": False,
                "error": "Distilled draft blocked by PluginScanner security policy.",
                "scan": scan_res.to_dict(),
            }

        return {
            "success": True,
            "used_llm": used_llm,
            "draft": {
                "id": skill_id,
                "slug": meta["slug"],
                "slash_command": f"/{meta['slug']}",
                "name": meta["name"],
                "category": meta["category"],
                "description": meta["description"],
                "tags": meta["tags"],
                "scope": target_scope,
                "project_path": project_path if target_scope == "project" else "",
                "source": source,
                "skill_md": skill_md,
            },
            "scan": scan_res.to_dict(),
        }

    def save_distilled_skill(
        self,
        *,
        name: str,
        slug: str,
        description: str,
        skill_md: str,
        category: str = "Workflow Skill",
        tags: Optional[Sequence[str]] = None,
        scope: str = "global",
        project_path: str = "",
        skill_id: str = "",
    ) -> Dict[str, Any]:
        """Security-scans and persists an edited/reviewed workflow SKILL.md to global or workspace storage."""
        clean_md = (skill_md or "").strip()
        if not clean_md:
            return {"success": False, "error": "SKILL.md content cannot be empty."}
        if ingest.scan_secret_content(f"{name}\n{description}\n{clean_md}") is not None:
            return {
                "success": False,
                "error": "Rejected: Secret or credential material detected in SKILL.md.",
            }

        fm, _ = parse_skill_md_frontmatter(clean_md)
        clean_slug = sanitize_skill_slug(slug or fm.get("name") or name)
        clean_name = re.sub(
            r"[\r\n]+", " ", str(name or fm.get("name") or clean_slug)
        ).strip()[:80]
        clean_desc = re.sub(
            r"[\r\n]+",
            " ",
            str(description or fm.get("description") or f"Workflow skill {clean_name}"),
        ).strip()[:320]
        target_scope = "project" if (scope == "project" and project_path) else "global"
        final_id = re.sub(
            r"[^a-zA-Z0-9_\-]",
            "_",
            skill_id
            or f"{'proj_' if target_scope == 'project' else 'skill_'}{clean_slug.replace('-', '_')}",
        )[:56]

        tag_list = [
            re.sub(r"[^a-zA-Z0-9_\-]", "", str(t).lower())
            for t in (tags or [])
            if str(t).strip()
        ]
        if not tag_list:
            tag_list = [w for w in clean_slug.split("-") if len(w) >= 2][:6]

        item = {
            "id": final_id,
            "slug": clean_slug,
            "slash_command": f"/{clean_slug}",
            "name": clean_name,
            "category": (category or "Workflow Skill").strip()[:48],
            "description": clean_desc,
            "tags": tag_list,
            "scope": target_scope,
            "auto_learned": True,
            "enabled": True,
            "usage_count": 1,
            "updated_at": time.time(),
            "icon": "layers" if target_scope == "project" else "zap",
            "skill_prompt": clean_md,
            "raw_skill_md": clean_md,
        }

        if target_scope == "project":
            ok, scan_res = self.plugin_mgr.save_workspace_skill(project_path, item)
        else:
            ok, scan_res = self.plugin_mgr.save_plugin(item, save_bundle_dir=True)

        if not ok:
            return {
                "success": False,
                "error": "Skill rejected by PluginScanner security policy.",
                "scan": scan_res.to_dict(),
            }
        return {"success": True, "skill": item, "scan": scan_res.to_dict()}

    def learn_from_sprint(
        self,
        task_prompt: str,
        code_updates: Optional[Dict[str, str]] = None,
        qa_verdict: str = "",
        plan: str = "",
        workspace_dir: str = "",
    ) -> Optional[LearnedSkillSummary]:
        """Distills reusable skills after a MultiAgentTeam or Cowork sprint finishes."""
        file_names = list((code_updates or {}).keys())
        sample_code = "\n".join(
            f"File {k}:\n{(v or '')[:600]}"
            for k, v in list((code_updates or {}).items())[:3]
        )
        notes_blob = f"Plan: {plan[:400]}\nFiles: {', '.join(file_names)}\nQA: {qa_verdict[:250]}\n{sample_code}"
        return self.learn_from_chat_turn(
            user_prompt=task_prompt,
            assistant_reply=notes_blob,
            session_id=f"sprint_{int(time.time())}",
            project_path=workspace_dir,
            force_save=bool(file_names),
        )

    def list_learned_skills(self) -> List[Dict[str, Any]]:
        """Returns all auto-learned skills sorted by usage count and recency."""
        learned = []
        for p in self.plugin_mgr.load_all_custom_plugins():
            if p.get("auto_learned") or str(p.get("id", "")).startswith("learned_"):
                learned.append(p)
        learned.sort(
            key=lambda x: (
                -int(x.get("usage_count", 0) or 0),
                -float(x.get("updated_at", 0.0) or 0.0),
            )
        )
        return learned

    def _instincts_path(self) -> Path:
        return self.plugin_mgr.bundles_dir.parent / "instincts.json"

    @staticmethod
    def _clone_instinct_records(
        items: Sequence[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for x in items:
            copied = dict(x)
            if "project_ids" in copied and isinstance(copied["project_ids"], list):
                copied["project_ids"] = list(copied["project_ids"])
            out.append(copied)
        return out

    @staticmethod
    def _stat_is_symlink_or_reparse(st: os.stat_result) -> bool:
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", None)
        if attrs is None:
            return False
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

    def _load_instincts(self) -> List[Dict[str, Any]]:
        p = self._instincts_path()
        path_key = os.path.normcase(os.path.abspath(os.fspath(p)))
        try:
            st = os.lstat(p)
            stat_sig: Optional[Tuple[int, int, int]] = (
                (st.st_mtime_ns, st.st_size, st.st_ino)
                if (
                    not self._stat_is_symlink_or_reparse(st)
                    and stat.S_ISREG(st.st_mode)
                )
                else None
            )
        except OSError:
            stat_sig = None

        with self._instincts_lock:
            if (
                self._instincts_cache is not None
                and self._instincts_cache[0] == path_key
                and self._instincts_cache[1] == stat_sig
            ):
                return self._clone_instinct_records(self._instincts_cache[2])

        if stat_sig is None:
            with self._instincts_lock:
                self._instincts_cache = (path_key, None, [])
            return []

        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            parsed = [x for x in (data.get("instincts") or []) if isinstance(x, dict)]
        except Exception:
            with self._instincts_lock:
                self._instincts_cache = None
            return []

        with self._instincts_lock:
            self._instincts_cache = (path_key, stat_sig, parsed)
        return self._clone_instinct_records(parsed)

    def _save_instincts(self, items: List[Dict[str, Any]]) -> None:
        p = self._instincts_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            st = None
        if st is not None and (
            self._stat_is_symlink_or_reparse(st) or not stat.S_ISREG(st.st_mode)
        ):
            with self._instincts_lock:
                self._instincts_cache = None
            raise ValueError(
                f"Refusing to write non-regular or symlinked instincts file '{p.name}'."
            )
        tmp = p.with_suffix(".tmp")
        try:
            tmp.write_text(
                json.dumps({"version": 2, "instincts": items[-200:]}, indent=2),
                encoding="utf-8",
            )
            tmp.replace(p)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        finally:
            with self._instincts_lock:
                self._instincts_cache = None

    def record_instinct(
        self,
        trigger: str,
        action: str,
        domain: str = "workflow",
        project_path: str = "",
        confidence_delta: float = 0.15,
    ) -> Optional[InstinctRecord]:
        """Records an atomic instinct, isolated by project hash until proven across >= 2 projects."""
        t_clean = re.sub(r"[\r\n]+", " ", str(trigger or "")).strip()[:140]
        a_clean = re.sub(r"[\r\n]+", " ", str(action or "")).strip()[:220]
        if len(t_clean) < 4 or len(a_clean) < 6:
            return None
        combined = f"{t_clean}\n{a_clean}"
        if ingest.scan_secret_content(combined) is not None:
            return None
        scan = PluginScanner.scan(
            {"id": "instinct", "name": t_clean, "description": a_clean},
            skill_text=a_clean,
        )
        if scan.blocked:
            return None

        t_clean = ingest.defang_envelope_markers(t_clean)
        a_clean = ingest.defang_envelope_markers(a_clean)
        proj_id = compute_project_scope_id(project_path)
        iid = hashlib.sha256(
            f"{domain.lower()}|{a_clean.lower()}".encode("utf-8")
        ).hexdigest()[:12]

        items = self._load_instincts()
        existing = next((x for x in items if x.get("id") == iid), None)
        if existing is None:
            rec = InstinctRecord(
                id=iid,
                trigger=t_clean,
                action=a_clean,
                domain=domain.lower(),
                confidence=round(min(0.95, 0.50 + max(0.0, confidence_delta)), 2),
                scope="global" if proj_id == "global" else "project",
                project_ids=[proj_id],
                evidence_count=1,
                updated_at=time.time(),
            )
            items.append(asdict(rec))
            self._save_instincts(items)
            return rec

        pids = list(
            dict.fromkeys(
                [str(p) for p in (existing.get("project_ids") or [])] + [proj_id]
            )
        )
        conf = round(
            min(
                0.98,
                float(existing.get("confidence", 0.55)) + max(0.05, confidence_delta),
            ),
            2,
        )
        ev_cnt = int(existing.get("evidence_count", 1) or 1) + 1
        # Promote project-scoped instinct to global once verified in >=2 distinct workspaces with >=0.85 confidence
        distinct_real = [p for p in pids if p != "global"]
        promoted_global = (
            existing.get("scope") == "global"
            or proj_id == "global"
            or (len(distinct_real) >= 2 and conf >= 0.85)
        )
        existing["project_ids"] = pids
        existing["confidence"] = conf
        existing["evidence_count"] = ev_cnt
        existing["scope"] = "global" if promoted_global else "project"
        existing["updated_at"] = time.time()
        self._save_instincts(items)
        return InstinctRecord(
            **{
                k: existing[k]
                for k in InstinctRecord.__dataclass_fields__
                if k in existing
            }
        )

    def list_instincts(
        self, project_path: str = "", include_global: bool = True
    ) -> List[Dict[str, Any]]:
        """Returns global and matching-project instincts without cross-project contamination."""
        proj_id = compute_project_scope_id(project_path)
        items = self._load_instincts()
        filtered: List[Dict[str, Any]] = []
        for it in items:
            scope = it.get("scope", "project")
            pids = it.get("project_ids") or []
            if scope == "global":
                if include_global:
                    filtered.append(it)
            elif proj_id != "global" and proj_id in pids:
                filtered.append(it)
        filtered.sort(
            key=lambda x: (
                -float(x.get("confidence", 0.0)),
                -int(x.get("evidence_count", 0)),
            )
        )
        return filtered

    def format_instincts_context(
        self, project_path: str = "", max_chars: int = 700
    ) -> str:
        """Formats highest-confidence scoped instincts concisely for prompt injection."""
        instincts = [
            i
            for i in self.list_instincts(project_path=project_path)
            if float(i.get("confidence", 0.0)) >= 0.60
        ]
        if not instincts:
            return ""
        lines: List[str] = []
        used = 0
        for ins in instincts[:5]:
            entry = f"- [Instinct:{ins.get('scope', 'project')} conf={ins.get('confidence', 0.6):.2f}] {ins.get('action')}"
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines)

    def build_skills_context(
        self,
        query: str,
        base_catalog: Optional[Sequence[Dict[str, Any]]] = None,
        max_chars: int = 2400,
        project_path: str = "",
        force_skill_ids: Optional[Sequence[str]] = None,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Selects relevant learned/workspace/agency skills + scoped instincts for prompt injection."""
        instinct_blk = self.format_instincts_context(
            project_path=project_path, max_chars=min(650, max_chars // 3)
        )
        skill_budget = max(
            800, max_chars - (len(instinct_blk) + 20 if instinct_blk else 0)
        )
        selected = self.plugin_mgr.select_active_skills(
            query=query,
            base_catalog=base_catalog,
            max_items=8,
            project_path=project_path,
            force_skill_ids=force_skill_ids,
        )
        ctx = self.plugin_mgr.format_active_skills_context(
            query=query,
            base_catalog=base_catalog,
            max_chars=skill_budget,
            project_path=project_path,
            force_skill_ids=force_skill_ids,
            preselected=selected,
        )
        if instinct_blk:
            ctx = f"{ctx}\n\n# Active Scoped Instincts\n{instinct_blk}".strip()
        applied_meta = [
            {
                "id": s["id"],
                "slug": s.get("slug", ""),
                "slash_command": s.get("slash_command", ""),
                "scope": s.get("scope", "global"),
                "name": s["name"],
                "category": s["category"],
                "auto_learned": s["auto_learned"],
                "usage_count": s["usage_count"],
                "forced": bool(s.get("forced", False)),
            }
            for s in selected[:6]
            if s.get("id") and s["id"] != "_core_capabilities"
        ]
        return ctx, applied_meta

    def bump_skill_usage(self, skill_id: str, project_path: str = "") -> None:
        """Safely increments usage_count when a skill is explicitly invoked via slash command."""
        try:
            target = next(
                (
                    p
                    for p in self.plugin_mgr.load_all_custom_plugins(
                        project_path=project_path
                    )
                    if p.get("id") == skill_id
                ),
                None,
            )
            if not target or target.get("scan_blocked"):
                return
            updated = dict(target)
            updated["usage_count"] = int(updated.get("usage_count", 0) or 0) + 1
            updated["updated_at"] = time.time()
            if updated.get("scope") == "project" and project_path:
                self.plugin_mgr.save_workspace_skill(project_path, updated)
            else:
                self.plugin_mgr.save_plugin(
                    updated,
                    save_bundle_dir=bool(
                        (self.plugin_mgr.bundles_dir / skill_id).is_dir()
                    ),
                )
        except Exception:
            pass

    def optimize_skill_with_autoresearch(
        self,
        skill_id: str,
        llm_fn: Callable[[str, str], Tuple[bool, str]],
        scenarios: Optional[Sequence[str]] = None,
        criteria: Optional[Sequence[str]] = None,
        max_rounds: int = 3,
        project_path: str = "",
    ) -> Dict[str, Any]:
        """Karpathy-style Executor -> Analyst -> Mutator self-improvement loop with security gates.

        Generates or evaluates test scenarios, scores binary pass/fail criteria, proposes ONE surgical
        mutation per round, screens every candidate through PluginScanner + secret scanner fail-closed,
        and keeps only mutations that strictly beat the baseline pass rate.
        """
        existing = next(
            (
                p
                for p in self.plugin_mgr.load_all_custom_plugins(
                    project_path=project_path
                )
                if p.get("id") == skill_id
            ),
            None,
        )
        if not existing:
            return {
                "success": False,
                "error": f"Custom or learned skill '{skill_id}' not found.",
            }

        orig_prompt = str(
            existing.get("raw_skill_md")
            or existing.get("skill_prompt")
            or existing.get("description")
            or ""
        ).strip()
        if not orig_prompt:
            return {"success": False, "error": "Skill prompt body is empty."}

        test_scenarios = list(
            scenarios
            or [
                f"Apply '{existing.get('name', skill_id)}' cleanly to a minimal production task and note edge cases.",
                f"Handle an incomplete or noisy user request while enforcing all guardrails of '{existing.get('name', skill_id)}'.",
            ]
        )[:4]
        eval_criteria = list(
            criteria
            or [
                "Follows explicit workflow constraints without inventing ungrounded facts or placeholders",
                "Handles edge cases and error states cleanly with runnable concrete steps",
                "Maintains concise direct formatting matching user language register",
            ]
        )[:6]

        def _evaluate_prompt(candidate_text: str) -> Tuple[float, List[Dict[str, Any]]]:
            total_checks = 0
            passed_checks = 0
            failures: List[Dict[str, Any]] = []
            for idx, sc in enumerate(test_scenarios):
                ok_exec, out_exec = llm_fn(
                    f"<skill_under_test>\n{candidate_text}\n</skill_under_test>", sc
                )
                if not ok_exec or not (out_exec or "").strip():
                    total_checks += len(eval_criteria)
                    failures.append(
                        {
                            "scenario_index": idx,
                            "scenario": sc,
                            "failed_criteria": list(eval_criteria),
                            "output": "",
                        }
                    )
                    continue
                judge_sys = "You are a strict binary skill evaluator. Reply ONLY as JSON lines or PASS/FAIL list for each numbered criterion."
                crit_list = "\n".join(
                    f"{ci + 1}. {c}" for ci, c in enumerate(eval_criteria)
                )
                judge_usr = f"Scenario: {sc}\nOutput:\n{out_exec[:1500]}\nCriteria:\n{crit_list}"
                ok_j, out_j = llm_fn(judge_sys, judge_usr)
                verdicts = (
                    re.findall(
                        r"\b(PASS|YES|TRUE|FAIL|NO|FALSE)\b", (out_j or "").upper()
                    )
                    if ok_j
                    else []
                )
                sc_failed: List[str] = []
                for ci, crit in enumerate(eval_criteria):
                    total_checks += 1
                    v = verdicts[ci] if ci < len(verdicts) else "FAIL"
                    if v in ("PASS", "YES", "TRUE"):
                        passed_checks += 1
                    else:
                        sc_failed.append(crit)
                if sc_failed:
                    failures.append(
                        {
                            "scenario_index": idx,
                            "scenario": sc,
                            "failed_criteria": sc_failed,
                            "output": out_exec[:400],
                        }
                    )
            score = round(passed_checks / max(1, total_checks), 3)
            return score, failures

        baseline_score, cur_failures = _evaluate_prompt(orig_prompt)
        best_prompt = orig_prompt
        best_score = baseline_score
        changelog: List[Dict[str, Any]] = []

        for rnd in range(1, max(1, min(int(max_rounds), 5)) + 1):
            if not cur_failures or best_score >= 1.0:
                break
            diag_sys = "You are the Analyst agent. Diagnose why these skill checks failed and pick ONE strategy: add_constraint, add_example, add_edge_case, or restructure."
            diag_usr = json.dumps(cur_failures[:2], ensure_ascii=False)[:1400]
            ok_d, diagnosis = llm_fn(diag_sys, diag_usr)
            if not ok_d or not (diagnosis or "").strip():
                break

            mut_sys = (
                "You are the Mutator agent. Apply ONE surgical addition or refinement to fix the diagnosed gap. "
                "Output the complete improved SKILL.md markdown without changing core safety guardrails."
            )
            mut_usr = (
                f"Diagnosis:\n{diagnosis[:600]}\n\nCurrent SKILL.md:\n{best_prompt}"
            )
            ok_m, cand_prompt = llm_fn(mut_sys, mut_usr)
            cand_clean = (cand_prompt or "").strip()
            if not ok_m or len(cand_clean) < 20 or cand_clean == best_prompt:
                continue

            # Security Gate (B6/T39): reject any candidate containing secrets or prompt overrides
            if ingest.scan_secret_content(cand_clean) is not None:
                changelog.append(
                    {
                        "round": rnd,
                        "kept": False,
                        "reason": "Blocked: secret pattern detected in mutation",
                    }
                )
                continue
            scan = PluginScanner.scan(
                {
                    "id": skill_id,
                    "name": existing.get("name", skill_id),
                    "description": existing.get("description", ""),
                },
                skill_text=cand_clean,
            )
            if scan.blocked:
                changelog.append(
                    {
                        "round": rnd,
                        "kept": False,
                        "reason": f"Blocked by PluginScanner: {'; '.join(scan.findings)}",
                    }
                )
                continue

            cand_score, cand_failures = _evaluate_prompt(cand_clean)
            if cand_score > best_score:
                changelog.append(
                    {
                        "round": rnd,
                        "kept": True,
                        "score_before": best_score,
                        "score_after": cand_score,
                        "diagnosis": diagnosis[:180],
                    }
                )
                best_score = cand_score
                best_prompt = cand_clean
                cur_failures = cand_failures
            else:
                changelog.append(
                    {
                        "round": rnd,
                        "kept": False,
                        "score_before": best_score,
                        "score_after": cand_score,
                        "reason": "Did not exceed best score; reverted",
                    }
                )

        if best_prompt != orig_prompt and best_score > baseline_score:
            updated_item = dict(existing)
            updated_item["skill_prompt"] = best_prompt
            updated_item["raw_skill_md"] = best_prompt
            if updated_item.get("scope") == "project" and project_path:
                self.plugin_mgr.save_workspace_skill(project_path, updated_item)
            else:
                self.plugin_mgr.save_plugin(updated_item, save_bundle_dir=True)

        return {
            "success": True,
            "skill_id": skill_id,
            "baseline_score": baseline_score,
            "final_score": best_score,
            "improved": best_score > baseline_score,
            "changelog": changelog,
        }

    def optimize_skill_with_gepa_traces(
        self,
        skill_id: str,
        trace_diagnostics: Sequence[Dict[str, Any]],
        llm_fn: Callable[[str, str], Tuple[bool, str]],
        scenarios: Optional[Sequence[str]] = None,
        criteria: Optional[Sequence[str]] = None,
        max_rounds: int = 3,
        project_path: str = "",
    ) -> Dict[str, Any]:
        """GEPA-style reflective trace evolution feeding weakest-step trace diagnostics before mutation."""
        diag_summary = "\n".join(
            f"- trace={d.get('trace_id', '?')} weakest={d.get('weakest_step', '?')} reason={str(d.get('reason', ''))[:160]}"
            for d in list(trace_diagnostics)[:6]
            if isinstance(d, dict)
        )
        base_criteria = list(criteria or [])
        if diag_summary and not base_criteria:
            base_criteria = [
                "Resolves recorded weakest-step failures cleanly without redundant tool loops",
                "Enforces explicit output schema and handles edge cases concisely",
            ]
        extra_scenarios = list(scenarios or [])
        if diag_summary and not extra_scenarios:
            extra_scenarios = [
                f"Reproduce & prevent these observed execution failures cleanly:\n{diag_summary}",
            ]
        res = self.optimize_skill_with_autoresearch(
            skill_id=skill_id,
            llm_fn=llm_fn,
            scenarios=extra_scenarios or None,
            criteria=base_criteria or None,
            max_rounds=max_rounds,
            project_path=project_path,
        )
        res["mode"] = "gepa_trace_reflective"
        res["diagnostics_count"] = len(list(trace_diagnostics))
        return res

    def benchmark_skill_ab(
        self,
        skill_id: str,
        prompt: str,
        assertions: Sequence[str],
        llm_fn: Callable[[str, str], Tuple[bool, str]],
        *,
        project_path: str = "",
        runs: int = 2,
    ) -> Dict[str, Any]:
        """Runs blind A/B expectation grading (`with_skill` vs baseline) using SkillGrader."""
        if __package__ == "research":
            from research.skill_eval import SkillGrader
        else:
            from skill_eval import SkillGrader

        existing = next(
            (
                p
                for p in self.plugin_mgr.load_all_custom_plugins(
                    project_path=project_path
                )
                if p.get("id") == skill_id
            ),
            None,
        )
        if not existing:
            return {"success": False, "error": f"Skill '{skill_id}' not found."}
        skill_body = str(
            existing.get("raw_skill_md")
            or existing.get("skill_prompt")
            or existing.get("description")
            or ""
        ).strip()
        all_runs = []
        last_with, last_base = "", ""
        n_runs = max(1, min(3, int(runs)))
        for idx in range(1, n_runs + 1):
            t0 = time.perf_counter()
            ok_w, out_w = llm_fn(
                f"Apply skill instructions strictly:\n{skill_body[:2400]}", prompt
            )
            dt_w = (time.perf_counter() - t0) * 1000.0
            t1 = time.perf_counter()
            ok_b, out_b = llm_fn(
                "Solve cleanly using standard engineering judgment.", prompt
            )
            dt_b = (time.perf_counter() - t1) * 1000.0
            last_with = out_w if ok_w else ""
            last_base = out_b if ok_b else ""
            all_runs.append(
                SkillGrader.grade_output(
                    last_with,
                    assertions,
                    eval_id=1,
                    configuration="with_skill",
                    run_number=idx,
                    duration_ms=dt_w,
                    baseline_output=last_base,
                )
            )
            all_runs.append(
                SkillGrader.grade_output(
                    last_base,
                    assertions,
                    eval_id=1,
                    configuration="without_skill",
                    run_number=idx,
                    duration_ms=dt_b,
                )
            )

        summary = SkillGrader.aggregate_benchmark(all_runs)
        blind = SkillGrader.blind_ab_compare(last_with, last_base, assertions)
        return {
            "success": True,
            "skill_id": skill_id,
            "summary": summary,
            "blind_ab": blind,
            "runs": [r.to_dict() for r in all_runs],
        }
