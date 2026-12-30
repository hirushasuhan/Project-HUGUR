"""Shared stdlib-only symlink, Windows reparse-point, and ancestor-walk guards.

Provides a single authoritative implementation for:
  - ``FILE_ATTRIBUTE_REPARSE_POINT`` constant lookup
  - ``stat_is_symlink_or_reparse(st)`` for pre-fetched ``os.stat_result`` objects
  - ``is_symlink_or_reparse(path, ...)`` with explicit fail-open / fail-closed
    and Windows junction inspection options
  - ``has_symlink_or_reparse_ancestor(raw_path, ...)`` for ancestor-chain checks

Uses only the Python standard library so callers in both ``research/`` and
``desktop/`` can import it without pulling in heavy subsystems.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

FILE_ATTRIBUTE_REPARSE_POINT: int = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def stat_is_symlink_or_reparse(st: os.stat_result) -> bool:
    """Return True if *st* represents a symlink or Windows reparse point."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is None:
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _check_path_junction(path: str | Path, *, fail_closed: bool) -> bool:
    """Return True if *path* reports itself as a Windows junction via Path.is_junction()."""
    is_junction = getattr(path, "is_junction", None)
    if not callable(is_junction) and not isinstance(path, Path):
        is_junction = getattr(Path(path), "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return fail_closed
    return False


def is_symlink_or_reparse(
    path: str | Path,
    *,
    fail_closed: bool = False,
    check_junction: bool = False,
    lstat_fn: Callable[[Any], os.stat_result] | None = None,
) -> bool:
    """Return True if *path* is a POSIX symlink or a Windows reparse point / junction.

    Parameters
    ----------
    path:
        Filesystem path (``str`` or ``Path``) to inspect without following links.
    fail_closed:
        When ``True``, inspect via ``lstat`` directly, returning ``False`` on
        ``FileNotFoundError`` and ``True`` on any other ``OSError``. When
        ``False`` (default), inspect via ``os.path.islink`` and Windows reparse
        attributes, returning ``False`` on stat errors.
    check_junction:
        When ``True``, also consult ``Path.is_junction()`` if available.
    lstat_fn:
        Optional override for ``os.lstat`` so callers can pass their own module's
        ``os.lstat`` reference for test monkeypatching.
    """
    _lstat = lstat_fn if lstat_fn is not None else os.lstat

    if fail_closed:
        try:
            st = _lstat(path)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        if stat_is_symlink_or_reparse(st):
            return True
        if check_junction:
            return _check_path_junction(path, fail_closed=True)
        return False

    path_str = str(path)
    if os.path.islink(path_str):
        return True
    if sys.platform == "win32" or lstat_fn is not None:
        try:
            st = _lstat(path_str)
            if stat_is_symlink_or_reparse(st):
                return True
        except Exception:
            pass
    if check_junction:
        return _check_path_junction(path, fail_closed=False)
    return False


def has_symlink_or_reparse_ancestor(
    raw_path: str | Path,
    *,
    check_fn: Callable[[str], bool] | None = None,
    fail_closed_on_os_error: bool = True,
) -> bool:
    """Return True if *raw_path* or any ancestor component is a symlink or reparse point.

    Parameters
    ----------
    raw_path:
        Path whose leaf and ancestor chain are inspected without resolving links.
    check_fn:
        Optional predicate taking ``str(item)`` (defaults to
        :func:`is_symlink_or_reparse`).
    fail_closed_on_os_error:
        When ``True`` (default), an ``OSError`` while inspecting any candidate
        returns ``True`` (fail closed). When ``False``, ``OSError`` propagates.
    """
    path = raw_path if isinstance(raw_path, Path) else Path(raw_path)
    checker = check_fn if check_fn is not None else is_symlink_or_reparse

    candidates: list[Path] = []
    seen: set[str] = set()

    def _collect(p: Path) -> None:
        for item in (p, *p.parents):
            s = str(item)
            if not s or s in seen:
                continue
            seen.add(s)
            candidates.append(item)

    _collect(path)
    if not path.is_absolute():
        _collect(Path.cwd() / path)
    _collect(Path(os.path.abspath(str(path))))

    for item in candidates:
        if fail_closed_on_os_error:
            try:
                if item.is_symlink() or checker(str(item)):
                    return True
            except OSError:
                return True
        else:
            if item.is_symlink() or checker(str(item)):
                return True
    return False
