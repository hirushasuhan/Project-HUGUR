"""Release version parsing, apply_pending_update loading, and parent watchdog helpers."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .lazy import CURR_DIR, _LazyModuleProxy, _LazySymbolProxy  # noqa: E402
from .logging_store import _log  # noqa: E402
from .state import runtime_state  # noqa: E402

# -------------------------------------------------------------------------
# Software Update Management Subsystem (ADR-005, TUF-Lite, GitHub Releases)
# -------------------------------------------------------------------------
PAI_CURRENT_VERSION = "1.5.2"
try:
    _curr_dir = Path(__file__).resolve().parent.parent
    _v_candidates = [
        _curr_dir / "ui" / "VERSION",
        _curr_dir / "VERSION",
    ]
    _local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if _local_app:
        _installed_root = Path(_local_app) / "Programs" / "PAI"
        _v_candidates.extend(
            [
                _installed_root / "ui" / "VERSION",
                _installed_root / "VERSION",
            ]
        )
    for _v_path in _v_candidates:
        if _v_path.is_file():
            _loaded_v = _v_path.read_text(encoding="utf-8").strip()
            if _loaded_v:
                PAI_CURRENT_VERSION = _loaded_v
                break
except Exception:
    _log.debug("module (line 3303) suppressed exception", exc_info=True)
GITHUB_REPO_OWNER = "hirushasuhan"
GITHUB_REPO_NAME = "Project-HUGUR"


def _load_apply_pending_update_from_file(mod_name: str = "apply_pending_update") -> Any:
    import importlib.util

    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    apu_path = CURR_DIR / "apply_pending_update.py"
    spec = importlib.util.spec_from_file_location(mod_name, apu_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load apply_pending_update from {apu_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return mod


# Release slots ship the updater helper flat. Prefer that exact slot module over
# an older desktop package in the legacy install root.
def _load_apply_pending_update(_module_name: str) -> Any:
    import importlib

    if (CURR_DIR / "research").is_dir():
        try:
            return importlib.import_module("apply_pending_update")
        except ImportError:
            return _load_apply_pending_update_from_file("apply_pending_update")
    try:
        return importlib.import_module("desktop.apply_pending_update")
    except ImportError:
        try:
            return importlib.import_module("apply_pending_update")
        except ImportError:
            return _load_apply_pending_update_from_file("apply_pending_update")


_apu = _LazyModuleProxy("apply_pending_update", loader=_load_apply_pending_update)

_MAX_UPDATE_ZIP_BYTES = _LazySymbolProxy(_apu, "_MAX_UNCOMPRESSED_ZIP_BYTES")
_STRICT_SEMVER_RE = _LazySymbolProxy(_apu, "_STRICT_SEMVER_RE")
_extract_update_zip_bounded = _LazySymbolProxy(_apu, "_extract_zip_bounded")
_apu_find_trust_root = _LazySymbolProxy(_apu, "_find_trust_root")
_apu_is_valid_semver = _LazySymbolProxy(_apu, "_is_valid_semver")
_parse_semver_tuple = _LazySymbolProxy(_apu, "_parse_semver")
_apu_read_legacy_version = _LazySymbolProxy(_apu, "_read_legacy_version")
_semver_sort_key = _LazySymbolProxy(_apu, "_semver_sort_key")
_apu_validate_zip_safety = _LazySymbolProxy(_apu, "_validate_zip_safety")
_apu_get_pai_install_dir = _LazySymbolProxy(_apu, "get_pai_install_dir")
_apu_resolve_active_release_dir = _LazySymbolProxy(_apu, "resolve_active_release_dir")


def _strip_v_prefix(tag: str) -> str:
    """Strip a single optional leading 'v' or 'V' prefix from a GitHub release tag."""
    cleaned = str(tag or "").strip()
    if len(cleaned) >= 2 and cleaned[0] in ("v", "V"):
        return cleaned[1:]
    return cleaned


def _is_version_newer(remote_v: str, current_v: str) -> bool:
    return _semver_sort_key(remote_v) > _semver_sort_key(current_v)


def _defang_release_text(text: str) -> str:
    try:
        from research.ingest import defang_envelope_markers as _defang
    except ImportError:
        from ingest import defang_envelope_markers as _defang  # type: ignore[no-redef]
    defanged = _defang(str(text or ""))
    cleaned = re.sub(r"<[^>]+>", " ", defanged)
    return re.sub(r"\s+", " ", cleaned).strip()


def _resolve_install_root_for_releases() -> Path | None:
    return _apu_get_pai_install_dir(fallback_to_repo_root=False)


def _resolve_active_release_dir_from_pointer() -> Path | None:
    env_rel = os.environ.get("PAI_ACTIVE_RELEASE_DIR", "").strip()
    if env_rel:
        p = Path(env_rel)
        if p.is_dir() and not p.is_symlink():
            return p
    install_root = _resolve_install_root_for_releases()
    if install_root is None:
        return None
    return _apu_resolve_active_release_dir(install_root)


def get_pai_version() -> str:
    install_root = _resolve_install_root_for_releases()
    if install_root is not None:
        rel_dir = _apu_resolve_active_release_dir(install_root)
        if rel_dir is not None:
            return rel_dir.name

    override = runtime_state.bridge_server_file
    base_root = (
        Path(override).resolve().parent
        if override
        else Path(__file__).resolve().parent.parent
    )
    search_roots = [base_root]
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        for prog_name in ("HUGUR", "PAI"):
            search_roots.append(Path(local_app) / "Programs" / prog_name)
    for root in search_roots:
        v = _apu_read_legacy_version(root)
        if v:
            return v
    return PAI_CURRENT_VERSION


_TRUSTED_UPDATE_RELEASE_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)


def _validate_strict_semver(version: Any) -> str:
    """Validate that a release version string strictly matches SemVer without path/injection characters."""
    if (
        not isinstance(version, str)
        or len(version) > 128
        or not _apu_is_valid_semver(version)
    ):
        raise ValueError(f"Invalid target_version: {version!r}")
    return version


def _is_posix_parent_alive(parent_pid: int, initial_ppid: int) -> bool:
    """Check whether the monitored POSIX parent process is still alive."""
    if parent_pid <= 1:
        return False
    if parent_pid == initial_ppid:
        cur_ppid = os.getppid()
        if cur_ppid != initial_ppid or cur_ppid <= 1:
            return False
    try:
        os.kill(parent_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _start_parent_watchdog(
    server: ThreadingHTTPServer,
    parent_pid: int,
    poll_interval: float = 0.25,
) -> threading.Thread | None:
    """Start a POSIX daemon watchdog thread that shuts down the bridge when its parent exits."""
    if os.name == "nt" or parent_pid <= 1:
        return None
    initial_ppid = os.getppid()

    def _watch() -> None:
        while True:
            if not _is_posix_parent_alive(parent_pid, initial_ppid):
                try:
                    server.shutdown()
                    server.server_close()
                except Exception:
                    _log.debug("Parent watchdog server shutdown failed", exc_info=True)
                os._exit(0)
            time.sleep(poll_interval)

    t = threading.Thread(target=_watch, name="pai-parent-watchdog", daemon=True)
    t.start()
    return t
