"""T53-safe Linux system binary resolver (pure stdlib).

Shared by ``research.service_manager`` and re-exported by ``desktop.linux_portal``
so ``research/`` never imports ``desktop/``.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Optional, Sequence, Tuple

_log = logging.getLogger("hugur.linux_binary_resolver")

_TRUSTED_BIN_DIRS: Tuple[str, ...] = (
    "/usr/bin",
    "/bin",
    "/usr/local/bin",
)

_TRUSTED_RESOLVED_ROOTS: Tuple[str, ...] = (
    "/usr/bin",
    "/bin",
    "/usr/local/bin",
    "/usr/sbin",
    "/sbin",
    "/usr/libexec",
    "/usr/lib",
    "/usr/lib64",
    "/lib",
    "/lib64",
)


def _is_within_roots(resolved_path: str, allowed_roots: Sequence[str]) -> bool:
    norm = os.path.normpath(resolved_path)
    for root in allowed_roots:
        r_norm = os.path.normpath(root)
        if norm == r_norm or norm.startswith(r_norm + os.sep):
            return True
    return False


def resolve_trusted_linux_binary_candidates(
    candidates: Sequence[str | os.PathLike[str]],
    allowed_roots: Optional[Sequence[str]] = None,
    require_root_owner: bool = True,
    allowed_uid: Optional[int] = None,
) -> Optional[Path]:
    """Resolves the first T53-safe Linux executable from explicit candidate paths.

    Follows standard distro symlinks (e.g., /usr/bin -> /bin or alternatives) ONLY if
    the final resolved target is a regular executable file inside `allowed_roots`,
    not world-writable, and owned by `allowed_uid` (when provided) or root (uid 0)
    when `require_root_owner=True`. Never searches caller-controlled PATH or CWD.
    """
    roots = _TRUSTED_RESOLVED_ROOTS if allowed_roots is None else allowed_roots
    for raw in candidates:
        cand = Path(raw)
        try:
            if not cand.exists():
                continue
            resolved = os.path.realpath(str(cand))
            if not _is_within_roots(resolved, roots):
                _log.warning(
                    "T53 rejected binary symlink outside trusted roots: %s -> %s",
                    cand,
                    resolved,
                )
                continue
            st = os.stat(resolved)
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_mode & stat.S_IWOTH:
                _log.warning("T53 rejected world-writable binary: %s", resolved)
                continue
            if allowed_uid is not None:
                if hasattr(st, "st_uid") and st.st_uid != allowed_uid:
                    _log.warning(
                        "T53 rejected binary with unexpected owner: %s (uid=%s, expected=%s)",
                        resolved,
                        st.st_uid,
                        allowed_uid,
                    )
                    continue
            elif require_root_owner and hasattr(st, "st_uid") and st.st_uid != 0:
                _log.warning(
                    "T53 rejected non-root-owned system binary: %s (uid=%s)",
                    resolved,
                    st.st_uid,
                )
                continue
            if not os.access(resolved, os.X_OK):
                continue
            return Path(resolved)
        except OSError:
            continue
    return None
