"""Internal hardware submodule for research.pai_setup."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_SUBJECT as OLLAMA_EXPECTED_SUBJECT,
)
from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_THUMBPRINT as OLLAMA_EXPECTED_THUMBPRINT,
)
from research.authenticode_verifier import (  # noqa: E402
    OllamaVerificationError as OllamaVerificationError,
)
from research.authenticode_verifier import (  # noqa: E402
    SetupError as SetupError,
)
from research.authenticode_verifier import (  # noqa: E402
    verify_authenticode_publisher as verify_authenticode_publisher,
)
from research.subprocess_win32 import no_window_kwargs  # noqa: E402

logger = logging.getLogger("pai_setup")
MODULE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = MODULE_DIR / "catalog.json"

ed25519_ref: Any
try:
    from research import ed25519_ref as _ed25519_ref

    ed25519_ref = _ed25519_ref
except ImportError:
    ed25519_ref = None


# -----------------------------------------------------------------------------
# Exceptions
# -----------------------------------------------------------------------------
class CatalogSecurityError(SetupError):
    """Raised when catalog signature, integrity, freshness, or monotonic version check fails."""


class DownloadCancelledError(SetupError):
    """Raised when a model or installer download is cancelled by the user (§6, Milestone P4)."""


class ModelPullError(SetupError):
    """Raised when an Ollama model pull operation fails (Milestone P4)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


# -----------------------------------------------------------------------------
# Hardware Survey (§4, §5, ADR-012, Finding CE, Finding DR)
# -----------------------------------------------------------------------------
@dataclass
class HardwareProfile:
    total_ram_mb: float | None
    avail_ram_mb: float | None
    free_disk_bytes: int
    total_disk_bytes: int
    model_drive: str
    gpu_name: str | None
    dedicated_vram_mb: float
    gpu_driver_version: str | None
    cpu_cores: int
    cpu_logical: int
    cpu_name: str | None
    npu_detected: bool
    npu_name: str | None
    ram_source: str = "telemetry"
    npu_note: str = "detected, not used in this version (ADR-012)"
    windows_version: str | None = None
    all_gpus: list[dict[str, Any]] = field(default_factory=list)


def survey_ram_windows() -> tuple[float | None, float | None, str]:
    """Queries total and available physical RAM using HardwareTelemetry (Finding DR)."""
    try:
        from research.hardware_telemetry import HardwareTelemetry

        snap = HardwareTelemetry().get_system_snapshot()
        tot = snap.get("total_ram_gb")
        avail = snap.get("avail_ram_mb")
        if tot is not None and avail is not None:
            return round(tot * 1024.0, 1), round(avail, 1), "telemetry"
    except Exception as exc:
        logger.debug("Ignoring hardware probe fallback error: %s", exc)
    return None, None, "unavailable"


def survey_disk_free(target_path: str | Path | None = None) -> tuple[int, int, str]:
    """
    Queries free and total disk bytes on the drive hosting the model store.
    Prioritizes OLLAMA_MODELS env var before defaulting to ~/.ollama/models.
    """
    if not target_path:
        env_models = os.environ.get("OLLAMA_MODELS")
        if env_models:
            target_path = Path(env_models)
        else:
            user_prof = os.environ.get("USERPROFILE", os.path.expanduser("~"))
            target_path = Path(user_prof) / ".ollama" / "models"

    p = Path(target_path).resolve()
    probe_dir = p
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent

    try:
        usage = shutil.disk_usage(str(probe_dir))
        drive = probe_dir.drive or str(probe_dir)
        return usage.free, usage.total, drive
    except Exception as e:
        logger.warning("Failed to inspect disk usage: %s", e)
        return 50 * 1024 * 1024 * 1024, 250 * 1024 * 1024 * 1024, "C:"


def probe_nvidia_smi_vram() -> float:
    """Attempts nvidia-smi query to get true dedicated VRAM in MiB."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            **no_window_kwargs(
                {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 5,
                }
            ),
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return float(proc.stdout.strip().splitlines()[0].strip())
    except Exception as exc:
        logger.debug("Ignoring hardware probe fallback error: %s", exc)
    return 0.0


def survey_gpu_windows() -> tuple[str | None, float, str | None, list[dict[str, Any]]]:
    """
    Surveys GPU using Get-CimInstance Win32_VideoController.
    Handles multi-GPU setups, selecting discrete GPU with highest dedicated VRAM.
    Returns (gpu_name, dedicated_vram_mb, driver_version, all_gpus).
    """
    if sys.platform != "win32":
        return None, 0.0, None, []

    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM, DriverVersion | ConvertTo-Json -Compress",
    ]
    try:
        proc = subprocess.run(
            cmd,
            **no_window_kwargs(
                {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 10,
                }
            ),
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            controllers = raw if isinstance(raw, list) else [raw]

            all_gpus: list[dict[str, Any]] = []
            best_gpu = None
            max_vram = 0.0
            best_driver = None

            for ctrl in controllers:
                name = ctrl.get("Name", "")
                driver = ctrl.get("DriverVersion", "")
                vram_bytes = ctrl.get("AdapterRAM", 0) or 0
                vram_mb = vram_bytes / (1024 * 1024)

                # Check nvidia-smi if NVIDIA to bypass 4GB Win32_VideoController cap
                if "nvidia" in name.lower():
                    nv_mb = probe_nvidia_smi_vram()
                    if nv_mb > 0:
                        vram_mb = nv_mb

                gpu_entry = {
                    "name": name,
                    "vram_mb": round(vram_mb, 1),
                    "driver_version": driver,
                }
                all_gpus.append(gpu_entry)

                # Priority: NVIDIA / AMD discrete over integrated Intel / Microsoft basic
                is_discrete = any(
                    d in name.lower() for d in ("nvidia", "geforce", "radeon", "amd")
                )
                current_is_discrete = best_gpu and any(
                    d in best_gpu.lower()
                    for d in ("nvidia", "geforce", "radeon", "amd")
                )

                if is_discrete and not current_is_discrete:
                    max_vram = vram_mb
                    best_gpu = name
                    best_driver = driver
                elif is_discrete == current_is_discrete and vram_mb > max_vram:
                    max_vram = vram_mb
                    best_gpu = name
                    best_driver = driver
                elif best_gpu is None:
                    max_vram = vram_mb
                    best_gpu = name
                    best_driver = driver

            return best_gpu, round(max_vram, 1), best_driver, all_gpus
    except Exception as e:
        logger.debug("PowerShell GPU survey failed: %s", e)

    return None, 0.0, None, []


def survey_cpu_windows() -> tuple[int, int, str]:
    """Queries real physical cores and logical processors from Win32_Processor."""
    if sys.platform != "win32":
        cores = os.cpu_count() or 4
        return max(1, cores // 2), cores, "x86_64"

    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors | ConvertTo-Json -Compress",
    ]
    try:
        proc = subprocess.run(
            cmd,
            **no_window_kwargs(
                {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 10,
                }
            ),
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            proc_info = raw[0] if isinstance(raw, list) else raw
            name = proc_info.get("Name", os.environ.get("PROCESSOR_IDENTIFIER", "CPU"))
            cores = int(proc_info.get("NumberOfCores", 1))
            logical = int(
                proc_info.get("NumberOfLogicalProcessors", os.cpu_count() or 1)
            )
            return max(1, cores), max(1, logical), name
    except Exception as e:
        logger.debug("CPU survey query failed: %s", e)

    cores = os.cpu_count() or 4
    return max(1, cores // 2), cores, os.environ.get("PROCESSOR_IDENTIFIER", "x86_64")


def survey_npu_windows() -> tuple[bool, str | None]:
    """
    Detects presence of an NPU (Neural Processing Unit, e.g. AMD XDNA, Intel AI Boost).
    ADR-012: 'detected, not used in this version'.
    """
    if sys.platform != "win32":
        return False, None

    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match 'NPU|XDNA|Neural|AI Boost' } | Select-Object -ExpandProperty Name | ConvertTo-Json -Compress",
    ]
    try:
        proc = subprocess.run(
            cmd,
            **no_window_kwargs(
                {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 10,
                }
            ),
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            names = raw if isinstance(raw, list) else [raw]
            if names:
                return True, str(names[0])
    except Exception as e:
        logger.debug("NPU survey probe failed: %s", e)

    return False, None


def collect_hardware_survey(
    model_drive_path: str | Path | None = None,
    allow_mock: bool = False,
) -> HardwareProfile:
    """
    Performs full local hardware survey.
    On non-Windows platforms, raises NotImplementedError unless allow_mock is True.
    """
    all_gpus: list[dict[str, Any]]
    if sys.platform != "win32":
        if not allow_mock:
            raise NotImplementedError(
                "Hardware survey is only supported on Windows (ADR-012)"
            )
        total_ram, avail_ram, ram_source = 16384.0, 8192.0, "telemetry"
        gpu_name, vram_mb, driver_ver, all_gpus = None, 0.0, None, []
        cpu_cores, cpu_logical, cpu_name = 4, 8, "Mock-CPU"
        npu_detected, npu_name = False, None
        win_ver = None
    else:
        total_ram, avail_ram, ram_source = survey_ram_windows()
        gpu_name, vram_mb, driver_ver, all_gpus = survey_gpu_windows()
        cpu_cores, cpu_logical, cpu_name = survey_cpu_windows()
        npu_detected, npu_name = survey_npu_windows()
        wv = sys.getwindowsversion()
        win_ver = f"{wv.major}.{wv.minor}.{wv.build}"

    free_disk, total_disk, drive = survey_disk_free(model_drive_path)

    return HardwareProfile(
        total_ram_mb=total_ram,
        avail_ram_mb=avail_ram,
        ram_source=ram_source,
        free_disk_bytes=free_disk,
        total_disk_bytes=total_disk,
        model_drive=drive,
        gpu_name=gpu_name,
        dedicated_vram_mb=vram_mb,
        gpu_driver_version=driver_ver,
        cpu_cores=cpu_cores,
        cpu_logical=cpu_logical,
        cpu_name=cpu_name,
        npu_detected=npu_detected,
        npu_name=npu_name,
        windows_version=win_ver,
        all_gpus=all_gpus,
    )
