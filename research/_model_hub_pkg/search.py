"""Internal search submodule for research/model_hub.py."""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from research import (
    gguf_utils,
    internet_service,
    model_resource_manager,
    net_guard,
)
from research._model_hub_pkg.catalog import (
    ALLOWED_HUB_HOST_SUFFIXES,
    CURATED_HF_FALLBACK_CATALOG,
    CURATED_OLLAMA_CATALOG,
    HUB_CACHE_TTL_SECONDS,
    MAX_REDIRECTS,
    MAX_REMOTE_JSON_BYTES,
    PARAM_SIZE_RE,
    SHARD_RE,
    _atomic_write_json,
    get_hub_cache_path,
)

# ---------------------------------------------------------------------------
# Security Helpers: Air-Gap, net_guard, Redirect Guard, Host Allowlist
# ---------------------------------------------------------------------------


_log = logging.getLogger("research.model_hub")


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
) -> tuple[urllib.parse.SplitResult, list[str]]:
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
        req._hub_redirect_count = count  # type: ignore[attr-defined]
        if new_req is not None:
            new_req._hub_redirect_count = count  # type: ignore[attr-defined]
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
    internet_enabled_fn: Callable[[], bool] | None = None,
    allow_private: bool = False,
    headers: dict[str, str] | None = None,
    open_fn: Callable[..., Any] | None = None,
    max_bytes: int = MAX_REMOTE_JSON_BYTES,
) -> Any:
    check_net = internet_enabled_fn or internet_service.is_internet_enabled
    if not check_net():
        raise PermissionError("Internet access is disabled (Air-Gap Mode).")
    validate_hub_url(url, allow_private=allow_private)
    req_headers: dict[str, str] = {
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


def _infer_capabilities(name: str, tags: Sequence[str] = ()) -> list[str]:
    low = (name + " " + " ".join(str(t) for t in tags)).lower()
    caps: list[str] = []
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
    return gguf_utils.parse_gguf_quantization(filename)


def _fit_badge_from_mode(fit_mode: str) -> dict[str, str]:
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
    gguf_path: Path | None = None,
    hw_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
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


def _load_hub_cache() -> dict[str, Any]:
    p = get_hub_cache_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception as exc:
            _log.debug("Ignoring hub cache read error: %s", exc)
    return {"searches": {}, "details": {}}


def _save_hub_cache(cache: dict[str, Any]) -> None:
    try:
        # Keep cache bounded to 64 search keys and 64 detail keys
        for bucket in ("searches", "details"):
            items = cache.get(bucket, {})
            if isinstance(items, dict) and len(items) > 64:
                sorted_keys = sorted(items.keys(), key=lambda k: items[k].get("ts", 0))
                for k in sorted_keys[:-64]:
                    items.pop(k, None)
        _atomic_write_json(get_hub_cache_path(), cache)
    except Exception as exc:
        _log.debug("Ignoring hub cache write error: %s", exc)


# ---------------------------------------------------------------------------
# Remote Providers: Hugging Face GGUF & Ollama Library
# ---------------------------------------------------------------------------


def _search_huggingface_remote(
    query: str,
    *,
    limit: int = 16,
    timeout: float = 8.0,
    internet_enabled_fn: Callable[[], bool] | None = None,
    allow_private: bool = False,
    headers: dict[str, str] | None = None,
    open_fn: Callable[..., Any] | None = None,
    max_bytes: int = MAX_REMOTE_JSON_BYTES,
) -> list[dict[str, Any]]:
    params = {
        "filter": "gguf",
        "sort": "downloads",
        "direction": "-1",
        "limit": str(max(1, min(int(limit), 40))),
    }
    if query.strip():
        params["search"] = query.strip()
    url = "https://huggingface.co/api/models?" + urllib.parse.urlencode(params)
    fetch_kwargs: dict[str, Any] = {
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

    out: list[dict[str, Any]] = []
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
    repo_id: str, tree_entries: Sequence[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Groups HF repo GGUF files into logical quantization variants (merging split shards) + mmproj files."""
    mmproj_files: list[dict[str, Any]] = []
    shard_groups: dict[str, list[tuple[int, int, dict[str, Any]]]] = {}
    singles: list[dict[str, Any]] = []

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
        raw_lfs = entry.get("lfs")
        lfs: dict[str, Any] = raw_lfs if isinstance(raw_lfs, dict) else {}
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

    quantizations: list[dict[str, Any]] = []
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


def _search_ollama_catalog(query: str) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    out: list[dict[str, Any]] = []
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
    hw_snapshot: dict[str, Any] | None = None,
    internet_enabled_fn: Callable[[], bool] | None = None,
    allow_private: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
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
        from research import hardware_deep_probe

        snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)

    results: list[dict[str, Any]] = []
    source_notes: list[str] = []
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
        hf_items: list[dict[str, Any]] | None = None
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
    enriched: list[dict[str, Any]] = []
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
    hw_snapshot: dict[str, Any] | None = None,
    internet_enabled_fn: Callable[[], bool] | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Fetches detailed quantization variants, split shard lists, mmproj files, and hardware fit."""
    mid = (model_id or "").strip()
    if not mid:
        return {"success": False, "error": "model_id is required."}
    reg = (registry or "huggingface").strip().lower()
    check_net = internet_enabled_fn or internet_service.is_internet_enabled
    online = bool(check_net())

    snap = hw_snapshot
    if snap is None:
        from research import hardware_deep_probe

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
    detail_data: dict[str, Any] | None = None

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
