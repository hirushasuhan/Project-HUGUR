"""Shared stdlib-only symlink, Windows reparse-point, and ancestor path guards.

Provides one authoritative implementation for symlink and Windows junction /
reparse-point detection across ``research/`` and ``desktop/`` without pulling
in heavy subsystem modules.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

PathLike = str | os.PathLike[str]

FILE_ATTRIBUTE_REPARSE_POINT: int = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def stat_is_symlink_or_reparse(st: os.stat_result) -> bool:
    """Return True if *st* represents a POSIX symlink or Windows reparse point."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is None:
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def is_symlink_or_reparse(
    path: PathLike,
    *,
    fail_closed: bool = False,
    check_junction: bool = False,
    lstat_fn: Callable[[Any], os.stat_result] | None = None,
) -> bool:
    """Return True if *path* is a symlink or a Windows reparse point / junction.

    Args:
        path: Filesystem path to inspect without following symlinks.
        fail_closed: When True, unexpected ``OSError`` failures return True;
            when False, they return False. ``FileNotFoundError`` always returns
            False.
        check_junction: When True, also invoke ``Path.is_junction()`` when
            available on the host Python runtime.
        lstat_fn: Optional custom ``lstat`` callable (e.g. ``os.lstat`` from a
            caller module so unit tests patching that module's ``os.lstat``
            continue to intercept calls).
    """
    if lstat_fn is None and not fail_closed:
        try:
            if os.path.islink(path):
                return True
        except (OSError, ValueError):
            return False

    lstat = lstat_fn or os.lstat
    try:
        st = lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return fail_closed
    except ValueError:
        if fail_closed:
            raise
        return False

    if stat_is_symlink_or_reparse(st):
        return True

    if check_junction:
        path_obj = path if isinstance(path, Path) else Path(path)
        is_junction = getattr(path_obj, "is_junction", None)
        if callable(is_junction):
            try:
                if is_junction():
                    return True
            except OSError:
                return fail_closed

    return False


def has_symlink_or_reparse_ancestor(
    raw_path: PathLike,
    *,
    check_fn: Callable[[str], bool] | None = None,
    fail_closed_on_os_error: bool = True,
) -> bool:
    """Return True if *raw_path* or any ancestor component is a symlink or reparse point.

    Args:
        raw_path: Unresolved path whose leaf and ancestor chain should be checked.
        check_fn: Optional single-path predicate taking a string path; defaults
            to :func:`is_symlink_or_reparse`.
        fail_closed_on_os_error: When True, ``OSError`` raised while checking a
            candidate returns True; when False, ``OSError`` propagates.
    """
    path_obj = raw_path if isinstance(raw_path, Path) else Path(raw_path)
    check = check_fn or is_symlink_or_reparse

    candidates: list[Path] = []
    seen: set[str] = set()

    def _collect(p: Path) -> None:
        for item in (p, *p.parents):
            s = str(item)
            if not s or s in seen:
                continue
            seen.add(s)
            candidates.append(item)

    _collect(path_obj)
    if not path_obj.is_absolute():
        _collect(Path.cwd() / path_obj)
    _collect(Path(os.path.abspath(str(path_obj))))

    for item in candidates:
        if fail_closed_on_os_error:
            try:
                if item.is_symlink() or check(str(item)):
                    return True
            except OSError:
                return True
        else:
            if item.is_symlink() or check(str(item)):
                return True
    return False
