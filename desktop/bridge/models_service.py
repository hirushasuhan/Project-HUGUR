# ruff: noqa: E402, F401
"""Models domain service facade (acyclic re-exports + local RAG embedding wrappers)."""

from __future__ import annotations

import shutil
import sys
import tempfile
from collections.abc import Iterable
from typing import Any

sys.dont_write_bytecode = True

from .inference_params import _is_gguf_sidecar_model
from .local_inference import (
    _execute_local_ollama_embeddings,
    _preflight_local_ollama_embeddings,
)
from .logging_store import _log
from .models_catalog import (
    _HF_MAX_API_BYTES,
    _HF_REPO_ID_RE,
    DEFAULT_RECOMMENDED_MODELS,
    DEFAULT_REMOTE_CATALOG_URL,
    MAX_REMOTE_CATALOG_BYTES,
    REMOTE_CATALOG_TIMEOUT_SECS,
    _build_default_recommended_models,
    _build_hf_headers,
    _hf_api_get_json,
    _infer_catalog_category,
    _parse_size_gb,
    _validate_and_normalize_catalog_item,
    fetch_remote_recommended_catalog,
    get_recommended_catalog_path,
    list_huggingface_gguf_files,
    load_recommended_catalog,
    refresh_recommended_catalog,
    refresh_recommended_catalog_with_status,
    search_huggingface_gguf_models,
    set_installed_image_model,
)
from .models_config import (
    _ALLOWED_HW_RESOURCE_PROFILES,
    _DESKTOP_CONFIG_LOCK,
    _EMBEDDING_MODEL_TOKENS,
    _HARDWARE_CACHE_TTL,
    _MEMORY_ENABLED,
    _MEMORY_ENABLED_LOCK,
    INSTALLED_IMAGE_MODELS_PATH,
    MAX_GGUF_FOLDER_SCAN,
    RAG_CHUNK_SIZE_MAX,
    RAG_CHUNK_SIZE_MIN,
    RAG_SEARCH_MODES,
    RAG_SETTINGS_DEFAULTS,
    RAG_TOP_K_MAX,
    RAG_TOP_K_MIN,
    SKILLS_CATALOG,
    _get_installed_image_models_path,
    _get_saved_hw_resource_profile,
    _has_symlink_or_reparse_component,
    _has_valid_cli_manifest,
    _invalidate_deep_hardware_snapshot_cache,
    _is_allowed_existing_model_storage_root,
    _is_ephemeral_temp_path,
    _is_truthy_query_flag,
    _is_valid_storage_dir,
    _load_desktop_config,
    _lookup_saved_model_load_override,
    _model_names_match,
    _normalize_fit_badge,
    _pai_state_dir,
    _parse_strict_int,
    _persist_privacy_preferences,
    _resolve_hw_resource_profile,
    _save_desktop_config,
    _sync_privacy_skills_catalog,
    _validate_external_gguf_path,
    _validate_safe_cli_dir,
    create_physical_model_folder,
    ensure_hugur_cli_on_path,
    ensure_win32_user_path_dir,
    get_current_project_path,
    get_disk_free_for_path,
    get_external_gguf_roots,
    get_installed_image_models,
    get_known_storage_roots,
    get_mcp_config_path,
    get_model_storage_path,
    get_pai_config_path,
    get_project_codebase_context,
    get_projects_config_path,
    get_rag_char_budget,
    get_rag_settings,
    init_desktop_privacy_state,
    is_memory_enabled,
    load_plugins_list,
    load_projects_data,
    save_projects_data,
    save_rag_settings,
    set_memory_enabled,
    validate_rag_settings,
)
from .models_load_config import (
    _ALLOWED_LOAD_CONFIG_KV_DTYPES,
    _DEFAULT_DRAFT_MAX_TOKENS,
    _DEFAULT_DRAFT_P_MIN,
    _MAX_DRAFT_MAX_TOKENS,
    _MAX_LOAD_CONFIG_IDLE_TTL_MINUTES,
    _MIN_DRAFT_MAX_TOKENS,
    _build_effective_load_config_response,
    _handle_get_model_load_config,
    _handle_post_model_load_config,
    _list_compatible_draft_candidates,
    _resolve_and_validate_draft_model,
    _validate_draft_model_name,
)
from .models_ollama import (
    _CURRENT_ACTIVE_MODEL,
    _CURRENT_ACTIVE_OLLAMA_PATH,
    _LOADING_MODEL_GENERATION,
    _LOADING_MODEL_NAME,
    _LOADING_MODEL_RUNTIME,
    _LOADING_MODEL_STARTED_AT,
    _LOADING_MODEL_TTL_SEC,
    _LOCAL_MODELS_CACHE,
    _LOCAL_MODELS_CACHE_LOCK,
    _LOCAL_MODELS_CACHE_TS,
    _LOCAL_MODELS_CACHE_TTL,
    _LOCAL_MODELS_GENERATION,
    _LOCAL_MODELS_INFLIGHT,
    _LOCAL_MODELS_NEGATIVE_TTL,
    _MODEL_PRELOAD_LOCK,
    _OLLAMA_BOOT_LOCK,
    _OLLAMA_BOOT_THREAD,
    _OLLAMA_PROBE_CACHE_LOCK,
    _OLLAMA_PROBE_CACHE_TS,
    _OLLAMA_PROBE_CACHE_VALUE,
    _OLLAMA_PROBE_GENERATION,
    _OLLAMA_PROBE_INFLIGHT,
    _OLLAMA_PROBE_STALE_MAX_SEC,
    _OLLAMA_PROBE_TTL_SEC,
    _PENDING_PRELOAD_REQUEST,
    _PRELOAD_ERROR_STATE,
    _PRELOAD_WORKER_ACTIVE,
    _PRELOAD_WORKER_THREAD,
    _VALID_PRELOAD_ERROR_CODES,
    _VIRTUAL_MODEL_PRESETS,
    _build_memory_status_payload_dict,
    _build_preload_recovery_actions,
    _check_ollama_online,
    _classify_preload_error,
    _clear_loading_model,
    _clear_preload_error,
    _compute_memory_event_key,
    _get_loading_model,
    _get_local_rag_embedding_model_name,
    _get_ollama_health_state,
    _get_ollama_service_manager,
    _get_preload_error,
    _materialize_local_models,
    _preload_coordinator_loop,
    _preload_local_model_worker,
    _publish_memory_status_event,
    _record_preload_error,
    _reset_ollama_probe_cache,
    _resolve_gguf_model_metadata,
    _resolve_local_model_runtime,
    _sanitize_preload_error_message,
    _scan_installed_local_models,
    _schedule_ollama_probe_refresh,
    _spawn_ollama_daemon,
    _start_async_model_preload,
    _trigger_ollama_background_boot,
    detect_local_embedding_model,
    ensure_ollama_server,
    get_all_installed_local_models,
    get_current_model,
    get_last_ollama_status_message,
    get_local_rag_embedding_status,
    invalidate_local_models_cache,
    is_ollama_running,
    is_vision_model_installed,
    set_current_model,
)
from .models_storage import (
    _GGUF_ROOT_SCAN_CACHE,
    _GGUF_ROOT_SCAN_CACHE_LOCK,
    _GGUF_ROOT_SCAN_CACHE_MAX,
    _GGUF_ROOT_SCAN_CACHE_TTL,
    _inspect_and_enrich_gguf_file,
    _invalidate_gguf_root_scan_cache,
    _is_safe_delete_target,
    _is_safe_relative_entry,
    _persist_external_gguf_root,
    _sanitize_ollama_model_tag,
    _validate_delete_model_name,
    _validate_gguf_path_safety,
    delete_local_model,
    import_external_gguf_path,
    import_local_gguf_models,
    inspect_local_gguf_target,
    list_external_gguf_roots_info,
    migrate_external_gguf_roots_to_indexer,
    register_gguf_in_ollama,
    save_external_gguf_roots,
    set_model_storage_path,
    unlink_external_gguf_root,
)
from .models_vision import (
    _CLOUD_VISION_MODEL_PATTERNS,
    _IMAGE_GEN_MODEL_TOKENS,
    _LOCAL_VISION_MODEL_PATTERNS,
    _OLLAMA_VISION_CACHE,
    _OLLAMA_VISION_CACHE_LOCK,
    _OLLAMA_VISION_CACHE_TTL,
    _OLLAMA_VISION_CAP_CACHE,
    _OLLAMA_VISION_GENERATION,
    _OLLAMA_VISION_INFLIGHT,
    _OLLAMA_VISION_NEGATIVE_TTL,
    _OLLAMA_VISION_PROBE_MAX_WORKERS,
    _get_cached_ollama_vision_unlocked,
    _has_cloud_vision_model_available,
    _invalidate_ollama_vision_cache,
    _is_image_gen_model_name,
    _is_ollama_owned_local_model,
    _parse_ollama_show_vision_capability,
    _prefetch_ollama_vision_capabilities,
    _probe_ollama_model_vision,
    is_model_vision_capable,
    model_supports_vision,
)
from .singletons import (
    _get_active_sidecar_manager,
    _gguf_indexer,
    _plugin_mgr,
    _sidecar_mgr,
)
from .state import runtime_state


def _prepare_local_rag_batch_embed_fn(
    model_name: str | None = None,
) -> Any | None:
    """Hoist embedding model discovery and Ollama preflight once per indexed document."""
    emb_model = (model_name or "").strip() or detect_local_embedding_model()
    if not emb_model:
        return None
    active_sc = _get_active_sidecar_manager()
    if _is_gguf_sidecar_model(emb_model, active_sc):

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

    ok_pre, _ = _preflight_local_ollama_embeddings(emb_model, active_sc)
    if not ok_pre:
        return None

    def _embed_ollama_batch(
        batch_texts: list[str],
    ) -> tuple[list[list[float]] | None, str]:
        if not batch_texts:
            return None, ""
        ok, res = _execute_local_ollama_embeddings(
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
    if not texts:
        return None, ""
    emb_model = (model_name or "").strip() or detect_local_embedding_model()
    if not emb_model:
        return None, ""
    ok, res = _execute_local_ollama_embeddings(emb_model, texts, timeout=60.0)
    if ok and isinstance(res, dict) and isinstance(res.get("embeddings"), list):
        return res["embeddings"], emb_model
    return None, ""


_compute_local_rag_embeddings.prepare_batch = _prepare_local_rag_batch_embed_fn  # type: ignore[attr-defined]
_compute_local_rag_embeddings.get_model_name = _get_local_rag_embedding_model_name  # type: ignore[attr-defined]
