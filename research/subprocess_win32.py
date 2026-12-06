"""Shared Windows zero-flash subprocess helper for background CLI and tool invocations.

Ensures child CLI tools (`pai-core.exe`, `git`, `powershell`, MCP stdio servers,
sandboxes, and diagnostics) do not flash transient console windows when spawned
from HUGUR Studio / GUI processes on Windows.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict, Optional

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)


def no_window_creationflags(existing: int = 0) -> int:
    """Return creationflags with CREATE_NO_WINDOW on Windows unless CREATE_NEW_CONSOLE is set."""
    flags = int(existing or 0)
    if sys.platform != "win32":
        return flags
    if flags & _CREATE_NEW_CONSOLE:
        return flags
    return flags | CREATE_NO_WINDOW


def no_window_kwargs(kwargs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a copy of subprocess kwargs with hidden console window flags on Windows."""
    out: Dict[str, Any] = dict(kwargs or {})
    if sys.platform != "win32":
        return out

    flags = int(out.get("creationflags") or 0)
    if flags & _CREATE_NEW_CONSOLE:
        return out

    out["creationflags"] = flags | CREATE_NO_WINDOW
    if "startupinfo" not in out or out["startupinfo"] is None:
        startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
        if startupinfo_cls is not None:
            si = startupinfo_cls()
            si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
            si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
            out["startupinfo"] = si
    return out
