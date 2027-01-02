"""Internal catalog submodule for research.local_sidecars."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from research import (
    ingest,
    net_guard,  # noqa: F401
)
from research.gguf_utils import (
    _GGUF_QUANT_RE as _GGUF_QUANT_RE,
)
from research.gguf_utils import (
    _GGUF_SHARD_STEM_RE as _GGUF_SHARD_STEM_RE,
)
from research.gguf_utils import (
    GGUF_SHARD_RE as GGUF_SHARD_RE,
)
from research.gguf_utils import (
    GGUFBundle as GGUFBundle,
)
from research.gguf_utils import (
    _iter_safe_gguf_files as _iter_safe_gguf_files,
)
from research.gguf_utils import (
    _normalize_gguf_base_name as _normalize_gguf_base_name,
)
from research.gguf_utils import (
    _select_companion_mmproj as _select_companion_mmproj,
)
from research.gguf_utils import (
    _walk_safe_gguf_files as _walk_safe_gguf_files,
)
from research.gguf_utils import (
    group_gguf_bundles as group_gguf_bundles,
)
from research.gguf_utils import (
    parse_gguf_quantization as parse_gguf_quantization,
)

_log = logging.getLogger("research.local_sidecars")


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
            except Exception as exc:
                _log.debug("Ignoring storage root config read error: %s", exc)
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
            except Exception as exc:
                _log.debug("Skipping candidate binary: %s", exc)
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
