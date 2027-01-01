# ruff: noqa: E402
"""Per-model load configuration validation, draft-model resolution, and GET/POST handlers."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import (
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
    _validate_model_name_param,
)
from .lazy import (
    get_user_config_path,
    ingest,
    load_user_config,
    model_resource_manager,
    save_user_config,
)
from .logging_store import _log
from .models_config import (
    _get_saved_hw_resource_profile,
    _lookup_saved_model_load_override,
    _resolve_hw_resource_profile,
)
from .models_ollama import (
    _model_names_match,
    _resolve_gguf_model_metadata,
    _resolve_local_model_runtime,
    _start_async_model_preload,
    set_current_model,
)
from .singletons import _get_active_sidecar_manager, _gguf_indexer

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
    raw_arch = solved.get("arch")
    arch_d: dict[str, Any] = raw_arch if isinstance(raw_arch, dict) else {}
    total_layers = int(arch_d.get("num_layers") or 32)
    native_ctx = int(arch_d.get("native_ctx") or 32768)
    raw_offload = solved.get("offload_layers_actual")
    eff_ngl = int(
        raw_offload
        if raw_offload is not None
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


def _validate_and_clean_model_load_overrides(
    body: dict[str, Any],
    model_name: str,
    gguf_path: Path | None,
    native_ctx: int,
    total_layers: int,
) -> tuple[
    tuple[int, dict[str, Any]] | None,
    dict[str, Any],
    str | None,
    Path | None,
    float | None,
    str,
]:
    """Validate and normalize per-model load config overrides from POST body."""
    draft_name_eff: str | None = None
    draft_path_eff: Path | None = None
    draft_size_eff: float | None = None
    draft_compat_label = ""

    def _err(
        msg: str,
    ) -> tuple[
        tuple[int, dict[str, Any]] | None,
        dict[str, Any],
        str | None,
        Path | None,
        float | None,
        str,
    ]:
        return ((400, {"success": False, "error": msg}), {}, None, None, None, "")

    allowed_keys = (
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
    raw_cfg = body.get("config")
    if raw_cfg is None:
        raw_cfg = body.get("overrides")
    if raw_cfg is None:
        raw_cfg = {k: body[k] for k in allowed_keys if k in body}
    if not isinstance(raw_cfg, dict):
        return _err("'config' must be a JSON object")

    cleaned: dict[str, Any] = {}
    unknown_keys = set(raw_cfg.keys()) - set(allowed_keys)
    if unknown_keys:
        return _err(f"Unknown load config keys rejected: {sorted(list(unknown_keys))}")

    if "ctx_size" in raw_cfg and raw_cfg["ctx_size"] is not None:
        v = raw_cfg["ctx_size"]
        if isinstance(v, bool) or not isinstance(v, int):
            return _err("'ctx_size' must be an integer")
        cleaned["ctx_size"] = max(512, min(native_ctx, int(v)))

    if "n_gpu_layers" in raw_cfg and raw_cfg["n_gpu_layers"] is not None:
        v = raw_cfg["n_gpu_layers"]
        if isinstance(v, bool) or not isinstance(v, int):
            return _err("'n_gpu_layers' must be an integer")
        cleaned["n_gpu_layers"] = max(0, min(total_layers, int(v)))

    for kv_field in ("kv_cache_k", "kv_cache_v"):
        if kv_field in raw_cfg and raw_cfg[kv_field] is not None:
            v = raw_cfg[kv_field]
            if (
                not isinstance(v, str)
                or v.strip().lower() not in _ALLOWED_LOAD_CONFIG_KV_DTYPES
            ):
                return _err(
                    f"Unsupported {kv_field} '{v}'; must be one of {_ALLOWED_LOAD_CONFIG_KV_DTYPES}"
                )
            cleaned[kv_field] = v.strip().lower()

    for bool_field in ("flash_attention", "offload_kv_cache_to_gpu", "auto_evict"):
        if bool_field in raw_cfg and raw_cfg[bool_field] is not None:
            if not isinstance(raw_cfg[bool_field], bool):
                return _err(f"'{bool_field}' must be a boolean")
            cleaned[bool_field] = raw_cfg[bool_field]

    if "idle_ttl_minutes" in raw_cfg and raw_cfg["idle_ttl_minutes"] is not None:
        v = raw_cfg["idle_ttl_minutes"]
        if (
            isinstance(v, bool)
            or not isinstance(v, int)
            or v < 0
            or v > _MAX_LOAD_CONFIG_IDLE_TTL_MINUTES
        ):
            return _err(
                f"'idle_ttl_minutes' must be an integer between 0 and {_MAX_LOAD_CONFIG_IDLE_TTL_MINUTES}"
            )
        cleaned["idle_ttl_minutes"] = int(v)

    if "draft_model" in raw_cfg and raw_cfg["draft_model"] is not None:
        v = raw_cfg["draft_model"]
        if not isinstance(v, str):
            return _err("'draft_model' must be a string or null")
        clean_draft = v.strip()
        if clean_draft and clean_draft.lower() not in ("none", "off"):
            ok_draft, err_draft, d_path, d_size, d_label = (
                _resolve_and_validate_draft_model(model_name, gguf_path, clean_draft)
            )
            if not ok_draft:
                return _err(err_draft)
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
            return _err(
                f"'draft_max_tokens' must be an integer between {_MIN_DRAFT_MAX_TOKENS} and {_MAX_DRAFT_MAX_TOKENS}"
            )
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
            return _err("'draft_p_min' must be a number between 0.0 and 1.0")
        if draft_name_eff is not None:
            cleaned["draft_p_min"] = round(float(v), 4)

    return (
        None,
        cleaned,
        draft_name_eff,
        draft_path_eff,
        draft_size_eff,
        draft_compat_label,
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
        (
            err_resp,
            cleaned,
            draft_name_eff,
            draft_path_eff,
            draft_size_eff,
            draft_compat_label,
        ) = _validate_and_clean_model_load_overrides(
            body, model_name, gguf_path, native_ctx, total_layers
        )
        if err_resp is not None:
            return err_resp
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
