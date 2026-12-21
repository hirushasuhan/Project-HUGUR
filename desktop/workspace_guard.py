"""Centralized workspace boundary guards for HUGUR Desktop Bridge Server.

Enforces a single fail-closed workspace allowlist across file browsing/editing,
path validation, static web preview, and autonomous agent endpoints:
  - Membership in registered project workspaces (load_projects_data) or
    Cowork connected folders (_connected_folders_mgr).
  - Path syntax validation (control characters, Windows ADS colons, reserved
    device names).
  - Symlink / junction / reparse point rejection across workspace and file
    components without following links.
  - Secret filename filtering via ingest.is_secret_file().
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

try:
    from research import ingest
except ImportError:
    import ingest  # type: ignore[no-redef]


def _norm_key(p: Path) -> str:
    """Return a platform-consistent comparison key for a resolved Path."""
    return os.path.normcase(os.path.normpath(str(p)))


def validate_path_syntax(path_str: str) -> Optional[str]:
    """Validate path string syntax; return an error message or None if valid."""
    if not path_str or not path_str.strip():
        return "Path cannot be empty."
    if any(ord(c) < 32 for c in path_str):
        return "Control characters rejected in path."
    if ingest.has_ads_colon(path_str):
        return "Alternate data stream path rejected."
    norm_parts = [
        pt for pt in path_str.replace("\\", "/").split("/") if pt not in ("", ".")
    ]
    for pt in norm_parts:
        # Skip Windows drive prefix like "C:"
        if len(pt) == 2 and pt[1] == ":" and pt[0].isalpha():
            continue
        if ingest.is_reserved_device_name(pt):
            return "Reserved device name rejected in path."
    return None


def is_path_within_root(candidate: Path, root: Path) -> bool:
    """Return True if candidate is equal to or strictly inside root."""
    try:
        cand_res = candidate.resolve()
        root_res = root.resolve()
        if hasattr(cand_res, "is_relative_to"):
            return cand_res.is_relative_to(root_res)
        cand_res.relative_to(root_res)
        return True
    except (ValueError, OSError):
        return False


def has_symlink_component(target: Path, root: Optional[Path] = None) -> bool:
    """Return True if target or any existing intermediate component inside root is a symlink/reparse."""
    try:
        if os.path.lexists(str(target)) and ingest._is_symlink_or_reparse(str(target)):
            return True
    except OSError:
        return True

    if root is None:
        return False

    try:
        root_res = root.resolve()
        # Walk from root down through relative components without resolving symlinks
        raw_norm = Path(os.path.normpath(str(target)))
        try:
            rel_parts = raw_norm.relative_to(root_res).parts
        except ValueError:
            # Try against non-resolved root
            try:
                rel_parts = raw_norm.relative_to(
                    Path(os.path.normpath(str(root)))
                ).parts
            except ValueError:
                return False
        cur = root_res
        for part in rel_parts:
            cur = cur / part
            if os.path.lexists(str(cur)) and ingest._is_symlink_or_reparse(str(cur)):
                return True
    except OSError:
        return True
    return False


def collect_registered_workspace_roots(
    load_projects_fn: Callable[[], Dict[str, Any]],
    connected_folders_mgr: Any = None,
) -> List[Path]:
    """Collect deduplicated resolved Path roots from projects.json and ConnectedFoldersManager."""
    raw_candidates: List[str] = []

    try:
        data = load_projects_fn() or {}
        for proj in data.get("projects", []) or []:
            if isinstance(proj, dict):
                p = str(proj.get("path") or "").strip()
                if p:
                    raw_candidates.append(p)
    except Exception:
        pass

    if connected_folders_mgr is not None:
        try:
            for folder in connected_folders_mgr.list_folders() or []:
                hp = str(getattr(folder, "host_path", "") or "").strip()
                if hp:
                    raw_candidates.append(hp)
        except Exception:
            pass

    roots: List[Path] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        try:
            expanded = Path(os.path.expanduser(raw))
            if not expanded.is_absolute():
                continue
            if os.path.lexists(str(expanded)) and ingest._is_symlink_or_reparse(
                str(expanded)
            ):
                continue
            resolved = expanded.resolve()
            if not resolved.is_dir():
                continue
            key = _norm_key(resolved)
            if key not in seen:
                seen.add(key)
                roots.append(resolved)
        except OSError:
            continue
    return roots


def resolve_registered_workspace(
    candidate_path: str,
    *,
    load_projects_fn: Callable[[], Dict[str, Any]],
    connected_folders_mgr: Any = None,
    require_existing_dir: bool = True,
) -> Tuple[Optional[Path], int, Optional[str]]:
    """Resolve candidate_path and verify it is inside a registered workspace root.

    Returns (resolved_path, http_status, error_message).
    Fails closed with HTTP 403 for unregistered paths and symlinks/reparse points.
    """
    p_raw = str(candidate_path or "").strip()
    syntax_err = validate_path_syntax(p_raw)
    if syntax_err is not None:
        return None, 400, syntax_err

    raw_path = Path(os.path.expanduser(p_raw))
    if os.path.lexists(str(raw_path)) and ingest._is_symlink_or_reparse(str(raw_path)):
        return None, 403, "Symlink or junction workspace path rejected."

    try:
        resolved = raw_path.resolve()
    except OSError:
        return None, 400, "Invalid workspace path."

    roots = collect_registered_workspace_roots(load_projects_fn, connected_folders_mgr)
    matched_root: Optional[Path] = None
    for root in roots:
        if is_path_within_root(resolved, root):
            matched_root = root
            break

    if matched_root is None:
        return (
            None,
            403,
            "Access denied: path is outside registered project workspaces and connected folders.",
        )

    if has_symlink_component(raw_path, root=matched_root) or has_symlink_component(
        resolved, root=matched_root
    ):
        return None, 403, "Symlink or junction component rejected inside workspace."

    if require_existing_dir and not resolved.is_dir():
        return None, 404, "Workspace folder not found."

    return resolved, 200, None


def _has_symlink_or_reparse_ancestor(raw_path: Path) -> bool:
    """Return True if raw_path or any existing ancestor component is a symlink or reparse point."""
    candidates: List[Path] = []
    seen: set[str] = set()

    def _collect(p: Path) -> None:
        for item in (p, *p.parents):
            s = str(item)
            if not s or s in seen:
                continue
            seen.add(s)
            candidates.append(item)

    _collect(raw_path)
    if not raw_path.is_absolute():
        _collect(Path.cwd() / raw_path)
    _collect(Path(os.path.abspath(str(raw_path))))

    for item in candidates:
        try:
            if item.is_symlink() or ingest._is_symlink_or_reparse(str(item)):
                return True
        except OSError:
            return True
    return False


def validate_registration_workspace_path(
    candidate_path: str,
    *,
    require_existing_dir: bool = False,
    require_absolute: bool = False,
) -> Tuple[Optional[Path], int, Optional[str]]:
    """Validate a workspace path submitted to an explicit registration endpoint.

    Enforces path syntax checks (HTTP 400), optional absolute-path requirement (HTTP 400),
    rejects leaf and ancestor symlinks/junctions (HTTP 403), and optionally requires an
    existing directory (HTTP 404).
    """
    p_raw = str(candidate_path or "").strip()
    syntax_err = validate_path_syntax(p_raw)
    if syntax_err is not None:
        return None, 400, syntax_err

    raw_path = Path(os.path.expanduser(p_raw))
    if require_absolute and not raw_path.is_absolute():
        return None, 400, "Workspace path must be an absolute path."
    if _has_symlink_or_reparse_ancestor(raw_path):
        return None, 403, "Symlink or junction workspace path rejected."

    try:
        resolved = raw_path.resolve()
    except OSError:
        return None, 400, "Invalid workspace path."

    if require_existing_dir and not resolved.is_dir():
        return None, 404, "Workspace folder not found."

    return resolved, 200, None


def resolve_workspace_file(
    workspace_path: str,
    rel_file: str,
    *,
    load_projects_fn: Callable[[], Dict[str, Any]],
    connected_folders_mgr: Any = None,
    must_exist: bool = False,
) -> Tuple[Optional[Path], Optional[Path], int, Optional[str]]:
    """Resolve a relative file path inside a registered workspace with secret and symlink guards.

    Returns (workspace_root, resolved_target, http_status, error_message).
    """
    base, status, err = resolve_registered_workspace(
        workspace_path,
        load_projects_fn=load_projects_fn,
        connected_folders_mgr=connected_folders_mgr,
        require_existing_dir=True,
    )
    if base is None:
        return None, None, status, err

    f_raw = str(rel_file or "").strip()
    syntax_err = validate_path_syntax(f_raw)
    if syntax_err is not None:
        return base, None, 400, syntax_err

    norm_rel = f_raw.replace("\\", "/")
    if norm_rel.startswith("/") or Path(f_raw).is_absolute():
        return base, None, 403, "Absolute file path rejected."

    rel_parts = [pt for pt in norm_rel.split("/") if pt not in ("", ".")]
    if not rel_parts or any(pt == ".." for pt in rel_parts):
        return base, None, 403, "Path traversal detected; access denied."

    if ingest.is_secret_file(norm_rel) or ingest.is_secret_file(rel_parts[-1]):
        return base, None, 403, "Access denied: secret or sensitive file blocked."

    raw_target = base.joinpath(*rel_parts)
    if has_symlink_component(raw_target, root=base):
        return base, None, 403, "Symlink file or directory target rejected."

    try:
        target = raw_target.resolve()
    except OSError:
        return base, None, 400, "Invalid file path."

    if not is_path_within_root(target, base):
        return base, None, 403, "Path traversal detected; access denied."

    try:
        resolved_rel = target.relative_to(base).as_posix()
    except ValueError:
        return base, None, 403, "Path traversal detected; access denied."

    if ingest.is_secret_file(resolved_rel) or ingest.is_secret_file(target.name):
        return base, None, 403, "Access denied: secret or sensitive file blocked."

    if must_exist and not target.is_file():
        return base, None, 404, "File not found."

    return base, target, 200, None


def validate_local_directory_path(
    candidate_path: Union[str, os.PathLike[str], None],
    *,
    require_existing_dir: bool = False,
    expand_user: bool = True,
) -> Optional[Path]:
    """Validate a local directory path (no empty, control chars, UNC, ADS colons, or symlinks).

    Returns the resolved Path on success, or None if validation fails.
    """
    if candidate_path is None:
        return None
    try:
        raw_obj = os.fspath(candidate_path)
    except TypeError:
        return None
    if isinstance(raw_obj, bytes):
        return None
    raw_str = str(raw_obj)
    if not raw_str or any(ord(c) < 32 for c in raw_str):
        return None
    clean = raw_str.strip()
    if not clean:
        return None
    if clean.startswith("\\\\") or clean.startswith("//"):
        return None
    if ingest.has_ads_colon(clean):
        return None
    try:
        p_raw = Path(clean).expanduser() if expand_user else Path(clean)
        if os.path.lexists(str(p_raw)) and ingest._is_symlink_or_reparse(str(p_raw)):
            return None
        resolved = p_raw.resolve()
        if require_existing_dir and not resolved.is_dir():
            return None
        return resolved
    except OSError:
        return None
