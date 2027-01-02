# ruff: noqa: E402
"""Project registry and workspace file management HTTP controllers."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..lazy import (
    _connected_folders_mgr,
    workspace_guard,
)
from ..logging_store import (
    _log,
)
from ..models_service import (
    load_projects_data,
    save_projects_data,
)


def handle_projects_list(handler: Any) -> None:
    data = load_projects_data()
    for p in data.get("projects", []):
        pth = Path(p.get("path", ""))
        p["exists"] = pth.is_dir()
        p["file_count"] = 0
        if p["exists"]:
            try:
                count = 0
                for entry in os.scandir(pth):
                    if entry.name not in {
                        ".git",
                        "node_modules",
                        ".venv",
                        "venv",
                        "__pycache__",
                    }:
                        count += 1
                        if count >= 100:
                            break
                p["file_count"] = count
            except Exception:
                p["file_count"] = 0
        else:
            p["file_count"] = 0
    data["success"] = True
    handler._send_json(data)


def handle_project_save(handler: Any, body: dict[str, Any]) -> None:
    name = body.get("name", "").strip()
    path_str = body.get("path", "").strip()
    desc = body.get("description", "").strip()
    if not name or not path_str:
        handler._send_json(
            {"error": "Project name and folder path are required."}, status=400
        )
        return

    folder = Path(os.path.expanduser(path_str)).resolve()
    folder.mkdir(parents=True, exist_ok=True)

    data = load_projects_data()
    projects = data.get("projects", [])
    target_norm = os.path.normcase(os.path.normpath(str(folder)))
    existing = next(
        (
            p
            for p in projects
            if p.get("name", "").strip().lower() == name.lower()
            or os.path.normcase(os.path.normpath(p.get("path", ""))) == target_norm
        ),
        None,
    )
    item = {
        "name": name,
        "path": str(folder),
        "description": desc,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if existing:
        existing.update(item)
    else:
        item["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        projects.append(item)

    data["projects"] = projects
    data["active_project"] = str(folder)
    save_projects_data(data)
    handler._send_json(
        {"success": True, "project": item, "active_project": str(folder)}
    )


def handle_project_set_active(handler: Any, body: dict[str, Any]) -> None:
    target = str(body.get("path") or body.get("name") or "").strip()
    data = load_projects_data()
    matched_path = ""
    if target:
        target_norm = os.path.normcase(os.path.normpath(target))
        try:
            target_resolved = Path(os.path.expanduser(target)).resolve()
        except (OSError, ValueError):
            target_resolved = None
        for p in data.get("projects", []):
            if not isinstance(p, dict):
                continue
            proj_path = str(p.get("path") or "").strip()
            p_norm = os.path.normcase(os.path.normpath(proj_path)) if proj_path else ""
            try:
                p_resolved = (
                    Path(os.path.expanduser(proj_path)).resolve() if proj_path else None
                )
            except (OSError, ValueError):
                p_resolved = None
            if (
                (p_norm and p_norm == target_norm)
                or str(p.get("name") or "").strip().lower() == target.lower()
                or (
                    target_resolved is not None
                    and p_resolved is not None
                    and p_resolved == target_resolved
                )
            ):
                matched_path = proj_path
                break

        candidate_to_verify = matched_path or target
        resolved = handler._resolve_workspace_or_send_error(
            candidate_to_verify, require_existing_dir=True
        )
        if resolved is None:
            return
        matched_path = str(resolved)
    data["active_project"] = matched_path
    save_projects_data(data)
    handler._send_json({"success": True, "active_project": matched_path})


def handle_project_delete(handler: Any, body: dict[str, Any]) -> None:
    target = (body.get("path") or body.get("name") or "").strip()
    target_norm = os.path.normcase(os.path.normpath(target)) if target else ""
    data = load_projects_data()
    data["projects"] = [
        proj
        for proj in data.get("projects", [])
        if proj.get("name", "").strip().lower() != target.lower()
        and os.path.normcase(os.path.normpath(proj.get("path", ""))) != target_norm
    ]
    if data.get("active_project", "") and (
        data.get("active_project", "").strip().lower() == target.lower()
        or os.path.normcase(os.path.normpath(data.get("active_project", "")))
        == target_norm
    ):
        data["active_project"] = ""
    save_projects_data(data)
    handler._send_json({"success": True, "deleted": target})


def handle_project_files(handler: Any, query_params: dict[str, list[str]]) -> None:
    p_str = query_params.get("path", [""])[0].strip()
    if not p_str:
        data = load_projects_data()
        act = str(data.get("active_project") or "").strip()
        if act:
            act_norm = os.path.normcase(os.path.normpath(act))
            try:
                act_resolved = Path(os.path.expanduser(act)).resolve()
            except (OSError, ValueError):
                act_resolved = None
            for p in data.get("projects", []):
                if not isinstance(p, dict):
                    continue
                proj_name = str(p.get("name") or "").strip()
                proj_path = str(p.get("path") or "").strip()
                if not proj_path:
                    continue
                proj_norm = os.path.normcase(os.path.normpath(proj_path))
                try:
                    proj_resolved = Path(os.path.expanduser(proj_path)).resolve()
                except (OSError, ValueError):
                    proj_resolved = None
                if (
                    proj_name.lower() == act.lower()
                    or proj_norm == act_norm
                    or (
                        act_resolved is not None
                        and proj_resolved is not None
                        and proj_resolved == act_resolved
                    )
                ):
                    p_str = proj_path
                    break

    if not p_str:
        handler._send_json({"files": [], "error": "Folder not found"}, status=404)
        return

    base = handler._resolve_workspace_or_send_error(
        p_str,
        require_existing_dir=True,
        default_error="Workspace access denied",
        include_success=False,
        error_extra={"files": []},
    )
    if base is None:
        return

    try:
        from research import ingest, path_security
    except ImportError:
        import ingest  # type: ignore[no-redef]
        import path_security  # type: ignore[no-redef]
    files: list[dict[str, Any]] = []
    max_files = 350
    max_file_size = 1536 * 1024
    excluded_dirs = {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        "dist",
        "build",
        "target",
        ".pai",
        ".idea",
        ".vscode",
        "bin",
        "obj",
        "pkg",
        ".next",
        "coverage",
        ".pytest_cache",
        ".cargo",
        "debug",
        "release",
        ".gemini",
    }
    binary_exts = {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".iso",
        ".img",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".rar",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".webp",
        ".mp3",
        ".mp4",
        ".wav",
        ".avi",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".pyc",
        ".pyd",
        ".wasm",
        ".pdb",
        ".obj",
        ".o",
        ".a",
        ".lib",
        ".class",
        ".jar",
    }

    stack: list[tuple[str, str]] = [(str(base), "")]
    while stack and len(files) < max_files:
        cur_dir, rel_dir = stack.pop()
        subdirs: list[tuple[str, str]] = []
        file_entries: list[os.DirEntry[str]] = []
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            name = entry.name
                            if name.lower() in excluded_dirs or name.startswith("."):
                                continue
                            dir_stat = entry.stat(follow_symlinks=False)
                            if path_security.stat_is_symlink_or_reparse(dir_stat):
                                continue
                            subdirs.append((name, entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            file_entries.append(entry)
                    except OSError:
                        _log.debug(
                            "handle_project_files skipped unreadable entry",
                            exc_info=True,
                        )
        except OSError:
            _log.debug(
                "handle_project_files skipped unreadable directory",
                exc_info=True,
            )
            continue

        file_entries.sort(key=lambda e: e.name)
        for entry in file_entries:
            fname = entry.name
            _, raw_ext = os.path.splitext(fname)
            ext = "" if raw_ext == "." else raw_ext.lower()
            if ext in binary_exts:
                continue
            rel = f"{rel_dir}/{fname}" if rel_dir else fname
            if ingest.is_secret_file(rel):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
                if path_security.stat_is_symlink_or_reparse(st):
                    continue
                # Skip huge files (> 1.5MB) to prevent browser editor crashes
                if st.st_size > max_file_size:
                    continue
                files.append(
                    {
                        "name": fname,
                        "relative_path": rel,
                        "size": st.st_size,
                        "modified": time.strftime(
                            "%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)
                        ),
                        "ext": ext,
                    }
                )
                if len(files) >= max_files:
                    break
            except OSError:
                _log.debug(
                    "handle_project_files suppressed entry stat exception",
                    exc_info=True,
                )

        if len(files) < max_files and subdirs:
            subdirs.sort(key=lambda item: item[0], reverse=True)
            for name, sub_path in subdirs:
                sub_rel = f"{rel_dir}/{name}" if rel_dir else name
                stack.append((sub_path, sub_rel))

    handler._send_json(
        {"success": True, "path": str(base), "files": files, "count": len(files)}
    )


def handle_project_file_content(
    handler: Any, query_params: dict[str, list[str]]
) -> None:
    p_str = query_params.get("path", [""])[0].strip()
    f_str = query_params.get("file", [""])[0].strip()
    if not p_str or not f_str:
        handler._send_json({"error": "Path and file parameters required"}, status=400)
        return

    base, target, ws_status, ws_err = workspace_guard.resolve_workspace_file(
        p_str,
        f_str,
        load_projects_fn=load_projects_data,
        connected_folders_mgr=_connected_folders_mgr,
        must_exist=True,
    )
    if target is None:
        handler._send_json({"error": ws_err or "File access denied"}, status=ws_status)
        return
    try:
        from research import ingest
    except ImportError:
        import ingest  # type: ignore[no-redef]

    # Safeguard: prevent loading files > 1.5 MB into the in-app textarea
    try:
        stat = target.stat()
        if stat.st_size > 1536 * 1024:
            size_mb = round(stat.st_size / (1024 * 1024), 2)
            handler._send_json(
                {
                    "error": f"File is too large ({size_mb} MB) for in-app editor. Maximum supported size is 1.5 MB."
                },
                status=400,
            )
            return

        # Check if file is binary by inspecting first 4KB for null bytes
        with open(target, "rb") as bf:
            chunk = bf.read(4096)
            if b"\x00" in chunk:
                handler._send_json(
                    {
                        "error": "Binary file detected. This file cannot be opened in the text editor."
                    },
                    status=400,
                )
                return

        content = target.read_text(encoding="utf-8", errors="replace")
        sec = ingest.scan_secret_content(content, file_path=f_str)
        if sec is not None:
            handler._send_json(
                {"error": f"Access denied: embedded secret detected ({sec})"},
                status=403,
            )
            return
        handler._send_json({"success": True, "file": f_str, "content": content})
    except Exception:
        _log.debug(
            "PAIBridgeHandler._handle_project_file_content failed", exc_info=True
        )
        handler._send_json({"error": "Failed to read file."}, status=500)


def handle_project_file_save(handler: Any, body: dict[str, Any]) -> None:
    p_str = str(body.get("path") or "").strip()
    f_str = str(body.get("file") or "").strip()
    content = body.get("content", "")
    if not isinstance(content, str):
        handler._send_json({"error": "File content must be a string."}, status=400)
        return
    if not p_str or not f_str:
        handler._send_json({"error": "Path and file are required."}, status=400)
        return

    base, target, ws_status, ws_err = workspace_guard.resolve_workspace_file(
        p_str,
        f_str,
        load_projects_fn=load_projects_data,
        connected_folders_mgr=_connected_folders_mgr,
        must_exist=False,
    )
    if target is None:
        handler._send_json({"error": ws_err or "File save denied."}, status=ws_status)
        return

    try:
        from research import ast_guard, ingest
    except ImportError:
        import ast_guard  # type: ignore[no-redef]
        import ingest  # type: ignore[no-redef]
    if target.suffix.lower() == ".py":
        rep = ast_guard.check_source(content)
        if not rep.ok:
            err_detail = rep.violations[0] if rep.violations else "ast check failed"
            handler._send_json(
                {"error": f"ast_guard rejected Python source: {err_detail}"},
                status=400,
            )
            return
    sec = ingest.scan_secret_content(content, file_path=f_str)
    if sec is not None:
        handler._send_json(
            {"error": f"File save rejected: embedded secret detected ({sec})"},
            status=403,
        )
        return

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        handler._send_json({"success": True, "file": f_str, "size": len(content)})
    except Exception:
        _log.debug("PAIBridgeHandler._handle_project_file_save failed", exc_info=True)
        handler._send_json({"error": "Failed to save file."}, status=500)
