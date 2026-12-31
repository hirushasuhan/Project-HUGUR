"""Shared stdlib-only atomic file write helpers for HUGUR Studio.

Provides durable atomic writes with:
- Unique dot-prefixed sibling temporary files (`f".{name}.{pid}.{token}.tmp"`)
- `flush()` + `os.fsync()` before closing the temporary file
- `os.replace()` (attribute lookup on `os`) with 4-attempt `PermissionError` retry
- Full file-descriptor and temporary-file cleanup on every exception path
- Optional POSIX `mode` enforcement (e.g. `0o600` for secrets/memory)
- `O_CREAT | O_EXCL | O_NOFOLLOW` temp creation and optional symlink/reparse rejection

Also provides `interprocess_lock()` for read-modify-write updates of a shared file.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import secrets
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def _load_path_security() -> Any:
    try:
        return importlib.import_module("research.path_security")
    except ImportError:
        return importlib.import_module("path_security")


_path_security = _load_path_security()

DEFAULT_REPLACE_ATTEMPTS = 4
DEFAULT_RETRY_BASE_DELAY = 0.02

PathLike = str | Path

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
    return bool(
        _path_security.is_symlink_or_reparse(
            path, fail_closed=False, check_junction=False
        )
    )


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
    mode: int | None,
    nofollow: bool,
) -> tuple[int, Path]:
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


def _cleanup_temp(fd: int | None, tmp_path: Path | None) -> None:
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


def _atomic_write_impl(
    path: PathLike,
    data: bytes | str,
    *,
    binary: bool,
    encoding: str = "utf-8",
    newline: str | None = None,
    mode: int | None = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Shared atomic write pipeline for raw bytes and text payloads."""
    target = _to_path(path)
    target_str = str(target)
    if reject_symlinks:
        _check_symlink_preconditions(target)
    if create_parents:
        target.parent.mkdir(parents=True, exist_ok=True)

    fd: int | None = None
    tmp_path: Path | None = None
    try:
        fd, tmp_path = _open_sibling_temp(
            target, binary=binary, mode=mode, nofollow=nofollow
        )
        handle: Any
        if binary:
            handle = os.fdopen(fd, "wb")
        else:
            handle = os.fdopen(fd, "w", encoding=encoding, newline=newline)
        with handle:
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


def atomic_write_bytes(
    path: PathLike,
    data: bytes,
    *,
    mode: int | None = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Atomically write raw bytes to `path` with fsync, retry, and error cleanup."""
    return _atomic_write_impl(
        path,
        data,
        binary=True,
        mode=mode,
        create_parents=create_parents,
        reject_symlinks=reject_symlinks,
        nofollow=nofollow,
        max_attempts=max_attempts,
        retry_delay=retry_delay,
    )


def atomic_write_text(
    path: PathLike,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
    mode: int | None = None,
    create_parents: bool = True,
    reject_symlinks: bool = False,
    nofollow: bool = True,
    max_attempts: int = DEFAULT_REPLACE_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_BASE_DELAY,
) -> Path:
    """Atomically write text to `path` with fsync, retry, and error cleanup."""
    return _atomic_write_impl(
        path,
        text,
        binary=False,
        encoding=encoding,
        newline=newline,
        mode=mode,
        create_parents=create_parents,
        reject_symlinks=reject_symlinks,
        nofollow=nofollow,
        max_attempts=max_attempts,
        retry_delay=retry_delay,
    )


def atomic_write_json(
    path: PathLike,
    payload: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    separators: tuple[str, str] | None = None,
    sort_keys: bool = False,
    encoding: str = "utf-8",
    mode: int | None = None,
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


def _try_lock(fd: int) -> bool:
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise


@contextmanager
def interprocess_lock(path: PathLike, *, timeout: float) -> Iterator[None]:
    """Hold an exclusive lock on `path` across processes and threads.

    The lock file is only locked, never read, so its content cannot matter. The OS
    drops the lock when its holder exits. Raises `TimeoutError` after `timeout`
    seconds, and `OSError` if the lock file cannot be opened or is a link.
    """
    if _is_symlink_or_reparse(path):
        raise OSError(errno.ELOOP, "Refusing to lock a link", str(path))
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Lock is held by another process: {path}")
            time.sleep(0.01)
        try:
            yield
        finally:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)  # releases flock
