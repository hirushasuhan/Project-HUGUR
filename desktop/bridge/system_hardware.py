# ruff: noqa: E402
"""System hardware detection, capability reporting, preflight checks, and first-model selection."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _get_adaptive_budget
from .events import _get_shared_deep_hardware_snapshot
from .lazy import (
    CLOUD_PROVIDERS,
    get_configured_models,
    hardware_deep_probe,
    is_cloud_model,
    is_internet_enabled,
    no_window_kwargs,
    platform_ops,
)
from .logging_store import _log
from .models_catalog import DEFAULT_RECOMMENDED_MODELS, load_recommended_catalog
from .models_config import (
    _HARDWARE_CACHE_TTL,
    get_disk_free_for_path,
    get_model_storage_path,
)
from .models_ollama import (
    _get_ollama_service_manager,
    _trigger_ollama_background_boot,
    get_all_installed_local_models,
    get_current_model,
    is_ollama_running,
)
from .models_vision import (
    _has_cloud_vision_model_available,
    _prefetch_ollama_vision_capabilities,
    is_model_vision_capable,
)
from .state import runtime_state


def detect_system_hardware(
    deep_snapshot: dict[str, Any] | None = None, fresh: bool = False
) -> dict[str, Any]:
    """Inspect local hardware: exact OS, CPU, GPU, RAM, Commit, VRAM and Storage."""
    now = time.time()
    cached_hw = runtime_state.hardware_cache
    if (
        fresh
        or cached_hw is None
        or (now - runtime_state.hardware_cache_ts) > _HARDWARE_CACHE_TTL
    ):
        try:
            deep = (
                deep_snapshot
                if isinstance(deep_snapshot, dict)
                else _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
            )
            cpu = deep.get("cpu") or {}
            mem = deep.get("memory") or {}
            gpu_list = (deep.get("gpu") or {}).get("gpus") or []
            tot_mb = float(mem.get("total_phys_mb") or 16384.0)
            av_mb = float(mem.get("avail_phys_mb") or tot_mb)
            gpu_names = []
            vram_max_mb = 0.0
            for g in gpu_list:
                v_tot = g.get("vram_total_mb")
                if v_tot:
                    try:
                        vram_max_mb = max(vram_max_mb, float(v_tot))
                    except (TypeError, ValueError):
                        pass
                label = g.get("name") or "Graphics Adapter"
                gpu_names.append(
                    f"{label} ({round(v_tot / 1024.0, 1)} GB VRAM)" if v_tot else label
                )
            default_root = platform_ops.get_default_storage_root()
            new_hw: dict[str, Any] = {
                "os": deep.get("os") or platform.platform(),
                "cpu": cpu.get("name")
                or (platform.processor() or "Multi-Core Processor"),
                "cores": int(cpu.get("physical_cores") or (os.cpu_count() or 4)),
                "threads": int(cpu.get("logical_cores") or (os.cpu_count() or 4)),
                "gpus": gpu_names or ["Integrated / Dedicated Graphics Adapter"],
                "vram_total_mb": round(vram_max_mb, 1),
                "vram_total_gb": round(vram_max_mb / 1024.0, 1),
                "ram_total_gb": round(tot_mb / 1024.0, 2),
                "ram_avail_gb": round(av_mb / 1024.0, 2),
                "storage": deep.get("storage")
                or {
                    "drive": default_root,
                    "total_gb": 0.0,
                    "free_gb": 0.0,
                    "used_gb": 0.0,
                },
            }
            runtime_state.hardware_cache = new_hw
            runtime_state.hardware_cache_ts = now
            return new_hw
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2509) suppressed exception", exc_info=True
            )

    cached_hw = runtime_state.hardware_cache
    if cached_hw is not None:
        try:
            if isinstance(deep_snapshot, dict):
                snap_storage = deep_snapshot.get("storage")
                if isinstance(snap_storage, dict):
                    cached_hw["storage"] = dict(snap_storage)
                snap_mem = deep_snapshot.get("memory") or {}
                if snap_mem.get("avail_phys_mb") is not None:
                    cached_hw["ram_avail_gb"] = round(
                        float(snap_mem["avail_phys_mb"]) / 1024.0, 2
                    )
            else:
                default_root = platform_ops.get_default_storage_root()
                total, used, free = shutil.disk_usage(default_root)
                cached_hw["storage"]["drive"] = default_root
                cached_hw["storage"]["total_gb"] = round(total / (1024**3), 1)
                cached_hw["storage"]["free_gb"] = round(free / (1024**3), 1)
                cached_hw["storage"]["used_gb"] = round(used / (1024**3), 1)
                mem_live = hardware_deep_probe.read_memory_commit_info()
                if mem_live.get("avail_phys_mb") is not None:
                    cached_hw["ram_avail_gb"] = round(
                        float(mem_live["avail_phys_mb"]) / 1024.0, 2
                    )
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2521) suppressed exception", exc_info=True
            )
        return cached_hw

    os_caption = platform.platform()
    cpu_name = platform.processor() or "Multi-Core Processor"
    cores = os.cpu_count() or 4
    threads = cores
    gpus: list[Any] = []
    ram_bytes = 0

    if sys.platform == "win32":
        try:
            import base64

            ps_script = """
            $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors
            $gpus = @(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name)
            $os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber
            $mem = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
            [PSCustomObject]@{
                os_caption = $os.Caption
                os_build = $os.BuildNumber
                cpu = $cpu.Name
                cores = $cpu.NumberOfCores
                threads = $cpu.NumberOfLogicalProcessors
                gpus = $gpus
                ram_bytes = $mem
            } | ConvertTo-Json
            """
            enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            raw = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "stderr": subprocess.DEVNULL,
                        "timeout": 12.0,
                    }
                ),
            ).decode("utf-8", errors="replace")
            idx = raw.find("{")
            if idx != -1:
                d = json.loads(raw[idx:])
                if d.get("os_caption"):
                    os_caption = (
                        f"{d['os_caption']} (Build {d.get('os_build', '')})".strip()
                    )
                if d.get("cpu"):
                    cpu_name = d["cpu"]
                if d.get("cores"):
                    cores = int(d["cores"])
                if d.get("threads"):
                    threads = int(d["threads"])
                if d.get("gpus"):
                    gpus = (
                        d["gpus"] if isinstance(d["gpus"], list) else [str(d["gpus"])]
                    )
                if d.get("ram_bytes"):
                    ram_bytes = int(d["ram_bytes"])
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2574) suppressed exception", exc_info=True
            )

    # Storage telemetry
    default_root = platform_ops.get_default_storage_root()
    total, used, free = 0, 0, 0
    try:
        total, used, free = shutil.disk_usage(default_root)
    except Exception:
        _log.debug(
            "detect_system_hardware (line 2581) suppressed exception", exc_info=True
        )

    ram_total_gb = round(ram_bytes / (1024**3), 1) if ram_bytes else 16.0
    if not gpus:
        gpus = ["Integrated / Dedicated Graphics Adapter"]

    hw = {
        "os": os_caption,
        "cpu": cpu_name,
        "cores": cores,
        "threads": threads,
        "gpus": gpus,
        "ram_total_gb": ram_total_gb,
        "storage": {
            "drive": default_root,
            "total_gb": round(total / (1024**3), 1),
            "free_gb": round(free / (1024**3), 1),
            "used_gb": round(used / (1024**3), 1),
        },
    }
    runtime_state.hardware_cache = hw
    return hw


def get_system_hardware_info() -> dict[str, Any]:
    """Return normalized system hardware info with keys expected by pc_diagnostics."""
    raw = detect_system_hardware()
    info: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    if info.get("cpu_cores") is None:
        info["cpu_cores"] = info.get("cores", "-")
    if info.get("cpu_threads") is None:
        info["cpu_threads"] = info.get("threads", "-")
    if info.get("ram_available_gb") is None:
        avail = info.get("ram_avail_gb")
        info["ram_available_gb"] = avail if avail is not None else "-"
    return info


def get_system_capabilities() -> dict[str, Any]:
    """Returns host OS, desktop environment, portal, tray, and Ollama service ownership capabilities."""

    def _probe_ownership() -> dict[str, Any]:
        try:
            return _get_ollama_service_manager().get_ownership_info()
        except Exception:
            return {
                "mode": "stopped",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "inactive",
                "systemd_available": False,
                "pid": None,
            }

    def _probe_linux_desktop_caps() -> dict[str, Any]:
        try:
            try:
                from desktop import linux_portal  # type: ignore[no-redef]
            except ImportError:
                import linux_portal  # type: ignore[no-redef]
            return linux_portal.get_linux_desktop_capabilities()
        except Exception:
            return {
                "os_family": "linux",
                "platform": sys.platform,
                "desktop_environment": "Linux",
                "session_type": "headless",
                "dbus_available": False,
                "portal_available": False,
                "folder_picker_backend": "unavailable",
                "notifications_available": False,
                "notifications_backend": "unavailable",
                "tray_supported": False,
                "tray_reason": "Linux desktop portal helper unavailable.",
            }

    if sys.platform.startswith("linux"):
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="hugur-sys-caps"
        ) as pool:
            fut_ownership = pool.submit(_probe_ownership)
            fut_caps = pool.submit(_probe_linux_desktop_caps)
            default_models_path = get_model_storage_path()
            ownership = fut_ownership.result()
            caps = fut_caps.result()
        return {
            "success": True,
            **caps,
            "ollama_service_ownership": ownership,
            "default_model_storage_path": default_models_path,
        }

    ownership = _probe_ownership()
    default_models_path = get_model_storage_path()

    if sys.platform == "win32":
        return {
            "success": True,
            "os_family": "windows",
            "platform": "win32",
            "desktop_environment": "Windows",
            "session_type": "win32",
            "dbus_available": False,
            "portal_available": False,
            "folder_picker_backend": "win32-ifiledialog",
            "notifications_available": True,
            "notifications_backend": "win32-toast",
            "tray_supported": True,
            "tray_reason": "",
            "ollama_service_ownership": ownership,
            "default_model_storage_path": default_models_path,
        }

    return {
        "success": True,
        "os_family": "macos" if sys.platform == "darwin" else sys.platform,
        "platform": sys.platform,
        "desktop_environment": "macOS" if sys.platform == "darwin" else sys.platform,
        "session_type": "cocoa" if sys.platform == "darwin" else "unknown",
        "dbus_available": False,
        "portal_available": False,
        "folder_picker_backend": "native",
        "notifications_available": True,
        "notifications_backend": "native",
        "tray_supported": True,
        "tray_reason": "",
        "ollama_service_ownership": ownership,
        "default_model_storage_path": default_models_path,
    }


_FIRST_MODEL_PRIORITY: dict[str, int] = {
    "qwen2.5-coder:7b": 100,
    "mistral:7b": 90,
    "deepseek-r1:7b": 85,
    "llama3.2:3b": 70,
    "phi3.5:3.8b": 65,
    "llama3.2:1b": 50,
    "qwen2.5-coder:1.5b": 45,
}

_EXCLUDED_FIRST_MODEL_CATEGORIES = {
    "vision understanding",
    "image generation",
    "free cloud image generation",
    "embeddings",
}


def _parse_model_size_bytes(size_str: Any, size_gb: Any = None) -> int:
    """Parse human-readable size strings like '4.7 GB' or '986 MB' into bytes."""
    if size_gb is not None:
        try:
            gb_val = float(size_gb)
            if gb_val > 0:
                return int(gb_val * (1024**3))
        except (TypeError, ValueError):
            pass
    text = str(size_str or "").strip().upper()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|B)\b", text)
    if not m:
        return int(2.0 * (1024**3))
    val = float(m.group(1))
    unit = m.group(2)
    mult = {
        "B": 1,
        "KB": 1024,
        "MB": 1024**2,
        "GB": 1024**3,
        "TB": 1024**4,
    }.get(unit, 1024**3)
    return int(val * mult)


def _extract_vram_mb_from_hw(hw: dict[str, Any] | None) -> float:
    """Extract dedicated GPU VRAM in MB from detect_system_hardware() output."""
    if not isinstance(hw, dict):
        return 0.0
    for key in ("vram_total_mb", "dedicated_vram_mb"):
        raw = hw.get(key)
        if raw is not None:
            try:
                val = float(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    raw_gb = hw.get("vram_total_gb")
    if raw_gb is not None:
        try:
            val_gb = float(raw_gb)
            if val_gb > 0:
                return val_gb * 1024.0
        except (TypeError, ValueError):
            pass
    best_mb = 0.0
    for g in hw.get("gpus") or []:
        m = re.search(r"(\d+(?:\.\d+)?)\s*GB\s*VRAM", str(g), flags=re.IGNORECASE)
        if m:
            best_mb = max(best_mb, float(m.group(1)) * 1024.0)
        else:
            m_mb = re.search(
                r"(\d+(?:\.\d+)?)\s*MB\s*VRAM", str(g), flags=re.IGNORECASE
            )
            if m_mb:
                best_mb = max(best_mb, float(m_mb.group(1)))
    return best_mb


def select_recommended_first_model(
    hw: dict[str, Any] | None,
    storage: dict[str, Any] | None = None,
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score DEFAULT_RECOMMENDED_MODELS with pai_setup.evaluate_model_fit and pick the best first model."""
    try:
        from research.pai_setup import HardwareProfile, evaluate_model_fit
    except Exception:
        from pai_setup import (  # type: ignore[no-redef]
            HardwareProfile,
            evaluate_model_fit,
        )

    hw_dict: dict[str, Any] = hw if isinstance(hw, dict) else {}
    raw_st = storage if isinstance(storage, dict) else hw_dict.get("storage")
    st_dict: dict[str, Any] = raw_st if isinstance(raw_st, dict) else {}

    raw_catalog = candidates if candidates is not None else DEFAULT_RECOMMENDED_MODELS
    eligible: list[dict[str, Any]] = []
    for item in raw_catalog:
        if not isinstance(item, dict):
            continue
        if item.get("runtime") in (
            "llama.cpp",
            "llama.cpp-ternary",
            "stable-diffusion.cpp",
            "cloud",
        ):
            continue
        if str(item.get("model_type") or "chat").lower() != "chat":
            continue
        if (
            str(item.get("category") or "").strip().lower()
            in _EXCLUDED_FIRST_MODEL_CATEGORIES
        ):
            continue
        tag = str(item.get("tag") or item.get("name") or "").strip()
        if not tag:
            continue
        eligible.append(item)

    if not eligible:
        eligible = [dict(DEFAULT_RECOMMENDED_MODELS[0])]

    def _compact_fallback(
        reason: str, fits_disk: bool = True, fits_ram: bool = True
    ) -> dict[str, Any]:
        # Prefer llama3.2:3b if disk allows, else llama3.2:1b
        free_gb_val = 0.0
        try:
            free_gb_val = float(st_dict.get("free_gb") or 0.0)
        except (TypeError, ValueError):
            free_gb_val = 0.0
        preferred_tag = "llama3.2:1b" if (0 < free_gb_val < 5.0) else "llama3.2:3b"
        chosen = next(
            (
                m
                for m in eligible
                if str(m.get("tag") or m.get("name") or "").lower() == preferred_tag
            ),
            eligible[0],
        )
        size_bytes = _parse_model_size_bytes(chosen.get("size"), chosen.get("size_gb"))
        return {
            "name": chosen.get("name") or chosen.get("tag") or preferred_tag,
            "tag": chosen.get("tag") or chosen.get("name") or preferred_tag,
            "size": chosen.get("size") or f"{round(size_bytes / (1024**3), 1)} GB",
            "size_gb": round(size_bytes / (1024**3), 2),
            "desc": chosen.get("desc") or "",
            "category": chosen.get("category") or "Chat & Fast Reasoning",
            "fit_tier": "cpu",
            "fit_label": "CPU Fit",
            "fit_reason": reason,
            "fits_disk": fits_disk,
            "fits_ram": fits_ram,
        }

    # Parse RAM, VRAM, and disk telemetry
    ram_total_gb = None
    ram_avail_gb = None
    try:
        if (
            hw_dict.get("ram_total_gb") is not None
            and float(hw_dict["ram_total_gb"]) > 0
        ):
            ram_total_gb = float(hw_dict["ram_total_gb"])
    except (TypeError, ValueError):
        ram_total_gb = None
    try:
        if (
            hw_dict.get("ram_avail_gb") is not None
            and float(hw_dict["ram_avail_gb"]) > 0
        ):
            ram_avail_gb = float(hw_dict["ram_avail_gb"])
    except (TypeError, ValueError):
        ram_avail_gb = None

    vram_mb = _extract_vram_mb_from_hw(hw_dict)
    avail_ram_mb: float | None = (
        (ram_avail_gb * 1024.0)
        if ram_avail_gb is not None
        else ((ram_total_gb * 1024.0 * 0.7) if ram_total_gb is not None else None)
    )

    if avail_ram_mb is None and vram_mb <= 0:
        return _compact_fallback(
            "Compact fallback (hardware RAM/VRAM telemetry unavailable)"
        )

    free_gb = None
    try:
        if st_dict.get("free_gb") is not None and float(st_dict["free_gb"]) > 0:
            free_gb = float(st_dict["free_gb"])
    except (TypeError, ValueError):
        free_gb = None
    # If storage telemetry is unavailable, use a neutral non-blocking value while noting it
    free_disk_bytes = (
        int(free_gb * (1024**3)) if free_gb is not None else int(64 * (1024**3))
    )
    drive_label = str(
        st_dict.get("drive") or ("C:" if sys.platform == "win32" else "/")
    )

    total_gb = None
    try:
        if st_dict.get("total_gb") is not None and float(st_dict["total_gb"]) > 0:
            total_gb = float(st_dict["total_gb"])
    except (TypeError, ValueError):
        total_gb = None
    total_disk_bytes = (
        int(total_gb * (1024**3))
        if total_gb is not None
        else max(free_disk_bytes, int(128 * (1024**3)))
    )

    survey = HardwareProfile(
        total_ram_mb=float((ram_total_gb or 8.0) * 1024.0),
        avail_ram_mb=avail_ram_mb,
        free_disk_bytes=free_disk_bytes,
        total_disk_bytes=total_disk_bytes,
        model_drive=drive_label,
        gpu_name=(hw_dict.get("gpus") or ["Integrated / CPU"])[0]
        if isinstance(hw_dict.get("gpus"), list) and hw_dict.get("gpus")
        else "Integrated / CPU",
        dedicated_vram_mb=vram_mb,
        gpu_driver_version=None,
        cpu_cores=int(hw_dict.get("cores") or 4),
        cpu_logical=int(hw_dict.get("threads") or hw_dict.get("cores") or 4),
        cpu_name=str(hw_dict.get("cpu") or "CPU"),
        npu_detected=False,
        npu_name=None,
    )

    tier_rank = {"full": 3, "partial": 2, "cpu": 1}
    tier_labels = {
        "full": "Full GPU Fit",
        "partial": "Partial GPU Offload",
        "cpu": "CPU Fit",
    }

    scored: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for item in eligible:
        tag = str(item.get("tag") or item.get("name") or "").strip()
        size_bytes = _parse_model_size_bytes(item.get("size"), item.get("size_gb"))
        size_mb = size_bytes / (1024.0 * 1024.0)
        # Estimate RAM needed for CPU execution: weights + ~1.25x runtime/KV overhead (minimum 2048 MB)
        min_ram_mb = max(2048, int(size_mb * 1.25 + 512))
        model_spec = {
            "id": tag,
            "display_name": item.get("name") or tag,
            "family": tag.split(":")[0],
            "tasks": [item.get("category") or "chat"],
            "download_bytes": size_bytes,
            "disk_bytes": size_bytes,
            "min_ram_mb": min_ram_mb,
            "license": {"license_status": "verified"},
        }
        report = evaluate_model_fit(model_spec, survey)
        fit_tier = (
            report.fits_gpu if report.fits_gpu in ("full", "partial", "cpu") else "cpu"
        )
        priority = _FIRST_MODEL_PRIORITY.get(tag.lower(), 40)

        # Build concise human-readable fit reason
        if fit_tier == "full":
            vram_gb_disp = round(vram_mb / 1024.0, 1)
            fit_reason = f"Full GPU Fit ({vram_gb_disp:g} GB VRAM)"
        elif fit_tier == "partial":
            vram_gb_disp = round(vram_mb / 1024.0, 1)
            fit_reason = f"Partial GPU Offload ({vram_gb_disp:g} GB VRAM + System RAM)"
        else:
            if report.fits_ram:
                fit_reason = "CPU Fit (System RAM)"
            else:
                fit_reason = "Compact CPU Fallback (Limited RAM)"

        # Ranking tuple:
        # 1. fits_disk (must fit disk first)
        # 2. runnable without RAM rejection (full GPU fit OR fits_ram)
        # 3. GPU fit tier (full > partial > cpu)
        # 4. Model capability priority
        runnable = 1 if (fit_tier == "full" or report.fits_ram) else 0
        rank_key = (
            1 if report.fits_disk else 0,
            runnable,
            tier_rank.get(fit_tier, 1),
            priority,
        )
        scored.append(
            (
                rank_key,
                {
                    "name": item.get("name") or tag,
                    "tag": tag,
                    "size": item.get("size")
                    or f"{round(size_bytes / (1024**3), 1)} GB",
                    "size_gb": round(size_bytes / (1024**3), 2),
                    "desc": item.get("desc") or "",
                    "category": item.get("category") or "Chat & Fast Reasoning",
                    "fit_tier": fit_tier,
                    "fit_label": tier_labels.get(fit_tier, "CPU Fit"),
                    "fit_reason": fit_reason,
                    "fits_disk": bool(report.fits_disk),
                    "fits_ram": bool(report.fits_ram),
                },
            )
        )

    if not scored:
        return _compact_fallback("Compact fallback")

    # If no model fits RAM or GPU, safely pick the smallest/compact model that fits disk
    runnable_candidates = [
        pair for pair in scored if pair[0][0] == 1 and pair[0][1] == 1
    ]
    if not runnable_candidates:
        return _compact_fallback(
            "Compact CPU Fit (Low available RAM or disk)",
            fits_disk=any(pair[1]["fits_disk"] for pair in scored),
            fits_ram=False,
        )

    runnable_candidates.sort(key=lambda pair: pair[0], reverse=True)
    return runnable_candidates[0][1]


def _get_zero_key_cloud_recommendation() -> dict[str, Any]:
    """Return the preferred built-in zero-key cloud provider config from CLOUD_PROVIDERS."""
    preferred_order = ("pollinations", "kilo", "llm7", "ovh", "aihorde")
    chosen_id = None
    chosen_cfg: dict[str, Any] = {}
    for pid in preferred_order:
        cfg = CLOUD_PROVIDERS.get(pid)
        if (
            isinstance(cfg, dict)
            and cfg.get("zero_key")
            and cfg.get("type", "chat") == "chat"
        ):
            chosen_id = pid
            chosen_cfg = cfg
            break
    if not chosen_id:
        for pid, cfg in CLOUD_PROVIDERS.items():
            if (
                isinstance(cfg, dict)
                and cfg.get("zero_key")
                and cfg.get("type", "chat") == "chat"
            ):
                chosen_id = pid
                chosen_cfg = cfg
                break
    if not chosen_id:
        return {
            "provider": "pollinations",
            "display_name": "Pollinations.ai",
            "model_name": "openai",
            "provider_url": "https://text.pollinations.ai/openai/chat/completions",
            "privacy_note": "Zero-key cloud routes via Pollinations.ai (prompts leave device).",
        }
    display = (
        str(chosen_cfg.get("display_name") or chosen_id)
        .replace(" (Zero-Key)", "")
        .strip()
    )
    if chosen_id == "pollinations":
        display = "Pollinations.ai"
    return {
        "provider": chosen_id,
        "display_name": display,
        "model_name": str(chosen_cfg.get("default_model") or "openai"),
        "provider_url": str(chosen_cfg.get("endpoint") or ""),
        "privacy_note": f"Zero-key cloud routes via {display} (prompts leave device).",
    }


_ZERO_KEY_PREFLIGHT_ORDER = ("kilo", "llm7", "ovh", "aihorde", "pollinations")


def _get_ollama_install_info(system_name: str | None = None) -> dict[str, str]:
    """Return OS-accurate Ollama download URL and CLI install guidance."""
    raw_sys = (system_name if system_name is not None else platform.system()) or ""
    sys_low = raw_sys.strip().lower()
    if sys_low.startswith("win"):
        return {
            "platform": "windows",
            "platform_label": "Windows",
            "download_url": "https://ollama.com/download/windows",
            "install_command": "winget install Ollama.Ollama",
            "install_hint": "Download the Ollama Windows installer or run winget install Ollama.Ollama.",
        }
    if sys_low == "linux":
        return {
            "platform": "linux",
            "platform_label": "Linux",
            "download_url": "https://ollama.com/download/linux",
            "install_command": "curl -fsSL https://ollama.com/install.sh | sh",
            "install_hint": "Run the official Linux install script in your terminal or visit ollama.com/download/linux.",
        }
    if sys_low in ("darwin", "macos", "mac"):
        return {
            "platform": "macos",
            "platform_label": "macOS",
            "download_url": "https://ollama.com/download/mac",
            "install_command": "brew install ollama",
            "install_hint": "Download Ollama for macOS or run brew install ollama.",
        }
    return {
        "platform": sys_low or "unknown",
        "platform_label": raw_sys.strip() or "Desktop",
        "download_url": "https://ollama.com/download",
        "install_command": "curl -fsSL https://ollama.com/install.sh | sh",
        "install_hint": "Visit ollama.com/download to install Ollama for your operating system.",
    }


def _strip_chat_completions_suffix(endpoint: str) -> str:
    ep = (endpoint or "").strip().rstrip("/")
    if ep.endswith("/chat/completions"):
        return ep[: -len("/chat/completions")]
    return ep


def _collect_zero_key_chat_providers() -> list[dict[str, Any]]:
    """Collect built-in zero-key cloud chat providers in canonical priority order."""
    ordered_ids = list(_ZERO_KEY_PREFLIGHT_ORDER) + [
        pid for pid in CLOUD_PROVIDERS.keys() if pid not in _ZERO_KEY_PREFLIGHT_ORDER
    ]
    providers: list[dict[str, Any]] = []
    for pid in ordered_ids:
        meta = CLOUD_PROVIDERS.get(pid)
        if not isinstance(meta, dict):
            continue
        if not meta.get("zero_key", False):
            continue
        if (meta.get("type") or "chat").lower() != "chat":
            continue
        providers.append(
            {
                "id": pid,
                "name": meta.get("display_name", pid.upper()),
                "default_model": meta.get("default_model", ""),
                "provider_url": _strip_chat_completions_suffix(
                    meta.get("endpoint", "")
                ),
                "type": "chat",
                "zero_key": True,
            }
        )
    return providers


def get_system_preflight() -> dict[str, Any]:
    """Inspect local prerequisites without blocking on Ollama boot, and report local & cloud readiness."""
    py_ver = platform.python_version()
    py_exe = sys.executable
    os_info = _get_ollama_install_info()

    # 1. Fast read-only Ollama probe; trigger background boot if installed and offline
    ollama_path = shutil.which("ollama")
    if not ollama_path:
        if os_info["platform"] == "windows":
            cand_paths = [
                Path(os.environ.get("LOCALAPPDATA", ""))
                / "Programs"
                / "Ollama"
                / "ollama.exe",
                Path("C:/Program Files/Ollama/ollama.exe"),
                Path.home()
                / "AppData"
                / "Local"
                / "Programs"
                / "Ollama"
                / "ollama.exe",
            ]
        else:
            cand_paths = [
                Path("/usr/local/bin/ollama"),
                Path("/usr/bin/ollama"),
                Path("/opt/homebrew/bin/ollama"),
                Path.home() / ".local" / "bin" / "ollama",
            ]
        for c in cand_paths:
            if c.is_file():
                ollama_path = str(c)
                break
    ollama_installed = bool(ollama_path and os.path.isfile(ollama_path))

    ollama_online = is_ollama_running()
    if not ollama_online and ollama_installed:
        _trigger_ollama_background_boot(timeout=8.0)

    # 2. Local models scan
    models_list, _ = get_all_installed_local_models()
    model_count = len(models_list)

    # 3. Recommended models catalog & vision capability metadata
    _prefetch_ollama_vision_capabilities(models_list, allow_ollama_probe=ollama_online)
    for m in models_list:
        m["supports_vision"] = is_model_vision_capable(
            m.get("name", ""), allow_ollama_probe=ollama_online, model_meta=m
        )
    vision_ready = (
        any(m.get("supports_vision") for m in models_list)
        or _has_cloud_vision_model_available()
    )
    installed_names = {m["name"].lower() for m in models_list}
    recommended_models = load_recommended_catalog(installed_names)
    active_m = get_current_model()
    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(active_m)),
            deep_mode=False,
            has_project=False,
        ).num_ctx
    except Exception:
        _log.debug(
            "get_system_preflight: fallback context window for %s",
            active_m,
            exc_info=True,
        )
        active_ctx = 16384

    # 4. Configured cloud models & built-in zero-key chat providers
    internet_ok = is_internet_enabled()
    try:
        raw_configured = get_configured_models() or []
    except Exception:
        raw_configured = []
    sanitized_configured = [
        {k: v for k, v in cm.items() if k != "api_key"}
        for cm in raw_configured
        if isinstance(cm, dict)
    ]
    zero_key_providers = _collect_zero_key_chat_providers()
    default_zero_key = zero_key_providers[0] if zero_key_providers else None
    has_configured_cloud_chat = any(
        (cm.get("model_type") or "chat").lower() == "chat"
        for cm in sanitized_configured
    )
    has_cloud_chat = bool(
        internet_ok and (has_configured_cloud_chat or len(zero_key_providers) > 0)
    )

    # 5. Hardware telemetry, hardware-fit first model recommendation & overall readiness
    hw = detect_system_hardware()
    storage_path = get_model_storage_path()
    storage_info = get_disk_free_for_path(storage_path)
    recommended_first_model = select_recommended_first_model(hw, storage=storage_info)
    zero_key_cloud = _get_zero_key_cloud_recommendation()
    local_ready = bool(ollama_online and model_count > 0)
    ready = bool(local_ready or has_cloud_chat)

    return {
        "success": True,
        "ready": ready,
        "local_ready": local_ready,
        "os": {
            "system": os_info["platform"],
            "label": os_info["platform_label"],
        },
        "python": {
            "version": py_ver,
            "executable": py_exe,
            "status": "healthy",
        },
        "ollama": {
            "installed": ollama_installed,
            "running": ollama_online,
            "path": str(ollama_path) if ollama_path else "",
            "platform": os_info["platform"],
            "platform_label": os_info["platform_label"],
            "download_url": os_info["download_url"],
            "install_command": os_info["install_command"],
            "install_hint": os_info["install_hint"],
            "status": "healthy"
            if ollama_online
            else ("not_running" if ollama_installed else "missing"),
            "models_path": storage_path,
        },
        "cloud": {
            "internet_enabled": internet_ok,
            "configured_count": len(sanitized_configured),
            "configured_models": sanitized_configured,
            "zero_key_providers": zero_key_providers,
            "default_zero_key": default_zero_key,
            "has_cloud_chat": has_cloud_chat,
        },
        "models": {
            "count": model_count,
            "installed": models_list,
            "recommended": recommended_models,
            "active_model": active_m,
            "vision_ready": vision_ready,
            "active_context_window": active_ctx,
            "storage_path": storage_path,
            "storage": storage_info,
        },
        "hardware": hw,
        "recommended_first_model": recommended_first_model,
        "zero_key_cloud": zero_key_cloud,
    }
