# ruff: noqa: E402
"""Vision model capability detection and bounded Ollama /api/show probe cache."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from typing import Any

sys.dont_write_bytecode = True

from .lazy import (
    _open_ollama_loopback,
    append_log,
    is_cloud_model,
    is_internet_enabled,
    list_available_cloud_models,
    load_cloud_config,
)
from .logging_store import _log

_IMAGE_GEN_MODEL_TOKENS = (
    "imagen",
    "dall-e",
    "flux",
    "z-image",
    "sdxl",
    "sd-turbo",
    "stable-diffusion",
    "pollinations",
    "sd3",
    "midjourney",
)


_LOCAL_VISION_MODEL_PATTERNS = (
    "llava",
    "moondream",
    "vision",
    "bakllava",
    "gemma3",
    "gemma-3",
    "qwen2.5vl",
    "qwen2.5-vl",
    "qwen2-vl",
    "qwen2vl",
    "qwen3-vl",
    "qwen3vl",
    "minicpm-v",
    "pixtral",
    "mistral-small3.1",
    "mistral-small-3.1",
    "mistral-small3.2",
    "internvl",
    "phi-3.5-vision",
    "phi3.5-vision",
    "phi-4-multimodal",
    "granite3.2-vision",
    "llama3.2-vision",
    "llama-3.2-vision",
    "llama4",
    "llama-4",
    "smolvlm",
    "paligemma",
    "yi-vl",
    "cogvlm",
    "deepseek-vl",
    "janus",
    "molmo",
    "kimi-vl",
)


_CLOUD_VISION_MODEL_PATTERNS = (
    "gemini",
    "gpt-4o",
    "gpt-4-turbo",
    "gpt-4-vision",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "o1",
    "o3",
    "o4",
    "claude-3",
    "claude-4",
    "claude-sonnet",
    "claude-opus",
    "claude-haiku",
    "llama-3.2-11b-vision",
    "llama-3.2-90b-vision",
    "llama-4-scout",
    "llama-4-maverick",
    "qwen2.5-vl",
    "qwen-vl",
    "pixtral",
    "grok-2-vision",
    "grok-vision",
    "nova-pro",
    "nova-lite",
    "vision",
)


_OLLAMA_VISION_CACHE_LOCK = threading.Lock()


_OLLAMA_VISION_CAP_CACHE: dict[str, tuple[bool | None, float, float]] = {}


_OLLAMA_VISION_CACHE = _OLLAMA_VISION_CAP_CACHE


_OLLAMA_VISION_CACHE_TTL = 300.0


_OLLAMA_VISION_NEGATIVE_TTL = 15.0


_OLLAMA_VISION_INFLIGHT: dict[str, threading.Event] = {}


_OLLAMA_VISION_GENERATION: int = 0


_OLLAMA_VISION_PROBE_MAX_WORKERS = 6


def _invalidate_ollama_vision_cache() -> None:
    """Clear cached Ollama vision capability entries and bump generation to prevent stale inflight writes."""
    global _OLLAMA_VISION_GENERATION
    with _OLLAMA_VISION_CACHE_LOCK:
        _OLLAMA_VISION_CAP_CACHE.clear()
        _OLLAMA_VISION_GENERATION += 1


def _is_ollama_owned_local_model(
    model: dict[str, Any] | None = None,
    *,
    runtime: str | None = None,
    model_type: str | None = None,
) -> bool:
    """Return True if a local model entry is owned by Ollama (not llama.cpp or stable-diffusion.cpp)."""
    meta = model if isinstance(model, dict) else {}
    raw_type = model_type if model_type is not None else meta.get("model_type")
    mt = str(raw_type or "").strip().lower()
    if mt == "image":
        return False
    raw_runtime = runtime if runtime is not None else meta.get("runtime")
    rt = str(raw_runtime or "").strip().lower()
    if rt and rt != "ollama":
        return False
    return True


def _get_cached_ollama_vision_unlocked(
    cache_key: str, now: float
) -> tuple[bool, bool | None]:
    """Read a non-expired entry from _OLLAMA_VISION_CAP_CACHE while holding _OLLAMA_VISION_CACHE_LOCK."""
    cached = _OLLAMA_VISION_CAP_CACHE.get(cache_key)
    if cached is None:
        return False, None
    if len(cached) >= 3:
        val, ts, ttl = cached[0], cached[1], cached[2]
    else:
        val, ts = cached[0], cached[1]
        ttl = _OLLAMA_VISION_CACHE_TTL
    if (now - ts) < ttl:
        return True, val
    return False, None


def _is_image_gen_model_name(model_name: str) -> bool:
    name = (model_name or "").strip().lower()
    if not name:
        return False
    return any(tok in name for tok in _IMAGE_GEN_MODEL_TOKENS)


def _parse_ollama_show_vision_capability(info: Any) -> bool | None:
    """Parse an Ollama /api/show JSON payload into True/False vision support, or None if invalid."""
    if not isinstance(info, dict):
        return None

    # 1. Modern Ollama exposes explicit capabilities list, e.g. ["completion", "vision"]
    caps = info.get("capabilities")
    if isinstance(caps, list):
        if any(str(c).strip().lower() == "vision" for c in caps):
            return True

    # 2. Check projector_info or model_info keys for vision tower / clip metadata
    if info.get("projector_info"):
        return True
    model_info = info.get("model_info")
    if isinstance(model_info, dict):
        has_vis = any(
            (
                ".vision." in str(k).lower()
                or str(k).lower().startswith("vision.")
                or "vision" in str(k).lower()
                or "projector" in str(k).lower()
                or "mmproj" in str(k).lower()
            )
            for k in model_info.keys()
        )
        if has_vis:
            return True

    # 3. Check details.families for clip / mllama / vision markers
    details = info.get("details")
    if isinstance(details, dict):
        fams = details.get("families") or []
        if isinstance(fams, list):
            for fam in fams:
                fl = str(fam).strip().lower()
                if (
                    fl in ("clip", "mllama", "qwen2vl", "gemma3", "vision")
                    or "vision" in fl
                    or fl.endswith("vl")
                ):
                    return True

    return False


def _probe_ollama_model_vision(model_name: str, timeout: float = 0.8) -> bool | None:
    """Dynamically inspect an Ollama model via ``POST /api/show`` with thread-safe negative caching and single-flight coalescing."""
    clean = str(model_name or "").strip()
    if not clean:
        return None
    cache_key = clean.lower()

    while True:
        wait_event: threading.Event | None = None
        with _OLLAMA_VISION_CACHE_LOCK:
            hit, cached_val = _get_cached_ollama_vision_unlocked(
                cache_key, time.monotonic()
            )
            if hit:
                return cached_val
            existing = _OLLAMA_VISION_INFLIGHT.get(cache_key)
            if existing is not None:
                wait_event = existing
            else:
                inflight_event = threading.Event()
                _OLLAMA_VISION_INFLIGHT[cache_key] = inflight_event
                probe_gen = _OLLAMA_VISION_GENERATION
                break
        if wait_event is not None:
            wait_event.wait()

    result_val: bool | None = None
    cache_ttl: float = _OLLAMA_VISION_NEGATIVE_TTL
    should_cache = False
    try:
        payload = json.dumps({"name": clean}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/show",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "HUGUR-Desktop/1.5",
            },
            method="POST",
        )
        with _open_ollama_loopback(req, timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        parsed = _parse_ollama_show_vision_capability(info)
        if parsed is not None:
            result_val = parsed
            cache_ttl = _OLLAMA_VISION_CACHE_TTL
        else:
            result_val = None
            cache_ttl = _OLLAMA_VISION_NEGATIVE_TTL
        should_cache = True
    except urllib.error.HTTPError as exc:
        _log.debug(
            "_probe_ollama_model_vision HTTP %s for %s", exc.code, clean, exc_info=True
        )
        result_val = None
        cache_ttl = (
            _OLLAMA_VISION_CACHE_TTL if exc.code == 404 else _OLLAMA_VISION_NEGATIVE_TTL
        )
        should_cache = True
    except Exception:
        _log.debug("_probe_ollama_model_vision failed for %s", clean, exc_info=True)
        result_val = None
        cache_ttl = _OLLAMA_VISION_NEGATIVE_TTL
        should_cache = True
    finally:
        with _OLLAMA_VISION_CACHE_LOCK:
            if should_cache and _OLLAMA_VISION_GENERATION == probe_gen:
                _OLLAMA_VISION_CAP_CACHE[cache_key] = (
                    result_val,
                    time.monotonic(),
                    cache_ttl,
                )
            if _OLLAMA_VISION_INFLIGHT.get(cache_key) is inflight_event:
                del _OLLAMA_VISION_INFLIGHT[cache_key]
            inflight_event.set()

    return result_val


def _prefetch_ollama_vision_capabilities(
    models: Iterable[dict[str, Any]],
    *,
    allow_ollama_probe: bool = True,
    max_workers: int = _OLLAMA_VISION_PROBE_MAX_WORKERS,
) -> None:
    """Concurrently prefetch uncached Ollama-owned model vision capabilities using a bounded thread pool."""
    if not allow_ollama_probe:
        return
    to_probe: list[str] = []
    seen: set[str] = set()
    now = time.monotonic()
    with _OLLAMA_VISION_CACHE_LOCK:
        for m in models:
            if not isinstance(m, dict):
                continue
            clean = str(m.get("name") or "").strip()
            if not clean:
                continue
            low = clean.lower()
            if low in seen or _is_image_gen_model_name(low):
                continue
            if not _is_ollama_owned_local_model(m):
                continue
            if is_cloud_model(clean):
                continue
            hit, _ = _get_cached_ollama_vision_unlocked(low, now)
            if hit:
                continue
            seen.add(low)
            to_probe.append(clean)

    if not to_probe:
        return
    if len(to_probe) == 1:
        _probe_ollama_model_vision(to_probe[0])
        return

    worker_count = max(
        1,
        min(
            int(max_workers or _OLLAMA_VISION_PROBE_MAX_WORKERS),
            _OLLAMA_VISION_PROBE_MAX_WORKERS,
            len(to_probe),
        ),
    )
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="ollama-vision-probe"
    ) as pool:
        futures = [pool.submit(_probe_ollama_model_vision, name) for name in to_probe]
        for fut in futures:
            try:
                fut.result()
            except Exception:
                _log.debug(
                    "_prefetch_ollama_vision_capabilities worker suppressed exception",
                    exc_info=True,
                )


def is_model_vision_capable(
    model_name: str,
    *,
    allow_ollama_probe: bool = True,
    runtime: str | None = None,
    model_type: str | None = None,
    mmproj_path: str | None = None,
    model_meta: dict[str, Any] | None = None,
) -> bool:
    """Return True if ``model_name`` supports multimodal vision via local metadata, Ollama inspection, or pattern registry."""
    clean = str(model_name or "").strip()
    low = clean.lower()
    meta = model_meta if isinstance(model_meta, dict) else {}
    effective_type = (
        str((model_type if model_type is not None else meta.get("model_type")) or "")
        .strip()
        .lower()
    )
    if effective_type == "image":
        return False
    if not low or _is_image_gen_model_name(low):
        return False

    effective_runtime = (
        str((runtime if runtime is not None else meta.get("runtime")) or "")
        .strip()
        .lower()
    )
    effective_mmproj = str(
        (mmproj_path if mmproj_path is not None else meta.get("mmproj_path")) or ""
    ).strip()

    # Non-Ollama local runtimes (e.g., llama.cpp GGUF) resolve vision locally without contacting Ollama.
    if effective_runtime and effective_runtime != "ollama":
        if effective_runtime == "llama.cpp" and effective_mmproj:
            return True
        if low.startswith("gemma3:1b") or low.startswith("gemma-3:1b"):
            return False
        return any(tok in low for tok in _LOCAL_VISION_MODEL_PATTERNS)

    if is_cloud_model(clean):
        return any(tok in low for tok in _CLOUD_VISION_MODEL_PATTERNS)

    if allow_ollama_probe:
        probed = _probe_ollama_model_vision(clean)
        if probed is not None:
            return probed

    # Exclude text-only small gemma3:1b (Google's 1B text-only variant) unless Ollama reports vision
    if low.startswith("gemma3:1b") or low.startswith("gemma-3:1b"):
        return False
    return any(tok in low for tok in _LOCAL_VISION_MODEL_PATTERNS) or any(
        tok in low for tok in _CLOUD_VISION_MODEL_PATTERNS
    )


def model_supports_vision(
    model_name: str,
    probe_ollama: bool = True,
    *,
    runtime: str | None = None,
    model_type: str | None = None,
    mmproj_path: str | None = None,
    model_meta: dict[str, Any] | None = None,
) -> bool:
    """Return True if a local or cloud model supports multimodal image inputs."""
    return is_model_vision_capable(
        model_name,
        allow_ollama_probe=probe_ollama,
        runtime=runtime,
        model_type=model_type,
        mmproj_path=mmproj_path,
        model_meta=model_meta,
    )


def _has_cloud_vision_model_available() -> bool:
    """Return True when internet is enabled and a configured or keyed cloud model supports vision."""
    if not is_internet_enabled():
        return False
    try:
        for cm in list_available_cloud_models():
            if not cm.get("has_key"):
                continue
            cm_name = cm.get("id") or cm.get("model") or cm.get("name") or ""
            if is_model_vision_capable(cm_name, allow_ollama_probe=False):
                return True
    except Exception as exc:
        append_log(f"[Vision] Cloud model vision capability probe skipped: {exc}")
    try:
        cfg = load_cloud_config()
        for cm in cfg.get("configured_models", []):
            cm_name = cm.get("model_name") or cm.get("name") or ""
            if is_model_vision_capable(cm_name, allow_ollama_probe=False):
                return True
    except Exception:
        _log.debug(
            "_has_cloud_vision_model_available configured_models check suppressed exception",
            exc_info=True,
        )
    return False
