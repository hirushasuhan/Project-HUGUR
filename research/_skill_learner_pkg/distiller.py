"""Internal distiller submodule for research.skill_learner."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from research import ephemeral_policy, ingest, path_security
from research._skill_learner_pkg.catalog import (
    AGENCY_SPECIALIST_SKILLS,
    InstinctRecord,
    LearnedSkillSummary,
    compute_project_scope_id,
)
from research._skill_learner_pkg.workflow import (
    _SKILL_DOMAINS,
    _extract_concrete_techniques,
    _generalize_workflow_literals,
    render_canonical_skill_md,
)
from research.atomic_io import atomic_write_json
from research.plugin_manager import (
    PluginBundleManager,
    PluginScanner,
    parse_skill_md_frontmatter,
    sanitize_skill_slug,
)

_log = logging.getLogger("research.skill_learner")


class SkillDistiller:
    """Distills, evolves, and retrieves reusable skills from user chats and sprints."""

    def __init__(self, plugin_mgr: PluginBundleManager | None = None) -> None:
        self.plugin_mgr = plugin_mgr or PluginBundleManager()
        self._instincts_lock = threading.RLock()
        self._instincts_cache: (
            tuple[str, tuple[int, int, int] | None, list[dict[str, Any]]] | None
        ) = None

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

    def _load_existing_bundle(self, skill_id: str) -> dict[str, Any] | None:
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
        tags: list[str],
        new_notes: list[str],
        default_guidance: str,
        source_session_id: str = "",
        pinned: bool = False,
    ) -> LearnedSkillSummary | None:
        """Creates or evolves a learned SKILL.md bundle after fail-closed security validation."""
        if ephemeral_policy.is_ephemeral_active(source_session_id):
            return None
        # Sanitize all notes & reject secrets fail-closed
        safe_notes: list[str] = []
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
        existing_bullets: list[str] = []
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

        manifest: dict[str, Any] = {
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
        ephemeral: bool = False,
    ) -> LearnedSkillSummary | None:
        """Evaluates a completed chat turn and distills/evolves a reusable skill if substantive."""
        if ephemeral or ephemeral_policy.is_ephemeral_active(session_id):
            return None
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
        source_event_id = hashlib.sha256(
            f"{session_id}\n{combined}".encode()
        ).hexdigest()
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
        first_learned: LearnedSkillSummary | None = None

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
                    source_event_id=source_event_id,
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
                source_event_id=source_event_id,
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
        history: Sequence[dict[str, str]] | None = None,
        task_summary: dict[str, Any] | None = None,
        project_path: str = "",
        scope: str = "global",
        source: str = "distilled-chat",
        llm_fn: Callable[[str, str], tuple[bool, str]] | None = None,
    ) -> dict[str, Any]:
        """Distills a chat turn, multi-turn session, or completed Cowork task into an editable SKILL.md draft."""
        segments: list[str] = []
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
            hist_lines: list[str] = []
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
        extracted_steps: list[str] = []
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
        meta_slug = str(meta["slug"])
        skill_md = render_canonical_skill_md(
            name=str(meta["name"]),
            slug=meta_slug,
            description=str(meta["description"]),
            when_to_use=meta["when_to_use"],
            inputs=meta["inputs"],
            steps=meta["steps"],
            edge_cases=meta["edge_cases"],
            verification=meta["verification"],
            scope=target_scope,
            source=source,
        )
        prefix = "proj_" if target_scope == "project" else "skill_"
        skill_id = f"{prefix}{meta_slug.replace('-', '_')}"[:56]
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
        tags: Sequence[str] | None = None,
        scope: str = "global",
        project_path: str = "",
        skill_id: str = "",
    ) -> dict[str, Any]:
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
        code_updates: dict[str, str] | None = None,
        qa_verdict: str = "",
        plan: str = "",
        workspace_dir: str = "",
    ) -> LearnedSkillSummary | None:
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

    def list_learned_skills(self) -> list[dict[str, Any]]:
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
        items: Sequence[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for x in items:
            copied = dict(x)
            if "project_ids" in copied and isinstance(copied["project_ids"], list):
                copied["project_ids"] = list(copied["project_ids"])
            if "source_events" in copied and isinstance(copied["source_events"], list):
                copied["source_events"] = list(copied["source_events"])
            out.append(copied)
        return out

    @staticmethod
    def _stat_is_symlink_or_reparse(st: os.stat_result) -> bool:
        return path_security.stat_is_symlink_or_reparse(st)

    def _load_instincts(self) -> list[dict[str, Any]]:
        p = self._instincts_path()
        path_key = os.path.normcase(os.path.abspath(os.fspath(p)))
        try:
            st = os.lstat(p)
            stat_sig: tuple[int, int, int] | None = (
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

    def _save_instincts(self, items: list[dict[str, Any]]) -> None:
        p = self._instincts_path()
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
        try:
            atomic_write_json(
                p,
                {"version": 2, "instincts": items[-200:]},
                indent=2,
                ensure_ascii=True,
                reject_symlinks=True,
            )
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
        source_event_id: str = "",
    ) -> InstinctRecord | None:
        """Serialize recursive evidence updates and suppress ephemeral persistence."""
        if ephemeral_policy.is_ephemeral_active():
            return None
        if ingest.scan_secret_content(source_event_id) is not None:
            raise ValueError("Source event identifier contains credential material")
        if source_event_id and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,80}", source_event_id
        ):
            raise ValueError("Invalid source event identifier")
        with self._instincts_lock:
            return self._record_instinct(
                trigger, action, domain, project_path, confidence_delta, source_event_id
            )

    def _record_instinct(
        self,
        trigger: str,
        action: str,
        domain: str = "workflow",
        project_path: str = "",
        confidence_delta: float = 0.15,
        source_event_id: str = "",
    ) -> InstinctRecord | None:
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
            f"{domain.lower()}|{a_clean.lower()}".encode()
        ).hexdigest()[:12]

        items = self._load_instincts()
        existing = next((x for x in items if x.get("id") == iid), None)
        event_key = f"{proj_id}:{source_event_id}" if source_event_id else ""
        if existing is not None and event_key in existing.get("source_events", []):
            return InstinctRecord(
                **{
                    k: existing[k]
                    for k in InstinctRecord.__dataclass_fields__
                    if k in existing
                }
            )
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
                source_events=[event_key] if event_key else [],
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
        if event_key:
            existing["source_events"] = (
                existing.get("source_events", []) + [event_key]
            )[-100:]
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
    ) -> list[dict[str, Any]]:
        """Returns global and matching-project instincts without cross-project contamination."""
        proj_id = compute_project_scope_id(project_path)
        items = self._load_instincts()
        filtered: list[dict[str, Any]] = []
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
        lines: list[str] = []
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
        base_catalog: Sequence[dict[str, Any]] | None = None,
        max_chars: int = 2400,
        project_path: str = "",
        force_skill_ids: Sequence[str] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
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
                **(
                    {
                        "import_digest": s["import_digest"],
                        "source_revision": s.get("source_revision", ""),
                    }
                    if s.get("import_digest")
                    else {}
                ),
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
        except Exception as exc:
            _log.debug("Ignoring skill usage bump error: %s", exc)

    def optimize_skill_with_autoresearch(
        self,
        skill_id: str,
        llm_fn: Callable[[str, str], tuple[bool, str]],
        scenarios: Sequence[str] | None = None,
        criteria: Sequence[str] | None = None,
        max_rounds: int = 3,
        project_path: str = "",
        held_out_scenarios: Sequence[str] | None = None,
        max_model_calls: int = 64,
        apply_changes: bool = True,
    ) -> dict[str, Any]:
        """Karpathy-style Executor -> Analyst -> Mutator self-improvement loop with security gates.

        Generates or evaluates test scenarios, scores binary pass/fail criteria, proposes ONE surgical
        mutation per round, screens every candidate through PluginScanner + secret scanner fail-closed,
        and keeps only mutations that strictly beat the baseline pass rate.
        """
        from research.skill_optimization import optimize_skill_with_autoresearch

        return optimize_skill_with_autoresearch(
            self,
            skill_id,
            llm_fn,
            scenarios,
            criteria,
            max_rounds,
            project_path,
            held_out_scenarios,
            max_model_calls,
            apply_changes,
        )
