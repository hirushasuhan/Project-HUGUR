"""Idempotent ECC (affaan-m/ECC) Agent, Skill & Command Importer & Deduplicating Merger.

Reads curated agents, skills, and commands from a cloned Everything Claude Code (ECC)
repository, merges overlapping ECC agents cleanly into existing Agency-Agents roles
in `research/agency_agents_catalog.json` (without creating duplicates), adds genuinely
new ECC specialist roles, and compiles:
  - research/agency_agents_catalog.json (merged + new specialist roles)
  - research/ecc_skills_catalog.json (all scanned ECC skills)
  - research/ecc_commands_catalog.json (all scanned ECC slash commands, collision-free)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import ingest  # noqa: E402
from plugin_manager import PluginScanner  # noqa: E402

# Explicit semantic & role overlap map: ECC agent stem -> existing Agency catalog ID.
# Overlapping agents are merged (enriched prompt + ecc_aliases + tags) rather than duplicated.
ECC_TO_AGENCY_MERGE_MAP: Dict[str, str] = {
    "code-reviewer": "engineering-code-reviewer",
    "architect": "engineering-software-architect",
    "code-architect": "engineering-software-architect",
    "chief-of-staff": "specialized-chief-of-staff",
    "seo-specialist": "marketing-seo-specialist",
    "security-reviewer": "security-appsec-engineer",
    "database-reviewer": "engineering-database-optimizer",
    "a11y-architect": "testing-accessibility-auditor",
    "performance-optimizer": "testing-performance-benchmarker",
    "e2e-runner": "testing-test-automation-engineer",
    "doc-updater": "engineering-technical-writer",
    "code-explorer": "engineering-codebase-onboarding-engineer",
    "network-architect": "engineering-network-engineer",
    "rust-reviewer": "engineering-rust-refactoring-specialist",
    "planner": "specialized-master-plan-architect",
    "agent-evaluator": "specialized-model-qa",
}

# Built-in HUGUR Studio slash commands that must never be shadowed by ECC commands.
HUGUR_BUILTIN_SLASH_CMDS = {
    "auto",
    "telegram",
    "tg",
    "desktop",
    "mouse",
    "ui",
    "mail",
    "whatsapp",
    "wa",
    "youtube",
    "yt",
    "open",
    "internet",
    "factcheck",
    "deep",
    "tot",
    "swarm",
    "council",
    "team",
    "supervisor",
    "antigravity",
    "agy",
    "image",
    "weather",
    "web",
    "mcp",
    "models",
    "projects",
    "search",
    "settings",
    "clear",
    "help",
    "wifi",
    "wlan",
    "doctor",
    "sysinfo",
    "network",
    "ip",
    "disk",
    "storage",
    "battery",
    "processes",
    "cmd",
    "time",
    "clock",
}

_BANNED_CLAIMS_RE = re.compile(
    r"100\s?%\s*(?:secure|safe|private|clean|protected|secured|verified)|zero\s+(?:memory\s+)?leak|unhackable|unbreakable|"  # claims-lint: quote
    r"completely\s+(?:safe|secure|verified)|fully\s+(?:secure|safe|verified)|absolutely\s+(?:safe|secure|verified)|guaranteed\s+(?:safe|secure|verified)|"  # claims-lint: quote
    r"impossible to (?:hack|bypass|break)|cannot be (?:hacked|bypassed)",  # claims-lint: quote
    re.IGNORECASE,
)

# Common secret-like example token prefixes found in security docs
_EXAMPLE_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{25,}|xox[baprs]-[0-9A-Za-z\-]{12,})\b"
)


def _sanitize_text(text: str, max_chars: int = 2400) -> str:
    clean = str(text or "").strip()
    clean = _EXAMPLE_SECRET_RE.sub("<EXAMPLE_TOKEN_REDACTED>", clean)
    clean = _BANNED_CLAIMS_RE.sub("defense-in-depth verified", clean)
    clean = ingest.defang_envelope_markers(clean)
    # Double-check with secret scanner and scrub if triggered
    if ingest.scan_secret_content(clean) is not None:
        clean = re.sub(
            r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{10,}['\"]?",
            r"\1=<REDACTED>",
            clean,
        )
    if len(clean) > max_chars:
        clean = clean[:max_chars].rsplit("\n", 1)[0].strip() + "\n..."
    return clean


def _parse_frontmatter(md_text: str) -> Tuple[Dict[str, str], str]:
    text = md_text.lstrip("\ufeff")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            raw_meta, body = parts[1], parts[2].strip()
            meta: Dict[str, str] = {}
            for line in raw_meta.splitlines():
                if ":" in line and not line.lstrip().startswith("-"):
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
            return meta, body
    return {}, text.strip()


def _infer_division(slug: str, desc: str) -> Tuple[str, str]:
    s = f"{slug} {desc}".lower()
    if any(k in s for k in ("security", "auth", "sanitizer")):
        return "security", "qa"
    if any(
        k in s for k in ("test", "e2e", "tdd", "reviewer", "analyzer", "hunter", "eval")
    ):
        if "a11y" in s or "ui" in s or "design" in s:
            return "testing", "qa"
        return "testing" if any(
            k in slug for k in ("test", "e2e", "tdd", "evaluator", "hunter", "analyzer")
        ) else "engineering", "qa"
    if any(k in s for k in ("marketing", "seo")):
        return "marketing", "specialist"
    if any(k in s for k in ("design", "gan-design", "ui")):
        return "design", "specialist"
    if any(
        k in s
        for k in ("plan", "loop", "chief", "conversation", "harness", "spec", "doc")
    ):
        return "specialized", "pm"
    return "engineering", "senior"


def _slug_to_title(slug: str) -> str:
    return " ".join(
        w.upper()
        if w
        in ("tdd", "e2e", "cpp", "php", "rag", "mle", "gan", "api", "seo", "a11y", "ui")
        else w.capitalize()
        for w in slug.split("-")
    )


def _strip_previous_ecc_merge(system_prompt: str) -> str:
    marker = "\n\n### Merged ECC Specialist Guidance"
    if marker in system_prompt:
        return system_prompt.split(marker, 1)[0].rstrip()
    return system_prompt


def import_ecc(ecc_root: Path) -> Dict[str, int]:
    catalog_path = RESEARCH_DIR / "agency_agents_catalog.json"
    raw_cat = json.loads(catalog_path.read_text(encoding="utf-8"))
    existing_agents = [
        a
        for a in (raw_cat.get("agents") or [])
        if isinstance(a, dict) and a.get("id") and a.get("source") != "affaan-m/ECC"
    ]

    by_id: Dict[str, Dict[str, Any]] = {}
    for a in existing_agents:
        a["system_prompt"] = _strip_previous_ecc_merge(
            str(a.get("system_prompt") or "")
        )
        if "merged_sources" in a:
            a["merged_sources"] = ["msitarzewski/agency-agents"]
        a.pop("ecc_aliases", None)
        by_id[str(a["id"]).lower()] = a

    merged_count = 0
    added_agents = 0

    agents_dir = ecc_root / "agents"
    if agents_dir.is_dir():
        for md_file in sorted(agents_dir.glob("*.md")):
            slug = md_file.stem.lower()
            meta, body = _parse_frontmatter(
                md_file.read_text(encoding="utf-8", errors="replace")
            )
            desc = _sanitize_text(
                meta.get("description") or f"ECC {slug} specialist agent", max_chars=320
            )
            sanitized_body = _sanitize_text(body, max_chars=1800)

            target_id = ECC_TO_AGENCY_MERGE_MAP.get(slug)
            if not target_id:
                # Secondary check against short_alias or normalized id
                for aid, rec in by_id.items():
                    if str(rec.get("short_alias") or "").lower() == slug or aid == slug:
                        target_id = aid
                        break

            if target_id and target_id.lower() in by_id:
                host = by_id[target_id.lower()]
                host["system_prompt"] = (
                    f"{host.get('system_prompt', '').rstrip()}\n\n"
                    f"### Merged ECC Specialist Guidance ({slug})\n"
                    f"{sanitized_body}"
                ).strip()
                aliases = list(host.get("ecc_aliases") or [])
                if (
                    slug not in aliases
                    and slug != str(host.get("short_alias") or "").lower()
                ):
                    aliases.append(slug)
                if aliases:
                    host["ecc_aliases"] = aliases
                tags = list(host.get("tags") or [])
                for extra_tag in ("ecc", "merged-ecc", slug):
                    if extra_tag not in tags:
                        tags.append(extra_tag)
                host["tags"] = tags
                host["merged_sources"] = ["msitarzewski/agency-agents", "affaan-m/ECC"]
                merged_count += 1
            else:
                div, nexus_role = _infer_division(slug, desc)
                new_id = f"ecc-{slug}"
                new_rec = {
                    "id": new_id,
                    "short_alias": slug,
                    "name": meta.get("title") or _slug_to_title(slug),
                    "division": div,
                    "category": f"ECC {div.replace('-', ' ').title()}",
                    "description": desc,
                    "vibe": f"ECC specialist: {desc[:120]}",
                    "nexus_role": nexus_role,
                    "tags": ["ecc", div, slug]
                    + [w for w in slug.split("-") if len(w) >= 2],
                    "source": "affaan-m/ECC",
                    "system_prompt": sanitized_body,
                }
                existing_agents.append(new_rec)
                by_id[new_id] = new_rec
                added_agents += 1

    from prune_agents_scope import is_in_scope  # type: ignore

    pruned = []
    for ag in existing_agents:
        if is_in_scope(ag):
            if str(ag.get("id")).lower() == "terminal-integration-specialist":
                ag["division"] = "engineering"
                ag["category"] = "Engineering / Terminal & Shell"
            elif str(ag.get("id")).lower() == "marketing-seo-specialist":
                ag["division"] = "product"
                ag["category"] = "Product / Web SEO & GEO"
            pruned.append(ag)
    existing_agents = pruned

    raw_cat["count"] = len(existing_agents)
    raw_cat["sources"] = ["msitarzewski/agency-agents", "affaan-m/ECC"]
    raw_cat["scope_pruned"] = True
    raw_cat["agents"] = existing_agents
    catalog_path.write_text(
        json.dumps(raw_cat, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # 2. Compile ECC Skills -> research/ecc_skills_catalog.json
    skills_list: List[Dict[str, Any]] = []
    skills_dir = ecc_root / "skills"
    if skills_dir.is_dir():
        for sk_dir in sorted(skills_dir.iterdir()):
            if not sk_dir.is_dir():
                continue
            sk_md = sk_dir / "SKILL.md"
            if not sk_md.is_file():
                continue
            slug = sk_dir.name.lower()
            meta, body = _parse_frontmatter(
                sk_md.read_text(encoding="utf-8", errors="replace")
            )
            desc = _sanitize_text(
                meta.get("description") or f"ECC skill workflow for {slug}",
                max_chars=280,
            )
            prompt_body = _sanitize_text(body, max_chars=1800)
            cat_div, _ = _infer_division(slug, desc)
            record = {
                "id": f"ecc_skill_{slug.replace('-', '_')}",
                "name": f"ECC: {_slug_to_title(slug)}",
                "slug": slug,
                "category": f"ECC {cat_div.title()}",
                "description": desc,
                "enabled": True,
                "source": "affaan-m/ECC",
                "tags": ["ecc", cat_div, slug]
                + [w for w in slug.split("-") if len(w) >= 2],
                "skill_prompt": prompt_body,
            }
            scan = PluginScanner.scan(record, skill_text=prompt_body)
            if not scan.blocked:
                record["trust_score"] = scan.trust_score
                record["trust_badge"] = scan.trust_badge
                skills_list.append(record)

    (RESEARCH_DIR / "ecc_skills_catalog.json").write_text(
        json.dumps(
            {
                "version": 1,
                "source": "affaan-m/ECC",
                "count": len(skills_list),
                "skills": skills_list,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 3. Compile ECC Commands -> research/ecc_commands_catalog.json
    cmds_list: List[Dict[str, Any]] = []
    cmds_dir = ecc_root / "commands"
    if cmds_dir.is_dir():
        for cmd_md in sorted(cmds_dir.glob("*.md")):
            slug = cmd_md.stem.lower()
            meta, body = _parse_frontmatter(
                cmd_md.read_text(encoding="utf-8", errors="replace")
            )
            desc = _sanitize_text(
                meta.get("description") or f"ECC workflow command /{slug}",
                max_chars=220,
            )
            arg_hint = _sanitize_text(meta.get("argument-hint") or "", max_chars=80)
            template = _sanitize_text(body, max_chars=2200)
            if ingest.scan_secret_content(template) is not None:
                continue
            cmd_name = (
                f"/ecc:{slug}" if slug in HUGUR_BUILTIN_SLASH_CMDS else f"/{slug}"
            )
            cmds_list.append(
                {
                    "id": slug,
                    "cmd": cmd_name,
                    "alias": f"/ecc:{slug}",
                    "desc": desc,
                    "argument_hint": arg_hint,
                    "cat": "ECC Workflow",
                    "source": "affaan-m/ECC",
                    "template": template,
                }
            )

    (RESEARCH_DIR / "ecc_commands_catalog.json").write_text(
        json.dumps(
            {
                "version": 1,
                "source": "affaan-m/ECC",
                "count": len(cmds_list),
                "commands": cmds_list,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return {
        "total_agents": len(existing_agents),
        "merged_agents": merged_count,
        "added_agents": added_agents,
        "skills": len(skills_list),
        "commands": len(cmds_list),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import & merge ECC assets into HUGUR catalogs."
    )
    parser.add_argument(
        "--ecc-dir", required=True, help="Path to cloned affaan-m/ECC directory"
    )
    args = parser.parse_args()
    stats = import_ecc(Path(args.ecc_dir))
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
