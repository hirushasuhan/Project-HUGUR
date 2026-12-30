# ruff: noqa: E402
"""Prompt templates store and MCP server loader."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _resolve_registered_workspace
from .lazy import _mcp_hub_mod
from .logging_store import _log
from .models_service import _pai_state_dir, get_mcp_config_path


def load_mcp_servers() -> list[dict[str, Any]]:
    p = get_mcp_config_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
                return _mcp_hub_mod.mcp_json_to_servers_list(data, allow_unpinned=True)
        except Exception:
            _log.debug(
                "load_mcp_servers (line 2090) suppressed exception", exc_info=True
            )
    defaults = [
        {
            "name": "filesystem-mcp",
            "command": "npx -y @modelcontextprotocol/server-filesystem ./",
            "transport": "stdio",
            "enabled": True,
            "description": "Local filesystem sandboxed access & directory inspection",
        },
        {
            "name": "sqlite-mcp",
            "command": "npx -y @modelcontextprotocol/server-sqlite --db-path ./workspace.db",
            "transport": "stdio",
            "enabled": False,
            "description": "Relational SQLite query execution and schema analysis",
        },
        {
            "name": "github-mcp",
            "command": "npx -y @modelcontextprotocol/server-github",
            "transport": "stdio",
            "enabled": False,
            "description": "GitHub repository, issues, and commit tools",
        },
    ]
    try:
        p.write_text(json.dumps(defaults, indent=2), encoding="utf-8")
    except Exception:
        _log.debug("load_mcp_servers (line 2117) suppressed exception", exc_info=True)
    return defaults


def save_mcp_servers(servers: list[dict[str, Any]]) -> bool:
    try:
        p = get_mcp_config_path()
        p.write_text(json.dumps(servers, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def get_plugins_config_path() -> Path:
    p = Path.home() / ".pai" / "plugins.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


_PROMPT_TEMPLATE_CMD_RE = re.compile(r"^/[a-z0-9][a-z0-9_-]{0,62}$")
_PROMPT_TEMPLATE_MAX_PER_SCOPE = 500
_PROMPT_TEMPLATE_MAX_CONTENT_CHARS = 65536
_PROMPT_TEMPLATE_MAX_IMPORT_ITEMS = 500


def _get_local_prompt_user_name() -> str:
    """Return a safe display user name for {{USER_NAME}} expansion."""
    for env_key in ("HUGUR_USER_NAME", "USER", "USERNAME"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val[:64]
    try:
        import getpass

        val = (getpass.getuser() or "").strip()
        if val:
            return val[:64]
    except Exception as exc:
        _log.debug(
            "_get_local_prompt_user_name fallback after getpass failure: %s", exc
        )
    return "User"


def normalize_prompt_command(raw_command: Any) -> str:
    """Normalize a slash prompt trigger to a lowercase slug without spaces (e.g. '/review')."""
    text = str(raw_command or "").strip().lower()
    if not text:
        return ""
    text = text.lstrip("/")
    text = re.sub(r"[^a-z0-9_-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    if not text:
        return ""
    slug = f"/{text[:63]}"
    if not _PROMPT_TEMPLATE_CMD_RE.match(slug):
        return ""
    return slug


class PromptTemplateStore:
    """Local JSON persistence for global and workspace-scoped plain-text prompt templates."""

    def __init__(self, global_path: Path | None = None) -> None:
        self._global_path = global_path
        self._lock = threading.RLock()

    def _resolve_global_path(self) -> Path:
        if self._global_path is not None:
            return self._global_path
        return _pai_state_dir() / "prompt_templates.json"

    def _resolve_workspace_file(
        self, project_path: str, create_dir: bool = False
    ) -> tuple[Path | None, str | None]:
        raw = str(project_path or "").strip()
        if not raw:
            return None, None
        resolved_root, _status, ws_err = _resolve_registered_workspace(
            raw, require_existing_dir=True
        )
        if resolved_root is None:
            return None, ws_err or "Workspace path is not registered."
        root_path = Path(resolved_root).resolve()
        hugur_dir = root_path / ".hugur"
        if hugur_dir.is_symlink():
            return None, "Workspace .hugur directory symlink is not permitted."
        target = hugur_dir / "prompt_templates.json"
        if target.is_symlink():
            return None, "Workspace prompt_templates.json symlink is not permitted."
        try:
            resolved_parent = hugur_dir.resolve() if hugur_dir.exists() else root_path
            if not resolved_parent.is_relative_to(root_path):
                return None, "Workspace prompt template path escapes workspace root."
        except Exception:
            return None, "Failed to validate workspace prompt template path."
        if create_dir:
            hugur_dir.mkdir(parents=True, exist_ok=True)
        return target, None

    @staticmethod
    def _atomic_write_list(target: Path, items: list[dict[str, Any]]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        payload = {
            "version": 1,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "prompts": items,
        }
        try:
            tmp_path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _sanitize_record(
        raw: dict[str, Any], scope: str, existing: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(raw, dict):
            return None, "Prompt template payload must be an object."
        cmd = normalize_prompt_command(raw.get("command"))
        if not cmd:
            return (
                None,
                "Valid slash command trigger is required (lowercase letters, digits, '-' or '_').",
            )
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            return None, "Prompt template content is required."
        if len(content) > _PROMPT_TEMPLATE_MAX_CONTENT_CHARS:
            return (
                None,
                f"Prompt template content exceeds {_PROMPT_TEMPLATE_MAX_CONTENT_CHARS} characters.",
            )
        title = str(raw.get("title") or "").strip()[:120]
        if not title:
            title = cmd.lstrip("/").replace("-", " ").replace("_", " ").title()
        description = str(raw.get("description") or "").strip()[:400]
        category = str(raw.get("category") or "General").strip()[:48] or "General"
        raw_tags = raw.get("tags")
        tags: list[str] = []
        if isinstance(raw_tags, list):
            for t in raw_tags[:16]:
                if isinstance(t, str) and t.strip():
                    tags.append(t.strip()[:32])
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        rec_id = str(
            raw.get("id")
            or (existing.get("id") if existing else "")
            or uuid.uuid4().hex
        ).strip()[:64]
        created_at = (
            str(existing.get("created_at") or now_iso)
            if existing
            else str(raw.get("created_at") or now_iso)
        )
        return (
            {
                "id": rec_id,
                "command": cmd,
                "title": title,
                "description": description,
                "content": content,
                "category": category,
                "scope": "workspace" if scope == "workspace" else "global",
                "tags": tags,
                "created_at": created_at,
                "updated_at": now_iso,
            },
            None,
        )

    def _read_file(self, path: Path, scope: str) -> list[dict[str, Any]]:
        if not path.is_file() or path.is_symlink():
            return []
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        raw_list = parsed.get("prompts") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_list, list):
            return []
        out: list[dict[str, Any]] = []
        seen_cmds: set[str] = set()
        for item in raw_list[:_PROMPT_TEMPLATE_MAX_PER_SCOPE]:
            rec, err = self._sanitize_record(item, scope=scope)
            if rec and not err and rec["command"] not in seen_cmds:
                seen_cmds.add(rec["command"])
                out.append(rec)
        return out

    def list_templates(
        self, project_path: str = ""
    ) -> tuple[list[dict[str, Any]], str | None]:
        with self._lock:
            global_items = self._read_file(self._resolve_global_path(), scope="global")
            ws_items: list[dict[str, Any]] = []
            if str(project_path or "").strip():
                ws_file, ws_err = self._resolve_workspace_file(
                    project_path, create_dir=False
                )
                if ws_err:
                    return [], ws_err
                if ws_file is not None:
                    ws_items = self._read_file(ws_file, scope="workspace")
            merged = list(global_items) + list(ws_items)
            merged.sort(
                key=lambda r: (r.get("scope") != "workspace", r.get("command", ""))
            )
            return merged, None

    def save_template(
        self, payload: dict[str, Any], project_path: str = ""
    ) -> tuple[dict[str, Any] | None, str | None, int]:
        scope = str(payload.get("scope") or "global").strip().lower()
        if scope not in ("global", "workspace"):
            return None, "Scope must be 'global' or 'workspace'.", 400
        with self._lock:
            if scope == "workspace":
                if not str(project_path or "").strip():
                    return (
                        None,
                        "An active project workspace is required for workspace-scoped prompts.",
                        400,
                    )
                target, ws_err = self._resolve_workspace_file(
                    project_path, create_dir=True
                )
                if ws_err or target is None:
                    return None, ws_err or "Invalid workspace path.", 403
            else:
                target = self._resolve_global_path()

            items = self._read_file(target, scope=scope)
            req_id = str(payload.get("id") or "").strip()
            existing_idx = next(
                (i for i, it in enumerate(items) if req_id and it.get("id") == req_id),
                None,
            )
            existing = items[existing_idx] if existing_idx is not None else None
            record, err = self._sanitize_record(payload, scope=scope, existing=existing)
            if err or record is None:
                return None, err or "Invalid prompt template.", 400

            for i, it in enumerate(items):
                if i != existing_idx and it.get("command") == record["command"]:
                    return (
                        None,
                        f"A {scope} prompt template with trigger '{record['command']}' already exists.",
                        409,
                    )

            if existing_idx is not None:
                items[existing_idx] = record
            else:
                if len(items) >= _PROMPT_TEMPLATE_MAX_PER_SCOPE:
                    return (
                        None,
                        f"Maximum of {_PROMPT_TEMPLATE_MAX_PER_SCOPE} templates per scope reached.",
                        400,
                    )
                items.append(record)

            self._atomic_write_list(target, items)
            return record, None, 200 if existing_idx is not None else 201

    def delete_template(
        self,
        template_id: str = "",
        command: str = "",
        scope: str = "global",
        project_path: str = "",
    ) -> tuple[bool, str | None, int]:
        norm_scope = str(scope or "global").strip().lower()
        if norm_scope not in ("global", "workspace"):
            return False, "Scope must be 'global' or 'workspace'.", 400
        tid = str(template_id or "").strip()
        norm_cmd = normalize_prompt_command(command) if command else ""
        if not tid and not norm_cmd:
            return False, "Template id or command is required.", 400
        with self._lock:
            if norm_scope == "workspace":
                target, ws_err = self._resolve_workspace_file(
                    project_path, create_dir=False
                )
                if ws_err or target is None:
                    return False, ws_err or "Invalid workspace path.", 403
            else:
                target = self._resolve_global_path()
            items = self._read_file(target, scope=norm_scope)
            kept = [
                it
                for it in items
                if not (
                    (tid and it.get("id") == tid)
                    or (norm_cmd and it.get("command") == norm_cmd)
                )
            ]
            if len(kept) == len(items):
                return False, "Prompt template not found.", 404
            self._atomic_write_list(target, kept)
            return True, None, 200

    def import_templates(
        self,
        raw_items: Any,
        scope: str = "global",
        project_path: str = "",
        mode: str = "skip",
    ) -> tuple[dict[str, Any] | None, str | None, int]:
        norm_scope = str(scope or "global").strip().lower()
        if norm_scope not in ("global", "workspace"):
            return None, "Scope must be 'global' or 'workspace'.", 400
        if isinstance(raw_items, dict):
            raw_items = (
                raw_items.get("prompts")
                or raw_items.get("templates")
                or raw_items.get("data")
            )
        if not isinstance(raw_items, list):
            return None, "Import payload must contain a JSON array of prompts.", 400
        if len(raw_items) > _PROMPT_TEMPLATE_MAX_IMPORT_ITEMS:
            return (
                None,
                f"Import exceeds maximum of {_PROMPT_TEMPLATE_MAX_IMPORT_ITEMS} prompts.",
                400,
            )
        overwrite = str(mode or "skip").strip().lower() == "overwrite"
        with self._lock:
            if norm_scope == "workspace":
                if not str(project_path or "").strip():
                    return (
                        None,
                        "An active project workspace is required for workspace import.",
                        400,
                    )
                target, ws_err = self._resolve_workspace_file(
                    project_path, create_dir=True
                )
                if ws_err or target is None:
                    return None, ws_err or "Invalid workspace path.", 403
            else:
                target = self._resolve_global_path()

            existing_items = self._read_file(target, scope=norm_scope)
            by_cmd: dict[str, int] = {
                it["command"]: idx for idx, it in enumerate(existing_items)
            }
            imported: list[dict[str, Any]] = []
            skipped: list[str] = []
            errors: list[str] = []

            for idx, entry in enumerate(raw_items):
                if not isinstance(entry, dict):
                    errors.append(f"Item #{idx + 1}: expected JSON object.")
                    continue
                # Open WebUI compatibility: extract command/title/content/description
                normalized_input = {
                    "command": entry.get("command") or entry.get("trigger") or "",
                    "title": entry.get("title") or entry.get("name") or "",
                    "description": entry.get("description") or "",
                    "content": entry.get("content") or entry.get("prompt") or "",
                    "category": entry.get("category") or "Imported",
                    "tags": entry.get("tags")
                    if isinstance(entry.get("tags"), list)
                    else [],
                }
                rec, err = self._sanitize_record(normalized_input, scope=norm_scope)
                if err or rec is None:
                    errors.append(f"Item #{idx + 1}: {err}")
                    continue
                cmd = rec["command"]
                if cmd in by_cmd:
                    if overwrite:
                        old = existing_items[by_cmd[cmd]]
                        rec["id"] = old["id"]
                        rec["created_at"] = old.get("created_at", rec["created_at"])
                        existing_items[by_cmd[cmd]] = rec
                        imported.append(rec)
                    else:
                        skipped.append(cmd)
                else:
                    if len(existing_items) >= _PROMPT_TEMPLATE_MAX_PER_SCOPE:
                        errors.append(
                            f"Item #{idx + 1} ({cmd}): scope template limit reached."
                        )
                        continue
                    by_cmd[cmd] = len(existing_items)
                    existing_items.append(rec)
                    imported.append(rec)

            if imported:
                self._atomic_write_list(target, existing_items)
            return (
                {
                    "success": True,
                    "imported": len(imported),
                    "skipped": len(skipped),
                    "skipped_commands": skipped,
                    "errors": errors,
                    "prompts": imported,
                },
                None,
                200,
            )


_prompt_template_store = PromptTemplateStore()
