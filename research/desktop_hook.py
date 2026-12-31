"""Subprocess and hook boundary for launching HUGUR Studio from ``research/``.

Allows ``research.pai`` and ``research.shell`` to invoke the desktop launcher
entrypoint without importing any module from ``desktop/``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

if __package__:
    from .subprocess_win32 import no_window_kwargs
else:
    from subprocess_win32 import no_window_kwargs  # type: ignore[no-redef]

DesktopLauncherHook = Callable[[bool], tuple[bool, str]]

_log = logging.getLogger(__name__)

_DESKTOP_LAUNCHER_HOOK: DesktopLauncherHook | None = None
_DETACHED_HELPERS: list[subprocess.Popen[Any]] = []
DEFAULT_STARTUP_TIMEOUT_SECONDS = 15.0
_STATUS_POLL_INTERVAL_SECONDS = 0.02
_TERMINATE_WAIT_SECONDS = 2.0


def _reap_finished_helpers() -> None:
    """Prune any previously spawned detached helpers that have already exited."""
    _DETACHED_HELPERS[:] = [p for p in _DETACHED_HELPERS if p.poll() is None]


def register_desktop_launcher_hook(hook: DesktopLauncherHook | None) -> None:
    """Register (or clear) an in-process desktop launcher callback for embedding or tests."""
    global _DESKTOP_LAUNCHER_HOOK
    _DESKTOP_LAUNCHER_HOOK = hook


def get_desktop_launcher_hook() -> DesktopLauncherHook | None:
    """Return the currently registered desktop launcher callback, if any."""
    return _DESKTOP_LAUNCHER_HOOK


def _read_startup_status(status_file: Path) -> tuple[bool, str] | None:
    """Read and parse the one-shot startup status file if present and valid."""
    if not status_file.is_file():
        return None
    try:
        raw = status_file.read_text(encoding="utf-8", errors="replace")
        payload = json.loads(raw)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    if isinstance(payload, dict) and "ok" in payload and "msg" in payload:
        return bool(payload["ok"]), str(payload["msg"])
    return None


def _terminate_helper(proc: subprocess.Popen[Any]) -> None:
    """Best-effort termination and reap for a timed-out or failed helper subprocess."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=_TERMINATE_WAIT_SECONDS)
        return
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        proc.kill()
        proc.wait(timeout=_TERMINATE_WAIT_SECONDS)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _build_detached_helper_popen_kwargs(
    repo_root_str: str,
    env: dict[str, str],
) -> dict[str, Any]:
    """Build Popen kwargs for a detached, stdio-isolated launcher helper subprocess."""
    popen_kwargs: dict[str, Any] = {
        "cwd": repo_root_str,
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
        return no_window_kwargs(popen_kwargs)
    popen_kwargs["start_new_session"] = True
    return popen_kwargs


def launch_desktop_app_via_boundary(
    wait_for_exit: bool = False,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Invoke the desktop launcher via registered hook or detached subprocess boundary."""
    if _DESKTOP_LAUNCHER_HOOK is not None:
        return _DESKTOP_LAUNCHER_HOOK(wait_for_exit)

    _reap_finished_helpers()

    repo_root = Path(__file__).resolve().parent.parent
    pkg_launcher = repo_root / "desktop" / "desktop_launcher.py"
    flat_launcher = repo_root / "desktop_launcher.py"

    if pkg_launcher.is_file():
        module_name = "desktop.desktop_launcher"
    elif flat_launcher.is_file():
        module_name = "desktop_launcher"
    else:
        return (
            False,
            f"Desktop launcher entrypoint not found under {repo_root}",
        )

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    repo_root_str = str(repo_root)
    if existing_pp:
        env["PYTHONPATH"] = f"{repo_root_str}{os.pathsep}{existing_pp}"
    else:
        env["PYTHONPATH"] = repo_root_str

    invoke_code = (
        "import sys; "
        f"from {module_name} import run_detached_launcher_helper; "
        f"sys.exit(run_detached_launcher_helper(sys.argv[1], wait_for_exit={bool(wait_for_exit)!r}))"
    )

    timeout_seconds = max(0.0, float(startup_timeout))
    status_dir = tempfile.mkdtemp(prefix="hugur-desktop-launch-")
    status_file = Path(status_dir) / "status.json"
    proc: subprocess.Popen[Any] | None = None

    try:
        popen_kwargs = _build_detached_helper_popen_kwargs(repo_root_str, env)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-c", invoke_code, str(status_file)],
                **popen_kwargs,
            )
        except OSError as exc:
            return False, f"Failed to invoke desktop launcher subprocess: {exc}"

        deadline = time.monotonic() + timeout_seconds
        status: tuple[bool, str] | None = None
        while True:
            status = _read_startup_status(status_file)
            if status is not None:
                break

            rc = proc.poll()
            if rc is not None:
                status = _read_startup_status(status_file)
                if status is not None:
                    break
                return (
                    False,
                    f"Desktop launcher exited with code {rc} before reporting startup status.",
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = _read_startup_status(status_file)
                break
            time.sleep(min(_STATUS_POLL_INTERVAL_SECONDS, remaining))

        if status is None:
            _terminate_helper(proc)
            return (
                False,
                f"Desktop launcher timed out after {timeout_seconds:.1f}s waiting for startup status.",
            )

        ok, msg = status
        if not ok:
            _terminate_helper(proc)
            return False, msg

        if wait_for_exit:
            try:
                proc.wait()
            except OSError as wait_exc:
                _log.debug("Error waiting on desktop launcher helper: %s", wait_exc)
        elif proc.poll() is None:
            _DETACHED_HELPERS.append(proc)

        return True, msg
    finally:
        shutil.rmtree(status_dir, ignore_errors=True)
