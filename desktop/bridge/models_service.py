# ruff: noqa: E402
"""Local model lifecycle, Ollama probes/vision, GGUF import, catalog, and storage."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import (
    _DEEP_HW_SNAPSHOT_COORDINATOR,
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
    _runtime_telemetry_broadcaster,
    _validate_model_name_param,
    _wake_runtime_lifecycle_waiters,
)
from .lazy import (
    BONSAI_MODEL_CATALOG,
    FREE_CLOUD_IMAGE_CATALOG,
    LOCAL_IMAGE_MODEL_CATALOG,
    OLLAMA_LOOPBACK_ENDPOINT,
    SidecarRuntimeManager,
    _atomic_io_mod,
    _connected_folders_mgr,
    _iter_safe_gguf_files,
    _LazySingletonProxy,
    _LazySymbolProxy,
    _model_hub_mod,
    _model_resource_manager_mod,
    _open_ollama_loopback,
    _sidecar_installer_mod,
    _walk_safe_gguf_files,
    append_log,
    assess_model_hardware_fit,
    fetch_ollama_tags,
    get_gguf_models_dir,
    get_image_models_dir,
    get_model_spec,
    get_provider_key,
    get_user_config_path,
    ingest,
    inspect_gguf_metadata,
    is_cloud_model,
    is_factcheck_enabled,
    is_internet_enabled,
    iterative_retrieve_workspace_context,
    list_available_cloud_models,
    load_cloud_config,
    load_user_config,
    memory_optimizer,
    model_resource_manager,
    net_guard,
    parse_gguf_quantization,
    platform_ops,
    probe_hardware_fit_inputs,
    probe_ollama_endpoint,
    save_user_config,
    set_active_cloud_model,
    set_factcheck_enabled,
    set_internet_enabled,
    workspace_guard,
)
from .logging_store import _log
from .presets import _gguf_indexer, _plugin_mgr, _sidecar_mgr
from .state import runtime_state


def _invalidate_deep_hardware_snapshot_cache() -> None:
    _DEEP_HW_SNAPSHOT_COORDINATOR.invalidate()
    runtime_state.hardware_cache = None
    runtime_state.hardware_cache_ts = 0.0


def _is_truthy_query_flag(query_params: dict[str, list[str]] | None, key: str) -> bool:
    if not query_params:
        return False
    raw = str((query_params.get(key) or [""])[0] or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


_ALLOWED_HW_RESOURCE_PROFILES: tuple[str, ...] = (
    "auto_balanced",
    "max_context",
    "max_speed",
    "qlora_training_guard",
)


def _get_saved_hw_resource_profile() -> str:
    try:
        saved = (
            str(
                load_user_config(get_user_config_path()).get(
                    "hw_resource_profile", "auto_balanced"
                )
                or "auto_balanced"
            )
            .strip()
            .lower()
        )
        return saved if saved in _ALLOWED_HW_RESOURCE_PROFILES else "auto_balanced"
    except Exception:
        _log.debug(
            "_get_saved_hw_resource_profile suppressed exception",
            exc_info=True,
        )
        return "auto_balanced"


def _resolve_hw_resource_profile(
    query_params: dict[str, list[str]] | None,
    *,
    fallback_to_saved: bool = True,
) -> str:
    req_prof = (
        str(((query_params or {}).get("profile") or [""])[0] or "").strip().lower()
    )
    if req_prof in _ALLOWED_HW_RESOURCE_PROFILES:
        return req_prof
    return _get_saved_hw_resource_profile() if fallback_to_saved else "auto_balanced"


_ALLOWED_LOAD_CONFIG_KV_DTYPES = ("f16", "q8_0", "q4_0")
_MAX_LOAD_CONFIG_IDLE_TTL_MINUTES = 10080
_MIN_DRAFT_MAX_TOKENS = 1
_MAX_DRAFT_MAX_TOKENS = 64
_DEFAULT_DRAFT_MAX_TOKENS = 16
_DEFAULT_DRAFT_P_MIN = 0.25


def _validate_draft_model_name(draft_name: str) -> tuple[bool, str]:
    """Validates a draft model name against path traversal and unsafe characters."""
    clean = str(draft_name or "").strip()
    if not clean:
        return False, "Draft model name cannot be empty."
    ok_m, err_m = _validate_model_name_param(clean)
    if not ok_m:
        return False, f"Invalid draft model name: {err_m}"
    if (
        ".." in clean
        or "/" in clean
        or "\\" in clean
        or any(ord(ch) < 32 for ch in clean)
    ):
        return False, "Invalid draft model name: path traversal rejected."
    return True, ""


def _resolve_and_validate_draft_model(
    target_model_name: str,
    target_gguf_path: Path | None,
    draft_model_name: str,
) -> tuple[bool, str, Path | None, float, str]:
    """Resolves and validates a candidate draft GGUF model against the target model."""
    clean_draft = str(draft_model_name or "").strip()
    ok_name, err_name = _validate_draft_model_name(clean_draft)
    if not ok_name:
        return False, err_name, None, 0.0, ""
    if _model_names_match(target_model_name, clean_draft):
        return (
            False,
            "Draft model cannot be the same as the target model.",
            None,
            0.0,
            "",
        )

    draft_path, draft_size_gb = _resolve_gguf_model_metadata(clean_draft)
    if draft_path is None:
        return (
            False,
            f"Draft model '{clean_draft}' was not found among installed local GGUF models.",
            None,
            0.0,
            "",
        )
    if draft_path.is_symlink() or ingest._is_symlink_or_reparse(str(draft_path)):
        return False, "Symlinked draft model path rejected.", None, 0.0, ""
    if not draft_path.is_file():
        return (
            False,
            f"Draft model '{clean_draft}' is not a regular GGUF file.",
            None,
            0.0,
            "",
        )

    if target_gguf_path is None or not target_gguf_path.is_file():
        return (
            False,
            "Cannot verify draft model compatibility because target GGUF file is unavailable.",
            None,
            0.0,
            "",
        )
    if target_gguf_path.is_symlink() or ingest._is_symlink_or_reparse(
        str(target_gguf_path)
    ):
        return (
            False,
            "Target GGUF path is symlinked; rejecting draft pairing.",
            None,
            0.0,
            "",
        )

    target_meta = model_resource_manager.inspect_gguf_metadata(target_gguf_path)
    draft_meta = model_resource_manager.inspect_gguf_metadata(draft_path)
    ok_compat, compat_msg = model_resource_manager.check_draft_model_compatibility(
        target_meta, draft_meta
    )
    if not ok_compat:
        return False, compat_msg, None, 0.0, ""

    eff_size_gb = float(draft_meta.get("file_size_gb") or draft_size_gb or 0.5)
    return True, "", draft_path, eff_size_gb, compat_msg


def _list_compatible_draft_candidates(
    target_model_name: str,
    target_gguf_path: Path | None,
) -> list[dict[str, Any]]:
    """Lists smaller, vocabulary-compatible installed/indexed local GGUF draft models."""
    if target_gguf_path is None or not target_gguf_path.is_file():
        return []
    if target_gguf_path.is_symlink() or ingest._is_symlink_or_reparse(
        str(target_gguf_path)
    ):
        return []
    target_meta = model_resource_manager.inspect_gguf_metadata(target_gguf_path)
    if not target_meta.get("valid"):
        return []

    raw_entries: list[dict[str, Any]] = []
    try:
        mgr = _get_active_sidecar_manager()
        raw_entries.extend(mgr.list_installed_gguf_models() or [])
    except Exception:
        _log.debug(
            "_list_compatible_draft_candidates installed lookup suppressed",
            exc_info=True,
        )
    try:
        raw_entries.extend(_gguf_indexer.list_indexed_models(include_fit=False) or [])
    except Exception:
        _log.debug(
            "_list_compatible_draft_candidates indexed lookup suppressed",
            exc_info=True,
        )

    candidates: list[dict[str, Any]] = []
    seen_resolved: set[str] = set()
    try:
        seen_resolved.add(str(target_gguf_path.resolve()))
    except OSError:
        pass

    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        p_raw = str(entry.get("path") or "").strip()
        if not p_raw:
            continue
        p = Path(p_raw)
        if p.is_symlink() or ingest._is_symlink_or_reparse(str(p)) or not p.is_file():
            continue
        try:
            resolved = str(p.resolve())
        except OSError:
            continue
        if resolved in seen_resolved:
            continue
        seen_resolved.add(resolved)

        cand_name = str(entry.get("name") or p.name).strip()
        if not cand_name or _model_names_match(cand_name, target_model_name):
            continue

        draft_meta = model_resource_manager.inspect_gguf_metadata(p)
        ok_compat, compat_label = (
            model_resource_manager.check_draft_model_compatibility(
                target_meta, draft_meta
            )
        )
        if not ok_compat:
            continue

        size_gb = float(
            draft_meta.get("file_size_gb")
            or entry.get("size_gb")
            or entry.get("file_size_gb")
            or 0.0
        )
        candidates.append(
            {
                "name": cand_name,
                "size_gb": round(size_gb, 2),
                "arch": draft_meta.get("arch"),
                "tokenizer_model": draft_meta.get("tokenizer_model"),
                "tokenizer_pre": draft_meta.get("tokenizer_pre"),
                "vocab_size": draft_meta.get("vocab_size"),
                "compatibility_label": compat_label,
            }
        )

    candidates.sort(
        key=lambda item: (
            float(item.get("size_gb") or 0.0),
            str(item.get("name") or "").lower(),
        )
    )
    return candidates


def _resolve_gguf_model_metadata(model_name: str) -> tuple[Path | None, float]:
    """Resolves a local GGUF model name to (gguf_path, size_gb) across installed and indexed libraries."""
    clean = str(model_name or "").strip()
    if not clean:
        return None, 4.0
    try:
        mgr = _get_active_sidecar_manager()
        for entry in mgr.list_installed_gguf_models():
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                sz = float(entry.get("size_gb") or entry.get("file_size_gb") or 0.0)
                if sz <= 0.0 and p.is_file():
                    sz = max(0.1, round(p.stat().st_size / (1024**3), 2))
                return (p if p.is_file() else None), (sz if sz > 0.0 else 4.0)
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata installed lookup suppressed", exc_info=True
        )
    try:
        for entry in _gguf_indexer.list_indexed_models(include_fit=False):
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                sz = float(entry.get("size_gb") or 0.0)
                if sz <= 0.0 and p.is_file():
                    sz = max(0.1, round(p.stat().st_size / (1024**3), 2))
                return (p if p.is_file() else None), (sz if sz > 0.0 else 4.0)
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata indexed lookup suppressed", exc_info=True
        )
    try:
        local_models, _ = get_all_installed_local_models()
        for entry in local_models:
            if _model_names_match(str(entry.get("name") or ""), clean):
                p_raw = entry.get("path")
                p = Path(str(p_raw)) if p_raw else None
                sz = float(entry.get("size_gb") or entry.get("file_size_gb") or 0.0)
                if sz <= 0.0 and p is not None and p.is_file():
                    sz = max(0.1, round(p.stat().st_size / (1024**3), 2))
                return (p if (p is not None and p.is_file()) else None), (
                    sz if sz > 0.0 else 4.0
                )
    except Exception:
        _log.debug(
            "_resolve_gguf_model_metadata local lookup suppressed", exc_info=True
        )
    return None, 4.0


def _lookup_saved_model_load_override(
    cfg_d: dict[str, Any], model_name: str
) -> tuple[str, dict[str, Any]]:
    """Returns (matched_key, override_dict) for model_name in cfg_d['model_load_configs']."""
    mlc = cfg_d.get("model_load_configs")
    if not isinstance(mlc, dict):
        return model_name, {}
    if model_name in mlc and isinstance(mlc[model_name], dict):
        return model_name, dict(mlc[model_name])
    clean_low = model_name.strip().lower()
    stem_low = clean_low[:-5] if clean_low.endswith(".gguf") else clean_low
    for k, v in mlc.items():
        if not isinstance(v, dict):
            continue
        k_low = str(k).strip().lower()
        k_stem = k_low[:-5] if k_low.endswith(".gguf") else k_low
        if k_low == clean_low or k_stem == stem_low:
            return str(k), dict(v)
    return model_name, {}


def _build_effective_load_config_response(
    model_name: str,
    cfg_d: dict[str, Any],
    saved_override: dict[str, Any],
    solved: dict[str, Any],
    prof: str,
    *,
    preview_overrides: dict[str, Any] | None = None,
    compatible_draft_models: list[dict[str, Any]] | None = None,
    draft_compatibility_label: str = "",
) -> dict[str, Any]:
    defaults_ttl = cfg_d.get("default_idle_ttl_minutes")
    default_ttl_min = (
        int(defaults_ttl)
        if isinstance(defaults_ttl, int) and not isinstance(defaults_ttl, bool)
        else 5
    )
    defaults_evict = cfg_d.get("default_auto_evict")
    default_auto_evict = (
        bool(defaults_evict) if isinstance(defaults_evict, bool) else True
    )
    active_ovr = preview_overrides if preview_overrides is not None else saved_override
    eff_ttl = (
        int(active_ovr["idle_ttl_minutes"])
        if "idle_ttl_minutes" in active_ovr
        and active_ovr["idle_ttl_minutes"] is not None
        else default_ttl_min
    )
    eff_auto_evict = (
        bool(active_ovr["auto_evict"])
        if "auto_evict" in active_ovr and active_ovr["auto_evict"] is not None
        else default_auto_evict
    )
    arch_d = solved.get("arch") if isinstance(solved.get("arch"), dict) else {}
    total_layers = int(arch_d.get("num_layers") or 32)
    native_ctx = int(arch_d.get("native_ctx") or 32768)
    eff_ngl = int(
        solved.get("offload_layers_actual")
        if solved.get("offload_layers_actual") is not None
        else min(total_layers, int(solved.get("n_gpu_layers") or 0))
    )
    eff_kv_k = str(solved.get("kv_cache_k") or solved.get("kv_dtype") or "q8_0")
    eff_kv_v = str(solved.get("kv_cache_v") or solved.get("kv_dtype") or "q8_0")
    eff_draft_model = solved.get("draft_model") or None
    raw_draft_max_tokens = solved.get("draft_max_tokens")
    eff_draft_max_tokens = (
        int(raw_draft_max_tokens)
        if raw_draft_max_tokens is not None
        else _DEFAULT_DRAFT_MAX_TOKENS
    )
    raw_draft_p_min = solved.get("draft_p_min")
    eff_draft_p_min = (
        float(raw_draft_p_min) if raw_draft_p_min is not None else _DEFAULT_DRAFT_P_MIN
    )
    return {
        "success": True,
        "model": model_name,
        "hw_resource_profile": prof,
        "has_custom_override": bool(saved_override),
        "saved_override": dict(saved_override),
        "defaults": {
            "idle_ttl_minutes": default_ttl_min,
            "auto_evict": default_auto_evict,
        },
        "compatible_draft_models": list(compatible_draft_models or []),
        "effective": {
            "ctx_size": int(solved.get("recommended_ctx_size") or 4096),
            "native_ctx": native_ctx,
            "n_gpu_layers": eff_ngl,
            "total_layers": total_layers,
            "kv_cache_k": eff_kv_k,
            "kv_cache_v": eff_kv_v,
            "flash_attention": bool(solved.get("flash_attention", True)),
            "offload_kv_cache_to_gpu": bool(solved.get("kv_on_gpu", True)),
            "idle_ttl_minutes": eff_ttl,
            "auto_evict": eff_auto_evict,
            "draft_model": eff_draft_model,
            "draft_max_tokens": eff_draft_max_tokens,
            "draft_p_min": eff_draft_p_min,
            "draft_compatibility_label": draft_compatibility_label
            if eff_draft_model
            else "",
        },
        "fit": solved,
    }


def _handle_get_model_load_config(
    query_params: dict[str, list[str]],
) -> tuple[int, dict[str, Any]]:
    """Handles GET /api/models/load_config with optional live VRAM fit preview params."""
    try:
        cfg_d = load_user_config(get_user_config_path())
    except Exception:
        _log.debug(
            "_handle_get_model_load_config load_user_config suppressed", exc_info=True
        )
        cfg_d = {}

    prof = _resolve_hw_resource_profile(query_params, fallback_to_saved=True)
    model_name = str((query_params.get("model") or [""])[0] or "").strip()
    if not model_name:
        defaults_ttl = cfg_d.get("default_idle_ttl_minutes")
        default_ttl_min = (
            int(defaults_ttl)
            if isinstance(defaults_ttl, int) and not isinstance(defaults_ttl, bool)
            else 5
        )
        defaults_evict = cfg_d.get("default_auto_evict")
        default_auto_evict = (
            bool(defaults_evict) if isinstance(defaults_evict, bool) else True
        )
        return 200, {
            "success": True,
            "hw_resource_profile": prof,
            "defaults": {
                "idle_ttl_minutes": default_ttl_min,
                "auto_evict": default_auto_evict,
            },
            "model_load_configs": dict(cfg_d.get("model_load_configs") or {}),
        }

    ok_m, err_m = _validate_model_name_param(model_name)
    if not ok_m:
        return 400, {"success": False, "error": err_m}
    if ".." in model_name or "\\" in model_name or model_name.startswith("/"):
        return 400, {
            "success": False,
            "error": "Invalid model name: path traversal rejected.",
        }

    _, saved_override = _lookup_saved_model_load_override(cfg_d, model_name)
    preview_ovr: dict[str, Any] = dict(saved_override)

    def _qp(key: str) -> str | None:
        vals = query_params.get(key)
        if not vals:
            return None
        raw = str(vals[0] or "").strip()
        return raw if raw != "" else None

    raw_ctx = _qp("ctx_size")
    if raw_ctx is not None:
        try:
            preview_ovr["ctx_size"] = int(raw_ctx)
        except ValueError:
            return 400, {"success": False, "error": "'ctx_size' must be an integer"}
    raw_ngl = _qp("n_gpu_layers")
    if raw_ngl is not None:
        try:
            preview_ovr["n_gpu_layers"] = int(raw_ngl)
        except ValueError:
            return 400, {"success": False, "error": "'n_gpu_layers' must be an integer"}
    for kv_key in ("kv_cache_k", "kv_cache_v"):
        raw_kv = _qp(kv_key)
        if raw_kv is not None:
            kv_low = raw_kv.lower()
            if kv_low not in _ALLOWED_LOAD_CONFIG_KV_DTYPES:
                return 400, {
                    "success": False,
                    "error": f"Unsupported {kv_key} '{kv_low}'; must be one of {_ALLOWED_LOAD_CONFIG_KV_DTYPES}",
                }
            preview_ovr[kv_key] = kv_low
    for bool_key in ("flash_attention", "offload_kv_cache_to_gpu"):
        raw_b = _qp(bool_key)
        if raw_b is not None:
            low_b = raw_b.lower()
            if low_b in ("1", "true", "yes", "on"):
                preview_ovr[bool_key] = True
            elif low_b in ("0", "false", "no", "off"):
                preview_ovr[bool_key] = False
            else:
                return 400, {
                    "success": False,
                    "error": f"'{bool_key}' must be a boolean",
                }

    draft_query_provided = "draft_model" in query_params
    if draft_query_provided:
        raw_draft = str((query_params.get("draft_model") or [""])[0] or "").strip()
        if raw_draft == "" or raw_draft.lower() in ("none", "off"):
            preview_ovr.pop("draft_model", None)
        else:
            preview_ovr["draft_model"] = raw_draft

    raw_draft_max = _qp("draft_max_tokens")
    if raw_draft_max is not None:
        try:
            parsed_dmax = int(raw_draft_max)
        except ValueError:
            return 400, {
                "success": False,
                "error": "'draft_max_tokens' must be an integer",
            }
        if parsed_dmax < _MIN_DRAFT_MAX_TOKENS or parsed_dmax > _MAX_DRAFT_MAX_TOKENS:
            return 400, {
                "success": False,
                "error": f"'draft_max_tokens' must be an integer between {_MIN_DRAFT_MAX_TOKENS} and {_MAX_DRAFT_MAX_TOKENS}",
            }
        preview_ovr["draft_max_tokens"] = parsed_dmax

    raw_draft_pmin = _qp("draft_p_min")
    if raw_draft_pmin is not None:
        try:
            parsed_pmin = float(raw_draft_pmin)
        except ValueError:
            return 400, {"success": False, "error": "'draft_p_min' must be a number"}
        if not math.isfinite(parsed_pmin) or parsed_pmin < 0.0 or parsed_pmin > 1.0:
            return 400, {
                "success": False,
                "error": "'draft_p_min' must be a number between 0.0 and 1.0",
            }
        preview_ovr["draft_p_min"] = round(parsed_pmin, 4)

    gguf_path, size_gb = _resolve_gguf_model_metadata(model_name)
    compatible_drafts = _list_compatible_draft_candidates(model_name, gguf_path)

    draft_name_eff: str | None = None
    draft_path_eff: Path | None = None
    draft_size_eff: float | None = None
    draft_compat_label = ""
    raw_preview_draft = preview_ovr.get("draft_model")
    if isinstance(raw_preview_draft, str) and raw_preview_draft.strip():
        ok_draft, err_draft, d_path, d_size, d_label = (
            _resolve_and_validate_draft_model(
                model_name, gguf_path, raw_preview_draft.strip()
            )
        )
        if not ok_draft:
            if draft_query_provided:
                return 400, {"success": False, "error": err_draft}
            # Saved draft model may have been deleted; ignore gracefully on initial GET
            preview_ovr.pop("draft_model", None)
        else:
            draft_name_eff = raw_preview_draft.strip()
            draft_path_eff = d_path
            draft_size_eff = d_size
            draft_compat_label = d_label

    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    try:
        solved = model_resource_manager.solve_optimal_runtime_profile(
            model_name=model_name,
            weight_gb=size_gb,
            hw_snapshot=snap,
            gguf_path=gguf_path,
            profile=prof,
            overrides=preview_ovr or None,
            draft_model_name=draft_name_eff,
            draft_weight_gb=draft_size_eff,
            draft_gguf_path=draft_path_eff,
        )
    except ValueError as exc:
        return 400, {"success": False, "error": str(exc)}

    return 200, _build_effective_load_config_response(
        model_name,
        cfg_d,
        saved_override,
        solved,
        prof,
        preview_overrides=preview_ovr,
        compatible_draft_models=compatible_drafts,
        draft_compatibility_label=draft_compat_label,
    )


def _handle_post_model_load_config(
    body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Handles POST /api/models/load_config to validate, clamp, persist, and optionally reload."""
    if not isinstance(body, dict):
        return 400, {"success": False, "error": "Request body must be a JSON object"}

    cfg_p = get_user_config_path()
    try:
        cfg_d = load_user_config(cfg_p)
    except Exception:
        _log.debug(
            "_handle_post_model_load_config load_user_config suppressed", exc_info=True
        )
        cfg_d = {
            "schema_version": 1,
            "allowed_models": [],
            "preferred_models": {},
            "privacy_mode": "local-only",
        }

    # Optional global defaults update
    defaults_in = body.get("defaults")
    if isinstance(defaults_in, dict):
        if (
            "idle_ttl_minutes" in defaults_in
            and defaults_in["idle_ttl_minutes"] is not None
        ):
            v = defaults_in["idle_ttl_minutes"]
            if (
                isinstance(v, bool)
                or not isinstance(v, int)
                or v < 0
                or v > _MAX_LOAD_CONFIG_IDLE_TTL_MINUTES
            ):
                return 400, {
                    "success": False,
                    "error": f"defaults.idle_ttl_minutes must be an integer between 0 and {_MAX_LOAD_CONFIG_IDLE_TTL_MINUTES}",
                }
            cfg_d["default_idle_ttl_minutes"] = v
        if "auto_evict" in defaults_in and defaults_in["auto_evict"] is not None:
            if not isinstance(defaults_in["auto_evict"], bool):
                return 400, {
                    "success": False,
                    "error": "defaults.auto_evict must be a boolean",
                }
            cfg_d["default_auto_evict"] = defaults_in["auto_evict"]

    model_name = str(body.get("model") or "").strip()
    reset_flag = bool(body.get("reset", False))
    load_now = bool(body.get("load_now", False) or body.get("reload", False))
    prof = _get_saved_hw_resource_profile()

    if not model_name:
        try:
            save_user_config(cfg_d, cfg_p)
        except Exception as exc:
            _log.warning("Failed to save global load config defaults: %s", exc)
            return 500, {"success": False, "error": f"Failed to persist config: {exc}"}
        return 200, {
            "success": True,
            "hw_resource_profile": prof,
            "defaults": {
                "idle_ttl_minutes": int(cfg_d.get("default_idle_ttl_minutes", 5)),
                "auto_evict": bool(cfg_d.get("default_auto_evict", True)),
            },
        }

    ok_m, err_m = _validate_model_name_param(model_name)
    if not ok_m:
        return 400, {"success": False, "error": err_m}
    if ".." in model_name or "\\" in model_name or model_name.startswith("/"):
        return 400, {
            "success": False,
            "error": "Invalid model name: path traversal rejected.",
        }

    gguf_path, size_gb = _resolve_gguf_model_metadata(model_name)
    try:
        arch = model_resource_manager.resolve_model_arch(
            model_name, gguf_path=gguf_path, weight_gb=size_gb, strict_gguf=False
        )
    except Exception:
        _log.debug(
            "_handle_post_model_load_config resolve_model_arch fallback", exc_info=True
        )
        arch = None
    native_ctx = int(arch.native_ctx) if arch is not None else 32768
    total_layers = int(arch.num_layers) if arch is not None else 32

    mlc = dict(cfg_d.get("model_load_configs") or {})
    matched_key, _ = _lookup_saved_model_load_override(cfg_d, model_name)

    draft_name_eff: str | None = None
    draft_path_eff: Path | None = None
    draft_size_eff: float | None = None
    draft_compat_label = ""

    if reset_flag:
        mlc.pop(matched_key, None)
        mlc.pop(model_name, None)
        saved_override: dict[str, Any] = {}
    else:
        raw_cfg = body.get("config")
        if raw_cfg is None:
            raw_cfg = body.get("overrides")
        if raw_cfg is None:
            raw_cfg = {
                k: body[k]
                for k in (
                    "ctx_size",
                    "n_gpu_layers",
                    "kv_cache_k",
                    "kv_cache_v",
                    "flash_attention",
                    "offload_kv_cache_to_gpu",
                    "idle_ttl_minutes",
                    "auto_evict",
                    "draft_model",
                    "draft_max_tokens",
                    "draft_p_min",
                )
                if k in body
            }
        if not isinstance(raw_cfg, dict):
            return 400, {"success": False, "error": "'config' must be a JSON object"}

        cleaned: dict[str, Any] = {}
        allowed_keys = {
            "ctx_size",
            "n_gpu_layers",
            "kv_cache_k",
            "kv_cache_v",
            "flash_attention",
            "offload_kv_cache_to_gpu",
            "idle_ttl_minutes",
            "auto_evict",
            "draft_model",
            "draft_max_tokens",
            "draft_p_min",
        }
        unknown_keys = set(raw_cfg.keys()) - allowed_keys
        if unknown_keys:
            return 400, {
                "success": False,
                "error": f"Unknown load config keys rejected: {sorted(list(unknown_keys))}",
            }

        if "ctx_size" in raw_cfg and raw_cfg["ctx_size"] is not None:
            v = raw_cfg["ctx_size"]
            if isinstance(v, bool) or not isinstance(v, int):
                return 400, {"success": False, "error": "'ctx_size' must be an integer"}
            cleaned["ctx_size"] = max(512, min(native_ctx, int(v)))

        if "n_gpu_layers" in raw_cfg and raw_cfg["n_gpu_layers"] is not None:
            v = raw_cfg["n_gpu_layers"]
            if isinstance(v, bool) or not isinstance(v, int):
                return 400, {
                    "success": False,
                    "error": "'n_gpu_layers' must be an integer",
                }
            cleaned["n_gpu_layers"] = max(0, min(total_layers, int(v)))

        for kv_field in ("kv_cache_k", "kv_cache_v"):
            if kv_field in raw_cfg and raw_cfg[kv_field] is not None:
                v = raw_cfg[kv_field]
                if (
                    not isinstance(v, str)
                    or v.strip().lower() not in _ALLOWED_LOAD_CONFIG_KV_DTYPES
                ):
                    return 400, {
                        "success": False,
                        "error": f"Unsupported {kv_field} '{v}'; must be one of {_ALLOWED_LOAD_CONFIG_KV_DTYPES}",
                    }
                cleaned[kv_field] = v.strip().lower()

        for bool_field in ("flash_attention", "offload_kv_cache_to_gpu", "auto_evict"):
            if bool_field in raw_cfg and raw_cfg[bool_field] is not None:
                if not isinstance(raw_cfg[bool_field], bool):
                    return 400, {
                        "success": False,
                        "error": f"'{bool_field}' must be a boolean",
                    }
                cleaned[bool_field] = raw_cfg[bool_field]

        if "idle_ttl_minutes" in raw_cfg and raw_cfg["idle_ttl_minutes"] is not None:
            v = raw_cfg["idle_ttl_minutes"]
            if (
                isinstance(v, bool)
                or not isinstance(v, int)
                or v < 0
                or v > _MAX_LOAD_CONFIG_IDLE_TTL_MINUTES
            ):
                return 400, {
                    "success": False,
                    "error": f"'idle_ttl_minutes' must be an integer between 0 and {_MAX_LOAD_CONFIG_IDLE_TTL_MINUTES}",
                }
            cleaned["idle_ttl_minutes"] = int(v)

        if "draft_model" in raw_cfg and raw_cfg["draft_model"] is not None:
            v = raw_cfg["draft_model"]
            if not isinstance(v, str):
                return 400, {
                    "success": False,
                    "error": "'draft_model' must be a string or null",
                }
            clean_draft = v.strip()
            if clean_draft and clean_draft.lower() not in ("none", "off"):
                ok_draft, err_draft, d_path, d_size, d_label = (
                    _resolve_and_validate_draft_model(
                        model_name, gguf_path, clean_draft
                    )
                )
                if not ok_draft:
                    return 400, {"success": False, "error": err_draft}
                cleaned["draft_model"] = clean_draft
                draft_name_eff = clean_draft
                draft_path_eff = d_path
                draft_size_eff = d_size
                draft_compat_label = d_label

        if "draft_max_tokens" in raw_cfg and raw_cfg["draft_max_tokens"] is not None:
            v = raw_cfg["draft_max_tokens"]
            if (
                isinstance(v, bool)
                or not isinstance(v, int)
                or v < _MIN_DRAFT_MAX_TOKENS
                or v > _MAX_DRAFT_MAX_TOKENS
            ):
                return 400, {
                    "success": False,
                    "error": f"'draft_max_tokens' must be an integer between {_MIN_DRAFT_MAX_TOKENS} and {_MAX_DRAFT_MAX_TOKENS}",
                }
            if draft_name_eff is not None:
                cleaned["draft_max_tokens"] = int(v)

        if "draft_p_min" in raw_cfg and raw_cfg["draft_p_min"] is not None:
            v = raw_cfg["draft_p_min"]
            if (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(float(v))
                or float(v) < 0.0
                or float(v) > 1.0
            ):
                return 400, {
                    "success": False,
                    "error": "'draft_p_min' must be a number between 0.0 and 1.0",
                }
            if draft_name_eff is not None:
                cleaned["draft_p_min"] = round(float(v), 4)

        if matched_key != model_name:
            mlc.pop(matched_key, None)
        if cleaned:
            mlc[model_name] = cleaned
        else:
            mlc.pop(model_name, None)
        saved_override = dict(cleaned)

    cfg_d["model_load_configs"] = mlc
    try:
        save_user_config(cfg_d, cfg_p)
    except Exception as exc:
        _log.warning(
            "Failed to save per-model load config for '%s': %s", model_name, exc
        )
        return 500, {"success": False, "error": f"Failed to persist config: {exc}"}

    compatible_drafts = _list_compatible_draft_candidates(model_name, gguf_path)
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    solved = model_resource_manager.solve_optimal_runtime_profile(
        model_name=model_name,
        weight_gb=size_gb,
        hw_snapshot=snap,
        gguf_path=gguf_path,
        profile=prof,
        overrides=saved_override or None,
        draft_model_name=draft_name_eff,
        draft_weight_gb=draft_size_eff,
        draft_gguf_path=draft_path_eff,
    )
    resp = _build_effective_load_config_response(
        model_name,
        cfg_d,
        saved_override,
        solved,
        prof,
        compatible_draft_models=compatible_drafts,
        draft_compatibility_label=draft_compat_label,
    )
    reloading = False
    reload_reason: str | None = None
    if load_now:
        set_current_model(model_name)
        runtime, _ = _resolve_local_model_runtime(model_name)
        reloading = _start_async_model_preload(model_name, force_restart=True)
        if reloading:
            engine_label = (
                runtime if runtime in ("llama.cpp", "ollama") else "llama.cpp"
            )
            _runtime_lifecycle_mgr.begin_load(
                model_name,
                engine=engine_label,
                progress_pct=15,
                message=f"Loading {model_name} with updated settings...",
            )
        else:
            if runtime == "non_local":
                reload_reason = "This model is not loaded locally."
            else:
                reload_reason = "Model reload could not be started."
    resp["reloading"] = reloading
    if reload_reason:
        resp["reload_reason"] = reload_reason
    return 200, resp


# Active active model memory
_CURRENT_ACTIVE_MODEL: str = os.environ.get("PAI_ACTIVE_MODEL", "llama3.2:3b")


def get_current_model() -> str:
    return _CURRENT_ACTIVE_MODEL


def set_current_model(m: str) -> None:
    global _CURRENT_ACTIVE_MODEL
    _CURRENT_ACTIVE_MODEL = m
    os.environ["PAI_ACTIVE_MODEL"] = m
    if is_cloud_model(m):
        set_active_cloud_model(m)


_VIRTUAL_MODEL_PRESETS = {"auto", "auto:fast", "auto:smart", "fusion"}
_MODEL_PRELOAD_LOCK = threading.Lock()
_LOADING_MODEL_NAME: str | None = None
_LOADING_MODEL_RUNTIME: str | None = None
_LOADING_MODEL_STARTED_AT: float = 0.0
_LOADING_MODEL_TTL_SEC: float = 180.0
_LOADING_MODEL_GENERATION: int = 0
_PRELOAD_WORKER_ACTIVE: bool = False
_PRELOAD_WORKER_THREAD: threading.Thread | None = None
_PENDING_PRELOAD_REQUEST: tuple[int, str, str, Path | None] | None = None
_PRELOAD_ERROR_STATE: dict[str, Any] | None = None


_VALID_PRELOAD_ERROR_CODES = frozenset(
    {"oom", "runtime_unreachable", "timeout", "model_not_found", "unknown"}
)


def _classify_preload_error(exc: Any, runtime: str = "") -> tuple[str, str]:
    """Classify a preload exception into (error_code, user_friendly_message)."""
    raw = str(exc or "").strip()
    low = raw.lower()
    rt_label = "Ollama" if runtime == "ollama" else (runtime or "Local runtime")

    if any(
        tok in low
        for tok in (
            "connection refused",
            "winerror 10061",
            "failed to establish a new connection",
            "cannot assign requested address",
            "remotedisconnected",
            "connection reset",
            "runtime unreachable",
        )
    ):
        return "runtime_unreachable", f"{rt_label} runtime unreachable on localhost."
    if any(tok in low for tok in ("timed out", "timeout")):
        return "timeout", f"Timed out waiting for {rt_label} to warm model weights."
    if any(
        tok in low
        for tok in (
            "out of memory",
            "cuda error",
            "insufficient memory",
            "requires more system memory",
            "not enough memory",
            "not enough gpu vram",
            "vram",
        )
    ):
        return "oom", "Not enough GPU VRAM or system RAM to load this model."
    if "404" in low or "not found" in low:
        return (
            "model_not_found",
            f"Model not found in {rt_label}. Re-install or verify the model tag.",
        )

    # Strip traceback frames and internal paths, keeping only a clean first line.
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    clean = ""
    for ln in lines:
        if ln.startswith(("Traceback ", 'File "', "During handling of")):
            continue
        clean = ln
        break
    if not clean:
        return "unknown", f"Failed to warm model in {rt_label}."
    if len(clean) > 180:
        clean = clean[:177].rstrip() + "..."
    return "unknown", clean


def _sanitize_preload_error_message(exc: Any, runtime: str = "") -> str:
    """Convert raw preload exceptions into concise, user-friendly plain language."""
    _, message = _classify_preload_error(exc, runtime=runtime)
    return message


def _build_preload_recovery_actions(
    model_name: str, runtime: str, error_code: str
) -> list[dict[str, Any]]:
    """Build bounded one-click recovery actions for OOM preload failures."""
    if error_code != "oom":
        return []

    eff_ctx: int | None = None
    eff_ngl: int | None = None
    saved_override: dict[str, Any] = {}
    try:
        cfg_d = load_user_config(get_user_config_path())
    except Exception:
        _log.debug(
            "_build_preload_recovery_actions load_user_config suppressed",
            exc_info=True,
        )
        cfg_d = {}

    _, saved_override = _lookup_saved_model_load_override(cfg_d, model_name)

    try:
        gguf_path, size_gb = _resolve_gguf_model_metadata(model_name)
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
        prof = _get_saved_hw_resource_profile()
        solved = model_resource_manager.solve_optimal_runtime_profile(
            model_name=model_name,
            weight_gb=size_gb,
            hw_snapshot=snap,
            gguf_path=gguf_path,
            profile=prof,
            overrides=saved_override or None,
        )
        arch_d = solved.get("arch") if isinstance(solved.get("arch"), dict) else {}
        total_layers = int(arch_d.get("num_layers") or 32)
        if solved.get("recommended_ctx_size") is not None:
            eff_ctx = int(solved["recommended_ctx_size"])
        if solved.get("offload_layers_actual") is not None:
            eff_ngl = int(solved["offload_layers_actual"])
        elif solved.get("n_gpu_layers") is not None:
            eff_ngl = min(total_layers, int(solved["n_gpu_layers"]))
    except Exception:
        _log.debug(
            "_build_preload_recovery_actions solve_optimal_runtime_profile fallback",
            exc_info=True,
        )

    if eff_ctx is None and isinstance(saved_override.get("ctx_size"), int):
        eff_ctx = int(saved_override["ctx_size"])
    if eff_ngl is None and isinstance(saved_override.get("n_gpu_layers"), int):
        eff_ngl = int(saved_override["n_gpu_layers"])

    actions: list[dict[str, Any]] = []
    if eff_ctx is not None and eff_ctx > 512:
        next_ctx = max(512, eff_ctx // 2)
        actions.append(
            {
                "id": "lower_context",
                "label": f"Retry with Lower Context ({next_ctx})",
                "overrides": {"ctx_size": next_ctx},
            }
        )
    if runtime != "ollama" and eff_ngl is not None and eff_ngl > 0:
        next_ngl = max(0, eff_ngl // 2)
        actions.append(
            {
                "id": "reduce_gpu_offload",
                "label": f"Offload Fewer Layers ({next_ngl})",
                "overrides": {"n_gpu_layers": next_ngl},
            }
        )
    actions.append(
        {
            "id": "open_load_settings",
            "label": "Open Load Settings",
        }
    )
    return actions


def _record_preload_error(
    model_name: str,
    runtime: str,
    error_message: Any,
    *,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Store structured preload failure state under _MODEL_PRELOAD_LOCK."""
    global _PRELOAD_ERROR_STATE
    classified_code, sanitized_msg = _classify_preload_error(
        error_message, runtime=runtime
    )
    resolved_code = (
        error_code if error_code in _VALID_PRELOAD_ERROR_CODES else classified_code
    )
    recovery_actions = _build_preload_recovery_actions(
        model_name, runtime, resolved_code
    )
    entry = {
        "model": model_name,
        "runtime": runtime,
        "error_code": resolved_code,
        "message": sanitized_msg,
        "recovery_actions": recovery_actions,
        "timestamp": round(time.time(), 3),
    }
    with _MODEL_PRELOAD_LOCK:
        _PRELOAD_ERROR_STATE = entry
    _wake_runtime_lifecycle_waiters()
    return {
        **entry,
        "recovery_actions": [
            {
                **act,
                **(
                    {"overrides": dict(act["overrides"])}
                    if isinstance(act.get("overrides"), dict)
                    else {}
                ),
            }
            for act in recovery_actions
        ],
    }


def _get_preload_error() -> dict[str, Any] | None:
    """Return the latest structured preload error, or None."""
    with _MODEL_PRELOAD_LOCK:
        if _PRELOAD_ERROR_STATE is None:
            return None
        entry = dict(_PRELOAD_ERROR_STATE)
        raw_actions = _PRELOAD_ERROR_STATE.get("recovery_actions")
        entry["recovery_actions"] = (
            [
                {
                    **act,
                    **(
                        {"overrides": dict(act["overrides"])}
                        if isinstance(act.get("overrides"), dict)
                        else {}
                    ),
                }
                for act in raw_actions
                if isinstance(act, dict)
            ]
            if isinstance(raw_actions, list)
            else []
        )
        return entry


def _clear_preload_error(
    expected_model: str | None = None,
    expected_runtime: str | None = None,
) -> bool:
    """Clear stored preload error unconditionally or when model/runtime matches."""
    global _PRELOAD_ERROR_STATE
    cleared = False
    with _MODEL_PRELOAD_LOCK:
        if _PRELOAD_ERROR_STATE is None:
            return False
        if expected_model is None and expected_runtime is None:
            _PRELOAD_ERROR_STATE = None
            cleared = True
        elif expected_model is not None:
            if _model_names_match(
                str(_PRELOAD_ERROR_STATE.get("model") or ""), expected_model
            ):
                _PRELOAD_ERROR_STATE = None
                cleared = True
        elif str(_PRELOAD_ERROR_STATE.get("runtime") or "") == expected_runtime:
            _PRELOAD_ERROR_STATE = None
            cleared = True
    if cleared:
        _wake_runtime_lifecycle_waiters()
    return cleared


def _build_memory_status_payload_dict(
    include_apps: bool = False,
    use_broadcaster_cache: bool = False,
) -> dict[str, Any]:
    """Build unified memory status payload shared by HTTP and SSE endpoints."""
    if not include_apps and use_broadcaster_cache:
        cached_snap = _runtime_telemetry_broadcaster.get_fresh_snapshot()
        if cached_snap is not None:
            cached_snap["loading_model"] = _get_loading_model()
            cached_snap["preload_error"] = _get_preload_error()
            return {"success": True, **cached_snap}
    st_mem = memory_optimizer.get_memory_optimizer_status(
        sidecar_mgr=_get_active_sidecar_manager(),
        include_top_apps=include_apps,
    )
    st_mem["loading_model"] = _get_loading_model()
    st_mem["preload_error"] = _get_preload_error()
    return {"success": True, **st_mem}


def _compute_memory_event_key(memory_payload: dict[str, Any]) -> tuple[Any, ...]:
    """Compute bounded change-detection key for SSE memory updates."""
    vram_used = memory_payload.get("vram_used_mb")
    vram_used_bucket = round(float(vram_used) / 64.0) if vram_used is not None else None
    preload_err = memory_payload.get("preload_error")
    preload_err_ts = (
        preload_err.get("timestamp") if isinstance(preload_err, dict) else None
    )
    return (
        round(float(memory_payload.get("avail_ram_mb") or 0) / 100.0),
        vram_used_bucket,
        tuple(memory_payload.get("active_engines") or ()),
        memory_payload.get("loading_model"),
        preload_err_ts,
    )


def _publish_memory_status_event() -> None:
    """Publish an immediate memory status event on _bridge_event_bus."""
    try:
        payload = _build_memory_status_payload_dict(include_apps=False)
        _bridge_event_bus.publish("memory", payload)
    except Exception:
        _log.debug("_publish_memory_status_event suppressed", exc_info=True)


def _model_names_match(a: str, b: str) -> bool:
    """Preload-scoped case-insensitive model name comparison normalizing ':latest'."""
    na = (a or "").strip().lower()
    nb = (b or "").strip().lower()
    if not na or not nb:
        return False
    if na == nb:
        return True
    if ":" not in na and f"{na}:latest" == nb:
        return True
    if ":" not in nb and f"{nb}:latest" == na:
        return True
    return False


def _get_loading_model() -> str | None:
    """Returns the model name currently warming into VRAM/RAM, or None."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    with _MODEL_PRELOAD_LOCK:
        if (
            _LOADING_MODEL_NAME
            and (time.time() - _LOADING_MODEL_STARTED_AT) > _LOADING_MODEL_TTL_SEC
        ):
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
        return _LOADING_MODEL_NAME


def _clear_loading_model(
    expected_model: str | None = None,
    expected_generation: int | None = None,
    expected_runtime: str | None = None,
) -> bool:
    """Clears loading_model state unconditionally or only if generation/model/runtime matches."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    global _LOADING_MODEL_GENERATION, _PENDING_PRELOAD_REQUEST
    with _MODEL_PRELOAD_LOCK:
        if expected_generation is not None:
            if _LOADING_MODEL_GENERATION != expected_generation:
                return False
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            return True
        if expected_model is None and expected_runtime is None:
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            _PENDING_PRELOAD_REQUEST = None
            _LOADING_MODEL_GENERATION += 1
            return True
        if expected_model is not None:
            if _LOADING_MODEL_NAME and _model_names_match(
                _LOADING_MODEL_NAME, expected_model
            ):
                _LOADING_MODEL_NAME = None
                _LOADING_MODEL_RUNTIME = None
                _LOADING_MODEL_STARTED_AT = 0.0
                _LOADING_MODEL_GENERATION += 1
                if _PENDING_PRELOAD_REQUEST and _model_names_match(
                    _PENDING_PRELOAD_REQUEST[1], expected_model
                ):
                    _PENDING_PRELOAD_REQUEST = None
                return True
            return False
        if _LOADING_MODEL_NAME and _LOADING_MODEL_RUNTIME == expected_runtime:
            _LOADING_MODEL_NAME = None
            _LOADING_MODEL_RUNTIME = None
            _LOADING_MODEL_STARTED_AT = 0.0
            _LOADING_MODEL_GENERATION += 1
            if (
                _PENDING_PRELOAD_REQUEST
                and _PENDING_PRELOAD_REQUEST[2] == expected_runtime
            ):
                _PENDING_PRELOAD_REQUEST = None
            return True
        return False


def _resolve_local_model_runtime(
    model_name: str,
    sidecar_mgr: SidecarRuntimeManager | None = None,
) -> tuple[str, Path | None]:
    """Classifies model_name as ('ollama', None), ('llama.cpp', Path), or ('non_local', None)."""
    clean = (model_name or "").strip()
    if not clean or clean.lower() in _VIRTUAL_MODEL_PRESETS or is_cloud_model(clean):
        return "non_local", None
    mgr = sidecar_mgr or _get_active_sidecar_manager()
    try:
        for entry in mgr.list_installed_gguf_models():
            if _model_names_match(str(entry.get("name") or ""), clean):
                p = Path(str(entry.get("path") or ""))
                return "llama.cpp", p if p.is_file() else None
    except Exception as exc:
        append_log(
            f"[Preload] Failed to inspect installed GGUF models for '{clean}': {exc}"
        )
    if "ternary-bonsai" in clean.lower() or clean.lower().endswith(".gguf"):
        return "llama.cpp", None
    return "ollama", None


def _preload_local_model_worker(
    model_name: str,
    runtime: str,
    gguf_path: Path | None,
    force_restart: bool = False,
) -> None:
    """Background worker that warms local model weights into VRAM/RAM."""
    try:
        if runtime == "llama.cpp":
            mgr = _get_active_sidecar_manager()
            if force_restart:
                mgr.ensure_llama_server(
                    model_path=gguf_path,
                    timeout=90.0,
                    force_restart=True,
                )
            else:
                mgr.ensure_llama_server(
                    model_path=gguf_path,
                    timeout=90.0,
                )
        elif runtime == "ollama":
            payload = json.dumps(
                {"model": model_name, "prompt": "", "stream": False}
            ).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "HUGUR-Preload/1.0",
                },
                method="POST",
            )
            with _open_ollama_loopback(req, timeout=120.0):
                pass
    except Exception as exc:
        append_log(f"[Preload] Failed to warm model '{model_name}' ({runtime}): {exc}")
        raise


def _preload_coordinator_loop() -> None:
    """Single-flight bounded preload loop: runs one warm at a time and coalesces switches."""
    global _PRELOAD_WORKER_ACTIVE, _PRELOAD_WORKER_THREAD, _PENDING_PRELOAD_REQUEST
    try:
        while True:
            with _MODEL_PRELOAD_LOCK:
                req = _PENDING_PRELOAD_REQUEST
                _PENDING_PRELOAD_REQUEST = None
                if req is None:
                    _PRELOAD_WORKER_ACTIVE = False
                    _PRELOAD_WORKER_THREAD = None
                    return
                if len(req) == 5:
                    gen, model_name, runtime, gguf_path, force_restart = req
                else:
                    gen, model_name, runtime, gguf_path = req
                    force_restart = False
            _publish_memory_status_event()
            _wake_runtime_lifecycle_waiters()
            preload_failed = False
            preload_err = ""
            preload_err_code = "unknown"
            try:
                if force_restart:
                    _preload_local_model_worker(
                        model_name, runtime, gguf_path, force_restart=True
                    )
                else:
                    _preload_local_model_worker(model_name, runtime, gguf_path)
            except Exception as exc:
                preload_failed = True
                preload_err_code, preload_err = _classify_preload_error(
                    exc, runtime=runtime
                )
                append_log(
                    f"[Preload] Coordinator error for '{model_name}' ({runtime}): {exc}"
                )
            finally:
                if _clear_loading_model(expected_generation=gen):
                    if preload_failed:
                        _record_preload_error(
                            model_name,
                            runtime,
                            preload_err,
                            error_code=preload_err_code,
                        )
                        _runtime_lifecycle_mgr.mark_error(
                            f"Preload failed: {preload_err}", model_name=model_name
                        )
                    else:
                        _clear_preload_error()
                        _runtime_lifecycle_mgr.mark_resident(model_name, engine=runtime)
                    _publish_memory_status_event()
    finally:
        with _MODEL_PRELOAD_LOCK:
            _PRELOAD_WORKER_ACTIVE = False
            _PRELOAD_WORKER_THREAD = None


def _start_async_model_preload(model_name: str, force_restart: bool = False) -> bool:
    """Starts bounded single-flight async weight warming for a local Ollama or llama.cpp model."""
    global _LOADING_MODEL_NAME, _LOADING_MODEL_RUNTIME, _LOADING_MODEL_STARTED_AT
    global _LOADING_MODEL_GENERATION, _PRELOAD_ERROR_STATE
    global _PRELOAD_WORKER_ACTIVE, _PRELOAD_WORKER_THREAD, _PENDING_PRELOAD_REQUEST
    runtime, gguf_path = _resolve_local_model_runtime(model_name)
    if runtime == "non_local":
        return False
    spawn_thread: threading.Thread | None = None
    with _MODEL_PRELOAD_LOCK:
        _PRELOAD_ERROR_STATE = None
        if (
            not force_restart
            and _PRELOAD_WORKER_ACTIVE
            and _LOADING_MODEL_NAME
            and _model_names_match(_LOADING_MODEL_NAME, model_name)
            and _PENDING_PRELOAD_REQUEST is None
        ):
            _LOADING_MODEL_STARTED_AT = time.time()
            return True
        _LOADING_MODEL_GENERATION += 1
        gen = _LOADING_MODEL_GENERATION
        _LOADING_MODEL_NAME = model_name
        _LOADING_MODEL_RUNTIME = runtime
        _LOADING_MODEL_STARTED_AT = time.time()
        _PENDING_PRELOAD_REQUEST = (
            gen,
            model_name,
            runtime,
            gguf_path,
            bool(force_restart),
        )
        if not _PRELOAD_WORKER_ACTIVE:
            _PRELOAD_WORKER_ACTIVE = True
            spawn_thread = threading.Thread(
                target=_preload_coordinator_loop,
                name="hugur_model_preload",
                daemon=True,
            )
            _PRELOAD_WORKER_THREAD = spawn_thread
    if spawn_thread is not None:
        try:
            spawn_thread.start()
        except Exception:
            with _MODEL_PRELOAD_LOCK:
                _PRELOAD_WORKER_ACTIVE = False
                _PRELOAD_WORKER_THREAD = None
                _PENDING_PRELOAD_REQUEST = None
                if _LOADING_MODEL_GENERATION == gen:
                    _LOADING_MODEL_NAME = None
                    _LOADING_MODEL_RUNTIME = None
                    _LOADING_MODEL_STARTED_AT = 0.0
            raise
    return True


_CURRENT_ACTIVE_OLLAMA_PATH: str | None = None
_OLLAMA_BOOT_LOCK = threading.Lock()
_OLLAMA_BOOT_THREAD: threading.Thread | None = None


def _get_ollama_service_manager():
    try:
        from research.service_manager import OllamaServiceManager
    except ImportError:
        from service_manager import OllamaServiceManager
    return OllamaServiceManager.get_instance()


def get_last_ollama_status_message() -> str:
    """Return the latest actionable Ollama lifecycle status message (if any)."""
    return runtime_state.last_ollama_status_message


def _trigger_ollama_background_boot(timeout: float = 8.0) -> bool:
    """Start Ollama asynchronously in a single lock-guarded daemon thread.

    Returns True when a new boot thread is started, or False if one is already running.
    """
    global _OLLAMA_BOOT_THREAD
    with _OLLAMA_BOOT_LOCK:
        if _OLLAMA_BOOT_THREAD is not None and _OLLAMA_BOOT_THREAD.is_alive():
            return False

        def _boot_worker() -> None:
            try:
                ensure_ollama_server(timeout=timeout)
            except Exception:
                _log.debug("Background Ollama boot thread failed", exc_info=True)

        thread = threading.Thread(
            target=_boot_worker,
            name="hugur-ollama-boot",
            daemon=True,
        )
        _OLLAMA_BOOT_THREAD = thread
        thread.start()
        return True


_OLLAMA_PROBE_CACHE_LOCK = threading.Lock()
_OLLAMA_PROBE_CACHE_VALUE: bool | None = None
_OLLAMA_PROBE_CACHE_TS: float = 0.0
_OLLAMA_PROBE_INFLIGHT: bool = False
_OLLAMA_PROBE_GENERATION: int = 0
_OLLAMA_PROBE_TTL_SEC: float = 5.0
_OLLAMA_PROBE_STALE_MAX_SEC: float = 15.0


def _reset_ollama_probe_cache() -> None:
    """Clear the cached Ollama liveness probe state (used by tests)."""
    global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
    global _OLLAMA_PROBE_INFLIGHT, _OLLAMA_PROBE_GENERATION
    with _OLLAMA_PROBE_CACHE_LOCK:
        _OLLAMA_PROBE_CACHE_VALUE = None
        _OLLAMA_PROBE_CACHE_TS = 0.0
        _OLLAMA_PROBE_INFLIGHT = False
        _OLLAMA_PROBE_GENERATION += 1


def _check_ollama_online(timeout: float = 0.5) -> bool:
    """Fast loopback probe checking whether the local Ollama daemon is responding."""
    try:
        try:
            from research.service_manager import OllamaServiceManager
        except ImportError:
            from service_manager import OllamaServiceManager
        return bool(OllamaServiceManager.get_instance().is_running(timeout=timeout))
    except Exception:
        _log.debug("_check_ollama_online probe failed", exc_info=True)
        return False


def _schedule_ollama_probe_refresh(timeout: float = 0.5) -> bool:
    """Trigger at most one background Ollama liveness probe (single-flight bounded)."""
    global _OLLAMA_PROBE_INFLIGHT
    with _OLLAMA_PROBE_CACHE_LOCK:
        if _OLLAMA_PROBE_INFLIGHT:
            return False
        _OLLAMA_PROBE_INFLIGHT = True
        gen = _OLLAMA_PROBE_GENERATION

    def _probe_worker() -> None:
        global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
        global _OLLAMA_PROBE_INFLIGHT
        online = False
        try:
            online = bool(_check_ollama_online(timeout=timeout))
        except Exception:
            _log.debug("Background Ollama health probe failed", exc_info=True)
            online = False
        finally:
            with _OLLAMA_PROBE_CACHE_LOCK:
                if _OLLAMA_PROBE_GENERATION == gen:
                    _OLLAMA_PROBE_CACHE_VALUE = online
                    _OLLAMA_PROBE_CACHE_TS = time.monotonic()
                    _OLLAMA_PROBE_INFLIGHT = False

    thread = threading.Thread(
        target=_probe_worker,
        name="hugur-ollama-probe",
        daemon=True,
    )
    try:
        thread.start()
    except Exception:
        with _OLLAMA_PROBE_CACHE_LOCK:
            if _OLLAMA_PROBE_GENERATION == gen:
                _OLLAMA_PROBE_INFLIGHT = False
        _log.debug("Failed to start background Ollama probe thread", exc_info=True)
        return False
    return True


def _get_ollama_health_state(
    *, allow_blocking: bool = True, timeout: float = 0.5
) -> tuple[bool, str]:
    """Return ``(ollama_online, probe_state)`` with bounded freshness semantics.

    When ``allow_blocking=True`` (used by direct ``GET /api/status``), runs a live
    probe and updates the shared cache.

    When ``allow_blocking=False`` (used by SSE snapshots and periodic refreshes),
    never blocks the SSE handler thread:
    - ``"pending"``: cold cache, single-flight background probe scheduled, fail-closed ``False``.
    - ``"fresh"``: cached probe within ``_OLLAMA_PROBE_TTL_SEC``.
    - ``"stale"``: cached probe within ``_OLLAMA_PROBE_STALE_MAX_SEC``; background refresh scheduled.
    - ``"expired"``: cached probe older than ``_OLLAMA_PROBE_STALE_MAX_SEC``; fail-closed ``False``,
      background refresh scheduled.
    """
    global _OLLAMA_PROBE_CACHE_VALUE, _OLLAMA_PROBE_CACHE_TS
    if allow_blocking:
        online = bool(_check_ollama_online(timeout=timeout))
        with _OLLAMA_PROBE_CACHE_LOCK:
            _OLLAMA_PROBE_CACHE_VALUE = online
            _OLLAMA_PROBE_CACHE_TS = time.monotonic()
        return online, "fresh"

    now = time.monotonic()
    with _OLLAMA_PROBE_CACHE_LOCK:
        cached_val = _OLLAMA_PROBE_CACHE_VALUE
        cached_ts = _OLLAMA_PROBE_CACHE_TS

    if cached_val is None:
        _schedule_ollama_probe_refresh(timeout=timeout)
        return False, "pending"

    age = max(0.0, now - cached_ts)
    if age < _OLLAMA_PROBE_TTL_SEC:
        return bool(cached_val), "fresh"

    _schedule_ollama_probe_refresh(timeout=timeout)
    if age < _OLLAMA_PROBE_STALE_MAX_SEC:
        return bool(cached_val), "stale"
    return False, "expired"


def _spawn_ollama_daemon(models_path: str, timeout: float = 8.0) -> bool:
    """Delegate Ollama service lifecycle to research.service_manager.OllamaServiceManager (FINDING-10)."""
    global _CURRENT_ACTIVE_OLLAMA_PATH
    target_dir = str(Path(models_path).resolve())
    os.environ["OLLAMA_MODELS"] = target_dir
    try:
        mgr = _get_ollama_service_manager()
        if mgr.is_running():
            _CURRENT_ACTIVE_OLLAMA_PATH = target_dir
            runtime_state.last_ollama_status_message = ""
            return True
        ok = mgr.start_service(readiness_timeout=timeout)
        if ok:
            _CURRENT_ACTIVE_OLLAMA_PATH = target_dir
            runtime_state.last_ollama_status_message = ""
        return ok
    except Exception as exc:
        msg = f"OllamaServiceManager delegation failed ({exc})."
        runtime_state.last_ollama_status_message = msg
        append_log(f"[Ollama] {msg}")
        return False


def is_ollama_running(timeout: float = 0.8) -> bool:
    """Fast, read-only loopback probe to check whether Ollama is listening on 127.0.0.1:11434."""
    for endpoint in (
        "http://127.0.0.1:11434/api/version",
        "http://127.0.0.1:11434/api/tags",
    ):
        try:
            req = urllib.request.Request(
                endpoint, headers={"User-Agent": "HUGUR-Desktop/1.5"}
            )
            with _open_ollama_loopback(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            _log.debug("is_ollama_running probe failed for %s", endpoint, exc_info=True)
    return False


def ensure_ollama_server(
    timeout: float = 8.0, custom_models_path: str | None = None
) -> bool:
    """Ensure Ollama daemon is running on 127.0.0.1:11434 pointing to desired models path."""
    global _CURRENT_ACTIVE_OLLAMA_PATH
    runtime_state.last_ollama_status_message = ""
    models_dir = custom_models_path or get_model_storage_path()
    resolved_models = str(Path(models_dir).resolve())
    runtime_state.last_ollama_switch_result = None

    # Check if Ollama is currently online
    is_online = probe_ollama_endpoint(
        str(OLLAMA_LOOPBACK_ENDPOINT),
        path="/api/version",
        timeout=1.0,
        headers={"User-Agent": "HUGUR-Desktop/1.5"},
    )
    if not is_online:
        is_online = probe_ollama_endpoint(
            str(OLLAMA_LOOPBACK_ENDPOINT),
            path="/api/tags",
            timeout=1.0,
            headers={"User-Agent": "HUGUR-Desktop/1.5"},
        )
        if not is_online:
            _log.debug("Ollama /api/tags probe failed")

    # If custom_models_path is provided and different from the currently running daemon path, stop & respawn it
    if is_online:
        if custom_models_path and _CURRENT_ACTIVE_OLLAMA_PATH != resolved_models:
            try:
                mgr = _get_ollama_service_manager()
            except Exception:
                mgr = None

            if (
                sys.platform.startswith("linux")
                and mgr is not None
                and callable(getattr(mgr, "switch_model_storage", None))
            ):
                try:
                    switch_res = mgr.switch_model_storage(
                        resolved_models, readiness_timeout=timeout
                    )
                    if isinstance(switch_res, dict):
                        runtime_state.last_ollama_switch_result = switch_res
                        if switch_res.get("ok"):
                            _CURRENT_ACTIVE_OLLAMA_PATH = resolved_models
                            return True
                        if switch_res.get("requires_remediation"):
                            runtime_state.last_ollama_status_message = str(
                                switch_res.get("remediation") or ""
                            )
                            return False
                except Exception as exc:
                    append_log(f"[Ollama] Linux storage switch failed ({exc}).")

            stopped, stop_msg = platform_ops.stop_ollama_for_storage_switch(
                mgr,
                resolved_models,
                port_release_timeout=5.0,
            )
            if not stopped:
                runtime_state.last_ollama_status_message = stop_msg
                append_log(f"[Ollama] {stop_msg}")
                _log.warning("[Ollama] %s", stop_msg)
                return False
            is_online = False
        else:
            _CURRENT_ACTIVE_OLLAMA_PATH = resolved_models

    if is_online:
        return True

    return _spawn_ollama_daemon(resolved_models, timeout=timeout)


def get_projects_config_path() -> Path:
    p = Path.home() / ".pai" / "projects.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_projects_data() -> dict[str, Any]:
    cfg = get_projects_config_path()
    if cfg.is_file():
        try:
            return json.loads(cfg.read_text(encoding="utf-8"))
        except Exception:
            _log.debug(
                "load_projects_data (line 1462) suppressed exception", exc_info=True
            )
    return {"active_project": "", "projects": []}


def save_projects_data(data: dict[str, Any]) -> None:
    cfg = get_projects_config_path()
    cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def get_current_project_path() -> str:
    """Return the active project workspace path from projects.json, or an empty string."""
    data = load_projects_data()
    if isinstance(data, dict):
        return str(data.get("active_project") or "").strip()
    return ""


def get_project_codebase_context(
    folder_path: Path, max_chars: int = 12000, query: str = ""
) -> str:
    """Collect snippets of code from active project folder using iterative retrieval.

    FINDING-08: Skips symlinks/reparse points, filters secret files (.env, credentials,
    cloud_ai.json, private keys), scans content with ingest.scan_secret_content, and
    wraps snippets in ingest.wrap_untrusted_envelope with nonce.
    """
    return iterative_retrieve_workspace_context(
        folder_path, query=query, max_chars=max_chars
    )


SKILLS_CATALOG = [
    {
        "id": "factcheck",
        "name": "Live Fact-Checking Engine",
        "description": "Decomposes model answers into factual statements and verifies them against live web citations with confidence scores.",
        "category": "Reasoning & Grounding",
        "icon": "shield",
        "enabled": True,
    },
    {
        "id": "internet",
        "name": "Live Real-Time Web & Weather",
        "description": "Enables the assistant to query real-time Open-Meteo weather telemetry and privacy-preserving DuckDuckGo web grounding.",
        "category": "External Tools",
        "icon": "globe",
        "enabled": True,
    },
    {
        "id": "ai_team",
        "name": "Autonomous AI Engineering Team",
        "description": "IEEE / FIPA-ACL compliant 4-role multi-agent team (PM, Senior Architect, Specialist, QA Auditor) for end-to-end SDLC sprints.",
        "category": "Multi-Agent System",
        "icon": "users",
        "enabled": True,
    },
    {
        "id": "project_workspace",
        "name": "Project Workspace Context",
        "description": "Grounds chats directly in your active project files, allowing code analysis, in-app file editing, and automated sync.",
        "category": "Development",
        "icon": "folder",
        "enabled": True,
    },
    {
        "id": "image_gen",
        "name": "Neural Image Synthesis",
        "description": "Direct text-to-image synthesis using Google Imagen 3 and OpenAI DALL-E 3 with instant chat preview & PNG download.",
        "category": "Creative & Vision",
        "icon": "image",
        "enabled": True,
    },
    {
        "id": "antigravity",
        "name": "Antigravity Autonomous Supervisor",
        "description": "Multi-turn autonomous task runner that decomposes goals, executes tools, and verifies deliverables.",
        "category": "Agent Automation",
        "icon": "layers",
        "enabled": True,
    },
    {
        "id": "router",
        "name": "Adaptive Model Router",
        "description": "Hardware-calibrated routing engine matching queries to best-fit local and cloud models based on task and RAM.",
        "category": "Core Architecture",
        "icon": "cpu",
        "enabled": True,
    },
]


INSTALLED_IMAGE_MODELS_PATH = Path.home() / ".pai" / "installed_image_models.json"


def _pai_state_dir() -> Path:
    cfg_dir = os.environ.get("PAI_CONFIG_DIR", "").strip()
    base = Path(cfg_dir) if cfg_dir else (Path.home() / ".pai")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _get_installed_image_models_path() -> Path:
    if os.environ.get("PAI_CONFIG_DIR", "").strip():
        return _pai_state_dir() / "installed_image_models.json"
    return INSTALLED_IMAGE_MODELS_PATH


def get_installed_image_models() -> list[dict[str, Any]]:
    p = _get_installed_image_models_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            _log.debug(
                "get_installed_image_models (line 1565) suppressed exception",
                exc_info=True,
            )
    return []


def _get_active_sidecar_manager() -> SidecarRuntimeManager:
    """Keeps global sidecar manager synchronized with current configured models_path, known roots, and external GGUF roots."""
    _sidecar_mgr.storage_root = Path(get_model_storage_path())
    _sidecar_mgr.extra_roots = [Path(r) for r in get_known_storage_roots()]
    _sidecar_mgr.external_gguf_roots = [Path(r) for r in get_external_gguf_roots()]
    return _sidecar_mgr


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

    import concurrent.futures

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


def is_vision_model_installed() -> bool:
    """Returns True if any local or configured cloud multimodal vision model is available."""
    models, ollama_online = get_all_installed_local_models()
    for m in models:
        if m.get("supports_vision") is True:
            return True

    _prefetch_ollama_vision_capabilities(models, allow_ollama_probe=ollama_online)
    for m in models:
        name = m.get("name", "")
        if is_model_vision_capable(
            name, allow_ollama_probe=ollama_online, model_meta=m
        ):
            return True

    # Also allow image uploads when internet is enabled and a cloud vision model is configured
    return _has_cloud_vision_model_available()


_EMBEDDING_MODEL_TOKENS = _LazySymbolProxy(memory_optimizer, "EMBEDDING_MODEL_TOKENS")


def get_rag_char_budget(override: Any = None) -> int:
    """Return the character threshold above which chat switches from verbatim injection to RAG."""
    default_budget = 12000
    if override is not None:
        try:
            val = int(override)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    env_val = os.environ.get("PAI_RAG_CHAR_BUDGET", "").strip()
    if env_val:
        try:
            val = int(env_val)
            if val > 0:
                return val
        except ValueError:
            pass
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_budget = cfg.get("rag_char_budget")
            if cfg_budget is not None and int(cfg_budget) > 0:
                return int(cfg_budget)
    except Exception:
        _log.debug(
            "get_rag_char_budget: failed reading desktop_config.json", exc_info=True
        )
    return default_budget


RAG_CHUNK_SIZE_MIN = 200
RAG_CHUNK_SIZE_MAX = 8000
RAG_TOP_K_MIN = 1
RAG_TOP_K_MAX = 12
RAG_SEARCH_MODES = ("hybrid", "keyword")
RAG_SETTINGS_DEFAULTS: dict[str, Any] = {
    "chunk_size": 1200,
    "chunk_overlap": 200,
    "top_k": 6,
    "search_mode": "hybrid",
}


def _parse_strict_int(raw: Any, field_name: str) -> tuple[int | None, str | None]:
    if isinstance(raw, bool) or raw is None:
        return None, f"{field_name} must be an integer."
    if isinstance(raw, int):
        return raw, None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and (
            stripped.isdigit() or (stripped.startswith("-") and stripped[1:].isdigit())
        ):
            return int(stripped), None
    return None, f"{field_name} must be an integer."


def get_rag_settings() -> dict[str, Any]:
    """Read validated global RAG defaults from desktop_config.json."""
    settings = dict(RAG_SETTINGS_DEFAULTS)
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                cs, cs_err = _parse_strict_int(cfg.get("rag_chunk_size"), "chunk_size")
                if (
                    cs_err is None
                    and cs is not None
                    and RAG_CHUNK_SIZE_MIN <= cs <= RAG_CHUNK_SIZE_MAX
                ):
                    settings["chunk_size"] = cs
                co, co_err = _parse_strict_int(
                    cfg.get("rag_chunk_overlap"), "chunk_overlap"
                )
                max_overlap = settings["chunk_size"] // 2
                if (
                    co_err is None
                    and co is not None
                    and 0 <= co <= max_overlap
                    and co < settings["chunk_size"]
                ):
                    settings["chunk_overlap"] = co
                elif settings["chunk_overlap"] > max_overlap:
                    settings["chunk_overlap"] = max_overlap
                tk, tk_err = _parse_strict_int(cfg.get("rag_top_k"), "top_k")
                if (
                    tk_err is None
                    and tk is not None
                    and RAG_TOP_K_MIN <= tk <= RAG_TOP_K_MAX
                ):
                    settings["top_k"] = tk
                sm = str(cfg.get("rag_search_mode") or "").strip().lower()
                if sm in RAG_SEARCH_MODES:
                    settings["search_mode"] = sm
    except Exception:
        _log.debug(
            "get_rag_settings: failed reading desktop_config.json", exc_info=True
        )
    return settings


def validate_rag_settings(
    payload: dict[str, Any], current: dict[str, Any] | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate partial or full RAG settings payload with clear error messages."""
    if not isinstance(payload, dict):
        return None, "Settings payload must be a JSON object."
    base = dict(current) if current is not None else get_rag_settings()

    if "chunk_size" in payload:
        cs, err = _parse_strict_int(payload.get("chunk_size"), "Chunk Size")
        if err is not None or cs is None:
            return None, err or "Chunk Size must be an integer."
        if cs < RAG_CHUNK_SIZE_MIN or cs > RAG_CHUNK_SIZE_MAX:
            return (
                None,
                f"Chunk Size must be between {RAG_CHUNK_SIZE_MIN} and {RAG_CHUNK_SIZE_MAX} characters.",
            )
        base["chunk_size"] = cs

    if "chunk_overlap" in payload:
        co, err = _parse_strict_int(payload.get("chunk_overlap"), "Chunk Overlap")
        if err is not None or co is None:
            return None, err or "Chunk Overlap must be an integer."
        if co < 0:
            return None, "Chunk Overlap must be 0 or greater."
        base["chunk_overlap"] = co

    if base["chunk_overlap"] >= base["chunk_size"]:
        return (
            None,
            f"Chunk Overlap ({base['chunk_overlap']}) must be smaller than Chunk Size ({base['chunk_size']}).",
        )
    max_overlap = base["chunk_size"] // 2
    if base["chunk_overlap"] > max_overlap:
        return (
            None,
            f"Chunk Overlap ({base['chunk_overlap']}) cannot exceed half of Chunk Size ({max_overlap}).",
        )

    if "top_k" in payload:
        tk, err = _parse_strict_int(payload.get("top_k"), "Top K")
        if err is not None or tk is None:
            return None, err or "Top K must be an integer."
        if tk < RAG_TOP_K_MIN or tk > RAG_TOP_K_MAX:
            return (
                None,
                f"Top K must be between {RAG_TOP_K_MIN} and {RAG_TOP_K_MAX} passages.",
            )
        base["top_k"] = tk

    if "search_mode" in payload:
        sm = str(payload.get("search_mode") or "").strip().lower()
        if sm not in RAG_SEARCH_MODES:
            return (
                None,
                "Search Mode must be either 'hybrid' or 'keyword'.",
            )
        base["search_mode"] = sm

    return base, None


def save_rag_settings(
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and atomically persist global RAG settings into desktop_config.json."""
    validated, err = validate_rag_settings(payload)
    if err is not None or validated is None:
        return None, err or "Invalid RAG settings."
    ok = _save_desktop_config(
        {
            "rag_chunk_size": validated["chunk_size"],
            "rag_chunk_overlap": validated["chunk_overlap"],
            "rag_top_k": validated["top_k"],
            "rag_search_mode": validated["search_mode"],
        }
    )
    if not ok:
        return None, "Failed to persist RAG settings to desktop_config.json."
    return validated, None


def detect_local_embedding_model() -> str | None:
    """Return an installed local Ollama or GGUF embedding model name, or None."""
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            explicit = str(cfg.get("rag_embedding_model") or "").strip()
            if explicit:
                return explicit
    except Exception:
        _log.debug(
            "detect_local_embedding_model: failed reading desktop_config.json",
            exc_info=True,
        )

    try:
        models, _ = get_all_installed_local_models()
        for m in models:
            raw_name = str(m.get("name") or "").strip()
            low = raw_name.lower()
            if raw_name and any(tok in low for tok in _EMBEDDING_MODEL_TOKENS):
                return raw_name
    except Exception:
        _log.debug(
            "detect_local_embedding_model: failed scanning local models",
            exc_info=True,
        )
    return None


def get_local_rag_embedding_status() -> dict[str, Any]:
    """Return local embedding availability for the Documents & Collections UI."""
    model = detect_local_embedding_model()
    return {
        "available": bool(model),
        "model": model or "",
        "mode": "vector" if model else "fts5_bm25",
        "recommended_model": "nomic-embed-text",
    }


def _prepare_local_rag_batch_embed_fn(
    model_name: str | None = None,
) -> Any | None:
    """Hoist embedding model discovery and Ollama preflight once per indexed document."""
    from . import chat_pipeline as _chat_pipeline

    emb_model = (model_name or "").strip() or detect_local_embedding_model()
    if not emb_model:
        return None
    active_sc = _get_active_sidecar_manager()
    if _chat_pipeline._is_gguf_sidecar_model(emb_model, active_sc):

        def _embed_gguf_batch(
            batch_texts: list[str],
        ) -> tuple[list[list[float]] | None, str]:
            if not batch_texts:
                return None, ""
            ok, res = active_sc.query_llama_cpp_embeddings(
                model_name=emb_model,
                inputs=batch_texts,
                timeout=60.0,
            )
            if ok and isinstance(res, dict) and isinstance(res.get("embeddings"), list):
                return res["embeddings"], emb_model
            return None, ""

        _embed_gguf_batch.embedding_model = emb_model  # type: ignore[attr-defined]
        return _embed_gguf_batch

    ok_pre, _ = _chat_pipeline._preflight_local_ollama_embeddings(emb_model, active_sc)
    if not ok_pre:
        return None

    def _embed_ollama_batch(
        batch_texts: list[str],
    ) -> tuple[list[list[float]] | None, str]:
        if not batch_texts:
            return None, ""
        ok, res = _chat_pipeline._execute_local_ollama_embeddings(
            emb_model,
            batch_texts,
            timeout=60.0,
            skip_preflight=True,
        )
        if ok and isinstance(res, dict) and isinstance(res.get("embeddings"), list):
            return res["embeddings"], emb_model
        return None, ""

    _embed_ollama_batch.embedding_model = emb_model  # type: ignore[attr-defined]
    return _embed_ollama_batch


def _compute_local_rag_embeddings(
    texts: list[str], model_name: str | None = None
) -> tuple[list[list[float]] | None, str]:
    """Compute embeddings strictly locally via Ollama or llama-server sidecar."""
    from . import chat_pipeline as _chat_pipeline

    if not texts:
        return None, ""
    emb_model = (model_name or "").strip() or detect_local_embedding_model()
    if not emb_model:
        return None, ""
    ok, res = _chat_pipeline._execute_local_ollama_embeddings(
        emb_model, texts, timeout=60.0
    )
    if ok and isinstance(res, dict) and isinstance(res.get("embeddings"), list):
        return res["embeddings"], emb_model
    return None, ""


def _get_local_rag_embedding_model_name() -> str | None:
    """Return the active local embedding model name without running inference."""
    return detect_local_embedding_model()


_compute_local_rag_embeddings.prepare_batch = _prepare_local_rag_batch_embed_fn  # type: ignore[attr-defined]
_compute_local_rag_embeddings.get_model_name = _get_local_rag_embedding_model_name  # type: ignore[attr-defined]


_LOCAL_MODELS_CACHE_LOCK = threading.Lock()
_LOCAL_MODELS_CACHE: tuple[list[dict[str, Any]], bool] | None = None
_LOCAL_MODELS_CACHE_TS: float = 0.0
_LOCAL_MODELS_CACHE_TTL: float = 10.0
_LOCAL_MODELS_NEGATIVE_TTL: float = 3.0
_LOCAL_MODELS_INFLIGHT: threading.Event | None = None
_LOCAL_MODELS_GENERATION: int = 0


def invalidate_local_models_cache() -> None:
    """Invalidate cached local model discovery results so the next read rescans."""
    global _LOCAL_MODELS_CACHE, _LOCAL_MODELS_CACHE_TS, _LOCAL_MODELS_GENERATION
    with _LOCAL_MODELS_CACHE_LOCK:
        _LOCAL_MODELS_CACHE = None
        _LOCAL_MODELS_CACHE_TS = 0.0
        _LOCAL_MODELS_GENERATION += 1
    _invalidate_ollama_vision_cache()


def _materialize_local_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return fresh shallow copies of cached model dicts with up-to-date is_active flags."""
    current = get_current_model()
    return [{**m, "is_active": m.get("name", "") == current} for m in models]


def _scan_installed_local_models() -> tuple[list[dict[str, Any]], bool]:
    """Scan local models from Ollama /api/tags, disk manifests (~/.ollama/models/manifests), and local image models."""
    models_dict: dict[str, dict[str, Any]] = {}
    ollama_online = False

    # 1. Probe Ollama live endpoint
    try:
        data = fetch_ollama_tags(
            str(OLLAMA_LOOPBACK_ENDPOINT),
            timeout=1.5,
            headers={"User-Agent": "HUGUR-Desktop/1.5"},
        )
        for m in data.get("models", []):
            name = m.get("name", "")
            if not name:
                continue
            size_gb = round(m.get("size", 0) / (1024**3), 2)
            models_dict[name.lower()] = {
                "name": name,
                "size_gb": size_gb,
                "modified_at": m.get("modified_at", ""),
                "is_active": False,
            }
        ollama_online = True
    except Exception:
        _log.debug(
            "get_all_installed_local_models (line 1633) suppressed exception",
            exc_info=True,
        )

    # 2. Disk manifest scanning across active configured directory + known persistent roots
    storage_path = get_model_storage_path()
    scan_cfg: dict[str, Any] = {}
    cfg_path = get_pai_config_path()
    if cfg_path.is_file():
        try:
            loaded_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded_cfg, dict):
                scan_cfg = loaded_cfg
        except Exception:
            _log.debug(
                "_scan_installed_local_models failed reading desktop_config.json",
                exc_info=True,
            )
    known_roots = get_known_storage_roots(cfg=scan_cfg)
    external_gguf_roots = get_external_gguf_roots(cfg=scan_cfg)
    manifest_dirs = [Path(storage_path) / "manifests"]
    for extra_r in known_roots:
        manifest_dirs.append(Path(extra_r) / "manifests")
    manifest_dirs.append(Path.home() / ".ollama" / "models" / "manifests")
    seen_dirs = set()
    for m_dir in manifest_dirs:
        try:
            m_res = m_dir.resolve()
            if m_res in seen_dirs or not m_res.is_dir():
                continue
            seen_dirs.add(m_res)
            blobs_dir = m_res.parent / "blobs"
            for f in m_res.rglob("*"):
                if f.is_file():
                    try:
                        rel = f.relative_to(m_res)
                        parts = rel.parts
                        if len(parts) >= 3:
                            model_name = parts[-2]
                            tag = parts[-1]
                            full_name = f"{model_name}:{tag}"
                            if full_name.lower() in models_dict:
                                continue
                            m_data = json.loads(f.read_text(encoding="utf-8"))
                            layers = m_data.get("layers", [])
                            # Grounding check: verify that model weight blobs actually exist on disk!
                            has_real_blobs = False
                            size_bytes = 0
                            for l in layers:  # noqa: E741
                                l_digest = l.get("digest", "")
                                l_size = l.get("size", 0)
                                size_bytes += l_size
                                if l_size > 50 * 1024 * 1024 and l_digest:
                                    clean_digest = l_digest.replace(":", "-")
                                    blob_path = blobs_dir / clean_digest
                                    if (
                                        blob_path.is_file()
                                        and blob_path.stat().st_size > 0
                                    ):
                                        has_real_blobs = True
                            if not has_real_blobs and layers:
                                continue
                            size_gb = round(size_bytes / (1024**3), 2)
                            m_time = time.strftime(
                                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.stat().st_mtime)
                            )
                            models_dict[full_name.lower()] = {
                                "name": full_name,
                                "size_gb": size_gb,
                                "modified_at": m_time,
                                "is_active": False,
                            }
                    except Exception:
                        _log.debug(
                            "get_all_installed_local_models (line 1684) suppressed exception",
                            exc_info=True,
                        )
        except Exception:
            _log.debug(
                "get_all_installed_local_models (line 1686) suppressed exception",
                exc_info=True,
            )

    if models_dict:
        _prefetch_ollama_vision_capabilities(
            models_dict.values(), allow_ollama_probe=ollama_online
        )
        for entry in models_dict.values():
            entry["supports_vision"] = is_model_vision_capable(
                entry["name"],
                allow_ollama_probe=ollama_online,
                model_meta=entry,
            )

    # 3. Merge locally installed image synthesis models (stable-diffusion.cpp GGUF/safetensors + free presets)
    active_sc = SidecarRuntimeManager(
        storage_root=storage_path,
        extra_roots=known_roots,
        external_gguf_roots=external_gguf_roots,
    )
    disk_img_models = active_sc.list_installed_local_image_models()
    disk_img_tags = {
        im.get("tag", "").lower() for im in disk_img_models if im.get("tag")
    }
    local_catalog_img_tags = {m["name"].lower() for m in LOCAL_IMAGE_MODEL_CATALOG}
    filtered_registered_imgs = [
        im
        for im in get_installed_image_models()
        if im.get("tag", "").lower() not in local_catalog_img_tags
        or im.get("tag", "").lower() in disk_img_tags
    ]
    for im in disk_img_models + filtered_registered_imgs:
        tag = im.get("tag", "")
        if tag and tag.lower() not in models_dict:
            models_dict[tag.lower()] = {
                "name": tag,
                "size_gb": im.get(
                    "size_gb",
                    0.0
                    if "pollinations" in tag.lower()
                    or "hf-flux" in tag.lower()
                    or "cloudflare" in tag.lower()
                    else 2.3,
                ),
                "modified_at": "",
                "is_active": False,
                "model_type": "image",
                "runtime": im.get("runtime", "stable-diffusion.cpp"),
                "category": im.get("category", "Image Synthesis (Local)"),
            }

    # 4. Merge local GGUF models (managed storage, linked external GGUF folders, and indexed watch folders) for llama.cpp sidecar
    for gm in active_sc.list_installed_gguf_models():
        gname = gm.get("name", "")
        if gname and gname.lower() not in models_dict:
            is_ext = bool(gm.get("is_external", False) or gm.get("external", False))
            entry: dict[str, Any] = {
                "name": gname,
                "path": gm.get("path", ""),
                "size_gb": gm.get("size_gb", 7.67),
                "file_size_gb": gm.get("file_size_gb", gm.get("size_gb", 7.67)),
                "modified_at": "",
                "is_active": False,
                "model_type": "text",
                "runtime": gm.get("runtime", "llama.cpp"),
                "quantization": gm.get("quantization") or "GGUF",
                "is_external": is_ext,
                "external": is_ext,
                "source_root": gm.get("source_root", ""),
                "mmproj_path": gm.get("mmproj_path", ""),
                "watch_folder": gm.get("watch_folder", ""),
                "category": gm.get(
                    "category", "Coding & Agentic Reasoning (Ternary 27B)"
                ),
            }
            if gm.get("arch"):
                entry["arch"] = gm["arch"]
            if gm.get("native_ctx"):
                entry["native_ctx"] = gm["native_ctx"]
            models_dict[gname.lower()] = entry

    model_list = sorted(list(models_dict.values()), key=lambda x: x["name"])
    return model_list, ollama_online


def get_all_installed_local_models(
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Return locally installed models and Ollama online status with TTL caching and single-flight coalescing."""
    global _LOCAL_MODELS_CACHE, _LOCAL_MODELS_CACHE_TS, _LOCAL_MODELS_INFLIGHT

    while True:
        wait_event: threading.Event | None = None
        cached_hit: tuple[list[dict[str, Any]], bool] | None = None
        with _LOCAL_MODELS_CACHE_LOCK:
            if not force_refresh and _LOCAL_MODELS_CACHE is not None:
                cached_models, cached_online = _LOCAL_MODELS_CACHE
                ttl = (
                    _LOCAL_MODELS_CACHE_TTL
                    if cached_online
                    else _LOCAL_MODELS_NEGATIVE_TTL
                )
                if (time.monotonic() - _LOCAL_MODELS_CACHE_TS) < ttl:
                    cached_hit = (cached_models, cached_online)
            if cached_hit is None:
                if _LOCAL_MODELS_INFLIGHT is not None:
                    wait_event = _LOCAL_MODELS_INFLIGHT
                else:
                    inflight_event = threading.Event()
                    _LOCAL_MODELS_INFLIGHT = inflight_event
                    scan_gen = _LOCAL_MODELS_GENERATION
                    break
        if cached_hit is not None:
            return _materialize_local_models(cached_hit[0]), cached_hit[1]
        if wait_event is not None:
            wait_event.wait()

    model_list: list[dict[str, Any]] = []
    ollama_online = False
    scan_ok = False
    try:
        model_list, ollama_online = _scan_installed_local_models()
        scan_ok = True
    finally:
        with _LOCAL_MODELS_CACHE_LOCK:
            if scan_ok and _LOCAL_MODELS_GENERATION == scan_gen:
                _LOCAL_MODELS_CACHE = (model_list, ollama_online)
                _LOCAL_MODELS_CACHE_TS = time.monotonic()
            if _LOCAL_MODELS_INFLIGHT is inflight_event:
                _LOCAL_MODELS_INFLIGHT = None
            inflight_event.set()

    return _materialize_local_models(model_list), ollama_online


def _is_safe_relative_entry(entry: str) -> bool:
    """Return True if a manifest-derived relative path entry is safe to join under a root."""
    if not isinstance(entry, str) or not entry or not entry.strip():
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in entry):
        return False
    if "\\" in entry or entry.startswith("/") or entry.endswith("/"):
        return False
    if (
        len(entry) >= 2
        and entry[0].isascii()
        and entry[0].isalpha()
        and entry[1] == ":"
    ):
        return False
    if Path(entry).is_absolute():
        return False
    parts = entry.split("/")
    if any(pt in ("", ".", "..") for pt in parts):
        return False
    return True


def _is_safe_delete_target(candidate: Path, root: Path) -> bool:
    """Return True if candidate is a non-symlink strict descendant inside resolved root."""
    try:
        root_res = root.resolve()
        if not root_res.is_dir():
            return False
        if candidate.is_symlink() or ingest._is_symlink_or_reparse(str(candidate)):
            return False
        if workspace_guard.has_symlink_component(
            candidate, root=root_res
        ) or workspace_guard.has_symlink_component(candidate, root=root):
            return False
        cand_res = candidate.resolve()
        if not cand_res.is_relative_to(root_res):
            return False
        if cand_res == root_res or os.path.normcase(str(cand_res)) == os.path.normcase(
            str(root_res)
        ):
            return False
        return True
    except (OSError, ValueError):
        return False


def _validate_delete_model_name(model_name: Any) -> tuple[str | None, str | None]:
    """Validate a user-supplied model name for deletion; return (clean_name, error_message)."""
    if not isinstance(model_name, str) or not model_name.strip():
        return None, "Model name cannot be empty."
    if any(ord(c) < 32 or ord(c) == 127 for c in model_name):
        return None, "Invalid model name: control characters are not allowed."

    m_name = model_name.strip()
    if "\\" in m_name:
        return None, "Invalid model name: backslashes are not allowed."
    if m_name.startswith("/") or m_name.endswith("/") or "//" in m_name:
        return (
            None,
            "Invalid model name: leading, trailing, or empty path segments are not allowed.",
        )

    slash_parts = m_name.split("/")
    if any(pt in ("", ".", "..") for pt in slash_parts):
        return None, "Invalid model name: path traversal segments are not allowed."

    last_seg = slash_parts[-1]
    if ":" in last_seg:
        base_name, tag_name = m_name.rsplit(":", 1)
        base_name = base_name.strip()
        tag_name = tag_name.strip()
    else:
        base_name = m_name
        tag_name = "latest"

    if not base_name or base_name.startswith("/") or base_name.endswith("/"):
        return None, "Invalid model name: base model name cannot be empty."
    base_parts = base_name.split("/")
    if any(pt in ("", ".", "..") for pt in base_parts):
        return None, "Invalid model name: path traversal segments are not allowed."

    if not tag_name or "/" in tag_name or "\\" in tag_name or tag_name in (".", ".."):
        return None, "Invalid model name: invalid model tag."

    pure_model = base_parts[-1].lower()
    if pure_model in ("", ".", ".."):
        return None, "Invalid model name: path traversal segments are not allowed."

    return m_name, None


def delete_local_model(model_name: str) -> tuple[bool, str]:
    """Uninstall and delete a local model via Ollama API and thoroughly purge disk manifests and layer blobs."""
    m_name, validation_err = _validate_delete_model_name(model_name)
    if validation_err or not m_name:
        return False, validation_err or "Model name cannot be empty."

    clean_target = m_name.lower()
    freed_bytes = 0
    deleted_manifests = 0
    deleted_blobs = 0

    # 1. Parse model base name and tag
    if ":" in m_name.rsplit("/", 1)[-1]:
        base_name, tag_name = m_name.rsplit(":", 1)
        base_name = base_name.strip()
        tag_name = tag_name.strip()
    else:
        base_name = m_name
        tag_name = "latest"

    pure_model = base_name.split("/")[-1].lower()
    pure_tag = tag_name.lower()

    # 2. Invoke Ollama server DELETE /api/delete
    try:
        ensure_ollama_server(timeout=2.0)
        url = "http://127.0.0.1:11434/api/delete"
        payload = json.dumps(
            {
                "name": m_name,
                "model": m_name,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "HUGUR-Desktop/1.5",
            },
            method="DELETE",
        )
        with _open_ollama_loopback(req, timeout=15):
            pass
    except Exception:
        _log.debug("delete_local_model (line 1768) suppressed exception", exc_info=True)

    # 3. Purge disk manifests and unreferenced layer blobs from ALL storage directories
    storage_roots = [
        Path(get_model_storage_path()),
        Path.home() / ".ollama" / "models",
    ]
    seen_roots: set[Path] = set()

    for root_dir in storage_roots:
        try:
            r_res = root_dir.resolve()
            if r_res in seen_roots or not r_res.is_dir():
                continue
            seen_roots.add(r_res)

            manifests_dir = r_res / "manifests"
            blobs_dir = r_res / "blobs"

            if not manifests_dir.is_dir():
                continue

            # A. Find all manifest files matching this model tag or name
            matching_manifest_files: list[Path] = []
            for f in manifests_dir.rglob("*"):
                if f.is_file():
                    try:
                        rel = f.relative_to(manifests_dir)
                        parts = [p.lower() for p in rel.parts]
                        if len(parts) >= 2:
                            f_model = parts[-2]
                            f_tag = parts[-1]
                            if (
                                (f_model == pure_model and f_tag == pure_tag)
                                or (
                                    f_model == pure_model
                                    and pure_tag == "latest"
                                    and f_tag == "latest"
                                )
                                or (f"{f_model}:{f_tag}" == clean_target)
                            ):
                                matching_manifest_files.append(f)
                    except Exception:
                        _log.debug(
                            "delete_local_model (line 1805) suppressed exception",
                            exc_info=True,
                        )

            # B. Gather layer digests from matching manifests before deletion
            digests_to_check: set[str] = set()
            for mf in matching_manifest_files:
                if not _is_safe_delete_target(mf, manifests_dir):
                    continue
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    cfg = data.get("config", {})
                    if cfg.get("digest"):
                        digests_to_check.add(cfg["digest"])
                    for lay in data.get("layers", []):
                        if lay.get("digest"):
                            digests_to_check.add(lay["digest"])
                    mf.unlink(missing_ok=True)
                    deleted_manifests += 1
                    # Clean up empty parent directories up to manifests_dir
                    parent = mf.parent
                    while parent != manifests_dir and _is_safe_delete_target(
                        parent, manifests_dir
                    ):
                        try:
                            parent.rmdir()
                            parent = parent.parent
                        except OSError:
                            break
                except Exception:
                    _log.debug(
                        "delete_local_model (line 1829) suppressed exception",
                        exc_info=True,
                    )

            # C. Check if any remaining manifest still references these digests
            if digests_to_check and blobs_dir.is_dir():
                active_digests: set[str] = set()
                for remaining_f in manifests_dir.rglob("*"):
                    if remaining_f.is_file() and _is_safe_delete_target(
                        remaining_f, manifests_dir
                    ):
                        try:
                            rem_data = json.loads(
                                remaining_f.read_text(encoding="utf-8")
                            )
                            rem_cfg = rem_data.get("config", {})
                            if rem_cfg.get("digest"):
                                active_digests.add(rem_cfg["digest"])
                            for rem_lay in rem_data.get("layers", []):
                                if rem_lay.get("digest"):
                                    active_digests.add(rem_lay["digest"])
                        except Exception:
                            _log.debug(
                                "delete_local_model (line 1845) suppressed exception",
                                exc_info=True,
                            )

                for d in digests_to_check:
                    if d not in active_digests:
                        if not isinstance(d, str):
                            continue
                        clean_digest = d.replace(":", "-")
                        if "/" in clean_digest or not _is_safe_relative_entry(
                            clean_digest
                        ):
                            continue
                        blob_file = blobs_dir / clean_digest
                        if (
                            _is_safe_delete_target(blob_file, blobs_dir)
                            and blob_file.is_file()
                        ):
                            try:
                                b_size = blob_file.stat().st_size
                                blob_file.unlink(missing_ok=True)
                                freed_bytes += b_size
                                deleted_blobs += 1
                            except Exception:
                                _log.debug(
                                    "delete_local_model (line 1858) suppressed exception",
                                    exc_info=True,
                                )
        except Exception:
            _log.debug(
                "delete_local_model (line 1860) suppressed exception", exc_info=True
            )

    # 4. Clean up any physical folders created by create_physical_model_folder
    try:
        active_storage = Path(get_model_storage_path())
        folder_candidates = [
            active_storage / m_name.replace(":", "_").replace("/", "_"),
            active_storage / m_name.replace(":", "-").replace("/", "-"),
            active_storage / pure_model,
        ]
        for fc in folder_candidates:
            if _is_safe_delete_target(fc, active_storage) and fc.is_dir():
                shutil.rmtree(fc, ignore_errors=True)
    except Exception:
        _log.debug("delete_local_model (line 1874) suppressed exception", exc_info=True)

    # 5. Clean up sidecar weights, manifests, and image model state if applicable (never delete external user GGUFs)
    active_sc = _get_active_sidecar_manager()
    matched_gguf = next(
        (
            gm
            for gm in active_sc.list_installed_gguf_models()
            if gm.get("name", "").lower() == clean_target
        ),
        None,
    )
    if matched_gguf and (
        matched_gguf.get("is_external") or matched_gguf.get("external")
    ):
        return False, (
            f"'{m_name}' belongs to linked external folder '{matched_gguf.get('source_root', '')}'. "
            "Unlink the folder from the Storage banner to remove it without deleting your local files."
        )

    spec = get_model_spec(clean_target)
    managed_gguf_dirs = (
        get_gguf_models_dir(get_model_storage_path()),
        get_image_models_dir(get_model_storage_path()),
        Path.home() / ".pai" / "models" / "gguf",
        Path.home() / ".pai" / "models" / "image",
    )
    if spec or clean_target.startswith("ternary-bonsai") or matched_gguf is not None:
        _sidecar_mgr.stop_llama_server()
        for base_d in managed_gguf_dirs:
            if not base_d.is_dir():
                continue
            man_f = base_d / f"{clean_target}.manifest.json"
            if _is_safe_delete_target(man_f, base_d) and man_f.is_file():
                try:
                    m_data = json.loads(man_f.read_text(encoding="utf-8"))
                    for fn in m_data.get("files") or []:
                        fn_str = str(fn)
                        if not _is_safe_relative_entry(fn_str):
                            continue
                        wf = base_d / fn_str
                        if _is_safe_delete_target(wf, base_d) and wf.is_file():
                            freed_bytes += wf.stat().st_size
                            wf.unlink(missing_ok=True)
                    man_f.unlink(missing_ok=True)
                except Exception:
                    _log.debug(
                        "delete_local_model (line 1894) suppressed exception",
                        exc_info=True,
                    )
            elif spec and spec.get("filename"):
                spec_fn = str(spec["filename"])
                if _is_safe_relative_entry(spec_fn):
                    wf = base_d / spec_fn
                    if _is_safe_delete_target(wf, base_d) and wf.is_file():
                        try:
                            freed_bytes += wf.stat().st_size
                            wf.unlink(missing_ok=True)
                        except Exception:
                            _log.debug(
                                "delete_local_model (line 1902) suppressed exception",
                                exc_info=True,
                            )
            elif matched_gguf and matched_gguf.get("path"):
                cand_p = Path(str(matched_gguf["path"]))
                try:
                    if _is_safe_delete_target(cand_p, base_d) and cand_p.is_file():
                        freed_bytes += cand_p.stat().st_size
                        cand_p.unlink(missing_ok=True)
                except Exception:
                    _log.debug(
                        "delete_local_model (managed gguf cleanup) suppressed exception",
                        exc_info=True,
                    )
    if clean_target in (
        "sd-turbo",
        "stable-diffusion-v1-5",
        "sdxl-turbo",
        "flux-1-schnell-q4",
        "pollinations-flux",
        "cloudflare-flux-schnell",
        "hf-flux-schnell",
    ):
        set_installed_image_model(clean_target, is_installed=False)

    invalidate_local_models_cache()

    # 6. Active model fallback if the uninstalled model was active
    cur_m = get_current_model()
    if cur_m and (cur_m.lower() == clean_target or cur_m.lower() == pure_model):
        remaining_models, _ = get_all_installed_local_models()
        if remaining_models:
            set_current_model(remaining_models[0]["name"])
        else:
            set_current_model("")

    freed_gb = round(freed_bytes / (1024**3), 2)
    freed_str = f" Reclaimed {freed_gb} GB of disk space." if freed_gb > 0 else ""
    return True, f"Model '{m_name}' successfully uninstalled.{freed_str}"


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
MAX_GGUF_FOLDER_SCAN = 64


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
        tags_raw = item.get("tags") if isinstance(item.get("tags"), list) else []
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


def _sanitize_ollama_model_tag(raw_name: str) -> str:
    """Derive a safe lowercase Ollama model tag from a GGUF name or filename stem."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(raw_name or "").strip().lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip(".-_")
    if not cleaned:
        return "local-gguf"
    return cleaned[:80]


def _validate_gguf_path_safety(raw_path: str) -> tuple[bool, Path | None, str]:
    """Fail-closed path validation rejecting control chars, UNC paths, ADS, reserved names, symlinks, and reparse points."""
    p_str = str(raw_path or "").strip()
    if not p_str:
        return False, None, "Please provide a path to a .gguf file or folder."
    if any(ord(c) < 32 for c in p_str) or "\r" in p_str or "\n" in p_str:
        return (
            False,
            None,
            "Control characters or newlines are not permitted in GGUF paths.",
        )
    if p_str.startswith("\\\\") or p_str.startswith("//"):
        return (
            False,
            None,
            "Network UNC paths are rejected for local GGUF import.",
        )
    if (len(p_str) > 2 and ":" in p_str[2:]) or ingest.has_ads_colon(p_str):
        return False, None, "Reserved device or alternate data stream path rejected."
    p = Path(p_str).expanduser()
    if ingest.is_reserved_device_name(p.name):
        return False, None, "Reserved device or alternate data stream path rejected."
    abs_p = Path(os.path.abspath(str(p)))
    for cand in (abs_p, *abs_p.parents):
        if cand.is_symlink() or ingest._is_symlink_or_reparse(str(cand)):
            return (
                False,
                None,
                "Symlink or reparse point paths are rejected for GGUF import.",
            )
    if not p.exists():
        return False, None, f"Path does not exist: {p_str}"
    return True, p, ""


def _inspect_and_enrich_gguf_file(
    f_path: Path,
    *,
    include_runtime_profile: bool = False,
    hw_snapshot: dict[str, Any] | None = None,
    lowercase_name: bool = False,
    default_native_ctx: int = 0,
    default_error: str = "Invalid GGUF header.",
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Inspects a local GGUF file header and enriches it with hardware fit and optional runtime profile."""
    meta = inspect_gguf_metadata(f_path)
    if not meta.get("valid"):
        return None, {
            "filename": f_path.name,
            "path": str(f_path),
            "error": str(meta.get("error") or default_error),
        }

    size_gb = float(meta.get("file_size_gb") or 0.0)
    fit_dict: dict[str, Any] = {}
    try:
        fit_dict = assess_model_hardware_fit(
            str(meta.get("name") or f_path.stem), max(0.1, size_gb)
        ).to_dict()
    except Exception:
        _log.debug(
            "_inspect_and_enrich_gguf_file assess_model_hardware_fit failed for %s",
            f_path.name,
            exc_info=True,
        )
        fit_dict = {}

    fit_info: dict[str, Any] = {}
    if include_runtime_profile:
        try:
            prof = _model_resource_manager_mod.solve_optimal_runtime_profile(
                f_path.stem,
                max(size_gb, 0.1),
                hw_snapshot=hw_snapshot,
                gguf_path=f_path,
            )
            fit_info = {
                "fit_mode": prof.get("fit_mode", "HYBRID_GPU_RAM_OFFLOAD"),
                "fit_badge": _normalize_fit_badge(str(prof.get("fit_mode", ""))),
                "recommended_ctx_size": prof.get(
                    "recommended_ctx_size",
                    meta.get("native_ctx", default_native_ctx or 8192),
                ),
                "advisory": prof.get("advisory", ""),
            }
        except Exception as exc:
            append_log(
                f"[GGUFImport] Failed to compute runtime fit profile for {f_path.name}: {exc}"
            )

    model_name = (
        f_path.stem.lower() if lowercase_name else str(meta.get("name") or f_path.stem)
    )
    record: dict[str, Any] = {
        "path": str(f_path.resolve()),
        "filename": f_path.name,
        "name": model_name,
        "suggested_tag": _sanitize_ollama_model_tag(f_path.stem),
        "quantization": parse_gguf_quantization(f_path.name),
        "arch": str(meta.get("arch") or "llama"),
        "num_layers": int(meta.get("num_layers") or 0),
        "native_ctx": int(meta.get("native_ctx") or default_native_ctx),
        "file_size_bytes": int(meta.get("file_size_bytes") or 0),
        "file_size_gb": size_gb,
        "version": int(meta.get("version") or 0),
        "vram_fit": fit_dict,
        **fit_info,
    }
    return record, None


def inspect_local_gguf_target(target_path: str) -> dict[str, Any]:
    """Inspect a local .gguf file or directory using inspect_gguf_metadata without mutating state."""
    ok, p, err = _validate_gguf_path_safety(target_path)
    if not ok or p is None:
        return {"success": False, "error": err, "models": [], "rejected": []}

    candidates: list[Path] = []
    rejected: list[dict[str, str]] = []
    is_dir = p.is_dir()
    if is_dir:
        symlink_paths: list[Path] = []
        candidates, _skipped_symlinks, _capped = _walk_safe_gguf_files(
            p,
            max_depth=2,
            max_files=MAX_GGUF_FOLDER_SCAN,
            rejected_symlinks=symlink_paths,
            is_symlink_fn=ingest._is_symlink_or_reparse,
        )
        for sym_p in symlink_paths:
            if sym_p.suffix.lower() == ".gguf":
                rejected.append(
                    {
                        "filename": sym_p.name,
                        "path": str(sym_p),
                        "error": "Symlink or reparse point rejected.",
                    }
                )
        if not candidates and not rejected:
            return {
                "success": False,
                "error": "No .gguf files found in the selected directory.",
                "models": [],
                "rejected": [],
            }
    elif p.is_file():
        if p.suffix.lower() != ".gguf":
            return {
                "success": False,
                "error": "Selected file must have a .gguf extension.",
                "models": [],
                "rejected": [
                    {
                        "filename": p.name,
                        "path": str(p),
                        "error": "Selected file must have a .gguf extension.",
                    }
                ],
            }
        candidates = [p]
    else:
        return {
            "success": False,
            "error": "Selected path is neither a file nor a directory.",
            "models": [],
            "rejected": [],
        }

    valid_models: list[dict[str, Any]] = []
    for cand in candidates:
        if cand.is_symlink() or ingest._is_symlink_or_reparse(str(cand)):
            rejected.append(
                {
                    "filename": cand.name,
                    "path": str(cand),
                    "error": "Symlink or reparse point rejected.",
                }
            )
            continue
        rec, rej = _inspect_and_enrich_gguf_file(cand)
        if rej is not None:
            rejected.append(rej)
            continue
        if rec is not None:
            valid_models.append(rec)

    if not valid_models:
        first_err = rejected[0]["error"] if rejected else "No valid GGUF files found."
        return {
            "success": False,
            "error": first_err,
            "models": [],
            "rejected": rejected,
        }

    return {
        "success": True,
        "is_directory": is_dir,
        "models": valid_models,
        "rejected": rejected,
    }


def register_gguf_in_ollama(
    gguf_path: Path, model_tag: str, timeout: float = 120.0
) -> tuple[bool, str]:
    """Register a validated local GGUF file in Ollama via POST http://127.0.0.1:11434/api/create."""
    ok, safe_p, err = _validate_gguf_path_safety(str(gguf_path))
    if not ok or safe_p is None:
        return False, err
    meta = inspect_gguf_metadata(safe_p)
    if not meta.get("valid"):
        return False, str(meta.get("error") or "Invalid GGUF header.")

    abs_str = str(safe_p.resolve())
    if any(ord(c) < 32 for c in abs_str) or "\n" in abs_str or "\r" in abs_str:
        return False, "Invalid control or newline character in resolved GGUF path."

    tag = _sanitize_ollama_model_tag(model_tag or safe_p.stem)
    ensure_ollama_server(timeout=6.0)
    payload = json.dumps(
        {
            "name": tag,
            "model": tag,
            "from": abs_str,
            "modelfile": f"FROM {abs_str}",
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/create",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "HUGUR-Desktop/1.5"},
        method="POST",
    )
    try:
        with _open_ollama_loopback(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if raw:
                for raw_line in reversed(raw.splitlines()):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if obj.get("error"):
                            return False, f"Ollama registration failed: {obj['error']}"
                        break
                    except Exception:
                        break
        return True, f"Registered '{tag}' in Ollama."
    except Exception as exc:
        return False, f"Could not register '{tag}' in Ollama: {exc}"


def import_local_gguf_models(
    target_path: str,
    runtime: str = "llamacpp",
    custom_name: str = "",
) -> dict[str, Any]:
    """Inspect and register a local GGUF file or directory into Ollama or llama.cpp external_gguf_roots."""
    rt = (runtime or "llamacpp").strip().lower()
    if rt == "llama.cpp":
        rt = "llamacpp"
    if rt not in ("ollama", "llamacpp"):
        return {
            "success": False,
            "error": "Unsupported target runtime. Use 'ollama' or 'llamacpp'.",
        }

    inspected = inspect_local_gguf_target(target_path)
    if not inspected.get("success"):
        return {
            "success": False,
            "error": inspected.get("error") or "GGUF inspection failed.",
            "models": [],
            "registered": [],
            "imported": [],
            "rejected": inspected.get("rejected") or [],
        }

    models = inspected["models"]
    rejected = inspected.get("rejected") or []
    registered: list[dict[str, Any]] = []
    errors: list[str] = []

    if rt == "ollama":
        for m in models:
            tag = (
                _sanitize_ollama_model_tag(custom_name)
                if (custom_name and len(models) == 1)
                else m["suggested_tag"]
            )
            ok_reg, msg_reg = register_gguf_in_ollama(Path(m["path"]), tag)
            if ok_reg:
                registered.append({**m, "registered_name": tag, "runtime": "ollama"})
            else:
                errors.append(msg_reg)
        if not registered:
            return {
                "success": False,
                "error": errors[0] if errors else "Failed to register GGUF model(s).",
                "runtime": rt,
                "registered": [],
                "imported": [],
                "rejected": rejected,
                "errors": errors,
            }
        invalidate_local_models_cache()
        names_str = ", ".join(r["registered_name"] for r in registered[:3])
        if len(registered) > 3:
            names_str += f" (+{len(registered) - 3} more)"
        return {
            "success": True,
            "runtime": "ollama",
            "registered": registered,
            "imported": registered,
            "rejected": rejected,
            "errors": errors,
            "message": f"Registered {len(registered)} model(s) in Ollama: {names_str}",
        }

    # Zero-copy llama.cpp watch folder persistence in ~/.pai/gguf_index.json (LocalGGUFIndexer)
    p_target = Path(target_path.strip()).expanduser()
    if p_target.is_file():
        ok_p, _, err_p = _validate_gguf_path_safety(str(p_target.parent))
        if not ok_p:
            return {
                "success": False,
                "error": f"Parent folder rejected: {err_p}",
                "runtime": "llama.cpp",
                "registered": [],
                "imported": [],
                "rejected": rejected,
                "errors": [err_p],
            }
        target_root = p_target.parent.resolve()
    else:
        target_root = p_target.resolve()

    ok_persist, err_persist = _persist_external_gguf_root(target_root)
    if not ok_persist:
        return {
            "success": False,
            "error": err_persist,
            "runtime": "llama.cpp",
            "registered": [],
            "imported": [],
            "rejected": rejected,
            "errors": [err_persist],
        }

    for m in models:
        tag = Path(m["filename"]).stem.lower()
        registered.append({**m, "registered_name": tag, "runtime": "llama.cpp"})

    names_str = ", ".join(r["registered_name"] for r in registered[:3])
    if len(registered) > 3:
        names_str += f" (+{len(registered) - 3} more)"
    return {
        "success": True,
        "runtime": "llama.cpp",
        "persistence": "gguf_index.watch_folders",
        "root": str(target_root),
        "roots": list_external_gguf_roots_info(),
        "watch_folders": _gguf_indexer.list_watch_folders(),
        "registered": registered,
        "imported": registered,
        "rejected": rejected,
        "errors": errors,
        "message": f"Linked {len(registered)} model(s) from {target_root} in llama.cpp sidecar (zero-copy): {names_str}",
    }


def get_mcp_config_path() -> Path:
    p = Path.home() / ".pai" / "mcp_servers.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_plugins_list(
    project_path: str = "", include_external: bool = False
) -> list[dict[str, Any]]:
    custom_plugins = _plugin_mgr.load_all_custom_plugins(
        project_path=project_path, include_external=include_external
    )
    all_plugins = []
    for s in SKILLS_CATALOG:
        enriched = dict(s)
        if enriched.get("id") == "internet":
            enriched["enabled"] = is_internet_enabled()
        elif enriched.get("id") == "factcheck":
            enriched["enabled"] = is_factcheck_enabled()
        enriched.setdefault("trust_score", 100)
        enriched.setdefault("trust_badge", "CORE")
        enriched.setdefault("scope", "core")
        all_plugins.append(enriched)
    seen_ids = {s["id"] for s in all_plugins}
    for cp in custom_plugins:
        if cp.get("id") not in seen_ids:
            all_plugins.append(cp)
    return all_plugins


_DESKTOP_CONFIG_LOCK = threading.Lock()


def get_pai_config_path() -> Path:
    return _pai_state_dir() / "desktop_config.json"


def _load_desktop_config() -> dict[str, Any]:
    """Read desktop_config.json safely, returning an empty dict if missing or unreadable."""
    cfg_path = get_pai_config_path()
    if not cfg_path.is_file():
        return {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        _log.debug("_load_desktop_config failed to read %s", cfg_path, exc_info=True)
        return {}


def _save_desktop_config(updates: dict[str, Any]) -> bool:
    """Atomically merge and persist updates into desktop_config.json using os.replace."""
    cfg_path = get_pai_config_path()
    with _DESKTOP_CONFIG_LOCK:
        try:
            data = _load_desktop_config()
            data.update(updates)
            _atomic_io_mod.atomic_write_json(
                cfg_path, data, indent=2, ensure_ascii=True
            )
            return True
        except Exception:
            _log.debug(
                "_save_desktop_config failed to persist %s", cfg_path, exc_info=True
            )
            return False


def _sync_privacy_skills_catalog() -> None:
    """Synchronize SKILLS_CATALOG internet/factcheck entries with live runtime state."""
    internet_on = is_internet_enabled()
    factcheck_on = is_factcheck_enabled()
    for s in SKILLS_CATALOG:
        if s.get("id") == "internet":
            s["enabled"] = internet_on
        elif s.get("id") == "factcheck":
            s["enabled"] = factcheck_on


_MEMORY_ENABLED_LOCK = threading.Lock()
_MEMORY_ENABLED: bool = True


def is_memory_enabled() -> bool:
    """Return whether persistent auto-memory extraction and prompt injection are enabled."""
    with _MEMORY_ENABLED_LOCK:
        return bool(_MEMORY_ENABLED)


def set_memory_enabled(enabled: bool) -> bool:
    """Set whether persistent auto-memory extraction and prompt injection are enabled."""
    global _MEMORY_ENABLED
    with _MEMORY_ENABLED_LOCK:
        _MEMORY_ENABLED = bool(enabled)
        return _MEMORY_ENABLED


def _persist_privacy_preferences(
    internet_enabled: bool, factcheck_enabled: bool
) -> bool:
    """Persist privacy toggle states atomically to desktop_config.json."""
    eff_internet = bool(internet_enabled)
    eff_factcheck = bool(factcheck_enabled) if eff_internet else False
    _sync_privacy_skills_catalog()
    return _save_desktop_config(
        {
            "internet_enabled": eff_internet,
            "factcheck_enabled": eff_factcheck,
        }
    )


def init_desktop_privacy_state() -> tuple[bool, bool]:
    """Initialize fail-closed desktop privacy defaults on bridge startup.

    Precedence:
      1. Explicit PAI_INTERNET_ENABLED environment variable override (if non-empty).
      2. Persisted boolean preferences in ~/.pai/desktop_config.json.
      3. Fail-closed defaults: internet_enabled=False, factcheck_enabled=False.
    """
    cfg = _load_desktop_config()
    env_internet = os.environ.get("PAI_INTERNET_ENABLED")
    if env_internet is not None and env_internet.strip() != "":
        internet_on = is_internet_enabled()
    else:
        saved_internet = cfg.get("internet_enabled")
        internet_on = saved_internet if isinstance(saved_internet, bool) else False
        set_internet_enabled(internet_on)

    if not internet_on:
        factcheck_on = False
    else:
        saved_factcheck = cfg.get("factcheck_enabled")
        factcheck_on = saved_factcheck if isinstance(saved_factcheck, bool) else False
    set_factcheck_enabled(factcheck_on)
    saved_memory = cfg.get("memory_enabled")
    memory_on = saved_memory if isinstance(saved_memory, bool) else True
    set_memory_enabled(memory_on)
    _sync_privacy_skills_catalog()
    return is_internet_enabled(), is_factcheck_enabled()


def _is_ephemeral_temp_path(path_str: str) -> bool:
    low = str(path_str or "").replace("/", "\\").lower()
    temp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    if temp_root and low.startswith(temp_root):
        return True
    return "\\appdata\\local\\temp\\" in low or low.startswith("/tmp/")


def _is_valid_storage_dir(path_str: str) -> bool:
    try:
        if not path_str or not os.path.isdir(path_str):
            return False
        if ingest._is_symlink_or_reparse(path_str):
            return False
        return True
    except Exception:
        return False


def get_known_storage_roots(cfg: dict[str, Any] | None = None) -> list[str]:
    """Returns persisted non-ephemeral model storage roots that currently exist on disk."""
    roots: list[str] = []
    d = cfg
    if d is None:
        p = get_pai_config_path()
        if p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                _log.debug(
                    "get_known_storage_roots (line 2200) suppressed exception",
                    exc_info=True,
                )
                return roots
    if isinstance(d, dict):
        try:
            cand_list = list(d.get("known_storage_roots") or [])
            if d.get("models_path"):
                cand_list.insert(0, d["models_path"])
            seen_norm: set[str] = set()
            for r in cand_list:
                r_s = str(r or "").strip()
                if (
                    not r_s
                    or _is_ephemeral_temp_path(r_s)
                    or not _is_valid_storage_dir(r_s)
                ):
                    continue
                norm = os.path.normcase(os.path.abspath(r_s))
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    roots.append(r_s)
        except Exception:
            _log.debug(
                "get_known_storage_roots (line 2200) suppressed exception",
                exc_info=True,
            )
    return roots


def get_model_storage_path() -> str:
    """Get active models storage path from desktop_config.json, known roots, environment, or default."""
    p = get_pai_config_path()
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            cur_mp = str(d.get("models_path") or "").strip()
            if cur_mp and _is_valid_storage_dir(cur_mp):
                return cur_mp
            # Self-heal if active models_path disappeared (e.g. disconnected drive or cleared temp path)
            for recovered in get_known_storage_roots():
                d["models_path"] = recovered
                try:
                    p.write_text(json.dumps(d, indent=2), encoding="utf-8")
                except Exception:
                    _log.debug(
                        "get_model_storage_path (line 2219) suppressed exception",
                        exc_info=True,
                    )
                return recovered
        except Exception:
            _log.debug(
                "get_model_storage_path (line 2222) suppressed exception", exc_info=True
            )
    env_models = os.environ.get("OLLAMA_MODELS", "").strip()
    if (
        env_models
        and _is_valid_storage_dir(env_models)
        and not _is_ephemeral_temp_path(env_models)
    ):
        return env_models
    default_dir = Path.home() / ".ollama" / "models"
    return str(default_dir)


def get_disk_free_for_path(path_str: str) -> dict[str, Any]:
    """Calculate free, total and used storage for any target directory path."""
    try:
        p = Path(path_str).resolve()
        while not p.exists() and p != p.parent:
            p = p.parent
        drive = p.drive or os.path.splitdrive(str(p))[0] or "C:"
        total, used, free = shutil.disk_usage(str(p))
        return {
            "drive": drive,
            "free_gb": round(free / (1024**3), 1),
            "total_gb": round(total / (1024**3), 1),
            "used_gb": round(used / (1024**3), 1),
        }
    except Exception:
        return {"drive": "C:", "free_gb": 0.0, "total_gb": 0.0, "used_gb": 0.0}


def _is_allowed_existing_model_storage_root(candidate_path: str) -> bool:
    """Return True if candidate_path is already an active/known storage root or inside a registered workspace."""
    try:
        cand_raw = Path(os.path.expanduser(str(candidate_path or "").strip()))
        if not cand_raw.is_absolute() or _has_symlink_or_reparse_component(cand_raw):
            return False
        cand_res = cand_raw.resolve()
        if not cand_res.is_dir():
            return False
        cand_key = os.path.normcase(os.path.normpath(str(cand_res)))

        allowed_roots: list[str] = list(get_known_storage_roots())
        active_root = get_model_storage_path()
        if active_root:
            allowed_roots.append(active_root)
        for root_str in allowed_roots:
            try:
                root_raw = Path(os.path.expanduser(root_str))
                if _has_symlink_or_reparse_component(root_raw):
                    continue
                root_res = root_raw.resolve()
                if os.path.normcase(os.path.normpath(str(root_res))) == cand_key:
                    return True
            except OSError:
                continue

        registered_roots = workspace_guard.collect_registered_workspace_roots(
            load_projects_data, _connected_folders_mgr
        )
        for ws_root in registered_roots:
            if workspace_guard.is_path_within_root(cand_res, ws_root):
                return True
        return False
    except Exception:
        _log.debug(
            "_is_allowed_existing_model_storage_root suppressed exception",
            exc_info=True,
        )
        return False


def set_model_storage_path(new_path: str) -> bool:
    """Update active models storage path in config, process environment and Windows registry.

    FINDING-02 / T109: Uses winreg API instead of PowerShell to avoid command injection.
    Rejects control characters, UNC network paths, ADS colons, reserved device names,
    relative paths, non-directory files, and leaf or ancestor symlinks/reparse points.
    """
    try:
        clean = (new_path or "").strip()
        if workspace_guard.validate_path_syntax(clean) is not None:
            return False
        if clean.startswith("\\\\") or clean.startswith("//"):
            return False
        p_raw = Path(clean).expanduser()
        if not p_raw.is_absolute():
            return False
        if _has_symlink_or_reparse_component(p_raw):
            return False
        if os.path.lexists(str(p_raw)) and not p_raw.is_dir():
            return False
        p_dir = p_raw.resolve()
        if p_dir.exists() and not p_dir.is_dir():
            return False
        p_dir.mkdir(parents=True, exist_ok=True)
        (p_dir / "manifests").mkdir(parents=True, exist_ok=True)
        (p_dir / "blobs").mkdir(parents=True, exist_ok=True)
        os.environ["OLLAMA_MODELS"] = str(p_dir)
        cfg_path = get_pai_config_path()
        data = {}
        if cfg_path.is_file():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data["models_path"] = str(p_dir)
        if not _is_ephemeral_temp_path(str(p_dir)):
            known = [
                str(r)
                for r in (data.get("known_storage_roots") or [])
                if str(r or "").strip()
            ]
            norm_new = os.path.normcase(str(p_dir))
            if not any(os.path.normcase(r) == norm_new for r in known):
                known.insert(0, str(p_dir))
            data["known_storage_roots"] = known[:8]
        _atomic_io_mod.atomic_write_json(cfg_path, data, indent=2)
        invalidate_local_models_cache()
        if sys.platform == "win32" and os.environ.get("PAI_DISABLE_WINREG") != "1":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Environment",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    winreg.SetValueEx(
                        key, "OLLAMA_MODELS", 0, winreg.REG_EXPAND_SZ, str(p_dir)
                    )
            except Exception:
                _log.debug(
                    "set_model_storage_path (line 2296) suppressed exception",
                    exc_info=True,
                )
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# External GGUF Folder Import & Hugging Face GGUF Discovery
# ---------------------------------------------------------------------------

_HF_REPO_ID_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_HF_MAX_API_BYTES = 2 * 1024 * 1024  # 2 MiB cap for HF JSON API responses


def _has_symlink_or_reparse_component(path: Path) -> bool:
    """Return True if `path` or any of its ancestor directories is a symlink or reparse point."""
    try:
        from research import path_security
    except ImportError:
        import path_security  # type: ignore[no-redef]

    return path_security.has_symlink_or_reparse_ancestor(
        path,
        check_fn=ingest._is_symlink_or_reparse,
        fail_closed_on_os_error=False,
    )


def _validate_external_gguf_path(raw_path: str) -> tuple[bool, str, Path | None]:
    """Validates an external GGUF file or directory path against symlinks/reparse ancestors, UNC, ADS, and control chars."""
    clean = (raw_path or "").strip()
    if not clean:
        return False, "Path cannot be empty.", None
    if any(ord(c) < 32 for c in clean):
        return False, "Path contains disallowed control characters.", None
    if clean.startswith("\\\\") or clean.startswith("//"):
        return False, "Network UNC paths are rejected for local GGUF import.", None
    if (len(clean) > 2 and ":" in clean[2:]) or ingest.has_ads_colon(clean):
        return False, "Alternate Data Stream (ADS) colon syntax is rejected.", None
    p_raw = Path(clean).expanduser()
    if ingest.is_reserved_device_name(p_raw.name):
        return False, "Reserved OS device names are rejected.", None
    if _has_symlink_or_reparse_component(p_raw):
        return (
            False,
            "Symlinked or reparse-point paths are rejected for security.",
            None,
        )
    if not p_raw.exists():
        return False, f"Path does not exist: {clean}", None
    return True, "", p_raw


def migrate_external_gguf_roots_to_indexer(
    indexer: Any | None = None,
    cfg_path: Path | None = None,
) -> dict[str, Any]:
    """Idempotently migrates legacy external_gguf_roots from ~/.pai/desktop_config.json into LocalGGUFIndexer."""
    target_indexer = indexer if indexer is not None else _gguf_indexer
    p_cfg = cfg_path if cfg_path is not None else get_pai_config_path()
    result: dict[str, Any] = {
        "migrated": [],
        "skipped_existing": [],
        "rejected": [],
        "errors": [],
        "cleaned_config": False,
    }
    if not p_cfg.is_file():
        return result

    with _DESKTOP_CONFIG_LOCK:
        try:
            data = json.loads(p_cfg.read_text(encoding="utf-8"))
        except Exception:
            _log.debug(
                "migrate_external_gguf_roots_to_indexer: failed to read %s",
                p_cfg,
                exc_info=True,
            )
            return result
        if not isinstance(data, dict) or "external_gguf_roots" not in data:
            return result
        raw_roots = data.get("external_gguf_roots")
        if not isinstance(raw_roots, list):
            return result

        existing_norm: set[str] = {
            os.path.normcase(str(wf.get("path") or ""))
            for wf in target_indexer.list_watch_folders()
        }
        failed_roots: list[str] = []
        for entry in raw_roots:
            r_s = str(entry or "").strip()
            if not r_s:
                continue
            ok, err, p_raw = _validate_external_gguf_path(r_s)
            if not ok or p_raw is None or not p_raw.is_dir():
                result["rejected"].append(
                    {"path": r_s, "error": err or "Invalid directory"}
                )
                continue
            resolved_str = str(p_raw.resolve())
            norm = os.path.normcase(resolved_str)
            if norm in existing_norm:
                result["skipped_existing"].append(resolved_str)
                continue
            try:
                add_res = target_indexer.add_watch_folder(resolved_str, scan_now=True)
                if add_res.get("success"):
                    existing_norm.add(norm)
                    result["migrated"].append(resolved_str)
                else:
                    err_msg = str(add_res.get("error") or "add_watch_folder failed")
                    if "limit" in err_msg.lower():
                        failed_roots.append(r_s)
                        result["errors"].append({"path": r_s, "error": err_msg})
                    else:
                        result["rejected"].append({"path": r_s, "error": err_msg})
            except OSError as exc:
                failed_roots.append(r_s)
                result["errors"].append({"path": r_s, "error": str(exc)})

        if not failed_roots:
            data.pop("external_gguf_roots", None)
            try:
                _atomic_io_mod.atomic_write_json(
                    p_cfg, data, indent=2, ensure_ascii=False
                )
                result["cleaned_config"] = True
            except OSError as exc:
                result["errors"].append({"path": str(p_cfg), "error": str(exc)})
        else:
            data["external_gguf_roots"] = failed_roots
            try:
                _atomic_io_mod.atomic_write_json(
                    p_cfg, data, indent=2, ensure_ascii=False
                )
            except OSError as exc:
                result["errors"].append({"path": str(p_cfg), "error": str(exc)})

    if result["migrated"]:
        invalidate_local_models_cache()
    return result


def get_external_gguf_roots(cfg: dict[str, Any] | None = None) -> list[str]:
    """Returns persisted external GGUF watch folder directories from LocalGGUFIndexer (~/.pai/gguf_index.json)."""
    roots: list[str] = []
    seen_norm: set[str] = set()
    try:
        for wf in _gguf_indexer.list_watch_folders():
            r_s = str(wf.get("path") or "").strip()
            if not r_s:
                continue
            ok, _, p_raw = _validate_external_gguf_path(r_s)
            if not ok or p_raw is None or not p_raw.is_dir():
                continue
            resolved_str = str(p_raw.resolve())
            norm = os.path.normcase(resolved_str)
            if norm not in seen_norm:
                seen_norm.add(norm)
                roots.append(resolved_str)
    except Exception:
        _log.debug("get_external_gguf_roots suppressed exception", exc_info=True)
    return roots


def save_external_gguf_roots(roots: list[str]) -> bool:
    """Atomically persists external_gguf_roots list into ~/.pai/desktop_config.json (legacy helper)."""
    cfg_path = get_pai_config_path()
    with _DESKTOP_CONFIG_LOCK:
        try:
            data = _load_desktop_config()
            data["external_gguf_roots"] = list(roots)
            _atomic_io_mod.atomic_write_json(
                cfg_path, data, indent=2, ensure_ascii=False
            )
            return True
        except Exception:
            _log.debug(
                "save_external_gguf_roots failed to persist %s",
                cfg_path,
                exc_info=True,
            )
            return False


def list_external_gguf_roots_info() -> list[dict[str, Any]]:
    """Lists all persisted watch folders from LocalGGUFIndexer with valid GGUF counts (backward-compatible schema)."""
    info: list[dict[str, Any]] = []
    try:
        watch_folders = _gguf_indexer.list_watch_folders()
    except Exception:
        _log.debug("list_external_gguf_roots_info suppressed exception", exc_info=True)
        return info
    for wf in watch_folders:
        root_str = str(wf.get("path") or "").strip()
        if not root_str:
            continue
        root_p = Path(root_str)
        ok, _, p_raw = _validate_external_gguf_path(root_str)
        if not ok or p_raw is None or not p_raw.is_dir():
            continue
        valid_cnt = int(wf.get("model_count") or 0)
        if (
            valid_cnt == 0
            and root_p.is_dir()
            and not ingest._is_symlink_or_reparse(str(root_p))
        ):
            for f in _iter_safe_gguf_files(root_p, max_depth=3):
                meta = _model_resource_manager_mod.inspect_gguf_metadata(f)
                if meta.get("valid"):
                    valid_cnt += 1
        info.append(
            {
                "path": root_str,
                "name": wf.get("label") or root_p.name or root_str,
                "gguf_count": valid_cnt,
                "exists": bool(wf.get("exists", root_p.is_dir())),
            }
        )
    return info


def _persist_external_gguf_root(
    target_root: Path, *, hw_snapshot: dict[str, Any] | None = None
) -> tuple[bool, str]:
    """Persists target_root in LocalGGUFIndexer (~/.pai/gguf_index.json) and invalidates the local models cache."""
    try:
        wf_res = _gguf_indexer.add_watch_folder(
            str(target_root), scan_now=True, hw_snapshot=hw_snapshot
        )
    except OSError as exc:
        return (
            False,
            f"Failed to persist external GGUF folder in gguf_index.json: {exc}",
        )
    if not wf_res.get("success"):
        return (
            False,
            wf_res.get("error")
            or "Failed to persist external GGUF folder in gguf_index.json.",
        )
    invalidate_local_models_cache()
    return True, ""


def _normalize_fit_badge(fit_mode: str) -> str:
    """Maps shared model_hub._fit_badge_from_mode into UI badge categories: GPU_FULL, HYBRID, or LOW_HEADROOM_WARN."""
    if not (fit_mode or "").strip():
        return "HYBRID"
    badge = _model_hub_mod._fit_badge_from_mode(fit_mode).get("fit_badge", "")
    if badge == "FULL GPU":
        return "GPU_FULL"
    if badge == "LOW HEADROOM":
        return "LOW_HEADROOM_WARN"
    return "HYBRID"


def import_external_gguf_path(
    raw_path: str, *, persist: bool = True
) -> tuple[int, dict[str, Any]]:
    """Validates and optionally registers an external local GGUF file or directory (zero-copy)."""
    ok, err, p_raw = _validate_external_gguf_path(raw_path)
    if not ok or p_raw is None:
        return 400, {"success": False, "error": err}

    snap = None
    try:
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    except Exception:
        snap = None

    imported: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []

    if p_raw.is_file():
        if p_raw.suffix.lower() != ".gguf":
            return 400, {
                "success": False,
                "error": f"Selected file '{p_raw.name}' does not have a .gguf extension.",
            }
        parent_dir = p_raw.parent
        ok_p, err_p, _ = _validate_external_gguf_path(str(parent_dir))
        if not ok_p:
            return 400, {"success": False, "error": f"Parent folder rejected: {err_p}"}
        rec, rej = _inspect_and_enrich_gguf_file(
            p_raw,
            include_runtime_profile=True,
            hw_snapshot=snap,
            lowercase_name=True,
            default_native_ctx=8192,
            default_error="Header validation failed",
        )
        if rej is not None or rec is None:
            err_msg = (rej or {}).get("error", "Header validation failed")
            return 400, {
                "success": False,
                "error": f"Invalid GGUF file '{p_raw.name}': {err_msg}",
                "rejected": [
                    {
                        "filename": p_raw.name,
                        "error": err_msg,
                    }
                ],
            }
        imported.append(rec)
        target_root = parent_dir.resolve()
    elif p_raw.is_dir():
        target_root = p_raw.resolve()
        candidates = _iter_safe_gguf_files(target_root, max_depth=3)
        if not candidates:
            return 400, {
                "success": False,
                "error": f"No readable non-symlink .gguf files found in '{target_root}'.",
            }
        for f in candidates:
            rec, rej = _inspect_and_enrich_gguf_file(
                f,
                include_runtime_profile=True,
                hw_snapshot=snap,
                lowercase_name=True,
                default_native_ctx=8192,
                default_error="Corrupted or non-GGUF header",
            )
            if rec is not None:
                imported.append(rec)
            elif rej is not None:
                rejected.append(rej)
        if not imported:
            reasons = "; ".join(f"{r['filename']}: {r['error']}" for r in rejected[:5])
            return 400, {
                "success": False,
                "error": f"All .gguf files in '{target_root}' failed header validation ({reasons}).",
                "rejected": rejected,
            }
    else:
        return 400, {
            "success": False,
            "error": "Selected path is neither a regular file nor a directory.",
        }

    if not persist:
        return 200, {
            "success": True,
            "action": "inspect",
            "is_directory": p_raw.is_dir(),
            "root": str(target_root),
            "models": imported,
            "imported": imported,
            "rejected": rejected,
        }

    ok_persist, err_persist = _persist_external_gguf_root(target_root, hw_snapshot=snap)
    if not ok_persist:
        return 500, {
            "success": False,
            "error": err_persist,
        }

    return 200, {
        "success": True,
        "action": "link_root",
        "runtime": "llamacpp",
        "persistence": "gguf_index.watch_folders",
        "root": str(target_root),
        "imported": imported,
        "registered": imported,
        "rejected": rejected,
        "roots": list_external_gguf_roots_info(),
        "watch_folders": _gguf_indexer.list_watch_folders(),
    }


def unlink_external_gguf_root(raw_path: str) -> tuple[int, dict[str, Any]]:
    """Unlinks a watch folder from LocalGGUFIndexer (~/.pai/gguf_index.json) without deleting any files on disk."""
    clean = (raw_path or "").strip()
    if not clean:
        return 400, {"success": False, "error": "Folder path is required to unlink."}

    existing = [str(wf.get("path") or "") for wf in _gguf_indexer.list_watch_folders()]
    target_variants: set[str] = {
        os.path.normcase(os.path.abspath(os.path.expanduser(clean)))
    }
    try:
        target_variants.add(os.path.normcase(str(Path(clean).expanduser().resolve())))
    except OSError:
        _log.debug(
            "unlink_external_gguf_root: resolve failed for target %r",
            clean,
            exc_info=True,
        )

    matched_root: str | None = None
    for r in existing:
        r_variants: set[str] = {os.path.normcase(os.path.abspath(r))}
        try:
            r_variants.add(os.path.normcase(str(Path(r).resolve())))
        except OSError:
            _log.debug(
                "unlink_external_gguf_root: resolve failed for root %r",
                r,
                exc_info=True,
            )
        if r_variants & target_variants:
            matched_root = r
            break

    if matched_root is None:
        return 404, {
            "success": False,
            "error": f"Linked GGUF folder not found: {clean}",
        }

    try:
        rm_res = _gguf_indexer.remove_watch_folder(matched_root)
    except OSError as exc:
        return 500, {
            "success": False,
            "error": f"Failed to persist updated watch folders in gguf_index.json: {exc}",
            "roots": list_external_gguf_roots_info(),
        }

    if not rm_res.get("success") or not rm_res.get("removed"):
        return 500, {
            "success": False,
            "error": rm_res.get("error")
            or "Failed to persist updated watch folders in gguf_index.json.",
            "roots": list_external_gguf_roots_info(),
        }

    invalidate_local_models_cache()

    try:
        active_gguf = getattr(_sidecar_mgr, "_loaded_model_path", None) or getattr(
            _sidecar_mgr, "_active_gguf_path", None
        )
        if active_gguf is not None and Path(active_gguf).resolve().is_relative_to(
            Path(matched_root).resolve()
        ):
            _sidecar_mgr.stop_llama_server()
    except Exception as exc:
        append_log(
            f"[GGUFImport] Failed to stop active llama-server after unlinking {matched_root}: {exc}"
        )

    return 200, {
        "success": True,
        "removed": matched_root,
        "roots": list_external_gguf_roots_info(),
        "watch_folders": rm_res.get("watch_folders")
        or _gguf_indexer.list_watch_folders(),
    }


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


def _validate_safe_cli_dir(raw_dir: Path) -> Path | None:
    """Validate candidate CLI directory (no control chars, UNC paths, ADS colons, or symlinks)."""
    return workspace_guard.validate_local_directory_path(
        raw_dir, require_existing_dir=True, expand_user=False
    )


def ensure_win32_user_path_dir(
    target_dir: str, reg_subkey: str = "Environment"
) -> bool:
    """Safely add a validated local CLI directory to Windows HKCU User PATH via winreg.

    Uses native winreg (never invokes PowerShell subprocesses) and preserves REG_EXPAND_SZ.
    Respects PAI_DISABLE_WINREG=1 for isolated tests.
    """
    if sys.platform != "win32" or os.environ.get("PAI_DISABLE_WINREG") == "1":
        return False
    sub = (reg_subkey or "Environment").strip().strip('"').strip("'")
    if sub.lower() != "environment" and not (
        sub.lower().startswith("test_") or sub.lower().startswith("pai_test_")
    ):
        return False
    safe_dir = _validate_safe_cli_dir(Path(target_dir))
    if safe_dir is None:
        return False
    target_str = str(safe_dir)
    target_norm = os.path.normcase(os.path.normpath(target_str))

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            sub,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            try:
                raw_val, val_type = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                raw_val, val_type = "", winreg.REG_EXPAND_SZ
            if val_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                val_type = winreg.REG_EXPAND_SZ
            parts = [p for p in str(raw_val or "").split(";") if p]
            already = any(
                os.path.normcase(os.path.normpath(os.path.expandvars(p))) == target_norm
                for p in parts
            )
            if not already:
                parts.append(target_str)
                winreg.SetValueEx(key, "Path", 0, val_type, ";".join(parts))
                try:
                    import ctypes

                    ctypes.windll.user32.SendMessageTimeoutW(
                        0xFFFF, 0x001A, 0, "Environment", 2, 2000, None
                    )
                except Exception:
                    _log.debug(
                        "ensure_win32_user_path_dir (line 2367) suppressed exception",
                        exc_info=True,
                    )
        return True
    except Exception:
        return False


def _has_valid_cli_manifest(root_dir: Path) -> bool:
    """Return True if root manifest.json contains an ADR-005 files entry for bin/pai-core.exe."""
    m_path = root_dir / "manifest.json"
    if not m_path.is_file():
        return False
    try:
        doc = json.loads(m_path.read_text(encoding="utf-8"))
        files = doc.get("files") if isinstance(doc, dict) else None
        return isinstance(files, dict) and isinstance(
            files.get("bin/pai-core.exe"), dict
        )
    except Exception:
        return False


def ensure_hugur_cli_on_path() -> str | None:
    """Ensure `hugur` CLI launcher and User PATH entry are provisioned when HUGUR Desktop starts."""
    if sys.platform != "win32" or os.environ.get("PAI_DISABLE_WINREG") == "1":
        return None
    try:
        candidates: list[Path] = []
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            for prog in ("HUGUR", "PAI"):
                cand = Path(local_app) / "Programs" / prog
                if cand.is_dir():
                    candidates.append(cand)
        repo_or_install = Path(__file__).resolve().parent.parent.parent
        candidates.append(repo_or_install)

        cli_dir: Path | None = None
        for root in candidates:
            bin_dir = root / "bin"
            has_research = (root / "research" / "hugur.py").is_file() or (
                root / "hugur.py"
            ).is_file()
            if (bin_dir / "hugur.exe").is_file() and _has_valid_cli_manifest(root):
                cli_dir = bin_dir
                break
            if has_research and (
                (root / "python" / "python.exe").is_file() or bin_dir.is_dir()
            ):
                if not (bin_dir / "hugur.exe").is_file() or not _has_valid_cli_manifest(
                    root
                ):
                    bin_dir.mkdir(parents=True, exist_ok=True)
                    hugur_cmd = bin_dir / "hugur.cmd"
                    script_rel = (
                        "..\\research\\hugur.py"
                        if (root / "research" / "hugur.py").is_file()
                        else "..\\hugur.py"
                    )
                    py_rel = (
                        "..\\python\\python.exe"
                        if (root / "python" / "python.exe").is_file()
                        else "python"
                    )
                    hugur_cmd.write_text(
                        f'@echo off\r\nsetlocal\r\n"%~dp0{py_rel}" -B "%~dp0{script_rel}" %*\r\n',
                        encoding="utf-8",
                    )
                cli_dir = bin_dir
                break
            if (root / "hugur.cmd").is_file():
                cli_dir = root
                break

        if cli_dir is not None and ensure_win32_user_path_dir(str(cli_dir)):
            return str(cli_dir)
    except Exception:
        _log.debug(
            "ensure_hugur_cli_on_path (line 2427) suppressed exception", exc_info=True
        )
    return None


def create_physical_model_folder(
    storage_path: str, model_name: str, model_type: str = "text"
) -> None:
    """Ensure model directory and manifest files are visibly created in target storage directory.

    FINDING-12: Sanitizes model_name to prevent path traversal outside storage_path.
    """
    try:
        target_dir = Path(storage_path).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        # Sanitize model_name: allow only alphanumeric, underscores, hyphens, and dots
        clean_tag = re.sub(r"[^a-zA-Z0-9._-]", "_", model_name).strip("._ ")
        if not clean_tag:
            clean_tag = "unnamed_model"
        m_dir = (target_dir / clean_tag).resolve()
        if not m_dir.is_relative_to(target_dir) or m_dir == target_dir:
            return
        m_dir.mkdir(parents=True, exist_ok=True)

        manifest_info = {
            "model": model_name,
            "tag": clean_tag,
            "type": model_type,
            "storage_path": str(target_dir),
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "status": "ready",
        }
        (m_dir / "model_manifest.json").write_text(
            json.dumps(manifest_info, indent=2), encoding="utf-8"
        )
        readme_content = (
            f"=== HUGUR Model Workspace ===\n"
            f"Model Identifier: {model_name}\n"
            f"Model Type: {model_type}\n"
            f"Target Directory: {target_dir}\n"
            f"Installed Time: {manifest_info['installed_at']}\n"
            f"Status: ready\n\n"
            f"Model weights and metadata are physically grounded in this location.\n"
        )
        (m_dir / "README.txt").write_text(readme_content, encoding="utf-8")

        if model_type == "image":
            pass
    except Exception:
        _log.debug(
            "create_physical_model_folder (line 2471) suppressed exception",
            exc_info=True,
        )


_HARDWARE_CACHE_TTL: float = 300.0
