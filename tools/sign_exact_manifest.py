#!/usr/bin/env python3
"""Offline owner tool: sign exact release manifest bytes with the rel-1 key.

Run this on the offline signing machine. Never copy the private key to CI or
the development checkout. The resulting 64-byte signature may be shared.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.sign_catalog import load_private_key_file  # noqa: E402


def sign_exact_manifest(
    manifest_path: Path, key_path: Path, trust_path: Path, output_path: Path
) -> None:
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    trust = json.loads(trust_path.read_text(encoding="utf-8"))
    if (
        type(manifest.get("format")) is not int
        or manifest.get("format") != 1
        or manifest.get("product") != "pai-desktop"
        or manifest.get("constitution_sha256") != trust.get("constitution_sha256")
        or not isinstance(manifest.get("files"), dict)
        or not manifest["files"]
    ):
        raise ValueError("Release manifest identity or Constitution hash mismatch")

    private_key = load_private_key_file(key_path)
    public = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    trusted = {
        bytes.fromhex(key["public_hex"])
        for key in trust["keys"]
        if not key.get("revoked", False)
    }
    if public not in trusted:
        raise ValueError("Signing key does not match an active release trust key")

    signature = private_key.sign(manifest_bytes)
    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(signature)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--trust", type=Path, default=Path("research/trust.json"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    sign_exact_manifest(args.manifest, args.key, args.trust, args.out)
    print(f"Signed exact manifest bytes to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
