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
            for file in sorted(files):
                abs_path = Path(root) / file
                rel_path = abs_path.relative_to(source_dir)
                zf.write(abs_path, arcname=rel_path.as_posix())


def verify_ui_version(ui_src: Path, expected_version: str) -> str:
    """Fail closed if desktop/ui/VERSION is missing or disagrees with expected_version."""
    clean_expected = expected_version.strip().lstrip("vV")
    ui_version_path = ui_src / "VERSION"
    if not ui_version_path.is_file():
        raise FileNotFoundError(f"Canonical UI VERSION file not found: {ui_version_path}")
    lines = ui_version_path.read_text(encoding="utf-8").splitlines()
    actual = lines[0].strip() if lines else ""
    if actual != clean_expected:
        raise ValueError(
            f"Version mismatch: desktop/ui/VERSION declares '{actual}', "
            f"but packaging requested '--version {clean_expected}'."
        )
    return actual


def smoke_check_release_artifacts(output_dir: Path, version: str, channel: str) -> None:
    """Verify packaged zip archives, inner/outer manifest.json, and SHA256SUMS.txt."""
    clean_version = version.strip().lstrip("vV")
    expected_zips = [
        f"pai-payload-{clean_version}-win-x64.zip",
        f"pai-desktop-{clean_version}-win-x64.zip",
    ]
    required_zip_entries = {
        "hugur-desktop.exe",
        "pai-desktop.exe",
        "VERSION",
        "ui/VERSION",
        "manifest.json",
    }

    actual_hashes: dict[str, str] = {}
    actual_sizes: dict[str, int] = {}

    for zip_name in expected_zips:
        zip_path = output_dir / zip_name
        if not zip_path.is_file() or zip_path.stat().st_size == 0:
            raise RuntimeError(f"Smoke check failed: missing or empty archive {zip_path}")

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None:
                    raise RuntimeError(
                        f"Smoke check failed: corrupted CRC in {zip_name} (member: {bad_member})"
                    )
                normalized_names: dict[str, str] = {}
                for raw_name in zf.namelist():
                    norm = raw_name.replace("\\", "/")
                    if norm.startswith("/") or ".." in norm.split("/"):
                        raise RuntimeError(
                            f"Smoke check failed: unsafe zip entry '{raw_name}' in {zip_name}"
                        )
                    normalized_names[norm] = raw_name

                missing_entries = sorted(required_zip_entries - set(normalized_names))
                if missing_entries:
                    raise RuntimeError(
                        f"Smoke check failed: {zip_name} missing required entries: {missing_entries}"
                    )

                for ver_entry in ("VERSION", "ui/VERSION"):
                    ver_text = zf.read(normalized_names[ver_entry]).decode("utf-8").strip()
                    if ver_text != clean_version:
                        raise RuntimeError(
                            f"Smoke check failed: {zip_name}:{ver_entry} contains '{ver_text}', "
                            f"expected '{clean_version}'"
                        )

                inner_manifest = json.loads(zf.read(normalized_names["manifest.json"]).decode("utf-8"))
                if inner_manifest.get("format") != 1:
                    raise RuntimeError(f"Smoke check failed: invalid inner manifest format in {zip_name}")
                if inner_manifest.get("version") != clean_version:
                    raise RuntimeError(
                        f"Smoke check failed: inner manifest version '{inner_manifest.get('version')}' "
                        f"!= '{clean_version}' in {zip_name}"
                    )
                if inner_manifest.get("tag") != f"v{clean_version}":
                    raise RuntimeError(
                        f"Smoke check failed: inner manifest tag '{inner_manifest.get('tag')}' "
                        f"!= 'v{clean_version}' in {zip_name}"
                    )
                inner_files = inner_manifest.get("files")
                if not isinstance(inner_files, dict) or not inner_files:
                    raise RuntimeError(f"Smoke check failed: inner manifest 'files' empty in {zip_name}")
                missing_manifest_files = [
                    rel for rel in inner_files if rel.replace("\\", "/") not in normalized_names
                ]
                if missing_manifest_files:
                    raise RuntimeError(
                        f"Smoke check failed: {zip_name} missing files listed in inner manifest: "
                        f"{missing_manifest_files[:5]}"
                    )
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"Smoke check failed: invalid zip archive {zip_name}: {exc}") from exc

        actual_hashes[zip_name] = sha256_file(zip_path)
        actual_sizes[zip_name] = zip_path.stat().st_size

    manifest_path = output_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Smoke check failed: missing outer manifest {manifest_path}")
    outer_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if outer_manifest.get("format") != 1:
        raise RuntimeError("Smoke check failed: outer manifest.json has invalid 'format'")
    if outer_manifest.get("version") != clean_version:
        raise RuntimeError(
            f"Smoke check failed: outer manifest.json version '{outer_manifest.get('version')}' "
            f"!= '{clean_version}'"
        )
    if outer_manifest.get("channel") != channel:
        raise RuntimeError(
            f"Smoke check failed: outer manifest.json channel '{outer_manifest.get('channel')}' "
            f"!= '{channel}'"
        )
    outer_files = outer_manifest.get("files")
    if not isinstance(outer_files, dict):
        raise RuntimeError("Smoke check failed: outer manifest.json missing 'files' object")
    for zip_name in expected_zips:
        entry = outer_files.get(zip_name)
        if not isinstance(entry, dict):
            raise RuntimeError(f"Smoke check failed: outer manifest.json missing '{zip_name}'")
        if entry.get("sha256") != actual_hashes[zip_name]:
            raise RuntimeError(
                f"Smoke check failed: outer manifest.json sha256 mismatch for {zip_name}"
            )
        if entry.get("size") != actual_sizes[zip_name]:
            raise RuntimeError(
                f"Smoke check failed: outer manifest.json size mismatch for {zip_name}"
            )

    checksums_path = output_dir / "SHA256SUMS.txt"
    if not checksums_path.is_file():
        raise RuntimeError(f"Smoke check failed: missing {checksums_path}")
    parsed_sums: dict[str, str] = {}
    for line_no, line in enumerate(checksums_path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split()
        if len(parts) != 2 or len(parts[0]) != 64:
            raise RuntimeError(f"Smoke check failed: malformed SHA256SUMS.txt line {line_no}: {line!r}")
        digest, fname = parts[0].lower(), parts[1]
        parsed_sums[fname] = digest

    for zip_name in expected_zips:
        if zip_name not in parsed_sums:
            raise RuntimeError(f"Smoke check failed: SHA256SUMS.txt missing entry for {zip_name}")
        if parsed_sums[zip_name] != actual_hashes[zip_name]:
            raise RuntimeError(f"Smoke check failed: SHA256SUMS.txt digest mismatch for {zip_name}")

    print("  [Smoke Check] Verified zip integrity, required entries, manifest.json, and SHA256SUMS.txt")


def package_release(version: str, channel: str, output_dir: Path) -> None:
    print("=" * 64)
    print(f"  [Packaging] HUGUR AI Release v{version} ({channel})")
    print("=" * 64)

    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = output_dir / f"pai-desktop-v{version}-win-x64"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    # 1. Locate hugur-desktop.exe (prefer new binary, fallback to pai-desktop.exe)
    desktop_candidates = [
        REPO_ROOT / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
        REPO_ROOT / "desktop" / "target" / "release" / "hugur-desktop.exe",
        REPO_ROOT / "desktop" / "hugur-desktop.exe",
        REPO_ROOT / "desktop" / "src-tauri" / "target" / "release" / "pai-desktop.exe",
        REPO_ROOT / "desktop" / "target" / "release" / "pai-desktop.exe",
        REPO_ROOT / "target" / "release" / "pai-desktop.exe",
        REPO_ROOT / "desktop" / "pai-desktop.exe",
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
            REPO_ROOT / "core" / "target" / "release" / "hugur-core.exe",
            REPO_ROOT / "core" / "hugur-core.exe",
            REPO_ROOT / "target" / "release" / "hugur-core.exe",
        ],
        "hugur-core.exe",
    )
    pai_core_bin = find_binary(
        [
            REPO_ROOT / "core" / "target" / "release" / "pai-core.exe",
            REPO_ROOT / "core" / "pai-core.exe",
            REPO_ROOT / "target" / "release" / "pai-core.exe",
        ],
        "pai-core.exe",
    )
    if hugur_core_bin or pai_core_bin:
        core_dir.mkdir(parents=True, exist_ok=True)
        if hugur_core_bin:
            shutil.copy2(hugur_core_bin, core_dir / "hugur-core.exe")
        if pai_core_bin:
            shutil.copy2(pai_core_bin, core_dir / "pai-core.exe")

    # 3. Copy canonical UI directory and enforce version alignment
    ui_src = REPO_ROOT / "desktop" / "ui"
    if not ui_src.is_dir():
        raise FileNotFoundError(f"Canonical UI directory not found: {ui_src}")
    verify_ui_version(ui_src, version)
    shutil.copytree(ui_src, staging_dir / "ui", dirs_exist_ok=True)
    ui_version = ui_src / "VERSION"
    shutil.copy2(ui_version, staging_dir / "VERSION")

    # 4. Copy Assets directory (prefer ui/assets, fallback to desktop/assets)
    assets_src = ui_src / "assets"
    if not assets_src.is_dir():
        assets_src = REPO_ROOT / "desktop" / "assets"
    if assets_src.is_dir():
        shutil.copytree(assets_src, staging_dir / "assets", dirs_exist_ok=True)

    # 5. Copy bridge_server.py & root files
    for fname in ["bridge_server.py", "apply_pending_update.py", "launch_desktop.bat", "desktop_launcher.py"]:
        src_f = REPO_ROOT / "desktop" / fname
        if src_f.is_file():
            shutil.copy2(src_f, staging_dir / fname)

    for bin_name in ("pai_folder_picker.exe", "pai_ui_agent.exe"):
        helper_exe = REPO_ROOT / "desktop" / "bin" / bin_name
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
        packaging_dir = REPO_ROOT / "packaging"
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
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

    update_path_ps1 = REPO_ROOT / "packaging" / "update_path.ps1"
    if update_path_ps1.is_file():
        (staging_dir / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(update_path_ps1, staging_dir / "tools" / "update_path.ps1")

    # 5b. Copy Python engine modules (`research/`) and trust metadata (excluding tests/caches)
    research_src = REPO_ROOT / "research"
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
    const_src = REPO_ROOT / "docs" / "CONSTITUTION.md"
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

    # 8. Smoke-check packaged archives, manifest.json, and SHA256SUMS.txt
    smoke_check_release_artifacts(output_dir, version, channel)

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
