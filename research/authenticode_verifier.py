"""Leaf Authenticode publisher verification helpers for Windows Ollama binaries.

Extracted from ``research/pai_setup.py`` to break the circular dependency between
``research/pai_setup.py`` and ``research/service_manager.py``.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from research.subprocess_win32 import no_window_kwargs

logger = logging.getLogger("pai_setup")

OLLAMA_EXPECTED_SUBJECT = (
    "CN=Ollama Inc., O=Ollama Inc., L=Toronto, S=Ontario, C=CA, SERIALNUMBER=2713355, "
    "OID.2.5.4.15=Private Organization, OID.1.3.6.1.4.1.311.60.2.1.2=Ontario, OID.1.3.6.1.4.1.311.60.2.1.3=CA"
)
OLLAMA_EXPECTED_THUMBPRINT = "716CD3BC8C02361431A18F56F98C72DE88066103"


class SetupError(Exception):
    """Base exception for setup and survey failures."""


class OllamaVerificationError(SetupError):
    """Raised when Ollama installer verification fails."""


def verify_authenticode_publisher(
    installer_path: Path | str,
    expected_subject: str = OLLAMA_EXPECTED_SUBJECT,
    expected_thumbprint: str = OLLAMA_EXPECTED_THUMBPRINT,
    expected_thumbprints: list[str] | None = None,
) -> bool:
    """
    Verifies that a Windows binary carries a valid Authenticode signature
    matching the official Ollama Inc. Subject and Thumbprint (Findings CC & CL).
    Supports multiple accepted thumbprints for key rotation via catalog (Finding CL).
    Fails closed on non-Windows platforms.
    """
    if sys.platform != "win32":
        raise OllamaVerificationError(
            "Authenticode publisher verification is only supported on Windows (fail-closed)"
        )

    p = Path(installer_path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"File not found for publisher verification: {p}")

    allowed_thumbprints = [
        t.strip().upper()
        for t in (expected_thumbprints or [expected_thumbprint])
        if t.strip()
    ]
    if not allowed_thumbprints:
        raise OllamaVerificationError(
            "No accepted thumbprints configured for Authenticode verification"
        )

    # Use the OS PowerShell binary and its own Security module. A parent process
    # can prepend other module roots to PSModulePath; PowerShell 5.1 may then load
    # incompatible type data before Get-AuthenticodeSignature is available.
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    ps_path = (
        Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    security_modules = ps_path.parent / "Modules"
    security_module = (
        security_modules
        / "Microsoft.PowerShell.Security"
        / "Microsoft.PowerShell.Security.psd1"
    )
    if not ps_path.is_file() or not security_module.is_file():
        raise OllamaVerificationError(
            "Windows PowerShell Authenticode verifier is unavailable"
        )

    # Pass paths and parameters via environment variables to prevent quote escaping bugs.
    env = os.environ.copy()
    env["PSModulePath"] = str(security_modules)
    env["PAI_SECURITY_MODULE"] = str(security_module)
    env["PAI_INSTALLER_TARGET"] = str(p)
    env["PAI_EXPECTED_SUBJECT"] = expected_subject
    env["PAI_EXPECTED_THUMBPRINTS"] = ";".join(allowed_thumbprints)

    ps_code = (
        "try { Import-Module -Name $env:PAI_SECURITY_MODULE -ErrorAction Stop } "
        "catch { Write-Error 'Windows Authenticode module unavailable'; exit 4 }; "
        "$sig = Get-AuthenticodeSignature -LiteralPath $env:PAI_INSTALLER_TARGET; "
        "if ($sig.Status -ne 'Valid') { "
        "  Write-Error ('Invalid signature status: ' + $sig.Status); exit 1 "
        "}; "
        "$cert = $sig.SignerCertificate; "
        "$allowed = ($env:PAI_EXPECTED_THUMBPRINTS -split ';'); "
        "if ($allowed -notcontains $cert.Thumbprint.ToUpperInvariant()) { "
        "  Write-Error ('Thumbprint not in accepted list: ' + $cert.Thumbprint); exit 2 "
        "}; "
        "if ($cert.Subject -ne $env:PAI_EXPECTED_SUBJECT) { "
        "  Write-Error ('Subject mismatch: ' + $cert.Subject); exit 3 "
        "}; "
        "exit 0"
    )

    cmd = [str(ps_path), "-NoProfile", "-NonInteractive", "-Command", ps_code]
    try:
        proc = subprocess.run(
            cmd,
            **no_window_kwargs(
                {
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 15,
                }
            ),
            check=False,
        )
        if proc.returncode == 0:
            return True
        if proc.returncode == 4:
            raise OllamaVerificationError(
                "Windows PowerShell Authenticode verifier could not initialize"
            )
        err_msg = proc.stderr.strip() or proc.stdout.strip()
        logger.error(
            "Authenticode verification failed: %s (code %d)", err_msg, proc.returncode
        )
        raise OllamaVerificationError(
            "Ollama digital signature did not match the publisher certificate known to HUGUR. "
            "If Ollama was recently updated or renewed its certificate, start Ollama manually from the Start Menu, or run 'hugur setup'."
        )
    except Exception as e:
        if isinstance(e, OllamaVerificationError):
            raise
        raise OllamaVerificationError(
            f"Failed to execute Authenticode verification: {e}"
        ) from e
