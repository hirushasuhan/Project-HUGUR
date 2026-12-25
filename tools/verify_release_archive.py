#!/usr/bin/env python3
"""
Standalone Release Archive Verification Gate.

Inspects built Windows release artifacts before GitHub Release publication:
  - dist/pai-payload-<version>-win-x64.zip
  - dist/pai-desktop-<version>-win-x64.zip
  - dist/manifest.json
  - dist/SHA256SUMS.txt

Verifies:
  1. Every required path in packaging/release_artifacts.json exists and is non-empty.
  2. No forbidden fallback paths (e.g. bin/hugur.cmd, bin/pai.cmd) exist.
  3. Inner ADR-005 manifest.json SHA-256 hashes and byte sizes match every extracted file.
  4. Outer dist/manifest.json and dist/SHA256SUMS.txt digests match the zip archives.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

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

from check_release_version import SEMVER_REGEX  # noqa: E402

DEFAULT_ARTIFACT_MANIFEST = REPO_ROOT / "packaging" / "release_artifacts.json"
VALID_RELEASE_CHANNELS = frozenset({"stable", "beta"})
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class ReleaseVerificationError(RuntimeError):
    """Raised when one or more release archive verification checks fail."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__(
            "Release archive verification failed:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )


def _sha256_file(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _load_artifact_manifest(manifest_path: Path) -> tuple[list[str], list[str]]:
    if not manifest_path.is_file():
        raise ReleaseVerificationError(
            [f"Shared artifact manifest not found: {manifest_path}"]
        )
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ReleaseVerificationError(
            [f"Failed to parse artifact manifest {manifest_path}: {exc}"]
        ) from exc

    if not isinstance(data, dict):
        raise ReleaseVerificationError(
            [f"Artifact manifest must be a JSON object: {manifest_path}"]
        )

    required_groups = data.get("required_paths")
    if not isinstance(required_groups, dict) or not required_groups:
        raise ReleaseVerificationError(
            [f"Artifact manifest missing non-empty 'required_paths': {manifest_path}"]
        )

    required_paths: list[str] = []
    seen: set[str] = set()
    for group_paths in required_groups.values():
        if not isinstance(group_paths, list):
            continue
        for entry in group_paths:
            if isinstance(entry, str) and entry and entry not in seen:
                seen.add(entry)
                required_paths.append(entry)

    research_files = data.get("research_data_files", [])
    if isinstance(research_files, list):
        for fname in research_files:
            if isinstance(fname, str) and fname:
                rel = f"research/{fname}"
                if rel not in seen:
                    seen.add(rel)
                    required_paths.append(rel)

    if not required_paths:
        raise ReleaseVerificationError(
            [f"Artifact manifest defines zero required paths: {manifest_path}"]
        )

    raw_forbidden = data.get("forbidden_paths", [])
    if not isinstance(raw_forbidden, list):
        raise ReleaseVerificationError(
            [f"Artifact manifest 'forbidden_paths' must be a list: {manifest_path}"]
        )
    forbidden_paths = [str(p) for p in raw_forbidden if isinstance(p, str) and p]
    return required_paths, forbidden_paths


def _parse_sha256sums(sums_path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line_no, raw_line in enumerate(
        sums_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS.txt line {line_no}: {raw_line!r}")
        digest, fname = parts[0].lower(), parts[1].lstrip("*").strip()
        if not _HEX64_RE.match(digest):
            raise ValueError(
                f"Invalid SHA-256 hex on SHA256SUMS.txt line {line_no}: {digest!r}"
            )
        entries[fname] = digest
    return entries


def _is_safe_member_path(norm_path: str) -> bool:
    if not norm_path or norm_path.startswith("/") or norm_path.startswith("\\"):
        return False
    if ":" in norm_path.split("/", 1)[0]:
        return False
    parts = norm_path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return True


def _verify_single_archive(
    archive_path: Path,
    required_paths: list[str],
    forbidden_paths: list[str],
    errors: list[str],
    *,
    expected_version: str,
    constitution_sha256: str,
    trusted_public_keys: list[bytes],
    require_signed: bool,
) -> None:
    label = archive_path.name
    if not archive_path.is_file():
        errors.append(f"Missing release archive: {archive_path}")
        return
    if archive_path.stat().st_size == 0:
        errors.append(f"Release archive is empty: {archive_path}")
        return

    try:
        zf = zipfile.ZipFile(archive_path, "r")
    except Exception as exc:
        errors.append(f"{label}: unable to open zip archive ({exc})")
        return

    with zf:
        member_infos: dict[str, zipfile.ZipInfo] = {}
        lower_members: dict[str, str] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            norm = info.filename.replace("\\", "/")
            if not _is_safe_member_path(norm):
                errors.append(f"{label}: unsafe zip member path {info.filename!r}")
                continue
            if norm in member_infos:
                errors.append(f"{label}: duplicate zip member {norm!r}")
                continue
            member_infos[norm] = info
            lower_members[norm.lower()] = norm

        # 1. Forbidden paths (case-insensitive check for Windows safety)
        for forbidden in forbidden_paths:
            norm_forbidden = forbidden.replace("\\", "/").lower()
            if norm_forbidden in lower_members:
                errors.append(
                    f"{label}: forbidden fallback artifact present: {lower_members[norm_forbidden]}"
                )

        # 2. Required paths present and non-empty
        for req in required_paths:
            norm_req = req.replace("\\", "/")
            info = member_infos.get(norm_req)
            if info is None:
                errors.append(f"{label}: missing required artifact: {norm_req}")
            elif info.file_size <= 0:
                errors.append(
                    f"{label}: required artifact is empty (0 bytes): {norm_req}"
                )

        # 3. Inner manifest.json validation
        if "manifest.json" not in member_infos:
            errors.append(f"{label}: missing inner manifest.json")
            return

        try:
            inner_raw = zf.read("manifest.json")
            inner_manifest: Any = json.loads(inner_raw.decode("utf-8"))
        except Exception as exc:
            errors.append(f"{label}: invalid inner manifest.json ({exc})")
            return

        if not isinstance(inner_manifest, dict) or not isinstance(
            inner_manifest.get("files"), dict
        ):
            errors.append(f"{label}: inner manifest.json missing 'files' object")
            return

        if (
            type(inner_manifest.get("format")) is not int
            or inner_manifest.get("format") != 1
            or inner_manifest.get("product") != "pai-desktop"
            or inner_manifest.get("version") != expected_version
            or inner_manifest.get("constitution_sha256") != constitution_sha256
        ):
            errors.append(
                f"{label}: inner manifest identity or Constitution hash mismatch"
            )

        signature_info = member_infos.get("manifest.sig")
        if require_signed and signature_info is None:
            errors.append(f"{label}: missing required manifest.sig")
        if signature_info is not None:
            signature = zf.read(signature_info)
            from research.ed25519_ref import verify

            if len(signature) != 64 or not any(
                verify(public_key, inner_raw, signature)
                for public_key in trusted_public_keys
            ):
                errors.append(f"{label}: invalid manifest.sig for trust root")

        inner_files: dict[str, Any] = inner_manifest["files"]
        if not inner_files:
            errors.append(f"{label}: inner manifest.json 'files' object is empty")
            return

        archive_non_manifest = {
            p for p in member_infos if p not in {"manifest.json", "manifest.sig"}
        }
        manifested_paths = set(inner_files.keys())

        unmanifested = sorted(archive_non_manifest - manifested_paths)
        if unmanifested:
            errors.append(
                f"{label}: archive contains files missing from inner manifest.json: {', '.join(unmanifested)}"
            )

        missing_from_zip = sorted(manifested_paths - archive_non_manifest)
        if missing_from_zip:
            errors.append(
                f"{label}: inner manifest.json references missing archive files: {', '.join(missing_from_zip)}"
            )

        for rel_path in sorted(manifested_paths & archive_non_manifest):
            meta = inner_files[rel_path]
            if not isinstance(meta, dict):
                errors.append(
                    f"{label}: inner manifest.json entry for {rel_path} is not an object"
                )
                continue
            expected_sha = str(meta.get("sha256", "")).lower()
            expected_size = meta.get("size")
            if not _HEX64_RE.match(expected_sha):
                errors.append(
                    f"{label}: inner manifest.json has invalid sha256 for {rel_path}: {expected_sha!r}"
                )
                continue
            data = zf.read(member_infos[rel_path])
            actual_size = len(data)
            actual_sha = _sha256_bytes(data)
            if expected_size != actual_size:
                errors.append(
                    f"{label}: size mismatch for {rel_path} (manifest={expected_size}, actual={actual_size})"
                )
            if expected_sha != actual_sha:
                errors.append(
                    f"{label}: SHA-256 mismatch for {rel_path} (manifest={expected_sha[:16]}..., actual={actual_sha[:16]}...)"
                )


def verify_release_archives(
    version: str,
    dist_dir: Path,
    artifact_manifest_path: Path | None = None,
    *,
    require_signed: bool = False,
    trust_json_path: Path | None = None,
) -> list[str]:
    """
    Verifies release archives, outer manifest.json, SHA256SUMS.txt, and inner ADR-005 manifests.
    Returns a list of error strings (empty list means all checks passed).
    """
    clean_version = version.lstrip("vV")
    trust_path = trust_json_path or REPO_ROOT / "research" / "trust.json"
    trust = json.loads(trust_path.read_text(encoding="utf-8"))
    constitution_sha256 = trust["constitution_sha256"]
    trusted_public_keys = [
        bytes.fromhex(key["public_hex"])
        for key in trust["keys"]
        if not key.get("revoked", False)
    ]
    manifest_src = artifact_manifest_path or DEFAULT_ARTIFACT_MANIFEST
    required_paths, forbidden_paths = _load_artifact_manifest(manifest_src)

    errors: list[str] = []

    payload_name = f"pai-payload-{clean_version}-win-x64.zip"
    desktop_name = f"pai-desktop-{clean_version}-win-x64.zip"
    archive_names = (payload_name, desktop_name)

    outer_manifest_path = dist_dir / "manifest.json"
    sums_path = dist_dir / "SHA256SUMS.txt"

    # Compute actual hashes/sizes of outer archives
    actual_outer: dict[str, tuple[str, int]] = {}
    for name in archive_names:
        apath = dist_dir / name
        if not apath.is_file():
            errors.append(f"Missing outer release archive: {apath}")
        elif apath.stat().st_size == 0:
            errors.append(f"Outer release archive is empty: {apath}")
        else:
            actual_outer[name] = (_sha256_file(apath), apath.stat().st_size)

    # Verify outer dist/manifest.json
    if not outer_manifest_path.is_file():
        errors.append(f"Missing outer release manifest: {outer_manifest_path}")
    else:
        try:
            outer_manifest = json.loads(outer_manifest_path.read_text(encoding="utf-8"))
            if not isinstance(outer_manifest, dict):
                errors.append(
                    f"Outer manifest.json must be a JSON object: {outer_manifest_path}"
                )
            else:
                outer_channel = outer_manifest.get("channel")
                if (
                    not isinstance(outer_channel, str)
                    or outer_channel not in VALID_RELEASE_CHANNELS
                ):
                    errors.append(
                        f"Outer manifest.json has invalid channel {outer_channel!r} "
                        f"(expected 'stable' or 'beta')"
                    )
                else:
                    semver_match = SEMVER_REGEX.match(clean_version)
                    if (
                        semver_match
                        and semver_match.group("prerelease")
                        and outer_channel == "stable"
                    ):
                        errors.append(
                            f"Outer manifest.json channel 'stable' is invalid for "
                            f"prerelease version '{clean_version}' (expected 'beta')"
                        )

            outer_files = (
                outer_manifest.get("files")
                if isinstance(outer_manifest, dict)
                else None
            )
            if not isinstance(outer_files, dict):
                errors.append(
                    f"Outer manifest.json missing 'files' object: {outer_manifest_path}"
                )
            else:
                for name in archive_names:
                    entry = outer_files.get(name)
                    if not isinstance(entry, dict):
                        errors.append(f"Outer manifest.json missing entry for {name}")
                        continue
                    exp_sha = str(entry.get("sha256", "")).lower()
                    exp_size = entry.get("size")
                    if name in actual_outer:
                        act_sha, act_size = actual_outer[name]
                        if exp_sha != act_sha:
                            errors.append(
                                f"Outer manifest.json SHA-256 mismatch for {name} "
                                f"(manifest={exp_sha[:16]}..., actual={act_sha[:16]}...)"
                            )
                        if exp_size != act_size:
                            errors.append(
                                f"Outer manifest.json size mismatch for {name} "
                                f"(manifest={exp_size}, actual={act_size})"
                            )
        except Exception as exc:
            errors.append(f"Invalid outer manifest.json ({exc})")

    # Verify outer dist/SHA256SUMS.txt
    if not sums_path.is_file():
        errors.append(f"Missing outer checksum file: {sums_path}")
    else:
        try:
            sums_entries = _parse_sha256sums(sums_path)
            for name in archive_names:
                if name not in sums_entries:
                    errors.append(f"SHA256SUMS.txt missing entry for {name}")
                elif name in actual_outer:
                    act_sha, _ = actual_outer[name]
                    if sums_entries[name] != act_sha:
                        errors.append(
                            f"SHA256SUMS.txt mismatch for {name} "
                            f"(sums={sums_entries[name][:16]}..., actual={act_sha[:16]}...)"
                        )
        except Exception as exc:
            errors.append(f"Invalid SHA256SUMS.txt ({exc})")

    # Verify contents and inner manifest of both archives
    for name in archive_names:
        _verify_single_archive(
            dist_dir / name,
            required_paths,
            forbidden_paths,
            errors,
            expected_version=clean_version,
            constitution_sha256=constitution_sha256,
            trusted_public_keys=trusted_public_keys,
            require_signed=require_signed,
        )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify HUGUR/PAI Windows release zip archives, manifests, and SHA-256 checksums."
    )
    parser.add_argument(
        "--version", "-v", required=True, help="Release version (e.g. 1.5.2)"
    )
    parser.add_argument(
        "--dist-dir",
        "-d",
        default="dist",
        help="Directory containing release artifacts",
    )
    parser.add_argument(
        "--artifact-manifest",
        "-m",
        default=str(DEFAULT_ARTIFACT_MANIFEST),
        help="Path to shared release_artifacts.json manifest",
    )
    parser.add_argument(
        "--require-signed",
        action="store_true",
        help="Require a valid rel-1 manifest.sig in both release archives.",
    )
    args = parser.parse_args()

    dist_dir = Path(args.dist_dir)
    if not dist_dir.is_absolute():
        dist_dir = REPO_ROOT / dist_dir
    manifest_path = Path(args.artifact_manifest)
    if not manifest_path.is_absolute():
        manifest_path = REPO_ROOT / manifest_path

    try:
        errors = verify_release_archives(
            args.version, dist_dir, manifest_path, require_signed=args.require_signed
        )
    except ReleaseVerificationError as exc:
        errors = exc.errors

    clean_version = args.version.lstrip("vV")
    if errors:
        print(
            f"[FAIL] Release archive verification failed for v{clean_version} ({len(errors)} error(s)):",
            file=sys.stderr,
        )
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"[OK] Release archive verification passed for v{clean_version} in {dist_dir}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
