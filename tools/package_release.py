#!/usr/bin/env python3
"""
PAI Release Packaging Utility (ADR-005 Compliant).

Deterministic, cross-platform packaging for PAI Desktop and Core binaries,
generating release zip archives, cryptographic SHA-256 digests, and ADR-005 manifests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

# Ensure UTF-8 console output on Windows runners
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent


def sha256_file(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def find_binary(search_paths: list[Path], name: str) -> Path | None:
    for p in search_paths:
        if p.is_file():
            print(f"  [Found {name}]: {p} ({p.stat().st_size:,} bytes)")
            return p
    return None


def make_zip(source_dir: Path, zip_dest: Path) -> None:
    print(f"  [Compressing] {source_dir.name} -> {zip_dest.name}...")
    with zipfile.ZipFile(zip_dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(source_dir):
            for file in files:
                abs_path = Path(root) / file
                rel_path = abs_path.relative_to(source_dir)
                zf.write(abs_path, arcname=str(rel_path))


def validate_ui_version(repo_root: Path, expected_version: str) -> Path:
    ui_version = repo_root / "desktop" / "ui" / "VERSION"
    if not ui_version.is_file():
        raise FileNotFoundError(f"Canonical UI VERSION file not found: {ui_version}")
    actual_version = ui_version.read_text(encoding="utf-8").strip()
    if actual_version != expected_version:
        raise ValueError(
            f"Version mismatch in desktop/ui/VERSION: expected '{expected_version}', found '{actual_version}'"
        )
    return ui_version


def _parse_sha256sums(checksums_path: Path) -> dict[str, str]:
    if not checksums_path.is_file():
        raise FileNotFoundError(f"Missing checksum file: {checksums_path}")
    entries: dict[str, str] = {}
    for lineno, raw_line in enumerate(checksums_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS.txt line {lineno}: {raw_line!r}")
        digest, filename = parts[0].lower(), parts[1].strip()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"Invalid SHA-256 digest on line {lineno} of SHA256SUMS.txt: {digest!r}")
        entries[filename] = digest
    if not entries:
        raise ValueError(f"SHA256SUMS.txt is empty: {checksums_path}")
    return entries


def _validate_zip_archive(
    zip_path: Path,
    version: str,
    expected_core_binaries: tuple[str, ...] = (),
) -> None:
    if not zip_path.is_file():
        raise FileNotFoundError(f"Expected release archive missing: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise ValueError(f"Corrupt zip member '{bad_member}' in {zip_path.name}")

        infos = zf.infolist()
        if not infos:
            raise ValueError(f"Release archive is empty: {zip_path.name}")

        members_by_norm: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in norm.split("/") or (len(norm) >= 2 and norm[1] == ":"):
                raise ValueError(f"Unsafe zip member path '{info.filename}' in {zip_path.name}")
            if not info.is_dir():
                members_by_norm[norm] = info

        required_entries = [
            "hugur-desktop.exe",
            "pai-desktop.exe",
            "manifest.json",
            "VERSION",
            "ui/VERSION",
        ]
        for core_bin in expected_core_binaries:
            required_entries.append(f"core/{core_bin}")
            required_entries.append(f"bin/{core_bin}")

        missing = [entry for entry in required_entries if entry not in members_by_norm]
        if missing:
            raise ValueError(f"Missing required entries in {zip_path.name}: {', '.join(missing)}")

        has_native_launchers = "bin/hugur.exe" in members_by_norm and "bin/pai.exe" in members_by_norm
        has_cmd_shims = "bin/hugur.cmd" in members_by_norm and "bin/pai.cmd" in members_by_norm
        if not (has_native_launchers or has_cmd_shims):
            raise ValueError(
                f"Missing CLI launchers in {zip_path.name}: expected bin/hugur.exe & bin/pai.exe (or .cmd shims)"
            )

        for ver_entry in ("VERSION", "ui/VERSION"):
            archived_ver = zf.read(members_by_norm[ver_entry]).decode("utf-8").strip()
            if archived_ver != version:
                raise ValueError(
                    f"Version mismatch in {zip_path.name}:{ver_entry}: expected '{version}', found '{archived_ver}'"
                )

        try:
            internal_manifest = json.loads(zf.read(members_by_norm["manifest.json"]).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Invalid manifest.json in {zip_path.name}: {exc}") from exc

        if internal_manifest.get("version") != version:
            raise ValueError(
                f"Version mismatch in {zip_path.name}:manifest.json: "
                f"expected '{version}', found {internal_manifest.get('version')!r}"
            )
        if internal_manifest.get("tag") != f"v{version}":
            raise ValueError(
                f"Tag mismatch in {zip_path.name}:manifest.json: "
                f"expected 'v{version}', found {internal_manifest.get('tag')!r}"
            )

        manifest_files = internal_manifest.get("files")
        if not isinstance(manifest_files, dict) or not manifest_files:
            raise ValueError(f"Empty or invalid 'files' map in {zip_path.name}:manifest.json")

        for req_bin in ("hugur-desktop.exe", "pai-desktop.exe"):
            if req_bin not in manifest_files:
                raise ValueError(f"Required binary '{req_bin}' missing from {zip_path.name}:manifest.json")

        for rel_path, meta in manifest_files.items():
            if rel_path not in members_by_norm:
                raise ValueError(f"Manifest entry '{rel_path}' not found in {zip_path.name}")
            data = zf.read(members_by_norm[rel_path])
            actual_size = len(data)
            actual_sha = hashlib.sha256(data).hexdigest().lower()
            if meta.get("size") != actual_size:
                raise ValueError(
                    f"Size mismatch for '{rel_path}' in {zip_path.name}: "
                    f"manifest={meta.get('size')}, actual={actual_size}"
                )
            if str(meta.get("sha256", "")).lower() != actual_sha:
                raise ValueError(
                    f"SHA-256 mismatch for '{rel_path}' in {zip_path.name}: "
                    f"manifest={meta.get('sha256')}, actual={actual_sha}"
                )


def smoke_check_release_artifacts(
    output_dir: Path,
    version: str,
    *,
    expected_core_binaries: tuple[str, ...] = (),
) -> None:
    """Validate packaged zip structure, required binaries, manifest.json, and SHA256SUMS.txt."""
    print("  [Smoke Check] Validating packaged release archives, manifests, and SHA-256 digests...")
    payload_name = f"pai-payload-{version}-win-x64.zip"
    desktop_name = f"pai-desktop-{version}-win-x64.zip"
    expected_archives = (payload_name, desktop_name)

    checksums = _parse_sha256sums(output_dir / "SHA256SUMS.txt")
    for archive_name in expected_archives:
        if archive_name not in checksums:
            raise ValueError(f"SHA256SUMS.txt missing entry for '{archive_name}'")

    for filename, expected_digest in checksums.items():
        target = output_dir / filename
        if not target.is_file():
            raise FileNotFoundError(f"SHA256SUMS.txt references missing file: {target}")
        actual_digest = sha256_file(target)
        if actual_digest != expected_digest:
            raise ValueError(
                f"SHA-256 mismatch for '{filename}': "
                f"SHA256SUMS.txt={expected_digest}, actual={actual_digest}"
            )

    manifest_path = output_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing release manifest: {manifest_path}")
    outer_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if outer_manifest.get("version") != version:
        raise ValueError(
            f"Version mismatch in {manifest_path.name}: "
            f"expected '{version}', found {outer_manifest.get('version')!r}"
        )
    outer_files = outer_manifest.get("files")
    if not isinstance(outer_files, dict):
        raise ValueError(f"Invalid 'files' section in {manifest_path.name}")

    for archive_name in expected_archives:
        archive_path = output_dir / archive_name
        meta = outer_files.get(archive_name)
        if not isinstance(meta, dict):
            raise ValueError(f"{manifest_path.name} missing entry for '{archive_name}'")
        actual_sha = checksums[archive_name]
        actual_size = archive_path.stat().st_size
        if str(meta.get("sha256", "")).lower() != actual_sha:
            raise ValueError(
                f"SHA-256 mismatch in {manifest_path.name} for '{archive_name}': "
                f"manifest={meta.get('sha256')}, actual={actual_sha}"
            )
        if meta.get("size") != actual_size:
            raise ValueError(
                f"Size mismatch in {manifest_path.name} for '{archive_name}': "
                f"manifest={meta.get('size')}, actual={actual_size}"
            )
        _validate_zip_archive(archive_path, version, expected_core_binaries=expected_core_binaries)

    print("  [Smoke Check] PASS: Zip structure, required binaries, manifests, and SHA-256 digests confirmed.")


def package_release(version: str, channel: str, output_dir: Path, repo_root: Path = REPO_ROOT) -> None:
    print("=" * 64)
    print(f"  [Packaging] HUGUR AI Release v{version} ({channel})")
    print("=" * 64)

    validate_ui_version(repo_root, version)

    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = output_dir / f"pai-desktop-v{version}-win-x64"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    # 1. Locate hugur-desktop.exe (prefer new binary, fallback to pai-desktop.exe)
    desktop_candidates = [
        repo_root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
        repo_root / "desktop" / "target" / "release" / "hugur-desktop.exe",
        repo_root / "desktop" / "hugur-desktop.exe",
        repo_root / "desktop" / "src-tauri" / "target" / "release" / "pai-desktop.exe",
        repo_root / "desktop" / "target" / "release" / "pai-desktop.exe",
        repo_root / "target" / "release" / "pai-desktop.exe",
        repo_root / "desktop" / "pai-desktop.exe",
    ]
    desktop_bin = find_binary(desktop_candidates, "hugur-desktop.exe / pai-desktop.exe")
    if not desktop_bin:
        raise FileNotFoundError(
            f"Could not find hugur-desktop.exe or pai-desktop.exe in any expected path:\n"
            + "\n".join(str(p) for p in desktop_candidates)
        )
    shutil.copy2(desktop_bin, staging_dir / "hugur-desktop.exe")
    shutil.copy2(desktop_bin, staging_dir / "pai-desktop.exe")

    # 2. Locate hugur-core.exe & pai-core.exe (bundled if present)
    core_dir = staging_dir / "core"
    hugur_core_bin = find_binary(
        [
            repo_root / "core" / "target" / "release" / "hugur-core.exe",
            repo_root / "core" / "hugur-core.exe",
            repo_root / "target" / "release" / "hugur-core.exe",
        ],
        "hugur-core.exe",
    )
    pai_core_bin = find_binary(
        [
            repo_root / "core" / "target" / "release" / "pai-core.exe",
            repo_root / "core" / "pai-core.exe",
            repo_root / "target" / "release" / "pai-core.exe",
        ],
        "pai-core.exe",
    )
    expected_core_binaries: list[str] = []
    if hugur_core_bin or pai_core_bin:
        core_dir.mkdir(parents=True, exist_ok=True)
        if hugur_core_bin:
            shutil.copy2(hugur_core_bin, core_dir / "hugur-core.exe")
            expected_core_binaries.append("hugur-core.exe")
        if pai_core_bin:
            shutil.copy2(pai_core_bin, core_dir / "pai-core.exe")
            expected_core_binaries.append("pai-core.exe")

    # 3. Copy canonical UI directory
    ui_src = repo_root / "desktop" / "ui"
    if not ui_src.is_dir():
        raise FileNotFoundError(f"Canonical UI directory not found: {ui_src}")
    ui_version = validate_ui_version(repo_root, version)
    shutil.copytree(ui_src, staging_dir / "ui", dirs_exist_ok=True)
    shutil.copy2(ui_version, staging_dir / "VERSION")

    # 4. Copy Assets directory (prefer ui/assets, fallback to desktop/assets)
    assets_src = ui_src / "assets"
    if not assets_src.is_dir():
        assets_src = repo_root / "desktop" / "assets"
    if assets_src.is_dir():
        shutil.copytree(assets_src, staging_dir / "assets", dirs_exist_ok=True)

    # 5. Copy bridge_server.py & root files
    for fname in ["bridge_server.py", "apply_pending_update.py", "launch_desktop.bat", "desktop_launcher.py"]:
        src_f = repo_root / "desktop" / fname
        if src_f.is_file():
            shutil.copy2(src_f, staging_dir / fname)

    for bin_name in ("pai_folder_picker.exe", "pai_ui_agent.exe"):
        helper_exe = repo_root / "desktop" / "bin" / bin_name
        if helper_exe.is_file():
            (staging_dir / "bin").mkdir(parents=True, exist_ok=True)
            shutil.copy2(helper_exe, staging_dir / "bin" / bin_name)

    # 5a. Bundle native CLI launchers (bin/hugur.exe, bin/pai.exe), core binary (bin/pai-core.exe), and PATH helper
    bin_dir = staging_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if pai_core_bin:
        shutil.copy2(pai_core_bin, bin_dir / "pai-core.exe")
    if hugur_core_bin:
        shutil.copy2(hugur_core_bin, bin_dir / "hugur-core.exe")

    try:
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from packaging.build_launcher import build_launcher

        built_pai_exe = build_launcher(bin_dir / "pai.exe")
        shutil.copy2(built_pai_exe, bin_dir / "hugur.exe")
        print(f"  [Built Native CLI Launchers]: bin/hugur.exe & bin/pai.exe ({built_pai_exe.stat().st_size:,} bytes)")
    except Exception as launcher_err:
        print(f"  [WARN] Native CLI launcher build skipped ({launcher_err}); writing CMD shims as fallback")
        for cli_name, script_name in (("hugur.cmd", "hugur.py"), ("pai.cmd", "pai.py")):
            (bin_dir / cli_name).write_text(
                f'@echo off\r\nsetlocal\r\n"%~dp0..\\python\\python.exe" -B "%~dp0..\\research\\{script_name}" %*\r\n',
                encoding="utf-8",
            )

    update_path_ps1 = repo_root / "packaging" / "update_path.ps1"
    if update_path_ps1.is_file():
        (staging_dir / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(update_path_ps1, staging_dir / "tools" / "update_path.ps1")

    # 5b. Copy Python engine modules (`research/`) and trust metadata (excluding tests/caches)
    research_src = repo_root / "research"
    if research_src.is_dir():
        research_dst = staging_dir / "research"
        research_dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(research_src.iterdir()):
            if item.is_file() and (
                item.suffix == ".py"
                or item.name in {
                    "trust.json",
                    "model_profiles.json",
                    "catalog.json",
                    "agency_agents_catalog.json",
                    "ecc_skills_catalog.json",
                    "ecc_commands_catalog.json",
                }
            ):
                shutil.copy2(item, research_dst / item.name)
    const_src = repo_root / "docs" / "CONSTITUTION.md"
    if const_src.is_file():
        (staging_dir / "docs").mkdir(parents=True, exist_ok=True)
        shutil.copy2(const_src, staging_dir / "docs" / "CONSTITUTION.md")

    # 5c. Generate per-file ADR-005 runtime manifest.json inside staging_dir for native launcher verification
    runtime_files: dict[str, dict[str, object]] = {}
    for root_dir, _, files in os.walk(staging_dir):
        for fname in sorted(files):
            if fname == "manifest.json":
                continue
            fpath = Path(root_dir) / fname
            rel_posix = fpath.relative_to(staging_dir).as_posix()
            runtime_files[rel_posix] = {
                "size": fpath.stat().st_size,
                "sha256": sha256_file(fpath),
            }
    (staging_dir / "manifest.json").write_text(
        json.dumps(
            {
                "format": 1,
                "product": "hugur",
                "version": version,
                "tag": f"v{version}",
                "platform": "win-x64",
                "files": runtime_files,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    # 6. Create Zip Archives
    payload_zip = output_dir / f"pai-payload-{version}-win-x64.zip"
    desktop_zip = output_dir / f"pai-desktop-{version}-win-x64.zip"

    make_zip(staging_dir, payload_zip)
    shutil.copy2(payload_zip, desktop_zip)

    # 7. Compute Checksums & Manifest
    hash_payload = sha256_file(payload_zip)
    hash_desktop = sha256_file(desktop_zip)
    size_payload = payload_zip.stat().st_size
    size_desktop = desktop_zip.stat().st_size

    manifest_data = {
        "format": 1,
        "product": "pai-desktop",
        "version": version,
        "channel": channel,
        "release_date": time.strftime("%Y-%m-%d"),
        "files": {
            f"pai-payload-{version}-win-x64.zip": {
                "sha256": hash_payload,
                "size": size_payload,
            },
            f"pai-desktop-{version}-win-x64.zip": {
                "sha256": hash_desktop,
                "size": size_desktop,
            },
        },
    }

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

    checksums_path = output_dir / "SHA256SUMS.txt"
    checksums_content = (
        f"{hash_payload}  pai-payload-{version}-win-x64.zip\n"
        f"{hash_desktop}  pai-desktop-{version}-win-x64.zip\n"
    )
    checksums_path.write_text(checksums_content, encoding="utf-8")

    # 8. Smoke-check packaged archives, manifests, and SHA-256 digests
    smoke_check_release_artifacts(
        output_dir,
        version,
        expected_core_binaries=tuple(expected_core_binaries),
    )

    print(f"\n[OK] Release artifacts created successfully in {output_dir}")
    print(f"  - {payload_zip.name} ({size_payload:,} bytes, sha256: {hash_payload[:16]}...)")
    print(f"  - {desktop_zip.name} ({size_desktop:,} bytes, sha256: {hash_desktop[:16]}...)")
    print(f"  - {manifest_path.name}")
    print(f"  - {checksums_path.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Package PAI Desktop release artifacts.")
    parser.add_argument("--version", "-v", required=True, help="Release version (e.g. 1.3.0)")
    parser.add_argument("--channel", "-c", default="stable", help="Release channel (stable|beta)")
    parser.add_argument("--output-dir", "-o", default="dist", help="Output directory")

    args = parser.parse_args()
    version = args.version.lstrip("vV")
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = REPO_ROOT / output_dir

    package_release(version, args.channel, output_dir)


if __name__ == "__main__":
    main()
