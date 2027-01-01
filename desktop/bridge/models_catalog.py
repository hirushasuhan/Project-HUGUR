# ruff: noqa: E402
"""Recommended model catalog sync and HuggingFace GGUF search/listing."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import _get_shared_deep_hardware_snapshot
from .lazy import (
    BONSAI_MODEL_CATALOG,
    FREE_CLOUD_IMAGE_CATALOG,
    LOCAL_IMAGE_MODEL_CATALOG,
    _atomic_io_mod,
    _LazySingletonProxy,
    _model_hub_mod,
    _model_resource_manager_mod,
    _sidecar_installer_mod,
    assess_model_hardware_fit,
    get_provider_key,
    is_internet_enabled,
    net_guard,
    probe_hardware_fit_inputs,
)
from .logging_store import _log
from .models_config import (
    _get_installed_image_models_path,
    _normalize_fit_badge,
    get_installed_image_models,
)
from .models_ollama import get_all_installed_local_models, invalidate_local_models_cache


def _build_default_recommended_models() -> list[dict[str, Any]]:
    return [
        {
            "name": "llama3.2:3b",
            "tag": "llama3.2:3b",
            "size": "2.0 GB",
            "desc": "Meta Llama 3.2 3B - Ultra fast, low RAM reasoning & chat",
            "category": "Chat & Fast Reasoning",
        },
        {
            "name": "qwen2.5-coder:7b",
            "tag": "qwen2.5-coder:7b",
            "size": "4.7 GB",
            "desc": "Qwen 2.5 Coder 7B - Best-in-class coding & architecture",
            "category": "Software Engineering",
        },
        {
            "name": "deepseek-r1:7b",
            "tag": "deepseek-r1:7b",
            "size": "4.7 GB",
            "desc": "DeepSeek R1 7B - Deep chain-of-thought mathematical reasoning",
            "category": "Deep Reasoning",
        },
        {
            "name": "mistral:7b",
            "tag": "mistral:7b",
            "size": "4.1 GB",
            "desc": "Mistral 7B Instruct - High precision versatile reasoning",
            "category": "General Intelligence",
        },
        {
            "name": "phi3.5:3.8b",
            "tag": "phi3.5:3.8b",
            "size": "2.2 GB",
            "desc": "Microsoft Phi-3.5 Mini - Lightweight agentic assistant",
            "category": "Compact Agent",
        },
        {
            "name": "llava:7b",
            "tag": "llava:7b",
            "size": "4.7 GB",
            "desc": "LLaVA 7B - Vision Understanding (Inspects & explains uploaded images; does NOT generate new images)",
            "category": "Vision Understanding",
        },
        {
            "name": "moondream:latest",
            "tag": "moondream:latest",
            "size": "1.7 GB",
            "desc": "Moondream 2 - Vision Understanding (Inspects & captions uploaded images; does NOT generate new images)",
            "category": "Vision Understanding",
        },
        {
            "name": "qwen2.5-coder:1.5b",
            "tag": "qwen2.5-coder:1.5b",
            "size": "986 MB",
            "desc": "Qwen 2.5 Coder 1.5B - Ultra-lightweight coding model for fast agentic reasoning",
            "category": "Software Engineering",
        },
        {
            "name": "llama3.2:1b",
            "tag": "llama3.2:1b",
            "size": "1.3 GB",
            "desc": "Meta Llama 3.2 1B - Ultra-compact, low latency conversational model",
            "category": "Chat & Fast Reasoning",
        },
        {
            "name": "nomic-embed-text",
            "tag": "nomic-embed-text",
            "size": "274 MB",
            "desc": "Nomic Embed Text - Local semantic embeddings for document search",
            "category": "Embeddings",
            "model_type": "embedding",
        },
        *[
            {k: v for k, v in item.items() if k != "download_url"}
            for item in BONSAI_MODEL_CATALOG
        ],
        *[
            {k: v for k, v in item.items() if k != "download_url"}
            for item in LOCAL_IMAGE_MODEL_CATALOG
        ],
        *FREE_CLOUD_IMAGE_CATALOG,
    ]


DEFAULT_RECOMMENDED_MODELS: Any = _LazySingletonProxy(_build_default_recommended_models)


DEFAULT_REMOTE_CATALOG_URL = (
    "https://huggingface.co/api/models?filter=gguf&sort=downloads&direction=-1&limit=12"
)
REMOTE_CATALOG_TIMEOUT_SECS = 10.0
MAX_REMOTE_CATALOG_BYTES = 2 * 1024 * 1024


def _parse_size_gb(size_val: Any) -> float:
    """Parse human-readable size strings like '4.7 GB' or '986 MB' into gigabytes."""
    if isinstance(size_val, (int, float)):
        return max(0.0, float(size_val))
    s = str(size_val or "").strip().upper()
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(TB|GB|MB)", s)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "TB":
        return round(val * 1024.0, 2)
    if unit == "MB":
        return round(val / 1024.0, 2)
    return round(val, 2)


def _infer_catalog_category(name: str, tags: list[str], desc: str) -> str:
    """Normalize a remote model's category into Coding, Reasoning, Vision, or Chat."""
    hay = f"{name} {' '.join(tags)} {desc}".lower()
    if any(
        k in hay
        for k in (
            "vision",
            "llava",
            "moondream",
            "vl",
            "multimodal",
            "image-text",
            "pixtral",
            "flux",
            "sdxl",
        )
    ):
        return "Vision Understanding"
    if any(
        k in hay
        for k in (
            "coder",
            "coding",
            "starcoder",
            "codestral",
            "devstral",
            "code-llama",
            "codellama",
            "software",
        )
    ):
        return "Software Engineering"
    if any(k in hay for k in ("r1", "reason", "qwq", "think", "math", "distill", "o1")):
        return "Deep Reasoning"
    return "Chat & Fast Reasoning"


def _validate_and_normalize_catalog_item(item: Any) -> dict[str, Any] | None:
    """Validate and normalize a single remote catalog entry (curated manifest or HF GGUF API)."""
    if not isinstance(item, dict):
        return None

    # Format A: Curated manifest entry with explicit name & tag
    if "tag" in item and isinstance(item.get("tag"), str):
        tag = item["tag"].strip()
        if not tag or len(tag) > 160 or any(ord(c) <= 32 for c in tag):
            return None
        if not re.match(r"^[a-zA-Z0-9._:/-]+$", tag):
            return None
        name = str(item.get("name") or tag).strip()[:120]
        if not name:
            return None
        size = str(item.get("size") or "Variable").strip()[:40]
        desc = str(
            item.get("desc")
            or item.get("description")
            or f"Curated open-weight model ({tag})"
        ).strip()[:280]
        cat = str(
            item.get("category") or _infer_catalog_category(name, [], desc)
        ).strip()[:80]
        entry: dict[str, Any] = {
            "name": name,
            "tag": tag,
            "size": size,
            "desc": desc,
            "category": cat,
            "source": "remote",
        }
        size_gb = _parse_size_gb(item.get("size_gb") or size)
        if size_gb > 0:
            entry["size_gb"] = size_gb
        if isinstance(item.get("runtime"), str) and item["runtime"].strip():
            entry["runtime"] = item["runtime"].strip()[:40]
        return entry

    # Format B: Hugging Face /api/models GGUF entry
    repo_id = item.get("id") or item.get("modelId")
    if isinstance(repo_id, str) and "/" in repo_id:
        repo_id = repo_id.strip()
        if len(repo_id) > 140 or not re.match(
            r"^[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+$", repo_id
        ):
            return None
        raw_tags_val = item.get("tags")
        tags_raw: list[Any] = raw_tags_val if isinstance(raw_tags_val, list) else []
        tags = [str(t)[:40] for t in tags_raw[:25] if isinstance(t, str)]
        repo_short = repo_id.split("/", 1)[1]
        display_name = re.sub(r"-GGUF$", "", repo_short, flags=re.IGNORECASE)[:80]
        downloads = int(item.get("downloads") or 0)
        dl_note = f"{downloads:,} downloads" if downloads > 0 else "Hugging Face GGUF"
        cat = _infer_catalog_category(repo_id, tags, "")
        return {
            "name": display_name,
            "tag": f"hf.co/{repo_id}:Q4_K_M",
            "size": "GGUF (HF)",
            "desc": f"{repo_id} — Trending GGUF release ({dl_note}). Pulls via Ollama hf.co registry.",
            "category": cat,
            "source": "remote_hf",
        }
    return None


def fetch_remote_recommended_catalog(
    feed_url: str | None = None,
    timeout: float = REMOTE_CATALOG_TIMEOUT_SECS,
) -> tuple[list[dict[str, Any]], str, str | None]:
    """Fetch and validate remote curated catalog obeying is_internet_enabled() and net_guard."""
    if not is_internet_enabled():
        return (
            [],
            "offline_cache",
            "Offline Mode is active; using cached default catalog.",
        )

    url = (
        feed_url or os.environ.get("HUGUR_CATALOG_URL") or DEFAULT_REMOTE_CATALOG_URL
    ).strip()
    try:
        net_guard.validate_url(url, allow_private=False)
    except Exception as exc:
        return (
            [],
            "fallback_defaults",
            f"Remote catalog URL blocked by outbound policy: {exc}",
        )

    effective_timeout = max(1.0, min(float(timeout), REMOTE_CATALOG_TIMEOUT_SECS))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "HUGUR-Desktop/1.5",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with net_guard.guarded_urlopen(
            req,
            timeout=effective_timeout,
            allow_private=False,
            allow_loopback=False,
        ) as resp:
            raw_bytes = resp.read(MAX_REMOTE_CATALOG_BYTES + 1)
            if len(raw_bytes) > MAX_REMOTE_CATALOG_BYTES:
                return (
                    [],
                    "fallback_defaults",
                    "Remote catalog payload exceeded 2 MiB size limit.",
                )
            payload = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        return (
            [],
            "fallback_defaults",
            f"Remote catalog unreachable ({exc}); using cached defaults.",
        )

    raw_items: Any = payload
    if isinstance(payload, dict):
        raw_items = (
            payload.get("models") or payload.get("recommended") or payload.get("items")
        )
    if not isinstance(raw_items, list):
        return (
            [],
            "fallback_defaults",
            "Remote catalog returned invalid JSON schema; using cached defaults.",
        )

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_item in raw_items[:40]:
        norm = _validate_and_normalize_catalog_item(raw_item)
        if norm and norm["tag"].lower() not in seen:
            seen.add(norm["tag"].lower())
            normalized.append(norm)

    if not normalized:
        return (
            [],
            "fallback_defaults",
            "Remote catalog contained no valid model entries; using cached defaults.",
        )
    return normalized, "remote", None


def get_recommended_catalog_path() -> Path:
    p = Path.home() / ".pai" / "recommended_catalog.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_recommended_catalog(
    installed_names: set | None = None,
) -> list[dict[str, Any]]:
    """Load recommended models from disk cache (~/.pai/recommended_catalog.json) or built-in default."""
    cfg_file = get_recommended_catalog_path()
    catalog_list = []
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                catalog_list = data
        except Exception:
            _log.debug(
                "load_recommended_catalog (line 2006) suppressed exception",
                exc_info=True,
            )

    if not catalog_list:
        catalog_list = [dict(m) for m in DEFAULT_RECOMMENDED_MODELS]
        try:
            cfg_file.write_text(json.dumps(catalog_list, indent=2), encoding="utf-8")
        except Exception:
            _log.debug(
                "load_recommended_catalog (line 2013) suppressed exception",
                exc_info=True,
            )

    # Ensure all default recommended models exist in catalog_list
    existing_tags = {m.get("tag", "").lower() for m in catalog_list}
    for def_m in DEFAULT_RECOMMENDED_MODELS:
        if def_m["tag"].lower() not in existing_tags:
            catalog_list.append(dict(def_m))

    # Ensure full metadata stays synchronized with DEFAULT_RECOMMENDED_MODELS
    def_map = {m["tag"].lower(): m for m in DEFAULT_RECOMMENDED_MODELS}
    for entry in catalog_list:
        tag_k = entry.get("tag", "").lower()
        if tag_k in def_map:
            ref = def_map[tag_k]
            for sync_k in (
                "desc",
                "category",
                "size",
                "size_gb",
                "runtime",
                "model_type",
            ):
                if sync_k in ref:
                    entry[sync_k] = ref[sync_k]

    if installed_names is None:
        local_models, _ = get_all_installed_local_models()
        installed_names = {m["name"].lower() for m in local_models}

    sidecar_runtimes = ("llama.cpp", "llama.cpp-ternary", "stable-diffusion.cpp")
    needs_hw_fit = False
    for cat_item in catalog_list:
        if (
            cat_item.get("runtime") in sidecar_runtimes
            and _parse_size_gb(cat_item.get("size_gb") or cat_item.get("size")) > 0
        ):
            needs_hw_fit = True
            break
    probed_hw: tuple | None = None
    if needs_hw_fit:
        try:
            probed_hw = probe_hardware_fit_inputs()
        except Exception:
            _log.debug(
                "load_recommended_catalog hardware probe suppressed exception",
                exc_info=True,
            )

    results = []
    for item in catalog_list:
        entry = dict(item)
        entry["is_installed"] = entry.get("tag", "").lower() in installed_names
        est_gb = _parse_size_gb(entry.get("size_gb") or entry.get("size"))
        if (
            est_gb > 0
            and entry.get("runtime") in sidecar_runtimes
            and probed_hw is not None
        ):
            try:
                avail_ram_mb, vram_mb = probed_hw
                entry["vram_fit"] = assess_model_hardware_fit(
                    entry["name"],
                    float(est_gb),
                    avail_ram_mb=avail_ram_mb,
                    vram_mb=vram_mb,
                ).to_dict()
            except Exception:
                _log.debug(
                    "load_recommended_catalog (line 2043) suppressed exception",
                    exc_info=True,
                )
        results.append(entry)
    return results


def refresh_recommended_catalog_with_status(
    feed_url: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch remote catalog when online, merge with defaults, persist atomically, and return (models, sync_status)."""
    cfg_file = get_recommended_catalog_path()
    existing: dict[str, dict[str, Any]] = {}
    if cfg_file.is_file():
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for m in raw:
                    if isinstance(m, dict) and "tag" in m:
                        existing[str(m["tag"]).lower()] = m
        except Exception:
            _log.debug(
                "refresh_recommended_catalog (line 2061) suppressed exception",
                exc_info=True,
            )

    for def_m in DEFAULT_RECOMMENDED_MODELS:
        k = def_m["tag"].lower()
        if k not in existing:
            existing[k] = dict(def_m)

    before_keys = set(existing.keys())
    remote_items, source, err_msg = fetch_remote_recommended_catalog(feed_url=feed_url)
    added_count = 0
    for r_item in remote_items:
        rk = r_item["tag"].lower()
        if rk not in before_keys:
            added_count += 1
        existing[rk] = r_item

    updated_list = list(existing.values())
    try:
        _atomic_io_mod.atomic_write_json(cfg_file, updated_list, indent=2)
    except Exception:
        _log.debug(
            "refresh_recommended_catalog (line 2071) suppressed exception",
            exc_info=True,
        )

    invalidate_local_models_cache()
    models = load_recommended_catalog()
    synced = source == "remote"
    if synced:
        msg = (
            f"Synced remote catalog: added {added_count} new model(s)."
            if added_count > 0
            else "Remote catalog synced; recommendations are already up to date."
        )
    else:
        msg = err_msg or "Using cached default catalog."

    sync_meta = {
        "synced": synced,
        "source": source,
        "added_count": added_count,
        "remote_count": len(remote_items),
        "total_count": len(models),
        "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "message": msg,
    }
    return models, sync_meta


def refresh_recommended_catalog() -> list[dict[str, Any]]:
    """Synchronize recommended catalog cache and return updated model list."""
    models, _ = refresh_recommended_catalog_with_status()
    return models


_HF_REPO_ID_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_HF_MAX_API_BYTES = 2 * 1024 * 1024  # 2 MiB cap for HF JSON API responses


def _build_hf_headers() -> dict[str, str]:
    """Builds Hugging Face API headers including optional configured bearer token."""
    headers = {"User-Agent": "HUGUR-Studio/1.5", "Accept": "application/json"}
    hf_tok = get_provider_key("huggingface")
    if hf_tok and hf_tok.strip():
        headers["Authorization"] = f"Bearer {hf_tok.strip()}"
    return headers


def _hf_api_get_json(url: str, timeout: float = 15.0) -> Any:
    """Performs an outbound Hugging Face Hub API GET request guarded by Offline Mode and net_guard."""
    return _model_hub_mod._fetch_hub_json(
        url,
        timeout=timeout,
        internet_enabled_fn=is_internet_enabled,
        headers=_build_hf_headers(),
        open_fn=_sidecar_installer_mod._validated_open,
        max_bytes=_HF_MAX_API_BYTES,
    )


def search_huggingface_gguf_models(
    query: str, limit: int = 12
) -> tuple[int, dict[str, Any]]:
    """Queries Hugging Face Hub API for GGUF repositories."""
    q = (query or "").strip()
    if not is_internet_enabled():
        return 200, {
            "success": False,
            "offline": True,
            "error": "Internet access is disabled (Offline Mode active). Enable Internet in the top bar to search Hugging Face.",
            "query": q,
            "results": [],
        }

    safe_limit = max(1, min(int(limit or 12), 25))
    try:
        remote_items = _model_hub_mod._search_huggingface_remote(
            q,
            limit=safe_limit,
            timeout=15.0,
            internet_enabled_fn=is_internet_enabled,
            headers=_build_hf_headers(),
            open_fn=_sidecar_installer_mod._validated_open,
            max_bytes=_HF_MAX_API_BYTES,
        )
    except net_guard.UrlRejected as exc:
        return 400, {
            "success": False,
            "error": f"URL blocked by net_guard: {exc}",
            "results": [],
        }
    except PermissionError as exc:
        return 200, {
            "success": False,
            "offline": True,
            "error": str(exc),
            "results": [],
        }
    except Exception as exc:
        return 502, {
            "success": False,
            "error": f"Hugging Face search failed: {exc}",
            "results": [],
        }

    results: list[dict[str, Any]] = []
    for item in remote_items:
        repo_id = str(item.get("id") or "").strip()
        if not repo_id or not _HF_REPO_ID_RE.match(repo_id):
            continue
        author = str(item.get("author") or repo_id.split("/", 1)[0])
        tags = list(item.get("tags") or [])
        raw_param = str(item.get("params") or "")
        param_badge = "" if raw_param == "—" else raw_param.upper()
        results.append(
            {
                "repo_id": repo_id,
                "author": author,
                "downloads": int(item.get("downloads") or 0),
                "likes": int(item.get("likes") or 0),
                "tags": tags,
                "param_badge": param_badge,
                "last_modified": str(item.get("last_modified") or ""),
            }
        )
    return 200, {
        "success": True,
        "offline": False,
        "query": q,
        "results": results,
    }


def list_huggingface_gguf_files(repo_id: str) -> tuple[int, dict[str, Any]]:
    """Lists single-file .gguf quantizations in a Hugging Face repo with live hardware fit badges."""
    clean_repo = (repo_id or "").strip()
    if not clean_repo or ".." in clean_repo or not _HF_REPO_ID_RE.match(clean_repo):
        return 400, {
            "success": False,
            "error": "Invalid Hugging Face repository ID (expected 'owner/repo').",
            "files": [],
        }

    if not is_internet_enabled():
        return 200, {
            "success": False,
            "offline": True,
            "error": "Internet access is disabled (Offline Mode active).",
            "repo_id": clean_repo,
            "files": [],
        }

    url = f"https://huggingface.co/api/models/{clean_repo}/tree/main"
    try:
        entries = _hf_api_get_json(url, timeout=15.0)
    except net_guard.UrlRejected as exc:
        return 400, {
            "success": False,
            "error": f"URL blocked by net_guard: {exc}",
            "files": [],
        }
    except PermissionError as exc:
        return 200, {"success": False, "offline": True, "error": str(exc), "files": []}
    except Exception as exc:
        return 502, {
            "success": False,
            "error": f"Failed to fetch repository files: {exc}",
            "files": [],
        }

    snap = None
    try:
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    except Exception:
        snap = None

    files_out: list[dict[str, Any]] = []
    if isinstance(entries, list):
        quants, _mmprojs = _model_hub_mod._group_hf_gguf_files(clean_repo, entries)
        for q in quants:
            shards = q.get("shards") or []
            if q.get("shard_count") != 1 or len(shards) != 1:
                continue
            rec = shards[0]
            fname = str(rec.get("filename") or "")
            rel_path = str(rec.get("repo_path") or fname)
            size_bytes = int(q.get("size_bytes") or 0)
            size_gb = float(q.get("size_gb") or 0.0)
            quant = str(q.get("quant") or "GGUF")
            dl_url = str(rec.get("url") or "")

            hw_fit = assess_model_hardware_fit(fname, max(size_gb, 0.1)).to_dict()
            profile = _model_resource_manager_mod.solve_optimal_runtime_profile(
                fname,
                max(size_gb, 0.1),
                hw_snapshot=snap,
            )
            fit_mode = str(
                profile.get("fit_mode")
                or hw_fit.get("fit_mode")
                or "HYBRID_GPU_RAM_OFFLOAD"
            )
            fit_badge = _normalize_fit_badge(fit_mode)
            files_out.append(
                {
                    "filename": fname,
                    "path": rel_path,
                    "quantization": quant,
                    "size_bytes": size_bytes,
                    "size_gb": size_gb,
                    "download_url": dl_url,
                    "fit_mode": fit_mode,
                    "fit_badge": fit_badge,
                    "hardware_fit": hw_fit,
                    "recommended_ctx_size": int(
                        profile.get("recommended_ctx_size") or 8192
                    ),
                    "n_gpu_layers": int(profile.get("n_gpu_layers") or 0),
                    "advisory": str(
                        profile.get("advisory") or hw_fit.get("advisory") or ""
                    ),
                }
            )

    files_out.sort(key=lambda x: (x["size_bytes"] or 0, x["quantization"]))
    return 200, {
        "success": True,
        "offline": False,
        "repo_id": clean_repo,
        "files": files_out,
    }


def set_installed_image_model(model_tag: str, is_installed: bool = True) -> None:
    p = _get_installed_image_models_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cur = get_installed_image_models()
    clean_tag = model_tag.strip().lower()
    if is_installed:
        if not any(m.get("tag", "").lower() == clean_tag for m in cur):
            matching = [
                m for m in DEFAULT_RECOMMENDED_MODELS if m["tag"].lower() == clean_tag
            ]
            item = (
                dict(matching[0])
                if matching
                else {
                    "name": model_tag,
                    "tag": model_tag,
                    "size": "2.3 GB",
                    "desc": "Local Text-to-Image Synthesis Model",
                    "category": "Image Synthesis (Local)",
                }
            )
            cur.append(item)
    else:
        cur = [m for m in cur if m.get("tag", "").lower() != clean_tag]
    try:
        p.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        invalidate_local_models_cache()
    except Exception:
        _log.debug(
            "set_installed_image_model (line 1597) suppressed exception", exc_info=True
        )
