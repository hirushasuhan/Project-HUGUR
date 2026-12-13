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
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_release_version import normalize_version, verify_release_versions

REQUIRED_ARCHIVE_MEMBERS = (
    "hugur-desktop.exe",
    "pai-desktop.exe",
    "manifest.json",
    "VERSION",
)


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


def smoke_test_release(version: str, output_dir: Path) -> None:
    """Validate packaged zip archives, required contents, manifest, and SHA256SUMS.txt."""
    expected_zips = [
        f"pai-payload-{version}-win-x64.zip",
        f"pai-desktop-{version}-win-x64.zip",
    ]
    checksums_path = output_dir / "SHA256SUMS.txt"
    manifest_path = output_dir / "manifest.json"

    if not checksums_path.is_file():
        raise FileNotFoundError(f"Missing checksum file: {checksums_path}")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing release manifest: {manifest_path}")

    # Parse SHA256SUMS.txt
    recorded_sums: dict[str, str] = {}
    for line_no, raw_line in enumerate(checksums_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or len(parts[0]) != 64:
            raise ValueError(f"Malformed SHA256SUMS.txt entry on line {line_no}: {raw_line!r}")
        digest, fname = parts[0].lower(), parts[1]
        recorded_sums[fname] = digest

    # Parse outer manifest.json
    outer_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if outer_manifest.get("version") != version:
        raise ValueError(
            f"Outer manifest.json version mismatch: expected '{version}', found '{outer_manifest.get('version')}'"
        )
    outer_files = outer_manifest.get("files", {})

    for zip_name in expected_zips:
        zip_path = output_dir / zip_name
        if not zip_path.is_file():
            raise FileNotFoundError(f"Missing packaged archive: {zip_path}")

        if zip_name not in recorded_sums:
            raise ValueError(f"Archive '{zip_name}' missing from SHA256SUMS.txt")

        actual_sha = sha256_file(zip_path)
        if actual_sha != recorded_sums[zip_name]:
            raise ValueError(
                f"SHA-256 mismatch for {zip_name}: SHA256SUMS.txt has {recorded_sums[zip_name]}, "
                f"computed {actual_sha}"
            )

        manifest_entry = outer_files.get(zip_name)
        if not isinstance(manifest_entry, dict):
            raise ValueError(f"Archive '{zip_name}' missing from outer manifest.json")
        if manifest_entry.get("sha256") != actual_sha:
            raise ValueError(
                f"Outer manifest.json SHA-256 mismatch for {zip_name}: "
                f"manifest has {manifest_entry.get('sha256')}, computed {actual_sha}"
            )
        if manifest_entry.get("size") != zip_path.stat().st_size:
            raise ValueError(
                f"Outer manifest.json size mismatch for {zip_name}: "
                f"manifest has {manifest_entry.get('size')}, actual {zip_path.stat().st_size}"
            )

        # Open archive, test CRC integrity, verify required binaries and inner manifest.json
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise RuntimeError(f"Corrupted member '{bad_member}' detected in {zip_name}")

            member_map = {info.filename.replace("\\", "/"): info for info in zf.infolist()}
            for required in REQUIRED_ARCHIVE_MEMBERS:
                if required not in member_map:
                    raise ValueError(f"Required entry '{required}' missing from {zip_name}")
                if member_map[required].file_size <= 0:
                    raise ValueError(f"Required entry '{required}' is empty in {zip_name}")

            inner_version = zf.read(member_map["VERSION"]).decode("utf-8").strip().lstrip("vV")
            if inner_version != version:
                raise ValueError(
                    f"VERSION inside {zip_name} mismatch: expected '{version}', found '{inner_version}'"
                )

            inner_manifest = json.loads(zf.read(member_map["manifest.json"]).decode("utf-8"))
            if inner_manifest.get("version") != version:
                raise ValueError(
                    f"Inner manifest.json version mismatch in {zip_name}: "
                    f"expected '{version}', found '{inner_manifest.get('version')}'"
                )
            inner_files = inner_manifest.get("files")
            if not isinstance(inner_files, dict) or not inner_files:
                raise ValueError(f"Inner manifest.json in {zip_name} has no file entries")
            for rel_path, meta in inner_files.items():
                if rel_path not in member_map:
                    raise ValueError(
                        f"Inner manifest.json entry '{rel_path}' missing from {zip_name}"
                    )
                if isinstance(meta, dict) and "size" in meta:
                    if member_map[rel_path].file_size != meta["size"]:
                        raise ValueError(
                            f"Size mismatch for '{rel_path}' in {zip_name}: "
                            f"manifest={meta['size']}, zip={member_map[rel_path].file_size}"
                        )

    print(f"  [Smoke Test PASS] Checked both archives, required binaries, manifest.json, and SHA256SUMS.txt")


def package_release(
    version: str,
    channel: str,
    output_dir: Path,
    repo_root: Path = REPO_ROOT,
) -> None:
    version = normalize_version(version)
    print("=" * 64)
    print(f"  [Packaging] HUGUR AI Release v{version} ({channel})")
    print("=" * 64)

    # 0. Fail closed if repository version metadata (including desktop/ui/VERSION) does not match
    versions_ok, _, _, version_errors = verify_release_versions(
        expected_version=version,
        repo_root=repo_root,
        include_core_crate=False,
    )
    if not versions_ok:
        raise ValueError(
            "Release version mismatch detected before packaging:\n  - "
            + "\n  - ".join(version_errors)
        )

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
    if hugur_core_bin or pai_core_bin:
        core_dir.mkdir(parents=True, exist_ok=True)
        if hugur_core_bin:
            shutil.copy2(hugur_core_bin, core_dir / "hugur-core.exe")
        if pai_core_bin:
            shutil.copy2(pai_core_bin, core_dir / "pai-core.exe")

    # 3. Copy canonical UI directory
    ui_src = repo_root / "desktop" / "ui"
    if not ui_src.is_dir():
        raise FileNotFoundError(f"Canonical UI directory not found: {ui_src}")
    shutil.copytree(ui_src, staging_dir / "ui", dirs_exist_ok=True)
    ui_version = ui_src / "VERSION"
    if not ui_version.is_file():
        raise FileNotFoundError(f"Required UI VERSION file not found: {ui_version}")
    ui_version_val = ui_version.read_text(encoding="utf-8").strip().lstrip("vV")
    if ui_version_val != version:
        raise ValueError(
            f"desktop/ui/VERSION mismatch: expected '{version}', found '{ui_version_val}'"
        )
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
    checksums_path.write_text(checksums_content, encoding="utf-8", newline="\n")

    # 8. Post-packaging smoke test
    smoke_test_release(version, output_dir)

    print(f"\n[OK] Release artifacts created successfully in {output_dir}")
    print(f"  - {payload_zip.name} ({size_payload:,} bytes, sha256: {hash_payload[:16]}...)")
    print(f"  - {desktop_zip.name} ({size_desktop:,} bytes, sha256: {hash_desktop[:16]}...)")
    print(f"  - {manifest_path.name}")
    print(f"  - {checksums_path.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package PAI Desktop release artifacts.")
    parser.add_argument("--version", "-v", required=True, help="Release version (e.g. 1.3.0)")
    parser.add_argument("--channel", "-c", default="stable", help="Release channel (stable|beta)")
    parser.add_argument("--output-dir", "-o", default="dist", help="Output directory")
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root path (default: auto-detected)",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Run post-packaging smoke test on existing artifacts in --output-dir without rebuilding",
    )

    args = parser.parse_args(argv)
    try:
        version = normalize_version(args.version)
        repo_root = Path(args.repo_root).resolve()
        output_dir = Path(args.output_dir)
        if not output_dir.is_absolute():
            output_dir = repo_root / output_dir

        if args.verify_only:
            smoke_test_release(version, output_dir)
        else:
            package_release(version, args.channel, output_dir, repo_root=repo_root)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
