"""HUGUR Studio Desktop Application Native Launcher.

Ensures the local loopback bridge server (127.0.0.1:8765) is running,
and launches HUGUR Studio in a native frameless app window via Microsoft Edge
or Chrome App Mode, falling back seamlessly to default browser.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Tuple

# Signed release slots reject unlisted bytecode files on later verification.
sys.dont_write_bytecode = True

# Ensure search paths include research and repo/install root
_CURR_DIR = Path(__file__).resolve().parent
_INSTALL_ROOT = _CURR_DIR.parent
if str(_CURR_DIR) not in sys.path:
    sys.path.insert(0, str(_CURR_DIR))
if str(_INSTALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_INSTALL_ROOT))

try:
    from research.subprocess_win32 import no_window_kwargs
except ImportError:
    from subprocess_win32 import no_window_kwargs  # type: ignore[no-redef]

# Guard against None stdio when running under pythonw.exe on Windows
if sys.stdout is None:
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
if sys.stderr is None:
    try:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass

# Apply pending update if staged before launching app
try:
    try:
        from desktop.apply_pending_update import (
            _read_legacy_version,
            check_and_apply_pending,
            get_pai_install_dir,
            prune_old_releases,
            resolve_active_release_dir,
            rollback_release,
        )
    except ImportError:
        try:
            from apply_pending_update import (
                _read_legacy_version,
                check_and_apply_pending,
                get_pai_install_dir,
                prune_old_releases,
                resolve_active_release_dir,
                rollback_release,
            )
        except ImportError:
            from research.apply_pending_update import (
                _read_legacy_version,
                check_and_apply_pending,
                get_pai_install_dir,
                prune_old_releases,
                resolve_active_release_dir,
                rollback_release,
            )
    check_and_apply_pending()
except Exception:
    _read_legacy_version = None  # type: ignore[assignment]
    get_pai_install_dir = None  # type: ignore[assignment]
    prune_old_releases = None  # type: ignore[assignment]
    resolve_active_release_dir = None  # type: ignore[assignment]
    rollback_release = None  # type: ignore[assignment]

BRIDGE_URL = "http://127.0.0.1:8765"


def _resolve_install_dir(pai_dir: Optional[Path] = None) -> Path:
    if pai_dir is not None:
        return pai_dir
    if callable(get_pai_install_dir):
        return get_pai_install_dir()
    return _INSTALL_ROOT


def resolve_bridge_script(pai_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolve bridge_server.py from releases/current.json first, falling back to legacy flat installs."""
    root = _resolve_install_dir(pai_dir)
    if callable(resolve_active_release_dir):
        rel_dir = resolve_active_release_dir(root)
        if rel_dir is not None:
            for cand in (
                rel_dir / "bridge_server.py",
                rel_dir / "desktop" / "bridge_server.py",
            ):
                if cand.is_file():
                    return cand

    for cand in (
        root / "desktop" / "bridge_server.py",
        root / "bridge_server.py",
        _CURR_DIR / "bridge_server.py",
        _INSTALL_ROOT / "desktop" / "bridge_server.py",
    ):
        if cand.is_file():
            return cand
    return None


def resolve_ui_dir(pai_dir: Optional[Path] = None) -> Path:
    """Resolve UI assets directory from releases/current.json first, falling back to legacy flat installs."""
    root = _resolve_install_dir(pai_dir)
    if callable(resolve_active_release_dir):
        rel_dir = resolve_active_release_dir(root)
        if rel_dir is not None:
            for cand in (rel_dir / "ui", rel_dir / "desktop" / "ui", rel_dir):
                if cand.is_dir() and (cand / "index.html").is_file():
                    return cand

    for cand in (
        root / "ui",
        root / "desktop" / "ui",
        _CURR_DIR / "ui",
        root,
        _CURR_DIR,
    ):
        if cand.is_dir() and (cand / "index.html").is_file():
            return cand
    return _CURR_DIR / "ui" if (_CURR_DIR / "ui").is_dir() else _CURR_DIR


def resolve_active_version(pai_dir: Optional[Path] = None) -> str:
    """Resolve active version from releases/current.json first, falling back to legacy VERSION files."""
    root = _resolve_install_dir(pai_dir)
    if callable(resolve_active_release_dir):
        rel_dir = resolve_active_release_dir(root)
        if rel_dir is not None:
            return rel_dir.name

    if callable(_read_legacy_version):
        for base in (root, _CURR_DIR, _INSTALL_ROOT):
            v = _read_legacy_version(base)
            if v:
                return v
    else:
        for cand in (
            root / "ui" / "VERSION",
            root / "VERSION",
            _CURR_DIR / "ui" / "VERSION",
            _INSTALL_ROOT / "VERSION",
        ):
            if cand.is_file():
                try:
                    v = cand.read_text(encoding="utf-8").strip()
                    if v:
                        return v
                except Exception:
                    pass
    return ""


def _load_bridge_module_from_script(
    script_path: Path, release_dir: Optional[Path] = None
):
    """Load bridge_server.py from a specific release slot path."""
    import importlib.util

    for extra_path in (
        script_path.parent,
        release_dir,
        (release_dir / "research") if release_dir else None,
    ):
        if extra_path is not None and extra_path.is_dir():
            s = str(extra_path)
            if s not in sys.path:
                sys.path.insert(0, s)

    mod_name = f"hugur_bridge_slot_{abs(hash(str(script_path.resolve())))}"
    spec = importlib.util.spec_from_file_location(mod_name, str(script_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def kill_stale_port_8765() -> None:
    """Terminates any process holding port 8765 so new bridge server can bind cleanly (100% silent, no terminal)."""
    if sys.platform == "win32":
        try:
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "tcp"],
                **no_window_kwargs({"text": True}),
            )
            pids = set()
            for line in out.splitlines():
                parts = line.strip().split()
                if len(parts) >= 5 and ":8765" in parts[1] and parts[3] == "LISTENING":
                    try:
                        pid = int(parts[4])
                        if pid > 0 and pid != os.getpid():
                            pids.add(pid)
                    except ValueError:
                        pass
            for pid in pids:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    **no_window_kwargs({"capture_output": True}),
                )
            time.sleep(0.3)
        except Exception:
            pass


def is_bridge_server_running(timeout: float = 0.8) -> bool:
    """Check if PAI desktop bridge server is responding on 127.0.0.1:8765 and running >= 1.3.0."""
    try:
        req = urllib.request.Request(
            f"{BRIDGE_URL}/api/status",
            headers={"User-Agent": "HUGUR-Launcher/1.5"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            import json

            data = json.loads(resp.read().decode("utf-8"))
            if data.get("version", "1.0.0") < "1.3.0":
                return False

        # Verify update endpoints are alive
        req_up = urllib.request.Request(
            f"{BRIDGE_URL}/api/update/status",
            headers={"User-Agent": "HUGUR-Launcher/1.5"},
        )
        with urllib.request.urlopen(req_up, timeout=timeout) as resp_up:
            return resp_up.status == 200
    except Exception:
        return False


def _start_bridge_once(
    pai_dir: Path,
) -> Tuple[bool, Optional[ThreadingHTTPServer], int, str]:
    """Attempt to start the bridge server from the active release slot (or legacy fallback)."""
    active_rel = (
        resolve_active_release_dir(pai_dir)
        if callable(resolve_active_release_dir)
        else None
    )
    if active_rel is not None:
        os.environ["PAI_ACTIVE_RELEASE_DIR"] = str(active_rel)
        script_path = None
        for cand in (
            active_rel / "bridge_server.py",
            active_rel / "desktop" / "bridge_server.py",
        ):
            if cand.is_file():
                script_path = cand
                break
        if script_path is None:
            raise FileNotFoundError(
                f"Active release slot {active_rel} is missing bridge_server.py"
            )
        bridge_mod = _load_bridge_module_from_script(
            script_path, release_dir=active_rel
        )
        host = getattr(bridge_mod, "HOST")
        handler = getattr(bridge_mod, "PAIBridgeHandler")
        token = getattr(bridge_mod, "PAI_BRIDGE_TOKEN", "")
    else:
        os.environ.pop("PAI_ACTIVE_RELEASE_DIR", None)
        try:
            from desktop.bridge_server import HOST as host
            from desktop.bridge_server import PAI_BRIDGE_TOKEN as token
            from desktop.bridge_server import PAIBridgeHandler as handler
        except ImportError:
            from bridge_server import HOST as host
            from bridge_server import PAI_BRIDGE_TOKEN as token
            from bridge_server import PAIBridgeHandler as handler

    server = ThreadingHTTPServer((host, 0), handler)
    bound_port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    time.sleep(0.2)
    return True, server, bound_port, token


def start_bridge_server(
    pai_dir: Optional[Path] = None,
) -> Tuple[bool, Optional[ThreadingHTTPServer], int, str]:
    """Start bridge server from active release slot with automatic rollback on failed boot."""
    root = _resolve_install_dir(pai_dir)
    os.environ.setdefault("PAI_APP_PID", str(os.getpid()))

    for attempt in range(2):
        try:
            ok, server, bound_port, token = _start_bridge_once(root)
            if ok:
                if callable(prune_old_releases):
                    try:
                        prune_old_releases(root)
                    except Exception:
                        pass
                return True, server, bound_port, token
        except Exception as exc:
            print(
                f"[WARN] Failed to start ephemeral bridge (attempt {attempt + 1}): {exc}",
                file=sys.stderr,
            )
            if attempt == 0 and callable(rollback_release):
                reverted = rollback_release(root)
                if reverted:
                    print(
                        f"[ROLLBACK] Retrying bridge boot from previous release v{reverted}...",
                        file=sys.stderr,
                    )
                    continue
            break

    return False, None, 8765, ""


def find_native_desktop_executable() -> Optional[str]:
    """Find native HUGUR Studio Tauri release binary (preferring hugur-desktop.exe, fallback pai-desktop.exe)."""
    cand_paths = [
        _CURR_DIR / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
        _INSTALL_ROOT
        / "desktop"
        / "src-tauri"
        / "target"
        / "release"
        / "hugur-desktop.exe",
        _CURR_DIR / "hugur-desktop.exe",
        _INSTALL_ROOT / "hugur-desktop.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs"
        / "HUGUR"
        / "hugur-desktop.exe",
        _CURR_DIR / "src-tauri" / "target" / "release" / "pai-desktop.exe",
        _INSTALL_ROOT
        / "desktop"
        / "src-tauri"
        / "target"
        / "release"
        / "pai-desktop.exe",
        _CURR_DIR / "pai-desktop.exe",
        _INSTALL_ROOT / "pai-desktop.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Programs"
        / "PAI"
        / "pai-desktop.exe",
    ]
    for p in cand_paths:
        if p.is_file() and p.stat().st_size > 0:
            return str(p.resolve())
    return None


def find_browser_app_executable() -> Optional[str]:
    """Find Google Chrome, Microsoft Edge, or Brave executable for standalone App Mode."""
    # Check standard Windows directories (Chrome preferred for standalone PWA isolation)
    std_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    ]
    for p in std_paths:
        if os.path.isfile(p):
            return p

    for candidate in (
        "chrome",
        "chrome.exe",
        "msedge",
        "msedge.exe",
        "brave",
        "brave.exe",
    ):
        found = shutil.which(candidate)
        if found:
            return found

    return None


def launch_desktop_app(wait_for_exit: bool = False) -> Tuple[bool, str]:
    """Launch HUGUR Studio exclusively in native desktop application mode."""
    ok_server, server_instance, actual_port, token = start_bridge_server()
    if not ok_server:
        return False, "Could not start local desktop bridge server."

    bridge_url = f"http://127.0.0.1:{actual_port}"
    app_url = f"{bridge_url}/#token={token}" if token else bridge_url

    flags = 0
    if sys.platform == "win32":
        flags = 0x00000200  # CREATE_NEW_PROCESS_GROUP

    # 1. Prefer True Native Tauri Desktop Executable
    native_exe = find_native_desktop_executable()
    if native_exe:
        try:
            proc = subprocess.Popen([native_exe], creationflags=flags)
            msg = f"HUGUR Studio Desktop opened in native application mode ({os.path.basename(native_exe)})."
            if wait_for_exit:
                if proc is not None and proc.poll() is None:
                    try:
                        proc.wait()
                    except Exception:
                        pass
                    if server_instance is not None:
                        try:
                            server_instance.shutdown()
                            server_instance.server_close()
                        except Exception:
                            pass
                elif server_instance is not None:
                    try:
                        while True:
                            time.sleep(1)
                    except KeyboardInterrupt:
                        server_instance.shutdown()
                        server_instance.server_close()
            return True, msg
        except Exception:
            pass

    # 2. Fallback to Browser App Mode (Edge or Chrome)
    browser_exe = find_browser_app_executable()
    if not browser_exe:
        return (
            False,
            "Neither Google Chrome nor Microsoft Edge was found to launch HUGUR Studio in App Mode.",
        )

    bname = os.path.basename(browser_exe).lower()
    profile_name = "chrome_app_profile" if "chrome" in bname else "edge_app_profile"
    profile_dir = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "HUGUR" / profile_name
    )
    profile_dir.mkdir(parents=True, exist_ok=True)

    # Standalone Application Window arguments (No browser tabs, no URL bar, no browser controls)
    app_args = [
        browser_exe,
        f"--app={app_url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=1280,840",
        "--window-position=center",
        "--app-id=HUGUR_Studio_Desktop",
        "--class=HUGURStudio",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-default-apps",
        "--disable-background-mode",
        "--enable-features=OverlayScrollbar",
        "--disable-features=Translate,OptimizationHints",
        "--disable-save-password-bubble",
        "--disable-blink-features=AutomationControlled",
    ]

    flags = 0
    if sys.platform == "win32":
        flags = 0x00000200  # CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(app_args, creationflags=flags)
        msg = f"HUGUR Studio Desktop opened in native standalone app mode ({os.path.basename(browser_exe)})."
    except Exception as exc:
        return False, f"Failed to launch standalone app: {exc}"

    if wait_for_exit:
        if proc is not None and proc.poll() is None:
            try:
                proc.wait()
            except Exception:
                pass
            if server_instance is not None:
                try:
                    server_instance.shutdown()
                    server_instance.server_close()
                except Exception:
                    pass
        elif server_instance is not None:
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                server_instance.shutdown()
                server_instance.server_close()

    return True, msg


if __name__ == "__main__":
    ok, msg = launch_desktop_app(wait_for_exit=True)
    if not ok:
        print(f"Error: {msg}", file=sys.stderr)
        sys.exit(1)
