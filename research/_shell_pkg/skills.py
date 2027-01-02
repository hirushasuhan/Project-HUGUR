"""Skill storage, matching, and shell banner helpers for ``research.shell``."""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

from research._shell_pkg.terminal import (
    BOLD,
    BRIGHT_BLUE,
    BRIGHT_CYAN,
    BRIGHT_MAGENTA,
    CYAN,
    DEVELOPER_CREDIT,
    DIM,
    HUGUR_ASCII_LOGO,
    HUGUR_BANNER_UNICODE_LOGO,
    RESET,
    can_encode_blocks,
    colorize,
    get_resident_model_name,
    get_shell_info_line,
    get_shell_separator_line,
    get_terminal_dimensions,
    should_enable_color,
)

_diagnostic_log = logging.getLogger(__name__)

STARTER_SKILLS = [
    {
        "name": "web-3d-threejs",
        "description": "Three.js 3D web games, scenes, animations, lighting, and camera loops",
        "tags": [
            "threejs",
            "treejs",
            "3d",
            "game",
            "webgl",
            "canvas",
            "scene",
            "animation",
        ],
        "guidance": (
            "When creating 3D web applications or games using Three.js:\n"
            "1. Single-file bundle: embed CSS in <style> and JS in <script> tags for immediate offline browser execution.\n"
            '2. Script CDN: include Three.js via <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>.\n'
            "3. Scene Setup: Initialize THREE.Scene(), THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 1000), and THREE.WebGLRenderer({ antialias: true }).\n"
            "4. Lighting: Always add THREE.AmbientLight(0xffffff, 0.6) and THREE.DirectionalLight(0xffffff, 0.8) with proper position.\n"
            "5. Geometries & Materials: Use standard meshes (THREE.BoxGeometry, THREE.SphereGeometry) with THREE.MeshStandardMaterial.\n"
            "6. Game Loop: Implement requestAnimationFrame(animate) with delta timing or rotation/position updates, calling renderer.render(scene, camera).\n"
            "7. Controls: Add window resize listeners and keyboard/mouse listeners (keydown, keyup) for player movement.\n"
            "8. UI Overlay: Provide HTML/CSS score counter, health bar, or restart button on top of canvas."
        ),
    },
    {
        "name": "bug-fixer",
        "description": "Root-cause diagnostic and precision code repair with automatic backup",
        "tags": [
            "bug",
            "fix",
            "error",
            "hadanna",
            "waradi",
            "repair",
            "debug",
            "broken",
            "syntax",
        ],
        "guidance": (
            "Bug Analysis and Precision Repair Best Practices:\n"
            "1. Read and diagnose the full target file before modifying.\n"
            "2. Identify exact syntax errors, indentation issues, wrong operators, missing variables, or logic flaws.\n"
            "3. Always preserve existing code structure, comments, docstrings, and unrelated functions.\n"
            "4. Create a .bak backup before overwriting any file.\n"
            "5. Provide clear, minimal, self-contained fix within standard markdown code fences (```lang ... ```).\n"
            "6. Summarize the root cause and the specific lines repaired."
        ),
    },
    {
        "name": "web-app-scaffold",
        "description": "Modern responsive web applications with semantic HTML5, CSS3, and modular JS",
        "tags": [
            "project",
            "web",
            "html",
            "css",
            "javascript",
            "app",
            "website",
            "frontend",
            "responsive",
        ],
        "guidance": (
            "Web Application Architecture Best Practices:\n"
            "1. Structure: Separation of concerns across index.html (semantic tags), style.css (modern responsive CSS), and script.js (clean DOM event handlers).\n"
            '2. Viewport: Include <meta name="viewport" content="width=device-width, initial-scale=1.0"> in <head>.\n'
            "3. Modern CSS: Use CSS custom properties (:root variables), Flexbox/Grid for layout, and media queries for mobile-friendly viewports.\n"
            "4. JavaScript: Wrap in DOMContentLoaded listener, use modern ES6+ (const/let, arrow functions, async/await), and maintain modular state.\n"
            "5. Accessibility: Use proper semantic HTML (<header>, <nav>, <main>, <section>, <footer>) and ARIA attributes where needed."
        ),
    },
    {
        "name": "python-automation",
        "description": "Robust cross-platform Python scripts and CLI automation",
        "tags": [
            "python",
            "script",
            "automation",
            "cli",
            "tools",
            "utility",
            "process",
        ],
        "guidance": (
            "Python CLI and Automation Script Best Practices:\n"
            "1. Cross-platform paths: Use pathlib.Path instead of string concatenations.\n"
            "2. Safe execution: Use subprocess.run with check=False or try/except, capturing stdout/stderr safely.\n"
            "3. Arguments: Use standard library argparse with descriptive help and type validation.\n"
            "4. Error Handling: Graceful exit codes (0 for success, non-zero for failure) and user-friendly error messages on stderr.\n"
            '5. Encoding: Always specify encoding="utf-8" when reading or writing text files.'
        ),
    },
]


def get_skills_dir() -> Path:
    """Returns directory where persistent skills are stored (~/.pai/skills)."""
    env_dir = os.environ.get("PAI_SKILLS_DIR")
    if env_dir:
        skills_dir = Path(env_dir)
    else:
        skills_dir = Path.home() / ".pai" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    return skills_dir


def ensure_starter_skills() -> None:
    """Seeds default starter skills if skills directory has no skill files."""
    skills_dir = get_skills_dir()
    for item in STARTER_SKILLS:
        skill_file = skills_dir / f"{item['name']}.json"
        if not skill_file.exists():
            data = {
                "name": item["name"],
                "description": item["description"],
                "tags": item["tags"],
                "guidance": item["guidance"],
                "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "updated_at": datetime.datetime.now(datetime.UTC).isoformat(),
            }
            try:
                skill_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in ensure_starter_skills"
                )


def list_skills() -> list[dict[str, Any]]:
    """Loads and returns all skills from ~/.pai/skills/ sorted by name."""
    ensure_starter_skills()
    skills_dir = get_skills_dir()
    skills = []
    for f in sorted(skills_dir.glob("*.json")):
        try:
            content = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(content, dict) and "name" in content:
                skills.append(content)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in list_skills")
    return skills


def get_skill(name: str) -> dict[str, Any] | None:
    """Finds a skill by exact or fuzzy name/slug."""
    q = name.strip().lower()
    for s in list_skills():
        if s.get("name", "").lower() == q:
            return s
    for s in list_skills():
        if q in s.get("name", "").lower():
            return s
    return None


def save_skill(
    name: str,
    description: str,
    guidance: str,
    tags: list[str] | None = None,
) -> tuple[bool, str]:
    """Saves or updates a persistent skill in ~/.pai/skills/{slug}.json."""
    ensure_starter_skills()
    slug = re.sub(r"[^a-zA-Z0-9_\-]+", "-", name.strip().lower()).strip("-")
    if not slug:
        return (
            False,
            "Error: Invalid skill name. Use alphanumeric characters and hyphens.",
        )

    if not guidance.strip():
        return False, f"Error: Skill '{slug}' requires guidance instructions."

    if tags is None:
        raw_words = re.findall(r"\w+", f"{slug} {description} {guidance}".lower())
        tags = sorted(
            list(
                {
                    w
                    for w in raw_words
                    if len(w) >= 3
                    and w
                    not in (
                        "the",
                        "and",
                        "for",
                        "with",
                        "that",
                        "this",
                        "when",
                        "use",
                        "using",
                    )
                }
            )
        )[:12]

    skills_dir = get_skills_dir()
    skill_file = skills_dir / f"{slug}.json"
    now_iso = datetime.datetime.now(datetime.UTC).isoformat()

    existing_created = now_iso
    if skill_file.exists():
        try:
            old = json.loads(skill_file.read_text(encoding="utf-8"))
            existing_created = old.get("created_at", now_iso)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in save_skill")

    data = {
        "name": slug,
        "description": description.strip() or f"Skill for {slug}",
        "tags": tags,
        "guidance": guidance.strip(),
        "created_at": existing_created,
        "updated_at": now_iso,
    }

    try:
        skill_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return True, f"Skill '{slug}' successfully learned and saved to {skill_file}"
    except Exception as e:
        return False, f"Failed to save skill '{slug}': {e}"


def delete_skill(name: str) -> tuple[bool, str]:
    """Deletes a learned skill from ~/.pai/skills/."""
    skill = get_skill(name)
    if not skill:
        return False, f"Error: Skill '{name}' not found."
    slug = skill.get("name", name)
    skills_dir = get_skills_dir()
    skill_file = skills_dir / f"{slug}.json"
    if skill_file.is_file():
        try:
            skill_file.unlink()
            return True, f"Skill '{slug}' removed from persistent library."
        except Exception as e:
            return False, f"Failed to delete skill '{slug}': {e}"
    return False, f"Error: Skill file not found: {skill_file}"


def find_matching_skills(query: str, limit: int = 2) -> list[dict[str, Any]]:
    """
    Finds skills that match keywords in the user query.
    Returns up to `limit` highest-scoring skills.
    """
    skills = list_skills()
    if not skills:
        return []

    query_tokens = set(re.findall(r"\w+", query.lower()))
    if not query_tokens:
        return []

    scored: list[tuple[int, dict[str, Any]]] = []
    for s in skills:
        score = 0
        name = s.get("name", "").lower()
        desc = s.get("description", "").lower()
        tags = [t.lower() for t in s.get("tags", [])]

        for tok in query_tokens:
            if tok in name:
                score += 5
            if tok in desc:
                score += 2
            if tok in tags:
                score += 4

        if (
            any(w in query_tokens for w in ("threejs", "treejs", "3d", "webgl"))
            and name == "web-3d-threejs"
        ):
            score += 10
        if (
            any(
                w in query_tokens
                for w in ("bug", "bugs", "error", "fix", "hadanna", "waradi")
            )
            and name == "bug-fixer"
        ):
            score += 10
        if (
            any(w in query_tokens for w in ("project", "web", "html", "css", "website"))
            and name == "web-app-scaffold"
        ):
            score += 8
        if (
            any(w in query_tokens for w in ("script", "automation", "python", "cli"))
            and name == "python-automation"
        ):
            score += 6

        if score > 0:
            scored.append((score, s))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [s for _, s in scored[:limit]]


def format_skills_list(color_enabled: bool = False) -> str:
    """Formats list of available learned skills."""
    skills = list_skills()
    lines = [
        colorize("=== Agentic Skills Library (~/.pai/skills) ===", BOLD, color_enabled)
    ]
    if not skills:
        lines.append("  (No skills found)")
    else:
        for s in skills:
            name_str = colorize(f"● {s.get('name', 'unnamed')}", CYAN, color_enabled)
            desc_str = s.get("description", "")
            lines.append(f"  {name_str} - {desc_str}")
    lines.append(colorize("─" * 50, DIM, color_enabled))
    lines.append(
        colorize(
            "Commands: /skill <name> to view | /learn <name> <doc> to teach | /forget <name> to remove",
            DIM,
            color_enabled,
        )
    )
    return "\n".join(lines)


def format_skill_detail(skill: dict[str, Any], color_enabled: bool = False) -> str:
    """Formats detailed view of a skill."""
    name = skill.get("name", "")
    desc = skill.get("description", "")
    tags = ", ".join(skill.get("tags", []))
    guidance = skill.get("guidance", "")
    created = skill.get("created_at", "")[:10]

    lines = [
        colorize(f"=== Skill: {name} ===", BOLD, color_enabled),
        f"{colorize('Description:', CYAN, color_enabled)} {desc}",
        f"{colorize('Tags:', CYAN, color_enabled)}        {tags}",
        f"{colorize('Created:', CYAN, color_enabled)}     {created}",
        colorize("─" * 50, DIM, color_enabled),
        colorize("Guidance & Methodology:", BOLD, color_enabled),
        guidance,
        colorize("─" * 50, DIM, color_enabled),
        colorize(
            f"To use this skill, mention its keywords or ask tasks matching {name}.",
            DIM,
            color_enabled,
        ),
    ]
    return "\n".join(lines)


def get_shell_banner(
    endpoint: str = "http://127.0.0.1:11434",
    color_enabled: bool | None = None,
    install_root: Path | None = None,
    stream=sys.stdout,
) -> str:
    """Constructs the interactive shell startup banner stating active model, developer credit, and honest limitations."""
    if color_enabled is None:
        color_enabled = should_enable_color(stream)

    cols, _ = get_terminal_dimensions()
    model_name = get_resident_model_name()
    info_line = get_shell_info_line(
        cols, color_enabled=color_enabled, install_root=install_root
    )
    sep_line = get_shell_separator_line(
        cols, color_enabled=color_enabled, stream=stream
    )

    use_blocks = can_encode_blocks(stream)
    if use_blocks:
        if color_enabled:
            row_colors = (
                BRIGHT_CYAN,
                BRIGHT_CYAN,
                CYAN,
                CYAN,
                BRIGHT_BLUE,
                BRIGHT_MAGENTA,
            )
            logo_rows = [
                f"{row_colors[idx]}{row}{RESET}"
                for idx, row in enumerate(HUGUR_BANNER_UNICODE_LOGO)
            ]
        else:
            logo_rows = list(HUGUR_BANNER_UNICODE_LOGO)
        logo_text = "\n".join(logo_rows)
        title_line = colorize(
            f"HUGUR AI Interactive Shell  ·  {DEVELOPER_CREDIT}", BOLD, color_enabled
        )
    else:
        logo_text = colorize(HUGUR_ASCII_LOGO, BRIGHT_CYAN, color_enabled)
        title_line = f"{colorize('HUGUR AI Interactive Shell', BOLD, color_enabled)}\n{colorize(DEVELOPER_CREDIT, DIM, color_enabled)}"

    hint_text = colorize(
        "Type /help for available commands or /exit to quit.", DIM, color_enabled
    )

    return (
        f"\n{logo_text}\n\n"
        f"{title_line}\n"
        f"{info_line}\n"
        f"{sep_line}\n"
        f"Model: {model_name} | Endpoint: {endpoint}\n"
        "Note: HUGUR AI gives the model your computer's date and time. It has no web access and its knowledge ends at a training cut-off.\n"
        "Mode: Stateless (each line is evaluated independently without prior conversation memory).\n"
        f"{hint_text}\n"
    )


def get_pinned_shell_notice_lines(
    endpoint: str = "http://127.0.0.1:11434",
    color_enabled: bool | None = None,
) -> list[str]:
    """
    Constructs the honest disclaimer, model info, and help hint lines to display
    in the scrolling chat region upon pinned shell startup (Finding FM).
    """
    if color_enabled is None:
        color_enabled = should_enable_color()

    model_name = get_resident_model_name()
    hint_text = colorize(
        "Type /help for available commands or /exit to quit.", DIM, color_enabled
    )

    return [
        f"Model: {model_name} | Endpoint: {endpoint}",
        "Note: HUGUR AI gives the model your computer's date and time. It has no web access and its knowledge ends at a training cut-off.",
        "Mode: Stateless (each line is evaluated independently without prior conversation memory).",
        hint_text,
    ]
