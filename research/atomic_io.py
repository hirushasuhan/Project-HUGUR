"""Shared stdlib-only atomic file write helpers for HUGUR Studio.

Provides durable atomic writes with:
- Unique dot-prefixed sibling temporary files (`f".{name}.{pid}.{token}.tmp"`)
- `flush()` + `os.fsync()` before closing the temporary file
- `os.replace()` (attribute lookup on `os`) with 4-attempt `PermissionError` retry
- Full file-descriptor and temporary-file cleanup on every exception path
- Optional POSIX `mode` enforcement (e.g. `0o600` for secrets/memory)
- `O_CREAT | O_EXCL | O_NOFOLLOW` temp creation and optional symlink/reparse rejection
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Any, Optional, Tuple, Union

DEFAULT_REPLACE_ATTEMPTS = 4
DEFAULT_RETRY_BASE_DELAY = 0.02

PathLike = Union[str, Path]

# Capture the host OS concrete Path class (WindowsPath on nt, PosixPath on posix)
# at import time so tests that patch `os.name` (e.g., simulating POSIX mode checks
# on Windows) do not cause `Path(path)` to instantiate a foreign Path subclass and
# raise `NotImplementedError` on `.parent` / path operations.
_HOST_PATH_CLS = type(Path())


def _to_path(path: PathLike) -> Path:
    """Return `path` as a concrete host `Path` without consulting patched `os.name`."""
    if isinstance(path, Path):
        return path
    return _HOST_PATH_CLS(path)


def _is_symlink_or_reparse(path: PathLike) -> bool:
    """Return True if path is a POSIX symlink or Windows reparse point / junction."""
    path_str = str(path)
    if os.path.islink(path_str):
        return True
    if sys.platform == "win32":
        try:
            st = os.lstat(path_str)
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                return True
        except OSError:
            pass
    return False


def _replace_with_retry(
    src: str,
    dst: str,
    *,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> None:
    """Atomically replace `dst` with `src`, retrying transient Windows PermissionError."""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= attempts - 1:
                raise
            time.sleep(retry_delay * (attempt + 1))


def _check_symlink_preconditions(target: Path) -> None:
    """Reject symlink/reparse parent directories, symlink targets, and directory targets."""
    parent_str = str(target.parent)
    target_str = str(target)
    if _is_symlink_or_reparse(parent_str):
        raise ValueError(
            f"Refusing to write inside symlink/reparse directory: {parent_str}"
        )
    if _is_symlink_or_reparse(target_str):
        raise ValueError(f"Refusing to overwrite symlink/reparse target: {target_str}")
    if os.path.lexists(target_str) and target.is_dir():
        raise ValueError(f"Refusing to overwrite directory: {target_str}")


def _open_sibling_temp(
    target: Path,
    *,
    binary: bool,
    mode: Optional[int],
    nofollow: bool,
) -> Tuple[int, Path]:
    """Create and open a unique dot-prefixed sibling temporary file."""
    tmp_path = (
        target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if nofollow:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    if binary:
        flags |= getattr(os, "O_BINARY", 0)
    open_mode = mode if mode is not None else 0o644
    fd = os.open(str(tmp_path), flags, open_mode)
    return fd, tmp_path


def _cleanup_temp(fd: Optional[int], tmp_path: Optional[Path]) -> None:
    """Close any unowned file descriptor and unlink the temporary file if present."""
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    if tmp_path is not None:
        try:
            if os.path.lexists(str(tmp_path)):
                os.unlink(str(tmp_path))
        except OSError:
            pass


def atomic_write_bytes(
    path: PathLike,
    data: bytes,
    *,
    mode: Optional[int] = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Atomically write raw bytes to `path` with fsync, retry, and error cleanup."""
    target = _to_path(path)
    target_str = str(target)
    if reject_symlinks:
        _check_symlink_preconditions(target)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)

    fd: Optional[int] = None
    tmp_path: Optional[Path] = None
    try:
        fd, tmp_path = _open_sibling_temp(
            target, binary=True, mode=mode, nofollow=nofollow
        )
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        if mode is not None and os.name != "nt":
            os.chmod(str(tmp_path), mode)

        if reject_symlinks and os.path.lexists(target_str):
            if _is_symlink_or_reparse(target_str):
                raise ValueError(
                    f"Refusing to replace symlink/reparse target: {target_str}"
                )

        _replace_with_retry(
            str(tmp_path),
            target_str,
            max_attempts=max_attempts,
            retry_delay=retry_delay,
        )
        tmp_path = None

        if mode is not None and os.name != "nt":
            os.chmod(target_str, mode)
    except Exception:
        _cleanup_temp(fd, tmp_path)
        raise

    return target


def atomic_write_text(
    path: PathLike,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: Optional[str] = None,
    mode: Optional[int] = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Atomically write text to `path` with fsync, retry, and error cleanup."""
    target = _to_path(path)
    target_str = str(target)
    if reject_symlinks:
        _check_symlink_preconditions(target)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)

    fd: Optional[int] = None
    tmp_path: Optional[Path] = None
    try:
        fd, tmp_path = _open_sibling_temp(
            target, binary=False, mode=mode, nofollow=nofollow
        )
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as handle:
            fd = None
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        if mode is not None and os.name != "nt":
            os.chmod(str(tmp_path), mode)

        if reject_symlinks and os.path.lexists(target_str):
            if _is_symlink_or_reparse(target_str):
                raise ValueError(
                    f"Refusing to replace symlink/reparse target: {target_str}"
                )

        _replace_with_retry(
            str(tmp_path),
            target_str,
            max_attempts=max_attempts,
            retry_delay=retry_delay,
        )
        tmp_path = None

        if mode is not None and os.name != "nt":
            os.chmod(target_str, mode)
    except Exception:
        _cleanup_temp(fd, tmp_path)
        raise

    return target


def atomic_write_json(
    path: PathLike,
    payload: Any,
    *,
    indent: Optional[int] = 2,
    ensure_ascii: bool = False,
    separators: Optional[Tuple[str, str]] = None,
    sort_keys: bool = False,
    encoding: str = "utf-8",
    mode: Optional[int] = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Atomically serialize and write JSON to `path` with fsync, retry, and error cleanup."""
    raw_json = json.dumps(
        payload,
        indent=indent,
        ensure_ascii=ensure_ascii,
        separators=separators,
        sort_keys=sort_keys,
    )
    return atomic_write_text(
        path,
        raw_json,
        encoding=encoding,
        mode=mode,
        create_parents=create_parents,
        reject_symlinks=reject_symlinks,
        nofollow=nofollow,
        max_attempts=max_attempts,
        retry_delay=retry_delay,
    )
