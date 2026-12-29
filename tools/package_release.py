#!/usr/bin/env python3
"""
PAI Release Packaging Utility (ADR-005 Compliant).

Deterministic, cross-platform packaging for PAI Desktop and Core binaries,
generating release zip archives, cryptographic SHA-256 digests, and ADR-005 manifests.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path

# Ensure UTF-8 console output on Windows runners
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_release_version import (  # noqa: E402
    SEMVER_REGEX,
    normalize_version,
    verify_release_versions,
)

from desktop.asset_manifest import (  # noqa: E402
    DESKTOP_BACKEND_FILES,
    DESKTOP_BACKEND_PACKAGES,
)
from packaging.build_portable_zip import create_deterministic_zip  # noqa: E402
from tools.release_manifest import (  # noqa: E402
    ARTIFACT_MANIFEST_REL,
    ReleaseArtifactManifest,
    load_release_artifact_manifest,
    parse_sha256sums,
    sha256_file,
)
from tools.release_manifest import (  # noqa: E402
    flatten_required_paths as _flatten_required_paths,
)

_PYCACHE_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")

VALID_RELEASE_CHANNELS = frozenset({"stable", "beta"})
REQUIRED_ARCHIVE_MEMBERS = (
    "hugur-desktop.exe",
    "pai-desktop.exe",
    "manifest.json",
    "VERSION",
)


def validate_release_channel(version: str, channel: object) -> str:
    """Validate release channel against allowed values and SemVer prerelease suffixes."""
    clean_version = normalize_version(version)
    if not isinstance(channel, str) or channel not in VALID_RELEASE_CHANNELS:
        raise ValueError(
            f"Invalid release channel {channel!r}. Expected 'stable' or 'beta'."
        )
    semver_match = SEMVER_REGEX.match(clean_version)
    if semver_match and semver_match.group("prerelease") and channel == "stable":
        raise ValueError(
            f"Prerelease version '{clean_version}' cannot use channel 'stable'; use 'beta'."
        )
    return channel


def load_artifact_manifest(repo_root: Path = REPO_ROOT) -> dict[str, object]:
    manifest = load_release_artifact_manifest(
        repo_root / ARTIFACT_MANIFEST_REL,
        require_research_data_files=True,
        require_required_paths=True,
        require_forbidden_paths=True,
        strict_entries=False,
    )
    return manifest.to_dict()


def flatten_required_paths(
    artifact_manifest: ReleaseArtifactManifest | Mapping[str, object],
) -> list[str]:
    return _flatten_required_paths(artifact_manifest, include_research_data=False)


def find_binary(search_paths: list[Path], name: str) -> Path | None:
    for p in search_paths:
        if p.is_file():
            print(f"  [Found {name}]: {p} ({p.stat().st_size:,} bytes)")
            return p
    return None


def make_zip(source_dir: Path, zip_dest: Path) -> None:
    print(f"  [Compressing] {source_dir.name} -> {zip_dest.name}...")
    create_deterministic_zip(source_dir, zip_dest, write_checksum_file=False)


def verify_release_trust_root(repo_root: Path = REPO_ROOT) -> None:
    """Fail-closed trust-root integrity and Constitution SHA-256 parity check before packaging."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tools.check_trust_root import verify_trust_root

    passed, report_lines = verify_trust_root(
        trust_json_path=repo_root / "research" / "trust.json",
        constitution_path=repo_root / "docs" / "CONSTITUTION.md",
    )
    print("\n".join(report_lines))
    if not passed:
        raise RuntimeError(
            "Release packaging aborted: research/trust.json failed integrity or "
            "docs/CONSTITUTION.md SHA-256 parity verification."
        )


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

    recorded_sums = parse_sha256sums(checksums_path)

    outer_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if outer_manifest.get("version") != version:
        raise ValueError(
            f"Outer manifest.json version mismatch: expected '{version}', found '{outer_manifest.get('version')}'"
        )
    validate_release_channel(version, outer_manifest.get("channel"))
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

        with zipfile.ZipFile(zip_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise RuntimeError(
                    f"Corrupted member '{bad_member}' detected in {zip_name}"
                )

            member_map = {
                info.filename.replace("\\", "/"): info for info in zf.infolist()
            }
            bytecode_members = [
                name
                for name in member_map
                if "/__pycache__/" in f"/{name}" or name.endswith((".pyc", ".pyo"))
            ]
            if bytecode_members:
                raise ValueError(
                    f"Forbidden Python bytecode entries found in {zip_name}: "
                    + ", ".join(sorted(bytecode_members))
                )
            for required in REQUIRED_ARCHIVE_MEMBERS:
                if required not in member_map:
                    raise ValueError(
                        f"Required entry '{required}' missing from {zip_name}"
                    )
                if member_map[required].file_size <= 0:
                    raise ValueError(
                        f"Required entry '{required}' is empty in {zip_name}"
                    )

            inner_version = (
                zf.read(member_map["VERSION"]).decode("utf-8").strip().lstrip("vV")
            )
            if inner_version != version:
                raise ValueError(
                    f"VERSION inside {zip_name} mismatch: expected '{version}', found '{inner_version}'"
                )

            inner_manifest = json.loads(
                zf.read(member_map["manifest.json"]).decode("utf-8")
            )
            if inner_manifest.get("version") != version:
                raise ValueError(
                    f"Inner manifest.json version mismatch in {zip_name}: "
                    f"expected '{version}', found '{inner_manifest.get('version')}'"
                )
            inner_files = inner_manifest.get("files")
            if not isinstance(inner_files, dict) or not inner_files:
                raise ValueError(
                    f"Inner manifest.json in {zip_name} has no file entries"
                )
            for rel_path, meta in inner_files.items():
                if rel_path not in member_map:
                    raise ValueError(
                        f"Inner manifest.json entry '{rel_path}' missing from {zip_name}"
                    )
                if (
                    isinstance(meta, dict)
                    and "size" in meta
                    and member_map[rel_path].file_size != meta["size"]
                ):
                    raise ValueError(
                        f"Size mismatch for '{rel_path}' in {zip_name}: "
                        f"manifest={meta['size']}, zip={member_map[rel_path].file_size}"
                    )

    print(
        "  [Smoke Test PASS] Checked both archives, required binaries, manifest.json, and SHA256SUMS.txt"
    )


def package_release(
    version: str,
    channel: str,
    output_dir: Path,
    repo_root: Path = REPO_ROOT,
) -> None:
    version = normalize_version(version)
    channel = validate_release_channel(version, channel)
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

    artifact_manifest = load_artifact_manifest(repo_root)
    research_data_files = [str(f) for f in artifact_manifest["research_data_files"]]
    required_paths = flatten_required_paths(artifact_manifest)
    forbidden_paths = [str(p) for p in artifact_manifest.get("forbidden_paths", [])]

    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = output_dir / f"pai-desktop-v{version}-win-x64"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    # 1. Locate hugur-desktop.exe (prefer new binary, fallback to pai-desktop.exe)
    desktop_candidates = [
        repo_root
        / "desktop"
        / "src-tauri"
        / "target"
        / "release"
        / "hugur-desktop.exe",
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
            "Could not find hugur-desktop.exe or pai-desktop.exe in any expected path:\n"
            + "\n".join(str(p) for p in desktop_candidates)
        )
    shutil.copy2(desktop_bin, staging_dir / "hugur-desktop.exe")
    shutil.copy2(desktop_bin, staging_dir / "pai-desktop.exe")

    # 2. Locate hugur-core.exe & pai-core.exe (required, fail closed)
    core_dir = staging_dir / "core"
    hugur_core_candidates = [
        repo_root / "core" / "target" / "release" / "hugur-core.exe",
        repo_root / "core" / "hugur-core.exe",
        repo_root / "target" / "release" / "hugur-core.exe",
    ]
    hugur_core_bin = find_binary(hugur_core_candidates, "hugur-core.exe")
    if not hugur_core_bin:
        raise FileNotFoundError(
            "Required core binary hugur-core.exe not found in any expected path:\n"
            + "\n".join(str(p) for p in hugur_core_candidates)
        )

    pai_core_candidates = [
        repo_root / "core" / "target" / "release" / "pai-core.exe",
        repo_root / "core" / "pai-core.exe",
        repo_root / "target" / "release" / "pai-core.exe",
    ]
    pai_core_bin = find_binary(pai_core_candidates, "pai-core.exe")
    if not pai_core_bin:
        raise FileNotFoundError(
            "Required core binary pai-core.exe not found in any expected path:\n"
            + "\n".join(str(p) for p in pai_core_candidates)
        )

    core_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(hugur_core_bin, core_dir / "hugur-core.exe")
    shutil.copy2(pai_core_bin, core_dir / "pai-core.exe")

    # 3. Copy canonical UI directory (including ui/modules/ and ui/styles/views/)
    ui_src = repo_root / "desktop" / "ui"
    if not ui_src.is_dir():
        raise FileNotFoundError(f"Canonical UI directory not found: {ui_src}")
    shutil.copytree(
        ui_src, staging_dir / "ui", dirs_exist_ok=True, ignore=_PYCACHE_IGNORE
    )
    ui_version = ui_src / "VERSION"
    if ui_version.is_file():
        shutil.copy2(ui_version, staging_dir / "VERSION")

    # 4. Copy Assets directory (prefer ui/assets, fallback to desktop/assets) and require OpenUI assets
    assets_src = ui_src / "assets"
    if not assets_src.is_dir():
        assets_src = repo_root / "desktop" / "assets"
    if not assets_src.is_dir():
        raise FileNotFoundError(f"UI assets directory not found: {ui_src / 'assets'}")
    shutil.copytree(assets_src, staging_dir / "assets", dirs_exist_ok=True)

    openui_required = artifact_manifest.get("required_paths", {}).get(
        "openui_assets", []
    )
    for rel_asset in openui_required:
        staged_asset = staging_dir / rel_asset
        if not staged_asset.is_file() or staged_asset.stat().st_size == 0:
            raise FileNotFoundError(
                f"Required OpenUI asset missing or empty: {rel_asset} "
                f"(run 'npm ci && npm run build' in desktop/openui_bundle)"
            )

    rich_vendor_required = artifact_manifest.get("required_paths", {}).get(
        "rich_vendor_assets", []
    )
    for rel_asset in rich_vendor_required:
        staged_asset = staging_dir / rel_asset
        if not staged_asset.is_file() or staged_asset.stat().st_size == 0:
            raise FileNotFoundError(
                f"Required rich vendor asset missing or empty: {rel_asset} "
                f"(run 'npm ci && npm run build' in desktop/rich_bundle)"
            )

    # 5. Copy bridge_server.py, bridge/ package, asset_manifest.py & root files
    for fname in DESKTOP_BACKEND_FILES:
        src_f = repo_root / "desktop" / fname
        if src_f.is_file():
            shutil.copy2(src_f, staging_dir / fname)
    for pkg_name in DESKTOP_BACKEND_PACKAGES:
        pkg_src = repo_root / "desktop" / pkg_name
        if not pkg_src.is_dir():
            raise FileNotFoundError(
                f"Required desktop backend package directory missing: {pkg_src}"
            )
        shutil.copytree(
            pkg_src,
            staging_dir / pkg_name,
            dirs_exist_ok=True,
            ignore=_PYCACHE_IGNORE,
        )

    bin_dir = staging_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    for bin_name in ("pai_folder_picker.exe", "pai_ui_agent.exe"):
        helper_exe = repo_root / "desktop" / "bin" / bin_name
        if not helper_exe.is_file() or helper_exe.stat().st_size == 0:
            raise FileNotFoundError(
                f"Required Win32 helper binary missing or empty: {helper_exe}"
            )
        shutil.copy2(helper_exe, bin_dir / bin_name)

    # 5a. Bundle native CLI launchers (bin/hugur.exe, bin/pai.exe), core binaries, and PATH helper
    shutil.copy2(pai_core_bin, bin_dir / "pai-core.exe")
    shutil.copy2(hugur_core_bin, bin_dir / "hugur-core.exe")

    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from packaging.build_launcher import build_launcher

    built_pai_exe = build_launcher(bin_dir / "pai.exe")
    shutil.copy2(built_pai_exe, bin_dir / "hugur.exe")
    print(
        f"  [Built Native CLI Launchers]: bin/hugur.exe & bin/pai.exe ({built_pai_exe.stat().st_size:,} bytes)"
    )

    update_path_ps1 = repo_root / "packaging" / "update_path.ps1"
    if update_path_ps1.is_file():
        (staging_dir / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(update_path_ps1, staging_dir / "tools" / "update_path.ps1")

    # 5b. Verify trust root parity and copy Python engine modules (`research/`) and required JSON data files from shared manifest
    verify_release_trust_root(repo_root)
    research_src = repo_root / "research"
    if not research_src.is_dir():
        raise FileNotFoundError(f"Research directory not found: {research_src}")
    research_dst = staging_dir / "research"
    research_dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(research_src.iterdir()):
        if item.is_file() and item.suffix == ".py":
            shutil.copy2(item, research_dst / item.name)
    for data_name in research_data_files:
        src_data = research_src / data_name
        if not src_data.is_file() or src_data.stat().st_size == 0:
            raise FileNotFoundError(
                f"Required research data file missing or empty: {src_data}"
            )
        dest_data = research_dst / data_name
        dest_data.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_data, dest_data)

    const_src = repo_root / "docs" / "CONSTITUTION.md"
    if not const_src.is_file() or const_src.stat().st_size == 0:
        raise FileNotFoundError(
            f"Required constitution file missing or empty: {const_src}"
        )
    (staging_dir / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copy2(const_src, staging_dir / "docs" / "CONSTITUTION.md")

    # Bundle the shared release artifact manifest for installed updaters
    (staging_dir / "packaging").mkdir(parents=True, exist_ok=True)
    shutil.copy2(repo_root / ARTIFACT_MANIFEST_REL, staging_dir / ARTIFACT_MANIFEST_REL)

    # 5c. Generate per-file ADR-005 runtime manifest.json inside staging_dir for native launcher verification
    runtime_files: dict[str, dict[str, object]] = {}
    for root_dir, _, files in os.walk(staging_dir):
        for fname in sorted(files):
            fpath = Path(root_dir) / fname
            rel_posix = fpath.relative_to(staging_dir).as_posix()
            if rel_posix == "manifest.json":
                continue
            runtime_files[rel_posix] = {
                "size": fpath.stat().st_size,
                "sha256": sha256_file(fpath),
            }
    (staging_dir / "manifest.json").write_text(
        json.dumps(
            {
                "format": 1,
                "product": "pai-desktop",
                "version": version,
                "tag": f"v{version}",
                "platform": "win-x64",
                "constitution_sha256": sha256_file(const_src),
                "files": runtime_files,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    # 5d. Fail-closed pre-zip check against shared artifact manifest
    missing_or_empty = [
        rel_p
        for rel_p in required_paths
        if not (staging_dir / rel_p).is_file()
        or (staging_dir / rel_p).stat().st_size == 0
    ]
    if missing_or_empty:
        raise FileNotFoundError(
            "Staged release is missing required artifacts from packaging/release_artifacts.json: "
            + ", ".join(missing_or_empty)
        )
    present_forbidden = [
        rel_p for rel_p in forbidden_paths if (staging_dir / rel_p).exists()
    ]
    if present_forbidden:
        raise RuntimeError(
            "Staged release contains forbidden fallback artifacts: "
            + ", ".join(present_forbidden)
        )
    bytecode_artifacts = [
        p.relative_to(staging_dir).as_posix()
        for p in staging_dir.rglob("*")
        if p.name == "__pycache__" or p.suffix in {".pyc", ".pyo"}
    ]
    if bytecode_artifacts:
        raise RuntimeError(
            "Staged release contains forbidden Python bytecode artifacts: "
            + ", ".join(sorted(bytecode_artifacts))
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
        "release_date": time.strftime("%Y-%m-%d", time.gmtime()),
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

    # 8. Post-packaging smoke test
    smoke_test_release(version, output_dir)

    print(f"\n[OK] Release artifacts created successfully in {output_dir}")
    print(
        f"  - {payload_zip.name} ({size_payload:,} bytes, sha256: {hash_payload[:16]}...)"
    )
    print(
        f"  - {desktop_zip.name} ({size_desktop:,} bytes, sha256: {hash_desktop[:16]}...)"
    )
    print(f"  - {manifest_path.name}")
    print(f"  - {checksums_path.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Package PAI Desktop release artifacts."
    )
    parser.add_argument(
        "--version", "-v", required=True, help="Release version (e.g. 1.3.0)"
    )
    parser.add_argument(
        "--channel", "-c", default="stable", help="Release channel (stable|beta)"
    )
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
