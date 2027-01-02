"""NVIDIA OMS verification through the upstream model-signing implementation."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from research.subprocess_win32 import no_window_kwargs

NVIDIA_ROOT_SHA256 = "fc15d9749a8933482b896e2b204fa59dc7bd86aac48e508d159a8c6dd14420fc"


def verify_nvidia_bundle(
    directory: Path, kind: str = "skill", verifier_python: str | None = None
) -> dict:
    """Verify the complete bundle using HUGUR's separately distributed NVIDIA root."""
    if kind not in ("skill", "plugin"):
        raise ValueError("Unknown NVIDIA bundle kind")
    root = Path(__file__).with_name("nvidia_agent_root.pem")
    if not root.is_file():
        raise ValueError("NVIDIA certificate trust anchor is unavailable")
    if hashlib.sha256(root.read_bytes()).hexdigest() != NVIDIA_ROOT_SHA256:
        raise ValueError(
            "NVIDIA certificate trust anchor differs from its reviewed pin"
        )
    signature = directory / f"{kind}.oms.sig"
    if not signature.is_file() or signature.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("NVIDIA bundle signature is missing or oversized")
    interpreter = Path(
        verifier_python or os.environ.get("HUGUR_SIGNATURE_PYTHON") or sys.executable
    ).absolute()
    if not interpreter.is_file():
        raise ValueError("Signature verifier Python interpreter is unavailable")
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE"}
    }
    environment["OTEL_SDK_DISABLED"] = "true"
    # NVIDIA plugin signatures exclude detached signatures of bundled skills.
    # Verify the remaining directory strictly instead of allowing arbitrary unsigned files.
    ignored = []
    temporary = None
    verification_directory = directory
    if kind == "plugin":
        pending = [directory]
        count = 0
        size = 0
        while pending:
            for item in pending.pop().iterdir():
                count += 1
                if count > 1024 or item.is_symlink() or item.is_junction():
                    raise ValueError(
                        "Plugin signature input contains links or too many entries"
                    )
                if item.is_dir():
                    pending.append(item)
                else:
                    size += item.stat().st_size
                    if size > 32 * 1024 * 1024:
                        raise ValueError("Plugin signature input exceeds byte limit")
                    relative = item.relative_to(directory)
                    if (
                        len(relative.parts) >= 3
                        and relative.parts[0] == "skills"
                        and item.name == "skill.oms.sig"
                    ):
                        ignored.append(relative.as_posix())
        if ignored:
            temporary = tempfile.TemporaryDirectory(prefix="hugur-signature-")
            verification_directory = Path(temporary.name) / "bundle"
            shutil.copytree(
                directory,
                verification_directory,
                ignore=lambda parent, names: [
                    name
                    for name in names
                    if (Path(parent) / name).relative_to(directory).as_posix()
                    in ignored
                ],
            )
    try:
        result = subprocess.run(
            [
                str(interpreter),
                "-I",
                "-m",
                "model_signing",
                "verify",
                "certificate",
                str(verification_directory.absolute()),
                "--signature",
                str((verification_directory / f"{kind}.oms.sig").absolute()),
                "--certificate_chain",
                str(root.absolute()),
            ],
            check=False,
            **no_window_kwargs(
                {"capture_output": True, "timeout": 60, "env": environment}
            ),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("NVIDIA signature verifier timed out") from exc
    finally:
        if temporary is not None:
            temporary.cleanup()
    if result.returncode:
        raise ValueError(
            "NVIDIA signature verification failed. Install the verified-plugins dependencies and check bundle integrity."
        )
    return {
        "status": "verified",
        "format": "OMS certificate",
        "trust_anchor_sha256": hashlib.sha256(root.read_bytes()).hexdigest(),
        "signature_sha256": hashlib.sha256(signature.read_bytes()).hexdigest(),
        "unsigned_files": "detached_child_signatures_only" if ignored else "rejected",
        "excluded_signature_files": sorted(ignored),
    }
