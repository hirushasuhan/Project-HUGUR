# ruff: noqa: E402
"""PARA memory vault helpers and HTTP controller for team knowledge management."""

from __future__ import annotations

import datetime
import json
import re
import shutil
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..models_service import (
    is_memory_enabled,
)
from ..presets import (
    _office_control,
)


def _para_is_automatic(body: dict[str, Any]) -> bool:
    if bool(body.get("automatic", False)):
        return True
    src = str(body.get("source") or "").strip().lower()
    return src in ("auto", "agent", "system")


def _para_safe_slug(raw: str) -> str:
    text = str(raw or "").strip()
    if not text or ".." in text or "/" in text or "\\" in text:
        return ""
    return re.sub(r"[^a-z0-9_\-]+", "-", text.lower()).strip("-")


def _para_sanitize_content(content: str) -> tuple[bool, str, str]:
    _ocp: Any = None
    try:
        from research import office_control_plane as _ocp
    except Exception:
        try:
            import office_control_plane as _ocp  # type: ignore[no-redef]
        except Exception:
            _ocp = None
    if _ocp is not None and hasattr(_ocp, "_sanitize_durable_text"):
        return _ocp._sanitize_durable_text(content, max_len=2400)
    return False, "", "Team Memory sanitizer is unavailable."


def _para_list_entries(para: Any) -> list[dict[str, Any]]:
    """Return a flat normalized list of Team (PARA) memory entries."""
    para.ensure_structure()
    entries: list[dict[str, Any]] = []
    for cat in ("projects", "areas", "resources", "archives"):
        cdir = para.life_dir / cat
        if not cdir.is_dir():
            continue
        for ent in sorted(
            cdir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
        ):
            if not ent.is_dir() or ent.is_symlink():
                continue
            facts_path = ent / "facts.json"
            summary_path = ent / "summary.md"
            text = ""
            updated_at = int(ent.stat().st_mtime)
            if facts_path.is_file():
                try:
                    facts = json.loads(facts_path.read_text(encoding="utf-8"))
                    if isinstance(facts, list) and facts:
                        texts = [
                            str(item.get("text") or "").strip()
                            for item in facts
                            if isinstance(item, dict)
                            and str(item.get("text") or "").strip()
                        ]
                        text = "\n".join(texts[-4:])
                except Exception:
                    text = ""
            if not text and summary_path.is_file():
                raw_lines = [
                    ln.lstrip("- ").strip()
                    for ln in summary_path.read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
                text = "\n".join(raw_lines)
            entries.append(
                {
                    "scope": "team",
                    "category": cat,
                    "key": ent.name,
                    "content": text.strip(),
                    "updated_at": updated_at,
                }
            )
    if para.tacit_file.is_file():
        raw_tacit = para.tacit_file.read_text(encoding="utf-8").splitlines()
        t_idx = 0
        for ln in raw_tacit:
            stripped = ln.strip()
            if not stripped.startswith("- "):
                continue
            t_idx += 1
            body_txt = stripped[2:].strip()
            key_name = f"rule-{t_idx}"
            content_txt = body_txt
            # Parse optional [stamp] (author) [key] content or key: content
            m = re.match(
                r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                body_txt,
                flags=re.IGNORECASE,
            )
            if m:
                if m.group(1):
                    key_name = m.group(1).strip().lower()
                content_txt = (m.group(2) or "").strip() or body_txt
            entries.append(
                {
                    "scope": "team",
                    "category": "tacit",
                    "key": key_name,
                    "content": content_txt,
                    "raw_line": stripped,
                    "index": t_idx - 1,
                    "updated_at": int(para.tacit_file.stat().st_mtime),
                }
            )
    if para.daily_dir.is_dir():
        for df in sorted(para.daily_dir.glob("*.md"), reverse=True):
            if df.is_symlink():
                continue
            raw_lines = [
                ln.lstrip("- ").strip()
                for ln in df.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            entries.append(
                {
                    "scope": "team",
                    "category": "daily",
                    "key": df.stem,
                    "content": "\n".join(raw_lines).strip(),
                    "updated_at": int(df.stat().st_mtime),
                }
            )
    return entries


def _para_write_entity(
    handler,
    para: Any,
    category: str,
    slug: str,
    content: str,
    author_role: str = "user",
    overwrite: bool = False,
) -> dict[str, Any]:
    para.ensure_structure()
    life_root = para.life_dir.resolve()
    entity_dir = (para.life_dir / category / slug).resolve()
    if not entity_dir.is_relative_to(life_root) or entity_dir == life_root:
        return {"success": False, "error": "Blocked unsafe PARA entity path."}
    if entity_dir.exists() and entity_dir.is_symlink():
        return {"success": False, "error": "Blocked symlink PARA entity path."}
    entity_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    facts_path = entity_dir / "facts.json"
    summary_path = entity_dir / "summary.md"
    facts: list[dict[str, Any]] = []
    if not overwrite and facts_path.is_file():
        try:
            loaded = json.loads(facts_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                facts = loaded
        except Exception:
            facts = []
    facts.append(
        {
            "id": f"fact_{len(facts) + 1}",
            "status": "active",
            "author": author_role,
            "timestamp": stamp,
            "text": content,
        }
    )
    facts = facts[-30:]
    facts_path.write_text(json.dumps(facts, indent=2), encoding="utf-8")
    summary_lines = [f"# {slug.replace('-', ' ').title()} ({category})", ""]
    for item in facts[-8:]:
        summary_lines.append(
            f"- [{item.get('timestamp', '')}] ({item.get('author', 'team')}) {item.get('text', '')}"
        )
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    return {
        "success": True,
        "category": category,
        "slug": slug,
        "path": str(summary_path),
    }


def _para_delete_entry(
    handler,
    para: Any,
    category: str,
    name: str,
    raw_line: str = "",
) -> tuple[bool, int, str]:
    para.ensure_structure()
    cat = str(category or "").strip().lower()
    if cat in ("projects", "areas", "resources", "archives"):
        slug = _para_safe_slug(name)
        if not slug:
            return False, 400, "Invalid Team Memory key."
        life_root = para.life_dir.resolve()
        cat_root = (para.life_dir / cat).resolve()
        entity_dir = (para.life_dir / cat / slug).resolve()
        if (
            not entity_dir.is_relative_to(cat_root)
            or entity_dir == cat_root
            or not entity_dir.is_relative_to(life_root)
        ):
            return False, 400, "Blocked unsafe PARA entity path."
        if entity_dir.is_symlink():
            return False, 400, "Blocked symlink PARA entity path."
        if not entity_dir.is_dir():
            return False, 404, f"Team Memory entry '{slug}' not found in {cat}."
        shutil.rmtree(entity_dir)
        return True, 200, ""

    if cat == "daily":
        slug = _para_safe_slug(name)
        if not slug:
            return False, 400, "Invalid daily note key."
        daily_root = para.daily_dir.resolve()
        target = (para.daily_dir / f"{slug}.md").resolve()
        if not target.is_relative_to(daily_root) or target == daily_root:
            return False, 400, "Blocked unsafe PARA daily path."
        if target.is_symlink():
            return False, 400, "Blocked symlink PARA daily path."
        if not target.is_file():
            return False, 404, f"Daily Team Memory '{slug}' not found."
        target.unlink()
        return True, 200, ""

    if cat == "tacit":
        if not para.tacit_file.is_file():
            return False, 404, "Tacit Team Memory file not found."
        lines = para.tacit_file.read_text(encoding="utf-8").splitlines()
        target_slug = _para_safe_slug(name)
        removed = False
        new_lines: list[str] = []
        t_idx = 0
        for ln in lines:
            stripped = ln.strip()
            if stripped.startswith("- "):
                t_idx += 1
                cur_key = f"rule-{t_idx}"
                m = re.match(
                    r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                    stripped[2:].strip(),
                    flags=re.IGNORECASE,
                )
                if m and m.group(1):
                    cur_key = m.group(1).strip().lower()
                if not removed and (
                    (raw_line and stripped == raw_line.strip())
                    or (target_slug and cur_key == target_slug)
                ):
                    removed = True
                    continue
            new_lines.append(ln)
        if not removed:
            return False, 404, f"Tacit Team Memory '{name}' not found."
        para.tacit_file.write_text(
            "\n".join(new_lines).rstrip() + "\n", encoding="utf-8"
        )
        return True, 200, ""

    return False, 400, f"Invalid PARA category '{category}'."


def _handle_para_save_or_update(
    handler: Any,
    body: dict[str, Any],
    *,
    action: str,
    mem_enabled: bool,
    is_auto: bool,
) -> None:
    """Handle save/update actions for PARA entity, daily, and tacit entries."""
    if not mem_enabled and is_auto:
        handler._send_json(
            {
                "success": False,
                "paused": True,
                "blocked": True,
                "memory_enabled": False,
                "error": "Memory is currently paused. Automatic Team Memory writes are blocked.",
            },
            status=409,
        )
        return

    category = str(body.get("category") or "daily").strip().lower()
    name = str(
        body.get("name") or body.get("key") or body.get("slug") or "note"
    ).strip()
    content = str(body.get("content") or "").strip()
    author_role = str(body.get("author_role") or "user").strip() or "user"
    if not content:
        handler._send_json(
            {"success": False, "error": "Memory content is required."},
            status=400,
        )
        return

    ok_txt, safe_content, err_txt = _para_sanitize_content(content)
    if not ok_txt:
        handler._send_json(
            {"success": False, "error": err_txt},
            status=400,
        )
        return

    valid_cats = (
        "projects",
        "areas",
        "resources",
        "archives",
        "tacit",
        "daily",
    )
    if category not in valid_cats:
        handler._send_json(
            {
                "success": False,
                "error": f"Invalid PARA category '{category}'.",
            },
            status=400,
        )
        return

    overwrite = bool(body.get("overwrite", False)) or action == "update"
    old_category = str(body.get("old_category") or category).strip().lower()
    old_name = str(
        body.get("old_name") or body.get("old_key") or body.get("old_slug") or ""
    ).strip()
    old_raw_line = str(body.get("old_raw_line") or "").strip()

    if category in ("projects", "areas", "resources", "archives"):
        slug = _para_safe_slug(name)
        if not slug:
            handler._send_json(
                {"success": False, "error": "Invalid Team Memory key."},
                status=400,
            )
            return
        res = _para_write_entity(
            handler,
            _office_control.para,
            category,
            slug,
            safe_content,
            author_role=author_role,
            overwrite=overwrite,
        )
        if not res.get("success"):
            handler._send_json(res, status=400)
            return
        if (
            action == "update"
            and old_name
            and (old_category != category or _para_safe_slug(old_name) != slug)
        ):
            _para_delete_entry(
                handler,
                _office_control.para,
                old_category,
                old_name,
                raw_line=old_raw_line,
            )
        handler._send_json(
            {
                **res,
                "memory_enabled": mem_enabled,
                "paused": not mem_enabled,
                "para_memory": _office_control.para.get_summary(),
                "entries": _para_list_entries(_office_control.para),
            }
        )
        return

    if category == "daily":
        slug = _para_safe_slug(name) or datetime.datetime.now().strftime("%Y-%m-%d")
        daily_root = _office_control.para.daily_dir.resolve()
        _office_control.para.ensure_structure()
        target = (_office_control.para.daily_dir / f"{slug}.md").resolve()
        if not target.is_relative_to(daily_root) or target == daily_root:
            handler._send_json(
                {"success": False, "error": "Blocked unsafe PARA daily path."},
                status=400,
            )
            return
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        if overwrite:
            target.write_text(
                f"# Office Daily Timeline - {slug}\n\n- [{stamp}] ({author_role}) {safe_content}\n",
                encoding="utf-8",
            )
        else:
            prev = (
                target.read_text(encoding="utf-8")
                if target.is_file()
                else f"# Office Daily Timeline - {slug}\n\n"
            )
            target.write_text(
                prev.rstrip() + f"\n- [{stamp}] ({author_role}) {safe_content}\n",
                encoding="utf-8",
            )
        if (
            action == "update"
            and old_name
            and (old_category != category or _para_safe_slug(old_name) != slug)
        ):
            _para_delete_entry(
                handler,
                _office_control.para,
                old_category,
                old_name,
                raw_line=old_raw_line,
            )
        handler._send_json(
            {
                "success": True,
                "category": "daily",
                "slug": slug,
                "path": str(target),
                "memory_enabled": mem_enabled,
                "paused": not mem_enabled,
                "para_memory": _office_control.para.get_summary(),
                "entries": _para_list_entries(_office_control.para),
            }
        )
        return

    # category == "tacit"
    _office_control.para.ensure_structure()
    slug = _para_safe_slug(name) or "rule"
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    new_line = f"- [{stamp}] ({author_role}) [{slug}] {safe_content}"
    prev_lines = (
        _office_control.para.tacit_file.read_text(encoding="utf-8").splitlines()
        if _office_control.para.tacit_file.is_file()
        else ["# Organizational Tacit Knowledge (HUGUR AI Office)", ""]
    )
    if overwrite:
        match_key = (
            _para_safe_slug(old_name)
            if (action == "update" and old_category == "tacit" and old_name)
            else slug
        )
        replaced = False
        out_lines: list[str] = []
        t_idx = 0
        for ln in prev_lines:
            stripped = ln.strip()
            if stripped.startswith("- "):
                t_idx += 1
                cur_key = f"rule-{t_idx}"
                m = re.match(
                    r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                    stripped[2:].strip(),
                    flags=re.IGNORECASE,
                )
                if m and m.group(1):
                    cur_key = m.group(1).strip().lower()
                if not replaced and (
                    (old_raw_line and stripped == old_raw_line.strip())
                    or (match_key and cur_key == match_key)
                ):
                    out_lines.append(new_line)
                    replaced = True
                    continue
            out_lines.append(ln)
        if not replaced:
            out_lines.append(new_line)
        _office_control.para.tacit_file.write_text(
            "\n".join(out_lines).rstrip() + "\n", encoding="utf-8"
        )
        if action == "update" and old_name and old_category != "tacit":
            _para_delete_entry(
                handler,
                _office_control.para,
                old_category,
                old_name,
                raw_line=old_raw_line,
            )
    else:
        prev_lines.append(new_line)
        _office_control.para.tacit_file.write_text(
            "\n".join(prev_lines).rstrip() + "\n", encoding="utf-8"
        )
    handler._send_json(
        {
            "success": True,
            "category": "tacit",
            "slug": slug,
            "path": str(_office_control.para.tacit_file),
            "memory_enabled": mem_enabled,
            "paused": not mem_enabled,
            "para_memory": _office_control.para.get_summary(),
            "entries": _para_list_entries(_office_control.para),
        }
    )


def handle_team_para_memory(handler: Any, body: dict[str, Any]) -> None:
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "JSON object required."}, status=400
        )
        return
    action = str(body.get("action") or "save").strip().lower()
    mem_enabled = is_memory_enabled()
    is_auto = _para_is_automatic(body)

    if action == "context":
        if not mem_enabled:
            handler._send_json(
                {
                    "success": True,
                    "paused": True,
                    "blocked": True,
                    "memory_enabled": False,
                    "context": "",
                }
            )
            return
        project_name = str(body.get("project_name") or "").strip()
        handler._send_json(
            {
                "success": True,
                "paused": False,
                "memory_enabled": True,
                "context": _office_control.para.format_context_for_role(
                    project_name=project_name
                ),
            }
        )
        return

    if action == "list":
        if not mem_enabled and is_auto:
            handler._send_json(
                {
                    "success": True,
                    "paused": True,
                    "blocked": True,
                    "memory_enabled": False,
                    "para_memory": {
                        "projects": [],
                        "areas": [],
                        "resources": [],
                        "archives": [],
                        "tacit": [],
                        "daily": [],
                    },
                    "entries": [],
                }
            )
            return
        handler._send_json(
            {
                "success": True,
                "memory_enabled": mem_enabled,
                "paused": not mem_enabled,
                "para_memory": _office_control.para.get_summary(),
                "entries": _para_list_entries(_office_control.para),
            }
        )
        return

    if action == "delete":
        category = str(body.get("category") or "").strip().lower()
        name = str(
            body.get("name") or body.get("key") or body.get("slug") or ""
        ).strip()
        raw_line = str(body.get("raw_line") or "").strip()
        if not category or not name:
            handler._send_json(
                {
                    "success": False,
                    "error": "Category and key/name are required to delete Team Memory.",
                },
                status=400,
            )
            return
        ok_del, status_code, err_msg = _para_delete_entry(
            handler, _office_control.para, category, name, raw_line=raw_line
        )
        if not ok_del:
            handler._send_json(
                {
                    "success": False,
                    "error": err_msg,
                    "memory_enabled": mem_enabled,
                    "paused": not mem_enabled,
                },
                status=status_code,
            )
            return
        handler._send_json(
            {
                "success": True,
                "deleted": True,
                "category": category,
                "slug": name,
                "memory_enabled": mem_enabled,
                "paused": not mem_enabled,
                "para_memory": _office_control.para.get_summary(),
                "entries": _para_list_entries(_office_control.para),
            }
        )
        return

    if action in ("save", "update"):
        _handle_para_save_or_update(
            handler, body, action=action, mem_enabled=mem_enabled, is_auto=is_auto
        )
        return

    handler._send_json(
        {"success": False, "error": f"Unknown Team Memory action: {action}"},
        status=400,
    )
