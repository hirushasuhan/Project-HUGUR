"""Explicit, single-flight installer for the isolated offline dictation runtime."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import venv
from pathlib import Path
from typing import Any

from research.subprocess_win32 import no_window_kwargs

sys.dont_write_bytecode = True

_PACKAGE = "faster-whisper==1.2.1"
_LOCK = threading.Lock()
_STATE: dict[str, str] = {"status": "idle", "message": ""}
_PIP_LINE_RE = re.compile(
    r"^(Collecting|Downloading|Using cached|Installing collected packages|Successfully installed|ERROR:|WARNING:)\s*(.*)$"
)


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
    if (
        state["status"] not in ("installing", "failed")
        and installed_python() is not None
    ):
        state["status"] = "ready"
    return state


def _summarize_pip_line(line: str) -> str | None:
    clean = " ".join(str(line or "").split()).strip()
    if not clean:
        return None
    m = _PIP_LINE_RE.match(clean)
    if not m:
        return None
    verb, rest = m.group(1), m.group(2)
    short = f"{verb} {rest}".strip() if rest else verb
    return short[:160]


def _set_state(status: str, message: str) -> None:
    with _LOCK:
        _STATE.update(status=status, message=message[:180])


def _run_install() -> None:
    try:
        root = _venv_dir()
        _set_state("installing", "Creating isolated Python runtime...")
        if not _venv_python().is_file():
            venv.EnvBuilder(with_pip=False).create(root)
            _set_state("installing", "Bootstrapping pip (hidden background task)...")
            ensure_proc = subprocess.run(
                [str(_venv_python()), "-I", "-m", "ensurepip", "--upgrade"],
                check=False,
                **no_window_kwargs(
                    {
                        "capture_output": True,
                        "text": True,
                        "timeout": 180,
                    }
                ),
            )
            if ensure_proc.returncode != 0:
                raise RuntimeError(
                    "Could not bootstrap pip inside the isolated dictation runtime."
                )
        _set_state("installing", f"Downloading {_PACKAGE}...")
        pip_cmd = [
            str(_venv_python()),
            "-I",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--progress-bar",
            "off",
            "--only-binary=:all:",
            _PACKAGE,
        ]
        pip_proc = subprocess.Popen(
            pip_cmd,
            **no_window_kwargs(
                {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "bufsize": 1,
                }
            ),
        )
        last_error = ""
        if pip_proc.stdout is not None:
            for raw_line in pip_proc.stdout:
                summary = _summarize_pip_line(raw_line)
                if not summary:
                    continue
                if summary.startswith("ERROR:"):
                    last_error = summary
                _set_state("installing", summary)
        try:
            rc = pip_proc.wait(timeout=600)
        except subprocess.TimeoutExpired:
            pip_proc.kill()
            pip_proc.wait(timeout=10)
            raise
        if rc != 0:
            detail = f" ({last_error})" if last_error else ""
            raise RuntimeError(
                f"Package install failed{detail}. Check network access and Python compatibility."
            )
        _set_state("installing", "Verifying faster-whisper runtime...")
        probe = subprocess.run(
            [str(_venv_python()), "-I", "-c", "import faster_whisper"],
            check=False,
            **no_window_kwargs(
                {
                    "capture_output": True,
                    "timeout": 60,
                }
            ),
        )
        if probe.returncode != 0:
            raise RuntimeError("Installed package could not start on this computer.")
        (root / "hugur_stt_ready").write_text(_PACKAGE, encoding="utf-8")
        _set_state(
            "ready",
            "Offline dictation runtime installed. A locally cached Whisper model is also required.",
        )
    except (
        OSError,
        RuntimeError,
        subprocess.TimeoutExpired,
        subprocess.CalledProcessError,
    ) as exc:
        _set_state("failed", str(exc)[:180])
    except Exception:
        _set_state(
            "failed",
            "Dictation installer failed unexpectedly. Check the local Python runtime.",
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
