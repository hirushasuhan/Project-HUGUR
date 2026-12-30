"""Subprocess and hook boundary for launching HUGUR Studio from ``research/``.

Allows ``research.pai`` and ``research.shell`` to invoke the desktop launcher
entrypoint without importing any module from ``desktop/``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

if __package__:
    from .subprocess_win32 import no_window_kwargs
else:
    from subprocess_win32 import no_window_kwargs  # type: ignore[no-redef]

DesktopLauncherHook = Callable[[bool], tuple[bool, str]]

_DESKTOP_LAUNCHER_HOOK: DesktopLauncherHook | None = None


def register_desktop_launcher_hook(hook: DesktopLauncherHook | None) -> None:
    """Register (or clear) an in-process desktop launcher callback for embedding or tests."""
    global _DESKTOP_LAUNCHER_HOOK
    _DESKTOP_LAUNCHER_HOOK = hook


def get_desktop_launcher_hook() -> DesktopLauncherHook | None:
    """Return the currently registered desktop launcher callback, if any."""
    return _DESKTOP_LAUNCHER_HOOK


def launch_desktop_app_via_boundary(wait_for_exit: bool = False) -> tuple[bool, str]:
    """Invoke the desktop launcher via registered hook or isolated subprocess boundary."""
    if _DESKTOP_LAUNCHER_HOOK is not None:
        return _DESKTOP_LAUNCHER_HOOK(wait_for_exit)

    repo_root = Path(__file__).resolve().parent.parent
    pkg_launcher = repo_root / "desktop" / "desktop_launcher.py"
    flat_launcher = repo_root / "desktop_launcher.py"

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    repo_root_str = str(repo_root)
    if existing_pp:
        env["PYTHONPATH"] = f"{repo_root_str}{os.pathsep}{existing_pp}"
    else:
        env["PYTHONPATH"] = repo_root_str

    if pkg_launcher.is_file():
        invoke_code = (
            "import json, sys; "
            "from desktop.desktop_launcher import launch_desktop_app; "
            f"ok, msg = launch_desktop_app(wait_for_exit={bool(wait_for_exit)!r}); "
            "print(json.dumps({'ok': bool(ok), 'msg': str(msg)})); "
            "sys.exit(0 if ok else 1)"
        )
    elif flat_launcher.is_file():
        invoke_code = (
            "import json, sys; "
            "from desktop_launcher import launch_desktop_app; "
            f"ok, msg = launch_desktop_app(wait_for_exit={bool(wait_for_exit)!r}); "
            "print(json.dumps({'ok': bool(ok), 'msg': str(msg)})); "
            "sys.exit(0 if ok else 1)"
        )
    else:
        return (
            False,
            f"Desktop launcher entrypoint not found under {repo_root}",
        )

    try:
        proc = subprocess.run(
            [sys.executable, "-c", invoke_code],
            cwd=repo_root_str,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **no_window_kwargs(),
            check=False,
        )
    except OSError as exc:
        return False, f"Failed to invoke desktop launcher subprocess: {exc}"

    stdout_lines = [
        line.strip() for line in (proc.stdout or "").splitlines() if line.strip()
    ]
    for line in reversed(stdout_lines):
        try:
            payload = json.loads(line)
            if isinstance(payload, dict) and "ok" in payload and "msg" in payload:
                return bool(payload["ok"]), str(payload["msg"])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue

    stderr_text = (proc.stderr or "").strip()
    if proc.returncode == 0:
        return True, stdout_lines[-1] if stdout_lines else "HUGUR Studio launched."
    return (
        False,
        stderr_text
        or (
            stdout_lines[-1]
            if stdout_lines
            else f"Desktop launcher exited with code {proc.returncode}"
        ),
    )
