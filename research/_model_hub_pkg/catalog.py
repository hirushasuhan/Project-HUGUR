"""Internal catalog submodule for research/model_hub.py."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from research import (
    atomic_io,
    gguf_utils,
)

# ---------------------------------------------------------------------------
# Constants & Guardrail Caps
# ---------------------------------------------------------------------------

MAX_SCAN_DEPTH = 6

MAX_INDEX_FILES = 2000

MAX_WATCH_FOLDERS = 32

HUB_CACHE_TTL_SECONDS = 900  # 15 minutes

DOWNLOAD_CHUNK_BYTES = 256 * 1024  # 256 KiB

MAX_REMOTE_JSON_BYTES = 4 * 1024 * 1024  # 4 MiB

MAX_REDIRECTS = 6


ALLOWED_HUB_HOST_SUFFIXES = (
    "huggingface.co",
    "hf.co",
    "ollama.com",
    "registry.ollama.ai",
)


SHARD_RE = gguf_utils.GGUF_SHARD_RE


PARAM_SIZE_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*[bB](?![A-Za-z0-9])")


def _get_pai_home() -> Path:
    env_dir = (os.environ.get("PAI_CONFIG_DIR") or "").strip()
    if env_dir:
        p = Path(env_dir)
    else:
        p = Path.home() / ".pai"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_gguf_index_path() -> Path:
    return _get_pai_home() / "gguf_index.json"


def get_hub_cache_path() -> Path:
    return _get_pai_home() / "hub_cache.json"


def get_download_queue_path() -> Path:
    return _get_pai_home() / "hub_download_queue.json"


def _atomic_write_json(path: Path, payload: Any) -> None:
    atomic_io.atomic_write_json(
        path,
        payload,
        indent=2,
        ensure_ascii=True,
        max_attempts=5,
    )


# ---------------------------------------------------------------------------
# Curated Offline / Fallback Catalogs (Ollama + Popular HF GGUF)
# ---------------------------------------------------------------------------

CURATED_OLLAMA_CATALOG: list[dict[str, Any]] = [
    {
        "id": "qwen2.5-coder:14b",
        "name": "qwen2.5-coder:14b",
        "registry": "ollama",
        "params": "14.8B",
        "size_gb": 9.0,
        "downloads": 890000,
        "capabilities": ["coding", "reasoning"],
        "arch": "qwen2",
        "num_layers": 48,
        "native_ctx": 32768,
        "desc": "Qwen 2.5 Coder 14B - High-accuracy code generation, refactoring & architecture.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "qwen2.5-coder:14b",
                "size_gb": 9.0,
                "size_bytes": int(9.0 * (1024**3)),
            },
            {
                "quant": "Q8_0",
                "tag": "qwen2.5-coder:14b-instruct-q8_0",
                "size_gb": 15.7,
                "size_bytes": int(15.7 * (1024**3)),
            },
        ],
    },
    {
        "id": "qwen2.5-coder:7b",
        "name": "qwen2.5-coder:7b",
        "registry": "ollama",
        "params": "7.6B",
        "size_gb": 4.7,
        "downloads": 1650000,
        "capabilities": ["coding"],
        "arch": "qwen2",
        "num_layers": 28,
        "native_ctx": 32768,
        "desc": "Qwen 2.5 Coder 7B - Fast, compact coding & architecture specialist.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "qwen2.5-coder:7b",
                "size_gb": 4.7,
                "size_bytes": int(4.7 * (1024**3)),
            },
            {
                "quant": "Q8_0",
                "tag": "qwen2.5-coder:7b-instruct-q8_0",
                "size_gb": 8.1,
                "size_bytes": int(8.1 * (1024**3)),
            },
        ],
    },
    {
        "id": "deepseek-r1:14b",
        "name": "deepseek-r1:14b",
        "registry": "ollama",
        "params": "14.8B",
        "size_gb": 9.0,
        "downloads": 1240000,
        "capabilities": ["reasoning", "coding"],
        "arch": "qwen2",
        "num_layers": 48,
        "native_ctx": 32768,
        "desc": "DeepSeek R1 14B - Deep chain-of-thought mathematical and coding reasoning.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "deepseek-r1:14b",
                "size_gb": 9.0,
                "size_bytes": int(9.0 * (1024**3)),
            },
            {
                "quant": "Q8_0",
                "tag": "deepseek-r1:14b-qwen-distill-q8_0",
                "size_gb": 15.7,
                "size_bytes": int(15.7 * (1024**3)),
            },
        ],
    },
    {
        "id": "deepseek-r1:7b",
        "name": "deepseek-r1:7b",
        "registry": "ollama",
        "params": "7.6B",
        "size_gb": 4.7,
        "downloads": 2100000,
        "capabilities": ["reasoning", "coding"],
        "arch": "qwen2",
        "num_layers": 28,
        "native_ctx": 32768,
        "desc": "DeepSeek R1 7B - Compact reasoning model for local step-by-step analysis.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "deepseek-r1:7b",
                "size_gb": 4.7,
                "size_bytes": int(4.7 * (1024**3)),
            },
        ],
    },
    {
        "id": "llama3.2:3b",
        "name": "llama3.2:3b",
        "registry": "ollama",
        "params": "3.2B",
        "size_gb": 2.0,
        "downloads": 3400000,
        "capabilities": ["general", "reasoning"],
        "arch": "llama",
        "num_layers": 28,
        "native_ctx": 131072,
        "desc": "Meta Llama 3.2 3B - Ultra-fast, low RAM reasoning & general chat.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "llama3.2:3b",
                "size_gb": 2.0,
                "size_bytes": int(2.0 * (1024**3)),
            },
        ],
    },
    {
        "id": "llama3.2:1b",
        "name": "llama3.2:1b",
        "registry": "ollama",
        "params": "1.2B",
        "size_gb": 1.3,
        "downloads": 1850000,
        "capabilities": ["general"],
        "arch": "llama",
        "num_layers": 16,
        "native_ctx": 131072,
        "desc": "Meta Llama 3.2 1B - Ultra-compact, low latency conversational model.",
        "quantizations": [
            {
                "quant": "Q8_0",
                "tag": "llama3.2:1b",
                "size_gb": 1.3,
                "size_bytes": int(1.3 * (1024**3)),
            },
        ],
    },
    {
        "id": "mistral:7b",
        "name": "mistral:7b",
        "registry": "ollama",
        "params": "7.2B",
        "size_gb": 4.1,
        "downloads": 2900000,
        "capabilities": ["general", "coding"],
        "arch": "llama",
        "num_layers": 32,
        "native_ctx": 32768,
        "desc": "Mistral 7B Instruct - High precision versatile reasoning & chat.",
        "quantizations": [
            {
                "quant": "Q4_0",
                "tag": "mistral:7b",
                "size_gb": 4.1,
                "size_bytes": int(4.1 * (1024**3)),
            },
        ],
    },
    {
        "id": "phi3.5:3.8b",
        "name": "phi3.5:3.8b",
        "registry": "ollama",
        "params": "3.8B",
        "size_gb": 2.2,
        "downloads": 920000,
        "capabilities": ["general", "reasoning", "coding"],
        "arch": "phi3",
        "num_layers": 32,
        "native_ctx": 131072,
        "desc": "Microsoft Phi-3.5 Mini - Lightweight agentic assistant.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "phi3.5:3.8b",
                "size_gb": 2.2,
                "size_bytes": int(2.2 * (1024**3)),
            },
        ],
    },
    {
        "id": "llava:7b",
        "name": "llava:7b",
        "registry": "ollama",
        "params": "7.0B",
        "size_gb": 4.7,
        "downloads": 1520000,
        "capabilities": ["vision", "general"],
        "arch": "llama",
        "num_layers": 32,
        "native_ctx": 4096,
        "desc": "LLaVA 7B - Multimodal vision understanding for image inspection.",
        "quantizations": [
            {
                "quant": "Q4_0",
                "tag": "llava:7b",
                "size_gb": 4.7,
                "size_bytes": int(4.7 * (1024**3)),
            },
        ],
    },
    {
        "id": "moondream:latest",
        "name": "moondream:latest",
        "registry": "ollama",
        "params": "1.8B",
        "size_gb": 1.7,
        "downloads": 740000,
        "capabilities": ["vision"],
        "arch": "phi2",
        "num_layers": 24,
        "native_ctx": 2048,
        "desc": "Moondream 2 - Fast compact vision model for captioning & UI inspection.",
        "quantizations": [
            {
                "quant": "Q4_0",
                "tag": "moondream:latest",
                "size_gb": 1.7,
                "size_bytes": int(1.7 * (1024**3)),
            },
        ],
    },
    {
        "id": "gemma3:12b",
        "name": "gemma3:12b",
        "registry": "ollama",
        "params": "12.2B",
        "size_gb": 8.1,
        "downloads": 680000,
        "capabilities": ["general", "vision", "reasoning"],
        "arch": "gemma3",
        "num_layers": 48,
        "native_ctx": 131072,
        "desc": "Google Gemma 3 12B - Multimodal reasoning and long-context assistant.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "gemma3:12b",
                "size_gb": 8.1,
                "size_bytes": int(8.1 * (1024**3)),
            },
        ],
    },
    {
        "id": "qwen2.5-coder:1.5b",
        "name": "qwen2.5-coder:1.5b",
        "registry": "ollama",
        "params": "1.5B",
        "size_gb": 0.98,
        "downloads": 980000,
        "capabilities": ["coding"],
        "arch": "qwen2",
        "num_layers": 28,
        "native_ctx": 32768,
        "desc": "Qwen 2.5 Coder 1.5B - Ultra-lightweight coding model for low-RAM hosts.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "tag": "qwen2.5-coder:1.5b",
                "size_gb": 0.98,
                "size_bytes": int(0.98 * (1024**3)),
            },
        ],
    },
]


CURATED_HF_FALLBACK_CATALOG: list[dict[str, Any]] = [
    {
        "id": "bartowski/Qwen2.5-Coder-14B-Instruct-GGUF",
        "name": "bartowski/Qwen2.5-Coder-14B-Instruct-GGUF",
        "registry": "huggingface",
        "params": "14.8B",
        "size_gb": 8.99,
        "downloads": 142400,
        "capabilities": ["coding", "reasoning"],
        "arch": "qwen2",
        "num_layers": 48,
        "native_ctx": 32768,
        "desc": "High-accuracy Qwen 2.5 Coder 14B Instruct GGUF quantizations by bartowski.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "filename": "Qwen2.5-Coder-14B-Instruct-Q4_K_M.gguf",
                "size_gb": 8.99,
                "size_bytes": int(8.99 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "Qwen2.5-Coder-14B-Instruct-Q4_K_M.gguf",
                        "url": "https://huggingface.co/bartowski/Qwen2.5-Coder-14B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-14B-Instruct-Q4_K_M.gguf",
                        "size_bytes": int(8.99 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
            {
                "quant": "Q5_K_M",
                "filename": "Qwen2.5-Coder-14B-Instruct-Q5_K_M.gguf",
                "size_gb": 10.5,
                "size_bytes": int(10.5 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "Qwen2.5-Coder-14B-Instruct-Q5_K_M.gguf",
                        "url": "https://huggingface.co/bartowski/Qwen2.5-Coder-14B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-14B-Instruct-Q5_K_M.gguf",
                        "size_bytes": int(10.5 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
            {
                "quant": "Q3_K_L",
                "filename": "Qwen2.5-Coder-14B-Instruct-Q3_K_L.gguf",
                "size_gb": 7.32,
                "size_bytes": int(7.32 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "Qwen2.5-Coder-14B-Instruct-Q3_K_L.gguf",
                        "url": "https://huggingface.co/bartowski/Qwen2.5-Coder-14B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-14B-Instruct-Q3_K_L.gguf",
                        "size_bytes": int(7.32 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
        ],
        "mmproj_files": [],
    },
    {
        "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "name": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "registry": "huggingface",
        "params": "7.6B",
        "size_gb": 4.68,
        "downloads": 318900,
        "capabilities": ["coding"],
        "arch": "qwen2",
        "num_layers": 28,
        "native_ctx": 32768,
        "desc": "Official Qwen 2.5 Coder 7B Instruct GGUF release.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                "size_gb": 4.68,
                "size_bytes": int(4.68 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                        "size_bytes": int(4.68 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
            {
                "quant": "Q5_K_M",
                "filename": "qwen2.5-coder-7b-instruct-q5_k_m.gguf",
                "size_gb": 5.44,
                "size_bytes": int(5.44 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "qwen2.5-coder-7b-instruct-q5_k_m.gguf",
                        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q5_k_m.gguf",
                        "size_bytes": int(5.44 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
        ],
        "mmproj_files": [],
    },
    {
        "id": "bartowski/Codestral-22B-v0.1-GGUF",
        "name": "bartowski/Codestral-22B-v0.1-GGUF",
        "registry": "huggingface",
        "params": "22.2B",
        "size_gb": 13.3,
        "downloads": 89100,
        "capabilities": ["coding", "reasoning"],
        "arch": "llama",
        "num_layers": 56,
        "native_ctx": 32768,
        "desc": "Mistral Codestral 22B v0.1 GGUF quantizations for large-context coding.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "filename": "Codestral-22B-v0.1-Q4_K_M.gguf",
                "size_gb": 13.3,
                "size_bytes": int(13.3 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "Codestral-22B-v0.1-Q4_K_M.gguf",
                        "url": "https://huggingface.co/bartowski/Codestral-22B-v0.1-GGUF/resolve/main/Codestral-22B-v0.1-Q4_K_M.gguf",
                        "size_bytes": int(13.3 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
        ],
        "mmproj_files": [],
    },
    {
        "id": "ggml-org/Qwen2.5-VL-7B-Instruct-GGUF",
        "name": "ggml-org/Qwen2.5-VL-7B-Instruct-GGUF",
        "registry": "huggingface",
        "params": "7.6B",
        "size_gb": 4.68,
        "downloads": 112000,
        "capabilities": ["vision", "general"],
        "arch": "qwen2vl",
        "num_layers": 28,
        "native_ctx": 32768,
        "desc": "Qwen 2.5 VL 7B Instruct multimodal vision model with mmproj projector.",
        "quantizations": [
            {
                "quant": "Q4_K_M",
                "filename": "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
                "size_gb": 4.68,
                "size_bytes": int(4.68 * (1024**3)),
                "shard_count": 1,
                "shards": [
                    {
                        "filename": "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
                        "url": "https://huggingface.co/ggml-org/Qwen2.5-VL-7B-Instruct-GGUF/resolve/main/Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
                        "size_bytes": int(4.68 * (1024**3)),
                        "sha256": "",
                    }
                ],
            },
        ],
        "mmproj_files": [
            {
                "filename": "mmproj-Qwen2.5-VL-7B-Instruct-f16.gguf",
                "url": "https://huggingface.co/ggml-org/Qwen2.5-VL-7B-Instruct-GGUF/resolve/main/mmproj-Qwen2.5-VL-7B-Instruct-f16.gguf",
                "size_bytes": int(1.35 * (1024**3)),
                "size_gb": 1.35,
                "sha256": "",
            }
        ],
    },
]
