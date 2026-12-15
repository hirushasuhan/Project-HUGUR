"""HUGUR Studio Pending Update Applicator.
Applies staged software update packages (cryptographic verification + atomic file swap) and restarts the application.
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
_STRICT_SEMVER_RE = re.compile(r"\A[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?\Z")


def _is_valid_semver(v: Any) -> bool:
    """Return True only for strict SemVer strings without path traversal or injection characters."""
    return isinstance(v, str) and ".." not in v and bool(_STRICT_SEMVER_RE.fullmatch(v))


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


def get_pai_install_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        for prog_name in ("HUGUR", "PAI"):
            cand = Path(local_app) / "Programs" / prog_name
            if cand.is_dir():
                return cand
    return Path(__file__).resolve().parent.parent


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
    cleaned = str(v or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?", cleaned)
    if not m:
        return (0, 0, 0, "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or "")


def _is_version_downgrade(target_v: str, current_v: str) -> bool:
    """Returns True strictly when target_v < current_v (rollback)."""
    if not current_v:
        return False
    t_maj, t_min, t_pat, t_pre = _parse_semver(target_v)
    c_maj, c_min, c_pat, c_pre = _parse_semver(current_v)
    if (t_maj, t_min, t_pat) != (c_maj, c_min, c_pat):
        return (t_maj, t_min, t_pat) < (c_maj, c_min, c_pat)
    if t_pre and not c_pre:
        return True
    if not t_pre and c_pre:
        return False
    if t_pre and c_pre:
        return t_pre < c_pre
    return False


def _read_installed_version(pai_dir: Path) -> str:
    for cand in (pai_dir / "ui" / "VERSION", pai_dir / "VERSION"):
        if cand.is_file():
            try:
                v = cand.read_text(encoding="utf-8").strip()
                if v:
                    return v
            except Exception:
                pass
    curr_json = pai_dir / "releases" / "current.json"
    if curr_json.is_file():
        try:
            v = str(json.loads(curr_json.read_text(encoding="utf-8")).get("version", "")).strip()
            if v:
                return v
        except Exception:
            pass
    return ""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _validate_zip_safety(zf: zipfile.ZipFile) -> None:
    """Rejects path traversal, symlinks, and oversized zip bombs before extraction."""
    total_size = 0
    for member in zf.namelist():
        norm = member.replace("\\", "/")
        if ".." in norm.split("/") or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
            raise ValueError(f"Illegal traversal entry in update archive: {member}")
        info = zf.getinfo(member)
        if (info.external_attr >> 16) & stat.S_IFLNK == stat.S_IFLNK:
            raise ValueError(f"Symlink rejected in update archive: {member}")
        total_size += max(0, int(info.file_size))
        if total_size > _MAX_UNCOMPRESSED_ZIP_BYTES:
            raise ValueError(f"Update archive exceeds uncompressed size cap ({total_size} > {_MAX_UNCOMPRESSED_ZIP_BYTES})")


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
            raise ValueError(f"Update archive SHA-256 mismatch ({actual_sha[:12]} != {str(expected_sha256)[:12]})")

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
                    raise ValueError(f"Manifest SHA-256 mismatch ({actual_sha[:12]} != {m_sha[:12]})")
                if isinstance(m_size, int) and m_size > 0 and actual_size != m_size:
                    raise ValueError(f"Manifest file size mismatch ({actual_size} != {m_size})")


def _copy_if_different(src: Path, dst: Path) -> None:
    if not src.is_file() or dst.is_symlink():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        try:
            if src.resolve() == dst.resolve():
                return
        except Exception:
            pass
    shutil.copy2(src, dst)


def _write_with_lock_retry(
    src_stream,
    dst_path: Path,
    *,
    max_bytes: int = _MAX_UNCOMPRESSED_ZIP_BYTES,
    already_extracted: int = 0,
    chunk_size: int = 65536,
) -> int:
    """Writes an extracted archive entry in bounded chunks with backoff if Windows file handles are releasing."""
    if already_extracted > max_bytes:
        raise ValueError(
            f"Update archive decompressed stream exceeds {max_bytes} byte cap"
        )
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
                        if already_extracted + member_bytes > max_bytes:
                            raise ValueError(
                                f"Update archive decompressed stream exceeds {max_bytes} byte cap"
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
    max_bytes: int = _MAX_UNCOMPRESSED_ZIP_BYTES,
    chunk_size: int = 65536,
) -> int:
    """Extracts a ZIP archive into dest_dir using per-member path checks and a cumulative streaming byte cap."""
    _validate_zip_safety(zf)
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    total_extracted = 0
    for info in zf.infolist():
        member = info.filename
        raw_target = dest_resolved / member
        if raw_target.is_symlink():
            raise ValueError(f"Symlink target blocked during update extraction: {member}")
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
                max_bytes=max_bytes,
                already_extracted=total_extracted,
                chunk_size=chunk_size,
            )
    return total_extracted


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
                backup_path = self.backup_dir / f"{len(self.backups):06d}_{dst_path.name}"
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
                _log_update(f"[WARN] Rollback could not remove created file {new_file}: {rb_err}")

        for new_dir in reversed(self.created_dirs):
            try:
                if new_dir.is_dir():
                    new_dir.rmdir()
            except OSError:
                pass

    def cleanup(self) -> None:
        shutil.rmtree(self.tx_dir, ignore_errors=True)


def check_and_apply_pending() -> bool:
    """Checks pending_update.json, enforces archive integrity/Ed25519 checks, and swaps files atomically."""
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
        _log_update(f"[REJECTED] Invalid target_version in pending_update.json: {raw_target!r}")
        try:
            pending_file.unlink()
        except Exception:
            pass
        return False
    target_version = raw_target
    staged_path = data.get("staged_path")
    manifest_path = data.get("manifest_path")
    signature_path = data.get("signature_path")
    expected_sha256 = data.get("expected_sha256")
    is_simulated = bool(data.get("is_simulated", False))
    _log_update(f"[+] Applying pending update to v{target_version} from {staged_path}...")

    installed_ver = _read_installed_version(pai_dir)
    if installed_ver and _is_version_downgrade(target_version, installed_ver):
        _log_update(f"[REJECTED] Rollback blocked: target v{target_version} < installed v{installed_ver}")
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
        and os.environ.get("PAI_ENV", "").strip().lower() in ("dev", "development", "test")
    )
    require_signed = not allow_unsigned_dev
    trust_root = _find_trust_root(pai_dir)

    # Reject missing staged zips unless this is explicitly a simulated developer flow
    is_zip = bool(staged_path and os.path.isfile(staged_path) and str(staged_path).lower().endswith(".zip"))
    is_dir = bool(staged_path and os.path.isdir(staged_path))
    if not is_zip and not is_dir:
        if not is_simulated:
            _log_update(f"[REJECTED] Staged update archive missing or invalid: {staged_path}")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        # Simulated test flow
        clean_v = target_version.lstrip("vV")
        _finalize_version_metadata(pai_dir, clean_v, pending_file, staged_path)
        _log_update(f"[SUCCESS] Simulated update applied cleanly for v{clean_v}.")
        return True

    # Cryptographic verification:
    # - Always enforce full Ed25519 + Constitution check via Updater.verify_release by default.
    # - Unsigned zip fallback is disabled unless an explicit non-production developer override is active.
    has_signature = bool(signature_path and os.path.isfile(str(signature_path)))
    if is_dir and (Path(staged_path) / "manifest.sig").is_file():
        has_signature = True
    elif is_zip:
        try:
            with zipfile.ZipFile(staged_path, "r") as zf_probe:
                _validate_zip_safety(zf_probe)
                if "manifest.sig" in zf_probe.namelist():
                    has_signature = True
        except Exception as zip_err:
            _log_update(f"[REJECTED] Archive safety check failed: {zip_err}")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False

    if require_signed or has_signature:
        if not trust_root:
            _log_update("[REJECTED] Signed update required but trust.json trust root was not found.")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        try:
            try:
                from research.updater import Updater, UpdateRejected
            except ImportError:
                from updater import Updater, UpdateRejected
            updater = Updater(str(trust_root), str(pai_dir), product="pai-desktop")
            if is_dir:
                updater.verify_release(staged_path, check_rollback=True)
            else:
                with tempfile.TemporaryDirectory() as verify_tmp:
                    with zipfile.ZipFile(staged_path, "r") as zf:
                        _extract_zip_bounded(zf, Path(verify_tmp), max_bytes=_MAX_UNCOMPRESSED_ZIP_BYTES)
                    if signature_path and os.path.isfile(str(signature_path)) and not (Path(verify_tmp) / "manifest.sig").is_file():
                        shutil.copy2(signature_path, Path(verify_tmp) / "manifest.sig")
                    if manifest_path and os.path.isfile(str(manifest_path)) and not (Path(verify_tmp) / "manifest.json").is_file():
                        shutil.copy2(manifest_path, Path(verify_tmp) / "manifest.json")
                    updater.verify_release(verify_tmp, check_rollback=True)
        except Exception as verif_err:
            _log_update(f"[REJECTED] Signed update verification failed: {verif_err}")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
    elif is_zip and allow_unsigned_dev:
        # Explicit non-production developer override: require SHA-256 and/or manifest.json match
        if not expected_sha256 and not (manifest_path and os.path.isfile(str(manifest_path))):
            _log_update("[REJECTED] Update archive lacks both SHA-256 digest and Ed25519 signature.")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False
        try:
            _verify_archive_digest(Path(staged_path), manifest_path, expected_sha256)
        except Exception as dig_err:
            _log_update(f"[REJECTED] Archive digest verification failed: {dig_err}")
            try:
                pending_file.unlink()
            except Exception:
                pass
            return False

    success = False
    if is_zip:
        tx: Optional[_UpdateTransaction] = None
        try:
            tx = _UpdateTransaction(pai_dir)
            extracted_rel_paths: List[Path] = []
            with zipfile.ZipFile(staged_path, "r") as zf:
                _validate_zip_safety(zf)
                pai_resolved = pai_dir.resolve()
                stage_resolved = tx.stage_dir.resolve()
                total_extracted = 0
                for member in zf.namelist():
                    if member.endswith("/"):
                        continue
                    parts = [p for p in member.replace("\\", "/").split("/") if p and p != "."]
                    if not parts:
                        continue
                    rel_path = Path(*parts)
                    raw_target = pai_resolved / rel_path
                    if raw_target.is_symlink():
                        continue
                    target_file = raw_target.resolve()
                    if not target_file.is_relative_to(pai_resolved):
                        raise ValueError(f"Extraction escape blocked in update archive: {member}")
                    stage_file = (stage_resolved / rel_path).resolve()
                    if not stage_file.is_relative_to(stage_resolved):
                        raise ValueError(f"Extraction escape blocked in update archive: {member}")
                    stage_file.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src:
                        total_extracted += _write_with_lock_retry(
                            src,
                            stage_file,
                            max_bytes=_MAX_UNCOMPRESSED_ZIP_BYTES,
                            already_extracted=total_extracted,
                        )
                    extracted_rel_paths.append(rel_path)

            for rel_path in extracted_rel_paths:
                tx.copy_file(tx.stage_dir / rel_path, pai_dir / rel_path)

            # Sync extracted UI files to canonical UI directories (never overwrite root release manifest.json with PWA manifest.json)
            for fname in [
                "index.html",
                "splash.html",
                "splash.js",
                "style.css",
                "app.js",
                "manifest.json",
                "mcp_app_host.js",
                "openui_host.js",
                "openui_theme.css",
                "VERSION",
            ]:
                src_f = pai_dir / "ui" / fname
                if fname != "manifest.json" and not src_f.is_file():
                    src_f = pai_dir / fname
                if src_f.is_file():
                    ui_targets = [pai_dir / "ui"]
                    if (pai_dir / "desktop").is_dir():
                        ui_targets.append(pai_dir / "desktop" / "ui")
                    if fname != "manifest.json" and ((pai_dir / "index.html").is_file() or (pai_dir / "app.js").is_file()):
                        ui_targets.append(pai_dir)
                    for d in ui_targets:
                        tx.copy_file(src_f, d / fname)
            ui_assets_src = pai_dir / "ui" / "assets"
            if ui_assets_src.is_dir():
                if (pai_dir / "desktop" / "ui").is_dir():
                    tx.copy_tree(ui_assets_src, pai_dir / "desktop" / "ui" / "assets")
                if (pai_dir / "assets").is_dir():
                    tx.copy_tree(ui_assets_src, pai_dir / "assets")

            # Sync backend launcher, bridge, and applicator to desktop/ if present
            if (pai_dir / "desktop").is_dir():
                for bf in ["bridge_server.py", "desktop_launcher.py", "apply_pending_update.py"]:
                    tx.copy_file(pai_dir / bf, pai_dir / "desktop" / bf)

            # Sync updated research/*.py and data files into flat top-level install dir if present
            if (pai_dir / "research").is_dir() and (pai_dir / "agent_core.py").is_file():
                for py_f in sorted((pai_dir / "research").glob("*.py")):
                    tx.copy_file(py_f, pai_dir / py_f.name)
                for data_name in (
                    "model_profiles.json",
                    "catalog.json",
                    "trust.json",
                    "openui_spec.json",
                    "agency_agents_catalog.json",
                    "ecc_skills_catalog.json",
                    "ecc_commands_catalog.json",
                ):
                    src_data = pai_dir / "research" / data_name
                    if src_data.is_file():
                        tx.copy_file(src_data, pai_dir / data_name)

            success = True
            _log_update(f"[OK] Successfully extracted and deployed v{target_version} update files.")
        except Exception as exc:
            _log_update(f"[ERROR] Failed extracting/deploying update zip, rolling back: {exc}")
            if tx is not None:
                tx.rollback()
            return False
        finally:
            if tx is not None:
                tx.cleanup()
    elif is_dir:
        success = True

    if success:
        clean_v = target_version.lstrip("vV")
        _finalize_version_metadata(pai_dir, clean_v, pending_file, staged_path)
        _log_update(f"[SUCCESS] HUGUR Studio has been updated to v{clean_v}!")
        return True

    return False


def _finalize_version_metadata(
    pai_dir: Path,
    clean_v: str,
    pending_file: Path,
    staged_path: Optional[str],
) -> None:
    """Updates VERSION files, PAI_CURRENT_VERSION constants, releases/current.json, and temp artifacts."""
    if not _is_valid_semver(clean_v):
        raise ValueError(f"Invalid target version: {clean_v!r}")
    for v_dir in [pai_dir / "ui", pai_dir]:
        if v_dir == pai_dir or v_dir.is_dir():
            try:
                (v_dir / "VERSION").write_text(clean_v, encoding="utf-8")
            except Exception:
                pass

    for bpath in [
        pai_dir / "bridge_server.py",
        pai_dir / "desktop" / "bridge_server.py",
    ]:
        if bpath.is_file():
            try:
                txt = bpath.read_text(encoding="utf-8")
                if "PAI_CURRENT_VERSION" in txt:
                    txt = re.sub(r'PAI_CURRENT_VERSION\s*=\s*["\'][^"\']+["\']', f'PAI_CURRENT_VERSION = "{clean_v}"', txt)
                    bpath.write_text(txt, encoding="utf-8")
            except Exception:
                pass

    try:
        rel_dir = pai_dir / "releases"
        rel_dir.mkdir(parents=True, exist_ok=True)
        (rel_dir / "current.json").write_text(
            json.dumps({"version": clean_v, "updated_at": time.time()}, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass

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
        if isinstance(candidate, int) and candidate > 0 and candidate != self_pid and candidate not in pids:
            pids.append(candidate)

    if sys.platform == "win32":
        try:
            flags = 0x08000000  # CREATE_NO_WINDOW
            for pid in pids:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], creationflags=flags, capture_output=True)
            subprocess.run(["taskkill", "/F", "/IM", "hugur-desktop.exe"], creationflags=flags, capture_output=True)
            subprocess.run(["taskkill", "/F", "/IM", "pai-desktop.exe"], creationflags=flags, capture_output=True)

            target_port = bridge_port if isinstance(bridge_port, int) and bridge_port > 0 else 8765
            port_suffix = f":{target_port}"
            out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], creationflags=flags, text=True)
            for line in out.splitlines():
                parts = line.strip().split()
                if len(parts) >= 5 and parts[1].endswith(port_suffix) and parts[3] == "LISTENING":
                    try:
                        pid = int(parts[4])
                        if pid > 0 and pid != self_pid:
                            subprocess.run(["taskkill", "/F", "/PID", str(pid)], creationflags=flags, capture_output=True)
                    except ValueError:
                        pass
            time.sleep(0.6)
        except Exception as exc:
            _log_update(f"[WARN] Windows process teardown encountered error: {exc}")
    else:
        for pid in pids:
            _terminate_posix_pid(pid)


def _spawn_detached(cmd: List[str], cwd: Path) -> None:
    kwargs: Dict[str, Any] = {"cwd": str(cwd)}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def _relaunch_application(pai_dir: Path, launch_exe: Optional[str]) -> bool:
    """Relaunches HUGUR Studio using launch_exe first, then platform binary and Python fallbacks."""
    if launch_exe:
        launch_path = Path(launch_exe)
        if sys.platform == "darwin" and launch_path.suffix == ".app" and launch_path.is_dir():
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
        for bin_cand in (pai_dir / "hugur-desktop", pai_dir / "pai-desktop", pai_dir / "bin" / "hugur-desktop"):
            if bin_cand.is_file():
                _spawn_detached([str(bin_cand)], cwd=pai_dir)
                return True
    else:
        for bin_cand in (pai_dir / "hugur-desktop", pai_dir / "pai-desktop", pai_dir / "bin" / "hugur-desktop"):
            if bin_cand.is_file():
                _spawn_detached([str(bin_cand)], cwd=pai_dir)
                return True

    py_target = pai_dir / "python" / "pythonw.exe" if sys.platform == "win32" else Path(sys.executable)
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
        _spawn_detached([str(py_target), "-m", "research.desktop_launcher"], cwd=pai_dir)
        return True

    _log_update("[WARN] No relaunch binary or desktop_launcher.py found after update.")
    return False


def apply_and_restart() -> None:
    """Waits for previous app process to exit, applies update cleanly, and relaunches HUGUR Studio."""
    pai_dir = get_pai_install_dir()
    pending_meta: Dict[str, Any] = {}
    pending_file = pai_dir / "pending_update.json"
    if pending_file.is_file():
        try:
            loaded = json.loads(pending_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                pending_meta = loaded
        except Exception:
            pending_meta = {}

    app_pid = _parse_positive_int(pending_meta.get("app_pid"))
    bridge_pid = _parse_positive_int(pending_meta.get("bridge_pid"))
    bridge_port = _parse_positive_int(pending_meta.get("bridge_port"))
    launch_exe = str(pending_meta.get("launch_exe") or "").strip() or None

    # Allow UI ~1.5s to invoke app_window_exit cleanly, then terminate lingering handles
    time.sleep(1.8)

    _terminate_processes(app_pid=app_pid, bridge_pid=bridge_pid, bridge_port=bridge_port)

    check_and_apply_pending()

    # Launch HUGUR Studio cleanly after file swap finishes
    time.sleep(0.4)
    _relaunch_application(pai_dir, launch_exe)


if __name__ == "__main__":
    if "--restart" in sys.argv:
        apply_and_restart()
    else:
        check_and_apply_pending()
