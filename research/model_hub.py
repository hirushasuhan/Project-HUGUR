"""Unified Multi-Registry Model Hub, Persistent Local GGUF Indexer & Resumable Download Manager.

Provides:
  1. Normalized remote search and model detail inspection across Hugging Face GGUF
     repositories and the Ollama library catalog, with disk caching and offline fallback.
  2. Persistent incremental local GGUF indexer (~/.pai/gguf_index.json) supporting
     user-configured watch folders (including one-click ~/.lmstudio/models detection),
     bounded traversal, symlink/reparse/path-traversal guards, split-shard grouping,
     mmproj association, and exact KV/VRAM fit evaluation via model_resource_manager.
  3. Resumable multi-file download manager supporting HTTP Range resume, split GGUF
     shard bundles (-00001-of-00003.gguf), mmproj vision projectors, SHA-256 digest
     verification, and SSE progress event fan-out.

Security guardrails (Threat T57):
  - All remote API calls and weight downloads enforce is_internet_enabled() and
    net_guard.validate_url(url, allow_private=False), including on HTTP redirects.
  - All local directory scans reject symlinks/reparse points (ingest._is_symlink_or_reparse),
    enforce is_relative_to() containment, and cap recursion depth & indexed file counts.
  - Removing or unlinking a watch folder only deletes index metadata and never removes
    external files on disk.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

if __package__:
    from . import (
        ingest,
        internet_service,
        local_sidecars,
        model_resource_manager,
        net_guard,
    )
else:
    import ingest  # type: ignore[no-redef]
    import internet_service  # type: ignore[no-redef]
    import local_sidecars  # type: ignore[no-redef]
    import model_resource_manager  # type: ignore[no-redef]
    import net_guard  # type: ignore[no-redef]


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

SHARD_RE = local_sidecars.GGUF_SHARD_RE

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
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            time.sleep(0.02 * (attempt + 1))


# ---------------------------------------------------------------------------
# Curated Offline / Fallback Catalogs (Ollama + Popular HF GGUF)
# ---------------------------------------------------------------------------

CURATED_OLLAMA_CATALOG: List[Dict[str, Any]] = [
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

CURATED_HF_FALLBACK_CATALOG: List[Dict[str, Any]] = [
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


# ---------------------------------------------------------------------------
# Security Helpers: Air-Gap, net_guard, Redirect Guard, Host Allowlist
# ---------------------------------------------------------------------------


def _is_allowed_hub_host(hostname: str) -> bool:
    h = (hostname or "").strip().lower().rstrip(".")
    if not h:
        return False
    for suffix in ALLOWED_HUB_HOST_SUFFIXES:
        if h == suffix or h.endswith("." + suffix):
            return True
    return False


def validate_hub_url(
    url: str, *, allow_private: bool = False
) -> Tuple[urllib.parse.SplitResult, List[str]]:
    """Enforces net_guard URL validation + HTTPS + hub host allowlist."""
    parts, ips = net_guard.validate_url(url, allow_private=allow_private)
    if parts is None:
        parts = urllib.parse.urlsplit(url)
    if not allow_private:
        if parts.scheme.lower() != "https":
            raise net_guard.UrlRejected("Model Hub requires HTTPS for remote endpoints")
        host = (parts.hostname or "").lower()
        if not _is_allowed_hub_host(host):
            raise net_guard.UrlRejected(
                f"Host '{host}' is not in the Model Hub allowlist"
            )
    return parts, ips


class _GuardedHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validates every HTTP redirect target against net_guard and host policy."""

    def __init__(
        self, *, allow_private: bool = False, max_redirects: int = MAX_REDIRECTS
    ) -> None:
        super().__init__()
        self._allow_private = allow_private
        self._max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        count = int(getattr(req, "_hub_redirect_count", 0)) + 1
        if count > self._max_redirects:
            raise net_guard.UrlRejected("Too many redirects")
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        # Validate every hop via net_guard (HF CDN redirects can point to signed S3/CloudFront/XetHub HTTPS hosts)
        parts, _ = net_guard.validate_url(resolved, allow_private=self._allow_private)
        if not self._allow_private and parts.scheme.lower() != "https":
            raise net_guard.UrlRejected("Redirect to non-HTTPS URL blocked")
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        setattr(req, "_hub_redirect_count", count)
        if new_req is not None:
            setattr(new_req, "_hub_redirect_count", count)
            if "Range" in req.headers:
                new_req.add_header("Range", req.headers["Range"])
        return new_req


def _build_hub_opener(*, allow_private: bool = False) -> urllib.request.OpenerDirector:
    return net_guard.build_safe_opener(
        allow_private=allow_private,
        allow_loopback=allow_private,
        redirect_handler=_GuardedHubRedirectHandler(allow_private=allow_private),
    )


def _fetch_hub_json(
    url: str,
    *,
    timeout: float = 8.0,
    internet_enabled_fn: Optional[Callable[[], bool]] = None,
    allow_private: bool = False,
    headers: Optional[Dict[str, str]] = None,
    open_fn: Optional[Callable[..., Any]] = None,
    max_bytes: int = MAX_REMOTE_JSON_BYTES,
) -> Any:
    check_net = internet_enabled_fn or internet_service.is_internet_enabled
    if not check_net():
        raise PermissionError("Internet access is disabled (Air-Gap Mode).")
    validate_hub_url(url, allow_private=allow_private)
    req_headers: Dict[str, str] = {
        "User-Agent": "HUGUR-ModelHub/1.5",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    if open_fn is not None:
        resp_cm = open_fn(url, headers=req_headers, timeout=timeout)
    else:
        opener = _build_hub_opener(allow_private=allow_private)
        req = urllib.request.Request(
            url,
            headers=req_headers,
            method="GET",
        )
        resp_cm = opener.open(req, timeout=timeout)
    with resp_cm as resp:
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("Remote catalog response exceeded size cap")
        return json.loads(raw.decode("utf-8", errors="replace"))


# ---------------------------------------------------------------------------
# Metadata & Hardware Fit Helpers
# ---------------------------------------------------------------------------


def _infer_capabilities(name: str, tags: Sequence[str] = ()) -> List[str]:
    low = (name + " " + " ".join(str(t) for t in tags)).lower()
    caps: List[str] = []
    if any(
        k in low
        for k in (
            "coder",
            "code",
            "codestral",
            "starcoder",
            "devstral",
            "deepseek-coder",
            "qwen2.5-coder",
        )
    ):
        caps.append("coding")
    if any(
        k in low
        for k in ("r1", "reason", "qwq", "think", "o1", "phi-4", "phi4", "deepseek-r1")
    ):
        caps.append("reasoning")
    if any(
        k in low
        for k in (
            "vl",
            "vision",
            "llava",
            "moondream",
            "pixtral",
            "minicpm-v",
            "bakllava",
            "mmproj",
            "multimodal",
            "gemma3",
            "gemma-3",
        )
    ):
        caps.append("vision")
    if not caps:
        caps.append("general")
    return caps


def _infer_param_label(
    name: str,
    size_gb: float = 0.0,
    *,
    tags: Sequence[str] = (),
    default: str = "—",
) -> str:
    m = PARAM_SIZE_RE.search(name or "")
    if m:
        return f"{m.group(1)}B"
    for tag in tags or ():
        m2 = PARAM_SIZE_RE.search(str(tag))
        if m2:
            return f"{m2.group(1)}B"
    if size_gb > 0:
        est = round(size_gb * 1.65, 1)
        return f"{est}B"
    return default


def _extract_quant_from_filename(filename: str) -> str:
    return local_sidecars.parse_gguf_quantization(filename)


def _fit_badge_from_mode(fit_mode: str) -> Dict[str, str]:
    mode = (fit_mode or "").upper()
    if mode in ("GPU_FULL", "FULL_GPU"):
        return {"fit_badge": "FULL GPU", "fit_level": "good", "fits": True}  # type: ignore[dict-item]
    if mode in ("HYBRID_GPU_RAM_OFFLOAD", "HYBRID", "HYBRID_FIT"):
        return {"fit_badge": "HYBRID FIT", "fit_level": "warn", "fits": True}  # type: ignore[dict-item]
    if mode in ("CPU_RAM_ONLY", "CPU_OFFLOAD"):
        return {"fit_badge": "CPU OFFLOAD", "fit_level": "muted", "fits": True}  # type: ignore[dict-item]
    return {"fit_badge": "LOW HEADROOM", "fit_level": "bad", "fits": False}  # type: ignore[dict-item]


def compute_model_fit(
    model_name: str,
    size_gb: float,
    *,
    gguf_path: Optional[Path] = None,
    hw_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes hardware fit telemetry using model_resource_manager."""
    eff_size = float(size_gb) if size_gb and size_gb > 0 else 4.0
    fit = model_resource_manager.solve_optimal_runtime_profile(
        model_name,
        eff_size,
        hw_snapshot=hw_snapshot,
        gguf_path=gguf_path,
    )
    badge_info = _fit_badge_from_mode(fit.get("fit_mode", ""))
    num_layers = int(fit.get("num_layers") or fit.get("arch_layers") or 32)
    ngl = min(num_layers, int(fit.get("recommended_gpu_layers") or 0))
    vram_free_mb = float(fit.get("vram_free_mb") or 0.0)
    est_vram_gb = round(
        min(eff_size, (vram_free_mb / 1024.0) * 0.9) if ngl > 0 else 0.0, 2
    )
    if badge_info["fit_badge"] == "FULL GPU":
        est_vram_gb = round(
            eff_size + (float(fit.get("kv_cache_mb") or 256.0) / 1024.0), 2
        )
    return {
        "fit_mode": fit.get("fit_mode", "CPU_RAM_ONLY"),
        "fit_badge": badge_info["fit_badge"],
        "fit_level": badge_info["fit_level"],
        "fits": bool(badge_info["fits"] and fit.get("allowed", True)),
        "allowed": bool(fit.get("allowed", True)),
        "gpu_layers": ngl,
        "total_layers": num_layers,
        "recommended_ctx_size": int(fit.get("recommended_ctx_size") or 4096),
        "kv_cache_mb": round(float(fit.get("kv_cache_mb") or 0.0), 1),
        "estimated_vram_gb": est_vram_gb,
        "advisory": str(fit.get("advisory") or ""),
        "arch": str(fit.get("arch") or "llama"),
    }


# ---------------------------------------------------------------------------
# Hub Cache Helpers
# ---------------------------------------------------------------------------


def _load_hub_cache() -> Dict[str, Any]:
    p = get_hub_cache_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"searches": {}, "details": {}}


def _save_hub_cache(cache: Dict[str, Any]) -> None:
    try:
        # Keep cache bounded to 64 search keys and 64 detail keys
        for bucket in ("searches", "details"):
            items = cache.get(bucket, {})
            if isinstance(items, dict) and len(items) > 64:
                sorted_keys = sorted(items.keys(), key=lambda k: items[k].get("ts", 0))
                for k in sorted_keys[:-64]:
                    items.pop(k, None)
        _atomic_write_json(get_hub_cache_path(), cache)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Remote Providers: Hugging Face GGUF & Ollama Library
# ---------------------------------------------------------------------------


def _search_huggingface_remote(
    query: str,
    *,
    limit: int = 16,
    timeout: float = 8.0,
    internet_enabled_fn: Optional[Callable[[], bool]] = None,
    allow_private: bool = False,
    headers: Optional[Dict[str, str]] = None,
    open_fn: Optional[Callable[..., Any]] = None,
    max_bytes: int = MAX_REMOTE_JSON_BYTES,
) -> List[Dict[str, Any]]:
    params = {
        "filter": "gguf",
        "sort": "downloads",
        "direction": "-1",
        "limit": str(max(1, min(int(limit), 40))),
    }
    if query.strip():
        params["search"] = query.strip()
    url = "https://huggingface.co/api/models?" + urllib.parse.urlencode(params)
    fetch_kwargs: Dict[str, Any] = {
        "timeout": timeout,
        "internet_enabled_fn": internet_enabled_fn,
        "allow_private": allow_private,
    }
    if headers is not None:
        fetch_kwargs["headers"] = headers
    if open_fn is not None:
        fetch_kwargs["open_fn"] = open_fn
    if max_bytes != MAX_REMOTE_JSON_BYTES:
        fetch_kwargs["max_bytes"] = max_bytes
    raw = _fetch_hub_json(url, **fetch_kwargs)
    if not isinstance(raw, list):
        return []

    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        repo_id = str(item.get("id") or item.get("modelId") or "").strip()
        if not repo_id:
            continue
        author = str(
            item.get("author") or (repo_id.split("/", 1)[0] if "/" in repo_id else "")
        )
        tags = [str(t) for t in (item.get("tags") or []) if isinstance(t, str)]
        caps = _infer_capabilities(repo_id, tags)
        params_lbl = _infer_param_label(repo_id, tags=tags)
        # Estimate Q4_K_M size from param count when file list isn't in search payload
        est_size_gb = 4.7
        m_p = PARAM_SIZE_RE.search(repo_id)
        if m_p:
            try:
                est_size_gb = round(max(0.6, float(m_p.group(1)) * 0.62), 2)
            except ValueError:
                pass
        out.append(
            {
                "id": repo_id,
                "name": repo_id,
                "author": author,
                "tags": tags[:12],
                "registry": "huggingface",
                "params": params_lbl,
                "size_gb": est_size_gb,
                "downloads": int(item.get("downloads") or 0),
                "likes": int(item.get("likes") or 0),
                "capabilities": caps,
                "desc": f"Hugging Face GGUF repository ({', '.join(caps)})",
                "last_modified": str(item.get("lastModified") or ""),
                "default_runtime": "llama.cpp",
            }
        )
    return out


def _group_hf_gguf_files(
    repo_id: str, tree_entries: Sequence[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Groups HF repo GGUF files into logical quantization variants (merging split shards) + mmproj files."""
    mmproj_files: List[Dict[str, Any]] = []
    shard_groups: Dict[str, List[Tuple[int, int, Dict[str, Any]]]] = {}
    singles: List[Dict[str, Any]] = []

    for entry in tree_entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") and entry.get("type") != "file":
            continue
        fpath = str(entry.get("path") or entry.get("rfilename") or "").strip()
        if not fpath or not fpath.lower().endswith(".gguf"):
            continue
        # Reject suspicious paths
        if ".." in Path(fpath).parts or fpath.startswith("/") or "\\" in fpath:
            continue
        lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else {}
        size_bytes = int(lfs.get("size") or entry.get("size") or 0)
        sha256 = str(lfs.get("oid") or lfs.get("sha256") or "").strip().lower()
        if sha256 and not re.fullmatch(r"[0-9a-f]{64}", sha256):
            sha256 = ""
        encoded_path = urllib.parse.quote(fpath, safe="/")
        url = f"https://huggingface.co/{repo_id}/resolve/main/{encoded_path}"
        file_rec = {
            "filename": Path(fpath).name,
            "repo_path": fpath,
            "url": url,
            "size_bytes": size_bytes,
            "size_gb": round(size_bytes / (1024**3), 2) if size_bytes else 0.0,
            "sha256": sha256,
        }
        if "mmproj" in fpath.lower():
            mmproj_files.append(file_rec)
            continue

        m_shard = SHARD_RE.match(Path(fpath).name)
        if m_shard:
            base_key = str(Path(fpath).parent / m_shard.group("base")).lower()
            part_idx = int(m_shard.group("part"))
            total_parts = int(m_shard.group("total"))
            shard_groups.setdefault(base_key, []).append(
                (part_idx, total_parts, file_rec)
            )
        else:
            singles.append(file_rec)

    quantizations: List[Dict[str, Any]] = []
    for rec in singles:
        quant = _extract_quant_from_filename(rec["filename"])
        quantizations.append(
            {
                "quant": quant,
                "filename": rec["filename"],
                "size_bytes": rec["size_bytes"],
                "size_gb": rec["size_gb"],
                "shard_count": 1,
                "shards": [rec],
            }
        )

    for _base, parts in shard_groups.items():
        parts.sort(key=lambda t: t[0])
        first_rec = parts[0][2]
        total_expected = parts[0][1]
        total_bytes = sum(p[2]["size_bytes"] for p in parts)
        quant = _extract_quant_from_filename(first_rec["filename"])
        quantizations.append(
            {
                "quant": quant,
                "filename": first_rec["filename"],
                "size_bytes": total_bytes,
                "size_gb": round(total_bytes / (1024**3), 2) if total_bytes else 0.0,
                "shard_count": max(len(parts), total_expected),
                "shards": [p[2] for p in parts],
            }
        )

    # Prefer Q4_K_M first, then Q5_K_M, Q3_K_L, Q8_0, etc.
    pref_order = {
        "Q4_K_M": 0,
        "Q5_K_M": 1,
        "Q3_K_L": 2,
        "Q4_K_S": 3,
        "Q6_K": 4,
        "Q8_0": 5,
    }
    quantizations.sort(key=lambda q: (pref_order.get(q["quant"], 50), q["size_bytes"]))
    return quantizations, mmproj_files


def _search_ollama_catalog(query: str) -> List[Dict[str, Any]]:
    q = (query or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for item in CURATED_OLLAMA_CATALOG:
        hay = f"{item['id']} {item['name']} {item.get('desc', '')} {' '.join(item.get('capabilities', []))}".lower()
        if q and q not in hay:
            continue
        entry = dict(item)
        entry["default_runtime"] = "ollama"
        out.append(entry)
    return out


def search_models(
    query: str = "",
    *,
    registry: str = "all",
    capability: str = "all",
    fits_hardware: bool = False,
    limit: int = 24,
    hw_snapshot: Optional[Dict[str, Any]] = None,
    internet_enabled_fn: Optional[Callable[[], bool]] = None,
    allow_private: bool = False,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Unified multi-registry model search with caching, offline fallback, and hardware fit filtering."""
    reg = (registry or "all").strip().lower()
    if reg not in ("all", "huggingface", "ollama", "curated"):
        reg = "all"
    cap = (capability or "all").strip().lower()
    if cap in ("general chat", "chat"):
        cap = "general"

    check_net = internet_enabled_fn or internet_service.is_internet_enabled
    online = bool(check_net())
    snap = hw_snapshot
    if snap is None:
        if __package__:
            from . import hardware_deep_probe
        else:
            import hardware_deep_probe  # type: ignore[no-redef]
        snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)

    results: List[Dict[str, Any]] = []
    source_notes: List[str] = []
    cache = _load_hub_cache()
    cache_key = f"hf:{query.strip().lower()}:{limit}"

    if reg == "curated":
        q_low = (query or "").strip().lower()
        for item in _search_ollama_catalog(query):
            entry = dict(item)
            entry["curated"] = True
            results.append(entry)
        for m in CURATED_HF_FALLBACK_CATALOG:
            if (
                not q_low
                or q_low
                in f"{m['id']} {m.get('name', '')} {m.get('desc', '')} {' '.join(m.get('capabilities', []))}".lower()
            ):
                entry = dict(m, default_runtime="llama.cpp", curated=True)
                results.append(entry)
        source_notes.append("curated_catalog")

    if reg in ("all", "huggingface"):
        hf_items: Optional[List[Dict[str, Any]]] = None
        cached_entry = cache.get("searches", {}).get(cache_key)
        now = time.time()
        if (
            not force_refresh
            and isinstance(cached_entry, dict)
            and (now - float(cached_entry.get("ts", 0))) < HUB_CACHE_TTL_SECONDS
        ):
            hf_items = cached_entry.get("items")
            source_notes.append("hf_cache")
        elif online:
            try:
                hf_items = _search_huggingface_remote(
                    query,
                    limit=limit,
                    internet_enabled_fn=check_net,
                    allow_private=allow_private,
                )
                cache.setdefault("searches", {})[cache_key] = {
                    "ts": now,
                    "items": hf_items,
                }
                _save_hub_cache(cache)
                source_notes.append("hf_live")
            except Exception:
                hf_items = None
        if hf_items is None:
            # Offline or network failure fallback: use stale cache if present, else curated fallback
            if isinstance(cached_entry, dict) and isinstance(
                cached_entry.get("items"), list
            ):
                hf_items = cached_entry["items"]
                source_notes.append("hf_stale_cache")
            else:
                q_low = (query or "").strip().lower()
                hf_items = [
                    dict(m, default_runtime="llama.cpp")
                    for m in CURATED_HF_FALLBACK_CATALOG
                    if not q_low
                    or q_low
                    in f"{m['id']} {m.get('desc', '')} {' '.join(m.get('capabilities', []))}".lower()
                ]
                source_notes.append("hf_offline_fallback")
        results.extend(hf_items)

    if reg in ("all", "ollama"):
        results.extend(_search_ollama_catalog(query))
        source_notes.append("ollama_catalog")

    # Apply capability filter & compute hardware fit
    enriched: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in results:
        mid = f"{item.get('registry')}:{item.get('id')}".lower()
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        caps = list(
            item.get("capabilities") or _infer_capabilities(item.get("name", ""))
        )
        if cap != "all" and cap not in caps:
            continue
        fit = compute_model_fit(
            str(item.get("name") or item.get("id") or ""),
            float(item.get("size_gb") or 4.0),
            hw_snapshot=snap,
        )
        if fits_hardware and not fit["fits"]:
            continue
        row = dict(item)
        row["capabilities"] = caps
        row["fit"] = fit
        enriched.append(row)

    # Sort by downloads descending while preserving balanced mix
    enriched.sort(key=lambda r: int(r.get("downloads") or 0), reverse=True)
    enriched = enriched[: max(1, min(int(limit), 60))]

    return {
        "success": True,
        "offline": not online,
        "sources": source_notes,
        "query": query,
        "registry": reg,
        "capability": cap,
        "fits_hardware": bool(fits_hardware),
        "count": len(enriched),
        "models": enriched,
    }


def get_model_detail(
    model_id: str,
    *,
    registry: str = "huggingface",
    hw_snapshot: Optional[Dict[str, Any]] = None,
    internet_enabled_fn: Optional[Callable[[], bool]] = None,
    allow_private: bool = False,
) -> Dict[str, Any]:
    """Fetches detailed quantization variants, split shard lists, mmproj files, and hardware fit."""
    mid = (model_id or "").strip()
    if not mid:
        return {"success": False, "error": "model_id is required."}
    reg = (registry or "huggingface").strip().lower()
    check_net = internet_enabled_fn or internet_service.is_internet_enabled
    online = bool(check_net())

    snap = hw_snapshot
    if snap is None:
        if __package__:
            from . import hardware_deep_probe
        else:
            import hardware_deep_probe  # type: ignore[no-redef]
        snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)

    # Ollama catalog detail
    if reg == "ollama":
        found = next(
            (m for m in CURATED_OLLAMA_CATALOG if m["id"].lower() == mid.lower()), None
        )
        if found is None:
            found = {
                "id": mid,
                "name": mid,
                "registry": "ollama",
                "params": _infer_param_label(mid),
                "size_gb": 4.7,
                "downloads": 0,
                "capabilities": _infer_capabilities(mid),
                "arch": "llama",
                "num_layers": 32,
                "native_ctx": 8192,
                "desc": f"Ollama library model {mid}",
                "quantizations": [
                    {
                        "quant": "Q4_K_M",
                        "tag": mid,
                        "size_gb": 4.7,
                        "size_bytes": int(4.7 * (1024**3)),
                        "shard_count": 1,
                        "shards": [],
                    }
                ],
            }
        detail = dict(found)
        detail["mmproj_files"] = []
        detail["default_runtime"] = "ollama"
        for q in detail.get("quantizations", []):
            q["fit"] = compute_model_fit(
                detail["name"],
                float(q.get("size_gb") or detail.get("size_gb") or 4.0),
                hw_snapshot=snap,
            )
        detail["fit"] = (
            detail["quantizations"][0]["fit"]
            if detail.get("quantizations")
            else compute_model_fit(
                detail["name"], float(detail.get("size_gb") or 4.0), hw_snapshot=snap
            )
        )
        return {"success": True, "offline": not online, "model": detail}

    # Hugging Face GGUF detail
    # Validate repo_id characters strictly (owner/repo)
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", mid):
        return {
            "success": False,
            "error": "Invalid Hugging Face repository identifier.",
        }

    cache = _load_hub_cache()
    cache_key = f"hf_detail:{mid.lower()}"
    cached = cache.get("details", {}).get(cache_key)
    now = time.time()
    detail_data: Optional[Dict[str, Any]] = None

    if (
        isinstance(cached, dict)
        and (now - float(cached.get("ts", 0))) < HUB_CACHE_TTL_SECONDS
    ):
        detail_data = dict(cached["detail"])
    elif online:
        try:
            tree_url = f"https://huggingface.co/api/models/{mid}/tree/main"
            tree_entries = _fetch_hub_json(
                tree_url,
                timeout=10.0,
                internet_enabled_fn=check_net,
                allow_private=allow_private,
            )
            if isinstance(tree_entries, list):
                quants, mmprojs = _group_hf_gguf_files(mid, tree_entries)
                arch_spec = model_resource_manager.resolve_model_arch(mid)
                detail_data = {
                    "id": mid,
                    "name": mid,
                    "registry": "huggingface",
                    "params": _infer_param_label(mid),
                    "arch": arch_spec.arch,
                    "num_layers": arch_spec.num_layers,
                    "native_ctx": arch_spec.native_ctx,
                    "capabilities": _infer_capabilities(mid)
                    + (
                        ["vision"]
                        if mmprojs and "vision" not in _infer_capabilities(mid)
                        else []
                    ),
                    "quantizations": quants,
                    "mmproj_files": mmprojs,
                    "default_runtime": "llama.cpp",
                }
                cache.setdefault("details", {})[cache_key] = {
                    "ts": now,
                    "detail": detail_data,
                }
                _save_hub_cache(cache)
        except Exception:
            detail_data = None

    if detail_data is None:
        # Fallback to stale cache or curated HF fallback
        if isinstance(cached, dict) and isinstance(cached.get("detail"), dict):
            detail_data = dict(cached["detail"])
        else:
            fallback = next(
                (
                    m
                    for m in CURATED_HF_FALLBACK_CATALOG
                    if m["id"].lower() == mid.lower()
                ),
                None,
            )
            if fallback:
                detail_data = json.loads(json.dumps(fallback))
                detail_data["default_runtime"] = "llama.cpp"
            else:
                return {
                    "success": False,
                    "offline": not online,
                    "error": "Model detail unavailable offline (not cached)."
                    if not online
                    else f"Could not fetch Hugging Face metadata for '{mid}'.",
                }

    for q in detail_data.get("quantizations", []):
        q["fit"] = compute_model_fit(
            detail_data["name"], float(q.get("size_gb") or 4.0), hw_snapshot=snap
        )
    if detail_data.get("quantizations"):
        detail_data["fit"] = detail_data["quantizations"][0]["fit"]
    else:
        detail_data["fit"] = compute_model_fit(
            detail_data["name"],
            float(detail_data.get("size_gb") or 4.0),
            hw_snapshot=snap,
        )

    return {"success": True, "offline": not online, "model": detail_data}


# ---------------------------------------------------------------------------
# Persistent Local GGUF Indexer (~/.pai/gguf_index.json)
# ---------------------------------------------------------------------------


def detect_known_external_folders() -> List[Dict[str, Any]]:
    """Detects common external GGUF directories such as LM Studio (~/.lmstudio/models)."""
    home = Path.home()
    candidates = [
        ("LM Studio", home / ".lmstudio" / "models"),
        ("LM Studio Cache", home / ".cache" / "lm-studio" / "models"),
        ("HUGUR GGUF", _get_pai_home() / "models" / "gguf"),
    ]
    detected: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for label, path in candidates:
        try:
            if not path.is_dir() or ingest._is_symlink_or_reparse(str(path)):
                continue
            norm = str(path.resolve())
            if norm.lower() in seen:
                continue
            seen.add(norm.lower())
            detected.append(
                {
                    "label": label,
                    "path": norm,
                    "exists": True,
                }
            )
        except OSError:
            continue
    return detected


def _validate_watch_folder_path(folder_path: str) -> Tuple[bool, str, Optional[Path]]:
    raw = (folder_path or "").strip()
    if not raw:
        return False, "Watch folder path cannot be empty.", None
    if any(ord(c) < 32 for c in raw):
        return False, "Control characters rejected in folder path.", None
    if ingest.has_ads_colon(raw) or ingest.is_reserved_device_name(Path(raw).name):
        return False, "Reserved device or alternate data stream path rejected.", None
    if ingest._is_symlink_or_reparse(raw):
        return False, "Symlink or reparse point watch folder rejected.", None
    p = Path(raw)
    if not p.exists() or not p.is_dir():
        return False, f"Directory does not exist: {raw}", None
    try:
        resolved = p.resolve()
    except OSError as exc:
        return False, f"Could not resolve directory: {exc}", None
    if ingest._is_symlink_or_reparse(str(resolved)):
        return False, "Symlink or reparse point watch folder rejected.", None
    return True, "", resolved


_INDEX_STATE_CACHE_MAX = 32
_INDEX_STATE_CACHE_LOCK = threading.Lock()
_INDEX_STATE_CACHE: OrderedDict[Tuple[str, int, int], Dict[str, Any]] = OrderedDict()


def _clone_index_state(state: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(state)
    wfs = state.get("watch_folders")
    if isinstance(wfs, list):
        out["watch_folders"] = [dict(w) if isinstance(w, dict) else w for w in wfs]
    models = state.get("models")
    if isinstance(models, dict):
        cloned_models: Dict[str, Any] = {}
        for k, m in models.items():
            if isinstance(m, dict):
                mc = dict(m)
                if isinstance(mc.get("shard_paths"), list):
                    mc["shard_paths"] = list(mc["shard_paths"])
                cloned_models[k] = mc
            else:
                cloned_models[k] = m
        out["models"] = cloned_models
    prefs = state.get("runtime_prefs")
    if isinstance(prefs, dict):
        out["runtime_prefs"] = dict(prefs)
    return out


class LocalGGUFIndexer:
    """Incremental, symlink-safe persistent GGUF indexer stored at ~/.pai/gguf_index.json."""

    def __init__(
        self,
        index_path: Optional[Path] = None,
        *,
        max_depth: int = MAX_SCAN_DEPTH,
        max_files: int = MAX_INDEX_FILES,
    ) -> None:
        self.index_path = index_path
        self.max_depth = max(1, int(max_depth))
        self.max_files = max(1, int(max_files))
        self._lock = threading.RLock()
        self._reindex_lock = threading.Lock()

    def _get_index_path(self) -> Path:
        return self.index_path if self.index_path is not None else get_gguf_index_path()

    def _load_state(self) -> Dict[str, Any]:
        with self._lock:
            p = self._get_index_path()
            if p.is_file():
                try:
                    st = p.stat()
                    try:
                        resolved_key = str(p.resolve())
                    except OSError:
                        resolved_key = str(p)
                    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    cache_key = (resolved_key, mtime_ns, st.st_size)
                    with _INDEX_STATE_CACHE_LOCK:
                        cached = _INDEX_STATE_CACHE.get(cache_key)
                        if cached is not None:
                            _INDEX_STATE_CACHE.move_to_end(cache_key)
                            return _clone_index_state(cached)

                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("version", 1)
                        data.setdefault("watch_folders", [])
                        data.setdefault("models", {})
                        data.setdefault("runtime_prefs", {})
                        with _INDEX_STATE_CACHE_LOCK:
                            for old_key in [
                                k for k in _INDEX_STATE_CACHE if k[0] == resolved_key
                            ]:
                                _INDEX_STATE_CACHE.pop(old_key, None)
                            _INDEX_STATE_CACHE[cache_key] = _clone_index_state(data)
                            _INDEX_STATE_CACHE.move_to_end(cache_key)
                            while len(_INDEX_STATE_CACHE) > _INDEX_STATE_CACHE_MAX:
                                _INDEX_STATE_CACHE.popitem(last=False)
                        return data
                except Exception:
                    pass
            return {
                "version": 1,
                "watch_folders": [],
                "models": {},
                "runtime_prefs": {},
                "last_scan_ts": 0.0,
            }

    def _save_state(self, state: Dict[str, Any]) -> None:
        with self._lock:
            p = self._get_index_path()
            _atomic_write_json(p, state)
            try:
                st = p.stat()
                try:
                    resolved_key = str(p.resolve())
                except OSError:
                    resolved_key = str(p)
                mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                cache_key = (resolved_key, mtime_ns, st.st_size)
                cached_copy = _clone_index_state(state)
                cached_copy.setdefault("version", 1)
                cached_copy.setdefault("watch_folders", [])
                cached_copy.setdefault("models", {})
                cached_copy.setdefault("runtime_prefs", {})
                with _INDEX_STATE_CACHE_LOCK:
                    for old_key in [
                        k for k in _INDEX_STATE_CACHE if k[0] == resolved_key
                    ]:
                        _INDEX_STATE_CACHE.pop(old_key, None)
                    _INDEX_STATE_CACHE[cache_key] = cached_copy
                    _INDEX_STATE_CACHE.move_to_end(cache_key)
                    while len(_INDEX_STATE_CACHE) > _INDEX_STATE_CACHE_MAX:
                        _INDEX_STATE_CACHE.popitem(last=False)
            except OSError:
                pass

    def list_watch_folders(self) -> List[Dict[str, Any]]:
        with self._lock:
            state = self._load_state()
            folders = []
            models = state.get("models", {})
            for wf in state.get("watch_folders", []):
                wf_path = str(wf.get("path") or "")
                count = sum(
                    1 for m in models.values() if m.get("watch_folder") == wf_path
                )
                folders.append(
                    {
                        "path": wf_path,
                        "label": wf.get("label") or Path(wf_path).name or wf_path,
                        "added_at": wf.get("added_at", 0.0),
                        "model_count": count,
                        "exists": Path(wf_path).is_dir(),
                    }
                )
            return folders

    def add_watch_folder(
        self,
        folder_path: str,
        *,
        label: str = "",
        scan_now: bool = True,
        hw_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ok, err, resolved = _validate_watch_folder_path(folder_path)
        if not ok or resolved is None:
            return {"success": False, "error": err}

        norm = str(resolved)
        with self._lock:
            state = self._load_state()
            existing = state.get("watch_folders", [])
            if len(existing) >= MAX_WATCH_FOLDERS and not any(
                w.get("path") == norm for w in existing
            ):
                return {
                    "success": False,
                    "error": f"Maximum watch folder limit ({MAX_WATCH_FOLDERS}) reached.",
                }
            if not any(w.get("path") == norm for w in existing):
                existing.append(
                    {
                        "path": norm,
                        "label": (label or resolved.name or norm).strip(),
                        "added_at": time.time(),
                    }
                )
                state["watch_folders"] = existing
                self._save_state(state)

        scan_stats = None
        if scan_now:
            scan_stats = self.reindex(folders=[norm], hw_snapshot=hw_snapshot)
        return {
            "success": True,
            "path": norm,
            "watch_folders": self.list_watch_folders(),
            "scan": scan_stats,
        }

    def remove_watch_folder(self, folder_path: str) -> Dict[str, Any]:
        """Unlinks a watch folder and removes its index records ONLY — NEVER deletes files on disk."""
        raw = (folder_path or "").strip()
        if not raw:
            return {"success": False, "error": "Folder path is required."}
        try:
            norm = str(Path(raw).resolve())
        except OSError:
            norm = raw

        norm_targets = {os.path.normcase(raw), os.path.normcase(norm)}
        with self._lock:
            state = self._load_state()
            before_wf = len(state.get("watch_folders", []))
            state["watch_folders"] = [
                w
                for w in state.get("watch_folders", [])
                if os.path.normcase(str(w.get("path") or "")) not in norm_targets
            ]
            removed_models = 0
            new_models: Dict[str, Any] = {}
            for k, m in state.get("models", {}).items():
                if os.path.normcase(str(m.get("watch_folder") or "")) in norm_targets:
                    removed_models += 1
                else:
                    new_models[k] = m
            state["models"] = new_models
            self._save_state(state)

        return {
            "success": True,
            "removed": len(state["watch_folders"]) < before_wf,
            "removed_index_records": removed_models,
            "watch_folders": self.list_watch_folders(),
        }

    def set_model_runtime(self, model_name: str, runtime: str) -> Dict[str, Any]:
        rt = (runtime or "").strip().lower()
        if rt not in ("llama.cpp", "ollama"):
            return {
                "success": False,
                "error": "Runtime must be 'llama.cpp' or 'ollama'.",
            }
        key = (model_name or "").strip().lower()
        if not key:
            return {"success": False, "error": "Model name is required."}
        with self._lock:
            state = self._load_state()
            state.setdefault("runtime_prefs", {})[key] = rt
            for m in state.get("models", {}).values():
                if (
                    str(m.get("name", "")).lower() == key
                    or str(m.get("path", "")).lower() == key
                ):
                    m["preferred_runtime"] = rt
            self._save_state(state)
        return {"success": True, "model": model_name, "runtime": rt}

    def get_model_runtime(self, model_name: str, default: str = "llama.cpp") -> str:
        key = (model_name or "").strip().lower()
        with self._lock:
            state = self._load_state()
            pref = state.get("runtime_prefs", {}).get(key)
            if pref in ("llama.cpp", "ollama"):
                return pref
        return default

    def _safe_walk_gguf(self, root: Path) -> Tuple[List[Path], int, bool]:
        """Bounded, symlink-safe recursive directory traversal returning (.gguf paths, skipped_symlinks, capped)."""
        return local_sidecars._walk_safe_gguf_files(
            root,
            max_depth=self.max_depth,
            max_files=self.max_files,
            is_symlink_fn=ingest._is_symlink_or_reparse,
        )

    def reindex(
        self,
        *,
        folders: Optional[Sequence[str]] = None,
        force: bool = False,
        hw_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Incrementally scans watch folders by (mtime_ns, size), parses new/changed GGUF headers, and computes fit."""

        def _norm_folder_key(folder_str: str) -> str:
            try:
                return os.path.normcase(str(Path(folder_str).resolve()))
            except OSError:
                return os.path.normcase(folder_str)

        t0 = time.time()
        with self._reindex_lock:
            # Phase 1: Brief locked snapshot of current watch folders and indexed models.
            with self._lock:
                state = self._load_state()
                watch_list = [
                    str(w.get("path") or "")
                    for w in state.get("watch_folders", [])
                    if w.get("path")
                ]
                pre_scan_watch_norm = {_norm_folder_key(wf) for wf in watch_list}
                target_folders = list(folders) if folders is not None else watch_list
                snapshot_models: Dict[str, Dict[str, Any]] = {
                    k: dict(v)
                    for k, v in state.get("models", {}).items()
                    if isinstance(v, dict)
                }

            # Phase 2: Unlocked disk traversal, stat calls, and GGUF header parsing.
            parsed_count = 0
            skipped_unchanged = 0
            skipped_symlinks = 0
            invalid_count = 0
            capped_any = False

            seen_paths_in_targets: set[str] = set()
            updated_models: Dict[str, Dict[str, Any]] = {}

            for wf_str in target_folders:
                ok, _err, wf_res = _validate_watch_folder_path(wf_str)
                if not ok or wf_res is None:
                    continue
                wf_norm = str(wf_res)
                gguf_files, sk_sym, was_capped = self._safe_walk_gguf(wf_res)
                skipped_symlinks += sk_sym
                capped_any = capped_any or was_capped

                # Group by parent directory to associate mmproj files & split shards cleanly
                for bundle in local_sidecars.group_gguf_bundles(gguf_files):
                    gf = bundle.primary_path
                    shard_count = bundle.shard_count
                    shard_paths = [str(sp) for sp in bundle.shard_paths]
                    total_bytes = bundle.total_bytes
                    mmproj_path = bundle.mmproj_path
                    norm_p = str(gf)
                    seen_paths_in_targets.add(norm_p)
                    try:
                        st = gf.stat()
                    except OSError:
                        continue
                    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    prev = snapshot_models.get(norm_p)

                    if (
                        not force
                        and isinstance(prev, dict)
                        and prev.get("mtime_ns") == mtime_ns
                        and prev.get("size_bytes") == total_bytes
                        and prev.get("shard_count", 1) == shard_count
                        and prev.get("mmproj_path", "") == mmproj_path
                    ):
                        skipped_unchanged += 1
                        continue

                    meta = model_resource_manager.inspect_gguf_metadata(gf)
                    if not meta.get("valid"):
                        invalid_count += 1
                        continue

                    parsed_count += 1
                    display_name = bundle.base_name
                    quant = _extract_quant_from_filename(gf.name)
                    size_gb = round(total_bytes / (1024**3), 3)

                    updated_models[norm_p] = {
                        "id": display_name.lower(),
                        "name": display_name,
                        "gguf_name": str(meta.get("name") or display_name),
                        "path": norm_p,
                        "watch_folder": wf_norm,
                        "mtime_ns": mtime_ns,
                        "size_bytes": total_bytes,
                        "size_gb": size_gb,
                        "quantization": quant,
                        "arch": str(meta.get("arch") or "llama"),
                        "num_layers": int(meta.get("num_layers") or 32),
                        "native_ctx": int(meta.get("native_ctx") or 8192),
                        "num_heads": int(meta.get("num_heads") or 32),
                        "num_kv_heads": int(meta.get("num_kv_heads") or 8),
                        "shard_count": shard_count,
                        "shard_paths": shard_paths,
                        "mmproj_path": mmproj_path,
                        "has_vision": bool(mmproj_path)
                        or ("vision" in _infer_capabilities(display_name)),
                        "preferred_runtime": "llama.cpp",
                        "indexed_at": time.time(),
                    }

            # Phase 3: Re-acquire self._lock to merge scan results onto the latest state.
            target_set = {_norm_folder_key(wf_str) for wf_str in target_folders}
            with self._lock:
                latest_state = self._load_state()
                latest_watch_norm = {
                    _norm_folder_key(str(w.get("path") or ""))
                    for w in latest_state.get("watch_folders", [])
                    if w.get("path")
                }
                removed_during_scan = pre_scan_watch_norm - latest_watch_norm
                latest_models: Dict[str, Dict[str, Any]] = latest_state.get(
                    "models", {}
                )
                latest_runtime_prefs: Dict[str, str] = latest_state.get(
                    "runtime_prefs", {}
                )

                for norm_p, rec in updated_models.items():
                    wf_key = _norm_folder_key(str(rec.get("watch_folder") or ""))
                    if wf_key in removed_during_scan:
                        continue
                    name_key = str(rec.get("name") or "").lower()
                    path_key = str(rec.get("path") or norm_p).lower()
                    rec["preferred_runtime"] = (
                        latest_runtime_prefs.get(name_key)
                        or latest_runtime_prefs.get(path_key)
                        or "llama.cpp"
                    )
                    latest_models[norm_p] = rec

                # Prune deleted files belonging to scanned target folders
                pruned = 0
                for k in list(latest_models.keys()):
                    wf_key = _norm_folder_key(
                        str(latest_models[k].get("watch_folder") or "")
                    )
                    if wf_key in target_set and k not in seen_paths_in_targets:
                        latest_models.pop(k, None)
                        pruned += 1

                latest_state["models"] = latest_models
                latest_state["last_scan_ts"] = time.time()
                self._save_state(latest_state)

        models_with_fit = self.list_indexed_models(hw_snapshot=hw_snapshot)
        return {
            "success": True,
            "parsed": parsed_count,
            "skipped_unchanged": skipped_unchanged,
            "skipped_symlinks": skipped_symlinks,
            "invalid": invalid_count,
            "pruned": pruned,
            "capped": capped_any,
            "duration_ms": round((time.time() - t0) * 1000.0, 1),
            "total_models": len(models_with_fit),
            "models": models_with_fit,
        }

    def list_indexed_models(
        self,
        *,
        hw_snapshot: Optional[Dict[str, Any]] = None,
        include_fit: bool = True,
    ) -> List[Dict[str, Any]]:
        """Returns all indexed GGUF models, optionally enriched with live hardware fit matrix."""
        with self._lock:
            state = self._load_state()
            raw_models = [
                dict(m) for m in state.get("models", {}).values() if isinstance(m, dict)
            ]

        if not raw_models:
            return []

        if not include_fit:
            out: List[Dict[str, Any]] = []
            for m in raw_models:
                m["runtime"] = m.get("preferred_runtime") or "llama.cpp"
                m["external"] = True
                out.append(m)
            out.sort(key=lambda x: str(x.get("name", "")).lower())
            return out

        fit_rows = model_resource_manager.build_model_fit_matrix(
            raw_models, hw_snapshot=hw_snapshot
        )
        out: List[Dict[str, Any]] = []
        for idx, m in enumerate(raw_models):
            fit_raw = fit_rows[idx] if idx < len(fit_rows) else {}
            badge_info = _fit_badge_from_mode(
                str(fit_raw.get("fit_mode") or "CPU_RAM_ONLY")
            )
            num_layers = int(m.get("num_layers") or fit_raw.get("num_layers") or 32)
            ngl = min(num_layers, int(fit_raw.get("recommended_gpu_layers") or 0))
            m["fit"] = {
                "fit_mode": str(fit_raw.get("fit_mode") or "CPU_RAM_ONLY"),
                "fit_badge": badge_info["fit_badge"],
                "fit_level": badge_info["fit_level"],
                "fits": bool(badge_info["fits"] and fit_raw.get("allowed", True)),
                "allowed": bool(fit_raw.get("allowed", True)),
                "gpu_layers": ngl,
                "total_layers": num_layers,
                "recommended_ctx_size": int(
                    fit_raw.get("recommended_ctx_size") or m.get("native_ctx") or 4096
                ),
                "kv_cache_mb": round(float(fit_raw.get("kv_cache_mb") or 0.0), 1),
                "advisory": str(fit_raw.get("advisory") or ""),
            }
            m["runtime"] = m.get("preferred_runtime") or "llama.cpp"
            m["external"] = True
            out.append(m)

        out.sort(key=lambda x: str(x.get("name", "")).lower())
        return out

    def find_model_by_name(self, model_name: str) -> Optional[Dict[str, Any]]:
        target = (model_name or "").strip().lower()
        if not target:
            return None
        with self._lock:
            state = self._load_state()
            for m in state.get("models", {}).values():
                if not isinstance(m, dict):
                    continue
                if target in (
                    str(m.get("name", "")).lower(),
                    str(m.get("id", "")).lower(),
                    str(m.get("gguf_name", "")).lower(),
                    Path(str(m.get("path", ""))).stem.lower(),
                ):
                    return dict(m)
        return None


# ---------------------------------------------------------------------------
# Resumable Multi-File Download Manager (HTTP Range + SHA-256 + SSE)
# ---------------------------------------------------------------------------


ALLOWED_DOWNLOAD_EXTENSIONS: Tuple[str, ...] = (".gguf",)
_MAX_HUB_QUEUE_SUBSCRIBERS = 8


def _validate_download_path_syntax(path_str: str) -> Optional[str]:
    """Validate download destination path syntax; return an error string or None."""
    if not path_str or not path_str.strip():
        return "Download target directory cannot be empty."
    if any(ord(c) < 32 for c in path_str):
        return "Control characters rejected in download target directory."
    if ingest.has_ads_colon(path_str):
        return "Alternate data stream path rejected in download target directory."
    norm_parts = [
        pt for pt in path_str.replace("\\", "/").split("/") if pt not in ("", ".")
    ]
    for pt in norm_parts:
        if len(pt) == 2 and pt[1] == ":" and pt[0].isalpha():
            continue
        if pt == "..":
            return "Path traversal component rejected in download target directory."
        if ingest.is_reserved_device_name(pt):
            return "Reserved device name rejected in download target directory."
    return None


def _sanitize_download_filename(filename: str) -> str:
    raw = str(filename or "").strip()
    if (
        not raw
        or any(ord(c) < 32 for c in raw)
        or "/" in raw
        or "\\" in raw
        or ":" in raw
    ):
        raise ValueError(f"Invalid download filename: {filename!r}")
    base = Path(raw).name.strip()
    if not base or base in (".", "..") or base.startswith("."):
        raise ValueError(f"Invalid or hidden download filename rejected: {filename!r}")
    if ingest.is_reserved_device_name(base) or ingest.has_ads_colon(base):
        raise ValueError(f"Reserved filename rejected: {filename!r}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", base):
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    if not base or base.startswith("."):
        raise ValueError(f"Invalid or hidden download filename rejected: {filename!r}")
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_DOWNLOAD_EXTENSIONS or base.lower() == ext:
        raise ValueError(
            f"Unsupported download file extension for {filename!r}; "
            f"allowed: {', '.join(ALLOWED_DOWNLOAD_EXTENSIONS)}"
        )
    return base


class HubDownloadManager:
    """Resumable multi-file GGUF/mmproj download queue with HTTP Range resume, SHA-256 verification, and SSE events."""

    def __init__(
        self,
        *,
        queue_path: Optional[Path] = None,
        storage_root_fn: Optional[Callable[[], Path]] = None,
        internet_enabled_fn: Optional[Callable[[], bool]] = None,
        indexer: Optional[LocalGGUFIndexer] = None,
        allow_private_for_tests: bool = False,
        max_subscribers: int = _MAX_HUB_QUEUE_SUBSCRIBERS,
    ) -> None:
        self._queue_path = queue_path
        self._storage_root_fn = storage_root_fn
        self._internet_enabled_fn = (
            internet_enabled_fn or internet_service.is_internet_enabled
        )
        self._indexer = indexer
        self._allow_private = bool(allow_private_for_tests)
        self._max_subscribers = max(1, int(max_subscribers))
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._controls: Dict[str, Dict[str, threading.Event]] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._restart_requested: set[str] = set()
        self._subscribers: List[queue.Queue] = []
        self._load_queue()

    def _get_queue_path(self) -> Path:
        return (
            self._queue_path
            if self._queue_path is not None
            else get_download_queue_path()
        )

    def _get_storage_root(self) -> Path:
        if callable(self._storage_root_fn):
            return Path(self._storage_root_fn())
        return _get_pai_home() / "models"

    def _get_default_target_dir_path(self) -> Path:
        return self._get_storage_root() / "gguf"

    def _get_allowed_target_roots(self) -> List[Tuple[Path, Path]]:
        """Return deduplicated (raw_root, resolved_root) pairs for approved model roots."""
        candidates: List[Path] = [self._get_storage_root()]
        if self._indexer is not None:
            try:
                for wf in self._indexer.list_watch_folders() or []:
                    wf_str = str(wf.get("path") or "").strip()
                    if not wf_str:
                        continue
                    ok, _err, wf_res = _validate_watch_folder_path(wf_str)
                    if ok and wf_res is not None:
                        candidates.append(Path(wf_str))
            except Exception:
                pass

        roots: List[Tuple[Path, Path]] = []
        seen: set[str] = set()
        for cand in candidates:
            try:
                raw_expanded = Path(os.path.expanduser(str(cand)))
                if os.path.lexists(str(raw_expanded)) and ingest._is_symlink_or_reparse(
                    str(raw_expanded)
                ):
                    continue
                resolved = raw_expanded.resolve()
                if os.path.lexists(str(resolved)) and ingest._is_symlink_or_reparse(
                    str(resolved)
                ):
                    continue
                key = os.path.normcase(os.path.normpath(str(resolved)))
                if key not in seen:
                    seen.add(key)
                    roots.append((raw_expanded, resolved))
            except OSError:
                continue
        return roots

    @staticmethod
    def _has_symlink_ancestor_between(
        root_raw: Path,
        root_res: Path,
        raw_target: Path,
        resolved_target: Path,
    ) -> bool:
        """Return True if raw_target or any component from matched root down to target is a symlink/reparse."""
        try:
            if os.path.lexists(str(raw_target)) and ingest._is_symlink_or_reparse(
                str(raw_target)
            ):
                return True
        except OSError:
            return True

        raw_norm = Path(os.path.abspath(str(raw_target)))
        root_raw_norm = Path(os.path.abspath(str(root_raw)))
        root_res_norm = Path(os.path.abspath(str(root_res)))

        matched_base: Optional[Path] = None
        rel_parts: Tuple[str, ...] = ()
        for base_cand in (root_res_norm, root_raw_norm):
            try:
                rel_parts = raw_norm.relative_to(base_cand).parts
                matched_base = base_cand
                break
            except ValueError:
                continue

        if matched_base is not None:
            cur = matched_base
            for part in rel_parts:
                cur = cur / part
                try:
                    if os.path.lexists(str(cur)) and ingest._is_symlink_or_reparse(
                        str(cur)
                    ):
                        return True
                except OSError:
                    return True
        else:
            # raw_norm may differ lexically from root_res_norm/root_raw_norm either
            # because it traverses an external symlink/reparse point (must reject)
            # or because of a non-symlink OS path alias such as a Windows 8.3 short
            # name (e.g. RUNNER~1 vs runneradmin). Walk every existing ancestor of
            # raw_norm outside the approved root's own ancestor chain and reject if
            # any component is a symlink or reparse point.
            root_ancestors = {
                os.path.normcase(str(anc))
                for base in (root_raw_norm, root_res_norm)
                for anc in (base, *base.parents)
            }
            for anc in (raw_norm, *raw_norm.parents):
                if os.path.normcase(str(anc)) in root_ancestors:
                    break
                try:
                    if os.path.lexists(str(anc)) and ingest._is_symlink_or_reparse(
                        str(anc)
                    ):
                        return True
                except OSError:
                    return True

        try:
            res_parts = resolved_target.relative_to(root_res).parts
        except ValueError:
            return True
        cur_res = root_res
        for part in res_parts:
            cur_res = cur_res / part
            try:
                if os.path.lexists(str(cur_res)) and ingest._is_symlink_or_reparse(
                    str(cur_res)
                ):
                    return True
            except OSError:
                return True

        return False

    def validate_target_dir(
        self, target_dir: Optional[str]
    ) -> Tuple[bool, str, Optional[Path]]:
        """Validate target_dir against approved model storage roots and watch folders without creating directories."""
        if target_dir is None:
            raw_storage = self._get_storage_root()
            raw_default = self._get_default_target_dir_path()
            try:
                storage_res = raw_storage.resolve()
                default_res = raw_default.resolve()
            except OSError as exc:
                return False, f"Invalid default download directory: {exc}", None
            if os.path.lexists(str(raw_storage)) and ingest._is_symlink_or_reparse(
                str(raw_storage)
            ):
                return (
                    False,
                    "Symlink or reparse point model storage root rejected.",
                    None,
                )
            if self._has_symlink_ancestor_between(
                raw_storage, storage_res, raw_default, default_res
            ):
                return (
                    False,
                    "Symlink or reparse point rejected in default download directory.",
                    None,
                )
            return True, "", default_res

        if not isinstance(target_dir, str):
            return False, "Download target directory must be a string.", None

        raw = target_dir.strip()
        if not raw:
            return self.validate_target_dir(None)

        syntax_err = _validate_download_path_syntax(raw)
        if syntax_err is not None:
            return False, syntax_err, None

        raw_path = Path(os.path.expanduser(raw))
        if not raw_path.is_absolute():
            return False, "Download target directory must be an absolute path.", None

        if os.path.lexists(str(raw_path)) and ingest._is_symlink_or_reparse(
            str(raw_path)
        ):
            return False, "Symlinked target download directory rejected.", None

        try:
            resolved = raw_path.resolve()
        except OSError as exc:
            return False, f"Invalid download target directory: {exc}", None

        allowed_roots = self._get_allowed_target_roots()
        matched_pair: Optional[Tuple[Path, Path]] = None
        for root_raw, root_res in allowed_roots:
            try:
                if resolved.is_relative_to(root_res):
                    matched_pair = (root_raw, root_res)
                    break
            except (ValueError, OSError):
                continue

        if matched_pair is None:
            return (
                False,
                "Access denied: target_dir is outside approved model storage roots and watch folders.",
                None,
            )

        root_raw, root_res = matched_pair
        if self._has_symlink_ancestor_between(root_raw, root_res, raw_path, resolved):
            return (
                False,
                "Symlink or reparse point ancestor rejected in target download directory.",
                None,
            )

        return True, "", resolved

    def _load_queue(self) -> None:
        p = self._get_queue_path()
        if not p.is_file():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for job in data:
                    if isinstance(job, dict) and job.get("job_id"):
                        # Any job that was mid-download when app closed becomes paused (resumable!)
                        if job.get("status") in ("downloading", "verifying"):
                            job["status"] = "paused"
                        self._jobs[str(job["job_id"])] = job
        except Exception:
            pass

    def _save_queue(self) -> None:
        try:
            with self._lock:
                jobs_list = list(self._jobs.values())
            _atomic_write_json(self._get_queue_path(), jobs_list)
        except Exception:
            pass

    def subscribe(self) -> Optional[queue.Queue]:
        with self._lock:
            if len(self._subscribers) >= self._max_subscribers:
                return None
            q: queue.Queue = queue.Queue(maxsize=128)
            self._subscribers.append(q)
            return q

    def unsubscribe(self, q: Optional[queue.Queue]) -> None:
        if q is None:
            return
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def active_subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def _emit_event(
        self,
        event_type: str,
        job: Dict[str, Any],
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        payload = {
            "type": event_type,
            "job": self._public_job(job),
            "ts": time.time(),
        }
        if extra:
            payload.update(extra)
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass

    @staticmethod
    def _public_job(job: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(json.dumps(job))

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            jobs = [self._public_job(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: float(j.get("created_at", 0.0)), reverse=True)
        return jobs

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._public_job(j) if j else None

    def enqueue(
        self,
        *,
        model_id: str,
        files: Sequence[Dict[str, Any]],
        registry: str = "huggingface",
        quantization: str = "",
        runtime: str = "llama.cpp",
        target_dir: Optional[str] = None,
        auto_start: bool = True,
    ) -> Dict[str, Any]:
        if not self._internet_enabled_fn():
            return {
                "success": False,
                "error": "Internet access is disabled (Air-Gap Mode).",
            }
        if not model_id or not files:
            return {
                "success": False,
                "error": "model_id and at least one file are required.",
            }

        ok_dir, dir_err, dest_res = self.validate_target_dir(target_dir)
        if not ok_dir or dest_res is None:
            return {
                "success": False,
                "error": dir_err or "Invalid target download directory.",
            }

        prepared_files: List[Dict[str, Any]] = []
        total_bytes = 0
        for f in files:
            url = str(f.get("url") or "").strip()
            try:
                validate_hub_url(url, allow_private=self._allow_private)
            except Exception as exc:
                return {
                    "success": False,
                    "error": f"URL rejected by security policy: {exc}",
                }
            try:
                safe_name = _sanitize_download_filename(
                    str(f.get("filename") or Path(urllib.parse.urlsplit(url).path).name)
                )
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            raw_final = dest_res / safe_name
            if os.path.lexists(str(raw_final)) and ingest._is_symlink_or_reparse(
                str(raw_final)
            ):
                return {
                    "success": False,
                    "error": "Symlink or reparse point rejected at download destination.",
                }
            final_path = raw_final.resolve()
            if not final_path.is_relative_to(dest_res):
                return {
                    "success": False,
                    "error": "Path traversal rejected in download destination.",
                }
            part_path = final_path.with_name(final_path.name + ".part")
            if os.path.lexists(str(part_path)) and ingest._is_symlink_or_reparse(
                str(part_path)
            ):
                return {
                    "success": False,
                    "error": "Symlink or reparse point rejected at partial download path.",
                }
            sz = max(0, int(f.get("size_bytes") or 0))
            total_bytes += sz
            prepared_files.append(
                {
                    "filename": safe_name,
                    "url": url,
                    "size_bytes": sz,
                    "downloaded_bytes": part_path.stat().st_size
                    if part_path.is_file()
                    else 0,
                    "sha256_expected": str(
                        f.get("sha256") or f.get("sha256_expected") or ""
                    )
                    .strip()
                    .lower(),
                    "sha256_actual": "",
                    "sha256_verified": False,
                    "is_mmproj": bool(
                        f.get("is_mmproj") or "mmproj" in safe_name.lower()
                    ),
                    "part_path": str(part_path),
                    "final_path": str(final_path),
                    "status": "queued",
                    "error": "",
                }
            )

        dest_res.mkdir(parents=True, exist_ok=True)

        job_id = f"dl-{uuid.uuid4().hex[:10]}"
        now = time.time()
        job: Dict[str, Any] = {
            "job_id": job_id,
            "model_id": model_id.strip(),
            "registry": registry,
            "quantization": quantization,
            "runtime": runtime if runtime in ("llama.cpp", "ollama") else "llama.cpp",
            "target_dir": str(dest_res),
            "status": "queued",
            "files": prepared_files,
            "total_bytes": total_bytes,
            "downloaded_bytes": sum(f["downloaded_bytes"] for f in prepared_files),
            "progress_pct": 0.0,
            "speed_bps": 0,
            "error": "",
            "created_at": now,
            "updated_at": now,
        }

        with self._lock:
            self._jobs[job_id] = job
            self._controls[job_id] = {
                "pause": threading.Event(),
                "cancel": threading.Event(),
            }
        self._save_queue()
        self._emit_event("queued", job)

        if auto_start:
            self._start_worker(job_id)

        return {"success": True, "job": self._public_job(job)}

    def _start_worker(self, job_id: str) -> None:
        with self._lock:
            existing = self._threads.get(job_id)
            if existing is not None and existing.is_alive():
                return
            ctrl = {"pause": threading.Event(), "cancel": threading.Event()}
            self._controls[job_id] = ctrl
            t = threading.Thread(
                target=self._run_job,
                args=(job_id, ctrl),
                name=f"hub-dl-{job_id}",
                daemon=True,
            )
            self._threads[job_id] = t
            t.start()

    def pause(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            self._restart_requested.discard(job_id)
            ctrl = self._controls.setdefault(
                job_id, {"pause": threading.Event(), "cancel": threading.Event()}
            )
            ctrl["pause"].set()
            if job["status"] in ("queued", "downloading"):
                job["status"] = "paused"
                job["updated_at"] = time.time()
                self._save_queue()
                self._emit_event("paused", job)
            return {"success": True, "job": self._public_job(job)}

    def resume(self, job_id: str) -> Dict[str, Any]:
        if not self._internet_enabled_fn():
            return {
                "success": False,
                "error": "Internet access is disabled (Air-Gap Mode).",
            }
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            if job["status"] == "completed":
                return {"success": True, "job": self._public_job(job)}
            job["status"] = "queued"
            job["error"] = ""
            job["updated_at"] = time.time()
            self._save_queue()

            existing = self._threads.get(job_id)
            if existing is not None and existing.is_alive():
                ctrl = self._controls.get(job_id)
                if ctrl is not None and not ctrl["cancel"].is_set():
                    ctrl["pause"].clear()
                self._restart_requested.add(job_id)
            else:
                self._restart_requested.discard(job_id)
                self._start_worker(job_id)
            return {"success": True, "job": self._public_job(job)}

    def cancel(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            self._restart_requested.discard(job_id)
            ctrl = self._controls.setdefault(
                job_id, {"pause": threading.Event(), "cancel": threading.Event()}
            )
            ctrl["cancel"].set()
            job["status"] = "cancelled"
            job["updated_at"] = time.time()
            # Clean up partial .part files on explicit cancel
            for f in job.get("files", []):
                pp = Path(f.get("part_path", ""))
                if pp.is_file() and pp.name.endswith(".part"):
                    try:
                        pp.unlink()
                    except OSError:
                        pass
            self._save_queue()
            self._emit_event("cancelled", job)
            return {"success": True, "job": self._public_job(job)}

    def remove(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            if job["status"] in ("downloading", "verifying"):
                return {
                    "success": False,
                    "error": "Pause or cancel active download before removing.",
                }
            self._restart_requested.discard(job_id)
            self._jobs.pop(job_id, None)
            self._controls.pop(job_id, None)
            self._save_queue()
        return {"success": True, "removed": job_id}

    def wait_for_job(
        self, job_id: str, timeout: float = 30.0
    ) -> Optional[Dict[str, Any]]:
        """Helper for tests and synchronous callers to await a worker thread."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                t = self._threads.get(job_id)
            if t is None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            t.join(timeout=remaining)
            with self._lock:
                next_t = self._threads.get(job_id)
            if next_t is None or (next_t is t and not t.is_alive()):
                break
        return self.get_job(job_id)

    def _recalc_job_progress(self, job: Dict[str, Any]) -> None:
        total = sum(
            max(int(f.get("size_bytes") or 0), int(f.get("downloaded_bytes") or 0))
            for f in job["files"]
        )
        dl = sum(int(f.get("downloaded_bytes") or 0) for f in job["files"])
        job["total_bytes"] = total
        job["downloaded_bytes"] = dl
        job["progress_pct"] = round((dl / total) * 100.0, 2) if total > 0 else 0.0
        job["updated_at"] = time.time()

    def _run_job(
        self, job_id: str, ctrl: Optional[Dict[str, threading.Event]] = None
    ) -> None:
        job: Optional[Dict[str, Any]] = None
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if not job:
                    return
                if ctrl is None:
                    ctrl = self._controls.setdefault(
                        job_id,
                        {"pause": threading.Event(), "cancel": threading.Event()},
                    )
                if ctrl["cancel"].is_set():
                    return
                if ctrl["pause"].is_set():
                    job["status"] = "paused"
                    job["updated_at"] = time.time()
                    should_pause = True
                else:
                    job["status"] = "downloading"
                    job["error"] = ""
                    job["updated_at"] = time.time()
                    should_pause = False
            if should_pause:
                self._save_queue()
                self._emit_event("paused", job)
                return
            self._save_queue()
            self._emit_event("started", job)

            for f in job["files"]:
                if f.get("status") == "completed" and Path(f["final_path"]).is_file():
                    continue
                if ctrl["cancel"].is_set():
                    return
                if ctrl["pause"].is_set():
                    with self._lock:
                        if ctrl["cancel"].is_set():
                            return
                        if ctrl["pause"].is_set():
                            job["status"] = "paused"
                            job["updated_at"] = time.time()
                            should_pause = True
                        else:
                            job["status"] = "downloading"
                            job["updated_at"] = time.time()
                            self._restart_requested.discard(job_id)
                            should_pause = False
                    if should_pause:
                        self._save_queue()
                        self._emit_event("paused", job)
                        return

                if not self._internet_enabled_fn():
                    raise PermissionError(
                        "Internet access disabled during download (Air-Gap Mode)."
                    )

                url = f["url"]
                validate_hub_url(url, allow_private=self._allow_private)

                part_path = Path(f["part_path"])
                final_path = Path(f["final_path"])
                part_path.parent.mkdir(parents=True, exist_ok=True)

                existing_offset = part_path.stat().st_size if part_path.is_file() else 0
                headers = {"User-Agent": "HUGUR-ModelHub/1.5"}
                if existing_offset > 0:
                    headers["Range"] = f"bytes={existing_offset}-"

                req = urllib.request.Request(url, headers=headers, method="GET")
                f["status"] = "downloading"
                last_emit = 0.0
                speed_t0 = time.time()
                speed_bytes = 0

                opener = _build_hub_opener(allow_private=self._allow_private)
                with opener.open(req, timeout=30.0) as resp:
                    status_code = getattr(resp, "status", 200)
                    resp_headers = getattr(resp, "headers", {}) or {}
                    content_len_raw = resp_headers.get("Content-Length")
                    content_len = (
                        int(content_len_raw)
                        if content_len_raw and str(content_len_raw).isdigit()
                        else 0
                    )

                    if status_code == 206 and existing_offset > 0:
                        mode = "ab"
                        if content_len > 0:
                            f["size_bytes"] = existing_offset + content_len
                    else:
                        # Server did not honor Range or fresh download: start cleanly from byte 0
                        existing_offset = 0
                        mode = "wb"
                        if content_len > 0:
                            f["size_bytes"] = content_len

                    f["downloaded_bytes"] = existing_offset
                    self._recalc_job_progress(job)

                    with part_path.open(mode) as out_fp:
                        while True:
                            if ctrl["cancel"].is_set():
                                return
                            if ctrl["pause"].is_set():
                                out_fp.flush()
                                with self._lock:
                                    if ctrl["cancel"].is_set():
                                        return
                                    if ctrl["pause"].is_set():
                                        f["status"] = "paused"
                                        job["status"] = "paused"
                                        self._recalc_job_progress(job)
                                        should_pause = True
                                    else:
                                        f["status"] = "downloading"
                                        job["status"] = "downloading"
                                        job["updated_at"] = time.time()
                                        self._restart_requested.discard(job_id)
                                        should_pause = False
                                if should_pause:
                                    self._save_queue()
                                    self._emit_event("paused", job)
                                    return
                            elif job.get("status") == "queued":
                                with self._lock:
                                    if ctrl["cancel"].is_set():
                                        return
                                    if not ctrl["pause"].is_set() and (
                                        job.get("status") == "queued"
                                    ):
                                        f["status"] = "downloading"
                                        job["status"] = "downloading"
                                        job["updated_at"] = time.time()
                                        self._restart_requested.discard(job_id)

                            chunk = resp.read(DOWNLOAD_CHUNK_BYTES)
                            if not chunk:
                                break
                            out_fp.write(chunk)
                            f["downloaded_bytes"] += len(chunk)
                            speed_bytes += len(chunk)

                            now = time.time()
                            if (now - last_emit) >= 0.25:
                                dt = max(0.05, now - speed_t0)
                                with self._lock:
                                    job["speed_bps"] = int(speed_bytes / dt)
                                    self._recalc_job_progress(job)
                                self._emit_event(
                                    "progress", job, {"filename": f["filename"]}
                                )
                                last_emit = now

                if ctrl["cancel"].is_set():
                    return

                # SHA-256 verification before promoting .part -> final_path
                with self._lock:
                    f["status"] = "verifying"
                    job["status"] = "verifying"
                    self._recalc_job_progress(job)
                self._emit_event("verifying", job, {"filename": f["filename"]})

                hasher = hashlib.sha256()
                magic_prefix = b""
                with part_path.open("rb") as verify_fp:
                    while True:
                        buf = verify_fp.read(1024 * 1024)
                        if not buf:
                            break
                        if len(magic_prefix) < 4:
                            magic_prefix += buf[: 4 - len(magic_prefix)]
                        hasher.update(buf)
                actual_sha = hasher.hexdigest().lower()
                f["sha256_actual"] = actual_sha
                expected_sha = str(f.get("sha256_expected") or "").strip().lower()
                if expected_sha and actual_sha != expected_sha:
                    # Reject corrupt download — remove .part and fail closed
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    raise ValueError(
                        f"SHA-256 verification failed for {f['filename']} "
                        f"(expected {expected_sha[:12]}..., got {actual_sha[:12]}...)."
                    )

                if final_path.suffix.lower() == ".gguf" and magic_prefix != b"GGUF":
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    raise ValueError(
                        f"Invalid GGUF magic header for {f['filename']} "
                        "(expected b'GGUF')."
                    )

                if (
                    os.path.lexists(str(part_path))
                    and ingest._is_symlink_or_reparse(str(part_path))
                ) or (
                    os.path.lexists(str(final_path))
                    and ingest._is_symlink_or_reparse(str(final_path))
                ):
                    raise ValueError(
                        f"Symlink or reparse point rejected at download destination for {f['filename']}."
                    )

                f["sha256_verified"] = bool(expected_sha)
                os.replace(part_path, final_path)
                f["status"] = "completed"
                f["size_bytes"] = final_path.stat().st_size
                f["downloaded_bytes"] = f["size_bytes"]
                self._recalc_job_progress(job)
                self._save_queue()
                self._emit_event(
                    "file_verified",
                    job,
                    {"filename": f["filename"], "sha256": actual_sha},
                )

            with self._lock:
                job["status"] = "completed"
                job["speed_bps"] = 0
                job["progress_pct"] = 100.0
                job["updated_at"] = time.time()
            self._save_queue()

            # Register target directory and index newly downloaded GGUF files
            if self._indexer is not None:
                try:
                    self._indexer.add_watch_folder(
                        job["target_dir"], label="HUGUR Downloads", scan_now=True
                    )
                except Exception:
                    pass

            self._emit_event("completed", job)

        except Exception as exc:
            should_report_error = False
            with self._lock:
                if (
                    (ctrl is None or not ctrl["cancel"].is_set())
                    and job is not None
                    and job.get("status") != "cancelled"
                ):
                    job["status"] = "error"
                    job["error"] = str(exc)
                    job["speed_bps"] = 0
                    job["updated_at"] = time.time()
                    should_report_error = True
            if should_report_error and job is not None:
                self._save_queue()
                self._emit_event("error", job, {"error": str(exc)})
        finally:
            current = threading.current_thread()
            with self._lock:
                if self._threads.get(job_id) is current:
                    self._threads.pop(job_id, None)
                if job_id in self._restart_requested:
                    self._restart_requested.discard(job_id)
                    cur_job = self._jobs.get(job_id)
                    if cur_job is not None and cur_job.get("status") not in (
                        "completed",
                        "paused",
                        "cancelled",
                        "error",
                    ):
                        self._start_worker(job_id)
