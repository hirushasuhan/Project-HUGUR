"""Cross-platform OS adapter layer for HUGUR Studio desktop operations.

Encapsulates OS-specific behavior across Windows (win32) and Linux (linux):
  1. Normalized platform identifiers and default storage roots.
  2. Native folder picker dialogs with structured cancellation vs. unavailability.
  3. Loopback port release polling and ADR-014-compliant Ollama teardown for
     model storage directory switching.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Tuple


def no_window_kwargs(kwargs: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Lazily delegate to ``research.subprocess_win32.no_window_kwargs``.

    Deferred import keeps cold startup of ``desktop.bridge_server`` free of
    eager ``research.*`` imports.
    """
    try:
        from research.subprocess_win32 import no_window_kwargs as _no_window_kwargs
    except ImportError:
        from subprocess_win32 import no_window_kwargs as _no_window_kwargs  # type: ignore[no-redef]

    return _no_window_kwargs(kwargs)


_log = logging.getLogger("hugur.platform_ops")

_LINUX_DIALOG_DIRS: Tuple[str, ...] = ("/usr/bin", "/usr/local/bin", "/bin")


@dataclass(frozen=True)
class FolderDialogResult:
    """Structured result for native OS folder picker dialogs."""

    path: Optional[str] = None
    cancelled: bool = False
    unavailable: bool = False
    error_code: Optional[str] = None
    message: Optional[str] = None


def get_platform_os(platform_name: Optional[str] = None) -> str:
    """Return normalized OS identifier: 'windows', 'linux', 'darwin', or 'unknown'."""
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    if plat == "win32":
        return "windows"
    if plat.startswith("linux"):
        return "linux"
    if plat == "darwin":
        return "darwin"
    return "unknown"


def get_default_storage_root(platform_name: Optional[str] = None) -> str:
    """Return default system storage root ('C:\\\\' on Windows, '/' on Linux/POSIX)."""
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    if plat == "win32":
        return "C:\\"
    return "/"


def has_linux_display(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when a Linux graphical session (X11 or Wayland) is available."""
    source = env if env is not None else os.environ
    return bool(
        (source.get("DISPLAY") or "").strip()
        or (source.get("WAYLAND_DISPLAY") or "").strip()
    )


def _resolve_linux_dialog_binary(name: str) -> Optional[str]:
    """Resolve a Linux desktop dialog helper strictly from pinned system directories."""
    clean = Path(name).name
    if not clean or clean != name:
        return None
    for base in _LINUX_DIALOG_DIRS:
        cand = Path(base) / clean
        try:
            if cand.is_file() and os.access(str(cand), os.X_OK):
                return str(cand)
        except OSError:
            continue
    return None


def _run_tkinter_folder_dialog(
    title: str,
    initial_path: str = "",
    *,
    is_windows: bool = False,
) -> FolderDialogResult:
    """Run tkinter askdirectory in an isolated helper process.

    Exit codes from child script:
      0 -> directory selected and written to temp file
      2 -> user cancelled dialog
      3 -> tkinter or display unavailable
    """
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
            tmp_path = tmp.name

        py_code = (
            "import sys, os\n"
            "try:\n"
            "    import tkinter as tk, tkinter.filedialog as fd\n"
            "    r = tk.Tk()\n"
            "    r.withdraw()\n"
            "    try:\n"
            "        r.attributes('-topmost', True)\n"
            "    except Exception:\n"
            "        pass\n"
            "    t = sys.argv[1] if len(sys.argv) > 1 else 'Select Folder'\n"
            "    out_path = sys.argv[2] if len(sys.argv) > 2 else ''\n"
            "    init_dir = sys.argv[3] if len(sys.argv) > 3 and os.path.isdir(sys.argv[3]) else None\n"
            "    p = fd.askdirectory(title=t, initialdir=init_dir, parent=r)\n"
            "    r.destroy()\n"
            "    if p and os.path.isdir(p) and out_path:\n"
            "        with open(out_path, 'w', encoding='utf-8') as f:\n"
            "            f.write(os.path.normpath(p))\n"
            "        sys.exit(0)\n"
            "    sys.exit(2)\n"
            "except Exception:\n"
            "    sys.exit(3)\n"
        )
        bin_to_run = sys.executable
        if is_windows:
            python_dir = os.path.dirname(sys.executable)
            pythonw_bin = os.path.join(python_dir, "pythonw.exe")
            bin_to_run = pythonw_bin if os.path.exists(pythonw_bin) else sys.executable

        cmd = [bin_to_run, "-c", py_code, title, tmp_path]
        if initial_path and os.path.isdir(initial_path):
            cmd.append(initial_path)

        run_kwargs: dict[str, Any] = {
            "capture_output": True,
            "timeout": 180.0,
        }
        if is_windows:
            run_kwargs = no_window_kwargs(run_kwargs)

        proc = subprocess.run(cmd, **run_kwargs)

        selected_path = ""
        if os.path.exists(tmp_path):
            try:
                with open(tmp_path, "r", encoding="utf-8") as f:
                    selected_path = f.read().strip()
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        if proc.returncode == 0 and selected_path and os.path.isdir(selected_path):
            return FolderDialogResult(path=os.path.normpath(selected_path))
        if proc.returncode == 2 or (proc.returncode == 0 and not selected_path):
            return FolderDialogResult(cancelled=True)
    except Exception:
        _log.debug("tkinter folder dialog failed", exc_info=True)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return FolderDialogResult(
        cancelled=False,
        unavailable=True,
        error_code="dialog_unavailable",
        message="Native folder picker is unavailable on this host. Please enter the folder path manually.",
    )


def _open_windows_folder_dialog(
    title: str,
    initial_path: str = "",
    picker_exe_resolver: Optional[Callable[[], Optional[str]]] = None,
) -> FolderDialogResult:
    """Open native Windows folder picker (Win32 IFileOpenDialog -> PowerShell -> tkinter)."""
    # 1. Primary: Native Modern Windows Explorer Dialog (IFileOpenDialog with FOS_PICKFOLDERS)
    try:
        picker_exe = picker_exe_resolver() if picker_exe_resolver else None
        if picker_exe and os.path.isfile(picker_exe):
            temp_dir = tempfile.gettempdir()
            out_txt = os.path.join(
                temp_dir, f"pai_picked_{os.getpid()}_{int(time.time() * 1000)}.txt"
            )
            cmd = [picker_exe, title, out_txt]
            if initial_path and os.path.isdir(initial_path):
                cmd.append(initial_path)
            proc = subprocess.run(
                cmd,
                **no_window_kwargs(
                    {
                        "capture_output": True,
                        "timeout": 300.0,
                    }
                ),
            )
            if proc.returncode == 0:
                if os.path.isfile(out_txt):
                    with open(out_txt, "r", encoding="utf-8") as f:
                        selected_path = f.read().strip()
                    try:
                        os.remove(out_txt)
                    except OSError:
                        pass
                    if selected_path and os.path.isdir(selected_path):
                        return FolderDialogResult(path=os.path.normpath(selected_path))
            elif proc.returncode == 2:
                try:
                    if os.path.isfile(out_txt):
                        os.remove(out_txt)
                except OSError:
                    pass
                return FolderDialogResult(cancelled=True)
    except Exception:
        _log.debug("Win32 folder picker failed", exc_info=True)

    # 2. Secondary Fallback: PowerShell FolderBrowserDialog
    try:
        temp_dir = tempfile.gettempdir()
        out_txt = os.path.join(
            temp_dir, f"pai_picked_ps_{os.getpid()}_{int(time.time() * 1000)}.txt"
        )
        ps1_file = os.path.join(
            temp_dir, f"pai_picker_{os.getpid()}_{int(time.time() * 1000)}.ps1"
        )
        ps_code = """param([string]$dlgTitle, [string]$targetOut, [string]$initPath)
Add-Type -AssemblyName System.Windows.Forms
$top = New-Object System.Windows.Forms.Form
$top.TopMost = $true
$top.WindowState = [System.Windows.Forms.FormWindowState]::Minimized
$top.Show()
$top.Activate()
$f = New-Object System.Windows.Forms.FolderBrowserDialog
$f.Description = if ($dlgTitle) { $dlgTitle } else { "Select Folder" }
$f.ShowNewFolderButton = $true
if ($initPath -and [System.IO.Directory]::Exists($initPath)) {
    $f.SelectedPath = $initPath
}
$res = $f.ShowDialog($top)
$top.Dispose()
if ($res -eq [System.Windows.Forms.DialogResult]::OK -and $f.SelectedPath) {
    [System.IO.File]::WriteAllText($targetOut, $f.SelectedPath, [System.Text.Encoding]::UTF8)
    exit 0
} else {
    exit 2
}
"""
        with open(ps1_file, "w", encoding="utf-8") as f:
            f.write(ps_code)

        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            ps1_file,
            title,
            out_txt,
        ]
        if initial_path and os.path.isdir(initial_path):
            cmd.append(initial_path)

        ps_proc = subprocess.run(
            cmd,
            **no_window_kwargs(
                {
                    "capture_output": True,
                    "timeout": 180.0,
                }
            ),
        )
        try:
            os.remove(ps1_file)
        except OSError:
            pass

        if ps_proc.returncode == 0 and os.path.isfile(out_txt):
            with open(out_txt, "r", encoding="utf-8") as f:
                selected_path = f.read().strip()
            try:
                os.remove(out_txt)
            except OSError:
                pass
            if selected_path and os.path.isdir(selected_path):
                return FolderDialogResult(path=os.path.normpath(selected_path))
        elif ps_proc.returncode == 2:
            try:
                if os.path.isfile(out_txt):
                    os.remove(out_txt)
            except OSError:
                pass
            return FolderDialogResult(cancelled=True)
    except Exception:
        _log.debug("PowerShell folder picker failed", exc_info=True)

    # 3. Tertiary Fallback: Tkinter
    return _run_tkinter_folder_dialog(title, initial_path, is_windows=True)


def _open_linux_folder_dialog(
    title: str,
    initial_path: str = "",
    env: Optional[Mapping[str, str]] = None,
) -> FolderDialogResult:
    """Open native Linux folder picker (zenity -> kdialog -> tkinter) when a display is present."""
    if not has_linux_display(env):
        return FolderDialogResult(
            cancelled=False,
            unavailable=True,
            error_code="dialog_unavailable",
            message="No graphical display detected (DISPLAY/WAYLAND_DISPLAY unset). Enter the folder path manually.",
        )

    # 1. Primary: zenity (GNOME / GTK)
    zenity_bin = _resolve_linux_dialog_binary("zenity")
    if zenity_bin:
        try:
            cmd = [zenity_bin, "--file-selection", "--directory", f"--title={title}"]
            if initial_path and os.path.isdir(initial_path):
                init_norm = initial_path.rstrip("/") + "/"
                cmd.append(f"--filename={init_norm}")
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300.0,
            )
            if proc.returncode == 0:
                selected = (proc.stdout or "").strip()
                if selected and os.path.isdir(selected):
                    return FolderDialogResult(path=os.path.normpath(selected))
                return FolderDialogResult(cancelled=True)
            if proc.returncode == 1:
                return FolderDialogResult(cancelled=True)
        except Exception:
            _log.debug("zenity folder dialog failed", exc_info=True)

    # 2. Secondary: kdialog (KDE / Qt)
    kdialog_bin = _resolve_linux_dialog_binary("kdialog")
    if kdialog_bin:
        try:
            start_dir = (
                initial_path
                if (initial_path and os.path.isdir(initial_path))
                else str(Path.home())
            )
            cmd = [kdialog_bin, "--getexistingdirectory", start_dir, "--title", title]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300.0,
            )
            if proc.returncode == 0:
                selected = (proc.stdout or "").strip()
                if selected and os.path.isdir(selected):
                    return FolderDialogResult(path=os.path.normpath(selected))
                return FolderDialogResult(cancelled=True)
            if proc.returncode == 1:
                return FolderDialogResult(cancelled=True)
        except Exception:
            _log.debug("kdialog folder dialog failed", exc_info=True)

    # 3. Tertiary: tkinter fallback
    tk_res = _run_tkinter_folder_dialog(title, initial_path, is_windows=False)
    if tk_res.path or tk_res.cancelled:
        return tk_res

    return FolderDialogResult(
        cancelled=False,
        unavailable=True,
        error_code="dialog_unavailable",
        message="No supported Linux folder dialog backend (zenity, kdialog, or tkinter) is available. Please enter the folder path manually.",
    )


def open_native_folder_dialog(
    title: str = "Select Project Workspace Folder",
    initial_path: str = "",
    picker_exe_resolver: Optional[Callable[[], Optional[str]]] = None,
) -> FolderDialogResult:
    """Open OS-native folder picker dialog and return structured result."""
    if sys.platform == "win32":
        return _open_windows_folder_dialog(
            title=title,
            initial_path=initial_path,
            picker_exe_resolver=picker_exe_resolver,
        )
    if sys.platform.startswith("linux"):
        return _open_linux_folder_dialog(title=title, initial_path=initial_path)
    return FolderDialogResult(
        cancelled=False,
        unavailable=True,
        error_code="dialog_unavailable",
        message="Native folder picker is unavailable on this platform. Please enter the folder path manually.",
    )


def is_ollama_port_open(
    host: str = "127.0.0.1", port: int = 11434, timeout: float = 0.5
) -> bool:
    """Return True if TCP loopback port is currently accepting connections."""
    if str(host).strip().lower() not in ("127.0.0.1", "::1", "localhost"):
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_port_release(
    host: str = "127.0.0.1",
    port: int = 11434,
    timeout: float = 5.0,
    poll_interval: float = 0.15,
) -> bool:
    """Wait up to `timeout` seconds for loopback port to stop accepting connections."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if not is_ollama_port_open(
            host=host, port=port, timeout=min(0.4, max(0.1, poll_interval))
        ):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)


def stop_ollama_for_storage_switch(
    service_mgr: Any,
    new_models_path: str,
    *,
    host: str = "127.0.0.1",
    port: int = 11434,
    port_release_timeout: float = 5.0,
) -> Tuple[bool, str]:
    """Stop Ollama cleanly before respawning with a new OLLAMA_MODELS path.

    Preserves ADR-014 process ownership rules on Linux: only HUGUR-managed
    daemons are stopped. When an external unmanaged daemon (e.g. root-owned
    systemd ollama.service) holds 127.0.0.1:11434, refuses to kill it and
    returns actionable restart instructions.
    """
    has_managed_child = bool(
        service_mgr is not None
        and (
            getattr(service_mgr, "child_pid", None) is not None
            or getattr(service_mgr, "child_process", None) is not None
        )
    )

    if sys.platform == "win32":
        if has_managed_child:
            try:
                service_mgr.stop_service()
            except Exception:
                _log.debug("Managed Ollama stop_service failed on win32", exc_info=True)
        if is_ollama_port_open(host=host, port=port):
            try:
                subprocess.run(
                    ["taskkill", "/F", "/IM", "ollama.exe"],
                    **no_window_kwargs(
                        {
                            "capture_output": True,
                            "timeout": 3.0,
                        }
                    ),
                )
            except Exception:
                _log.debug("taskkill ollama.exe failed on win32", exc_info=True)
        if wait_for_port_release(host=host, port=port, timeout=port_release_timeout):
            return True, "Stopped Ollama daemon for storage switch."
        return (
            False,
            f"Ollama on {host}:{port} did not release its port within {port_release_timeout:.0f}s. "
            f"Restart Ollama with OLLAMA_MODELS={new_models_path}.",
        )

    if not has_managed_child:
        return (
            False,
            f"Ollama on {host}:{port} is managed by an external service (such as systemd) that HUGUR cannot stop. "
            f"To use '{new_models_path}', set Environment=\"OLLAMA_MODELS={new_models_path}\" in your Ollama service "
            "(for example via `sudo systemctl edit ollama`) and run `sudo systemctl restart ollama`.",
        )

    try:
        service_mgr.stop_service()
    except Exception as exc:
        _log.warning("Failed to stop HUGUR-managed Ollama daemon: %s", exc)
        return (
            False,
            f"Failed to stop HUGUR-managed Ollama daemon ({exc}). "
            f"Restart Ollama manually with OLLAMA_MODELS={new_models_path}.",
        )

    if wait_for_port_release(host=host, port=port, timeout=port_release_timeout):
        return True, "Stopped HUGUR-managed Ollama daemon."

    return (
        False,
        f"Port {host}:{port} remained busy after stopping HUGUR-managed Ollama. "
        f"If an external systemd Ollama daemon is active, configure OLLAMA_MODELS={new_models_path} "
        "and run `sudo systemctl restart ollama`.",
    )
