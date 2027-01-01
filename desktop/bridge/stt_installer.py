"""Explicit, single-flight installer for the isolated offline dictation runtime."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import venv
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_PACKAGE = "faster-whisper==1.2.1"
_LOCK = threading.Lock()
_STATE: dict[str, str] = {"status": "idle", "message": ""}


def _venv_dir() -> Path:
    config_dir = os.environ.get("PAI_CONFIG_DIR", "").strip()
    root = Path(config_dir) if config_dir else Path.home() / ".pai"
    return root / "stt_venv"


def _venv_python() -> Path:
    root = _venv_dir()
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed_python() -> Path | None:
    candidate = _venv_python()
    return (
        candidate
        if candidate.is_file() and (_venv_dir() / "hugur_stt_ready").is_file()
        else None
    )


def install_status() -> dict[str, str]:
    with _LOCK:
        state = dict(_STATE)
    if state["status"] != "installing" and installed_python() is not None:
        state["status"] = "ready"
    return state


def _run_install() -> None:
    try:
        root = _venv_dir()
        with _LOCK:
            _STATE.update(
                status="installing", message="Creating isolated Python runtime..."
            )
        if not _venv_python().is_file():
            venv.EnvBuilder(with_pip=True).create(root)
        with _LOCK:
            _STATE.update(
                status="installing", message="Installing pinned dictation package..."
            )
        proc = subprocess.run(
            [
                str(_venv_python()),
                "-I",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--only-binary=:all:",
                _PACKAGE,
            ],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                "Package install failed. Check network access and Python compatibility."
            )
        probe = subprocess.run(
            [str(_venv_python()), "-I", "-c", "import faster_whisper"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if probe.returncode != 0:
            raise RuntimeError("Installed package could not start on this computer.")
        (root / "hugur_stt_ready").write_text(_PACKAGE, encoding="utf-8")
        with _LOCK:
            _STATE.update(
                status="ready",
                message="Offline dictation runtime installed. A locally cached Whisper model is also required.",
            )
    except (
        OSError,
        RuntimeError,
        subprocess.TimeoutExpired,
        subprocess.CalledProcessError,
    ) as exc:
        with _LOCK:
            _STATE.update(status="failed", message=str(exc)[:180])
    except Exception:
        with _LOCK:
            _STATE.update(
                status="failed",
                message="Dictation installer failed unexpectedly. Check the local Python runtime.",
            )


def start_install() -> tuple[int, dict[str, Any]]:
    with _LOCK:
        if _STATE["status"] == "installing":
            return 409, {
                "success": False,
                "error": "Dictation installation is already running.",
            }
        if installed_python() is not None:
            return 200, {"success": True, "status": "ready"}
        _STATE.update(status="installing", message="Starting installer...")
        thread = threading.Thread(
            target=_run_install, name="hugur_stt_install", daemon=True
        )
        thread.start()
    return 202, {"success": True, "status": "installing"}
