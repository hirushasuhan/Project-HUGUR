"""Managed Local C++ Sidecar Runtimes for PAI (llama.cpp + stable-diffusion.cpp).

Supports:
  1. Ternary Bonsai 2.5 (Qwen3.8-27B 1.58-bit/Q2_0/PTQ1_0 GGUF) over loopback OpenAI API
     via `llama-server.exe` (`127.0.0.1:11435`) or compatible Ollama `hf.co/...` pulls.
  2. Offline Max-Quality Image Synthesis via `stable-diffusion.cpp` (`sd-cli.exe` / `sd-server.exe`)
     supporting FLUX.1-schnell Q4/GGUF, Z-Image-Turbo, SDXL-Turbo, and SD-Turbo.

Security Invariants:
  - Loopback-only HTTP communication (`127.0.0.1` / `localhost`), validated via `net_guard`.
  - No PATH lookup for executables; pinned exclusively under `~/.pai/bin/`,
    `%LOCALAPPDATA%/Programs/PAI/bin/`, or `%LOCALAPPDATA%/Programs/{llama.cpp,stable-diffusion.cpp}/`.
  - Symlink/reparse rejection and `shell=False` execution (`CREATE_NO_WINDOW` on Windows).
  - Fail-closed offline check before any Hugging Face / GitHub release download (`net_guard`).
"""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:
    from research import (
        hardware_deep_probe,
        hardware_telemetry,
        ingest,
        model_resource_manager,
        net_guard,  # noqa: F401
    )
    from research.subprocess_win32 import no_window_kwargs
except ModuleNotFoundError:
    import hardware_deep_probe
    import hardware_telemetry
    import ingest
    import model_resource_manager
    from subprocess_win32 import no_window_kwargs


_log = logging.getLogger(__name__)

LLAMA_SIDECAR_ENDPOINT = "http://127.0.0.1:11435"
SD_SIDECAR_DEFAULT_PORT = 7860

BONSAI_MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "ternary-bonsai-2.5-27b-q2_0",
        "tag": "ternary-bonsai-2.5-27b-q2_0",
        "ollama_hf_tag": "hf.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0",
        "hf_repo": "prism-ml/Ternary-Bonsai-2.5-27B-GGUF",
        "filename": "Ternary-Bonsai-2.5-27B-Q2_0.gguf",
        "download_url": "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-Q2_0.gguf",
        "files": [
            {
                "role": "model",
                "filename": "Ternary-Bonsai-2.5-27B-Q2_0.gguf",
                "url": "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-Q2_0.gguf",
            }
        ],
        "size": "7.67 GB",
        "size_gb": 7.67,
        "runtime": "llama.cpp",
        "model_type": "text",
        "min_p": 0.0,
        "category": "Coding & Agentic Reasoning (Ternary 27B)",
        "desc": "PrismML Ternary Bonsai 2.5 27B (Q2_0, stock llama.cpp b11556+ compatible) — Qwen3.8 agentic coding & deep reasoning.",
    },
    {
        "name": "ternary-bonsai-2.5-27b-ptq1_0",
        "tag": "ternary-bonsai-2.5-27b-ptq1_0",
        "ollama_hf_tag": "",
        "hf_repo": "prism-ml/Ternary-Bonsai-2.5-27B-GGUF",
        "filename": "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf",
        "download_url": "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-PTQ1_0.gguf",
        "files": [
            {
                "role": "model",
                "filename": "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf",
                "url": "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-PTQ1_0.gguf",
            }
        ],
        "size": "5.93 GB",
        "size_gb": 5.93,
        "runtime": "llama.cpp-ternary",
        "model_type": "text",
        "min_p": 0.0,
        "category": "Coding & Agentic Reasoning (Ternary 27B)",
        "desc": "PrismML Ternary Bonsai 2.5 27B (PTQ1_0 1.76-bit) — Ultra-compact 5.93 GB ternary coding model (llama.cpp sidecar).",
    },
]

LOCAL_IMAGE_MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "flux-1-schnell-q4",
        "tag": "flux-1-schnell-q4",
        "hf_repo": "leejet/FLUX.1-schnell-gguf",
        "filename": "flux1-schnell-q4_k.gguf",
        "download_url": "https://huggingface.co/leejet/FLUX.1-schnell-gguf/resolve/main/flux1-schnell-q4_k.gguf",
        "files": [
            {
                "role": "diffusion_model",
                "filename": "flux1-schnell-q4_k.gguf",
                "url": "https://huggingface.co/leejet/FLUX.1-schnell-gguf/resolve/main/flux1-schnell-q4_k.gguf",
            },
            {
                "role": "vae",
                "filename": "ae.safetensors",
                "url": "https://huggingface.co/Comfy-Org/Lumina_Image_2.0_Repackaged/resolve/main/split_files/vae/ae.safetensors",
            },
            {
                "role": "clip_l",
                "filename": "clip_l.safetensors",
                "url": "https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/clip_l.safetensors",
            },
            {
                "role": "t5xxl",
                "filename": "t5xxl_fp8_e4m3fn.safetensors",
                "url": "https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/t5xxl_fp8_e4m3fn.safetensors",
            },
        ],
        "size": "11.5 GB (4-file FLUX bundle)",
        "size_gb": 11.5,
        "steps": 4,
        "width": 1024,
        "height": 1024,
        "cfg_scale": 1.0,
        "runtime": "stable-diffusion.cpp",
        "model_type": "image",
        "category": "Image Synthesis (Local Max Quality)",
        "desc": "FLUX.1 Schnell (Q4_K GGUF + VAE/CLIP/T5 via stable-diffusion.cpp CUDA/Vulkan) — Max quality 4-step offline image generation.",
    },
    {
        "name": "sdxl-turbo",
        "tag": "sdxl-turbo",
        "hf_repo": "stabilityai/sdxl-turbo",
        "filename": "sd_xl_turbo_1.0_fp16.safetensors",
        "download_url": "https://huggingface.co/stabilityai/sdxl-turbo/resolve/main/sd_xl_turbo_1.0_fp16.safetensors",
        "files": [
            {
                "role": "model",
                "filename": "sd_xl_turbo_1.0_fp16.safetensors",
                "url": "https://huggingface.co/stabilityai/sdxl-turbo/resolve/main/sd_xl_turbo_1.0_fp16.safetensors",
            }
        ],
        "size": "6.5 GB",
        "size_gb": 6.5,
        "steps": 4,
        "width": 512,
        "height": 512,
        "cfg_scale": 1.0,
        "runtime": "stable-diffusion.cpp",
        "model_type": "image",
        "category": "Image Synthesis (Local Balanced)",
        "desc": "SDXL Turbo (Single-file FP16 via stable-diffusion.cpp) — Rapid high-detail local image synthesis.",
    },
    {
        "name": "sd-turbo",
        "tag": "sd-turbo",
        "hf_repo": "stabilityai/sd-turbo",
        "filename": "sd_turbo.safetensors",
        "download_url": "https://huggingface.co/stabilityai/sd-turbo/resolve/main/sd_turbo.safetensors",
        "files": [
            {
                "role": "model",
                "filename": "sd_turbo.safetensors",
                "url": "https://huggingface.co/stabilityai/sd-turbo/resolve/main/sd_turbo.safetensors",
            }
        ],
        "size": "4.9 GB",
        "size_gb": 4.9,
        "steps": 2,
        "width": 512,
        "height": 512,
        "cfg_scale": 1.0,
        "runtime": "stable-diffusion.cpp",
        "model_type": "image",
        "category": "Image Synthesis (Local Ultra-Light)",
        "desc": "SD-Turbo (Single-file checkpoint via stable-diffusion.cpp) — Ultra-lightweight local diffusion.",
    },
]

FREE_CLOUD_IMAGE_CATALOG: list[dict[str, Any]] = [
    {
        "name": "pollinations-flux",
        "tag": "pollinations-flux",
        "size": "0 GB (Free Keyless)",
        "size_gb": 0.0,
        "runtime": "cloud_free",
        "model_type": "image",
        "category": "Image Synthesis (Free Cloud FLUX)",
        "desc": "Pollinations AI FLUX — Zero-key, no-credit-card instant cloud image synthesis (Online only).",
    },
    {
        "name": "cloudflare-flux-schnell",
        "tag": "cloudflare-flux-schnell",
        "size": "0 GB (Free Keyless)",
        "size_gb": 0.0,
        "runtime": "cloud_free",
        "model_type": "image",
        "category": "Image Synthesis (Free Cloud FLUX)",
        "desc": "FLUX.1-schnell Cloud — Works zero-key out of the box (optional Cloudflare Workers AI key supported).",
    },
    {
        "name": "hf-flux-schnell",
        "tag": "hf-flux-schnell",
        "size": "0 GB (Free Keyless)",
        "size_gb": 0.0,
        "runtime": "cloud_free",
        "model_type": "image",
        "category": "Image Synthesis (Free Cloud FLUX)",
        "desc": "FLUX.1-schnell Serverless — Works zero-key out of the box (optional free Hugging Face token supported).",
    },
]


def _get_pai_home() -> Path:
    cfg = os.environ.get("PAI_CONFIG_DIR")
    base = Path(cfg) if cfg else (Path.home() / ".pai")
    base.mkdir(parents=True, exist_ok=True)
    return base


def resolve_storage_root(custom_path: str | Path | None = None) -> Path:
    """Resolves active model storage root honoring UI custom destination path."""
    if custom_path:
        p = Path(str(custom_path)).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p
    if not os.environ.get("PAI_CONFIG_DIR"):
        cfg_file = Path.home() / ".pai" / "desktop_config.json"
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                mp = str(data.get("models_path") or "").strip()
                if mp and Path(mp).is_dir():
                    return Path(mp)
            except Exception:
                pass
    d = _get_pai_home() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_gguf_models_dir(storage_root: str | Path | None = None) -> Path:
    root = resolve_storage_root(storage_root)
    d = root / ("pai_gguf" if root != (_get_pai_home() / "models") else "gguf")
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_image_models_dir(storage_root: str | Path | None = None) -> Path:
    root = resolve_storage_root(storage_root)
    d = root / ("pai_image" if root != (_get_pai_home() / "models") else "image")
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_model_spec(model_tag: str) -> dict[str, Any] | None:
    low = (model_tag or "").strip().lower()
    for item in (
        BONSAI_MODEL_CATALOG + LOCAL_IMAGE_MODEL_CATALOG + FREE_CLOUD_IMAGE_CATALOG
    ):
        if item["tag"].lower() == low or item["name"].lower() == low:
            return dict(item)
    return None


def detect_gpu_backend() -> dict[str, Any]:
    """Detects best GPU acceleration backend (cuda -> vulkan -> cpu)."""
    vram_mb = _detect_nvidia_vram_mb()
    if vram_mb and vram_mb > 0:
        return {
            "backend": "cuda",
            "vram_mb": vram_mb,
            "label": f"NVIDIA CUDA ({vram_mb} MB VRAM)",
        }
    if sys.platform == "win32":
        win_sys = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        if (win_sys / "vulkan-1.dll").is_file():
            return {"backend": "vulkan", "vram_mb": None, "label": "Vulkan GPU"}
    return {"backend": "cpu", "vram_mb": None, "label": "CPU (AVX2)"}


def get_disk_free_gb(target_path: str | Path | None = None) -> float:
    try:
        p = Path(str(target_path)) if target_path else resolve_storage_root()
        p = p.expanduser().resolve()
        while not p.exists() and p != p.parent:
            p = p.parent
        _, _, free = shutil.disk_usage(str(p))
        return round(free / (1024**3), 2)
    except Exception:
        return 0.0


def assess_install_and_run_readiness(
    model_tag: str,
    target_path: str | None = None,
) -> dict[str, Any]:
    """Gate 1 & Gate 3 combined pre-flight resource check (Disk, GPU backend, VRAM/RAM)."""
    spec = get_model_spec(model_tag)
    size_gb = float(spec.get("size_gb", 0.0)) if spec else 4.0
    runtime = str(spec.get("runtime", "ollama")) if spec else "ollama"
    free_gb = get_disk_free_gb(target_path)
    gpu_info = detect_gpu_backend()

    if runtime == "cloud_free":
        return {
            "model": model_tag,
            "runtime": runtime,
            "install_ready": True,
            "run_ready": True,
            "disk_ok": True,
            "disk_free_gb": free_gb,
            "required_disk_gb": 0.0,
            "gpu_backend": gpu_info["backend"],
            "fit_mode": "CLOUD_FREE",
            "advisory": "Zero disk footprint (runs online via free cloud API).",
        }

    need_runtime_gb = 0.0
    if (
        runtime in ("llama.cpp", "llama.cpp-ternary")
        and find_llama_server_binary() is None
    ):
        need_runtime_gb = 0.25
    elif runtime == "stable-diffusion.cpp" and find_sd_cpp_binary() is None:
        need_runtime_gb = 0.25

    required_disk_gb = round(size_gb + need_runtime_gb + 1.5, 2)
    disk_ok = free_gb >= required_disk_gb
    hw_fit = assess_model_hardware_fit(model_tag, size_gb, vram_mb=gpu_info["vram_mb"])
    ram_ok = (hw_fit.fit_mode != "LOW_HEADROOM_WARN") or (hw_fit.avail_ram_mb >= 2048.0)

    advisories: list[str] = [hw_fit.advisory]
    if not disk_ok:
        advisories.insert(
            0,
            f"Insufficient disk space: need ~{required_disk_gb:.1f} GB (incl. buffer), only {free_gb:.1f} GB free.",
        )
    elif need_runtime_gb > 0:
        advisories.append(
            f"Auto-installs {runtime} ({gpu_info['label']}) sidecar automatically."
        )

    return {
        "model": model_tag,
        "runtime": runtime,
        "size_gb": size_gb,
        "install_ready": bool(disk_ok),
        "run_ready": bool(disk_ok and ram_ok),
        "disk_ok": bool(disk_ok),
        "disk_free_gb": free_gb,
        "required_disk_gb": required_disk_gb,
        "gpu_backend": gpu_info["backend"],
        "gpu_label": gpu_info["label"],
        "fit_mode": hw_fit.fit_mode,
        "avail_ram_mb": hw_fit.avail_ram_mb,
        "vram_mb": hw_fit.vram_mb,
        "recommended_gpu_layers": hw_fit.recommended_gpu_layers,
        "advisory": " | ".join(advisories),
    }


def _estimate_model_layers(model_name: str) -> int:
    """Returns realistic transformer block count so GPU layer offload percentage stays accurate."""
    low = (model_name or "").lower()
    if "70b" in low or "72b" in low:
        return 80
    if "27b" in low or "32b" in low:
        return 64
    if "14b" in low or "13b" in low:
        return 48
    if "7b" in low or "8b" in low or "9b" in low:
        return 32
    return 36


def _estimate_model_size_gb(
    model_name: str, explicit_size_gb: float = 0.0, streaming_image: bool = False
) -> float:
    """Infers model parameter memory footprint cleanly (accounting for sequential streaming in sd.cpp)."""
    if streaming_image and "flux" in (model_name or "").lower():
        return 5.5
    if explicit_size_gb and explicit_size_gb > 0.0:
        return float(explicit_size_gb)
    spec = get_model_spec(model_name)
    if spec and float(spec.get("size_gb") or 0.0) > 0.0:
        return float(spec["size_gb"])
    low = (model_name or "").lower()
    m = re.search(r"(?:^|[:\-_])(\d+(?:\.\d+)?)b(?:\b|[:\-_])", low)
    if m:
        params_b = float(m.group(1))
        if params_b >= 65:
            return 40.0
        if params_b >= 25:
            return 18.0
        if params_b >= 12:
            return 8.5
        if params_b >= 6:
            return 4.7
        if params_b >= 2:
            return 2.3
        return 1.2
    return 4.0


def check_runtime_admission(
    model_name: str,
    size_gb: float = 0.0,
    streaming_image: bool = False,
    gguf_path: Path | None = None,
    profile: str | None = None,
    load_overrides: dict[str, Any] | None = None,
    draft_model_name: str | None = None,
    draft_size_gb: float | None = None,
    draft_gguf_path: Path | None = None,
) -> dict[str, Any]:
    """Gate 3: Live pre-load RAM/VRAM admission check using Overmind KV-cache & Commit physics."""
    est_gb = _estimate_model_size_gb(
        model_name, size_gb, streaming_image=streaming_image
    )

    resolved_profile = profile
    resolved_overrides = load_overrides
    try:
        try:
            from research import config as _cfg_mod
        except ModuleNotFoundError:
            import config as _cfg_mod
        if not resolved_profile:
            resolved_profile = _cfg_mod.get_saved_hw_resource_profile()
        if resolved_overrides is None:
            resolved_overrides = _cfg_mod.get_model_load_config(model_name)
            if not resolved_overrides and gguf_path is not None:
                resolved_overrides = _cfg_mod.get_model_load_config(
                    Path(gguf_path).name
                )
    except Exception:
        if not resolved_profile:
            resolved_profile = "auto_balanced"
        if resolved_overrides is None:
            resolved_overrides = {}
    resolved_profile = str(resolved_profile or "auto_balanced")
    if not isinstance(resolved_overrides, dict):
        resolved_overrides = {}

    if gguf_path is not None:
        meta = model_resource_manager.inspect_gguf_metadata(gguf_path)
        if not meta.get("valid"):
            err = meta.get("error") or "Invalid GGUF header"
            snap = hardware_telemetry.HardwareTelemetry(
                cpu_sample_ms=0
            ).get_system_snapshot()
            tier = snap["budget"].compute_tier
            raw_avail = snap.get("avail_ram_mb")
            avail_ram_fallback = (
                round(max(0.0, float(raw_avail)), 1) if raw_avail is not None else 0.0
            )
            return {
                "allowed": False,
                "tier": tier,
                "fit_mode": "INVALID_GGUF",
                "recommended_gpu_layers": 0,
                "recommended_ctx_size": 0,
                "kv_on_gpu": False,
                "avail_ram_mb": avail_ram_fallback,
                "vram_mb": _detect_nvidia_vram_mb(),
                "reason": f"Admission blocked (T52 invalid GGUF): {err}",
            }

    if os.environ.get("HUGUR_KV_PHYSICS_ADMISSION", "1") != "0":
        try:
            deep_snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=0)
            budget_info = (
                deep_snap.get("budget") if isinstance(deep_snap, dict) else None
            )
            if isinstance(budget_info, dict):
                tier = str(budget_info.get("compute_tier") or "BALANCED")
            elif budget_info is not None and hasattr(budget_info, "compute_tier"):
                tier = str(budget_info.compute_tier)
            else:
                tier = "BALANCED"
            solved = model_resource_manager.solve_optimal_runtime_profile(
                model_name=model_name,
                weight_gb=est_gb,
                hw_snapshot=deep_snap,
                gguf_path=gguf_path,
                profile=resolved_profile,
                overrides=resolved_overrides or None,
                draft_model_name=draft_model_name,
                draft_weight_gb=draft_size_gb,
                draft_gguf_path=draft_gguf_path,
            )
            vram_free_mb = solved.get("vram_free_mb")
            vram_mb = (
                vram_free_mb if vram_free_mb is not None else _detect_nvidia_vram_mb()
            )
            return {
                "allowed": bool(solved["allowed"]),
                "tier": tier,
                "profile": solved.get("profile", resolved_profile),
                "has_custom_override": bool(solved.get("has_custom_override", False)),
                "fit_mode": solved["fit_mode"],
                "recommended_gpu_layers": int(solved["n_gpu_layers"]),
                "recommended_ctx_size": int(solved["recommended_ctx_size"]),
                "kv_dtype": solved["kv_dtype"],
                "kv_cache_k": solved.get("kv_cache_k", solved["kv_dtype"]),
                "kv_cache_v": solved.get("kv_cache_v", solved["kv_dtype"]),
                "flash_attention": bool(solved.get("flash_attention", True)),
                "kv_cache_gb": solved["kv_cache_gb"],
                "kv_on_gpu": bool(solved["kv_on_gpu"]),
                "draft_model": solved.get("draft_model"),
                "draft_vram_est_gb": solved.get("draft_vram_est_gb", 0.0),
                "draft_max_tokens": int(
                    solved.get(
                        "draft_max_tokens",
                        model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS,
                    )
                ),
                "draft_p_min": float(
                    solved.get(
                        "draft_p_min",
                        model_resource_manager.DEFAULT_DRAFT_P_MIN,
                    )
                ),
                "cache_ram_mb": solved["cache_ram_mb"],
                "fit_target_mb": solved["fit_target_mb"],
                "n_threads": solved["n_threads"],
                "vram_spillover_risk": solved.get(
                    "vram_spillover_risk", solved.get("wddm_spillover_risk", False)
                ),
                "wddm_spillover_risk": solved.get(
                    "wddm_spillover_risk", solved.get("vram_spillover_risk", False)
                ),
                "avail_ram_mb": solved["effective_ram_mb"],
                "vram_mb": vram_mb,
                "reason": solved["advisory"],
            }
        except Exception as exc:
            _log.warning(
                "KV-physics runtime admission failed for '%s'; failing closed: %s",
                model_name,
                exc,
                exc_info=True,
            )
            fallback_tier = "BALANCED"
            avail_ram_fallback = 0.0
            try:
                snap = hardware_telemetry.HardwareTelemetry(
                    cpu_sample_ms=0
                ).get_system_snapshot()
                budget_fb = snap.get("budget") if isinstance(snap, dict) else None
                if isinstance(budget_fb, dict):
                    fallback_tier = str(budget_fb.get("compute_tier") or "BALANCED")
                elif budget_fb is not None and hasattr(budget_fb, "compute_tier"):
                    fallback_tier = str(budget_fb.compute_tier)
                raw_avail = snap.get("avail_ram_mb") if isinstance(snap, dict) else None
                if raw_avail is not None:
                    avail_ram_fallback = round(max(0.0, float(raw_avail)), 1)
            except Exception as snap_exc:
                _log.debug(
                    "Fallback HardwareTelemetry snapshot failed during fail-closed admission: %s",
                    snap_exc,
                )
            return {
                "allowed": False,
                "tier": fallback_tier,
                "fit_mode": "LOW_HEADROOM_WARN",
                "recommended_gpu_layers": 0,
                "recommended_ctx_size": 2048,
                "kv_on_gpu": False,
                "avail_ram_mb": avail_ram_fallback,
                "vram_mb": _detect_nvidia_vram_mb(),
                "reason": (
                    f"Admission blocked (fail-closed): hardware probe/solver error for '{model_name}': {exc}"
                ),
            }

    snap = hardware_telemetry.HardwareTelemetry(cpu_sample_ms=0).get_system_snapshot()
    tier = snap["budget"].compute_tier
    hw_fit = assess_model_hardware_fit(model_name, est_gb)
    raw_avail_ram = snap.get("avail_ram_mb")
    avail_ram = (
        float(raw_avail_ram)
        if raw_avail_ram is not None
        else float(hw_fit.avail_ram_mb)
    )

    if avail_ram >= 9500.0:
        safe_ctx = 16384
    elif avail_ram >= 5500.0:
        safe_ctx = 8192
    elif avail_ram >= 2500.0:
        safe_ctx = 4096
    else:
        safe_ctx = 3072

    combined_mb = avail_ram + float(hw_fit.vram_mb or 0)
    allowed = True
    reason = hw_fit.advisory
    if avail_ram < 1024.0 or (
        est_gb >= 5.0 and avail_ram < 1500.0 and combined_mb < (est_gb * 1024.0 * 0.8)
    ):
        allowed = False
        reason = (
            f"Admission blocked to prevent OOM freeze: '{model_name}' (~{est_gb:.1f} GB effective peak) needs more free memory "
            f"(only {avail_ram:.0f} MB free RAM, {hw_fit.vram_mb or 0} MB VRAM)."
        )

    return {
        "allowed": allowed,
        "tier": tier,
        "fit_mode": hw_fit.fit_mode,
        "recommended_gpu_layers": hw_fit.recommended_gpu_layers,
        "recommended_ctx_size": safe_ctx,
        "kv_on_gpu": bool(
            hw_fit.recommended_gpu_layers > 0 and (hw_fit.vram_mb or 0) > 0
        ),
        "avail_ram_mb": round(avail_ram, 1),
        "vram_mb": hw_fit.vram_mb,
        "reason": reason,
    }


def _validate_loopback_url(url: str) -> str:
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in (
        "127.0.0.1",
        "localhost",
        "::1",
        "[::1]",
    ):
        raise ValueError(f"Sidecar URL must be loopback http(s), got: {url!r}")
    return url.rstrip("/")


def _has_missing_cuda_runtime_dlls(bin_dir: Path) -> bool:
    """Checks whether a Windows CUDA sidecar folder is missing required cudart/cublas DLLs."""
    if sys.platform != "win32":
        return False
    if not (bin_dir / "ggml-cuda.dll").is_file():
        return False
    local_ok = any(
        (bin_dir / dll).is_file() for dll in ("cudart64_12.dll", "cudart64_13.dll")
    ) and any(
        (bin_dir / dll).is_file() for dll in ("cublas64_12.dll", "cublas64_13.dll")
    )
    if local_ok:
        return False
    cuda_root = (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "NVIDIA GPU Computing Toolkit"
    )
    if cuda_root.is_dir():
        if any(cuda_root.glob("CUDA/v12.*/bin/cudart64_12.dll")) or any(
            cuda_root.glob("CUDA/v13.*/bin/cudart64_13.dll")
        ):
            return False
    return True


def _find_pinned_binary(
    names: tuple[str, ...], runtime_subdir: str, check_cuda_dlls: bool = True
) -> Path | None:
    """Resolves binary exclusively from pinned user/app directories (never PATH)."""
    roots: list[Path] = [
        _get_pai_home() / "bin" / runtime_subdir,
        _get_pai_home() / "bin",
    ]
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        roots.extend(
            [
                Path(local_app) / "Programs" / "PAI" / "bin" / runtime_subdir,
                Path(local_app) / "Programs" / "PAI" / "bin",
                Path(local_app) / "Programs" / runtime_subdir,
            ]
        )
    for root in roots:
        if not root.is_dir() or ingest._is_symlink_or_reparse(str(root)):
            continue
        if check_cuda_dlls and _has_missing_cuda_runtime_dlls(root):
            continue
        for exe_name in names:
            cand = root / exe_name
            try:
                if cand.is_file() and not ingest._is_symlink_or_reparse(str(cand)):
                    return cand
            except Exception:
                continue
    return None


def find_llama_server_binary(ternary_fork: bool = False) -> Path | None:
    names = (
        ("llama-server.exe", "server.exe")
        if sys.platform == "win32"
        else ("llama-server", "server")
    )
    if ternary_fork:
        hit = _find_pinned_binary(names, "llama.cpp-ternary")
        if hit is not None:
            return hit
        return None
    return _find_pinned_binary(names, "llama.cpp") or _find_pinned_binary(
        names, "llama.cpp-ternary"
    )


def find_sd_cpp_binary() -> Path | None:
    names = (
        ("sd-cli.exe", "sd.exe", "sd-server.exe")
        if sys.platform == "win32"
        else ("sd-cli", "sd", "sd-server")
    )
    return _find_pinned_binary(names, "stable-diffusion.cpp")


_ORIG_QUERY_GPUS_VIA_NVML = hardware_deep_probe._query_gpus_via_nvml
_VRAM_PROBE_CACHE_LOCK = threading.Lock()
_VRAM_PROBE_POSITIVE_TTL_SEC = float(
    getattr(hardware_deep_probe, "_SMI_CACHE_TTL_SEC", 1.5)
)
_VRAM_PROBE_NEGATIVE_TTL_SEC = 5.0
_VRAM_PROBE_CACHE_ENTRY: (
    tuple[tuple[Any, ...], float, bool, dict[str, int | None] | None] | None
) = None
_VRAM_PROBE_INFLIGHT: dict[
    tuple[Any, ...],
    tuple[threading.Event, list[dict[str, int | None] | None]],
] = {}


def reset_nvidia_vram_probe_cache() -> None:
    """Clears the shared NVIDIA VRAM probe cache (intended for unit test isolation)."""
    global _VRAM_PROBE_CACHE_ENTRY
    with _VRAM_PROBE_CACHE_LOCK:
        _VRAM_PROBE_CACHE_ENTRY = None


def _vram_probe_cache_key() -> tuple[Any, ...]:
    """Returns a key identifying the active platform and probe callables.

    Constant in production so all callers share one cache slot; automatically
    isolates unit tests that monkeypatch NVML, path resolution, or subprocess.run.
    """
    return (
        sys.platform,
        id(hardware_deep_probe._query_gpus_via_nvml),
        id(getattr(hardware_deep_probe, "_query_gpu_vram_via_nvml", None)),
        id(getattr(hardware_deep_probe, "probe_nvidia_vram_metrics", None)),
        id(hardware_deep_probe._query_gpus_via_nvidia_smi),
        id(_find_nvidia_smi_binary),
        id(hardware_deep_probe._resolve_trusted_linux_path),
        id(hardware_deep_probe.subprocess.run),
        id(subprocess.run),
    )


def _extract_max_nvidia_vram_stats(
    probe_res: dict[str, Any] | None,
) -> dict[str, int | None] | None:
    """Extracts live used/free/total VRAM (MB) for the largest NVIDIA GPU from hardware_deep_probe output."""
    metrics = hardware_deep_probe._extract_max_nvidia_vram_metrics(probe_res)
    if metrics is None:
        return None
    return {
        "vram_used_mb": metrics["vram_used_mb"],
        "vram_free_mb": metrics["vram_free_mb"],
        "vram_total_mb": metrics["vram_total_mb"],
    }


def _find_nvidia_smi_binary() -> Path | None:
    """Locates nvidia-smi strictly via pinned OS paths (never PATH lookup)."""
    if sys.platform == "win32":
        smi_candidates = [
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "nvidia-smi.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "NVIDIA Corporation"
            / "NVSMI"
            / "nvidia-smi.exe",
        ]
        for p in smi_candidates:
            try:
                if p.is_file() and not ingest._is_symlink_or_reparse(str(p)):
                    return p
            except Exception:
                continue
        return None
    if sys.platform.startswith("linux"):
        for cand in getattr(
            hardware_deep_probe,
            "_LINUX_NVIDIA_SMI_CANDIDATES",
            ("/usr/bin/nvidia-smi", "/usr/local/nvidia/bin/nvidia-smi"),
        ):
            try:
                resolved = hardware_deep_probe._resolve_trusted_linux_path(
                    cand,
                    trusted_roots=hardware_deep_probe._LINUX_TRUSTED_BIN_ROOTS,
                    require_executable=True,
                )
                if resolved is not None:
                    return resolved
            except Exception:
                continue
    return None


def _parse_nvidia_smi_vram_csv(stdout: str) -> dict[str, int | None] | None:
    """Parses nvidia-smi CSV VRAM output and returns stats for the GPU with largest total VRAM."""

    def _parse_float(raw: str) -> float | None:
        s = raw.strip()
        if not s or s.lower() in ("n/a", "[n/a]", "[not supported]", "unknown"):
            return None
        try:
            val = float(s)
            return val if (math.isfinite(val) and val >= 0) else None
        except ValueError:
            return None

    best: dict[str, int | None] | None = None
    for line in stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        if len(parts) >= 5 and _parse_float(parts[1]) is None:
            # 5+-column format: index, name, memory.total, memory.used, memory.free, ...
            tot_f = _parse_float(parts[2])
            used_f = _parse_float(parts[3])
            free_f = _parse_float(parts[4])
        else:
            p0 = _parse_float(parts[0])
            p1 = _parse_float(parts[1])
            p2 = _parse_float(parts[2])
            # Primary query order is memory.used, memory.free, memory.total.
            # Support legacy 3-column order (memory.total, memory.used, memory.free) when
            # col0 strictly exceeds col2 and is at least col1.
            if (
                p0 is not None
                and p2 is not None
                and p0 > p2
                and (p1 is None or p0 >= p1)
            ):
                tot_f, used_f, free_f = p0, p1, p2
            else:
                used_f, free_f, tot_f = p0, p1, p2

        if tot_f is None or tot_f <= 0:
            continue
        total_mb = int(tot_f)
        used_mb = int(round(used_f)) if used_f is not None else None
        free_mb = int(round(free_f)) if free_f is not None else None
        if used_mb is not None and free_mb is None:
            free_mb = max(0, total_mb - used_mb)
        elif free_mb is not None and used_mb is None:
            used_mb = max(0, total_mb - free_mb)
        cand: dict[str, int | None] = {
            "vram_used_mb": used_mb,
            "vram_free_mb": free_mb,
            "vram_total_mb": total_mb,
        }
        if best is None or int(cand["vram_total_mb"] or 0) > int(
            best["vram_total_mb"] or 0
        ):
            best = cand
    return best


_ORIG_FIND_NVIDIA_SMI_BINARY = _find_nvidia_smi_binary
_ORIG_SUBPROCESS_RUN = subprocess.run


def _probe_nvidia_vram_uncached() -> dict[str, int | None] | None:
    """Executes one NVML-first (memory-only) or pinned nvidia-smi VRAM probe (never shell=True)."""
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None

    # Delegate to hardware_deep_probe.probe_nvidia_vram_metrics() in production
    # (retaining Windows ProgramW6432 fallback, symlink/reparse guards, Linux
    # _LINUX_TRUSTED_BIN_ROOTS, stdin=DEVNULL, shell=False, and _SMI_CACHE)
    # unless a test explicitly monkeypatched local_sidecars's nvidia-smi hooks.
    if (
        _find_nvidia_smi_binary is _ORIG_FIND_NVIDIA_SMI_BINARY
        and subprocess.run is _ORIG_SUBPROCESS_RUN
    ):
        metrics = hardware_deep_probe.probe_nvidia_vram_metrics()
        if not isinstance(metrics, dict) or metrics.get("vram_total_mb") is None:
            return None
        return {
            "vram_used_mb": metrics.get("vram_used_mb"),
            "vram_free_mb": metrics.get("vram_free_mb"),
            "vram_total_mb": metrics.get("vram_total_mb"),
        }

    nvml_res: dict[str, Any] | None = None
    try:
        if hardware_deep_probe._query_gpus_via_nvml is not _ORIG_QUERY_GPUS_VIA_NVML:
            nvml_res = hardware_deep_probe._query_gpus_via_nvml()
        else:
            vram_nvml = getattr(
                hardware_deep_probe,
                "_query_gpu_vram_via_nvml",
                hardware_deep_probe._query_gpus_via_nvml,
            )
            nvml_res = vram_nvml()
    except Exception as exc:
        _log.debug("NVML VRAM probe failed: %s", exc)
        nvml_res = None

    nvml_stats = _extract_max_nvidia_vram_stats(nvml_res)
    if nvml_stats is not None:
        return nvml_stats

    smi = _find_nvidia_smi_binary()
    if smi is None:
        return None

    try:
        proc = subprocess.run(
            [
                str(smi),
                "--query-gpu=memory.used,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            **no_window_kwargs(
                {
                    "shell": False,
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 2.0,
                    "creationflags": 0,
                }
            ),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return _parse_nvidia_smi_vram_csv(proc.stdout)
    except Exception as exc:
        _log.debug("nvidia-smi VRAM probe failed: %s", exc)
    return None


def _probe_nvidia_vram_cached() -> dict[str, int | None] | None:
    """Thread-safe, single-flight cached NVIDIA VRAM probe with positive TTL and negative backoff."""
    global _VRAM_PROBE_CACHE_ENTRY
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None

    key = _vram_probe_cache_key()
    with _VRAM_PROBE_CACHE_LOCK:
        now = time.monotonic()
        if _VRAM_PROBE_CACHE_ENTRY is not None:
            cached_key, cached_ts, is_positive, cached_val = _VRAM_PROBE_CACHE_ENTRY
            ttl = (
                _VRAM_PROBE_POSITIVE_TTL_SEC
                if is_positive
                else _VRAM_PROBE_NEGATIVE_TTL_SEC
            )
            elapsed = now - cached_ts
            if cached_key == key and 0.0 <= elapsed < ttl:
                return dict(cached_val) if cached_val is not None else None

        inflight = _VRAM_PROBE_INFLIGHT.get(key)
        if inflight is not None:
            inflight_ev, result_box = inflight
            is_leader = False
        else:
            inflight_ev = threading.Event()
            result_box = []
            _VRAM_PROBE_INFLIGHT[key] = (inflight_ev, result_box)
            is_leader = True

    if not is_leader:
        inflight_ev.wait(timeout=3.0)
        if result_box:
            res = result_box[0]
            return dict(res) if res is not None else None
        return None

    result: dict[str, int | None] | None = None
    try:
        result = _probe_nvidia_vram_uncached()
    finally:
        done_ts = time.monotonic()
        cached_copy = dict(result) if result is not None else None
        with _VRAM_PROBE_CACHE_LOCK:
            _VRAM_PROBE_CACHE_ENTRY = (
                key,
                done_ts,
                result is not None,
                cached_copy,
            )
            result_box.append(cached_copy)
            if _VRAM_PROBE_INFLIGHT.get(key) == (inflight_ev, result_box):
                _VRAM_PROBE_INFLIGHT.pop(key, None)
            inflight_ev.set()

    return dict(result) if result is not None else None


def detect_nvidia_vram_metrics() -> dict[str, Any]:
    """Returns cached live NVIDIA total, used, free VRAM (MB) and usage percentage."""
    stats = _probe_nvidia_vram_cached()
    if stats is None or stats.get("vram_total_mb") is None:
        return {
            "vram_total_mb": None,
            "vram_used_mb": None,
            "vram_free_mb": None,
            "vram_used_pct": 0.0,
        }
    tot = int(stats["vram_total_mb"])
    used = stats.get("vram_used_mb")
    free = stats.get("vram_free_mb")
    pct = (
        round(min(100.0, max(0.0, (used / float(tot)) * 100.0)), 1)
        if used is not None and tot > 0
        else 0.0
    )
    return {
        "vram_total_mb": tot,
        "vram_used_mb": used,
        "vram_free_mb": free,
        "vram_used_pct": pct,
    }


def _detect_nvidia_vram_stats() -> dict[str, int | None] | None:
    """Returns cached live used, free, and total NVIDIA VRAM in MB (or None)."""
    return _probe_nvidia_vram_cached()


def _detect_nvidia_vram_mb() -> int | None:
    """Returns cached max NVIDIA total VRAM (MB) without recursive fallback."""
    stats = _probe_nvidia_vram_cached()
    if stats is not None and stats.get("vram_total_mb") is not None:
        return int(stats["vram_total_mb"])
    return None


@dataclass
class HardwareFitAssessment:
    model_name: str
    size_gb: float
    avail_ram_mb: float
    vram_mb: int | None
    fit_mode: (
        str  # GPU_FULL | HYBRID_GPU_RAM_OFFLOAD | CPU_RAM_ONLY | LOW_HEADROOM_WARN
    )
    recommended_gpu_layers: int
    advisory: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_UNSET: Any = object()


def probe_hardware_fit_inputs() -> tuple[float, int | None]:
    """Probes host available RAM (MB) and NVIDIA VRAM (MB) once without CPU sleep."""
    snap = hardware_telemetry.HardwareTelemetry(cpu_sample_ms=0).get_system_snapshot()
    avail_ram_mb = float(snap.get("avail_ram_mb") or 0.0)
    vram_mb = _detect_nvidia_vram_mb()
    return avail_ram_mb, vram_mb


def assess_model_hardware_fit(
    model_name: str,
    size_gb: float,
    *,
    avail_ram_mb: Any = _UNSET,
    vram_mb: Any = _UNSET,
) -> HardwareFitAssessment:
    """Computes VRAM + RAM fit & accurate layer offload using real model block count."""
    if avail_ram_mb is _UNSET and vram_mb is _UNSET:
        avail_ram_mb, vram_mb = probe_hardware_fit_inputs()
    else:
        if avail_ram_mb is _UNSET:
            snap = hardware_telemetry.HardwareTelemetry(
                cpu_sample_ms=0
            ).get_system_snapshot()
            avail_ram_mb = float(snap.get("avail_ram_mb") or 0.0)
        else:
            avail_ram_mb = float(avail_ram_mb or 0.0)
        if vram_mb is _UNSET:
            vram_mb = _detect_nvidia_vram_mb()
    needed_mb = float(size_gb) * 1024.0 + 768.0
    total_layers = _estimate_model_layers(model_name)

    def _calc_offload_layers(vram: int) -> int:
        # Reserve ~1050 MB VRAM for KV cache + Windows DWM so WDDM never spills GPU tensors to slow shared RAM
        usable_mb = max(512.0, float(vram) - 1050.0)
        ratio = max(0.20, min(0.95, usable_mb / max(1.0, float(size_gb) * 1024.0)))
        return min(total_layers, max(8, int(round(total_layers * ratio))))

    if vram_mb and vram_mb >= needed_mb:
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="GPU_FULL",
            recommended_gpu_layers=99,
            advisory=f"Fits inside GPU VRAM ({vram_mb} MB available).",
        )
    if vram_mb and (vram_mb + avail_ram_mb) >= needed_mb:
        layers = _calc_offload_layers(vram_mb)
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="HYBRID_GPU_RAM_OFFLOAD",
            recommended_gpu_layers=layers,
            advisory=(
                f"GPU VRAM ({vram_mb} MB) < {size_gb:.1f} GB weight; hybrid GPU+RAM offload "
                f"(~{layers}/{total_layers} layers on CUDA + remainder in system RAM)."
            ),
        )
    if avail_ram_mb >= needed_mb:
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="CPU_RAM_ONLY",
            recommended_gpu_layers=0,
            advisory=f"Runs in system RAM ({avail_ram_mb:.0f} MB free, CPU inference).",
        )
    offload_layers = (
        _calc_offload_layers(vram_mb) if (vram_mb and vram_mb >= 2048) else 0
    )
    return HardwareFitAssessment(
        model_name=model_name,
        size_gb=size_gb,
        avail_ram_mb=round(avail_ram_mb, 1),
        vram_mb=vram_mb,
        fit_mode="LOW_HEADROOM_WARN",
        recommended_gpu_layers=offload_layers,
        advisory=(
            f"Low headroom warning: {size_gb:.2f} GB model may exceed free RAM/VRAM "
            f"(RAM free={avail_ram_mb:.0f} MB, VRAM={vram_mb or 0} MB; offloading ~{offload_layers}/{total_layers} GPU layers)."
        ),
    )


_GGUF_QUANT_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"IQ[1-4]_(?:XXS|XS|S|M|NL)|"
    r"Q[2-8]_(?:K_(?:XL|XS|L|M|S)|[01]|K)|"
    r"TQ[12]_0|PTQ1_0|MXFP4|FP16|BF16|F16|F32"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def parse_gguf_quantization(filename: str) -> str:
    """Extracts canonical GGUF quantization label (e.g. Q4_K_M, Q8_0, IQ4_XS) from a filename."""
    stem = Path(str(filename or "")).stem
    m = _GGUF_QUANT_RE.search(stem)
    if m:
        return m.group(1).upper()
    return "GGUF"


def _walk_safe_gguf_files(
    root_dir: Path,
    *,
    max_depth: int = 0,
    max_files: int | None = None,
    check_ads_and_reserved: bool = True,
    check_root_containment: bool = True,
    rejected_symlinks: list[Path] | None = None,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> tuple[list[Path], int, bool]:
    """Bounded, symlink-safe recursive directory walker returning (.gguf paths, skipped_symlinks, capped).

    ``max_depth`` is 0-based: ``0`` scans only ``root_dir``, ``1`` scans ``root_dir`` plus
    one level of subdirectories, etc.
    """
    found: list[Path] = []
    skipped_symlinks = 0
    capped = False
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    if not root_dir.is_dir() or root_dir.is_symlink() or sym_check(str(root_dir)):
        return found, skipped_symlinks, capped

    try:
        root_res = root_dir.resolve()
    except OSError:
        return found, skipped_symlinks, capped

    def _walk(cur: Path, depth: int) -> None:
        nonlocal skipped_symlinks, capped
        if depth > max_depth or (max_files is not None and len(found) >= max_files):
            if max_files is not None and len(found) >= max_files:
                capped = True
            return
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            return

        for entry in entries:
            if max_files is not None and len(found) >= max_files:
                capped = True
                return
            epath = Path(entry.path)
            if epath.is_symlink() or sym_check(str(epath)):
                skipped_symlinks += 1
                if rejected_symlinks is not None:
                    rejected_symlinks.append(epath)
                continue
            if check_ads_and_reserved and (
                ingest.has_ads_colon(str(epath))
                or ingest.is_reserved_device_name(entry.name)
            ):
                continue
            if check_root_containment:
                try:
                    resolved = epath.resolve()
                    if not resolved.is_relative_to(root_res):
                        skipped_symlinks += 1
                        if rejected_symlinks is not None:
                            rejected_symlinks.append(epath)
                        continue
                except OSError:
                    continue

            if entry.is_dir(follow_symlinks=False):
                if depth < max_depth:
                    _walk(epath, depth + 1)
            elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(
                ".gguf"
            ):
                found.append(epath)

    _walk(root_dir, 0)
    return found, skipped_symlinks, capped


def _iter_safe_gguf_files(
    root_dir: Path,
    max_depth: int = 1,
    *,
    max_files: int | None = None,
    rejected_symlinks: list[Path] | None = None,
) -> list[Path]:
    """Iterates non-symlink .gguf files under root_dir up to 1-based max_depth without traversing symlinks."""
    found, _skipped, _capped = _walk_safe_gguf_files(
        root_dir,
        max_depth=max(0, int(max_depth) - 1),
        max_files=max_files,
        rejected_symlinks=rejected_symlinks,
    )
    return found


GGUF_SHARD_RE = re.compile(
    r"^(?P<base>.+?)-(?P<part>\d{5})-of-(?P<total>\d{5})\.gguf$",
    re.IGNORECASE,
)

_GGUF_SHARD_STEM_RE = re.compile(
    r"^(?P<base>.+?)-\d{5}-of-\d{5}$",
    re.IGNORECASE,
)


@dataclass
class GGUFBundle:
    """Grouped local GGUF model bundle (single file or multi-shard split) with optional mmproj."""

    base_name: str
    primary_path: Path
    shard_paths: list[Path]
    shard_count: int
    total_bytes: int
    mmproj_path: str = ""
    is_complete: bool = True
    missing_parts: tuple[int, ...] = ()


def _normalize_gguf_base_name(name: str) -> str:
    """Normalizes a GGUF model name or filename stem by stripping any split-shard suffix."""
    cleaned = str(name or "").strip()
    if cleaned.lower().endswith(".gguf"):
        m_file = GGUF_SHARD_RE.match(cleaned)
        if m_file:
            return m_file.group("base").strip().lower()
        cleaned = cleaned[:-5]
    m_stem = _GGUF_SHARD_STEM_RE.match(cleaned)
    if m_stem:
        return m_stem.group("base").strip().lower()
    return cleaned.lower()


def _select_companion_mmproj(base_name: str, mmproj_candidates: Sequence[Path]) -> str:
    """Selects the best companion mmproj file in the same directory for a model bundle."""
    if not mmproj_candidates:
        return ""
    if len(mmproj_candidates) == 1:
        return str(mmproj_candidates[0])
    base_low = base_name.lower()
    for cand in mmproj_candidates:
        if base_low and base_low in cand.name.lower():
            return str(cand)
    return str(mmproj_candidates[0])


def group_gguf_bundles(
    gguf_files: Sequence[Path],
    *,
    include_incomplete: bool = False,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> list[GGUFBundle]:
    """Groups GGUF files by parent directory and shard base name, pairing companion mmproj files.

    Excludes ``mmproj`` files from standalone model entries, rejects symlinks/reparse points
    on every shard and ``mmproj`` file, sums byte totals across all shards, and skips
    incomplete split bundles unless ``include_incomplete=True``.
    """
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    by_dir: dict[Path, list[Path]] = {}
    for gf in gguf_files:
        p = Path(gf)
        if p.is_symlink() or sym_check(str(p)):
            continue
        by_dir.setdefault(p.parent, []).append(p)

    bundles: list[GGUFBundle] = []
    for _parent_dir, raw_files in by_dir.items():
        dir_files = sorted(raw_files, key=lambda f: f.name.lower())
        mmproj_candidates = [f for f in dir_files if "mmproj" in f.name.lower()]

        shard_map: dict[str, list[tuple[int, int, str, Path]]] = {}
        standalone_files: list[Path] = []

        for gf in dir_files:
            if "mmproj" in gf.name.lower():
                continue
            m_shard = GGUF_SHARD_RE.match(gf.name)
            if m_shard:
                base_raw = m_shard.group("base")
                bkey = base_raw.lower()
                shard_map.setdefault(bkey, []).append(
                    (
                        int(m_shard.group("part")),
                        int(m_shard.group("total")),
                        base_raw,
                        gf,
                    )
                )
            else:
                standalone_files.append(gf)

        for gf in standalone_files:
            try:
                st_size = gf.stat().st_size
            except OSError:
                continue
            base_name = gf.stem
            bundles.append(
                GGUFBundle(
                    base_name=base_name,
                    primary_path=gf,
                    shard_paths=[gf],
                    shard_count=1,
                    total_bytes=st_size,
                    mmproj_path=_select_companion_mmproj(base_name, mmproj_candidates),
                    is_complete=True,
                    missing_parts=(),
                )
            )

        for _bkey, sparts in shard_map.items():
            sparts.sort(key=lambda t: (t[0], t[3].name.lower()))
            expected_total = max(1, max(t[1] for t in sparts))
            present_parts: set[int] = set()
            valid_shards: list[tuple[int, str, Path, int]] = []
            for part_idx, _total_idx, base_raw, sp in sparts:
                if part_idx < 1 or part_idx > expected_total:
                    continue
                try:
                    st_size = sp.stat().st_size
                except OSError:
                    continue
                if part_idx not in present_parts:
                    present_parts.add(part_idx)
                    valid_shards.append((part_idx, base_raw, sp, st_size))

            if not valid_shards:
                continue

            missing = tuple(
                idx for idx in range(1, expected_total + 1) if idx not in present_parts
            )
            is_complete = len(missing) == 0 and len(valid_shards) == expected_total
            if not is_complete and not include_incomplete:
                continue

            primary_path = valid_shards[0][2]
            base_name = valid_shards[0][1]
            shard_paths = [item[2] for item in valid_shards]
            total_bytes = sum(item[3] for item in valid_shards)
            bundles.append(
                GGUFBundle(
                    base_name=base_name,
                    primary_path=primary_path,
                    shard_paths=shard_paths,
                    shard_count=max(len(shard_paths), expected_total),
                    total_bytes=total_bytes,
                    mmproj_path=_select_companion_mmproj(base_name, mmproj_candidates),
                    is_complete=is_complete,
                    missing_parts=missing,
                )
            )

    return bundles


def resolve_gguf_bundle_for_load(
    model_path: Path,
    mmproj_path: Path | None = None,
    *,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> tuple[bool, str, int, list[Path]]:
    """Validates a GGUF model (plus sibling shards and optional mmproj) and computes total load bytes.

    Rejects symlinks/reparse points on the target model, every sibling shard, and any active
    ``mmproj`` file, and fails closed if a split GGUF bundle is missing any shard.
    """
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    target_gguf = Path(model_path)

    if (
        not target_gguf.is_file()
        or target_gguf.is_symlink()
        or sym_check(str(target_gguf))
    ):
        return False, "Invalid or symlinked GGUF model path rejected.", 0, []

    mmproj_bytes = 0
    if mmproj_path is not None:
        target_mmproj = Path(mmproj_path)
        if (
            not target_mmproj.is_file()
            or target_mmproj.is_symlink()
            or sym_check(str(target_mmproj))
        ):
            return (
                False,
                "Invalid or symlinked mmproj projector path rejected.",
                0,
                [],
            )
        try:
            mmproj_bytes = target_mmproj.stat().st_size
        except OSError as exc:
            return False, f"Failed to stat mmproj projector file: {exc}", 0, []

    m_shard = GGUF_SHARD_RE.match(target_gguf.name)
    if not m_shard:
        try:
            total_bytes = target_gguf.stat().st_size + mmproj_bytes
        except OSError as exc:
            return False, f"Failed to stat GGUF model file: {exc}", 0, []
        return True, "", total_bytes, [target_gguf]

    base_name = m_shard.group("base")
    base_low = base_name.lower()
    expected_total = int(m_shard.group("total"))
    if expected_total < 1:
        return (
            False,
            f"Invalid split GGUF shard total in '{target_gguf.name}'.",
            0,
            [],
        )

    parent_dir = target_gguf.parent
    if not parent_dir.is_dir() or parent_dir.is_symlink() or sym_check(str(parent_dir)):
        return False, "Invalid or symlinked GGUF parent directory rejected.", 0, []

    matched_parts: dict[int, tuple[Path, int]] = {}
    try:
        with os.scandir(parent_dir) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
    except OSError as exc:
        return False, f"Failed to scan GGUF shard directory: {exc}", 0, []

    for entry in entries:
        if not entry.name.lower().endswith(".gguf"):
            continue
        m_sib = GGUF_SHARD_RE.match(entry.name)
        if not m_sib or m_sib.group("base").lower() != base_low:
            continue
        sib_path = Path(entry.path)
        if sib_path.is_symlink() or sym_check(str(sib_path)):
            return (
                False,
                f"Invalid or symlinked GGUF shard path rejected: {entry.name}",
                0,
                [],
            )
        if not entry.is_file(follow_symlinks=False):
            continue
        sib_part = int(m_sib.group("part"))
        sib_total = int(m_sib.group("total"))
        if sib_total > expected_total:
            expected_total = sib_total
        if sib_part < 1 or sib_part > expected_total:
            continue
        try:
            sib_size = sib_path.stat().st_size
        except OSError as exc:
            return (
                False,
                f"Failed to stat GGUF shard '{entry.name}': {exc}",
                0,
                [],
            )
        matched_parts.setdefault(sib_part, (sib_path, sib_size))

    missing = [idx for idx in range(1, expected_total + 1) if idx not in matched_parts]
    if missing:
        missing_str = ", ".join(str(idx) for idx in missing)
        return (
            False,
            f"Incomplete split GGUF bundle '{base_name}': missing shard(s) {missing_str} of {expected_total}.",
            0,
            [],
        )

    ordered_shards = [matched_parts[idx][0] for idx in range(1, expected_total + 1)]
    total_bytes = (
        sum(matched_parts[idx][1] for idx in range(1, expected_total + 1))
        + mmproj_bytes
    )
    return True, "", total_bytes, ordered_shards


class SidecarRuntimeManager:
    """Manages local llama.cpp (Ternary Bonsai 2.5 + GGUF) and stable-diffusion.cpp processes & models."""

    def __init__(
        self,
        llama_endpoint: str = LLAMA_SIDECAR_ENDPOINT,
        storage_root: str | Path | None = None,
        extra_roots: list[str | Path] | None = None,
        external_gguf_roots: list[str | Path] | None = None,
    ) -> None:
        self.llama_endpoint = _validate_loopback_url(llama_endpoint)
        self.storage_root = Path(str(storage_root)) if storage_root else None
        self.extra_roots: list[Path] = [
            Path(str(r)) for r in (extra_roots or []) if str(r or "").strip()
        ]
        self.external_gguf_roots: list[Path] = [
            Path(str(r)) for r in (external_gguf_roots or []) if str(r or "").strip()
        ]
        self._llama_lock = threading.RLock()
        self._llama_startup_lock = threading.Lock()
        self._stop_generation: int = 0
        self._llama_proc: subprocess.Popen | None = None
        self._loaded_model_path: Path | None = None
        self._loaded_mmproj_path: Path | None = None
        self._loaded_draft_model_path: Path | None = None
        self._loaded_draft_params: tuple[int | None, float | None] = (None, None)
        self._active_requests: int = 0
        self._starting_count: int = 0
        self._last_llama_used_ts: float = 0.0
        self._idle_reaper_started: bool = False
        self._loaded_model_name: str | None = None

    @staticmethod
    def _canonical_model_path(path: Path | str) -> Path:
        p = Path(str(path))
        try:
            return p.resolve(strict=False)
        except Exception:
            return Path(os.path.abspath(str(p)))

    @contextlib.contextmanager
    def _active_llama_request(self):
        with self._llama_lock:
            self._active_requests += 1
            self._last_llama_used_ts = time.time()
        try:
            yield
        finally:
            with self._llama_lock:
                self._active_requests = max(0, self._active_requests - 1)
                self._last_llama_used_ts = time.time()

    def _resolve_idle_timeout_sec(self, idle_timeout_sec: float | None = None) -> float:
        if idle_timeout_sec is not None:
            return float(idle_timeout_sec)
        model_name = self._loaded_model_name
        if not model_name and self._loaded_model_path is not None:
            model_name = self._loaded_model_path.name
        try:
            try:
                from research import config as _cfg_mod
            except ModuleNotFoundError:
                import config as _cfg_mod
            return float(_cfg_mod.get_effective_idle_ttl_seconds(model_name))
        except Exception:
            return 300.0

    def _reap_idle_llama_once(self, idle_timeout_sec: float | None = None) -> bool:
        proc_to_stop: subprocess.Popen | None = None
        with self._llama_lock:
            effective_timeout = self._resolve_idle_timeout_sec(idle_timeout_sec)
            if effective_timeout <= 0.0:
                return False
            proc = self._llama_proc
            if (
                proc is not None
                and proc.poll() is None
                and self._active_requests == 0
                and self._starting_count == 0
                and self._last_llama_used_ts > 0.0
                and (time.time() - self._last_llama_used_ts) > effective_timeout
            ):
                self._stop_generation += 1
                proc_to_stop = proc
                self._llama_proc = None
                self._loaded_model_path = None
                self._loaded_model_name = None
                self._loaded_mmproj_path = None
                self._loaded_draft_model_path = None
                self._loaded_draft_params = (None, None)
            else:
                return False
        self._terminate_llama_proc(proc_to_stop)
        return True

    def _start_idle_reaper(self, idle_timeout_sec: float | None = None) -> None:
        with self._llama_lock:
            if self._idle_reaper_started:
                return
            self._idle_reaper_started = True

        def _reap_loop() -> None:
            while True:
                time.sleep(30.0)
                try:
                    self._reap_idle_llama_once(idle_timeout_sec)
                except Exception:
                    pass

        threading.Thread(
            target=_reap_loop, name="pai_llama_idle_reaper", daemon=True
        ).start()

    @staticmethod
    def _loopback_http_get(
        base: str, path: str, timeout: float, max_bytes: int = 512 * 1024
    ) -> tuple[int, bytes]:
        parsed = urllib.parse.urlparse(base)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        prefix = parsed.path.rstrip("/")
        req_path = f"{prefix}{path}"
        conn_cls = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(host, port, timeout=max(0.05, float(timeout)))
        try:
            conn.request("GET", req_path, headers={"User-Agent": "PAI-Sidecar/1.0"})
            resp = conn.getresponse()
            body = resp.read(max_bytes) if max_bytes > 0 else b""
            return int(resp.status), body
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def is_llama_server_running(self, timeout: float = 0.8) -> bool:
        try:
            base = _validate_loopback_url(self.llama_endpoint)
            status, _ = self._loopback_http_get(
                base, "/health", timeout, max_bytes=4096
            )
            return status == 200
        except Exception:
            return False

    def _fetch_llama_health(self, base: str, timeout: float) -> bool:
        try:
            status, _ = self._loopback_http_get(
                base, "/health", timeout, max_bytes=4096
            )
            return status == 200
        except Exception:
            return False

    def _fetch_llama_slots(self, base: str, timeout: float) -> list[Any]:
        try:
            status, body = self._loopback_http_get(
                base, "/slots", timeout, max_bytes=512 * 1024
            )
            if status != 200:
                return []
            raw = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(raw, list):
                return raw[:16]
        except Exception:
            return []
        return []

    def _fetch_llama_metrics(self, base: str, timeout: float) -> dict[str, float]:
        try:
            status, body = self._loopback_http_get(
                base, "/metrics", timeout, max_bytes=256 * 1024
            )
            if status != 200:
                return {}
            txt = body.decode("utf-8", errors="replace")
            excerpt: dict[str, float] = {}
            for line in txt.splitlines():
                if not line or line.startswith("#"):
                    continue
                for key in (
                    "llamacpp:kv_cache_usage_ratio",
                    "llamacpp:tokens_predicted_seconds_total",
                    "llamacpp:requests_processing",
                ):
                    if line.startswith(key):
                        parts = line.split()
                        if len(parts) >= 2:
                            try:
                                excerpt[key] = float(parts[-1])
                            except ValueError:
                                pass
            return excerpt
        except Exception:
            return {}

    def get_llama_runtime_telemetry(self, timeout: float = 0.8) -> dict[str, Any]:
        """Polls loopback llama-server `/slots` and `/metrics` in parallel within a shared timeout."""
        out: dict[str, Any] = {"running": False, "slots": [], "metrics_excerpt": {}}
        budget = max(0.05, float(timeout))
        deadline = time.monotonic() + budget
        base = _validate_loopback_url(self.llama_endpoint)
        with self._llama_lock:
            proc = self._llama_proc
        managed_alive = proc is not None and proc.poll() is None

        if managed_alive:
            executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=3, thread_name_prefix="pai_sidecar_probe"
            )
            try:
                fut_health = executor.submit(self._fetch_llama_health, base, budget)
                fut_slots = executor.submit(self._fetch_llama_slots, base, budget)
                fut_metrics = executor.submit(self._fetch_llama_metrics, base, budget)
                remaining = max(0.0, deadline - time.monotonic())
                concurrent.futures.wait(
                    (fut_health, fut_slots, fut_metrics), timeout=remaining
                )
                healthy = False
                if fut_health.done() and not fut_health.cancelled():
                    try:
                        healthy = bool(fut_health.result())
                    except Exception:
                        healthy = False
                if not healthy:
                    return out
                out["running"] = True
                if fut_slots.done() and not fut_slots.cancelled():
                    try:
                        slots_val = fut_slots.result()
                        if isinstance(slots_val, list):
                            out["slots"] = slots_val
                    except Exception:
                        out["slots"] = []
                if fut_metrics.done() and not fut_metrics.cancelled():
                    try:
                        metrics_val = fut_metrics.result()
                        if isinstance(metrics_val, dict):
                            out["metrics_excerpt"] = metrics_val
                    except Exception:
                        out["metrics_excerpt"] = {}
                return out
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        if not self.is_llama_server_running(timeout=budget):
            return out
        out["running"] = True
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return out
        rem_timeout = max(0.05, remaining)
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="pai_sidecar_probe"
        )
        try:
            fut_slots = executor.submit(self._fetch_llama_slots, base, rem_timeout)
            fut_metrics = executor.submit(self._fetch_llama_metrics, base, rem_timeout)
            concurrent.futures.wait(
                (fut_slots, fut_metrics),
                timeout=max(0.0, deadline - time.monotonic()),
            )
            if fut_slots.done() and not fut_slots.cancelled():
                try:
                    slots_val = fut_slots.result()
                    if isinstance(slots_val, list):
                        out["slots"] = slots_val
                except Exception:
                    out["slots"] = []
            if fut_metrics.done() and not fut_metrics.cancelled():
                try:
                    metrics_val = fut_metrics.result()
                    if isinstance(metrics_val, dict):
                        out["metrics_excerpt"] = metrics_val
                except Exception:
                    out["metrics_excerpt"] = {}
            return out
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _terminate_llama_proc(proc: subprocess.Popen | None) -> None:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop_llama_server(self) -> None:
        with self._llama_lock:
            self._stop_generation += 1
            proc = self._llama_proc
            self._llama_proc = None
            self._loaded_model_path = None
            self._loaded_model_name = None
            self._loaded_mmproj_path = None
            self._loaded_draft_model_path = None
            self._loaded_draft_params = (None, None)
        self._terminate_llama_proc(proc)

    def _gguf_search_dirs(self) -> list[Path]:
        dirs = [get_gguf_models_dir(self.storage_root)]
        for extra in self.extra_roots:
            cand = get_gguf_models_dir(extra)
            if cand not in dirs and cand.is_dir():
                dirs.append(cand)
        fallback = _get_pai_home() / "models" / "gguf"
        if fallback not in dirs and fallback.is_dir():
            dirs.append(fallback)
        for ext_root in self.external_gguf_roots:
            if not ext_root.is_dir() or ingest._is_symlink_or_reparse(str(ext_root)):
                continue
            if ext_root not in dirs:
                dirs.append(ext_root)
        return dirs

    def _image_search_dirs(self) -> list[Path]:
        dirs = [get_image_models_dir(self.storage_root)]
        for extra in self.extra_roots:
            cand = get_image_models_dir(extra)
            if cand not in dirs and cand.is_dir():
                dirs.append(cand)
        fallback = _get_pai_home() / "models" / "image"
        if fallback not in dirs and fallback.is_dir():
            dirs.append(fallback)
        return dirs

    def list_installed_gguf_models(self) -> list[dict[str, Any]]:
        """Scans configured model storage, ~/.pai/models/gguf, and external GGUF roots for GGUF weights."""
        out: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        seen_paths: set[str] = set()
        meta_by_file = {m["filename"].lower(): m for m in BONSAI_MODEL_CATALOG}
        ext_norm_set: set[str] = set()
        for ext_r in self.external_gguf_roots:
            try:
                if ext_r.is_dir() and not ingest._is_symlink_or_reparse(str(ext_r)):
                    ext_norm_set.add(os.path.normcase(str(ext_r.resolve())))
            except OSError:
                continue

        managed_dirs: list[Path] = []
        external_dirs: list[Path] = []
        for gdir in self._gguf_search_dirs():
            if not gdir.is_dir() or ingest._is_symlink_or_reparse(str(gdir)):
                continue
            try:
                is_external = os.path.normcase(str(gdir.resolve())) in ext_norm_set
            except OSError:
                is_external = False
            if is_external:
                external_dirs.append(gdir)
            else:
                managed_dirs.append(gdir)

        def _canonical_path_key(path_val: Path | str) -> str:
            return os.path.normcase(str(self._canonical_model_path(path_val)))

        def _scan_dir_list(dir_list: list[Path], *, is_external: bool) -> None:
            max_depth = 3 if is_external else 1
            for gdir in dir_list:
                gguf_files = _iter_safe_gguf_files(gdir, max_depth=max_depth)
                for bundle in group_gguf_bundles(gguf_files):
                    f = bundle.primary_path
                    if ingest._is_symlink_or_reparse(str(f)):
                        continue
                    gguf_meta = model_resource_manager.inspect_gguf_metadata(f)
                    if is_external and not gguf_meta.get("valid"):
                        continue
                    meta = (
                        meta_by_file.get(f.name.lower())
                        if (not is_external and bundle.shard_count == 1)
                        else None
                    )
                    name = meta["name"] if meta else bundle.base_name
                    norm_name = _normalize_gguf_base_name(name)
                    norm_base = _normalize_gguf_base_name(bundle.base_name)
                    path_key = _canonical_path_key(f)
                    if (
                        path_key in seen_paths
                        or norm_name in seen_names
                        or norm_base in seen_names
                    ):
                        continue
                    seen_paths.add(path_key)
                    seen_names.add(norm_name)
                    seen_names.add(norm_base)

                    raw_bytes = bundle.total_bytes
                    size_gb = round(raw_bytes / (1024**3), 2)
                    file_size_gb = (
                        float(gguf_meta["file_size_gb"])
                        if (bundle.shard_count == 1 and gguf_meta.get("valid"))
                        else round(raw_bytes / (1024**3), 3)
                    )
                    entry: dict[str, Any] = {
                        "name": name,
                        "path": str(f),
                        "size_bytes": raw_bytes,
                        "size_gb": size_gb,
                        "file_size_gb": file_size_gb,
                        "shard_count": bundle.shard_count,
                        "shard_paths": [str(sp) for sp in bundle.shard_paths],
                        "runtime": meta.get("runtime", "llama.cpp")
                        if meta
                        else "llama.cpp",
                        "model_type": "text",
                        "quantization": parse_gguf_quantization(f.name),
                        "is_external": is_external,
                        "external": is_external,
                        "source_root": str(gdir),
                        "mmproj_path": bundle.mmproj_path,
                        "category": (
                            meta.get(
                                "category", "Coding & Agentic Reasoning (Ternary 27B)"
                            )
                            if meta
                            else (
                                "Imported Local GGUF"
                                if is_external
                                else "Local GGUF Model"
                            )
                        ),
                    }
                    if gguf_meta.get("valid"):
                        entry["arch"] = str(gguf_meta.get("arch") or "llama")
                        entry["native_ctx"] = int(gguf_meta.get("native_ctx") or 8192)
                        entry["gguf_name"] = str(
                            gguf_meta.get("name") or bundle.base_name
                        )
                    out.append(entry)

        _scan_dir_list(managed_dirs, is_external=False)

        # Merge externally indexed GGUF models from ~/.pai/gguf_index.json before raw external scan
        try:
            if __package__:
                from . import model_hub
            else:
                import model_hub  # type: ignore[no-redef]
            for im in model_hub.LocalGGUFIndexer().list_indexed_models(
                include_fit=False
            ):
                iname = str(im.get("name") or "").strip()
                ipath = str(im.get("path") or "").strip()
                if not iname or not ipath or not Path(ipath).is_file():
                    continue
                if ingest._is_symlink_or_reparse(ipath):
                    continue
                path_key = _canonical_path_key(ipath)
                norm_name = _normalize_gguf_base_name(iname)
                if path_key in seen_paths or norm_name in seen_names:
                    continue
                seen_paths.add(path_key)
                seen_names.add(norm_name)
                raw_mmproj = str(im.get("mmproj_path") or "").strip()
                if raw_mmproj and (
                    not Path(raw_mmproj).is_file()
                    or Path(raw_mmproj).is_symlink()
                    or ingest._is_symlink_or_reparse(raw_mmproj)
                ):
                    raw_mmproj = ""
                im_size_bytes = int(im.get("size_bytes") or 0)
                im_size_gb = float(im.get("size_gb") or 0.0)
                if im_size_bytes <= 0 and im_size_gb > 0.0:
                    im_size_bytes = int(round(im_size_gb * (1024**3)))
                out.append(
                    {
                        "name": iname,
                        "path": ipath,
                        "size_bytes": im_size_bytes,
                        "size_gb": round(im_size_gb, 2),
                        "file_size_gb": im_size_gb,
                        "shard_count": int(im.get("shard_count") or 1),
                        "shard_paths": list(im.get("shard_paths") or [ipath]),
                        "runtime": str(
                            im.get("preferred_runtime")
                            or im.get("runtime")
                            or "llama.cpp"
                        ),
                        "model_type": "text",
                        "category": f"Local GGUF ({im.get('quantization') or 'GGUF'})",
                        "quantization": im.get("quantization") or "GGUF",
                        "arch": str(im.get("arch") or "llama"),
                        "native_ctx": int(im.get("native_ctx") or 8192),
                        "gguf_name": str(im.get("gguf_name") or iname),
                        "mmproj_path": raw_mmproj,
                        "watch_folder": str(im.get("watch_folder") or ""),
                        "source_root": str(im.get("watch_folder") or ""),
                        "is_external": True,
                        "external": True,
                    }
                )
        except Exception as _exc:
            _log.debug("Skipping LocalGGUFIndexer merge: %s", _exc)

        _scan_dir_list(external_dirs, is_external=True)
        return out

    def list_installed_local_image_models(self) -> list[dict[str, Any]]:
        """Scans configured storage & ~/.pai/models/image for diffusion checkpoints."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        meta_by_file = {m["filename"].lower(): m for m in LOCAL_IMAGE_MODEL_CATALOG}
        aux_files = {
            "ae.safetensors",
            "clip_l.safetensors",
            "t5xxl_fp8_e4m3fn.safetensors",
            "t5xxl_fp16.safetensors",
        }
        for idir in self._image_search_dirs():
            if not idir.is_dir():
                continue
            for f in sorted(idir.iterdir()):
                if not f.is_file() or ingest._is_symlink_or_reparse(str(f)):
                    continue
                if f.name.lower() in aux_files or f.suffix.lower() not in (
                    ".gguf",
                    ".safetensors",
                    ".ckpt",
                ):
                    continue
                meta = meta_by_file.get(f.name.lower())
                name = meta["name"] if meta else f.stem.lower()
                if name in seen:
                    continue
                seen.add(name)
                size_gb = round(f.stat().st_size / (1024**3), 2)
                out.append(
                    {
                        "name": name,
                        "tag": name,
                        "path": str(f),
                        "size_gb": meta.get("size_gb", size_gb) if meta else size_gb,
                        "runtime": "stable-diffusion.cpp",
                        "model_type": "image",
                        "category": meta.get("category", "Image Synthesis (Local)")
                        if meta
                        else "Image Synthesis (Local)",
                    }
                )
        return out

    def _resolve_configured_draft_model(
        self,
        target_gguf: Path | None,
        explicit_draft_path: Path | None = None,
    ) -> tuple[bool, str, Path | None, float | None, int | None, float | None]:
        """Resolves speculative decoding draft GGUF path and tuning params for target_gguf."""
        if target_gguf is None and explicit_draft_path is None:
            return True, "", None, None, None, None

        saved_ovr: dict[str, Any] = {}
        if target_gguf is not None:
            try:
                import importlib

                try:
                    _cfg_mod: Any = importlib.import_module("research.config")
                except ModuleNotFoundError:
                    _cfg_mod = importlib.import_module("config")
                saved_ovr = _cfg_mod.get_model_load_config(target_gguf.name) or {}
                if not saved_ovr:
                    saved_ovr = _cfg_mod.get_model_load_config(target_gguf.stem) or {}
            except Exception:
                saved_ovr = {}

        draft_path: Path | None = explicit_draft_path
        draft_name_raw = str(saved_ovr.get("draft_model") or "").strip()
        if draft_path is None and not draft_name_raw:
            return True, "", None, None, None, None

        if draft_path is None:
            if (
                ".." in draft_name_raw
                or "/" in draft_name_raw
                or "\\" in draft_name_raw
                or any(ord(ch) < 32 for ch in draft_name_raw)
            ):
                return (
                    False,
                    "Invalid draft model name: path traversal rejected.",
                    None,
                    None,
                    None,
                    None,
                )
            draft_low = draft_name_raw.lower()
            draft_stem = draft_low[:-5] if draft_low.endswith(".gguf") else draft_low
            for entry in self.list_installed_gguf_models():
                e_name = str(entry.get("name") or "").strip().lower()
                e_stem = e_name[:-5] if e_name.endswith(".gguf") else e_name
                if e_name == draft_low or e_stem == draft_stem:
                    cand = Path(str(entry.get("path") or ""))
                    if cand.exists() or cand.is_symlink():
                        draft_path = cand
                        break
            if draft_path is None and target_gguf is not None:
                sibling = target_gguf.parent / draft_name_raw
                if sibling.exists() or sibling.is_symlink():
                    draft_path = sibling
            if draft_path is None:
                return (
                    False,
                    f"Configured draft model '{draft_name_raw}' was not found locally.",
                    None,
                    None,
                    None,
                    None,
                )

        if draft_path.is_symlink() or ingest._is_symlink_or_reparse(str(draft_path)):
            return (
                False,
                "Symlinked draft model path rejected (T52).",
                None,
                None,
                None,
                None,
            )
        if not draft_path.is_file():
            return (
                False,
                f"Configured draft model '{draft_path.name}' is not a regular GGUF file.",
                None,
                None,
                None,
                None,
            )

        if target_gguf is not None and target_gguf.is_file():
            ok_compat, compat_msg = (
                model_resource_manager.check_draft_gguf_compatibility(
                    target_gguf, draft_path
                )
            )
            if not ok_compat:
                return False, compat_msg, None, None, None, None

        try:
            draft_size_gb = max(0.05, draft_path.stat().st_size / (1024**3))
        except OSError:
            draft_size_gb = 0.5

        raw_dmax = saved_ovr.get("draft_max_tokens")
        draft_max_tokens = (
            max(1, min(64, int(raw_dmax)))
            if isinstance(raw_dmax, int) and not isinstance(raw_dmax, bool)
            else model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS
        )
        raw_pmin = saved_ovr.get("draft_p_min")
        draft_p_min = (
            round(max(0.0, min(1.0, float(raw_pmin))), 4)
            if isinstance(raw_pmin, (int, float)) and not isinstance(raw_pmin, bool)
            else model_resource_manager.DEFAULT_DRAFT_P_MIN
        )
        return True, "", draft_path, draft_size_gb, draft_max_tokens, draft_p_min

    def ensure_llama_server(
        self,
        model_path: Path | None = None,
        timeout: float = 45.0,
        mmproj_path: Path | None = None,
        force_restart: bool = False,
        draft_model_path: Path | None = None,
    ) -> tuple[bool, str]:
        """Ensures local llama-server is running on loopback after Gate 3 admission check."""
        parsed = urllib.parse.urlsplit(self.llama_endpoint)
        port = str(parsed.port or 11435)
        canonical_target = (
            self._canonical_model_path(model_path) if model_path is not None else None
        )
        canonical_mmproj = (
            self._canonical_model_path(mmproj_path) if mmproj_path is not None else None
        )
        (
            ok_draft_pre,
            draft_err_pre,
            resolved_draft_pre,
            resolved_draft_size_pre,
            resolved_draft_max_pre,
            resolved_draft_pmin_pre,
        ) = self._resolve_configured_draft_model(
            Path(model_path) if model_path is not None else None,
            explicit_draft_path=Path(draft_model_path)
            if draft_model_path is not None
            else None,
        )
        if not ok_draft_pre:
            return False, draft_err_pre
        canonical_draft = (
            self._canonical_model_path(resolved_draft_pre)
            if resolved_draft_pre is not None
            else None
        )
        desired_draft_params: tuple[int | None, float | None] = (
            (resolved_draft_max_pre, resolved_draft_pmin_pre)
            if resolved_draft_pre is not None
            else (None, None)
        )

        need_force_stop = False
        with self._llama_lock:
            self._starting_count += 1
            if force_restart and self._llama_proc is not None:
                need_force_stop = True
        try:
            if need_force_stop:
                self.stop_llama_server()
            # 1. Check if server is already running & healthy
            if not force_restart and self.is_llama_server_running(timeout=0.8):
                need_switch_stop = False
                with self._llama_lock:
                    if (
                        self._llama_proc is not None
                        and self._llama_proc.poll() is not None
                    ):
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                    if canonical_target is None:
                        self._last_llama_used_ts = time.time()
                        return (
                            True,
                            f"llama.cpp sidecar already running on 127.0.0.1:{port}.",
                        )
                    if (
                        self._loaded_model_path == canonical_target
                        and self._loaded_mmproj_path == canonical_mmproj
                        and self._loaded_draft_model_path == canonical_draft
                        and self._loaded_draft_params == desired_draft_params
                    ):
                        self._last_llama_used_ts = time.time()
                        return (
                            True,
                            f"llama.cpp sidecar already running on 127.0.0.1:{port}.",
                        )
                    if self._loaded_model_path is None and self._llama_proc is None:
                        # Re-verify under lock so a concurrent model-switch stop is not misread as external
                        if self.is_llama_server_running(timeout=0.4):
                            return (
                                False,
                                f"External llama-server already running on 127.0.0.1:{port} "
                                f"with an unknown loaded model; stop it before loading '{Path(model_path).name if model_path is not None else 'model'}'.",
                            )
                    else:
                        # Managed server has a different (or unknown) loaded model -> stop before switching
                        need_switch_stop = True
                if need_switch_stop:
                    self.stop_llama_server()

            # 2. If a previously spawned server is still warming up, wait for it instead of double-spawning
            warming_proc: subprocess.Popen | None = None
            need_warming_stop = False
            with self._llama_lock:
                proc = self._llama_proc
                if proc is not None and proc.poll() is None:
                    if (
                        canonical_target is not None
                        and self._loaded_model_path is not None
                        and (
                            self._loaded_model_path != canonical_target
                            or self._loaded_mmproj_path != canonical_mmproj
                            or self._loaded_draft_model_path != canonical_draft
                            or self._loaded_draft_params != desired_draft_params
                        )
                    ):
                        need_warming_stop = True
                    else:
                        warming_proc = proc
                elif proc is not None:
                    self._llama_proc = None
                    self._loaded_model_path = None
                    self._loaded_model_name = None
                    self._loaded_mmproj_path = None
                    self._loaded_draft_model_path = None
                    self._loaded_draft_params = (None, None)
            if need_warming_stop:
                self.stop_llama_server()

            if warming_proc is not None:
                deadline = time.time() + max(5.0, timeout)
                while time.time() < deadline:
                    if self.is_llama_server_running(timeout=0.6):
                        with self._llama_lock:
                            if self._llama_proc is not warming_proc:
                                return False, "llama-server was stopped during startup."
                            self._last_llama_used_ts = time.time()
                        return True, f"Started llama-server on 127.0.0.1:{port}."
                    with self._llama_lock:
                        if self._llama_proc is not warming_proc:
                            return False, "llama-server was stopped during startup."
                        if warming_proc.poll() is not None:
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)
                            break
                    time.sleep(0.5)
                else:
                    timed_out_warming = False
                    with self._llama_lock:
                        if self._llama_proc is warming_proc:
                            timed_out_warming = True
                        else:
                            return False, "llama-server was stopped during startup."
                    if timed_out_warming:
                        self.stop_llama_server()

            # 3. Serialize startup under _llama_startup_lock while keeping _llama_lock
            # strictly for short in-memory state reads/writes (lock order: _llama_startup_lock -> _llama_lock).
            with self._llama_startup_lock:
                existing_proc: subprocess.Popen | None = None
                mismatch_proc: subprocess.Popen | None = None
                with self._llama_lock:
                    if self._llama_proc is not None and self._llama_proc.poll() is None:
                        if canonical_target is None or (
                            self._loaded_model_path == canonical_target
                            and self._loaded_mmproj_path == canonical_mmproj
                            and self._loaded_draft_model_path == canonical_draft
                            and self._loaded_draft_params == desired_draft_params
                        ):
                            existing_proc = self._llama_proc
                        else:
                            self._stop_generation += 1
                            mismatch_proc = self._llama_proc
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)
                    elif self._llama_proc is not None:
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                    start_gen = self._stop_generation

                if mismatch_proc is not None:
                    self._terminate_llama_proc(mismatch_proc)

                if existing_proc is None:
                    target_gguf = Path(model_path) if model_path is not None else None
                    target_mmproj = Path(mmproj_path) if mmproj_path else None
                    if target_gguf is None:
                        installed = self.list_installed_gguf_models()
                        if not installed:
                            return False, "No GGUF model installed."
                        target_gguf = Path(installed[0]["path"])
                        if target_mmproj is None and installed[0].get("mmproj_path"):
                            target_mmproj = Path(str(installed[0]["mmproj_path"]))
                    canonical_target = self._canonical_model_path(target_gguf)
                    canonical_mmproj = (
                        self._canonical_model_path(target_mmproj)
                        if target_mmproj is not None
                        else None
                    )
                    target_draft = resolved_draft_pre
                    draft_size_gb = resolved_draft_size_pre
                    draft_max_tokens = resolved_draft_max_pre
                    draft_p_min = resolved_draft_pmin_pre
                    if model_path is None:
                        (
                            ok_draft_post,
                            draft_err_post,
                            target_draft,
                            draft_size_gb,
                            draft_max_tokens,
                            draft_p_min,
                        ) = self._resolve_configured_draft_model(
                            target_gguf,
                            explicit_draft_path=Path(draft_model_path)
                            if draft_model_path is not None
                            else None,
                        )
                        if not ok_draft_post:
                            return False, draft_err_post
                        canonical_draft = (
                            self._canonical_model_path(target_draft)
                            if target_draft is not None
                            else None
                        )
                        desired_draft_params = (
                            (draft_max_tokens, draft_p_min)
                            if target_draft is not None
                            else (None, None)
                        )

                    is_ternary = "ptq1" in target_gguf.name.lower()
                    bin_path = find_llama_server_binary(ternary_fork=is_ternary)
                    if bin_path is None:
                        return False, (
                            f"llama-server executable not found for {'PrismML ternary' if is_ternary else 'llama.cpp'}. "
                            "Install a GGUF model from Model Manager to auto-provision llama-server."
                        )

                    ok_bundle, bundle_err, bundle_bytes, _bundle_shards = (
                        resolve_gguf_bundle_for_load(target_gguf, target_mmproj)
                    )
                    if not ok_bundle:
                        return False, bundle_err

                    size_gb = max(1.0, bundle_bytes / (1024**3))
                    # Pre-inference memory reclaim: evict idle Ollama models & trim buffers before checking admission
                    try:
                        try:
                            from research import memory_optimizer
                        except ModuleNotFoundError:
                            import memory_optimizer
                        memory_optimizer.prepare_memory_for_engine(
                            "llama.cpp",
                            sidecar_mgr=self,
                            target_model=target_gguf.name,
                        )
                    except Exception:
                        pass

                    adm = check_runtime_admission(
                        target_gguf.name,
                        size_gb,
                        gguf_path=target_gguf,
                        draft_model_name=target_draft.name
                        if target_draft is not None
                        else None,
                        draft_size_gb=draft_size_gb,
                        draft_gguf_path=target_draft,
                    )
                    if not adm["allowed"]:
                        return False, adm["reason"]

                    with self._llama_lock:
                        if self._stop_generation != start_gen:
                            return False, "llama-server was stopped during startup."
                        if (
                            self._llama_proc is not None
                            and self._llama_proc.poll() is None
                        ):
                            if (
                                self._loaded_model_path == canonical_target
                                and self._loaded_mmproj_path == canonical_mmproj
                                and self._loaded_draft_model_path == canonical_draft
                                and self._loaded_draft_params == desired_draft_params
                            ):
                                existing_proc = self._llama_proc
                        elif self._llama_proc is not None:
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)

                if existing_proc is None:
                    kv_dtype = str(adm.get("kv_dtype") or "q8_0")
                    kv_cache_k = str(adm.get("kv_cache_k") or kv_dtype)
                    kv_cache_v = str(adm.get("kv_cache_v") or kv_dtype)
                    flash_attn_flag = (
                        "on" if adm.get("flash_attention", True) else "off"
                    )
                    phys_threads = int(
                        adm.get("n_threads")
                        or max(2, min(8, (os.cpu_count() or 4) // 2))
                    )
                    cmd = [
                        str(bin_path),
                        "-m",
                        str(target_gguf),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        port,
                        "--ctx-size",
                        str(adm["recommended_ctx_size"]),
                        "--min-p",
                        "0.0",
                        "-ngl",
                        str(adm["recommended_gpu_layers"]),
                        "--flash-attn",
                        flash_attn_flag,
                        "--cache-type-k",
                        kv_cache_k,
                        "--cache-type-v",
                        kv_cache_v,
                        "--threads",
                        str(phys_threads),
                        "--reasoning-budget",
                        "512",
                    ]
                    if target_mmproj is not None:
                        cmd.extend(["--mmproj", str(target_mmproj)])
                    if adm.get("kv_on_gpu") is False:
                        cmd.append("--no-kv-offload")
                    if adm.get("cache_ram_mb"):
                        cmd.extend(["--cache-ram", str(int(adm["cache_ram_mb"]))])
                    if adm.get("fit_target_mb"):
                        cmd.extend(["--fit-target", str(int(adm["fit_target_mb"]))])
                    if target_draft is not None:
                        eff_draft_max = (
                            draft_max_tokens
                            if draft_max_tokens is not None
                            else int(
                                adm.get(
                                    "draft_max_tokens",
                                    model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS,
                                )
                            )
                        )
                        eff_draft_pmin = (
                            draft_p_min
                            if draft_p_min is not None
                            else float(
                                adm.get(
                                    "draft_p_min",
                                    model_resource_manager.DEFAULT_DRAFT_P_MIN,
                                )
                            )
                        )
                        cmd.extend(
                            [
                                "--model-draft",
                                str(target_draft),
                                "--draft-max",
                                str(eff_draft_max),
                                "--draft-p-min",
                                f"{eff_draft_pmin:g}",
                            ]
                        )
                    try:
                        proc = subprocess.Popen(
                            cmd,
                            **no_window_kwargs(
                                {
                                    "stdin": subprocess.DEVNULL,
                                    "stdout": subprocess.DEVNULL,
                                    "stderr": subprocess.DEVNULL,
                                }
                            ),
                        )
                    except Exception as exc:
                        with self._llama_lock:
                            if self._stop_generation == start_gen:
                                self._llama_proc = None
                                self._loaded_model_path = None
                                self._loaded_model_name = None
                                self._loaded_mmproj_path = None
                                self._loaded_draft_model_path = None
                                self._loaded_draft_params = (None, None)
                        return False, f"Failed to launch llama-server: {exc}"

                    stopped_during_popen = False
                    with self._llama_lock:
                        if self._stop_generation != start_gen:
                            stopped_during_popen = True
                        else:
                            self._llama_proc = proc
                            self._loaded_model_path = canonical_target
                            self._loaded_model_name = target_gguf.name
                            self._loaded_mmproj_path = canonical_mmproj
                            self._loaded_draft_model_path = canonical_draft
                            self._loaded_draft_params = desired_draft_params
                            self._last_llama_used_ts = time.time()
                    if stopped_during_popen:
                        self._terminate_llama_proc(proc)
                        return False, "llama-server was stopped during startup."
                    self._start_idle_reaper()
                    ready_msg = (
                        f"Started llama-server on 127.0.0.1:{port} "
                        f"({adm['fit_mode']}, ngl={adm['recommended_gpu_layers']}, ctx={adm['recommended_ctx_size']})."
                    )
                else:
                    proc = existing_proc
                    ready_msg = f"Started llama-server on 127.0.0.1:{port}."

            # 4. Poll readiness without holding _llama_lock across sleeps/HTTP probes
            deadline = time.time() + max(5.0, timeout)
            while time.time() < deadline:
                if self.is_llama_server_running(timeout=0.6):
                    with self._llama_lock:
                        if self._llama_proc is not proc:
                            return False, "llama-server was stopped during startup."
                        self._last_llama_used_ts = time.time()
                    return True, ready_msg
                with self._llama_lock:
                    if self._llama_proc is not proc:
                        return False, "llama-server was stopped during startup."
                    if proc.poll() is not None:
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                        return (
                            False,
                            "llama-server exited during startup (check model compatibility / RAM).",
                        )
                time.sleep(0.5)
            timed_out_proc = False
            with self._llama_lock:
                if self._llama_proc is proc:
                    timed_out_proc = True
            if timed_out_proc:
                self.stop_llama_server()
            return False, "Timed out waiting for llama-server loopback readiness."
        finally:
            with self._llama_lock:
                self._starting_count = max(0, self._starting_count - 1)

    @staticmethod
    def _extract_first_choice(payload: Any) -> dict[str, Any]:
        """Safely extracts the first choice dict from an OpenAI-compatible payload."""
        if not isinstance(payload, dict):
            return {}
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return {}
        first = choices[0]
        return first if isinstance(first, dict) else {}

    @staticmethod
    def _clamp_prompt_for_ctx(prompt: str, max_chars: int = 9200) -> str:
        text = (prompt or "").strip()
        if len(text) <= max_chars:
            return text
        head = max_chars // 3
        tail = max_chars - head - 32
        return text[:head] + "\n...[context truncated for KV fit]...\n" + text[-tail:]

    @staticmethod
    def _normalize_reasoning_effort(raw: Any) -> str | None:
        if not isinstance(raw, str):
            return None
        val = raw.strip().lower()
        if val in ("", "auto"):
            return None
        if val in ("off", "none"):
            return "none"
        if val in ("low", "medium", "high"):
            return val
        return None

    @staticmethod
    def _is_unsupported_reasoning_error(status_code: int, err_body: str) -> bool:
        if status_code != 400:
            return False
        low = (err_body or "").lower()
        if not low:
            return False
        return any(
            tok in low
            for tok in (
                "reasoning_effort",
                "reasoning",
                "unknown field",
                "unrecognized",
                "unsupported",
                "unexpected",
                "additional properties",
                "invalid param",
            )
        )

    def query_llama_cpp(
        self,
        prompt: str,
        model_name: str = "ternary-bonsai-2.5-27b-q2_0",
        temperature: float = 0.3,
        max_tokens: int = 2400,
        min_p: float | None = None,
        timeout: float = 45.0,
        on_token: Any | None = None,
        on_reasoning: Any | None = None,
        abort_fn: Any | None = None,
        metrics_out: dict[str, Any] | None = None,
        model_path: Path | None = None,
        mmproj_path: Path | None = None,
        top_p: float | None = None,
        repeat_penalty: float | None = None,
        top_k: int | None = None,
        seed: int | None = None,
        stop: list[str] | None = None,
        reasoning_effort: str | None = None,
    ) -> tuple[bool, str]:
        """Queries loopback llama.cpp via SSE streaming with per-token stall tolerance & 503/500 resilience."""
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/chat/completions"
        ok_up, msg_up = self._ensure_llama_server_for_model(
            model_name,
            timeout=50.0,
            model_path=model_path,
            mmproj_path=mmproj_path,
        )
        if not ok_up:
            return False, msg_up

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        safe_max_tokens = 2400
        if (
            max_tokens is not None
            and not isinstance(max_tokens, bool)
            and not (isinstance(max_tokens, float) and not math.isfinite(max_tokens))
        ):
            try:
                m_val = int(max_tokens)
                if m_val > 0:
                    safe_max_tokens = max(1, min(m_val, 32768))
            except (TypeError, ValueError, OverflowError):
                safe_max_tokens = 2400

        safe_temp = 0.3
        if temperature is not None and not isinstance(temperature, bool):
            try:
                t_val = float(temperature)
                if math.isfinite(t_val):
                    safe_temp = round(max(0.0, min(2.0, t_val)), 4)
            except (TypeError, ValueError, OverflowError):
                safe_temp = 0.3

        safe_top_p: float | None = None
        if top_p is not None and not isinstance(top_p, bool):
            try:
                p_val = float(top_p)
                if math.isfinite(p_val) and p_val > 0.0:
                    safe_top_p = round(min(1.0, p_val), 4)
            except (TypeError, ValueError, OverflowError):
                safe_top_p = None

        safe_min_p: float | None = None
        if min_p is not None and not isinstance(min_p, bool):
            try:
                mp_val = float(min_p)
                if math.isfinite(mp_val):
                    safe_min_p = round(max(0.0, min(1.0, mp_val)), 4)
            except (TypeError, ValueError, OverflowError):
                safe_min_p = None

        safe_repeat_penalty: float | None = None
        if repeat_penalty is not None and not isinstance(repeat_penalty, bool):
            try:
                rp_val = float(repeat_penalty)
                if math.isfinite(rp_val):
                    safe_repeat_penalty = round(max(0.5, min(2.0, rp_val)), 4)
            except (TypeError, ValueError, OverflowError):
                safe_repeat_penalty = None

        safe_top_k: int | None = None
        if (
            top_k is not None
            and not isinstance(top_k, bool)
            and not (isinstance(top_k, float) and not math.isfinite(top_k))
        ):
            try:
                tk_val = int(top_k)
                if tk_val >= 1:
                    safe_top_k = min(tk_val, 1000)
            except (TypeError, ValueError, OverflowError):
                safe_top_k = None

        safe_seed: int | None = None
        if (
            seed is not None
            and not isinstance(seed, bool)
            and not (isinstance(seed, float) and not math.isfinite(seed))
        ):
            try:
                sd_val = int(seed)
                if -(2**63) <= sd_val <= (2**63 - 1):
                    safe_seed = sd_val
            except (TypeError, ValueError, OverflowError):
                safe_seed = None

        safe_stop: list[str] | None = None
        if isinstance(stop, (list, tuple)):
            cleaned_stops: list[str] = []
            for item in stop:
                if isinstance(item, str):
                    seq = item.strip()[:64]
                    if seq:
                        cleaned_stops.append(seq)
                        if len(cleaned_stops) >= 8:
                            break
            if cleaned_stops:
                safe_stop = cleaned_stops
        safe_reasoning_effort = self._normalize_reasoning_effort(reasoning_effort)
        stripped_reasoning_effort = False

        cur_prompt = self._clamp_prompt_for_ctx(prompt, max_chars=9200)
        trimmed_on_err = False
        per_token_timeout = 45.0
        if timeout is not None and not isinstance(timeout, bool):
            try:
                to_val = float(timeout)
                if math.isfinite(to_val):
                    per_token_timeout = max(20.0, min(to_val, 60.0))
            except (TypeError, ValueError, OverflowError):
                per_token_timeout = 45.0

        with self._active_llama_request():
            for attempt in range(4):
                if isinstance(metrics_out, dict):
                    metrics_out.clear()
                payload: dict[str, Any] = {
                    "model": model_name,
                    "messages": [{"role": "user", "content": cur_prompt}],
                    "temperature": safe_temp,
                    "max_tokens": safe_max_tokens,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                if safe_top_p is not None:
                    payload["top_p"] = safe_top_p
                if safe_min_p is not None:
                    payload["min_p"] = safe_min_p
                if safe_repeat_penalty is not None:
                    payload["repeat_penalty"] = safe_repeat_penalty
                if safe_top_k is not None:
                    payload["top_k"] = safe_top_k
                if safe_seed is not None:
                    payload["seed"] = safe_seed
                if safe_stop:
                    payload["stop"] = safe_stop
                if safe_reasoning_effort is not None and not stripped_reasoning_effort:
                    payload["reasoning_effort"] = safe_reasoning_effort
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                pieces: list[str] = []
                reasoning_pieces: list[str] = []
                captured_timings: dict[str, Any] | None = None
                captured_usage: dict[str, Any] | None = None
                t_start = time.monotonic()
                first_token_ts: float | None = None
                try:
                    with opener.open(req, timeout=per_token_timeout) as resp:
                        hdrs = getattr(resp, "headers", None) or {}
                        ctype = str(hdrs.get("Content-Type") or "").lower()
                        if ("event-stream" in ctype or not ctype) and hasattr(
                            resp, "readline"
                        ):
                            while True:
                                if callable(abort_fn) and abort_fn():
                                    return False, "Generation cancelled by user"
                                raw_line = resp.readline()
                                if not raw_line:
                                    break
                                line = raw_line.decode(
                                    "utf-8", errors="replace"
                                ).strip()
                                if not line:
                                    continue
                                if line.startswith("{"):
                                    obj = json.loads(line)
                                    if isinstance(obj, dict):
                                        if isinstance(obj.get("timings"), dict):
                                            captured_timings = obj["timings"]
                                        if isinstance(obj.get("usage"), dict):
                                            captured_usage = obj["usage"]
                                    ch0 = self._extract_first_choice(obj)
                                    msg_obj = (
                                        ch0.get("message")
                                        if isinstance(ch0.get("message"), dict)
                                        else {}
                                    )
                                    full_c = msg_obj.get("content") or ""
                                    full_r = msg_obj.get("reasoning_content") or ""
                                    if full_c:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(full_c)
                                    if full_r:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        reasoning_pieces.append(full_r)
                                    break
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data_str)
                                    if isinstance(ev, dict):
                                        if isinstance(ev.get("timings"), dict):
                                            captured_timings = ev["timings"]
                                        if isinstance(ev.get("usage"), dict):
                                            captured_usage = ev["usage"]
                                    ch0 = self._extract_first_choice(ev)
                                    delta = (
                                        ch0.get("delta")
                                        if isinstance(ch0.get("delta"), dict)
                                        else {}
                                    )
                                    tok = delta.get("content") or ""
                                    rtok = delta.get("reasoning_content") or ""
                                    if tok:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(tok)
                                        if callable(on_token):
                                            try:
                                                on_token(tok)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_token callback error",
                                                    exc_info=True,
                                                )
                                    if rtok:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        reasoning_pieces.append(rtok)
                                        if callable(on_reasoning):
                                            try:
                                                on_reasoning(rtok)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_reasoning callback error",
                                                    exc_info=True,
                                                )
                                    msg_obj = (
                                        ch0.get("message")
                                        if isinstance(ch0.get("message"), dict)
                                        else {}
                                    )
                                    msg_full = msg_obj.get("content") or ""
                                    if msg_full and not pieces:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(msg_full)
                                        if callable(on_token):
                                            try:
                                                on_token(msg_full)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_token full-message callback error",
                                                    exc_info=True,
                                                )
                                except Exception:
                                    _log.debug(
                                        "query_llama_cpp SSE chunk parse error",
                                        exc_info=True,
                                    )
                        else:
                            raw_txt = (
                                resp.read(8 * 1024 * 1024)
                                .decode("utf-8", errors="replace")
                                .strip()
                            )
                            if raw_txt.startswith("data:"):
                                for line in raw_txt.splitlines():
                                    line = line.strip()
                                    if not line.startswith("data:"):
                                        continue
                                    data_str = line[5:].strip()
                                    if data_str == "[DONE]":
                                        break
                                    try:
                                        ev = json.loads(data_str)
                                        if isinstance(ev, dict):
                                            if isinstance(ev.get("timings"), dict):
                                                captured_timings = ev["timings"]
                                            if isinstance(ev.get("usage"), dict):
                                                captured_usage = ev["usage"]
                                        ch0 = self._extract_first_choice(ev)
                                        delta = (
                                            ch0.get("delta")
                                            if isinstance(ch0.get("delta"), dict)
                                            else {}
                                        )
                                        tok = delta.get("content") or ""
                                        rtok = delta.get("reasoning_content") or ""
                                        if tok:
                                            if first_token_ts is None:
                                                first_token_ts = time.monotonic()
                                            pieces.append(tok)
                                        if rtok:
                                            if first_token_ts is None:
                                                first_token_ts = time.monotonic()
                                            reasoning_pieces.append(rtok)
                                    except Exception:
                                        _log.debug(
                                            "query_llama_cpp buffered SSE chunk parse error",
                                            exc_info=True,
                                        )
                            elif raw_txt:
                                obj = json.loads(raw_txt)
                                if isinstance(obj, dict):
                                    if isinstance(obj.get("timings"), dict):
                                        captured_timings = obj["timings"]
                                    if isinstance(obj.get("usage"), dict):
                                        captured_usage = obj["usage"]
                                ch0 = self._extract_first_choice(obj)
                                msg_obj = (
                                    ch0.get("message")
                                    if isinstance(ch0.get("message"), dict)
                                    else {}
                                )
                                full_c = msg_obj.get("content") or ""
                                full_r = msg_obj.get("reasoning_content") or ""
                                if full_c:
                                    if first_token_ts is None:
                                        first_token_ts = time.monotonic()
                                    pieces.append(full_c)
                                if full_r:
                                    if first_token_ts is None:
                                        first_token_ts = time.monotonic()
                                    reasoning_pieces.append(full_r)

                    wall_elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 2)
                    if isinstance(metrics_out, dict):
                        metrics_out["engine"] = "llama.cpp"
                        metrics_out["model"] = model_name
                        metrics_out["wall_elapsed_ms"] = wall_elapsed_ms
                        if first_token_ts is not None:
                            metrics_out["ttft_ms"] = round(
                                (first_token_ts - t_start) * 1000.0, 2
                            )
                        if captured_timings is not None:
                            metrics_out["timings"] = captured_timings
                        if captured_usage is not None:
                            metrics_out["usage"] = captured_usage

                    self._last_llama_used_ts = time.time()
                    content = "".join(pieces).strip()
                    if content:
                        return True, content
                    reasoning_txt = "".join(reasoning_pieces).strip()
                    if reasoning_txt:
                        return True, reasoning_txt
                    return False, "Empty response from llama-server."
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(1024).decode("utf-8", errors="replace").strip()
                        )
                    except Exception:
                        pass
                    if exc.code == 503 and attempt < 3:
                        time.sleep(2.5)
                        continue
                    if (
                        safe_reasoning_effort is not None
                        and not stripped_reasoning_effort
                        and self._is_unsupported_reasoning_error(exc.code, err_body)
                    ):
                        stripped_reasoning_effort = True
                        _log.warning(
                            "query_llama_cpp: endpoint rejected reasoning_effort=%r with HTTP 400; retrying once without it",
                            safe_reasoning_effort,
                        )
                        continue
                    if exc.code in (400, 500) and not trimmed_on_err:
                        trimmed_on_err = True
                        cur_prompt = self._clamp_prompt_for_ctx(prompt, max_chars=4800)
                        safe_max_tokens = min(safe_max_tokens, 768)
                        continue
                    detail = f" ({err_body[:180]})" if err_body else ""
                    return (
                        False,
                        f"llama.cpp sidecar query error: HTTP {exc.code}{detail}",
                    )
                except Exception as exc:
                    partial = (
                        "".join(pieces).strip() or "".join(reasoning_pieces).strip()
                    )
                    if len(partial) >= 60:
                        return (
                            True,
                            partial
                            + "\n\n*(Stream ended early after generating partial response)*",
                        )
                    return False, f"llama.cpp sidecar query error: {exc}"
        return False, "llama.cpp sidecar did not return a valid completion."

    def _ensure_llama_server_for_model(
        self,
        model_name: str,
        timeout: float = 50.0,
        model_path: Path | None = None,
        mmproj_path: Path | None = None,
    ) -> tuple[bool, str]:
        """Ensure loopback llama-server is running for the requested GGUF model."""
        resolved_model_path = Path(model_path) if model_path is not None else None
        resolved_mmproj_path = Path(mmproj_path) if mmproj_path is not None else None
        if resolved_model_path is None:
            installed = self.list_installed_gguf_models()
            low_m = (model_name or "").strip().lower()
            matched = next(
                (m for m in installed if m["name"].lower() == low_m),
                installed[0] if installed else None,
            )
            if not matched:
                return (
                    False,
                    f"Model '{model_name}' not installed in ~/.pai/models/gguf/ or indexed watch folders.",
                )
            resolved_model_path = Path(matched["path"])
            if resolved_mmproj_path is None and matched.get("mmproj_path"):
                resolved_mmproj_path = Path(str(matched["mmproj_path"]))
        return self.ensure_llama_server(
            model_path=resolved_model_path,
            mmproj_path=resolved_mmproj_path,
            timeout=timeout,
        )

    def query_llama_cpp_openai_chat(
        self,
        payload: dict[str, Any],
        model_name: str,
        timeout: float = 150.0,
        on_delta: Callable[[dict[str, Any]], None] | None = None,
        abort_fn: Callable[[], bool] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Send a structured OpenAI /v1/chat/completions payload directly to loopback llama-server.

        Preserves full messages, tools, tool_choice, response_format, images, sampling parameters,
        and real token usage without flattening messages or clamping prompt length at 9200 chars.
        """
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/chat/completions"
        ok_up, msg_up = self._ensure_llama_server_for_model(model_name, timeout=50.0)
        if not ok_up:
            status = 404 if "not installed" in msg_up.lower() else 502
            return False, {"error": msg_up, "status": status}

        self._last_llama_used_ts = time.time()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req_payload = dict(payload)
        req_payload["model"] = model_name
        use_stream = bool(req_payload.get("stream", False))
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")
        req_timeout = max(20.0, float(timeout))

        with self._active_llama_request():
            for attempt in range(3):
                req = urllib.request.Request(
                    endpoint,
                    data=req_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                content_pieces: list[str] = []
                tool_calls_by_idx: dict[int, dict[str, Any]] = {}
                finish_reason: str | None = None
                usage: dict[str, int] | None = None
                try:
                    with opener.open(req, timeout=req_timeout) as resp:
                        hdrs = getattr(resp, "headers", None) or {}
                        ctype = str(hdrs.get("Content-Type") or "").lower()
                        if (
                            use_stream
                            and ("event-stream" in ctype or not ctype)
                            and hasattr(resp, "readline")
                        ):
                            while True:
                                if callable(abort_fn) and abort_fn():
                                    return False, {
                                        "error": "Generation cancelled by user",
                                        "status": 499,
                                    }
                                raw_line = resp.readline()
                                if not raw_line:
                                    break
                                line = raw_line.decode(
                                    "utf-8", errors="replace"
                                ).strip()
                                if not line:
                                    continue
                                if line.startswith("{"):
                                    try:
                                        obj = json.loads(line)
                                    except Exception as exc:
                                        _log.debug(
                                            "query_llama_cpp_openai_chat: invalid JSON line: %s",
                                            exc,
                                        )
                                        continue
                                    return True, self._extract_openai_chat_json(obj)
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data_str)
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: malformed SSE chunk: %s",
                                        exc,
                                    )
                                    continue
                                if isinstance(ev.get("usage"), dict):
                                    u = ev["usage"]
                                    pt = u.get("prompt_tokens")
                                    ct = u.get("completion_tokens")
                                    tt = u.get("total_tokens")
                                    if isinstance(pt, int) and isinstance(ct, int):
                                        usage = {
                                            "prompt_tokens": max(0, pt),
                                            "completion_tokens": max(0, ct),
                                            "total_tokens": max(
                                                0,
                                                tt if isinstance(tt, int) else pt + ct,
                                            ),
                                        }
                                choices = ev.get("choices")
                                if not isinstance(choices, list) or not choices:
                                    continue
                                ch0 = choices[0] if isinstance(choices[0], dict) else {}
                                if ch0.get("finish_reason"):
                                    finish_reason = str(ch0["finish_reason"])
                                delta = ch0.get("delta")
                                if isinstance(delta, dict):
                                    tok = delta.get("content")
                                    if isinstance(tok, str) and tok:
                                        content_pieces.append(tok)
                                    tc_deltas = delta.get("tool_calls")
                                    if isinstance(tc_deltas, list) and tc_deltas:
                                        for tc_d in tc_deltas:
                                            if not isinstance(tc_d, dict):
                                                continue
                                            idx = int(tc_d.get("index", 0))
                                            entry = tool_calls_by_idx.setdefault(
                                                idx,
                                                {
                                                    "id": "",
                                                    "type": "function",
                                                    "function": {
                                                        "name": "",
                                                        "arguments": "",
                                                    },
                                                },
                                            )
                                            if tc_d.get("id"):
                                                entry["id"] = str(tc_d["id"])
                                            if tc_d.get("type"):
                                                entry["type"] = str(tc_d["type"])
                                            fn = tc_d.get("function")
                                            if isinstance(fn, dict):
                                                if fn.get("name"):
                                                    entry["function"]["name"] += str(
                                                        fn["name"]
                                                    )
                                                if fn.get("arguments"):
                                                    entry["function"]["arguments"] += (
                                                        str(fn["arguments"])
                                                    )
                                    if callable(on_delta) and (tok or tc_deltas):
                                        out_delta: dict[str, Any] = {}
                                        if isinstance(tok, str) and tok:
                                            out_delta["content"] = tok
                                        if isinstance(tc_deltas, list) and tc_deltas:
                                            out_delta["tool_calls"] = tc_deltas
                                        try:
                                            on_delta(out_delta)
                                        except Exception as exc:
                                            _log.debug(
                                                "query_llama_cpp_openai_chat: on_delta callback error: %s",
                                                exc,
                                            )
                            self._last_llama_used_ts = time.time()
                            assembled_tcs = [
                                tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)
                            ]
                            final_reason = finish_reason or (
                                "tool_calls" if assembled_tcs else "stop"
                            )
                            return True, {
                                "content": "".join(content_pieces),
                                "tool_calls": assembled_tcs,
                                "finish_reason": final_reason,
                                "usage": usage,
                            }

                        raw_txt = (
                            resp.read(16 * 1024 * 1024)
                            .decode("utf-8", errors="replace")
                            .strip()
                        )
                        obj = json.loads(raw_txt) if raw_txt else {}
                        self._last_llama_used_ts = time.time()
                        result = self._extract_openai_chat_json(obj)
                        if use_stream and callable(on_delta):
                            if result.get("content"):
                                try:
                                    on_delta({"content": result["content"]})
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: on_delta fallback content error: %s",
                                        exc,
                                    )
                            if result.get("tool_calls"):
                                tc_list = [
                                    {"index": idx, **tc}
                                    for idx, tc in enumerate(result["tool_calls"])
                                ]
                                try:
                                    on_delta({"tool_calls": tc_list})
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: on_delta fallback tool_calls error: %s",
                                        exc,
                                    )
                        return True, result
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(2048).decode("utf-8", errors="replace").strip()
                        )
                    except Exception as read_exc:
                        _log.debug(
                            "query_llama_cpp_openai_chat: failed reading HTTPError body: %s",
                            read_exc,
                        )
                    if exc.code == 503 and attempt < 2:
                        time.sleep(2.0)
                        continue
                    detail = f" ({err_body[:240]})" if err_body else ""
                    return False, {
                        "error": f"llama.cpp sidecar query error: HTTP {exc.code}{detail}",
                        "status": 400 if exc.code == 400 else 502,
                    }
                except Exception as exc:
                    _log.debug(
                        "query_llama_cpp_openai_chat: request error: %s",
                        exc,
                        exc_info=True,
                    )
                    return False, {
                        "error": f"llama.cpp sidecar query error: {exc}",
                        "status": 502,
                    }
        return False, {
            "error": "llama.cpp sidecar did not return a valid completion.",
            "status": 502,
        }

    @staticmethod
    def _extract_openai_chat_json(obj: dict[str, Any]) -> dict[str, Any]:
        choices = obj.get("choices") if isinstance(obj, dict) else None
        ch0 = (
            choices[0]
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else {}
        )
        msg = ch0.get("message") if isinstance(ch0.get("message"), dict) else {}
        content = msg.get("content")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = str(content)
        tool_calls = (
            msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
        )
        finish_reason = ch0.get("finish_reason")
        if not finish_reason:
            finish_reason = "tool_calls" if tool_calls else "stop"
        usage: dict[str, int] | None = None
        raw_usage = obj.get("usage") if isinstance(obj, dict) else None
        if isinstance(raw_usage, dict):
            pt = raw_usage.get("prompt_tokens")
            ct = raw_usage.get("completion_tokens")
            tt = raw_usage.get("total_tokens")
            if isinstance(pt, int) and isinstance(ct, int):
                usage = {
                    "prompt_tokens": max(0, pt),
                    "completion_tokens": max(0, ct),
                    "total_tokens": max(0, tt if isinstance(tt, int) else pt + ct),
                }
        return {
            "content": content,
            "tool_calls": tool_calls,
            "finish_reason": str(finish_reason),
            "usage": usage,
        }

    def query_llama_cpp_embeddings(
        self,
        model_name: str,
        inputs: list[str],
        dimensions: int | None = None,
        timeout: float = 120.0,
    ) -> tuple[bool, dict[str, Any]]:
        """Send OpenAI /v1/embeddings request directly to loopback llama-server."""
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/embeddings"
        ok_up, msg_up = self._ensure_llama_server_for_model(model_name, timeout=50.0)
        if not ok_up:
            status = 404 if "not installed" in msg_up.lower() else 502
            return False, {"error": msg_up, "status": status}

        self._last_llama_used_ts = time.time()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req_payload: dict[str, Any] = {
            "model": model_name,
            "input": inputs,
        }
        if dimensions is not None:
            req_payload["dimensions"] = int(dimensions)
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")

        with self._active_llama_request():
            for attempt in range(3):
                req = urllib.request.Request(
                    endpoint,
                    data=req_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                try:
                    with opener.open(req, timeout=max(20.0, float(timeout))) as resp:
                        raw_txt = (
                            resp.read(16 * 1024 * 1024)
                            .decode("utf-8", errors="replace")
                            .strip()
                        )
                        obj = json.loads(raw_txt) if raw_txt else {}
                    self._last_llama_used_ts = time.time()
                    raw_data = obj.get("data")
                    if not isinstance(raw_data, list):
                        return False, {
                            "error": "llama-server returned malformed embeddings response.",
                            "status": 502,
                        }
                    sorted_data = sorted(
                        (d for d in raw_data if isinstance(d, dict)),
                        key=lambda item: int(item.get("index", 0)),
                    )
                    embeddings: list[list[float]] = []
                    for item in sorted_data:
                        vec = item.get("embedding")
                        if not isinstance(vec, list):
                            return False, {
                                "error": "llama-server returned non-vector embedding.",
                                "status": 502,
                            }
                        float_vec = [float(x) for x in vec]
                        if dimensions is not None and len(float_vec) > dimensions:
                            float_vec = float_vec[:dimensions]
                        embeddings.append(float_vec)
                    raw_usage = (
                        obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
                    )
                    pt = raw_usage.get("prompt_tokens")
                    tt = raw_usage.get("total_tokens")
                    if not isinstance(pt, int) or pt < 0:
                        pt = sum(max(1, len(s) // 4) for s in inputs)
                    if not isinstance(tt, int) or tt < 0:
                        tt = pt
                    return True, {
                        "embeddings": embeddings,
                        "prompt_tokens": pt,
                        "total_tokens": tt,
                    }
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(2048).decode("utf-8", errors="replace").strip()
                        )
                    except Exception as read_exc:
                        _log.debug(
                            "query_llama_cpp_embeddings: failed reading HTTPError body: %s",
                            read_exc,
                        )
                    if exc.code == 503 and attempt < 2:
                        time.sleep(2.0)
                        continue
                    detail = f" ({err_body[:240]})" if err_body else ""
                    return False, {
                        "error": f"llama.cpp sidecar embeddings error: HTTP {exc.code}{detail}",
                        "status": 400 if exc.code == 400 else 502,
                    }
                except Exception as exc:
                    _log.debug(
                        "query_llama_cpp_embeddings: request error: %s",
                        exc,
                        exc_info=True,
                    )
                    return False, {
                        "error": f"llama.cpp sidecar embeddings error: {exc}",
                        "status": 502,
                    }
        return False, {
            "error": "llama.cpp sidecar did not return valid embeddings.",
            "status": 502,
        }

    def generate_image_local_sdcpp(
        self,
        prompt: str,
        model_tag: str = "flux-1-schnell-q4",
        timeout: float = 300.0,
    ) -> tuple[bool, str, str | None, str | None]:
        """Runs low-VRAM sequential offline image synthesis via stable-diffusion.cpp `sd-cli`."""
        clean_prompt = re.sub(r"[\x00-\x1f\x7f]", " ", (prompt or "").strip())
        if not clean_prompt:
            return False, "Prompt cannot be empty.", None, None

        bin_path = find_sd_cpp_binary()
        if bin_path is None:
            return (
                False,
                (
                    "stable-diffusion.cpp binary (sd-cli.exe) not found under ~/.pai/bin/stable-diffusion.cpp/. "
                    "Place a stable-diffusion.cpp release binary there or enable Internet for Free Cloud FLUX."
                ),
                None,
                None,
            )

        installed = self.list_installed_local_image_models()
        chosen = next(
            (m for m in installed if m["name"] == model_tag.lower()),
            installed[0] if installed else None,
        )
        if not chosen:
            return (
                False,
                "No local image model found in ~/.pai/models/image/.",
                None,
                None,
            )

        meta = next(
            (m for m in LOCAL_IMAGE_MODEL_CATALOG if m["name"] == chosen["name"]), {}
        )
        steps = int(meta.get("steps", 4))
        width = int(
            meta.get(
                "width",
                1024
                if "flux" in chosen["name"] or "z-image" in chosen["name"]
                else 512,
            )
        )
        height = int(meta.get("height", width))

        images_dir = _get_pai_home() / "generated_images"
        images_dir.mkdir(parents=True, exist_ok=True)
        fname = f"pai_sdcpp_{int(time.time())}.png"
        out_path = images_dir / fname

        model_file = Path(chosen["path"])
        if not model_file.is_file() or ingest._is_symlink_or_reparse(str(model_file)):
            return (
                False,
                "Rejected invalid or symlinked local image model path.",
                None,
                None,
            )

        cfg_scale = str(meta.get("cfg_scale", 1.0))
        is_flux = "flux" in chosen["name"]
        vae_f = clip_f = t5_f = None
        if is_flux:
            parent_dir = model_file.parent
            vae_f = parent_dir / "ae.safetensors"
            clip_f = parent_dir / "clip_l.safetensors"
            t5_f = next(
                (
                    parent_dir / n
                    for n in (
                        "t5xxl_fp8_e4m3fn.safetensors",
                        "t5xxl-Q4_K.gguf",
                        "t5xxl_fp16.safetensors",
                    )
                    if (parent_dir / n).is_file()
                ),
                None,
            )
            missing_parts = []
            if not vae_f.is_file() or ingest._is_symlink_or_reparse(str(vae_f)):
                missing_parts.append("ae.safetensors")
            if not clip_f.is_file() or ingest._is_symlink_or_reparse(str(clip_f)):
                missing_parts.append("clip_l.safetensors")
            if t5_f is None or ingest._is_symlink_or_reparse(str(t5_f)):
                missing_parts.append("t5xxl_fp8_e4m3fn.safetensors")
            if missing_parts:
                return (
                    False,
                    f"Missing required FLUX companion weights ({', '.join(missing_parts)}) in {parent_dir}. Click Install Model on FLUX to complete download.",
                    None,
                    None,
                )

        # Pre-inference reclaim: stop resident llama.cpp/Ollama engines so 100% VRAM + freed RAM go to sd-cli
        try:
            try:
                from research import memory_optimizer
            except ModuleNotFoundError:
                import memory_optimizer
            memory_optimizer.prepare_memory_for_engine("sd.cpp", sidecar_mgr=self)
        except Exception:
            pass

        adm = check_runtime_admission(
            chosen["name"], float(chosen.get("size_gb") or 4.0), streaming_image=True
        )
        if not adm["allowed"]:
            return False, adm["reason"], None, None

        phys_threads = max(2, min(8, (os.cpu_count() or 4) // 2))
        low_vram_flags = [
            "--offload-to-cpu",
            "--diffusion-fa",
            "--vae-tiling",
            "--threads",
            str(phys_threads),
        ]
        if (adm.get("vram_mb") or 0) <= 8192:
            low_vram_flags.append("--clip-on-cpu")

        if is_flux:
            cmd = [
                str(bin_path),
                "--diffusion-model",
                str(model_file),
                "--vae",
                str(vae_f),
                "--clip_l",
                str(clip_f),
                "--t5xxl",
                str(t5_f),
                "-p",
                clean_prompt,
                "-o",
                str(out_path),
                "--steps",
                str(steps),
                "--cfg-scale",
                cfg_scale,
                "--sampling-method",
                "euler",
                "-W",
                str(width),
                "-H",
                str(height),
                *low_vram_flags,
            ]
        else:
            cmd = [
                str(bin_path),
                "-m",
                str(model_file),
                "-p",
                clean_prompt,
                "-o",
                str(out_path),
                "--steps",
                str(steps),
                "--cfg-scale",
                cfg_scale,
                "-W",
                str(width),
                "-H",
                str(height),
                *low_vram_flags,
            ]
        try:
            proc = subprocess.run(
                cmd,
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "capture_output": True,
                        "text": True,
                        "timeout": timeout,
                    }
                ),
            )
            if proc.returncode != 0 or not out_path.is_file():
                raw_log = (proc.stderr or "") + "\n" + (proc.stdout or "")
                return (
                    False,
                    _format_sdcpp_friendly_error(raw_log, chosen["name"]),
                    None,
                    None,
                )
            img_bytes = out_path.read_bytes()
            if not (
                img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                or img_bytes.startswith(b"\xff\xd8\xff")
            ):
                out_path.unlink(missing_ok=True)
                return (
                    False,
                    "Generated output failed PNG/JPEG header validation.",
                    None,
                    None,
                )
            b64 = base64.b64encode(img_bytes).decode("ascii")
            mime = "image/png" if img_bytes.startswith(b"\x89PNG") else "image/jpeg"
            return True, f"data:{mime};base64,{b64}", str(out_path), fname
        except Exception as exc:
            return (
                False,
                f"Local image generation error: {re.sub(r'[A-Za-z]:\\\\Users\\\\[^\\\\\\s]+', '<user>', str(exc))}",
                None,
                None,
            )

    def sidecar_status_summary(self) -> dict[str, Any]:
        """Returns clean hardware fit + installed binary + model summary for UI & Router."""
        llama_bin = find_llama_server_binary()
        sd_bin = find_sd_cpp_binary()
        ggufs = self.list_installed_gguf_models()
        img_models = self.list_installed_local_image_models()
        avail_ram_mb, vram_mb = probe_hardware_fit_inputs()
        bonsai_fit = assess_model_hardware_fit(
            "ternary-bonsai-2.5-27b-q2_0",
            7.67,
            avail_ram_mb=avail_ram_mb,
            vram_mb=vram_mb,
        ).to_dict()
        flux_fit = assess_model_hardware_fit(
            "flux-1-schnell-q4",
            6.8,
            avail_ram_mb=avail_ram_mb,
            vram_mb=vram_mb,
        ).to_dict()
        return {
            "llama_cpp_available": llama_bin is not None,
            "llama_cpp_running": self.is_llama_server_running(timeout=0.3),
            "sd_cpp_available": sd_bin is not None,
            "installed_gguf": ggufs,
            "installed_local_image": img_models,
            "hardware_fit": {
                "ternary_bonsai_2_5": bonsai_fit,
                "flux_1_schnell_q4": flux_fit,
            },
        }


def _format_sdcpp_friendly_error(raw_log: str, model_tag: str = "") -> str:
    """Extracts user-friendly actionable error from sd-cli output without exposing raw CUDA/DLL paths."""
    txt = (raw_log or "").strip()
    low = txt.lower()
    if (
        "ram graph capacity exceeded" in low
        or "out of memory" in low
        or "bad_alloc" in low
        or "failed to allocate" in low
    ):
        return (
            f"Not enough free memory (RAM/VRAM) to run '{model_tag or 'local image model'}' right now. "
            "Try clicking 'RAM' in the top bar -> 'Optimize & Free Memory Now', switch to lighter 'sd-turbo', "
            "or turn Internet ON to generate via Free Cloud FLUX."
        )
    if "unknown argument" in low or "invalid argument" in low:
        return f"Incompatible runtime option for '{model_tag or 'local image model'}'. Try updating or reinstalling the image runtime."
    err_lines = [
        ln.strip()
        for ln in txt.splitlines()
        if ln.strip().startswith("[E]")
        or (
            "error:" in ln.lower()
            and "load_backend" not in ln.lower()
            and "ggml_cuda_init" not in ln.lower()
        )
    ]
    cleaned_line = (
        err_lines[0] if err_lines else "Local image engine stopped unexpectedly."
    )
    cleaned_line = re.sub(r"^\[E\]\s*", "", cleaned_line)
    cleaned_line = re.sub(
        r"\s*---\s*[A-Za-z0-9_.-]+\.(?:cpp|hpp):\d+$", "", cleaned_line
    )
    cleaned_line = re.sub(
        r"(?:[A-Za-z]:)?(?:\\\\|/)?(?:Users|home)(?:\\\\|/)[^\\\\/\s]+",
        "<user>",
        cleaned_line,
    )
    return f"Could not generate image with '{model_tag or 'local engine'}': {cleaned_line[:180]}"
