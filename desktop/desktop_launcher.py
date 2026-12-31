"""HUGUR Studio Desktop Application Native Launcher.

Ensures the local loopback bridge server (127.0.0.1:8765) is running,
and launches HUGUR Studio in a native frameless app window via Microsoft Edge
or Chrome App Mode, falling back seamlessly to default browser.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Signed release slots reject unlisted bytecode files on later verification.
sys.dont_write_bytecode = True

_CURR_DIR = Path(__file__).resolve().parent
_INSTALL_ROOT = _CURR_DIR.parent


def _load_subprocess_win32_no_window_kwargs() -> Any:
    """Load no_window_kwargs from release-slot or install-root research/ via importlib.util."""
    import importlib.util

    existing = sys.modules.get("subprocess_win32")
    if existing is not None and hasattr(existing, "no_window_kwargs"):
        return existing.no_window_kwargs

    candidates = (
        _CURR_DIR / "research" / "subprocess_win32.py",
        _INSTALL_ROOT / "research" / "subprocess_win32.py",
    )
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("subprocess_win32", candidate)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules["subprocess_win32"] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception:
                sys.modules.pop("subprocess_win32", None)
                raise
            return mod.no_window_kwargs
    raise ImportError(
        "Unable to locate research/subprocess_win32.py from "
        f"{_CURR_DIR / 'research'} or {_INSTALL_ROOT / 'research'}"
    )


try:
    from research.subprocess_win32 import no_window_kwargs
except ImportError:
    try:
        from subprocess_win32 import no_window_kwargs  # type: ignore[no-redef]
    except ImportError:
        no_window_kwargs = _load_subprocess_win32_no_window_kwargs()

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
            _semver_sort_key,
            check_and_apply_pending,
            get_pai_install_dir,
            prune_old_releases,
            resolve_active_release_dir,
            rollback_release,
        )
    except ImportError:
        from apply_pending_update import (
            _read_legacy_version,
            _semver_sort_key,
            check_and_apply_pending,
            get_pai_install_dir,
            prune_old_releases,
            resolve_active_release_dir,
            rollback_release,
        )
    check_and_apply_pending()
except Exception:
    _read_legacy_version = None  # type: ignore[assignment]
    _semver_sort_key = None  # type: ignore[assignment]
    get_pai_install_dir = None  # type: ignore[assignment]
    prune_old_releases = None  # type: ignore[assignment]
    resolve_active_release_dir = None  # type: ignore[assignment]
    rollback_release = None  # type: ignore[assignment]

BRIDGE_URL = "http://127.0.0.1:8765"
MIN_BRIDGE_VERSION = "1.3.0"


def _fallback_semver_sort_key(
    v: Any,
) -> tuple[int, int, int, int, tuple[tuple[int, Any], ...]]:
    """Local SemVer 2.0.0 sort key fallback when apply_pending_update is unavailable."""
    if not isinstance(v, str):
        return (0, 0, 0, 0, ())
    cleaned = v.strip()
    if not cleaned or "+" in cleaned:
        return (0, 0, 0, 0, ())
    core, sep, pre = cleaned.partition("-")
    parts = core.split(".")
    if len(parts) != 3 or any(
        not (p.isascii() and p.isdigit()) or (len(p) > 1 and p.startswith("0"))
        for p in parts
    ):
        return (0, 0, 0, 0, ())
    maj, minr, pat = (int(p) for p in parts)
    if sep and not pre:
        return (0, 0, 0, 0, ())
    pre_parts: list[tuple[int, Any]] = []
    if sep:
        for tok in pre.split("."):
            if not tok:
                return (0, 0, 0, 0, ())
            if tok.isascii() and tok.isdigit():
                if len(tok) > 1 and tok.startswith("0"):
                    return (0, 0, 0, 0, ())
                pre_parts.append((0, int(tok)))
            elif all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in tok):
                pre_parts.append((1, tok))
            else:
                return (0, 0, 0, 0, ())
    is_stable = 0 if sep else 1
    return (maj, minr, pat, is_stable, tuple(pre_parts))


def _bridge_version_key(
    version: Any,
) -> tuple[int, int, int, int, tuple[tuple[int, Any], ...]]:
    """Parse a bridge version string into a comparable SemVer 2.0.0 sort key."""
    if not isinstance(version, str) or not version.strip():
        return (0, 0, 0, 0, ())
    if callable(_semver_sort_key):
        return _semver_sort_key(version)
    return _fallback_semver_sort_key(version)


def _resolve_install_dir(pai_dir: Path | None = None) -> Path:
    if pai_dir is not None:
        return pai_dir
    if callable(get_pai_install_dir):
        return get_pai_install_dir()
    return _INSTALL_ROOT


def resolve_bridge_script(pai_dir: Path | None = None) -> Path | None:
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


def resolve_ui_dir(pai_dir: Path | None = None) -> Path:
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


def resolve_active_version(pai_dir: Path | None = None) -> str:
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


def _collect_release_slot_search_paths(
    script_path: Path, release_dir: Path | None = None
) -> tuple[str, ...]:
    """Collect deduplicated existing search roots for a release slot."""
    candidates: list[Path] = [script_path.resolve().parent]
    if release_dir is not None:
        resolved_release = release_dir.resolve()
        candidates.append(resolved_release)
        candidates.append(resolved_release / "research")

    seen: set[str] = set()
    search_paths: list[str] = []
    for cand in candidates:
        if not cand.is_dir():
            continue
        key = str(cand)
        if key not in seen:
            seen.add(key)
            search_paths.append(key)
    return tuple(search_paths)


def _module_originates_in_roots(module: Any, roots: tuple[Path, ...]) -> bool:
    """Return True if a loaded module's file or package paths reside under roots."""
    if not roots:
        return False

    raw_paths: list[str] = []
    mod_file = getattr(module, "__file__", None)
    if isinstance(mod_file, str) and mod_file:
        raw_paths.append(mod_file)
    mod_path = getattr(module, "__path__", None)
    if mod_path is not None:
        try:
            for entry in mod_path:
                if isinstance(entry, str) and entry:
                    raw_paths.append(entry)
        except TypeError:
            pass

    for raw in raw_paths:
        try:
            resolved = Path(raw).resolve()
        except OSError:
            continue
        for root in roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
    return False


def _make_release_slot_finder(search_paths: tuple[str, ...]) -> Any:
    """Create a scoped MetaPathFinder backed by PathFinder.find_spec."""
    import importlib.abc
    import importlib.machinery

    class _ReleaseSlotMetaPathFinder(importlib.abc.MetaPathFinder):
        _is_hugur_release_slot_finder = True

        def __init__(self, paths: tuple[str, ...]) -> None:
            self.search_paths = paths

        def find_spec(
            self,
            fullname: str,
            path: Any,
            target: Any = None,
        ) -> Any:
            if path is not None:
                return None
            return importlib.machinery.PathFinder.find_spec(
                fullname, list(self.search_paths), target
            )

    return _ReleaseSlotMetaPathFinder(search_paths)


def _load_bridge_module_from_script(script_path: Path, release_dir: Path | None = None):
    """Load bridge_server.py from a specific release slot path without mutating sys.path."""
    import importlib.machinery
    import importlib.util

    # Enforce no bytecode emission inside signed release slots even if toggled by caller.
    sys.dont_write_bytecode = True

    resolved_script = script_path.resolve()
    search_paths = _collect_release_slot_search_paths(resolved_script, release_dir)
    search_roots = tuple(Path(p).resolve() for p in search_paths)

    mod_name = f"hugur_bridge_slot_{abs(hash(str(resolved_script)))}"
    spec = importlib.util.spec_from_file_location(mod_name, str(resolved_script))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {script_path}")

    finder = _make_release_slot_finder(search_paths) if search_paths else None
    before_modules = set(sys.modules.keys())
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module

    if finder is not None:
        insert_idx = len(sys.meta_path)
        for idx, existing in enumerate(sys.meta_path):
            if existing is importlib.machinery.PathFinder or getattr(
                existing, "_is_hugur_release_slot_finder", False
            ):
                insert_idx = idx
                break
        sys.meta_path.insert(insert_idx, finder)

    try:
        spec.loader.exec_module(module)
    except BaseException:
        if finder is not None:
            try:
                sys.meta_path.remove(finder)
            except ValueError:
                pass
        bridge_prefix = f"{mod_name}__bridge"
        for key in list(sys.modules.keys()):
            if (
                key == mod_name
                or key == bridge_prefix
                or key.startswith(f"{bridge_prefix}.")
            ):
                sys.modules.pop(key, None)
                continue
            if key not in before_modules and _module_originates_in_roots(
                sys.modules.get(key), search_roots
            ):
                sys.modules.pop(key, None)
        raise

    if finder is not None:
        sys.meta_path[:] = [
            entry
            for entry in sys.meta_path
            if entry is finder
            or not getattr(entry, "_is_hugur_release_slot_finder", False)
        ]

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
                    check=False,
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
            if not isinstance(data, dict):
                return False
            if _bridge_version_key(data.get("version")) < _bridge_version_key(
                MIN_BRIDGE_VERSION
            ):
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
) -> tuple[bool, ThreadingHTTPServer | None, int, str]:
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
        host = bridge_mod.HOST
        handler = bridge_mod.PAIBridgeHandler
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
    pai_dir: Path | None = None,
) -> tuple[bool, ThreadingHTTPServer | None, int, str]:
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


def _safe_home_dir() -> Path | None:
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return None


def _is_executable_posix_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0 and os.access(path, os.X_OK)
    except OSError:
        return False


def _glob_sorted_files(directory: Path, pattern: str) -> list[Path]:
    try:
        if directory.is_dir():
            return sorted(directory.glob(pattern))
    except OSError:
        return []
    return []


def find_native_desktop_executable() -> str | None:
    """Find native HUGUR Studio Tauri release binary (preferring hugur-desktop, fallback pai-desktop)."""
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        cand_paths: list[Path] = [
            _CURR_DIR / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
            _INSTALL_ROOT
            / "desktop"
            / "src-tauri"
            / "target"
            / "release"
            / "hugur-desktop.exe",
            _CURR_DIR / "hugur-desktop.exe",
            _INSTALL_ROOT / "hugur-desktop.exe",
        ]
        if local_app_data:
            cand_paths.append(
                Path(local_app_data) / "Programs" / "HUGUR" / "hugur-desktop.exe"
            )
        cand_paths.extend(
            [
                _CURR_DIR / "src-tauri" / "target" / "release" / "pai-desktop.exe",
                _INSTALL_ROOT
                / "desktop"
                / "src-tauri"
                / "target"
                / "release"
                / "pai-desktop.exe",
                _CURR_DIR / "pai-desktop.exe",
                _INSTALL_ROOT / "pai-desktop.exe",
            ]
        )
        if local_app_data:
            cand_paths.append(
                Path(local_app_data) / "Programs" / "PAI" / "pai-desktop.exe"
            )
        for p in cand_paths:
            if p.is_file() and p.stat().st_size > 0:
                return str(p.resolve())
        return None

    home_dir = _safe_home_dir()
    posix_candidates: list[Path] = [
        _CURR_DIR / "src-tauri" / "target" / "release" / "hugur-desktop",
        _INSTALL_ROOT
        / "desktop"
        / "src-tauri"
        / "target"
        / "release"
        / "hugur-desktop",
        _CURR_DIR / "hugur-desktop",
        _INSTALL_ROOT / "hugur-desktop",
    ]

    if sys.platform == "darwin":
        bundle_bases = [
            _CURR_DIR / "src-tauri" / "target" / "release" / "bundle" / "macos",
            _INSTALL_ROOT
            / "desktop"
            / "src-tauri"
            / "target"
            / "release"
            / "bundle"
            / "macos",
            Path("/Applications"),
        ]
        if home_dir is not None:
            bundle_bases.append(home_dir / "Applications")
        for base in bundle_bases:
            macos_dir = base / "HUGUR Studio.app" / "Contents" / "MacOS"
            posix_candidates.extend(
                [
                    macos_dir / "hugur-desktop",
                    macos_dir / "HUGUR Studio",
                ]
            )
        if home_dir is not None:
            posix_candidates.append(home_dir / ".local" / "bin" / "hugur-desktop")
        posix_candidates.extend(
            [
                Path("/usr/local/bin/hugur-desktop"),
                Path("/opt/homebrew/bin/hugur-desktop"),
                Path("/usr/bin/hugur-desktop"),
            ]
        )
        # Legacy pai-desktop fallback
        posix_candidates.extend(
            [
                _CURR_DIR / "src-tauri" / "target" / "release" / "pai-desktop",
                _INSTALL_ROOT
                / "desktop"
                / "src-tauri"
                / "target"
                / "release"
                / "pai-desktop",
                _CURR_DIR / "pai-desktop",
                _INSTALL_ROOT / "pai-desktop",
            ]
        )
        if home_dir is not None:
            posix_candidates.append(home_dir / ".local" / "bin" / "pai-desktop")
        posix_candidates.extend(
            [
                Path("/usr/local/bin/pai-desktop"),
                Path("/opt/homebrew/bin/pai-desktop"),
                Path("/usr/bin/pai-desktop"),
            ]
        )
    else:
        # Linux / other POSIX: extensionless binaries, AppImage bundles, user/system dirs
        posix_candidates.extend(
            _glob_sorted_files(
                _CURR_DIR / "src-tauri" / "target" / "release" / "bundle" / "appimage",
                "*.AppImage",
            )
        )
        posix_candidates.extend(
            _glob_sorted_files(
                _INSTALL_ROOT
                / "desktop"
                / "src-tauri"
                / "target"
                / "release"
                / "bundle"
                / "appimage",
                "*.AppImage",
            )
        )
        posix_candidates.extend(
            [
                _CURR_DIR / "hugur-desktop.AppImage",
                _INSTALL_ROOT / "hugur-desktop.AppImage",
            ]
        )
        if home_dir is not None:
            apps_dir = home_dir / "Applications"
            posix_candidates.extend(
                [
                    apps_dir / "HUGUR Studio.AppImage",
                    apps_dir / "hugur-desktop.AppImage",
                ]
            )
            posix_candidates.extend(
                _glob_sorted_files(apps_dir, "HUGUR*Studio*.AppImage")
            )
            posix_candidates.extend(
                _glob_sorted_files(apps_dir, "hugur-desktop*.AppImage")
            )
            posix_candidates.extend(
                [
                    home_dir / ".local" / "bin" / "hugur-desktop",
                    home_dir / ".local" / "bin" / "hugur-desktop.AppImage",
                ]
            )
        posix_candidates.extend(
            [
                Path("/usr/local/bin/hugur-desktop"),
                Path("/usr/bin/hugur-desktop"),
                Path("/opt/hugur/hugur-desktop"),
            ]
        )
        # Legacy pai-desktop fallback
        posix_candidates.extend(
            [
                _CURR_DIR / "src-tauri" / "target" / "release" / "pai-desktop",
                _INSTALL_ROOT
                / "desktop"
                / "src-tauri"
                / "target"
                / "release"
                / "pai-desktop",
                _CURR_DIR / "pai-desktop",
                _INSTALL_ROOT / "pai-desktop",
                _CURR_DIR / "pai-desktop.AppImage",
                _INSTALL_ROOT / "pai-desktop.AppImage",
            ]
        )
        if home_dir is not None:
            posix_candidates.append(home_dir / ".local" / "bin" / "pai-desktop")
        posix_candidates.extend(
            [
                Path("/usr/local/bin/pai-desktop"),
                Path("/usr/bin/pai-desktop"),
            ]
        )

    for p in posix_candidates:
        if _is_executable_posix_file(p):
            return str(p.resolve())

    for binary_name in ("hugur-desktop", "pai-desktop"):
        found = shutil.which(binary_name)
        if found:
            return found

    return None


def find_browser_app_executable() -> str | None:
    """Find Google Chrome, Microsoft Edge, Brave, or Chromium executable for standalone App Mode."""
    if sys.platform == "win32":
        # Check standard Windows directories (Chrome preferred for standalone PWA isolation)
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        std_paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        if local_app_data:
            std_paths.append(
                str(
                    Path(local_app_data)
                    / "Google"
                    / "Chrome"
                    / "Application"
                    / "chrome.exe"
                )
            )
        std_paths.extend(
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ]
        )
        if local_app_data:
            std_paths.append(
                str(
                    Path(local_app_data)
                    / "Microsoft"
                    / "Edge"
                    / "Application"
                    / "msedge.exe"
                )
            )
        std_paths.append(
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
        )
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

    if sys.platform == "darwin":
        home_dir = _safe_home_dir()
        app_bases = [Path("/Applications")]
        if home_dir is not None:
            app_bases.append(home_dir / "Applications")
        mac_bundles = (
            ("Google Chrome.app", "Google Chrome"),
            ("Microsoft Edge.app", "Microsoft Edge"),
            ("Brave Browser.app", "Brave Browser"),
            ("Chromium.app", "Chromium"),
        )
        for app_name, bin_name in mac_bundles:
            for base in app_bases:
                cand = base / app_name / "Contents" / "MacOS" / bin_name
                if _is_executable_posix_file(cand):
                    return str(cand)

    for candidate in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
        "brave-browser",
        "chrome",
        "msedge",
        "brave",
    ):
        found = shutil.which(candidate)
        if found:
            return found

    return None


def _close_bridge_server(server_instance: ThreadingHTTPServer | None) -> None:
    """Best-effort shutdown and socket close for an in-process bridge server."""
    if server_instance is None:
        return
    try:
        server_instance.shutdown()
    except Exception:
        pass
    try:
        server_instance.server_close()
    except Exception:
        pass


def _build_child_popen_kwargs(detach: bool) -> dict[str, Any]:
    """Return Popen kwargs with detached stdio and optional process-group detachment."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    elif detach:
        kwargs["start_new_session"] = True
    return kwargs


def _write_startup_status(status_file: Path, ok: bool, msg: str) -> None:
    """Atomically write the one-shot JSON startup status payload for the boundary caller."""
    payload = json.dumps({"ok": bool(ok), "msg": str(msg)})
    tmp_path = status_file.with_name(f"{status_file.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, status_file)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _redact_bridge_token(text: str, token: str) -> str:
    """Ensure the ephemeral bridge auth token never leaks into status messages."""
    if token and token in text:
        return text.replace(token, "[REDACTED]")
    return text


def launch_desktop_app(
    wait_for_exit: bool = False,
    *,
    on_launch_result: Callable[[bool, str], None] | None = None,
    supervise_bridge: bool = False,
    detach_children: bool | None = None,
) -> tuple[bool, str]:
    """Launch HUGUR Studio exclusively in native desktop application mode."""
    should_detach = (not wait_for_exit) if detach_children is None else detach_children
    popen_kwargs = _build_child_popen_kwargs(detach=should_detach)

    def _notify(ok: bool, msg: str) -> None:
        if on_launch_result is not None:
            on_launch_result(ok, msg)

    # 1. Prefer True Native Tauri Desktop Executable (spawns its own bridge server)
    native_exe = find_native_desktop_executable()
    if native_exe:
        try:
            proc = subprocess.Popen([native_exe], **popen_kwargs)
            msg = f"HUGUR Studio Desktop opened in native application mode ({os.path.basename(native_exe)})."
            _notify(True, msg)
            if wait_for_exit and proc is not None and proc.poll() is None:
                try:
                    proc.wait()
                except Exception:
                    pass
            return True, msg
        except Exception:
            pass

    # 2. Fallback to Browser App Mode (Edge or Chrome)
    browser_exe = find_browser_app_executable()
    if not browser_exe:
        msg = "Neither Google Chrome nor Microsoft Edge was found to launch HUGUR Studio in App Mode."
        _notify(False, msg)
        return False, msg

    bname = os.path.basename(browser_exe).lower()
    profile_name = "chrome_app_profile" if "chrome" in bname else "edge_app_profile"
    profile_dir = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "HUGUR" / profile_name
    )
    profile_dir.mkdir(parents=True, exist_ok=True)

    ok_server, server_instance, actual_port, token = start_bridge_server()
    if not ok_server:
        _close_bridge_server(server_instance)
        msg = "Could not start local desktop bridge server."
        _notify(False, msg)
        return False, msg

    bridge_url = f"http://127.0.0.1:{actual_port}"
    app_url = f"{bridge_url}/#token={token}" if token else bridge_url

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

    try:
        proc = subprocess.Popen(app_args, **popen_kwargs)
        msg = f"HUGUR Studio Desktop opened in native standalone app mode ({os.path.basename(browser_exe)})."
    except Exception as exc:
        _close_bridge_server(server_instance)
        err_msg = _redact_bridge_token(f"Failed to launch standalone app: {exc}", token)
        _notify(False, err_msg)
        return False, err_msg

    _notify(True, _redact_bridge_token(msg, token))

    if wait_for_exit or supervise_bridge:
        if proc is not None and proc.poll() is None:
            try:
                proc.wait()
            except (Exception, KeyboardInterrupt, SystemExit):
                pass
            finally:
                _close_bridge_server(server_instance)
        elif server_instance is not None:
            try:
                while True:
                    time.sleep(1)
            except (KeyboardInterrupt, SystemExit):
                pass
            finally:
                _close_bridge_server(server_instance)

    return True, msg


def run_detached_launcher_helper(
    status_file: str,
    wait_for_exit: bool = False,
) -> int:
    """Entrypoint for the detached subprocess spawned by ``research/desktop_hook.py``.

    Reports one-shot startup status to ``status_file`` immediately after spawning the
    native app or browser, exits immediately in native non-blocking mode, and keeps the
    ephemeral bridge alive in Browser App Mode until the browser exits or a termination
    signal arrives.
    """
    status_path = Path(status_file)
    reported = False

    def _report(ok: bool, msg: str) -> None:
        nonlocal reported
        if reported:
            return
        reported = True
        _write_startup_status(status_path, ok, msg)

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        raise SystemExit(0)

    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except (OSError, ValueError):
            pass

    try:
        ok, msg = launch_desktop_app(
            wait_for_exit=bool(wait_for_exit),
            on_launch_result=_report,
            supervise_bridge=True,
            detach_children=not bool(wait_for_exit),
        )
        if not reported:
            _report(ok, msg)
        return 0 if ok else 1
    except Exception as exc:
        if not reported:
            _report(False, f"Desktop launcher failed: {exc}")
        return 1


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="HUGUR Studio Desktop Application Native Launcher."
    )
    parser.parse_known_args()
    ok, msg = launch_desktop_app(wait_for_exit=True)
    if not ok:
        print(f"Error: {msg}", file=sys.stderr)
        sys.exit(1)
