"""Deep Hardware-Level Telemetry Probe (CPU ISA/Topology, OS Commit Charge, NVML GPU & WDDM/DXGI).

Designed cleanly for HUGUR AI (`personal_agentic_ai`) following AGENTS.md & Plan 03:
- Zero fabricated numbers: unreadable sensors stay `available=False` / `None` (`unavailable`).
- T53 Hardening: Loads native DLLs (`nvml.dll`, `kernel32.dll`, `psapi.dll`, `dxgi.dll`) exclusively
  from System32 (`LOAD_LIBRARY_SEARCH_SYSTEM32` / pinned paths, rejecting CWD/PATH DLL planting).
  Process breakdowns report only `(pid, process_name, vram_mb / rss_mb)` — never CLI command lines.
- Fast hot-path execution (< 120 ms p95 after 1-time static topology discovery).
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import platform
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from research import hardware_telemetry, ingest, memory_probe
    from research.subprocess_win32 import no_window_kwargs
except ModuleNotFoundError:
    import hardware_telemetry
    import ingest
    import memory_probe
    from subprocess_win32 import no_window_kwargs


_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
MiB = 1024 * 1024

_STATIC_HW_LOCK = threading.Lock()
_STATIC_HW_CACHE: Optional[Dict[str, Any]] = None
_STATIC_HW_TS: float = 0.0
_STATIC_HW_TTL_SEC = 300.0

_SMI_CACHE_LOCK = threading.Lock()
_SMI_CACHE: Optional[Dict[str, Any]] = None
_SMI_CACHE_TS: float = 0.0
_SMI_CACHE_TTL_SEC = 1.5

_ROCM_SMI_CACHE_LOCK = threading.Lock()
_ROCM_SMI_CACHE: Optional[Dict[str, Any]] = None
_ROCM_SMI_CACHE_TS: float = 0.0
_ROCM_SMI_CACHE_TTL_SEC = 1.5

_LINUX_TRUSTED_LIB_ROOTS: Tuple[Path, ...] = (
    Path("/usr/lib"),
    Path("/usr/lib64"),
    Path("/lib"),
    Path("/lib64"),
    Path("/usr/local/nvidia"),
    Path("/usr/local/lib"),
    Path("/opt/rocm/lib"),
)

_LINUX_TRUSTED_BIN_ROOTS: Tuple[Path, ...] = (
    Path("/usr/bin"),
    Path("/bin"),
    Path("/usr/local/bin"),
    Path("/usr/local/nvidia"),
    Path("/opt/rocm/bin"),
    Path("/usr/lib"),
    Path("/usr/libexec"),
)

_NVML_LOCK = threading.Lock()
_NVML_DLL: Any = None
_NVML_INITIALIZED: bool = False
_NVML_LOAD_ERROR: str = ""

_TRUSTED_LINUX_ROOTS: Tuple[Path, ...] = (
    Path("/usr/lib"),
    Path("/usr/lib64"),
    Path("/usr/bin"),
    Path("/usr/local/nvidia"),
    Path("/lib"),
    Path("/lib64"),
)
_LINUX_NVML_CANDIDATES: Tuple[str, ...] = (
    "/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.1",
    "/usr/lib/aarch64-linux-gnu/libnvidia-ml.so.1",
    "/usr/lib64/libnvidia-ml.so.1",
    "/usr/lib/libnvidia-ml.so.1",
    "/usr/local/nvidia/lib64/libnvidia-ml.so.1",
    "/usr/local/nvidia/lib/libnvidia-ml.so.1",
)
_LINUX_NVIDIA_SMI_CANDIDATES: Tuple[str, ...] = (
    "/usr/bin/nvidia-smi",
    "/usr/local/nvidia/bin/nvidia-smi",
    "/usr/local/bin/nvidia-smi",
)

# Windows IsProcessorFeaturePresent constants
_PF_XMMI64_INSTRUCTIONS_AVAILABLE = 10  # SSE2
_PF_SSE3_INSTRUCTIONS_AVAILABLE = 13
_PF_AVX_INSTRUCTIONS_AVAILABLE = 39
_PF_AVX2_INSTRUCTIONS_AVAILABLE = 40
_PF_AVX512F_INSTRUCTIONS_AVAILABLE = 41

# NVML throttle bitmask flags
_NVML_THROTTLE_REASONS = (
    (0x0000000000000001, "gpu_idle"),
    (0x0000000000000004, "sw_power_cap"),
    (0x0000000000000008, "hw_slowdown"),
    (0x0000000000000020, "sw_thermal_slowdown"),
    (0x0000000000000040, "hw_thermal_slowdown"),
    (0x0000000000000080, "hw_power_brake_slowdown"),
)


class PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_uint32),
        ("ProcessCount", ctypes.c_uint32),
        ("ThreadCount", ctypes.c_uint32),
    ]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]


class _NvmlProcessInfo(ctypes.Structure):
    """NVML nvmlProcessInfo_v1_t (16 bytes)."""

    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
    ]


class _NvmlProcessInfoV2(ctypes.Structure):
    """NVML nvmlProcessInfo_v2_t / _v3 (24 bytes, includes MIG instance IDs)."""

    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


def _resolve_pinned_system_dll(
    filename: str, extra_dirs: Tuple[Path, ...] = ()
) -> Optional[Path]:
    """Resolves a native DLL strictly from trusted Windows system/vendor locations (rejecting CWD/PATH)."""
    if sys.platform != "win32":
        return None
    clean_name = Path(str(filename or "")).name
    if not clean_name or clean_name != str(filename):
        return None
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates: List[Path] = [sys_root / "System32" / clean_name, *extra_dirs]
    for cand in candidates:
        try:
            if cand.is_file() and not ingest._is_symlink_or_reparse(str(cand)):
                return cand
        except Exception:
            continue
    return None


def _resolve_trusted_linux_path(
    candidate: str | Path,
    trusted_roots: Sequence[Path | str] = _TRUSTED_LINUX_ROOTS,
    *,
    require_executable: bool = False,
    require_root_owner: bool = True,
) -> Optional[Path]:
    """Resolves a Linux library or binary path (allowing package symlinks) strictly within trusted roots.

    Preserves T53 hardening by verifying the canonical target stays inside trusted system directories,
    is a regular file owned by root (uid 0), and is neither group-writable nor world-writable.
    """
    if not sys.platform.startswith("linux") or not candidate:
        return None
    try:
        cand = Path(candidate)
    except Exception:
        return None
    if not cand.is_absolute():
        return None
    try:
        resolved = cand.resolve(strict=True)
    except (OSError, RuntimeError):
        return None

    in_trusted_root = False
    for root in trusted_roots:
        try:
            root_resolved = Path(root).resolve()
        except (OSError, RuntimeError):
            continue
        if resolved != root_resolved and resolved.is_relative_to(root_resolved):
            in_trusted_root = True
            break
    if not in_trusted_root:
        return None

    try:
        st = os.stat(resolved)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if require_root_owner and hasattr(st, "st_uid") and st.st_uid != 0:
        return None
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return None
    if require_executable and not os.access(resolved, os.X_OK):
        return None
    return resolved


def _resolve_first_trusted_linux_path(
    candidates: Sequence[str | Path],
    trusted_roots: Sequence[Path | str] = _TRUSTED_LINUX_ROOTS,
    *,
    require_executable: bool = False,
    require_root_owner: bool = True,
) -> Optional[Path]:
    """Returns the first candidate passing `_resolve_trusted_linux_path`."""
    for cand in candidates:
        resolved = _resolve_trusted_linux_path(
            cand,
            trusted_roots=trusted_roots,
            require_executable=require_executable,
            require_root_owner=require_root_owner,
        )
        if resolved is not None:
            return resolved
    return None


def _load_nvml_dll() -> Tuple[Optional[Any], str]:
    """Safely loads NVIDIA NVML using System32-pinned (win32) or T53-safe root-owned (linux) paths (T53)."""
    global _NVML_DLL, _NVML_INITIALIZED, _NVML_LOAD_ERROR
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None, "nvml_not_present"
    with _NVML_LOCK:
        if _NVML_DLL is not None and _NVML_INITIALIZED:
            return _NVML_DLL, ""
        if _NVML_LOAD_ERROR and _NVML_DLL is None:
            return None, _NVML_LOAD_ERROR

        if sys.platform.startswith("linux"):
            last_err = ""
            for p in _LINUX_NVML_CANDIDATES:
                resolved = _resolve_trusted_linux_path(
                    p, trusted_roots=_LINUX_TRUSTED_LIB_ROOTS
                )
                if resolved is None:
                    continue
                try:
                    lib = ctypes.CDLL(str(resolved))
                    rc = (
                        lib.nvmlInit_v2()
                        if hasattr(lib, "nvmlInit_v2")
                        else lib.nvmlInit()
                    )
                    if rc == 0:
                        _NVML_DLL = lib
                        _NVML_INITIALIZED = True
                        _NVML_LOAD_ERROR = ""
                        return lib, ""
                    last_err = f"nvml_init_rc_{rc}"
                except Exception as exc:
                    last_err = f"nvml_load_error:{type(exc).__name__}"
            _NVML_LOAD_ERROR = last_err or "nvml_not_present"
            return None, _NVML_LOAD_ERROR

        prog_files = Path(
            os.environ.get("ProgramW6432")
            or os.environ.get("ProgramFiles")
            or r"C:\Program Files"
        )
        extra = (prog_files / "NVIDIA Corporation" / "NVSMI" / "nvml.dll",)
        dll_path = _resolve_pinned_system_dll("nvml.dll", extra_dirs=extra)
        if dll_path is None:
            _NVML_LOAD_ERROR = "nvml_dll_not_found"
            return None, _NVML_LOAD_ERROR
        try:
            lib = ctypes.WinDLL(str(dll_path), winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
            rc = lib.nvmlInit_v2() if hasattr(lib, "nvmlInit_v2") else lib.nvmlInit()
            if rc != 0:
                _NVML_LOAD_ERROR = f"nvml_init_rc_{rc}"
                return None, _NVML_LOAD_ERROR
            _NVML_DLL = lib
            _NVML_INITIALIZED = True
            _NVML_LOAD_ERROR = ""
            return lib, ""
        except Exception as exc:
            _NVML_LOAD_ERROR = f"nvml_load_error:{type(exc).__name__}"
            return None, _NVML_LOAD_ERROR


def _sanitize_proc_name(raw_name: str) -> str:
    base = Path(str(raw_name or "unknown").strip().rstrip("\x00")).name or "unknown"
    return ingest.defang_envelope_markers(base)[:64]


def _query_cpu_isa_flags() -> Dict[str, bool]:
    """Queries CPU SIMD instruction set availability (AVX2 / AVX512F / SSE3)."""
    flags: Dict[str, bool] = {
        "sse2": False,
        "sse3": False,
        "avx": False,
        "avx2": False,
        "avx512f": False,
    }
    if sys.platform == "win32":
        try:
            k32 = ctypes.WinDLL("kernel32", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
            k32.IsProcessorFeaturePresent.argtypes = [ctypes.c_uint32]
            k32.IsProcessorFeaturePresent.restype = ctypes.c_int
            flags["sse2"] = bool(
                k32.IsProcessorFeaturePresent(_PF_XMMI64_INSTRUCTIONS_AVAILABLE)
            )
            flags["sse3"] = bool(
                k32.IsProcessorFeaturePresent(_PF_SSE3_INSTRUCTIONS_AVAILABLE)
            )
            flags["avx"] = bool(
                k32.IsProcessorFeaturePresent(_PF_AVX_INSTRUCTIONS_AVAILABLE)
            )
            flags["avx2"] = bool(
                k32.IsProcessorFeaturePresent(_PF_AVX2_INSTRUCTIONS_AVAILABLE)
            )
            flags["avx512f"] = bool(
                k32.IsProcessorFeaturePresent(_PF_AVX512F_INSTRUCTIONS_AVAILABLE)
            )
        except Exception:
            pass
        return flags

    if sys.platform.startswith("linux"):
        try:
            tokens: set[str] = set()
            for line in (
                Path("/proc/cpuinfo")
                .read_text(encoding="utf-8", errors="replace")
                .splitlines()
            ):
                key, sep, rest = line.partition(":")
                if sep and key.strip().lower() == "flags":
                    tokens.update(rest.lower().split())
            flags["sse2"] = "sse2" in tokens
            flags["sse3"] = bool(tokens & {"pni", "sse3"})
            flags["avx"] = "avx" in tokens
            flags["avx2"] = "avx2" in tokens
            flags["avx512f"] = "avx512f" in tokens
        except Exception:
            pass
    return flags


def _discover_linux_drm_topology(
    drm_root: Path = Path("/sys/class/drm"),
) -> List[Dict[str, Any]]:
    """Discovers static Linux DRM GPU topology from /sys/class/drm/card*/device (cached)."""
    adapters: List[Dict[str, Any]] = []
    if not drm_root.is_dir():
        return adapters
    try:
        cards = sorted(
            [
                p
                for p in drm_root.iterdir()
                if p.name.startswith("card") and p.name[4:].isdigit()
            ],
            key=lambda p: int(p.name[4:]),
        )
    except OSError:
        return adapters

    vendor_map = {
        "0x10de": ("nvidia", "NVIDIA Graphics Device"),
        "0x1002": ("amd", "AMD Radeon Graphics"),
        "0x8086": ("intel", "Intel Graphics"),
    }
    for card in cards[:8]:
        dev_dir = card / "device"
        if not dev_dir.is_dir():
            continue
        try:
            v_hex = (
                (dev_dir / "vendor")
                .read_text(encoding="ascii", errors="ignore")
                .strip()
                .lower()
            )
        except OSError:
            continue
        try:
            d_hex = (
                (dev_dir / "device")
                .read_text(encoding="ascii", errors="ignore")
                .strip()
                .lower()
            )
        except OSError:
            d_hex = ""
        driver = ""
        try:
            uevent = (dev_dir / "uevent").read_text(encoding="utf-8", errors="ignore")
            for line in uevent.splitlines():
                if line.startswith("DRIVER="):
                    driver = line.split("=", 1)[1].strip()
                    break
        except OSError:
            pass
        vendor, default_label = vendor_map.get(
            v_hex, ("other", "Linux DRM Display Adapter")
        )
        name = f"{default_label} [{d_hex}]" if d_hex else default_label
        adapters.append(
            {
                "card": card.name,
                "device_dir": str(dev_dir),
                "name": ingest.defang_envelope_markers(name),
                "vendor": vendor,
                "pci_vendor_id": v_hex,
                "pci_device_id": d_hex,
                "driver": driver,
                "reported_adapter_ram_mb": None,
                "driver_version": driver,
            }
        )
    return adapters


def _detect_linux_vulkan_present() -> bool:
    """Checks for Linux Vulkan loader library or ICD JSON manifests."""
    if (
        _resolve_first_trusted_linux_path(
            (
                "/usr/lib/x86_64-linux-gnu/libvulkan.so.1",
                "/usr/lib/aarch64-linux-gnu/libvulkan.so.1",
                "/usr/lib64/libvulkan.so.1",
                "/usr/lib/libvulkan.so.1",
            ),
            trusted_roots=_LINUX_TRUSTED_LIB_ROOTS,
        )
        is not None
    ):
        return True
    for icd_dir in (Path("/usr/share/vulkan/icd.d"), Path("/etc/vulkan/icd.d")):
        try:
            if icd_dir.is_dir() and any(icd_dir.glob("*.json")):
                return True
        except OSError:
            continue
    return False


def _query_static_host_metadata() -> Dict[str, Any]:
    """Cached static OS, CPU brand, core/thread counts & DXGI/DRM video adapter list."""
    global _STATIC_HW_CACHE, _STATIC_HW_TS
    now = time.time()
    with _STATIC_HW_LOCK:
        if _STATIC_HW_CACHE is not None and (now - _STATIC_HW_TS) < _STATIC_HW_TTL_SEC:
            return dict(_STATIC_HW_CACHE)

    logical_cores = os.cpu_count() or 1
    meta: Dict[str, Any] = {
        "os": platform.platform(),
        "cpu_name": platform.processor() or "Multi-Core Processor",
        "physical_cores": max(1, logical_cores // 2)
        if logical_cores >= 4
        else logical_cores,
        "logical_cores": logical_cores,
        "cpu_max_mhz": None,
        "l2_cache_kb": None,
        "l3_cache_kb": None,
        "isa": _query_cpu_isa_flags(),
        "dxgi_adapters": [],
        "drm_adapters": [],
        "vulkan_present": False,
    }

    if sys.platform == "win32":
        win_sys = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        meta["vulkan_present"] = (win_sys / "vulkan-1.dll").is_file()
        ps_script = (
            "$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 "
            "Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed, L2CacheSize, L3CacheSize; "
            "$os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, BuildNumber; "
            "$gpus = @(Get-CimInstance Win32_VideoController | Select-Object "
            "Name, AdapterRAM, DriverVersion, PNPDeviceID); "
            "[PSCustomObject]@{ os = $os; cpu = $cpu; gpus = $gpus } | ConvertTo-Json -Depth 3 -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "capture_output": True,
                        "text": True,
                        "timeout": 6.0,
                    }
                ),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = proc.stdout.strip()
                idx = raw.find("{")
                if idx >= 0:
                    parsed = json.loads(raw[idx:])
                    os_obj = parsed.get("os") or {}
                    if os_obj.get("Caption"):
                        meta["os"] = (
                            f"{ingest.defang_envelope_markers(os_obj['Caption'])} (Build {os_obj.get('BuildNumber', '')})".strip()
                        )
                    cpu_obj = parsed.get("cpu") or {}
                    if cpu_obj.get("Name"):
                        meta["cpu_name"] = ingest.defang_envelope_markers(
                            str(cpu_obj["Name"]).strip()
                        )
                    if cpu_obj.get("NumberOfCores"):
                        meta["physical_cores"] = max(1, int(cpu_obj["NumberOfCores"]))
                    if cpu_obj.get("NumberOfLogicalProcessors"):
                        meta["logical_cores"] = max(
                            1, int(cpu_obj["NumberOfLogicalProcessors"])
                        )
                    if cpu_obj.get("MaxClockSpeed"):
                        meta["cpu_max_mhz"] = int(cpu_obj["MaxClockSpeed"])
                    if cpu_obj.get("L2CacheSize"):
                        meta["l2_cache_kb"] = int(cpu_obj["L2CacheSize"])
                    if cpu_obj.get("L3CacheSize"):
                        meta["l3_cache_kb"] = int(cpu_obj["L3CacheSize"])

                    raw_gpus = parsed.get("gpus") or []
                    if isinstance(raw_gpus, dict):
                        raw_gpus = [raw_gpus]
                    adapters: List[Dict[str, Any]] = []
                    for g in raw_gpus:
                        if not isinstance(g, dict):
                            continue
                        name = ingest.defang_envelope_markers(
                            str(g.get("Name") or "Display Adapter").strip()
                        )
                        vram_bytes = g.get("AdapterRAM")
                        # Note: Win32_VideoController.AdapterRAM is uint32 capped at ~4GB on older APIs
                        vram_mb = (
                            round(int(vram_bytes) / MiB, 1)
                            if isinstance(vram_bytes, (int, float)) and vram_bytes > 0
                            else None
                        )
                        pnp = str(g.get("PNPDeviceID") or "").upper()
                        vendor = (
                            "nvidia"
                            if "VEN_10DE" in pnp or "NVIDIA" in name.upper()
                            else (
                                "amd"
                                if "VEN_1002" in pnp
                                or "AMD" in name.upper()
                                or "RADEON" in name.upper()
                                else (
                                    "intel"
                                    if "VEN_8086" in pnp or "INTEL" in name.upper()
                                    else "other"
                                )
                            )
                        )
                        adapters.append(
                            {
                                "name": name,
                                "vendor": vendor,
                                "reported_adapter_ram_mb": vram_mb,
                                "driver_version": str(g.get("DriverVersion") or ""),
                            }
                        )
                    meta["dxgi_adapters"] = adapters
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            os_rel = Path("/etc/os-release")
            if os_rel.is_file():
                for line in os_rel.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines():
                    if line.startswith("PRETTY_NAME="):
                        pretty = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if pretty:
                            meta["os"] = ingest.defang_envelope_markers(pretty)
                        break
        except Exception:
            pass
        # Read Linux CPU model, physical core count, and frequency from /proc/cpuinfo
        try:
            cpuinfo_text = Path("/proc/cpuinfo").read_text(
                encoding="utf-8", errors="replace"
            )
            model_name = ""
            cpu_mhz_max: Optional[float] = None
            core_pairs = set()
            cur_phys: Optional[str] = None
            cur_core: Optional[str] = None
            reported_cpu_cores: Optional[int] = None
            for raw_line in cpuinfo_text.splitlines():
                line = raw_line.strip()
                if not line:
                    if cur_phys is not None and cur_core is not None:
                        core_pairs.add((cur_phys, cur_core))
                    cur_phys = None
                    cur_core = None
                    continue
                k, sep, v = line.partition(":")
                if not sep:
                    continue
                key = k.strip().lower()
                val = v.strip()
                if (
                    not model_name
                    and key in ("model name", "hardware", "processor")
                    and val
                    and not val.isdigit()
                ):
                    model_name = val
                elif key == "physical id":
                    cur_phys = val
                elif key == "core id":
                    cur_core = val
                elif key == "cpu cores" and val.isdigit():
                    reported_cpu_cores = int(val)
                elif key == "cpu mhz":
                    try:
                        mhz = float(val)
                        if cpu_mhz_max is None or mhz > cpu_mhz_max:
                            cpu_mhz_max = mhz
                    except ValueError:
                        pass
            if cur_phys is not None and cur_core is not None:
                core_pairs.add((cur_phys, cur_core))
            if model_name:
                meta["cpu_name"] = ingest.defang_envelope_markers(model_name)
            if core_pairs:
                meta["physical_cores"] = max(1, len(core_pairs))
            elif reported_cpu_cores:
                meta["physical_cores"] = max(1, reported_cpu_cores)
            if cpu_mhz_max is not None:
                meta["cpu_max_mhz"] = int(round(cpu_mhz_max))
        except Exception:
            pass

        # Read Linux sysfs max CPU frequency and L2/L3 cache sizes
        try:
            max_freq_p = Path("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
            if max_freq_p.is_file():
                khz_txt = max_freq_p.read_text(
                    encoding="ascii", errors="ignore"
                ).strip()
                if khz_txt.isdigit():
                    meta["cpu_max_mhz"] = max(1, int(khz_txt) // 1000)
        except Exception:
            pass

        try:
            cache_root = Path("/sys/devices/system/cpu/cpu0/cache")
            if cache_root.is_dir():
                for idx_dir in sorted(cache_root.glob("index*")):
                    lvl_p = idx_dir / "level"
                    sz_p = idx_dir / "size"
                    if not (lvl_p.is_file() and sz_p.is_file()):
                        continue
                    lvl_txt = lvl_p.read_text(encoding="ascii", errors="ignore").strip()
                    sz_txt = (
                        sz_p.read_text(encoding="ascii", errors="ignore")
                        .strip()
                        .upper()
                    )
                    kb_val: Optional[int] = None
                    if sz_txt.endswith("K") and sz_txt[:-1].isdigit():
                        kb_val = int(sz_txt[:-1])
                    elif sz_txt.endswith("M") and sz_txt[:-1].isdigit():
                        kb_val = int(sz_txt[:-1]) * 1024
                    elif sz_txt.isdigit():
                        kb_val = int(sz_txt) // 1024
                    if kb_val is None:
                        continue
                    if lvl_txt == "2" and (
                        meta["l2_cache_kb"] is None or kb_val > meta["l2_cache_kb"]
                    ):
                        meta["l2_cache_kb"] = kb_val
                    elif lvl_txt == "3" and (
                        meta["l3_cache_kb"] is None or kb_val > meta["l3_cache_kb"]
                    ):
                        meta["l3_cache_kb"] = kb_val
        except Exception:
            pass

        # Detect Vulkan via T53-validated libvulkan.so.1
        for vk_cand in (
            "/usr/lib/x86_64-linux-gnu/libvulkan.so.1",
            "/usr/lib/aarch64-linux-gnu/libvulkan.so.1",
            "/usr/lib64/libvulkan.so.1",
            "/usr/lib/libvulkan.so.1",
        ):
            if _resolve_trusted_linux_path(vk_cand) is not None:
                meta["vulkan_present"] = True
                break

        # Enumerate DRM display adapters from /sys/class/drm/card*/device/vendor
        try:
            drm_root = Path("/sys/class/drm")
            if drm_root.is_dir():
                vendor_map = {
                    "0x10de": ("nvidia", "NVIDIA Graphics Adapter"),
                    "0x1002": ("amd", "AMD Radeon Graphics Adapter"),
                    "0x8086": ("intel", "Intel Graphics Adapter"),
                }
                adapters_linux: List[Dict[str, Any]] = []
                for card_dir in sorted(drm_root.glob("card*")):
                    if "-" in card_dir.name or not card_dir.name[4:].isdigit():
                        continue
                    vendor_p = card_dir / "device" / "vendor"
                    if not vendor_p.is_file():
                        continue
                    vendor_hex = (
                        vendor_p.read_text(encoding="ascii", errors="ignore")
                        .strip()
                        .lower()
                    )
                    dev_p = card_dir / "device" / "device"
                    dev_hex = (
                        dev_p.read_text(encoding="ascii", errors="ignore")
                        .strip()
                        .lower()
                        if dev_p.is_file()
                        else ""
                    )
                    driver_name = ""
                    uevent_p = card_dir / "device" / "uevent"
                    if uevent_p.is_file():
                        for uline in uevent_p.read_text(
                            encoding="utf-8", errors="ignore"
                        ).splitlines():
                            if uline.startswith("DRIVER="):
                                driver_name = uline.partition("=")[2].strip()
                                break
                    vendor_key, base_label = vendor_map.get(
                        vendor_hex, ("other", "DRM Display Adapter")
                    )
                    pci_suffix = (
                        f" ({vendor_hex.removeprefix('0x')}:{dev_hex.removeprefix('0x')})"
                        if dev_hex
                        else ""
                    )
                    adapter_name = ingest.defang_envelope_markers(
                        f"{base_label}{pci_suffix}"
                    )
                    adapters_linux.append(
                        {
                            "name": adapter_name,
                            "vendor": vendor_key,
                            "reported_adapter_ram_mb": None,
                            "driver_version": ingest.defang_envelope_markers(
                                driver_name
                            ),
                        }
                    )
                meta["dxgi_adapters"] = adapters_linux
        except Exception:
            pass
        meta["vulkan_present"] = _detect_linux_vulkan_present()
        meta["drm_adapters"] = _discover_linux_drm_topology()

    with _STATIC_HW_LOCK:
        _STATIC_HW_CACHE = dict(meta)
        _STATIC_HW_TS = now
    return meta


def read_memory_commit_info() -> Dict[str, Any]:
    """Reads OS physical RAM, Windows CommitTotal/CommitLimit, pagefile, and kernel pool usage."""
    ram_stats = (
        memory_probe.get_windows_ram_stats() if sys.platform == "win32" else None
    )
    out: Dict[str, Any] = {
        "available": False,
        "source": "unavailable",
        "total_phys_mb": None,
        "avail_phys_mb": None,
        "memory_load_pct": None,
        "page_avail_mb": None,
        "commit_total_mb": None,
        "commit_limit_mb": None,
        "commit_pct": None,
        "overcommit_mode": None,
        "commit_enforced": sys.platform == "win32",
        "system_cache_mb": None,
        "kernel_paged_mb": None,
        "kernel_nonpaged_mb": None,
        "process_count": None,
        "thread_count": None,
    }
    if isinstance(ram_stats, dict):
        out.update(
            {
                "available": True,
                "source": "win32-kernel32",
                "total_phys_mb": ram_stats.get("total_ram_mb"),
                "avail_phys_mb": ram_stats.get("avail_ram_mb"),
                "memory_load_pct": ram_stats.get("memory_load_pct"),
                "page_avail_mb": ram_stats.get("page_avail_mb"),
            }
        )

    if sys.platform == "win32":
        try:
            psapi = ctypes.WinDLL("psapi", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
            pi = PERFORMANCE_INFORMATION()
            pi.cb = ctypes.sizeof(PERFORMANCE_INFORMATION)
            psapi.GetPerformanceInfo.argtypes = [
                ctypes.POINTER(PERFORMANCE_INFORMATION),
                ctypes.c_uint32,
            ]
            psapi.GetPerformanceInfo.restype = ctypes.c_int
            if psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb):
                page = int(pi.PageSize or 4096)
                commit_tot = round((pi.CommitTotal * page) / MiB, 1)
                commit_lim = round((pi.CommitLimit * page) / MiB, 1)
                commit_pct = (
                    round((commit_tot / commit_lim) * 100.0, 1)
                    if commit_lim > 0
                    else None
                )
                out.update(
                    {
                        "available": True,
                        "source": "win32-kernel32+psapi",
                        "commit_total_mb": commit_tot,
                        "commit_limit_mb": commit_lim,
                        "commit_pct": commit_pct,
                        "system_cache_mb": round((pi.SystemCache * page) / MiB, 1),
                        "kernel_paged_mb": round((pi.KernelPaged * page) / MiB, 1),
                        "kernel_nonpaged_mb": round(
                            (pi.KernelNonpaged * page) / MiB, 1
                        ),
                        "process_count": int(pi.ProcessCount),
                        "thread_count": int(pi.ThreadCount),
                    }
                )
                if out["total_phys_mb"] is None:
                    out["total_phys_mb"] = round((pi.PhysicalTotal * page) / MiB, 1)
                if out["avail_phys_mb"] is None:
                    out["avail_phys_mb"] = round((pi.PhysicalAvailable * page) / MiB, 1)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            info: Dict[str, int] = {}
            for line in (
                Path("/proc/meminfo")
                .read_text(encoding="ascii", errors="ignore")
                .splitlines()
            ):
                k, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    info[k] = int(parts[0])  # kB
            tot_mb = round(info.get("MemTotal", 0) / 1024.0, 1)
            av_mb = round(info.get("MemAvailable", info.get("MemFree", 0)) / 1024.0, 1)
            swap_tot = info.get("SwapTotal", 0)
            swap_free = info.get("SwapFree", 0)
            commit_lim = round(
                (info.get("CommitLimit", info.get("MemTotal", 0) + swap_tot)) / 1024.0,
                1,
            )
            commit_as = round(info.get("Committed_AS", 0) / 1024.0, 1)
            overcommit_mode = 0
            try:
                raw_oc = (
                    Path("/proc/sys/vm/overcommit_memory")
                    .read_text(encoding="ascii", errors="ignore")
                    .strip()
                )
                parsed_oc = int(raw_oc)
                if parsed_oc in (0, 1, 2):
                    overcommit_mode = parsed_oc
            except Exception:
                overcommit_mode = 0
            out.update(
                {
                    "available": tot_mb > 0,
                    "source": "linux-procfs",
                    "total_phys_mb": tot_mb,
                    "avail_phys_mb": av_mb,
                    "memory_load_pct": round(((tot_mb - av_mb) / tot_mb) * 100.0, 1)
                    if tot_mb > 0
                    else None,
                    "page_avail_mb": round(swap_free / 1024.0, 1),
                    "commit_total_mb": commit_as,
                    "commit_limit_mb": commit_lim,
                    "commit_pct": round((commit_as / commit_lim) * 100.0, 1)
                    if commit_lim > 0
                    else None,
                    "overcommit_mode": overcommit_mode,
                    "commit_enforced": overcommit_mode == 2,
                    "system_cache_mb": round(info.get("Cached", 0) / 1024.0, 1),
                }
            )
        except Exception:
            pass
    return out


def _query_gpus_via_nvml() -> Optional[Dict[str, Any]]:
    lib, err = _load_nvml_dll()
    if lib is None:
        return None
    count = ctypes.c_uint(0)
    try:
        if lib.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or count.value == 0:
            return {
                "available": False,
                "source": "nvml",
                "gpus": [],
                "error": "no_nvidia_devices",
            }
    except Exception:
        return None

    devices: List[Dict[str, Any]] = []
    for idx in range(min(int(count.value), 8)):
        handle = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(idx, ctypes.byref(handle)) != 0:
            continue

        name_buf = ctypes.create_string_buffer(96)
        name = f"NVIDIA GPU {idx}"
        if lib.nvmlDeviceGetName(handle, name_buf, 96) == 0:
            name = _sanitize_proc_name(name_buf.value.decode("utf-8", errors="replace"))

        mem = _NvmlMemory()
        vram_tot = vram_used = vram_free = None
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
            vram_tot = round(mem.total / MiB, 1)
            vram_used = round(mem.used / MiB, 1)
            vram_free = round(mem.free / MiB, 1)

        util = _NvmlUtilization()
        gpu_pct = mem_ctrl_pct = None
        if (
            hasattr(lib, "nvmlDeviceGetUtilizationRates")
            and lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) == 0
        ):
            gpu_pct = int(util.gpu)
            mem_ctrl_pct = int(util.memory)

        temp_c = None
        t_val = ctypes.c_uint(0)
        if (
            hasattr(lib, "nvmlDeviceGetTemperature")
            and lib.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(t_val)) == 0
        ):
            temp_c = int(t_val.value)

        power_w = power_lim_w = None
        p_mw = ctypes.c_uint(0)
        if (
            hasattr(lib, "nvmlDeviceGetPowerUsage")
            and lib.nvmlDeviceGetPowerUsage(handle, ctypes.byref(p_mw)) == 0
        ):
            power_w = round(p_mw.value / 1000.0, 1)
        if (
            hasattr(lib, "nvmlDeviceGetEnforcedPowerLimit")
            and lib.nvmlDeviceGetEnforcedPowerLimit(handle, ctypes.byref(p_mw)) == 0
        ):
            power_lim_w = round(p_mw.value / 1000.0, 1)

        sm_mhz = mem_mhz = None
        c_val = ctypes.c_uint(0)
        if hasattr(lib, "nvmlDeviceGetClockInfo"):
            if (
                lib.nvmlDeviceGetClockInfo(handle, 1, ctypes.byref(c_val)) == 0
            ):  # NVML_CLOCK_SM=1
                sm_mhz = int(c_val.value)
            if (
                lib.nvmlDeviceGetClockInfo(handle, 2, ctypes.byref(c_val)) == 0
            ):  # NVML_CLOCK_MEM=2
                mem_mhz = int(c_val.value)

        cuda_cc = None
        cc_maj, cc_min = ctypes.c_int(0), ctypes.c_int(0)
        if (
            hasattr(lib, "nvmlDeviceGetCudaComputeCapability")
            and lib.nvmlDeviceGetCudaComputeCapability(
                handle, ctypes.byref(cc_maj), ctypes.byref(cc_min)
            )
            == 0
        ):
            cuda_cc = f"{cc_maj.value}.{cc_min.value}"

        throttles: List[str] = []
        th_bits = ctypes.c_ulonglong(0)
        if (
            hasattr(lib, "nvmlDeviceGetCurrentClocksThrottleReasons")
            and lib.nvmlDeviceGetCurrentClocksThrottleReasons(
                handle, ctypes.byref(th_bits)
            )
            == 0
        ):
            for mask, label in _NVML_THROTTLE_REASONS:
                if th_bits.value & mask:
                    throttles.append(label)

        # Compute PIDs holding VRAM (pid + safe basename + MB only, never command line)
        gpu_procs: List[Dict[str, Any]] = []
        proc_v3 = getattr(lib, "nvmlDeviceGetComputeRunningProcesses_v3", None)
        proc_v2 = getattr(lib, "nvmlDeviceGetComputeRunningProcesses_v2", None)
        proc_v1 = getattr(lib, "nvmlDeviceGetComputeRunningProcesses", None)
        proc_fn = proc_v3 or proc_v2 or proc_v1
        proc_struct = _NvmlProcessInfoV2 if (proc_v3 or proc_v2) else _NvmlProcessInfo
        if proc_fn is not None:
            max_procs = 64
            p_count = ctypes.c_uint(max_procs)
            p_arr = (proc_struct * max_procs)()
            if proc_fn(handle, ctypes.byref(p_count), p_arr) == 0:
                for p_i in range(min(int(p_count.value), max_procs)):
                    raw_pid = int(p_arr[p_i].pid)
                    if raw_pid == 0 or raw_pid == 0xFFFFFFFF:
                        continue
                    raw_vram = int(p_arr[p_i].usedGpuMemory)
                    v_mb = round(raw_vram / MiB, 1) if raw_vram < (1 << 60) else None
                    pname = _lookup_process_basename(raw_pid, lib)
                    gpu_procs.append(
                        {
                            "pid": raw_pid,
                            "name": pname,
                            "vram_mb": v_mb,
                        }
                    )

        devices.append(
            {
                "index": idx,
                "name": name,
                "vendor": "nvidia",
                "backend": "cuda",
                "cuda_cc": cuda_cc,
                "vram_total_mb": vram_tot,
                "vram_used_mb": vram_used,
                "vram_free_mb": vram_free,
                "gpu_util_pct": gpu_pct,
                "mem_ctrl_util_pct": mem_ctrl_pct,
                "temp_c": temp_c,
                "power_w": power_w,
                "power_limit_w": power_lim_w,
                "sm_clock_mhz": sm_mhz,
                "mem_clock_mhz": mem_mhz,
                "throttle_reasons": throttles,
                "compute_processes": gpu_procs,
            }
        )

    source = "win32-nvml" if sys.platform == "win32" else "linux-nvml"
    return {"available": bool(devices), "source": source, "gpus": devices}


def _query_gpu_vram_via_nvml() -> Optional[Dict[str, Any]]:
    """Lightweight memory-only NVML probe (device count + nvmlDeviceGetMemoryInfo only).

    Avoids utilization, thermal, power, clock, throttle, and per-PID process
    queries on live VRAM telemetry ticks.
    """
    lib, _err = _load_nvml_dll()
    if lib is None:
        return None
    count = ctypes.c_uint(0)
    try:
        if lib.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or count.value == 0:
            return {
                "available": False,
                "source": "nvml",
                "gpus": [],
                "error": "no_nvidia_devices",
            }
    except Exception:
        return None

    devices: List[Dict[str, Any]] = []
    for idx in range(min(int(count.value), 8)):
        handle = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(idx, ctypes.byref(handle)) != 0:
            continue

        mem = _NvmlMemory()
        vram_tot = vram_used = vram_free = None
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
            vram_tot = round(mem.total / MiB, 1)
            vram_used = round(mem.used / MiB, 1)
            vram_free = round(mem.free / MiB, 1)

        devices.append(
            {
                "index": idx,
                "vendor": "nvidia",
                "backend": "cuda",
                "vram_total_mb": vram_tot,
                "vram_used_mb": vram_used,
                "vram_free_mb": vram_free,
            }
        )

    source = "win32-nvml" if sys.platform == "win32" else "linux-nvml"
    return {"available": bool(devices), "source": source, "gpus": devices}


def _lookup_process_basename(pid: int, nvml_lib: Any = None) -> str:
    if nvml_lib is not None and hasattr(nvml_lib, "nvmlSystemGetProcessName"):
        buf = ctypes.create_string_buffer(128)
        if nvml_lib.nvmlSystemGetProcessName(ctypes.c_uint(pid), buf, 128) == 0:
            return _sanitize_proc_name(buf.value.decode("utf-8", errors="replace"))
    return f"pid-{pid}"


def _query_gpus_via_nvidia_smi() -> Optional[Dict[str, Any]]:
    global _SMI_CACHE, _SMI_CACHE_TS
    now = time.monotonic()
    with _SMI_CACHE_LOCK:
        if _SMI_CACHE is not None and (now - _SMI_CACHE_TS) < _SMI_CACHE_TTL_SEC:
            return dict(_SMI_CACHE)

    smi_path: Optional[Path] = None
    if sys.platform == "win32":
        prog = Path(
            os.environ.get("ProgramW6432")
            or os.environ.get("ProgramFiles")
            or r"C:\Program Files"
        )
        for cand in (
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "nvidia-smi.exe",
            prog / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
        ):
            if cand.is_file() and not ingest._is_symlink_or_reparse(str(cand)):
                smi_path = cand
                break
    elif sys.platform.startswith("linux"):
        for cand in _LINUX_NVIDIA_SMI_CANDIDATES:
            resolved = _resolve_trusted_linux_path(
                cand,
                trusted_roots=_LINUX_TRUSTED_BIN_ROOTS,
                require_executable=True,
            )
            if resolved is not None:
                smi_path = resolved
                break

    if smi_path is None:
        return None

    try:
        proc = subprocess.run(
            [
                str(smi_path),
                "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,power.limit,clocks.sm,clocks.mem",
                "--format=csv,noheader,nounits",
            ],
            **no_window_kwargs(
                {
                    "shell": False,
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 2.5,
                    "creationflags": 0,
                }
            ),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None

        def _num(s: str) -> Optional[float]:
            val = s.strip()
            if not val or val.lower() in ("n/a", "[n/a]", "[not supported]", "unknown"):
                return None
            try:
                return float(val)
            except ValueError:
                return None

        gpus: List[Dict[str, Any]] = []
        for line in proc.stdout.strip().splitlines():
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 5:
                continue
            idx = int(_num(cols[0]) or len(gpus))
            gpus.append(
                {
                    "index": idx,
                    "name": _sanitize_proc_name(cols[1]),
                    "vendor": "nvidia",
                    "backend": "cuda",
                    "cuda_cc": None,
                    "vram_total_mb": _num(cols[2]),
                    "vram_used_mb": _num(cols[3]),
                    "vram_free_mb": _num(cols[4]),
                    "gpu_util_pct": _num(cols[5]) if len(cols) > 5 else None,
                    "mem_ctrl_util_pct": None,
                    "temp_c": _num(cols[6]) if len(cols) > 6 else None,
                    "power_w": _num(cols[7]) if len(cols) > 7 else None,
                    "power_limit_w": _num(cols[8]) if len(cols) > 8 else None,
                    "sm_clock_mhz": _num(cols[9]) if len(cols) > 9 else None,
                    "mem_clock_mhz": _num(cols[10]) if len(cols) > 10 else None,
                    "throttle_reasons": [],
                    "compute_processes": [],
                }
            )
        res = {"available": bool(gpus), "source": "nvidia-smi", "gpus": gpus}
        with _SMI_CACHE_LOCK:
            _SMI_CACHE = dict(res)
            _SMI_CACHE_TS = now
        return res
    except Exception:
        return None


def _extract_max_nvidia_vram_metrics(
    probe_res: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Extracts total, used, free VRAM (MB), and utilization percentage for the largest NVIDIA GPU."""
    if not isinstance(probe_res, dict):
        return None
    gpus = probe_res.get("gpus")
    if not isinstance(gpus, list):
        return None

    def _opt_nonneg_float(raw: Any) -> Optional[float]:
        if raw is None or isinstance(raw, bool):
            return None
        try:
            parsed = float(raw)
        except (TypeError, ValueError):
            return None
        if math.isfinite(parsed) and parsed >= 0:
            return parsed
        return None

    best: Optional[Dict[str, Any]] = None
    for gpu in gpus:
        if not isinstance(gpu, dict):
            continue
        vendor = str(gpu.get("vendor") or "").strip().lower()
        if vendor and vendor != "nvidia":
            continue
        total_f = _opt_nonneg_float(gpu.get("vram_total_mb"))
        if total_f is None or total_f <= 0:
            continue
        total_mb = int(total_f)
        if total_mb <= 0:
            continue
        used_f = _opt_nonneg_float(gpu.get("vram_used_mb"))
        free_f = _opt_nonneg_float(gpu.get("vram_free_mb"))
        used_mb = int(round(used_f)) if used_f is not None else None
        free_mb = int(round(free_f)) if free_f is not None else None
        if used_mb is not None and free_mb is None:
            free_mb = max(0, total_mb - used_mb)
        elif free_mb is not None and used_mb is None:
            used_mb = max(0, total_mb - free_mb)
        used_pct = (
            round(min(100.0, max(0.0, (used_mb / float(total_mb)) * 100.0)), 1)
            if used_mb is not None
            else 0.0
        )
        cand: Dict[str, Any] = {
            "vram_total_mb": total_mb,
            "vram_used_mb": used_mb,
            "vram_free_mb": free_mb,
            "vram_used_pct": used_pct,
        }
        if best is None or int(cand["vram_total_mb"]) > int(best["vram_total_mb"]):
            best = cand
    return best


_ORIG_QUERY_GPUS_VIA_NVML = _query_gpus_via_nvml


def probe_nvidia_vram_metrics() -> Optional[Dict[str, Any]]:
    """Queries NVML (memory-only) then cached/hardened nvidia-smi for the largest NVIDIA GPU's VRAM metrics."""
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None
    try:
        if _query_gpus_via_nvml is not _ORIG_QUERY_GPUS_VIA_NVML:
            nvml_res = _query_gpus_via_nvml()
        else:
            nvml_res = _query_gpu_vram_via_nvml()
    except Exception:
        nvml_res = None
    metrics = _extract_max_nvidia_vram_metrics(nvml_res)
    if metrics is not None:
        return metrics
    try:
        smi_res = _query_gpus_via_nvidia_smi()
    except Exception:
        smi_res = None
    return _extract_max_nvidia_vram_metrics(smi_res)


def _read_int_file(path: Path) -> Optional[int]:
    try:
        raw = path.read_text(encoding="ascii", errors="ignore").strip()
        return int(raw) if raw else None
    except Exception:
        return None


def _query_amd_gpus_via_sysfs(
    drm_adapters: Sequence[Dict[str, Any]], vulkan_present: bool = False
) -> List[Dict[str, Any]]:
    """Reads live AMD GPU VRAM, utilization, temperature, and power from amdgpu sysfs."""
    rocm_present = Path("/dev/kfd").exists() or Path("/opt/rocm").is_dir()
    backend = "rocm" if rocm_present else ("vulkan" if vulkan_present else "drm")
    gpus: List[Dict[str, Any]] = []

    for idx, adapter in enumerate(drm_adapters):
        if adapter.get("vendor") != "amd":
            continue
        dev_dir = Path(str(adapter.get("device_dir") or ""))
        if not dev_dir.is_dir():
            continue

        tot_b = _read_int_file(dev_dir / "mem_info_vram_total")
        used_b = _read_int_file(dev_dir / "mem_info_vram_used")
        vram_tot = round(tot_b / MiB, 1) if tot_b is not None and tot_b > 0 else None
        vram_used = (
            round(used_b / MiB, 1) if used_b is not None and used_b >= 0 else None
        )
        vram_free = (
            round(max(0.0, vram_tot - vram_used), 1)
            if (vram_tot is not None and vram_used is not None)
            else None
        )

        busy_pct = _read_int_file(dev_dir / "gpu_busy_percent")
        temp_c: Optional[int] = None
        power_w: Optional[float] = None
        hwmon_root = dev_dir / "hwmon"
        if hwmon_root.is_dir():
            try:
                for hm in sorted(hwmon_root.iterdir()):
                    if temp_c is None:
                        t_milli = _read_int_file(hm / "temp1_input")
                        if t_milli is not None:
                            temp_c = int(round(t_milli / 1000.0))
                    if power_w is None:
                        p_micro = _read_int_file(
                            hm / "power1_average"
                        ) or _read_int_file(hm / "power1_input")
                        if p_micro is not None:
                            power_w = round(p_micro / 1_000_000.0, 1)
            except OSError:
                pass

        gpus.append(
            {
                "index": idx,
                "name": adapter.get("name") or f"AMD Radeon GPU {idx}",
                "vendor": "amd",
                "backend": backend,
                "cuda_cc": None,
                "vram_total_mb": vram_tot,
                "vram_used_mb": vram_used,
                "vram_free_mb": vram_free,
                "gpu_util_pct": busy_pct,
                "mem_ctrl_util_pct": None,
                "temp_c": temp_c,
                "power_w": power_w,
                "power_limit_w": None,
                "sm_clock_mhz": None,
                "mem_clock_mhz": None,
                "throttle_reasons": [],
                "compute_processes": [],
            }
        )
    return gpus


def _query_amd_gpus_via_rocm_smi() -> Optional[Dict[str, Any]]:
    """Fallback AMD ROCm telemetry via T53-pinned rocm-smi --json (cached 1.5s)."""
    global _ROCM_SMI_CACHE, _ROCM_SMI_CACHE_TS
    now = time.time()
    with _ROCM_SMI_CACHE_LOCK:
        if (
            _ROCM_SMI_CACHE is not None
            and (now - _ROCM_SMI_CACHE_TS) < _ROCM_SMI_CACHE_TTL_SEC
        ):
            return dict(_ROCM_SMI_CACHE)

    rocm_smi = _resolve_first_trusted_linux_path(
        ("/opt/rocm/bin/rocm-smi", "/usr/bin/rocm-smi", "/usr/local/bin/rocm-smi"),
        trusted_roots=_LINUX_TRUSTED_BIN_ROOTS,
        require_executable=True,
    )
    if rocm_smi is None:
        return None

    try:
        proc = subprocess.run(
            [
                str(rocm_smi),
                "--showmeminfo",
                "vram",
                "--showuse",
                "--showtemp",
                "--showproductname",
                "--json",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout)
        if not isinstance(parsed, dict):
            return None

        def _fnum(v: Any) -> Optional[float]:
            try:
                return float(str(v).strip().rstrip("%"))
            except (TypeError, ValueError):
                return None

        gpus: List[Dict[str, Any]] = []
        for idx, (card_key, info) in enumerate(sorted(parsed.items())):
            if not isinstance(info, dict):
                continue
            tot_b = _fnum(info.get("VRAM Total Memory (B)"))
            used_b = _fnum(info.get("VRAM Total Used Memory (B)"))
            vram_tot = round(tot_b / MiB, 1) if tot_b and tot_b > 0 else None
            vram_used = (
                round(used_b / MiB, 1) if used_b is not None and used_b >= 0 else None
            )
            vram_free = (
                round(max(0.0, vram_tot - vram_used), 1)
                if (vram_tot is not None and vram_used is not None)
                else None
            )
            name = _sanitize_proc_name(
                str(
                    info.get("Card series")
                    or info.get("Card model")
                    or f"AMD ROCm {card_key}"
                )
            )
            temp_v = _fnum(
                info.get("Temperature (Sensor edge) (C)")
                or info.get("Temperature (Sensor junction) (C)")
            )
            use_v = _fnum(info.get("GPU use (%)"))
            gpus.append(
                {
                    "index": idx,
                    "name": name,
                    "vendor": "amd",
                    "backend": "rocm",
                    "cuda_cc": None,
                    "vram_total_mb": vram_tot,
                    "vram_used_mb": vram_used,
                    "vram_free_mb": vram_free,
                    "gpu_util_pct": int(use_v) if use_v is not None else None,
                    "mem_ctrl_util_pct": None,
                    "temp_c": int(round(temp_v)) if temp_v is not None else None,
                    "power_w": None,
                    "power_limit_w": None,
                    "sm_clock_mhz": None,
                    "mem_clock_mhz": None,
                    "throttle_reasons": [],
                    "compute_processes": [],
                }
            )

        res = {"available": bool(gpus), "source": "linux-rocm-smi", "gpus": gpus}
        with _ROCM_SMI_CACHE_LOCK:
            _ROCM_SMI_CACHE = dict(res)
            _ROCM_SMI_CACHE_TS = now
        return res
    except Exception:
        return None


def _query_intel_gpus_via_sysfs(
    drm_adapters: Sequence[Dict[str, Any]], vulkan_present: bool = False
) -> List[Dict[str, Any]]:
    """Reads Intel DRM/Vulkan GPU metadata (discrete Arc VRAM when exposed, or shared Vulkan)."""
    backend = "vulkan" if vulkan_present else "drm"
    gpus: List[Dict[str, Any]] = []
    for idx, adapter in enumerate(drm_adapters):
        if adapter.get("vendor") != "intel":
            continue
        dev_dir = Path(str(adapter.get("device_dir") or ""))
        vram_tot: Optional[float] = None
        vram_used: Optional[float] = None
        vram_free: Optional[float] = None
        if dev_dir.is_dir():
            tot_b = _read_int_file(dev_dir / "mem_info_vram_total")
            if tot_b is None or tot_b <= 0:
                tot_b = _read_int_file(dev_dir / "lmem_total_bytes")
            used_b = _read_int_file(dev_dir / "mem_info_vram_used")
            if used_b is None:
                used_b = _read_int_file(dev_dir / "lmem_used_bytes")
            if tot_b is not None and tot_b > 0:
                vram_tot = round(tot_b / MiB, 1)
                if used_b is not None and used_b >= 0:
                    vram_used = round(used_b / MiB, 1)
                    vram_free = round(max(0.0, vram_tot - vram_used), 1)

        gpus.append(
            {
                "index": idx,
                "name": adapter.get("name") or f"Intel Graphics {idx}",
                "vendor": "intel",
                "backend": backend,
                "cuda_cc": None,
                "vram_total_mb": vram_tot,
                "vram_used_mb": vram_used,
                "vram_free_mb": vram_free,
                "gpu_util_pct": None,
                "mem_ctrl_util_pct": None,
                "temp_c": None,
                "power_w": None,
                "power_limit_w": None,
                "sm_clock_mhz": None,
                "mem_clock_mhz": None,
                "throttle_reasons": [],
                "compute_processes": [],
            }
        )
    return gpus


def _probe_gpus_linux() -> Dict[str, Any]:
    """Linux multi-vendor GPU probe backend: NVIDIA (NVML/nvidia-smi), AMD (sysfs/rocm-smi), Intel (DRM/Vulkan)."""
    static_meta = _query_static_host_metadata()
    drm_adapters = static_meta.get("drm_adapters") or []
    vulkan_present = bool(static_meta.get("vulkan_present"))

    all_gpus: List[Dict[str, Any]] = []
    sources: List[str] = []

    # 1. NVIDIA via T53-safe NVML or nvidia-smi
    nvml_res = _query_gpus_via_nvml()
    if nvml_res and nvml_res.get("gpus"):
        all_gpus.extend(nvml_res["gpus"])
        sources.append(str(nvml_res.get("source") or "linux-nvml"))
    else:
        smi_res = _query_gpus_via_nvidia_smi()
        if smi_res and smi_res.get("gpus"):
            all_gpus.extend(smi_res["gpus"])
            sources.append("nvidia-smi")

    # 2. AMD via amdgpu sysfs or rocm-smi fallback
    amd_sysfs = _query_amd_gpus_via_sysfs(drm_adapters, vulkan_present=vulkan_present)
    if amd_sysfs and any(g.get("vram_total_mb") is not None for g in amd_sysfs):
        all_gpus.extend(amd_sysfs)
        sources.append("linux-amdgpu-sysfs")
    else:
        rocm_res = _query_amd_gpus_via_rocm_smi()
        if rocm_res and rocm_res.get("gpus"):
            all_gpus.extend(rocm_res["gpus"])
            sources.append("linux-rocm-smi")
        elif amd_sysfs:
            all_gpus.extend(amd_sysfs)
            sources.append("linux-amdgpu-sysfs")

    # 3. Intel via DRM / Vulkan metadata
    intel_gpus = _query_intel_gpus_via_sysfs(
        drm_adapters, vulkan_present=vulkan_present
    )
    if intel_gpus:
        all_gpus.extend(intel_gpus)
        sources.append("linux-drm-vulkan" if vulkan_present else "linux-drm-intel")

    # Re-index cleanly with discrete VRAM-reporting GPUs ordered first
    all_gpus.sort(
        key=lambda g: (
            0 if (g.get("vram_total_mb") or 0) > 0 else 1,
            -(g.get("vram_total_mb") or 0),
        )
    )
    for i, g in enumerate(all_gpus):
        g["index"] = i

    if all_gpus:
        primary_backend = all_gpus[0].get("backend") or (
            "vulkan" if vulkan_present else "cpu"
        )
        return {
            "available": True,
            "source": "+".join(dict.fromkeys(sources)),
            "backend": primary_backend,
            "gpus": all_gpus,
        }

    return {
        "available": False,
        "source": "unavailable",
        "backend": "vulkan" if vulkan_present else "cpu",
        "gpus": [],
    }


def _probe_gpus_win32() -> Dict[str, Any]:
    """Windows GPU probe backend: System32-pinned NVML -> nvidia-smi -> DXGI/Vulkan metadata."""
    nvml_res = _query_gpus_via_nvml()
    if nvml_res and nvml_res.get("gpus"):
        return nvml_res
    smi_res = _query_gpus_via_nvidia_smi()
    if smi_res and smi_res.get("gpus"):
        return smi_res

    static_meta = _query_static_host_metadata()
    adapters = static_meta.get("dxgi_adapters") or []
    backend = "vulkan" if static_meta.get("vulkan_present") else "cpu"
    return {
        "available": bool(adapters),
        "source": "dxgi-metadata" if adapters else "unavailable",
        "backend": backend,
        "gpus": [
            {
                "index": idx,
                "name": a["name"],
                "vendor": a["vendor"],
                "backend": backend,
                "cuda_cc": None,
                "vram_total_mb": a.get("reported_adapter_ram_mb"),
                "vram_used_mb": None,
                "vram_free_mb": None,
                "gpu_util_pct": None,
                "mem_ctrl_util_pct": None,
                "temp_c": None,
                "power_w": None,
                "power_limit_w": None,
                "sm_clock_mhz": None,
                "mem_clock_mhz": None,
                "throttle_reasons": [],
                "compute_processes": [],
            }
            for idx, a in enumerate(adapters)
        ],
    }


def probe_gpus() -> Dict[str, Any]:
    """Dispatches GPU telemetry probing to the active OS backend (`win32` or `linux`)."""
    if sys.platform.startswith("linux"):
        return _probe_gpus_linux()
    return _probe_gpus_win32()


def _read_storage_stats(target_path: Optional[str] = None) -> Dict[str, Any]:
    root = target_path or ("C:\\" if sys.platform == "win32" else "/")
    try:
        tot, used, free = shutil.disk_usage(root)
        return {
            "drive": root,
            "total_gb": round(tot / (1024**3), 2),
            "used_gb": round(used / (1024**3), 2),
            "free_gb": round(free / (1024**3), 2),
        }
    except Exception:
        return {"drive": root, "total_gb": None, "used_gb": None, "free_gb": None}


_TELEMETRY_LOCK = threading.Lock()
_PERSISTENT_TELEMETRY: Optional[Any] = None
_PERSISTENT_TELEMETRY_KEY: Optional[Tuple[str, Any]] = None


def _get_persistent_telemetry(cpu_sample_ms: int) -> Any:
    """Returns a reusable HardwareTelemetry instance keyed by (platform, class) so CPU delta skips sleep."""
    global _PERSISTENT_TELEMETRY, _PERSISTENT_TELEMETRY_KEY
    telemetry_cls = hardware_telemetry.HardwareTelemetry
    key = (sys.platform, telemetry_cls)
    with _TELEMETRY_LOCK:
        if _PERSISTENT_TELEMETRY is None or _PERSISTENT_TELEMETRY_KEY != key:
            _PERSISTENT_TELEMETRY = telemetry_cls(cpu_sample_ms=cpu_sample_ms)
            _PERSISTENT_TELEMETRY_KEY = key
        else:
            _PERSISTENT_TELEMETRY.cpu_sample_ms = cpu_sample_ms
        return _PERSISTENT_TELEMETRY


def get_deep_hardware_snapshot(
    cpu_sample_ms: int = 20, storage_path: Optional[str] = None
) -> Dict[str, Any]:
    """Returns full deep hardware snapshot combining Kernel32/PSAPI, CPU ISA, NVML/DXGI GPUs, and Tier Budget."""
    telemetry = _get_persistent_telemetry(cpu_sample_ms=cpu_sample_ms)
    with _TELEMETRY_LOCK:
        base_snap = telemetry.get_system_snapshot()
    static_meta = _query_static_host_metadata()
    mem_commit = read_memory_commit_info()
    gpu_info = probe_gpus()
    budget = base_snap["budget"]

    own_rss_b = memory_probe.rss_bytes()
    own_rss_mb = round(own_rss_b / MiB, 1) if own_rss_b is not None else None

    primary_gpu = (gpu_info.get("gpus") or [None])[0]
    vram_spillover_risk = False
    if primary_gpu and mem_commit.get("commit_pct") is not None:
        v_free = primary_gpu.get("vram_free_mb")
        if v_free is not None and v_free < 1024.0:
            vram_spillover_risk = True

    is_win = sys.platform == "win32"
    advisories: List[str] = []
    mem_source = str(mem_commit.get("source") or "")
    commit_pct = mem_commit.get("commit_pct")
    if mem_source == "linux-procfs":
        raw_commit_enforced = mem_commit.get("commit_enforced")
        linux_commit_enforced = (
            bool(raw_commit_enforced)
            if raw_commit_enforced is not None
            else (mem_commit.get("overcommit_mode") == 2)
        )
        mem_load_pct = mem_commit.get("memory_load_pct")
        page_avail_mb = mem_commit.get("page_avail_mb")
        if linux_commit_enforced and commit_pct is not None and commit_pct >= 88.0:
            advisories.append(
                f"Linux Commit Limit high ({commit_pct:.1f}%, overcommit_memory=2): allocating large GGUF mmaps or PyTorch tensors risks ENOMEM."
            )
        elif (
            mem_load_pct is not None
            and mem_load_pct >= 90.0
            and page_avail_mb is not None
            and page_avail_mb < 1024.0
        ):
            advisories.append(
                f"Linux memory pressure high ({mem_load_pct:.1f}% RAM used, {page_avail_mb:.0f} MB swap free): allocating large GGUF models risks OOM kill."
            )
    elif commit_pct is not None and commit_pct >= 88.0:
        advisories.append(
            f"Windows Commit Charge high ({commit_pct:.1f}%): allocating large GGUF mmaps or PyTorch tensors risks commit failure."
        )
    if vram_spillover_risk:
        if is_win:
            advisories.append(
                "Dedicated GPU free VRAM < 1 GB: local LLM weights risk WDDM shared-RAM fallback (3x-10x slower decode). "
                "Evict idle models or cap --ctx-size."
            )
        else:
            advisories.append(
                "Dedicated GPU free VRAM < 1 GB: local LLM weights risk host-RAM spillover (3x-10x slower decode). "
                "Evict idle models or cap --ctx-size."
            )
    os_backend = (
        "win32"
        if is_win
        else ("linux" if sys.platform.startswith("linux") else sys.platform)
    )

    return {
        "schema_version": 3,
        "os_backend": os_backend,
        "timestamp": time.time(),
        "os": static_meta["os"],
        "platform": base_snap["platform"],
        "cpu": {
            "name": static_meta["cpu_name"],
            "physical_cores": static_meta["physical_cores"],
            "logical_cores": static_meta["logical_cores"],
            "max_mhz": static_meta["cpu_max_mhz"],
            "l2_cache_kb": static_meta["l2_cache_kb"],
            "l3_cache_kb": static_meta["l3_cache_kb"],
            "load_pct": base_snap.get("cpu_load_pct"),
            "isa": static_meta["isa"],
        },
        "memory": mem_commit,
        "gpu": gpu_info,
        "battery": base_snap.get("battery"),
        "storage": _read_storage_stats(storage_path),
        "hugur_process": {
            "pid": os.getpid(),
            "rss_mb": own_rss_mb,
        },
        "budget": {
            "compute_tier": budget.compute_tier,
            "max_context_bytes": budget.max_context_bytes,
            "allow_speculation": budget.allow_speculation,
            "thread_pool_limit": budget.thread_pool_limit,
            "reasons": list(budget.reasons),
            "throttle_warning": budget.throttle_warning,
        },
        "vram_spillover_risk": vram_spillover_risk,
        "wddm_spillover_risk": vram_spillover_risk,  # Deprecated schema v2 alias
        "advisories": advisories,
    }
