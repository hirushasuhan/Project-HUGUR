"""HUGUR Studio Pending Update Applicator.
Applies staged software update packages into immutable versioned release slots
(`releases/<version>/`) with cryptographic verification, atomic pointer switching
(`releases/current.json`), automatic rollback support, and cross-platform restart.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_MAX_UNCOMPRESSED_ZIP_BYTES = 250 * 1024 * 1024  # 250 MiB zip-bomb cap
_WIN32_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_WIN32_CREATE_NEW_PROCESS_GROUP = 0x00000200
_MAX_U32 = 4294967295


def no_window_kwargs(kwargs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Lazily delegate to ``research.subprocess_win32.no_window_kwargs``."""
    try:
        from research.subprocess_win32 import no_window_kwargs as _no_window_kwargs

        return _no_window_kwargs(kwargs)
    except ImportError:
        try:
            from subprocess_win32 import no_window_kwargs as _no_window_kwargs  # type: ignore[no-redef]

            return _no_window_kwargs(kwargs)
        except ImportError:
            # Standalone fallback when apply_pending_update.py runs outside the repo tree.
            def no_window_kwargs(
                inner_kwargs: Optional[Dict[str, Any]] = None,
            ) -> Dict[str, Any]:
                out: Dict[str, Any] = dict(inner_kwargs or {})
                if sys.platform != "win32":
                    return out
                flags = int(out.get("creationflags") or 0)
                if flags & getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010):
                    return out
                out["creationflags"] = flags | getattr(
                    subprocess, "CREATE_NO_WINDOW", 0x08000000
                )
                if "startupinfo" not in out or out["startupinfo"] is None:
                    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
                    if startupinfo_cls is not None:
                        si = startupinfo_cls()
                        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
                        si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
                        out["startupinfo"] = si
                return out

            return no_window_kwargs(kwargs)


_PRERELEASE_IDENT_RE = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_STRICT_SEMVER_RE = re.compile(
    rf"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    rf"(?:-{_PRERELEASE_IDENT_RE}(?:\.{_PRERELEASE_IDENT_RE})*)?\Z"
)
_SAFE_VERSION_RE = _STRICT_SEMVER_RE

_FALLBACK_RESEARCH_DATA_FILES: Tuple[str, ...] = (
    "trust.json",
    "model_profiles.json",
    "catalog.json",
    "openui_spec.json",
    "agency_agents_catalog.json",
    "ecc_skills_catalog.json",
    "ecc_commands_catalog.json",
)


def _load_research_data_files(pai_dir: Path) -> Tuple[str, ...]:
    """Loads required research JSON filenames from packaging/release_artifacts.json with standalone fallback."""
    candidates = [
        pai_dir / "packaging" / "release_artifacts.json",
        Path(__file__).resolve().parent.parent / "packaging" / "release_artifacts.json",
    ]
    for manifest_path in candidates:
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            raw_list = data.get("research_data_files")
            if not isinstance(raw_list, list) or not raw_list:
                req = data.get("required_paths", {})
                if isinstance(req, dict) and isinstance(req.get("research_data"), list):
                    raw_list = [
                        str(p).split("/", 1)[1]
                        for p in req["research_data"]
                        if isinstance(p, str) and p.startswith("research/")
                    ]
            if not isinstance(raw_list, list) or not raw_list:
                continue
            validated = []
            for item in raw_list:
                if (
                    isinstance(item, str)
                    and item.endswith(".json")
                    and "/" not in item
                    and "\\" not in item
                    and ".." not in item
                    and item not in validated
                ):
                    validated.append(item)
            if validated:
                return tuple(validated)
        except Exception:
            continue
    return _FALLBACK_RESEARCH_DATA_FILES


def _is_valid_semver(v: Any) -> bool:
    """Return True only for strict SemVer 2.0.0 strings (no build metadata) safe as directory names."""
    if (
        not isinstance(v, str)
        or "+" in v
        or "/" in v
        or "\\" in v
        or ".." in v
        or "\x00" in v
        or not _STRICT_SEMVER_RE.fullmatch(v)
    ):
        return False
    core, sep, pre = v.partition("-")
    if any(int(p) > _MAX_U32 for p in core.split(".")):
        return False
    if sep:
        for ident in pre.split("."):
            if ident.isascii() and ident.isdigit() and int(ident) > _MAX_U32:
                return False
    return True


def _log_update(msg: str) -> None:
    """Prints and appends update diagnostics to ~/.pai/updates/apply.log."""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line)
    except Exception:
        pass
    try:
        log_dir = Path.home() / ".pai" / "updates"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "apply.log"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def is_safe_release_version(version: str) -> bool:
    """Return True only for canonical SemVer 2.0.0 strings safe for use as a release directory name."""
    if not isinstance(version, str):
        return False
    cleaned = version.strip()
    if not cleaned or len(cleaned) > 128:
        return False
    return _is_valid_semver(cleaned)


def get_pai_install_dir(fallback_to_repo_root: bool = True) -> Optional[Path]:
    """Resolve HUGUR / PAI installation root across Windows, macOS, and Linux."""
    for env_key in ("HUGUR_INSTALL_DIR", "PAI_INSTALL_DIR"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            return Path(env_val)

    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        for prog_name in ("HUGUR", "PAI"):
            cand = Path(local_app) / "Programs" / prog_name
            if cand.is_dir():
                return cand

    if sys.platform == "darwin":
        app_support = Path.home() / "Library" / "Application Support"
        for prog_name in ("HUGUR", "PAI"):
            cand = app_support / prog_name
            if cand.is_dir():
                return cand
    elif sys.platform != "win32":
        xdg_data = Path(
            os.environ.get("XDG_DATA_HOME", "").strip()
            or (Path.home() / ".local" / "share")
        )
        for prog_name in ("HUGUR", "PAI"):
            cand = xdg_data / prog_name
            if cand.is_dir():
                return cand

    if not fallback_to_repo_root:
        return None
    return Path(__file__).resolve().parent.parent


def _atomic_write_json(path: Path, obj: Any) -> None:
    """Atomically write JSON using a sibling temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, str(path))
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _find_trust_root(pai_dir: Path) -> Optional[Path]:
    """Locate directory containing trust.json."""
    candidates = [
        pai_dir / "research",
        pai_dir,
        Path(__file__).resolve().parent.parent / "research",
        Path(__file__).resolve().parent.parent,
    ]
    for c in candidates:
        if (c / "trust.json").is_file():
            return c
    return None


def _parse_semver(v: str) -> Tuple[int, int, int, str]:
    cleaned = str(v or "").strip()
    if not _is_valid_semver(cleaned):
        return (0, 0, 0, "")
    core, _, pre = cleaned.partition("-")
    maj, minr, pat = (int(p) for p in core.split("."))
    return (maj, minr, pat, pre)


def _semver_sort_key(v: str) -> Tuple[int, int, int, int, Tuple[Tuple[int, Any], ...]]:
    """SemVer 2.0.0 sort key handling dot-separated prerelease identifiers (beta.10 > beta.3, prerelease < stable)."""
    maj, minr, pat, pre = _parse_semver(v)
    is_stable = 1 if not pre else 0
    pre_parts: List[Tuple[int, Any]] = []
    if pre:
        for tok in pre.split("."):
            if tok.isascii() and tok.isdigit():
                pre_parts.append((0, int(tok)))
            else:
                pre_parts.append((1, tok))
    return (maj, minr, pat, is_stable, tuple(pre_parts))


def _is_version_downgrade(target_v: str, current_v: str) -> bool:
    """Returns True strictly when target_v < current_v (rollback)."""
    if not current_v:
        return False
    return _semver_sort_key(target_v) < _semver_sort_key(current_v)


def read_current_release(pai_dir: Path) -> Optional[Dict[str, Any]]:
    """Read and validate releases/current.json if present."""
    curr_json = pai_dir / "releases" / "current.json"
    if not curr_json.is_file():
        return None
    try:
        doc = json.loads(curr_json.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            return None
        ver = str(doc.get("version") or "").strip()
        if not is_safe_release_version(ver):
            return None
        prev_raw = doc.get("previous")
        prev = (
            str(prev_raw).strip()
            if isinstance(prev_raw, str) and prev_raw.strip()
            else None
        )
        if prev is not None and not is_safe_release_version(prev):
            prev = None
        return {"version": ver, "previous": prev, "raw": doc}
    except Exception:
        return None


def resolve_active_release_dir(pai_dir: Optional[Path] = None) -> Optional[Path]:
    """Return the active immutable release directory from releases/current.json, or None."""
    root = pai_dir or get_pai_install_dir()
    cur = read_current_release(root)
    if not cur:
        return None
    rel_dir = root / "releases" / cur["version"]
    if rel_dir.is_dir() and not rel_dir.is_symlink():
        return rel_dir
    return None


def _read_legacy_version(pai_dir: Path) -> str:
    """Read legacy VERSION file from ui/VERSION or VERSION under pai_dir."""
    for cand in (pai_dir / "ui" / "VERSION", pai_dir / "VERSION"):
        if cand.is_file():
            try:
                v = cand.read_text(encoding="utf-8").strip()
                if v:
                    return v
            except Exception:
                pass
    return ""


def _read_installed_version(pai_dir: Path) -> str:
    cur = read_current_release(pai_dir)
    if cur and cur.get("version"):
        return str(cur["version"])
    return _read_legacy_version(pai_dir)


def _read_highest_seen(pai_dir: Path) -> str:
    state_file = pai_dir / "state.json"
    if state_file.is_file():
        try:
            doc = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                v = str(doc.get("highest_seen") or "").strip()
                if v:
                    return v
        except Exception:
            pass
    return ""


def _update_highest_seen(pai_dir: Path, clean_v: str) -> None:
    """Monotonically advance state.json['highest_seen'] without ever lowering it."""
    existing = _read_highest_seen(pai_dir)
    if existing and _semver_sort_key(existing) >= _semver_sort_key(clean_v):
        new_highest = existing
    else:
        new_highest = clean_v
    _atomic_write_json(pai_dir / "state.json", {"highest_seen": new_highest})


def rollback_release(pai_dir: Optional[Path] = None) -> Optional[str]:
    """Atomically revert releases/current.json to `previous` without lowering highest_seen.

    Returns the restored version string on success, or None if no valid previous release exists.
    """
    root = pai_dir or get_pai_install_dir()
    cur = read_current_release(root)
    if not cur:
        return None
    prev = cur.get("previous")
    if not prev or not is_safe_release_version(prev):
        return None
    prev_dir = root / "releases" / prev
    if not prev_dir.is_dir() or prev_dir.is_symlink():
        return None
    _atomic_write_json(
        root / "releases" / "current.json",
        {
            "version": prev,
            "previous": None,
            "rolled_back_from": cur["version"],
            "updated_at": time.time(),
        },
    )
    _log_update(
        f"[ROLLBACK] Reverted active release from v{cur['version']} to v{prev}."
    )
    return prev


def prune_old_releases(pai_dir: Optional[Path] = None) -> List[str]:
    """Delete release slot directories other than the active and previous slots."""
    root = pai_dir or get_pai_install_dir()
    releases_dir = root / "releases"
    if not releases_dir.is_dir():
        return []
    cur = read_current_release(root)
    if not cur:
        return []
    keep = {cur["version"]}
    if cur.get("previous"):
        keep.add(cur["previous"])
    pruned: List[str] = []
    for entry in sorted(releases_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.is_symlink():
            continue
        if entry.name.startswith(".staging-"):
            continue
        if entry.name in keep:
            continue
        try:
            shutil.rmtree(entry)
            pruned.append(entry.name)
        except Exception as exc:
            _log_update(f"[WARN] Could not prune old release slot {entry.name}: {exc}")
    if pruned:
        _log_update(f"[PRUNE] Removed old release slots: {', '.join(pruned)}")
    return pruned


def _sha256_file(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _validate_zip_safety(zf: zipfile.ZipFile) -> None:
    """Rejects path traversal, symlinks, and oversized zip bombs before extraction."""
    total_size = 0
    for member in zf.namelist():
        norm = member.replace("\\", "/")
        if (
            ".." in norm.split("/")
            or norm.startswith("/")
            or re.match(r"^[A-Za-z]:", norm)
        ):
            raise ValueError(f"Illegal traversal entry in update archive: {member}")
        info = zf.getinfo(member)
        if (info.external_attr >> 16) & stat.S_IFLNK == stat.S_IFLNK:
            raise ValueError(f"Symlink rejected in update archive: {member}")
        total_size += max(0, int(info.file_size))
        if total_size > _MAX_UNCOMPRESSED_ZIP_BYTES:
            raise ValueError(
                f"Update archive exceeds uncompressed size cap ({total_size} > {_MAX_UNCOMPRESSED_ZIP_BYTES})"
            )


def _verify_archive_digest(
    zip_path: Path,
    manifest_path: Optional[str],
    expected_sha256: Optional[str],
) -> None:
    """Verifies downloaded zip integrity against expected_sha256 and/or release manifest.json."""
    actual_sha = _sha256_file(zip_path)
    actual_size = zip_path.stat().st_size

    if expected_sha256:
        if not hmac.compare_digest(actual_sha, str(expected_sha256).lower().strip()):
            raise ValueError(
                f"Update archive SHA-256 mismatch ({actual_sha[:12]} != {str(expected_sha256)[:12]})"
            )

    if manifest_path and Path(manifest_path).is_file():
        m_doc = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        files_map = m_doc.get("files") if isinstance(m_doc, dict) else None
        if isinstance(files_map, dict) and files_map:
            matched_meta: Optional[Dict[str, Any]] = files_map.get(zip_path.name)
            if matched_meta is None:
                for k_name, v_meta in files_map.items():
                    if str(k_name).endswith(".zip") and isinstance(v_meta, dict):
                        matched_meta = v_meta
                        break
            if isinstance(matched_meta, dict):
                m_sha = str(matched_meta.get("sha256", "")).lower().strip()
                m_size = matched_meta.get("size")
                if m_sha and not hmac.compare_digest(actual_sha, m_sha):
                    raise ValueError(
                        f"Manifest SHA-256 mismatch ({actual_sha[:12]} != {m_sha[:12]})"
                    )
                if isinstance(m_size, int) and m_size > 0 and actual_size != m_size:
                    raise ValueError(
                        f"Manifest file size mismatch ({actual_size} != {m_size})"
                    )


def _extract_zip_to_staging(zip_path: Path, staging_dir: Path) -> int:
    """Extract every member of a verified zip archive into staging_dir with streaming byte caps (fail-closed)."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        _extract_zip_bounded(zf, staging_dir, max_bytes=_MAX_UNCOMPRESSED_ZIP_BYTES)
        extracted_count = sum(
            1
            for info in zf.infolist()
            if not (info.is_dir() or info.filename.endswith("/"))
        )
    if extracted_count == 0:
        raise ValueError("Update archive contained no extractable files")
    return extracted_count


def _copy_dir_to_staging(src_dir: Path, staging_dir: Path) -> int:
    """Copy a verified directory release into staging_dir, rejecting symlinks."""
    copied_count = 0
    src_root = src_dir.resolve()
    staging_root = staging_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        dp = Path(dirpath)
        for dname in list(dirnames):
            cand_dir = dp / dname
            if cand_dir.is_symlink():
                raise ValueError(
                    f"Symlink directory rejected in staged release: {cand_dir}"
                )
        for fname in filenames:
            src_f = dp / fname
            if src_f.is_symlink():
                raise ValueError(f"Symlink file rejected in staged release: {src_f}")
            rel = src_f.relative_to(src_root)
            dst_f = (staging_dir / rel).resolve()
            if not dst_f.is_relative_to(staging_root):
                raise ValueError(f"Staged file escapes staging directory: {rel}")
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
            copied_count += 1
    if copied_count == 0:
        raise ValueError("Staged release directory contained no files")
    return copied_count


def _stamp_slot_metadata(staging_dir: Path, clean_v: str) -> None:
    """Stamp VERSION files and PAI_CURRENT_VERSION inside an unsigned CI release slot only."""
    (staging_dir / "VERSION").write_text(clean_v, encoding="utf-8")
    ui_dir = staging_dir / "ui"
    if ui_dir.is_dir():
        (ui_dir / "VERSION").write_text(clean_v, encoding="utf-8")
    desktop_ui = staging_dir / "desktop" / "ui"
    if desktop_ui.is_dir():
        (desktop_ui / "VERSION").write_text(clean_v, encoding="utf-8")
    for bpath in (
        staging_dir / "bridge_server.py",
        staging_dir / "desktop" / "bridge_server.py",
    ):
        if bpath.is_file():
            txt = bpath.read_text(encoding="utf-8")
            if "PAI_CURRENT_VERSION" in txt:
                txt = re.sub(
                    r'PAI_CURRENT_VERSION\s*=\s*["\'][^"\']+["\']',
                    f'PAI_CURRENT_VERSION = "{clean_v}"',
                    txt,
                )
                bpath.write_text(txt, encoding="utf-8")


def _activate_release_slot(
    pai_dir: Path,
    clean_v: str,
    pending_file: Path,
    staged_path: Optional[str],
    *,
    update_highest_seen: bool = True,
) -> None:
    """Atomically switch releases/current.json, optionally advance highest_seen, and clean up staging artifacts."""
    releases_dir = pai_dir / "releases"
    releases_dir.mkdir(parents=True, exist_ok=True)

    prev_slot: Optional[str] = None
    cur = read_current_release(pai_dir)
    if cur and cur["version"] != clean_v:
        prev_dir = releases_dir / cur["version"]
        if prev_dir.is_dir() and not prev_dir.is_symlink():
            prev_slot = cur["version"]

    _atomic_write_json(
        releases_dir / "current.json",
        {
            "version": clean_v,
            "previous": prev_slot,
            "updated_at": time.time(),
        },
    )
    if update_highest_seen:
        _update_highest_seen(pai_dir, clean_v)

    try:
        if pending_file.exists():
            pending_file.unlink()
    except Exception:
        pass

    if staged_path and os.path.isfile(staged_path):
        try:
            os.remove(staged_path)
            parent_dir = os.path.dirname(staged_path)
            if "pai_update_" in parent_dir:
                shutil.rmtree(parent_dir, ignore_errors=True)
        except Exception:
            pass


def _write_with_lock_retry(
    src_stream,
    dst_path: Path,
    *,
    max_bytes: Optional[int] = None,
    already_extracted: int = 0,
    chunk_size: int = 65536,
) -> int:
    """Writes an extracted archive entry in bounded chunks with backoff if Windows file handles are releasing."""
    cap = _MAX_UNCOMPRESSED_ZIP_BYTES if max_bytes is None else max_bytes
    if already_extracted > cap:
        raise ValueError(f"Update archive decompressed stream exceeds {cap} byte cap")
    last_err: Optional[Exception] = None
    for delay in (0.3, 0.7, 1.2):
        member_bytes = 0
        try:
            with open(dst_path, "wb") as dst:
                try:
                    while True:
                        chunk = src_stream.read(chunk_size)
                        if not chunk:
                            break
                        member_bytes += len(chunk)
                        if already_extracted + member_bytes > cap:
                            raise ValueError(
                                f"Update archive decompressed stream exceeds {cap} byte cap"
                            )
                        dst.write(chunk)
                except (ValueError, zipfile.BadZipFile):
                    dst.close()
                    try:
                        dst_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
            return member_bytes
        except PermissionError as exc:
            last_err = exc
            src_stream.seek(0)
            time.sleep(delay)
    if last_err:
        raise last_err
    return 0


def _extract_zip_bounded(
    zf: zipfile.ZipFile,
    dest_dir: Path,
    *,
    max_bytes: Optional[int] = None,
    chunk_size: int = 65536,
) -> int:
    """Extracts a ZIP archive into dest_dir using per-member path checks and a cumulative streaming byte cap."""
    cap = _MAX_UNCOMPRESSED_ZIP_BYTES if max_bytes is None else max_bytes
    _validate_zip_safety(zf)
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    total_extracted = 0
    for info in zf.infolist():
        member = info.filename
        raw_target = dest_resolved / member
        if raw_target.is_symlink():
            raise ValueError(
                f"Symlink target blocked during update extraction: {member}"
            )
        target_file = raw_target.resolve()
        if not target_file.is_relative_to(dest_resolved):
            raise ValueError(f"Extraction escape blocked in update archive: {member}")
        if info.is_dir() or member.endswith("/"):
            target_file.mkdir(parents=True, exist_ok=True)
            continue
        target_file.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src:
            total_extracted += _write_with_lock_retry(
                src,
                target_file,
                max_bytes=cap,
                already_extracted=total_extracted,
                chunk_size=chunk_size,
            )
    return total_extracted


def build_default_verification_status(pai_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Return baseline structured verification state before any package is staged."""
    base_dir = pai_dir or get_pai_install_dir()
    trust_root = _find_trust_root(base_dir)
    return {
        "verified": False,
        "mode": "idle",
        "signature": {
            "status": "pending",
            "label": "Not Checked",
            "detail": "No update package staged yet.",
        },
        "digest": {
            "status": "pending",
            "label": "Not Checked",
            "sha256": None,
            "detail": "No update payload hashed yet.",
        },
        "trust_root": {
            "status": "ready" if trust_root else "missing",
            "label": "Local Key Ready" if trust_root else "Trust Root Missing",
            "path": str(trust_root / "trust.json") if trust_root else None,
        },
        "error": None,
    }


def verify_staged_update(
    staged_path: Optional[str],
    *,
    pai_dir: Optional[Path] = None,
    manifest_path: Optional[str] = None,
    signature_path: Optional[str] = None,
    expected_sha256: Optional[str] = None,
    is_simulated: bool = False,
    require_signed: Optional[bool] = None,
    check_rollback: bool = True,
    require_digest_or_sig: bool = True,
) -> Dict[str, Any]:
    """Shared Ed25519, SHA-256, zip-safety, and trust-root verifier for bridge download staging and apply-time swap."""
    base_dir = pai_dir or get_pai_install_dir()
    trust_root = _find_trust_root(base_dir)
    allow_unsigned_dev = (
        os.environ.get("PAI_REQUIRE_SIGNED_UPDATE", "").strip() != "1"
        and os.environ.get("PAI_ALLOW_UNSIGNED_DEV_UPDATE", "").strip() == "1"
        and os.environ.get("PAI_ENV", "").strip().lower()
        in ("dev", "development", "test")
    )
    req_signed = (
        (not allow_unsigned_dev) if require_signed is None else bool(require_signed)
    )

    result: Dict[str, Any] = {
        "verified": False,
        "mode": "failed",
        "signature": {
            "status": "not_present",
            "label": "Not Present (Unsigned)",
            "detail": "No manifest.sig signature provided.",
        },
        "digest": {
            "status": "pending",
            "label": "Not Checked",
            "sha256": None,
            "detail": "",
        },
        "trust_root": {
            "status": "ready" if trust_root else "missing",
            "label": "Local Key Ready" if trust_root else "Trust Root Missing",
            "path": str(trust_root / "trust.json") if trust_root else None,
        },
        "error": None,
    }

    is_zip = bool(
        staged_path
        and os.path.isfile(str(staged_path))
        and str(staged_path).lower().endswith(".zip")
    )
    is_dir = bool(staged_path and os.path.isdir(str(staged_path)))

    if not is_zip and not is_dir:
        if is_simulated:
            result["verified"] = True
            result["mode"] = "simulated"
            result["signature"] = {
                "status": "simulated",
                "label": "Simulated (Dev Test)",
                "detail": "Developer simulation flow - no release signature checked.",
            }
            result["digest"] = {
                "status": "simulated",
                "label": "Simulated",
                "sha256": None,
                "detail": "Developer simulation flow - no archive payload hashed.",
            }
            return result
        result["error"] = f"Staged update archive missing or invalid: {staged_path}"
        result["digest"] = {
            "status": "failed",
            "label": "Missing Payload",
            "sha256": None,
            "detail": result["error"],
        }
        return result

    has_signature = bool(signature_path and os.path.isfile(str(signature_path)))
    has_manifest = bool(manifest_path and os.path.isfile(str(manifest_path)))
    if is_dir:
        if (Path(str(staged_path)) / "manifest.sig").is_file():
            has_signature = True
        if (Path(str(staged_path)) / "manifest.json").is_file():
            has_manifest = True
    elif is_zip:
        try:
            with zipfile.ZipFile(str(staged_path), "r") as zf_probe:
                _validate_zip_safety(zf_probe)
                members = set(zf_probe.namelist())
                if "manifest.sig" in members:
                    has_signature = True
                if "manifest.json" in members:
                    has_manifest = True
        except Exception as zip_err:
            result["error"] = f"Archive safety check failed: {zip_err}"
            result["digest"] = {
                "status": "failed",
                "label": "Archive Rejected",
                "sha256": None,
                "detail": result["error"],
            }
            return result

    actual_sha: Optional[str] = None
    if is_zip:
        try:
            actual_sha = _sha256_file(Path(str(staged_path)))
            result["digest"]["sha256"] = actual_sha
        except Exception as sha_err:
            result["error"] = f"Failed to hash staged archive: {sha_err}"
            result["digest"] = {
                "status": "failed",
                "label": "Hash Error",
                "sha256": None,
                "detail": result["error"],
            }
            return result

    if req_signed or has_signature:
        if not has_manifest:
            result["error"] = "Update rejected: missing manifest.json"
            result["signature"] = {
                "status": "failed",
                "label": "Verification Failed",
                "detail": result["error"],
            }
            return result
        if not has_signature:
            result["error"] = "Update rejected: missing manifest.sig Ed25519 signature"
            result["signature"] = {
                "status": "failed",
                "label": "Verification Failed",
                "detail": result["error"],
            }
            return result
        if not trust_root:
            result["error"] = (
                "Signed update required but trust.json trust root was not found."
            )
            result["signature"] = {
                "status": "failed",
                "label": "Verification Failed",
                "detail": result["error"],
            }
            result["trust_root"] = {
                "status": "missing",
                "label": "Trust Root Missing",
                "path": None,
            }
            return result
        try:
            try:
                from research.updater import Updater
            except ImportError:
                from updater import Updater
            updater = Updater(str(trust_root), str(base_dir), product="pai-desktop")
            verified_release = None
            if is_dir:
                verified_release = updater.verify_release(
                    str(staged_path), check_rollback=check_rollback
                )
            else:
                with tempfile.TemporaryDirectory() as verify_tmp:
                    with zipfile.ZipFile(str(staged_path), "r") as zf:
                        _extract_zip_bounded(
                            zf, Path(verify_tmp), max_bytes=_MAX_UNCOMPRESSED_ZIP_BYTES
                        )
                    if (
                        signature_path
                        and os.path.isfile(str(signature_path))
                        and not (Path(verify_tmp) / "manifest.sig").is_file()
                    ):
                        shutil.copy2(
                            str(signature_path), Path(verify_tmp) / "manifest.sig"
                        )
                    if (
                        manifest_path
                        and os.path.isfile(str(manifest_path))
                        and not (Path(verify_tmp) / "manifest.json").is_file()
                    ):
                        shutil.copy2(
                            str(manifest_path), Path(verify_tmp) / "manifest.json"
                        )
                    verified_release = updater.verify_release(
                        verify_tmp, check_rollback=check_rollback
                    )
            if is_zip and (
                expected_sha256
                or (manifest_path and os.path.isfile(str(manifest_path)))
            ):
                _verify_archive_digest(
                    Path(str(staged_path)), manifest_path, expected_sha256
                )
            result["verified"] = True
            result["mode"] = "ed25519_signed"
            result["verified_version"] = getattr(verified_release, "version", None)
            result["signature"] = {
                "status": "verified",
                "label": "Verified (Ed25519)",
                "detail": "Ed25519 manifest signature verified against trust.json.",
            }
            result["digest"] = {
                "status": "verified",
                "label": "Verified",
                "sha256": actual_sha,
                "detail": f"SHA-256 verified ({actual_sha[:12]}...)"
                if actual_sha
                else "Manifest file digests verified.",
            }
            result["trust_root"] = {
                "status": "verified",
                "label": "Trust Root Verified",
                "path": str(trust_root / "trust.json"),
            }
            return result
        except Exception as verif_err:
            result["error"] = f"Signed update verification failed: {verif_err}"
            result["signature"] = {
                "status": "failed",
                "label": "Verification Failed",
                "detail": str(verif_err),
            }
            return result

    if is_zip:
        has_digest_anchor = bool(
            expected_sha256 or (manifest_path and os.path.isfile(str(manifest_path)))
        )
        if require_digest_or_sig and not has_digest_anchor:
            result["error"] = (
                "Update archive lacks both SHA-256 digest and Ed25519 signature."
            )
            result["digest"] = {
                "status": "failed",
                "label": "Missing Digest",
                "sha256": actual_sha,
                "detail": result["error"],
            }
            return result
        try:
            if has_digest_anchor:
                _verify_archive_digest(
                    Path(str(staged_path)), manifest_path, expected_sha256
                )
            result["verified"] = True
            result["mode"] = "sha256_unsigned"
            result["signature"] = {
                "status": "not_present",
                "label": "Not Present (Unsigned)",
                "detail": "Release archive does not include manifest.sig; verified via SHA-256 digest only.",
            }
            result["digest"] = {
                "status": "verified",
                "label": "Verified",
                "sha256": actual_sha,
                "detail": f"SHA-256 verified ({actual_sha[:12]}...)"
                if actual_sha
                else "SHA-256 verified.",
            }
            return result
        except Exception as dig_err:
            result["error"] = f"Archive digest verification failed: {dig_err}"
            result["digest"] = {
                "status": "failed",
                "label": "Digest Mismatch",
                "sha256": actual_sha,
                "detail": str(dig_err),
            }
            return result

    # Unsigned directory (non-zip) with require_signed=False
    result["verified"] = True
    result["mode"] = "sha256_unsigned"
    result["digest"] = {
        "status": "not_checked",
        "label": "Directory Payload",
        "sha256": None,
        "detail": "Staged directory without manifest.sig.",
    }
    return result


class _UpdateTransaction:
    """Tracks backups and newly created files so any extraction/sync failure rolls back cleanly."""

    def __init__(self, pai_dir: Path) -> None:
        self.pai_dir = pai_dir
        self.tx_dir = Path(tempfile.mkdtemp(prefix=".pai_update_tx_", dir=str(pai_dir)))
        self.stage_dir = self.tx_dir / "stage"
        self.backup_dir = self.tx_dir / "backup"
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.backups: Dict[str, Tuple[Path, Path]] = {}
        self.created_files: List[Path] = []
        self._created_keys: set[str] = set()
        self.created_dirs: List[Path] = []
        self._created_dir_keys: set[str] = set()

    @staticmethod
    def _path_key(path: Path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def _ensure_parent_dirs(self, dst_path: Path) -> None:
        missing: List[Path] = []
        cur = dst_path.parent
        while not cur.exists() and cur != cur.parent:
            missing.append(cur)
            cur = cur.parent
        for d in reversed(missing):
            d.mkdir(exist_ok=True)
            d_key = self._path_key(d)
            if d_key not in self._created_dir_keys:
                self._created_dir_keys.add(d_key)
                self.created_dirs.append(d)

    def copy_file(self, src_path: Path, dst_path: Path) -> None:
        if not src_path.is_file() or dst_path.is_symlink():
            return
        if dst_path.exists():
            try:
                if src_path.resolve() == dst_path.resolve():
                    return
            except Exception:
                pass

        dst_key = self._path_key(dst_path)
        if dst_key not in self.backups and dst_key not in self._created_keys:
            if dst_path.exists():
                backup_path = (
                    self.backup_dir / f"{len(self.backups):06d}_{dst_path.name}"
                )
                shutil.copy2(dst_path, backup_path)
                self.backups[dst_key] = (dst_path, backup_path)
            else:
                self._ensure_parent_dirs(dst_path)
                self._created_keys.add(dst_key)
                self.created_files.append(dst_path)

        with open(src_path, "rb") as src_stream:
            _write_with_lock_retry(src_stream, dst_path)
        try:
            shutil.copystat(src_path, dst_path)
        except OSError:
            pass

    def copy_tree(self, src_dir: Path, dst_dir: Path) -> None:
        if not src_dir.is_dir():
            return
        for item in sorted(src_dir.rglob("*")):
            if item.is_file():
                rel = item.relative_to(src_dir)
                self.copy_file(item, dst_dir / rel)

    def rollback(self) -> None:
        for dst_path, backup_path in self.backups.values():
            try:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_path, dst_path)
            except Exception as rb_err:
                _log_update(f"[WARN] Rollback could not restore {dst_path}: {rb_err}")

        for new_file in reversed(self.created_files):
            try:
                if new_file.exists() or new_file.is_symlink():
                    new_file.unlink()
            except Exception as rb_err:
                _log_update(
                    f"[WARN] Rollback could not remove created file {new_file}: {rb_err}"
                )

        for new_dir in reversed(self.created_dirs):
            try:
                if new_dir.is_dir():
                    new_dir.rmdir()
            except OSError:
                pass

    def cleanup(self) -> None:
        shutil.rmtree(self.tx_dir, ignore_errors=True)


def check_and_apply_pending() -> bool:
    """Checks pending_update.json, enforces integrity/Ed25519 checks, stages into
    `releases/<version>/`, and atomically switches `releases/current.json`."""
    pai_dir = get_pai_install_dir()
    pending_file = pai_dir / "pending_update.json"
    if not pending_file.is_file():
        return False

    try:
        data = json.loads(pending_file.read_text(encoding="utf-8"))
    except Exception as e:
        _log_update(f"[WARN] Malformed pending_update.json: {e}")
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False

    raw_target = data.get("target_version")
    if not _is_valid_semver(raw_target):
        _log_update(
            f"[REJECTED] Invalid target_version in pending_update.json: {raw_target!r}"
        )
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False
    target_version = raw_target
    clean_v = raw_target
    staged_path = data.get("staged_path")
    manifest_path = data.get("manifest_path")
    signature_path = data.get("signature_path")
    expected_sha256 = data.get("expected_sha256")
    is_simulated = bool(data.get("is_simulated", False))
    _log_update(f"[+] Applying pending update to v{clean_v} from {staged_path}...")

    installed_ver = _read_installed_version(pai_dir)
    highest_seen = _read_highest_seen(pai_dir)
    if (installed_ver and _is_version_downgrade(clean_v, installed_ver)) or (
        highest_seen and _is_version_downgrade(clean_v, highest_seen)
    ):
        _log_update(
            f"[REJECTED] Rollback blocked: target v{clean_v} < installed v{installed_ver or 'none'} "
            f"/ highest_seen v{highest_seen or 'none'}"
        )
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False

    # Mandatory Ed25519 signature verification by default.
    # Unsigned fallback is only permitted under an explicit non-production developer override.
    allow_unsigned_dev = (
        os.environ.get("PAI_REQUIRE_SIGNED_UPDATE", "").strip() != "1"
        and os.environ.get("PAI_ALLOW_UNSIGNED_DEV_UPDATE", "").strip() == "1"
        and os.environ.get("PAI_ENV", "").strip().lower()
        in ("dev", "development", "test")
    )
    require_signed = not allow_unsigned_dev
    trust_root = _find_trust_root(pai_dir)

    if is_simulated and not allow_unsigned_dev:
        _log_update(
            f"[REJECTED] Simulated update to v{clean_v} blocked outside explicit dev/test mode."
        )
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False
    # Reject missing staged zips unless this is explicitly a simulated developer flow
    is_zip = bool(
        staged_path
        and os.path.isfile(staged_path)
        and str(staged_path).lower().endswith(".zip")
    )
    is_dir = bool(staged_path and os.path.isdir(staged_path))
    if not is_zip and not is_dir:
        if not is_simulated:
            _log_update(
                f"[REJECTED] Staged update archive missing or invalid: {staged_path}"
            )
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        if require_signed or not allow_unsigned_dev:
            _log_update(
                f"[REJECTED] Simulated update for v{clean_v} rejected because signed updates are required."
            )
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        releases_dir = pai_dir / "releases"
        releases_dir.mkdir(parents=True, exist_ok=True)
        sim_dir = releases_dir / clean_v
        sim_dir.mkdir(parents=True, exist_ok=True)
        (sim_dir / "VERSION").write_text(clean_v, encoding="utf-8")
        _activate_release_slot(
            pai_dir,
            clean_v,
            pending_file,
            staged_path,
            update_highest_seen=False,
        )
        _log_update(f"[SUCCESS] Simulated update applied cleanly for v{clean_v}.")
        return True

    verif = verify_staged_update(
        staged_path,
        pai_dir=pai_dir,
        manifest_path=manifest_path,
        signature_path=signature_path,
        expected_sha256=expected_sha256,
        is_simulated=is_simulated,
        require_signed=require_signed,
        check_rollback=True,
        require_digest_or_sig=True,
    )
    if not verif.get("verified"):
        _log_update(
            f"[REJECTED] {verif.get('error') or 'Staged update verification failed.'}"
        )
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False

    signed_mode = verif.get("mode") == "ed25519_signed"
    updater_instance = None
    if signed_mode:
        if not trust_root:
            _log_update(
                "[REJECTED] Signed update required but trust.json trust root was not found."
            )
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        try:
            try:
                from research.updater import Updater
            except ImportError:
                from updater import Updater
            updater_instance = Updater(
                str(trust_root), str(pai_dir), product="pai-desktop"
            )
        except Exception as verif_err:
            _log_update(f"[REJECTED] Signed update verification failed: {verif_err}")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False

        verified_version = verif.get("verified_version")
        if not isinstance(verified_version, str) or not _is_valid_semver(
            verified_version
        ):
            _log_update(
                f"[REJECTED] Signed manifest returned invalid version: {verified_version!r}"
            )
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        if verified_version != target_version:
            _log_update(
                f"[REJECTED] Signed manifest version {verified_version!r} does not match "
                f"pending_update.json target_version {target_version!r}"
            )
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        clean_v = verified_version

    # Stage into immutable releases/<version>/ without touching active files
    releases_dir = pai_dir / "releases"
    releases_dir.mkdir(parents=True, exist_ok=True)
    dest_dir = releases_dir / clean_v

    cur = read_current_release(pai_dir)
    if dest_dir.exists() and cur and cur["version"] == clean_v:
        _log_update(
            f"[REJECTED] Release slot v{clean_v} is already active; refusing in-place overwrite."
        )
        return False

    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".staging-{clean_v}-", dir=str(releases_dir))
    )
    try:
        if is_zip:
            _extract_zip_to_staging(Path(staged_path), staging_dir)
            if signed_mode:
                if (
                    signature_path
                    and os.path.isfile(str(signature_path))
                    and not (staging_dir / "manifest.sig").is_file()
                ):
                    shutil.copy2(signature_path, staging_dir / "manifest.sig")
                if (
                    manifest_path
                    and os.path.isfile(str(manifest_path))
                    and not (staging_dir / "manifest.json").is_file()
                ):
                    shutil.copy2(manifest_path, staging_dir / "manifest.json")
        else:
            _copy_dir_to_staging(Path(staged_path), staging_dir)

        if signed_mode and updater_instance is not None:
            # TOCTOU: re-verify the exact staged directory before atomic promotion
            staged_verified = updater_instance.verify_release(
                str(staging_dir), check_rollback=True
            )
            if getattr(staged_verified, "version", None) != clean_v:
                raise ValueError(
                    f"Staged signed manifest version {getattr(staged_verified, 'version', None)!r} "
                    f"does not match verified version {clean_v!r}"
                )
        elif not signed_mode:
            _stamp_slot_metadata(staging_dir, clean_v)

        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        os.replace(str(staging_dir), str(dest_dir))
    except Exception as exc:
        _log_update(f"[ERROR] Failed staging release v{clean_v}: {exc}")
        shutil.rmtree(staging_dir, ignore_errors=True)
        # Preserve pending_update.json and leave releases/current.json unchanged on mid-extraction failure
        return False

    _activate_release_slot(
        pai_dir,
        clean_v,
        pending_file,
        staged_path,
        update_highest_seen=not is_simulated,
    )
    _log_update(f"[SUCCESS] HUGUR Studio release slot v{clean_v} activated atomically!")
    return True


def _is_pid_running(pid: int) -> bool:
    if pid <= 1:
        return False
    if sys.platform == "win32":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                **no_window_kwargs({"text": True}),
            )
            return str(pid) in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_pid(pid: Optional[int], timeout: float = 2.5) -> None:
    """Cross-platform termination of a recorded PID (never terminates self or init)."""
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                **no_window_kwargs({"capture_output": True}),
            )
        except Exception:
            pass
        return

    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        if not _is_pid_running(pid):
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _parse_positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _terminate_posix_pid(pid: int, wait_seconds: float = 3.0) -> None:
    """Terminates a POSIX process with SIGTERM, waits for exit, and falls back to SIGKILL."""
    if pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError as exc:
        _log_update(f"[WARN] Permission denied sending SIGTERM to PID {pid}: {exc}")
        return

    wnohang = getattr(os, "WNOHANG", None)
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline:
        if wnohang is not None:
            try:
                waited_pid, _ = os.waitpid(pid, wnohang)
                if waited_pid == pid:
                    return
            except ChildProcessError:
                pass
            except OSError:
                pass

        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            return
        time.sleep(0.1)

    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        os.kill(pid, sigkill)
    except (ProcessLookupError, PermissionError):
        return


def _terminate_processes(
    app_pid: Optional[int],
    bridge_pid: Optional[int],
    bridge_port: Optional[int],
) -> None:
    """Stops recorded app and bridge processes across Windows and POSIX platforms."""
    self_pid = os.getpid()
    pids: List[int] = []
    for candidate in (app_pid, bridge_pid):
        if (
            isinstance(candidate, int)
            and candidate > 0
            and candidate != self_pid
            and candidate not in pids
        ):
            pids.append(candidate)
    if sys.platform == "win32":
        for pid in pids:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                **no_window_kwargs({"capture_output": True}),
            )
        if isinstance(bridge_port, int) and bridge_port > 0:
            try:
                out = subprocess.check_output(
                    ["netstat", "-ano", "-p", "tcp"],
                    **no_window_kwargs({"text": True}),
                )
                port_suffix = f":{bridge_port}"
                for line in out.splitlines():
                    parts = line.strip().split()
                    if (
                        len(parts) >= 5
                        and parts[1].endswith(port_suffix)
                        and parts[3] == "LISTENING"
                    ):
                        try:
                            pid = int(parts[4])
                            if pid > 0 and pid != self_pid:
                                subprocess.run(
                                    ["taskkill", "/F", "/PID", str(pid)],
                                    **no_window_kwargs({"capture_output": True}),
                                )
                        except ValueError:
                            pass
            except Exception:
                pass
    else:
        for pid in pids:
            _terminate_posix_pid(pid)


def _spawn_detached(cmd: List[str], cwd: Path) -> None:
    kwargs: Dict[str, Any] = {"cwd": str(cwd)}
    if sys.platform == "win32":
        kwargs["creationflags"] = _WIN32_CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **no_window_kwargs(kwargs))


def _relaunch_application(pai_dir: Path, launch_exe: Optional[str]) -> bool:
    """Relaunches HUGUR Studio using launch_exe first, then platform binary and Python fallbacks."""
    if launch_exe:
        launch_path = Path(launch_exe)
        if (
            sys.platform == "darwin"
            and launch_path.suffix == ".app"
            and launch_path.is_dir()
        ):
            _spawn_detached(["open", str(launch_path)], cwd=pai_dir)
            return True
        if launch_path.is_file():
            _spawn_detached([str(launch_path)], cwd=pai_dir)
            return True

    if sys.platform == "win32":
        for exe_name in ("hugur-desktop.exe", "pai-desktop.exe"):
            exe_target = pai_dir / exe_name
            if exe_target.is_file():
                _spawn_detached([str(exe_target)], cwd=pai_dir)
                return True
    elif sys.platform == "darwin":
        for app_bundle in (
            pai_dir / "HUGUR Studio.app",
            Path("/Applications/HUGUR Studio.app"),
            Path.home() / "Applications" / "HUGUR Studio.app",
        ):
            if app_bundle.is_dir():
                _spawn_detached(["open", str(app_bundle)], cwd=pai_dir)
                return True
        for bin_cand in (
            pai_dir / "hugur-desktop",
            pai_dir / "pai-desktop",
            pai_dir / "bin" / "hugur-desktop",
        ):
            if bin_cand.is_file():
                _spawn_detached([str(bin_cand)], cwd=pai_dir)
                return True
    else:
        for bin_cand in (
            pai_dir / "hugur-desktop",
            pai_dir / "pai-desktop",
            pai_dir / "bin" / "hugur-desktop",
        ):
            if bin_cand.is_file():
                _spawn_detached([str(bin_cand)], cwd=pai_dir)
                return True

    py_target = (
        pai_dir / "python" / "pythonw.exe"
        if sys.platform == "win32"
        else Path(sys.executable)
    )
    if not py_target.is_file():
        py_target = Path(sys.executable)

    desktop_launcher = pai_dir / "desktop" / "desktop_launcher.py"
    flat_launcher = pai_dir / "desktop_launcher.py"
    shim_launcher = pai_dir / "research" / "desktop_launcher.py"

    if desktop_launcher.is_file():
        _spawn_detached([str(py_target), "-m", "desktop.desktop_launcher"], cwd=pai_dir)
        return True
    if flat_launcher.is_file():
        _spawn_detached([str(py_target), str(flat_launcher)], cwd=pai_dir)
        return True
    if shim_launcher.is_file():
        _spawn_detached(
            [str(py_target), "-m", "research.desktop_launcher"], cwd=pai_dir
        )
        return True

    _log_update("[WARN] No relaunch binary or desktop_launcher.py found after update.")
    return False


def _resolve_relaunch_command(
    pai_dir: Path,
    launch_exe: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> Optional[List[str]]:
    """Resolve the cross-platform command to relaunch HUGUR Studio after an update."""
    plat = platform_name or sys.platform

    if launch_exe:
        exe_path = Path(launch_exe)
        if plat == "darwin" and exe_path.suffix == ".app" and exe_path.is_dir():
            return ["open", "-n", str(exe_path)]
        if exe_path.is_file():
            return [str(exe_path)]

    if plat == "win32":
        for name in ("hugur-desktop.exe", "pai-desktop.exe"):
            cand = pai_dir / name
            if cand.is_file():
                return [str(cand)]
    elif plat == "darwin":
        for app_cand in (
            pai_dir / "HUGUR Studio.app",
            Path("/Applications/HUGUR Studio.app"),
        ):
            if app_cand.is_dir():
                return ["open", "-n", str(app_cand)]
        for bin_name in ("hugur-desktop", "pai-desktop"):
            cand = pai_dir / bin_name
            if cand.is_file():
                return [str(cand)]
    else:
        for bin_name in ("hugur-desktop", "pai-desktop", "HUGUR Studio.AppImage"):
            cand = pai_dir / bin_name
            if cand.is_file():
                return [str(cand)]

    # Fallback: launch desktop_launcher.py from active release slot first, then legacy install
    active_rel = resolve_active_release_dir(pai_dir)
    launcher_candidates: List[Path] = []
    if active_rel is not None:
        launcher_candidates.extend(
            [
                active_rel / "desktop" / "desktop_launcher.py",
                active_rel / "desktop_launcher.py",
            ]
        )
    launcher_candidates.extend(
        [
            pai_dir / "desktop" / "desktop_launcher.py",
            pai_dir / "desktop_launcher.py",
            pai_dir / "research" / "desktop_launcher.py",
        ]
    )

    py_target = (
        pai_dir / "python" / "pythonw.exe"
        if plat == "win32"
        else pai_dir / "python" / "bin" / "python3"
    )
    py_bin = str(py_target) if py_target.is_file() else sys.executable

    for lc in launcher_candidates:
        if lc.is_file():
            return [py_bin, str(lc)]

    return None


def apply_and_restart(grace_seconds: float = 1.8) -> bool:
    """Waits for previous app/bridge processes to exit, applies update atomically, and relaunches HUGUR Studio."""
    pai_dir = get_pai_install_dir()
    bridge_pid: Optional[int] = None
    app_pid: Optional[int] = None
    launch_exe: Optional[str] = None

    pending_file = pai_dir / "pending_update.json"
    if pending_file.is_file():
        try:
            meta = json.loads(pending_file.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                bp = meta.get("bridge_pid")
                ap = meta.get("app_pid")
                le = meta.get("launch_exe")
                bridge_pid = bp if isinstance(bp, int) else None
                app_pid = ap if isinstance(ap, int) else None
                launch_exe = (
                    str(le).strip() if isinstance(le, str) and le.strip() else None
                )
        except Exception:
            pass

    # Allow UI brief window to invoke app_window_exit cleanly, then terminate recorded PIDs
    if grace_seconds > 0:
        time.sleep(grace_seconds)

    _terminate_pid(app_pid)
    _terminate_pid(bridge_pid)

    if sys.platform == "win32" and app_pid is None:
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", "hugur-desktop.exe"],
                **no_window_kwargs({"capture_output": True}),
            )
            subprocess.run(
                ["taskkill", "/F", "/IM", "pai-desktop.exe"],
                **no_window_kwargs({"capture_output": True}),
            )
            time.sleep(0.4)
        except Exception as exc:
            _log_update(f"[WARN] Windows fallback process cleanup failed: {exc}")

    applied = check_and_apply_pending()

    # Launch HUGUR Studio cleanly after release-slot activation finishes
    if grace_seconds > 0:
        time.sleep(0.3)

    cmd = _resolve_relaunch_command(pai_dir, launch_exe=launch_exe)
    if cmd:
        popen_kwargs: Dict[str, Any] = {"cwd": str(pai_dir)}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = (
                _WIN32_CREATE_BREAKAWAY_FROM_JOB | _WIN32_CREATE_NEW_PROCESS_GROUP
            )
        else:
            popen_kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **no_window_kwargs(popen_kwargs))

    return applied


if __name__ == "__main__":
    if "--restart" in sys.argv:
        apply_and_restart()
    else:
        check_and_apply_pending()
