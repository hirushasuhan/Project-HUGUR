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

REQUIRED_RESEARCH_JSON_FILES: tuple[str, ...] = (
    "trust.json",
    "model_profiles.json",
    "catalog.json",
    "agency_agents_catalog.json",
    "ecc_skills_catalog.json",
    "ecc_commands_catalog.json",
    "openui_spec.json",
)

REQUIRED_WIN32_HELPERS: tuple[str, ...] = (
    "pai_folder_picker.exe",
    "pai_ui_agent.exe",
)

REQUIRED_OPENUI_ASSETS: tuple[str, ...] = (
    "assets/openui/openui-bundle.min.js",
    "assets/openui/openui-styles.css",
)

FORBIDDEN_FALLBACK_SHIMS: tuple[str, ...] = (
    "bin/hugur.cmd",
    "bin/pai.cmd",
)

REQUIRED_RUNTIME_MANIFEST_PATHS: tuple[str, ...] = (
    "hugur-desktop.exe",
    "pai-desktop.exe",
    "core/hugur-core.exe",
    "core/pai-core.exe",
    "bin/hugur-core.exe",
    "bin/pai-core.exe",
    "bin/pai_folder_picker.exe",
    "bin/pai_ui_agent.exe",
    "bin/hugur.exe",
    "bin/pai.exe",
    "ui/assets/openui/openui-bundle.min.js",
    "ui/assets/openui/openui-styles.css",
    *(f"research/{name}" for name in REQUIRED_RESEARCH_JSON_FILES),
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


def validate_staging_manifest(staging_dir: Path) -> dict[str, object]:
    """Validate staging_dir/manifest.json before zipping to ensure all required runtime files exist and are non-empty."""
    manifest_path = staging_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Staging manifest missing: {manifest_path}")

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest_data.get("files")
    if not isinstance(files, dict):
        raise ValueError(f"Staging manifest 'files' field is missing or invalid: {manifest_path}")

    errors: list[str] = []
    for rel_path in REQUIRED_RUNTIME_MANIFEST_PATHS:
        entry = files.get(rel_path)
        disk_path = staging_dir / rel_path
        if entry is None:
            errors.append(f"Missing manifest entry: {rel_path}")
            continue
        if not disk_path.is_file():
            errors.append(f"Missing staged file on disk: {rel_path}")
            continue
        manifest_size = entry.get("size")
        disk_size = disk_path.stat().st_size
        if not isinstance(manifest_size, int) or manifest_size <= 0:
            errors.append(f"Non-positive manifest size for {rel_path}: {manifest_size!r}")
        if disk_size <= 0:
            errors.append(f"Zero-byte staged file on disk: {rel_path}")
        elif isinstance(manifest_size, int) and manifest_size != disk_size:
            errors.append(f"Manifest size mismatch for {rel_path}: manifest={manifest_size}, disk={disk_size}")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            errors.append(f"Invalid sha256 digest in manifest for {rel_path}: {digest!r}")

    for forbidden in FORBIDDEN_FALLBACK_SHIMS:
        if forbidden in files or (staging_dir / forbidden).exists():
            errors.append(f"Forbidden fallback shim present in staging output: {forbidden}")

    if errors:
        raise ValueError(
            "Staging manifest validation failed before zipping:\n"
            + "\n".join(f"  - {err}" for err in errors)
        )

    return manifest_data


def package_release(
    version: str,
    channel: str,
    output_dir: Path,
    repo_root: Path | None = None,
) -> None:
    root = repo_root if repo_root is not None else REPO_ROOT

    print("=" * 64)
    print(f"  [Packaging] HUGUR AI Release v{version} ({channel})")
    print("=" * 64)

    # Preflight: locate and verify all required build inputs before staging or zipping
    missing_inputs: list[str] = []

    desktop_candidates = [
        root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
        root / "desktop" / "target" / "release" / "hugur-desktop.exe",
        root / "desktop" / "hugur-desktop.exe",
        root / "desktop" / "src-tauri" / "target" / "release" / "pai-desktop.exe",
        root / "desktop" / "target" / "release" / "pai-desktop.exe",
        root / "target" / "release" / "pai-desktop.exe",
        root / "desktop" / "pai-desktop.exe",
    ]
    desktop_bin = find_binary(desktop_candidates, "hugur-desktop.exe / pai-desktop.exe")
    if not desktop_bin:
        missing_inputs.append(
            "hugur-desktop.exe or pai-desktop.exe (searched: "
            + ", ".join(str(p) for p in desktop_candidates)
            + ")"
        )

    hugur_core_candidates = [
        root / "core" / "target" / "release" / "hugur-core.exe",
        root / "core" / "hugur-core.exe",
        root / "target" / "release" / "hugur-core.exe",
    ]
    hugur_core_bin = find_binary(hugur_core_candidates, "hugur-core.exe")
    if not hugur_core_bin:
        missing_inputs.append(
            "hugur-core.exe (searched: " + ", ".join(str(p) for p in hugur_core_candidates) + ")"
        )

    pai_core_candidates = [
        root / "core" / "target" / "release" / "pai-core.exe",
        root / "core" / "pai-core.exe",
        root / "target" / "release" / "pai-core.exe",
    ]
    pai_core_bin = find_binary(pai_core_candidates, "pai-core.exe")
    if not pai_core_bin:
        missing_inputs.append(
            "pai-core.exe (searched: " + ", ".join(str(p) for p in pai_core_candidates) + ")"
        )

    ui_src = root / "desktop" / "ui"
    if not ui_src.is_dir():
        missing_inputs.append(f"Canonical UI directory: {ui_src}")
    else:
        for rel_asset in REQUIRED_OPENUI_ASSETS:
            asset_path = ui_src / rel_asset
            if not asset_path.is_file():
                missing_inputs.append(f"OpenUI asset: {asset_path}")

    helper_bins: dict[str, Path] = {}
    for bin_name in REQUIRED_WIN32_HELPERS:
        helper_exe = root / "desktop" / "bin" / bin_name
        if not helper_exe.is_file():
            missing_inputs.append(f"Win32 helper binary: {helper_exe}")
        else:
            helper_bins[bin_name] = helper_exe

    research_src = root / "research"
    if not research_src.is_dir():
        missing_inputs.append(f"Research directory: {research_src}")
    else:
        for json_name in REQUIRED_RESEARCH_JSON_FILES:
            json_path = research_src / json_name
            if not json_path.is_file():
                missing_inputs.append(f"Research JSON metadata: {json_path}")

    if missing_inputs:
        raise FileNotFoundError(
            "Cannot package release; required build artifact(s) are missing:\n"
            + "\n".join(f"  - {item}" for item in missing_inputs)
        )

    assert desktop_bin is not None
    assert hugur_core_bin is not None
    assert pai_core_bin is not None

    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = output_dir / f"pai-desktop-v{version}-win-x64"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    # 1. Stage hugur-desktop.exe & pai-desktop.exe
    shutil.copy2(desktop_bin, staging_dir / "hugur-desktop.exe")
    shutil.copy2(desktop_bin, staging_dir / "pai-desktop.exe")

    # 2. Stage hugur-core.exe & pai-core.exe (both targets required)
    core_dir = staging_dir / "core"
    core_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(hugur_core_bin, core_dir / "hugur-core.exe")
    shutil.copy2(pai_core_bin, core_dir / "pai-core.exe")

    # 3. Copy canonical UI directory (including required OpenUI bundle assets)
    shutil.copytree(ui_src, staging_dir / "ui", dirs_exist_ok=True)
    ui_version = ui_src / "VERSION"
    if ui_version.is_file():
        shutil.copy2(ui_version, staging_dir / "VERSION")

    # 4. Copy Assets directory (prefer ui/assets, fallback to desktop/assets)
    assets_src = ui_src / "assets"
    if not assets_src.is_dir():
        assets_src = root / "desktop" / "assets"
    if assets_src.is_dir():
        shutil.copytree(assets_src, staging_dir / "assets", dirs_exist_ok=True)

    # 5. Copy bridge_server.py, root files, and required Win32 helpers
    for fname in ["bridge_server.py", "apply_pending_update.py", "launch_desktop.bat", "desktop_launcher.py"]:
        src_f = root / "desktop" / fname
        if src_f.is_file():
            shutil.copy2(src_f, staging_dir / fname)

    bin_dir = staging_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for bin_name, helper_exe in helper_bins.items():
        shutil.copy2(helper_exe, bin_dir / bin_name)

    # 5a. Bundle native CLI launchers (bin/hugur.exe, bin/pai.exe), core binaries, and PATH helper
    shutil.copy2(pai_core_bin, bin_dir / "pai-core.exe")
    shutil.copy2(hugur_core_bin, bin_dir / "hugur-core.exe")

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from packaging.build_launcher import build_launcher

    built_pai_exe = build_launcher(bin_dir / "pai.exe")
    if not built_pai_exe or not Path(built_pai_exe).is_file():
        raise RuntimeError(f"Native CLI launcher build did not produce expected binary: {bin_dir / 'pai.exe'}")
    shutil.copy2(built_pai_exe, bin_dir / "hugur.exe")
    print(f"  [Built Native CLI Launchers]: bin/hugur.exe & bin/pai.exe ({Path(built_pai_exe).stat().st_size:,} bytes)")

    update_path_ps1 = root / "packaging" / "update_path.ps1"
    if update_path_ps1.is_file():
        (staging_dir / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(update_path_ps1, staging_dir / "tools" / "update_path.ps1")

    # 5b. Copy Python engine modules (`research/`) and required JSON metadata (excluding tests/caches)
    research_dst = staging_dir / "research"
    research_dst.mkdir(parents=True, exist_ok=True)
    required_research_json_set = set(REQUIRED_RESEARCH_JSON_FILES)
    for item in sorted(research_src.iterdir()):
        if item.is_file() and (item.suffix == ".py" or item.name in required_research_json_set):
            shutil.copy2(item, research_dst / item.name)
    const_src = root / "docs" / "CONSTITUTION.md"
    if const_src.is_file():
        (staging_dir / "docs").mkdir(parents=True, exist_ok=True)
        shutil.copy2(const_src, staging_dir / "docs" / "CONSTITUTION.md")

    # 5c. Generate and validate per-file ADR-005 runtime manifest.json inside staging_dir before zipping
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
    validate_staging_manifest(staging_dir)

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
