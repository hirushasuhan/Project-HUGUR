#!/usr/bin/env python3
"""Add an offline signature to CI draft archives and verify before publication."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packaging.build_portable_zip import FIXED_ZIP_DATETIME  # noqa: E402
from research.ed25519_ref import verify  # noqa: E402
from tools.package_release import sha256_file  # noqa: E402
from tools.verify_release_archive import verify_release_archives  # noqa: E402


def finalize_signed_release(
    version: str,
    unsigned_dir: Path,
    signature_path: Path,
    output_dir: Path,
    *,
    trust_json_path: Path = REPO_ROOT / "research" / "trust.json",
    artifact_manifest_path: Path = REPO_ROOT / "packaging" / "release_artifacts.json",
) -> None:
    if output_dir.exists():
        raise ValueError("Signed output directory already exists")
    errors = verify_release_archives(
        version,
        unsigned_dir,
        artifact_manifest_path,
        trust_json_path=trust_json_path,
    )
    if errors:
        raise ValueError(f"Unsigned draft archive failed verification: {errors}")

    clean_version = version.lstrip("vV")
    names = (
        f"pai-payload-{clean_version}-win-x64.zip",
        f"pai-desktop-{clean_version}-win-x64.zip",
    )
    manifests: list[bytes] = []
    for name in names:
        with zipfile.ZipFile(unsigned_dir / name) as archive:
            if "manifest.sig" in archive.namelist():
                raise ValueError(f"{name} is already signed")
            manifests.append(archive.read("manifest.json"))
    if manifests[0] != manifests[1]:
        raise ValueError("Draft archives contain different inner manifests")

    signature = signature_path.read_bytes()
    trust = json.loads(trust_json_path.read_text(encoding="utf-8"))
    trusted = [
        bytes.fromhex(key["public_hex"])
        for key in trust["keys"]
        if not key.get("revoked", False)
    ]
    if len(signature) != 64 or not any(
        verify(public, manifests[0], signature) for public in trusted
    ):
        raise ValueError(
            "Offline signature does not match the exact manifest or trust root"
        )

    output_dir.mkdir(parents=True)
    outer = json.loads((unsigned_dir / "manifest.json").read_text(encoding="utf-8"))
    for name in names:
        destination = output_dir / name
        shutil.copy2(unsigned_dir / name, destination)
        with zipfile.ZipFile(
            destination, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            sig_info = zipfile.ZipInfo("manifest.sig", date_time=FIXED_ZIP_DATETIME)
            sig_info.compress_type = zipfile.ZIP_DEFLATED
            sig_info.create_system = 3
            sig_info.external_attr = 0o644 << 16
            archive.writestr(sig_info, signature)
        outer["files"][name] = {
            "sha256": sha256_file(destination),
            "size": destination.stat().st_size,
        }

    (output_dir / "manifest.json").write_text(
        json.dumps(outer, indent=2), encoding="utf-8"
    )
    (output_dir / "SHA256SUMS.txt").write_text(
        "".join(f"{outer['files'][name]['sha256']}  {name}\n" for name in names),
        encoding="utf-8",
    )
    errors = verify_release_archives(
        version,
        output_dir,
        artifact_manifest_path,
        require_signed=True,
        trust_json_path=trust_json_path,
    )
    if errors:
        raise ValueError(f"Signed release verification failed: {errors}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--unsigned-dir", type=Path, required=True)
    parser.add_argument("--signature", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    finalize_signed_release(
        args.version, args.unsigned_dir, args.signature, args.output_dir
    )
    print(f"Signed release archives verified in {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
