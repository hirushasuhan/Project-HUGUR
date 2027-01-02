"""Internal workflow submodule for research.skill_learner."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from research import ingest
from research.plugin_manager import (
    sanitize_skill_slug,
)

# ---------------------------------------------------------------------------
# Self-Evolving Workflow & Preference Skill Distiller
# ---------------------------------------------------------------------------
_SKILL_DOMAINS: list[dict[str, Any]] = [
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
    tool_trace: Sequence[dict[str, Any]] | None = None,
    history: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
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
    reasons: list[str] = []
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


def _extract_concrete_techniques(user_prompt: str, assistant_reply: str) -> list[str]:
    """Extracts specific technical stack choices and user conventions observed in a turn."""
    combined = f"{user_prompt}\n{assistant_reply}"
    low = combined.lower()
    u_low = (user_prompt or "").lower()
    techniques: list[str] = []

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
