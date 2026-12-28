"""Linux Freedesktop Portal, D-Bus Notifications, and Desktop Capability Integration.

Implements native Wayland / X11 / Flatpak desktop integration for HUGUR Studio on Linux:
- `org.freedesktop.portal.FileChooser` (`OpenFile` with `directory=True`) with automatic
  fallback chain: `zenity` -> `kdialog` -> `tkinter`.
- `org.freedesktop.Notifications` (`Notify`) with fallback to `notify-send`.
- Cached desktop environment, session type (Wayland / X11 / headless), portal availability,
  and StatusNotifierWatcher tray support detection.
- T53-safe binary resolution: rejects symlinks resolving outside root-owned system directories
  or world-writable executables.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import AbstractSet, Any, Dict, List, Optional, Sequence, Set, Tuple

_log = logging.getLogger("hugur.linux_portal")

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

_CAP_CACHE_LOCK = threading.Lock()
_CAP_CACHE: Optional[Dict[str, Any]] = None
_CAP_CACHE_TS: float = 0.0
_CAP_CACHE_TTL_SEC = 15.0


def invalidate_capability_cache() -> None:
    """Clears cached desktop/portal capability probes (useful in tests or session changes)."""
    global _CAP_CACHE, _CAP_CACHE_TS
    with _CAP_CACHE_LOCK:
        _CAP_CACHE = None
        _CAP_CACHE_TS = 0.0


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


def _resolve_trusted_linux_binary(
    name: str,
    search_dirs: Optional[Sequence[str]] = None,
    allowed_roots: Optional[Sequence[str]] = None,
    require_root_owner: bool = True,
) -> Optional[Path]:
    """Resolves a Linux system binary with T53-safe symlink verification.

    Follows standard distro symlinks (e.g., /usr/bin -> /bin or alternatives) ONLY if
    the final resolved target is a regular executable file inside `allowed_roots`,
    not world-writable, and owned by root (uid 0) when `require_root_owner=True`.
    Never searches caller-controlled PATH or CWD.
    """
    clean_name = Path(str(name or "")).name
    if (
        not clean_name
        or clean_name != str(name)
        or "/" in clean_name
        or "\\" in clean_name
    ):
        return None

    dirs = _TRUSTED_BIN_DIRS if search_dirs is None else search_dirs
    candidates = tuple(Path(base_dir) / clean_name for base_dir in dirs)
    return resolve_trusted_linux_binary_candidates(
        candidates,
        allowed_roots=allowed_roots,
        require_root_owner=require_root_owner,
    )


def _sanitize_text(text: str, max_len: int = 512) -> str:
    cleaned = "".join(
        ch for ch in str(text or "") if ord(ch) >= 32 or ch in ("\n", "\t")
    )
    return cleaned.strip()[:max_len]


def _escape_gvariant_string(text: str) -> str:
    """Escapes a Python string for safe single-quoted GVariant CLI arguments."""
    s = _sanitize_text(text, max_len=512).replace("\n", " ").replace("\r", " ")
    s = s.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{s}'"


def detect_session_type() -> str:
    """Detects active Linux display session type: 'wayland', 'x11', or 'headless'."""
    if not sys.platform.startswith("linux"):
        return (
            "win32"
            if sys.platform == "win32"
            else ("cocoa" if sys.platform == "darwin" else "unknown")
        )

    xdg_type = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if xdg_type == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if xdg_type == "x11" or os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


def detect_desktop_environment() -> str:
    """Detects active Linux desktop environment or window manager from standard XDG variables."""
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"

    raw = (
        os.environ.get("XDG_CURRENT_DESKTOP")
        or os.environ.get("XDG_SESSION_DESKTOP")
        or os.environ.get("DESKTOP_SESSION")
        or ""
    ).strip()
    if raw:
        # Normalize colon-separated values like "ubuntu:GNOME" -> "GNOME"
        parts = [p.strip() for p in raw.split(":") if p.strip()]
        preferred = parts[-1] if parts else raw
        return preferred[:64]

    session = detect_session_type()
    if session == "headless":
        return "Headless"
    return f"Linux ({session.upper()})"


def is_dbus_session_available() -> bool:
    """Returns True when a user D-Bus session bus address or socket appears available."""
    if not sys.platform.startswith("linux"):
        return False
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return True
    try:
        uid = os.getuid()
        bus_sock = Path(f"/run/user/{uid}/bus")
        return bus_sock.exists()
    except Exception:
        return False


def _dbus_name_has_owner_or_activatable(bus_name: str, timeout: float = 1.2) -> bool:
    """Checks whether a D-Bus service name is currently owned or activatable on the session bus."""
    if not is_dbus_session_available():
        return False
    gdbus = _resolve_trusted_linux_binary("gdbus")
    if gdbus is None:
        return False

    try:
        proc = subprocess.run(
            [
                str(gdbus),
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.NameHasOwner",
                bus_name,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0 and "(true,)" in proc.stdout.lower():
            return True
    except Exception:
        return False

    try:
        proc_act = subprocess.run(
            [
                str(gdbus),
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.ListActivatableNames",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc_act.returncode == 0 and f"'{bus_name}'" in proc_act.stdout:
            return True
    except Exception:
        pass
    return False


def _dbus_name_has_owner_strict(bus_name: str, timeout: float = 1.2) -> bool:
    """Checks strictly whether a D-Bus service name currently has an active owner."""
    if not is_dbus_session_available():
        return False
    gdbus = _resolve_trusted_linux_binary("gdbus")
    if gdbus is None:
        return False
    try:
        proc = subprocess.run(
            [
                str(gdbus),
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.NameHasOwner",
                bus_name,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode == 0 and "(true,)" in proc.stdout.lower()
    except Exception:
        return False


def _parse_gdbus_name_list(stdout: str) -> Set[str]:
    """Parses single-quoted bus names returned by gdbus ListNames/ListActivatableNames."""
    return set(re.findall(r"'([^']+)'", stdout or ""))


def _query_dbus_name_set(
    method: str, *, gdbus: Optional[Path] = None, timeout: float = 1.2
) -> Optional[Set[str]]:
    """Queries a session org.freedesktop.DBus name-listing method via trusted gdbus."""
    resolved_gdbus = _resolve_trusted_linux_binary("gdbus") if gdbus is None else gdbus
    if resolved_gdbus is None:
        return None
    try:
        proc = subprocess.run(
            [
                str(resolved_gdbus),
                "call",
                "--session",
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                method,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode == 0:
            return _parse_gdbus_name_list(proc.stdout)
    except Exception:
        return None
    return None


def _query_session_dbus_names(
    timeout: float = 1.2,
) -> Tuple[Optional[Set[str]], Optional[Set[str]]]:
    """Queries owned and (when needed) activatable session D-Bus names in at most 2 gdbus calls."""
    if not is_dbus_session_available():
        return None, None
    gdbus = _resolve_trusted_linux_binary("gdbus")
    if gdbus is None:
        return None, None

    owned = _query_dbus_name_set(
        "org.freedesktop.DBus.ListNames", gdbus=gdbus, timeout=timeout
    )
    if owned is None:
        return None, None

    if (
        "org.freedesktop.portal.Desktop" in owned
        and "org.freedesktop.Notifications" in owned
    ):
        return owned, set()

    activatable = _query_dbus_name_set(
        "org.freedesktop.DBus.ListActivatableNames", gdbus=gdbus, timeout=timeout
    )
    return owned, activatable


def is_portal_available(
    owned_names: Optional[AbstractSet[str]] = None,
    activatable_names: Optional[AbstractSet[str]] = None,
) -> bool:
    """Checks whether org.freedesktop.portal.Desktop is available on the session D-Bus."""
    if owned_names is not None or activatable_names is not None:
        return "org.freedesktop.portal.Desktop" in (
            owned_names or ()
        ) or "org.freedesktop.portal.Desktop" in (activatable_names or ())
    return _dbus_name_has_owner_or_activatable("org.freedesktop.portal.Desktop")


def is_notifications_available(
    owned_names: Optional[AbstractSet[str]] = None,
    activatable_names: Optional[AbstractSet[str]] = None,
    *,
    portal_ok: Optional[bool] = None,
    session_type: Optional[str] = None,
) -> Tuple[bool, str]:
    """Returns (available, backend_name) for Linux desktop notifications."""
    if not sys.platform.startswith("linux"):
        return (
            (True, "win32-toast") if sys.platform == "win32" else (False, "unavailable")
        )
    if owned_names is not None or activatable_names is not None:
        notif_dbus_ok = "org.freedesktop.Notifications" in (
            owned_names or ()
        ) or "org.freedesktop.Notifications" in (activatable_names or ())
    else:
        notif_dbus_ok = _dbus_name_has_owner_or_activatable(
            "org.freedesktop.Notifications"
        )
    if notif_dbus_ok:
        return True, "freedesktop-dbus"

    if portal_ok is not None:
        has_portal = bool(portal_ok)
    elif owned_names is not None or activatable_names is not None:
        has_portal = "org.freedesktop.portal.Desktop" in (
            owned_names or ()
        ) or "org.freedesktop.portal.Desktop" in (activatable_names or ())
    else:
        has_portal = _dbus_name_has_owner_or_activatable(
            "org.freedesktop.portal.Desktop"
        )
    if has_portal:
        return True, "xdg-portal"

    sess = detect_session_type() if session_type is None else session_type
    if _resolve_trusted_linux_binary("notify-send") is not None and sess != "headless":
        return True, "notify-send"
    return False, "unavailable"


def is_tray_supported(
    owned_names: Optional[AbstractSet[str]] = None,
    *,
    session_type: Optional[str] = None,
    desktop_environment: Optional[str] = None,
    dbus_available: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Checks whether the active Linux desktop session supports system tray (StatusNotifierWatcher)."""
    if sys.platform == "win32":
        return True, ""
    if sys.platform == "darwin":
        return True, ""

    session = detect_session_type() if session_type is None else session_type
    de = (
        detect_desktop_environment()
        if desktop_environment is None
        else desktop_environment
    )
    if session == "headless":
        return (
            False,
            "No graphical display session detected (headless Linux environment).",
        )

    if owned_names is not None:
        watcher_ok = "org.kde.StatusNotifierWatcher" in owned_names
    else:
        watcher_ok = _dbus_name_has_owner_strict("org.kde.StatusNotifierWatcher")
    if watcher_ok:
        return True, ""

    de_low = de.lower()
    if "gnome" in de_low:
        return (
            False,
            f"System tray is unavailable in {de}: StatusNotifierWatcher (AppIndicator extension) is not active.",
        )
    if any(
        wm in de_low
        for wm in (
            "sway",
            "hyprland",
            "i3",
            "bspwm",
            "dwm",
            "awesome",
            "river",
            "niri",
            "qtile",
        )
    ):
        return (
            False,
            f"System tray is unavailable in {de}: no StatusNotifierWatcher tray daemon (e.g. Waybar tray) is running.",
        )
    dbus_ok = is_dbus_session_available() if dbus_available is None else dbus_available
    if not dbus_ok:
        return (
            False,
            "Session D-Bus is unavailable; system tray integration cannot be registered.",
        )
    return (
        False,
        f"No StatusNotifierWatcher tray host detected in {de}; closing the window will exit cleanly.",
    )


def get_linux_desktop_capabilities(force_refresh: bool = False) -> Dict[str, Any]:
    """Returns cached Linux desktop capabilities for /api/system/capabilities."""
    global _CAP_CACHE, _CAP_CACHE_TS
    now = time.monotonic()
    with _CAP_CACHE_LOCK:
        if (
            not force_refresh
            and _CAP_CACHE is not None
            and (now - _CAP_CACHE_TS) < _CAP_CACHE_TTL_SEC
        ):
            return dict(_CAP_CACHE)

    session_type = detect_session_type()
    de = detect_desktop_environment()
    dbus_ok = is_dbus_session_available()

    if dbus_ok:
        owned_raw, activatable_raw = _query_session_dbus_names()
        owned_names: AbstractSet[str] = (
            owned_raw if owned_raw is not None else frozenset()
        )
        activatable_names: AbstractSet[str] = (
            activatable_raw if activatable_raw is not None else frozenset()
        )
    else:
        owned_names = frozenset()
        activatable_names = frozenset()

    portal_ok = (
        is_portal_available(
            owned_names=owned_names, activatable_names=activatable_names
        )
        if dbus_ok
        else False
    )
    notif_ok, notif_backend = is_notifications_available(
        owned_names=owned_names,
        activatable_names=activatable_names,
        portal_ok=portal_ok,
        session_type=session_type,
    )
    tray_ok, tray_reason = is_tray_supported(
        owned_names=owned_names,
        session_type=session_type,
        desktop_environment=de,
        dbus_available=dbus_ok,
    )

    if portal_ok:
        picker_backend = "xdg-portal"
    elif (
        _resolve_trusted_linux_binary("zenity") is not None
        and session_type != "headless"
    ):
        picker_backend = "zenity"
    elif (
        _resolve_trusted_linux_binary("kdialog") is not None
        and session_type != "headless"
    ):
        picker_backend = "kdialog"
    elif session_type != "headless":
        picker_backend = "tkinter"
    else:
        picker_backend = "unavailable"

    caps = {
        "os_family": "linux",
        "platform": sys.platform,
        "desktop_environment": de,
        "session_type": session_type,
        "dbus_available": dbus_ok,
        "portal_available": portal_ok,
        "folder_picker_backend": picker_backend,
        "notifications_available": notif_ok,
        "notifications_backend": notif_backend,
        "tray_supported": tray_ok,
        "tray_reason": tray_reason,
    }
    with _CAP_CACHE_LOCK:
        _CAP_CACHE = dict(caps)
        _CAP_CACHE_TS = now
    return caps


def _parse_portal_response_output(output: str) -> Tuple[Optional[str], str]:
    """Parses gdbus monitor output for org.freedesktop.portal.Request.Response.

    Response code 0 = success, 1 = user cancelled, 2 = other error.
    """
    m_code = re.search(r"Response\s*\(\s*(?:uint32\s+)?(\d+)\s*,", output)
    if not m_code:
        return None, "unavailable"
    code = int(m_code.group(1))
    if code == 1:
        return None, "cancelled"
    if code != 0:
        return None, "unavailable"

    m_uri = re.search(r"'file://([^']+)'", output)
    if not m_uri:
        m_uri = re.search(r'"file://([^"]+)"', output)
    if not m_uri:
        return None, "unavailable"

    raw_uri = "file://" + m_uri.group(1)
    parsed = urllib.parse.urlsplit(raw_uri)
    local_path = urllib.request.url2pathname(parsed.path)
    if local_path and os.path.isdir(local_path):
        return os.path.normpath(local_path), "ok"
    return None, "unavailable"


def _open_folder_via_xdg_portal(
    title: str,
    initial_path: str = "",
    timeout: float = 180.0,
) -> Tuple[Optional[str], str]:
    """Invokes org.freedesktop.portal.FileChooser.OpenFile(directory=true) via trusted gdbus."""
    if not is_dbus_session_available():
        return None, "unavailable"
    gdbus = _resolve_trusted_linux_binary("gdbus")
    if gdbus is None:
        return None, "unavailable"

    token = f"hugur_{secrets.token_hex(8)}"
    opts: List[str] = [
        f"'handle_token': <'{token}'>",
        "'directory': <true>",
        "'modal': <true>",
    ]
    if initial_path and os.path.isdir(initial_path):
        # XDG portal expects null-terminated byte array (ay) for current_folder
        folder_bytes = os.fsencode(os.path.abspath(initial_path)) + b"\x00"
        byte_list = ", ".join(f"byte {b}" for b in folder_bytes)
        opts.append(f"'current_folder': <[{byte_list}]>")

    options_gvariant = "{" + ", ".join(opts) + "}"
    clean_title = _escape_gvariant_string(title or "Select Folder")

    # Monitor portal Request responses before invoking OpenFile so we don't miss fast signals
    mon_proc: Optional[subprocess.Popen] = None
    try:
        mon_proc = subprocess.Popen(
            [
                str(gdbus),
                "monitor",
                "--session",
                "--dest",
                "org.freedesktop.portal.Desktop",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        call_proc = subprocess.run(
            [
                str(gdbus),
                "call",
                "--session",
                "--dest",
                "org.freedesktop.portal.Desktop",
                "--object-path",
                "/org/freedesktop/portal/desktop",
                "--method",
                "org.freedesktop.portal.FileChooser.OpenFile",
                "",
                clean_title,
                options_gvariant,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if call_proc.returncode != 0:
            return None, "unavailable"

        # Extract the exact returned Request object path: (objectpath '/org/freedesktop/portal/desktop/request/...',)
        m_req = re.search(
            r"(/org/freedesktop/portal/desktop/request/[^'\"\s,)]+)", call_proc.stdout
        )
        req_path = m_req.group(1) if m_req else token

        deadline = time.monotonic() + max(5.0, float(timeout))
        collected: List[str] = []
        assert mon_proc.stdout is not None
        import select

        while time.monotonic() < deadline:
            remaining = max(0.05, min(0.5, deadline - time.monotonic()))
            ready, _, _ = select.select([mon_proc.stdout], [], [], remaining)
            if not ready:
                if mon_proc.poll() is not None:
                    break
                continue
            line = mon_proc.stdout.readline()
            if not line:
                break
            collected.append(line)
            joined = "".join(collected)
            if req_path in joined and "Response" in joined:
                return _parse_portal_response_output(joined)
        return None, "unavailable"
    except Exception as exc:
        _log.debug("XDG FileChooser portal call failed: %s", exc)
        return None, "unavailable"
    finally:
        if mon_proc is not None:
            try:
                mon_proc.terminate()
                mon_proc.wait(timeout=1.0)
            except Exception:
                try:
                    mon_proc.kill()
                except Exception:
                    pass


def _open_folder_via_zenity(
    title: str,
    initial_path: str = "",
    timeout: float = 180.0,
) -> Tuple[Optional[str], str]:
    zenity = _resolve_trusted_linux_binary("zenity")
    if zenity is None:
        return None, "unavailable"
    cmd = [
        str(zenity),
        "--file-selection",
        "--directory",
        f"--title={_sanitize_text(title or 'Select Folder', max_len=160)}",
    ]
    if initial_path and os.path.isdir(initial_path):
        cmd.append(
            f"--filename={os.path.abspath(initial_path).rstrip(os.sep) + os.sep}"
        )
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0:
            picked = proc.stdout.strip()
            if picked and os.path.isdir(picked):
                return os.path.normpath(picked), "ok"
            return None, "cancelled"
        if proc.returncode == 1:
            return None, "cancelled"
        return None, "unavailable"
    except Exception:
        return None, "unavailable"


def _open_folder_via_kdialog(
    title: str,
    initial_path: str = "",
    timeout: float = 180.0,
) -> Tuple[Optional[str], str]:
    kdialog = _resolve_trusted_linux_binary("kdialog")
    if kdialog is None:
        return None, "unavailable"
    start_dir = (
        os.path.abspath(initial_path)
        if (initial_path and os.path.isdir(initial_path))
        else str(Path.home())
    )
    cmd = [
        str(kdialog),
        "--getexistingdirectory",
        start_dir,
        "--title",
        _sanitize_text(title or "Select Folder", max_len=160),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0:
            picked = proc.stdout.strip()
            if picked and os.path.isdir(picked):
                return os.path.normpath(picked), "ok"
            return None, "cancelled"
        if proc.returncode == 1:
            return None, "cancelled"
        return None, "unavailable"
    except Exception:
        return None, "unavailable"


def _open_folder_via_tkinter(
    title: str,
    initial_path: str = "",
    timeout: float = 180.0,
) -> Tuple[Optional[str], str]:
    if detect_session_type() == "headless":
        return None, "unavailable"
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
            tmp_path = tmp.name

        py_code = (
            "import sys, os, tkinter as tk, tkinter.filedialog as fd\n"
            "try:\n"
            "    r = tk.Tk()\n"
            "    r.withdraw()\n"
            "    t = sys.argv[1] if len(sys.argv) > 1 else 'Select Folder'\n"
            "    out_path = sys.argv[2] if len(sys.argv) > 2 else ''\n"
            "    init_dir = sys.argv[3] if len(sys.argv) > 3 and os.path.isdir(sys.argv[3]) else None\n"
            "    p = fd.askdirectory(title=t, initialdir=init_dir, parent=r)\n"
            "    r.destroy()\n"
            "    if p and os.path.isdir(p) and out_path:\n"
            "        with open(out_path, 'w', encoding='utf-8') as f:\n"
            "            f.write(os.path.normpath(p))\n"
            "except Exception:\n"
            "    sys.exit(2)\n"
        )
        cmd = [
            sys.executable,
            "-c",
            py_code,
            _sanitize_text(title or "Select Folder", max_len=160),
            tmp_path,
        ]
        if initial_path and os.path.isdir(initial_path):
            cmd.append(os.path.abspath(initial_path))
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        selected = ""
        if tmp_path and os.path.isfile(tmp_path):
            selected = (
                Path(tmp_path).read_text(encoding="utf-8", errors="replace").strip()
            )
        if selected and os.path.isdir(selected):
            return os.path.normpath(selected), "ok"
        if proc.returncode == 0:
            return None, "cancelled"
        return None, "unavailable"
    except Exception:
        return None, "unavailable"
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def open_portal_folder_dialog(
    title: str = "Select Project Workspace Folder",
    initial_path: str = "",
    timeout: float = 180.0,
) -> Tuple[Optional[str], str]:
    """Opens a native Linux folder picker using XDG Desktop Portal with fallback chain.

    Order:
      1. org.freedesktop.portal.FileChooser (Wayland / X11 / Flatpak native)
      2. zenity
      3. kdialog
      4. tkinter

    Returns `(selected_path_or_None, status)` where status in `("ok", "cancelled", "unavailable")`.
    If the user explicitly cancels any dialog, returns immediately without spawning fallbacks.
    """
    for opener in (
        _open_folder_via_xdg_portal,
        _open_folder_via_zenity,
        _open_folder_via_kdialog,
        _open_folder_via_tkinter,
    ):
        selected, status = opener(
            title=title, initial_path=initial_path, timeout=timeout
        )
        if status == "ok" and selected:
            return selected, "ok"
        if status == "cancelled":
            return None, "cancelled"
    return None, "unavailable"


def send_desktop_notification(
    title: str,
    body: str,
    urgency: str = "normal",
    timeout: float = 3.0,
) -> bool:
    """Sends a native Linux desktop notification via org.freedesktop.Notifications or notify-send."""
    clean_title = _sanitize_text(title or "HUGUR Studio", max_len=160)
    clean_body = _sanitize_text(body or "", max_len=512)
    urg_map = {"low": 0, "normal": 1, "critical": 2}
    urg_byte = urg_map.get(str(urgency or "normal").lower(), 1)

    if is_dbus_session_available():
        gdbus = _resolve_trusted_linux_binary("gdbus")
        if gdbus is not None:
            try:
                proc = subprocess.run(
                    [
                        str(gdbus),
                        "call",
                        "--session",
                        "--dest",
                        "org.freedesktop.Notifications",
                        "--object-path",
                        "/org/freedesktop/Notifications",
                        "--method",
                        "org.freedesktop.Notifications.Notify",
                        "HUGUR Studio",
                        "0",
                        "dialog-information",
                        clean_title,
                        clean_body,
                        "[]",
                        f"{{'urgency': <byte {urg_byte}>}}",
                        "5000",
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                if proc.returncode == 0:
                    return True
            except Exception:
                pass

    notify_send = _resolve_trusted_linux_binary("notify-send")
    if notify_send is not None and detect_session_type() != "headless":
        urg_str = urgency if urgency in ("low", "normal", "critical") else "normal"
        try:
            proc = subprocess.run(
                [
                    str(notify_send),
                    "-a",
                    "HUGUR Studio",
                    "-u",
                    urg_str,
                    clean_title,
                    clean_body,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode == 0
        except Exception:
            pass
    return False
