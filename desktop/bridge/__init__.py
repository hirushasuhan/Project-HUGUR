"""HUGUR Desktop Loopback API Bridge Package.

Decomposes the HUGUR Studio loopback backend into domain-focused Python modules
with a centralized declarative ``RouteRegistry``, a shared ``BridgeRuntimeState``
container, explicit static imports, and lazy non-boot module loading.

Only boot-critical modules load during package import. Non-boot domain modules
and route namespaces load lazily on first attribute access or matching HTTP
request, keeping cold startup fast while preserving ``sys.dont_write_bytecode = True``
so Ed25519-signed release slots remain free of unlisted ``__pycache__`` files.
"""

from __future__ import annotations

import importlib
import sys
import threading
import weakref
from types import ModuleType
from typing import Any

# Signed release slot invariant: never emit .pyc files under desktop/bridge/.
sys.dont_write_bytecode = True

from . import (  # noqa: E402
    auth,
    handler,
    lazy,
    logging_store,
    router,
    routes,
    server,
    state,
)
from .state import (  # noqa: E402
    RUNTIME_STATE_ATTR_MAP,
    BridgeRuntimeState,
    runtime_state,
)

# Boot-critical domain modules loaded eagerly at startup.
BOOT_MODULES: tuple[ModuleType, ...] = (
    state,
    logging_store,
    lazy,
    auth,
    router,
    routes,
    handler,
    server,
)

_BOOT_MODULE_NAMES: tuple[str, ...] = (
    "state",
    "logging_store",
    "lazy",
    "auth",
    "router",
    "routes",
    "handler",
    "server",
)

# Non-boot domain modules loaded lazily on first symbol access or route dispatch.
_LAZY_MODULE_NAMES: tuple[str, ...] = (
    "title_utils",
    "static_cache",
    "inference_params",
    "release_helpers",
    "singletons",
    "models_config",
    "models_vision",
    "models_ollama",
    "models_catalog",
    "models_storage",
    "models_load_config",
    "models_service",
    "presets",
    "prompts",
    "local_inference",
    "local_inference_chat",
    "system_hardware",
    "system_media",
    "system_titles",
    "system_cowork",
    "system_service",
    "events",
    "chat_jobs_sessions",
    "chat_jobs",
    "chat_pipeline_prep",
    "chat_pipeline_context",
    "chat_pipeline_exec",
    "chat_pipeline_post",
    "chat_pipeline",
    "updater",
    "openai_local_translators",
    "openai_local_chat",
    "openai_local_responses",
    "openai_local_anthropic",
    "openai_local",
)

_CONTROLLER_MODULE_NAMES: tuple[str, ...] = (
    "chat",
    "diagnostics",
    "mcp_probe",
    "projects",
    "sessions",
    "skills_runtime",
    "team",
    "team_para",
    "tools",
)

# Static map from lazy domain module -> exported symbol names (PEP 562 dispatch).
_LAZY_MODULE_EXPORTS: dict[str, tuple[str, ...]] = {
    "models_service": (
        "DEFAULT_RECOMMENDED_MODELS",
        "DEFAULT_REMOTE_CATALOG_URL",
        "INSTALLED_IMAGE_MODELS_PATH",
        "Iterable",
        "MAX_GGUF_FOLDER_SCAN",
        "MAX_REMOTE_CATALOG_BYTES",
        "REMOTE_CATALOG_TIMEOUT_SECS",
        "SKILLS_CATALOG",
        "_ALLOWED_HW_RESOURCE_PROFILES",
        "_ALLOWED_LOAD_CONFIG_KV_DTYPES",
        "_CLOUD_VISION_MODEL_PATTERNS",
        "_CURRENT_ACTIVE_MODEL",
        "_CURRENT_ACTIVE_OLLAMA_PATH",
        "_DESKTOP_CONFIG_LOCK",
        "_EMBEDDING_MODEL_TOKENS",
        "_GGUF_ROOT_SCAN_CACHE",
        "_GGUF_ROOT_SCAN_CACHE_LOCK",
        "_GGUF_ROOT_SCAN_CACHE_MAX",
        "_GGUF_ROOT_SCAN_CACHE_TTL",
        "_HARDWARE_CACHE_TTL",
        "_HF_MAX_API_BYTES",
        "_HF_REPO_ID_RE",
        "_IMAGE_GEN_MODEL_TOKENS",
        "_LOADING_MODEL_GENERATION",
        "_LOADING_MODEL_NAME",
        "_LOADING_MODEL_RUNTIME",
        "_LOADING_MODEL_STARTED_AT",
        "_LOADING_MODEL_TTL_SEC",
        "_LOCAL_MODELS_CACHE",
        "_LOCAL_MODELS_CACHE_LOCK",
        "_LOCAL_MODELS_CACHE_TS",
        "_LOCAL_MODELS_CACHE_TTL",
        "_LOCAL_MODELS_GENERATION",
        "_LOCAL_MODELS_INFLIGHT",
        "_LOCAL_MODELS_NEGATIVE_TTL",
        "_LOCAL_VISION_MODEL_PATTERNS",
        "_MAX_LOAD_CONFIG_IDLE_TTL_MINUTES",
        "_MEMORY_ENABLED",
        "_MEMORY_ENABLED_LOCK",
        "_MODEL_PRELOAD_LOCK",
        "_OLLAMA_BOOT_LOCK",
        "_OLLAMA_BOOT_THREAD",
        "_OLLAMA_PROBE_CACHE_LOCK",
        "_OLLAMA_PROBE_CACHE_TS",
        "_OLLAMA_PROBE_CACHE_VALUE",
        "_OLLAMA_PROBE_GENERATION",
        "_OLLAMA_PROBE_INFLIGHT",
        "_OLLAMA_PROBE_STALE_MAX_SEC",
        "_OLLAMA_PROBE_TTL_SEC",
        "_OLLAMA_VISION_CACHE",
        "_OLLAMA_VISION_CACHE_LOCK",
        "_OLLAMA_VISION_CACHE_TTL",
        "_OLLAMA_VISION_CAP_CACHE",
        "_OLLAMA_VISION_GENERATION",
        "_OLLAMA_VISION_INFLIGHT",
        "_OLLAMA_VISION_NEGATIVE_TTL",
        "_OLLAMA_VISION_PROBE_MAX_WORKERS",
        "_PENDING_PRELOAD_REQUEST",
        "_PRELOAD_ERROR_STATE",
        "_PRELOAD_WORKER_ACTIVE",
        "_PRELOAD_WORKER_THREAD",
        "_VALID_PRELOAD_ERROR_CODES",
        "_VIRTUAL_MODEL_PRESETS",
        "_build_default_recommended_models",
        "_build_effective_load_config_response",
        "_build_hf_headers",
        "_build_memory_status_payload_dict",
        "_build_preload_recovery_actions",
        "_check_ollama_online",
        "_classify_preload_error",
        "_clear_loading_model",
        "_clear_preload_error",
        "_compute_local_rag_embeddings",
        "_compute_memory_event_key",
        "_get_active_sidecar_manager",
        "_get_cached_ollama_vision_unlocked",
        "_get_installed_image_models_path",
        "_get_loading_model",
        "_get_local_rag_embedding_model_name",
        "_get_ollama_health_state",
        "_get_ollama_service_manager",
        "_get_preload_error",
        "_get_saved_hw_resource_profile",
        "_handle_get_model_load_config",
        "_handle_post_model_load_config",
        "_has_cloud_vision_model_available",
        "_has_symlink_or_reparse_component",
        "_has_valid_cli_manifest",
        "_hf_api_get_json",
        "_infer_catalog_category",
        "_inspect_and_enrich_gguf_file",
        "_invalidate_deep_hardware_snapshot_cache",
        "_invalidate_gguf_root_scan_cache",
        "_invalidate_ollama_vision_cache",
        "_is_allowed_existing_model_storage_root",
        "_is_ephemeral_temp_path",
        "_is_image_gen_model_name",
        "_is_ollama_owned_local_model",
        "_is_safe_delete_target",
        "_is_safe_relative_entry",
        "_is_truthy_query_flag",
        "_is_valid_storage_dir",
        "_load_desktop_config",
        "_lookup_saved_model_load_override",
        "_materialize_local_models",
        "_model_names_match",
        "_normalize_fit_badge",
        "_pai_state_dir",
        "_parse_ollama_show_vision_capability",
        "_parse_size_gb",
        "_persist_external_gguf_root",
        "_persist_privacy_preferences",
        "_prefetch_ollama_vision_capabilities",
        "_preload_coordinator_loop",
        "_preload_local_model_worker",
        "_prepare_local_rag_batch_embed_fn",
        "_probe_ollama_model_vision",
        "_publish_memory_status_event",
        "_record_preload_error",
        "_reset_ollama_probe_cache",
        "_resolve_gguf_model_metadata",
        "_resolve_hw_resource_profile",
        "_resolve_local_model_runtime",
        "_sanitize_ollama_model_tag",
        "_sanitize_preload_error_message",
        "_save_desktop_config",
        "_scan_installed_local_models",
        "_schedule_ollama_probe_refresh",
        "_spawn_ollama_daemon",
        "_start_async_model_preload",
        "_sync_privacy_skills_catalog",
        "_trigger_ollama_background_boot",
        "_validate_and_normalize_catalog_item",
        "_validate_delete_model_name",
        "_validate_external_gguf_path",
        "_validate_gguf_path_safety",
        "_validate_safe_cli_dir",
        "create_physical_model_folder",
        "delete_local_model",
        "detect_local_embedding_model",
        "ensure_hugur_cli_on_path",
        "ensure_ollama_server",
        "ensure_win32_user_path_dir",
        "fetch_remote_recommended_catalog",
        "get_all_installed_local_models",
        "get_current_model",
        "get_current_project_path",
        "get_disk_free_for_path",
        "get_external_gguf_roots",
        "get_installed_image_models",
        "get_known_storage_roots",
        "get_last_ollama_status_message",
        "get_local_rag_embedding_status",
        "get_mcp_config_path",
        "get_model_storage_path",
        "get_pai_config_path",
        "get_project_codebase_context",
        "get_projects_config_path",
        "get_rag_char_budget",
        "get_recommended_catalog_path",
        "import_external_gguf_path",
        "import_local_gguf_models",
        "init_desktop_privacy_state",
        "inspect_local_gguf_target",
        "invalidate_local_models_cache",
        "is_memory_enabled",
        "is_model_vision_capable",
        "is_ollama_running",
        "is_vision_model_installed",
        "list_external_gguf_roots_info",
        "list_huggingface_gguf_files",
        "load_plugins_list",
        "load_projects_data",
        "load_recommended_catalog",
        "migrate_external_gguf_roots_to_indexer",
        "model_supports_vision",
        "refresh_recommended_catalog",
        "refresh_recommended_catalog_with_status",
        "register_gguf_in_ollama",
        "save_external_gguf_roots",
        "save_projects_data",
        "search_huggingface_gguf_models",
        "set_current_model",
        "set_installed_image_model",
        "set_memory_enabled",
        "set_model_storage_path",
        "shutil",
        "tempfile",
        "unlink_external_gguf_root",
    ),
    "presets": (
        "AssistantPresetStore",
        "TYPE_CHECKING",
        "_DynamicGGUFIndexerProxy",
        "_PRESET_SEED_DONE",
        "_PRESET_SEED_LOCK",
        "_STATIC_PREVIEW_LOCK",
        "_STATIC_PREVIEW_SERVERS",
        "_SUPERVISOR_CANCEL_EVENTS",
        "_SUPERVISOR_MAX_LINE_CHARS",
        "_SUPERVISOR_MAX_LOG_LINES",
        "_SUPERVISOR_MAX_RUNS",
        "_SUPERVISOR_RUNS",
        "_SUPERVISOR_RUNS_LOCK",
        "_TEAM_CANCEL_EVENTS",
        "_TEAM_RUNS",
        "_TEAM_RUNS_LOCK",
        "_append_supervisor_log",
        "_assistant_preset_store",
        "_backlog_ticket_board",
        "_chat_abort_event",
        "_council_runner",
        "_ensure_agency_presets_seeded_once",
        "_gguf_indexer",
        "_hub_download_mgr",
        "_mcp_hub",
        "_mcp_vault",
        "_office_control",
        "_plugin_mgr",
        "_prune_supervisor_runs_locked",
        "_remove_office_agent",
        "_resolve_model_storage_root",
        "_sidecar_mgr",
        "_skill_learner",
        "_snapshot_supervisor_run",
        "_stylometry_analyzer",
        "_sync_chat_abort_event",
    ),
    "prompts": (
        "PromptTemplateStore",
        "_PROMPT_TEMPLATE_CMD_RE",
        "_PROMPT_TEMPLATE_MAX_CONTENT_CHARS",
        "_PROMPT_TEMPLATE_MAX_IMPORT_ITEMS",
        "_PROMPT_TEMPLATE_MAX_PER_SCOPE",
        "_get_local_prompt_user_name",
        "_prompt_template_store",
        "get_plugins_config_path",
        "load_mcp_servers",
        "normalize_prompt_command",
        "save_mcp_servers",
    ),
    "system_service": (
        "OrderedDict",
        "SimpleHTTPRequestHandler",
        "_AUDIO_MIME_TO_EXT",
        "_BRIDGE_MAX_XLSX_SHEETS",
        "_DEFAULT_OPEN_NATIVE_FOLDER_DIALOG",
        "_EXCLUDED_FIRST_MODEL_CATEGORIES",
        "_FASTER_WHISPER_LOCK",
        "_FASTER_WHISPER_MODELS",
        "_FIRST_MODEL_PRIORITY",
        "_IMAGE_ACTION_VERB_RE",
        "_IMAGE_ADVISORY_RE",
        "_IMAGE_NON_VISUAL_EXCLUSION_RE",
        "_IMAGE_VISUAL_NOUN_RE",
        "_MAX_AUDIO_DECODED_BYTES",
        "_MAX_TTS_TEXT_CHARS",
        "_OFFICE_DELIVERABLE_KEYS",
        "_OFFICE_DELTA_SCALAR_KEYS",
        "_SSE_BG_KEEPALIVE_SEC",
        "_SSE_FG_KEEPALIVE_SEC",
        "_SSE_PERIODIC_REFRESH_SEC",
        "_SSE_WAIT_SLICE_SEC",
        "_STATIC_COMPRESSIBLE_MEDIA_TYPES",
        "_STATIC_GZIP_CACHE",
        "_STATIC_GZIP_CACHE_LOCK",
        "_STATIC_GZIP_CACHE_MAX_BYTES",
        "_STATIC_GZIP_CACHE_MAX_ENTRIES",
        "_STATIC_GZIP_CACHE_MAX_ENTRY_BYTES",
        "_STATIC_IMMUTABLE_CACHE_CONTROL",
        "_TITLE_BOILERPLATE_LINE_RE",
        "_TITLE_ERROR_LINE_RE",
        "_TITLE_GENERATION_TIMEOUT_S",
        "_TITLE_MAX_LEN",
        "_TITLE_PLACEHOLDER_TITLES",
        "_TITLE_PREFIX_RE",
        "_TITLE_PROMPT_MSG_MAX_CHARS",
        "_VALID_STT_MODEL_SIZES",
        "_ZERO_KEY_PREFLIGHT_ORDER",
        "_accepts_gzip",
        "_build_desktop_model_callbacks",
        "_build_heuristic_chat_title",
        "_build_idle_office_state",
        "_build_title_generation_prompt",
        "_build_update_verification_snapshot",
        "_call_cloud_chat_with_fallback",
        "_can_route_model_via_cloud",
        "_canonical_office_json",
        "_clamp_title_words",
        "_collect_zero_key_chat_providers",
        "_default_update_verification",
        "_detect_local_audio_capabilities",
        "_estimate_image_tokens",
        "_estimate_text_tokens",
        "_etag_matches",
        "_extract_image_dimensions",
        "_extract_llm_image_action_json",
        "_extract_natural_image_prompt",
        "_extract_vram_mb_from_hw",
        "_generate_chat_title_with_llm",
        "_get_cached_gzip_bytes",
        "_get_enriched_mcp_servers",
        "_get_ollama_install_info",
        "_get_or_compile_windows_folder_picker",
        "_get_resident_local_model_name",
        "_get_vault_storage_metadata",
        "_get_zero_key_cloud_recommendation",
        "_looks_like_image_generation_request",
        "_module_available",
        "_open_native_folder_dialog_result",
        "_parse_model_size_bytes",
        "_record_resolved_hitl",
        "_resolve_static_preview_entry",
        "_resolve_title_generation_model",
        "_run_cowork_background_loop",
        "_run_cowork_step_llm",
        "_sanitize_bounded_int",
        "_sanitize_generated_title",
        "_start_or_reuse_static_preview",
        "_store_pending_hitl",
        "_store_team_run_snapshot",
        "_strip_chat_completions_suffix",
        "_strip_markdown_for_speech",
        "_synthesize_local_speech",
        "_transcribe_local_audio",
        "_truncate_title_context_message",
        "copy",
        "detect_system_hardware",
        "get_system_capabilities",
        "get_system_hardware_info",
        "get_system_preflight",
        "gzip",
        "math",
        "open_native_file_dialog",
        "open_native_folder_dialog",
        "parse_uploaded_file_content",
        "partial",
        "select_recommended_first_model",
        "subprocess",
    ),
    "events": (
        "BridgeEventBus",
        "RuntimeTelemetryBroadcaster",
        "_CHAT_SSE_LOCK",
        "_DEEP_HW_SNAPSHOT_COORDINATOR",
        "_DeepHardwareSnapshotCoordinator",
        "_GRAPH_BRIDGE_CACHE",
        "_GRAPH_BRIDGE_LOCK",
        "_HUB_QUEUE_SSE_LOCK",
        "_MAX_CHAT_SSE_CLIENTS",
        "_MAX_HUB_QUEUE_SSE_CLIENTS",
        "_MAX_RUNTIME_SSE_CLIENTS",
        "_MAX_STATUS_SSE_CLIENTS",
        "_MODEL_SWITCH_SEQ",
        "_MODEL_SWITCH_SEQ_LOCK",
        "_RUNTIME_SSE_LOCK",
        "_RUNTIME_SSE_WAIT_SLICE_SEC",
        "_bridge_event_bus",
        "_extract_cowork_str",
        "_extract_cowork_str_list",
        "_flush_graph_bridge_cache_on_shutdown",
        "_get_shared_deep_hardware_snapshot",
        "_is_cloud_or_auto_model_name",
        "_is_socket_closed",
        "_publish_cowork_event",
        "_runtime_lifecycle_mgr",
        "_runtime_telemetry_broadcaster",
        "_shutdown_runtime_telemetry_resources",
        "_trigger_local_model_load_lifecycle",
        "_validate_model_name_param",
        "_wake_runtime_lifecycle_waiters",
        "atexit",
        "deque",
        "errno",
    ),
    "chat_jobs": (
        "ChatJobManager",
        "_CachedSessionEntry",
        "_agent_executor",
        "_chat_job_manager",
    ),
    "chat_pipeline": (
        "GITHUB_REPO_NAME",
        "GITHUB_REPO_OWNER",
        "PAI_CURRENT_VERSION",
        "VALID_CONTEXT_OVERFLOW_POLICIES",
        "VALID_REASONING_EFFORT_LEVELS",
        "_DATA_IMAGE_BASE64_RE",
        "_FOLLOWUP_DEFAULT_TIMEOUT_SEC",
        "_FOLLOWUP_MAX_ASSISTANT_CHARS",
        "_FOLLOWUP_MAX_ITEM_CHARS",
        "_FOLLOWUP_MAX_SUGGESTIONS",
        "_FOLLOWUP_MAX_TIMEOUT_SEC",
        "_FOLLOWUP_MAX_USER_CHARS",
        "_FOLLOWUP_MIN_ITEM_CHARS",
        "_FOLLOWUP_MIN_SUGGESTIONS",
        "_FOLLOWUP_MIN_TIMEOUT_SEC",
        "_FOLLOWUP_RESPONSE_FORMAT",
        "_FOLLOWUP_SYSTEM_PROMPT",
        "_MAX_UPDATE_ZIP_BYTES",
        "_OPENAI_BEARER_SECRET_RE",
        "_OPENAI_DATA_URI_BASE64_RE",
        "_OPENAI_DEFAULT_PORT",
        "_OPENAI_HTTP_STATUS_TEXT",
        "_OPENAI_HUGUR_KEY_RE",
        "_OPENAI_LARGE_BASE64_RE",
        "_OPENAI_LOG_BUFFER_MAX",
        "_OPENAI_PAYLOAD_CACHE_MAX",
        "_OPENAI_PAYLOAD_MAX_BYTES",
        "_OPENAI_SENSITIVE_FIELD_KEYS",
        "_ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY",
        "_STRICT_SEMVER_RE",
        "_TRUSTED_UPDATE_RELEASE_HOSTS",
        "_apu",
        "_apu_find_trust_root",
        "_apu_get_pai_install_dir",
        "_apu_is_valid_semver",
        "_apu_read_legacy_version",
        "_apu_resolve_active_release_dir",
        "_apu_validate_zip_safety",
        "_build_provider_reasoning_params",
        "_defang_release_text",
        "_estimate_local_model_vram_gb",
        "_execute_local_ollama_chat",
        "_execute_local_ollama_embeddings",
        "_execute_local_ollama_query",
        "_execute_local_with_failover",
        "_extract_and_validate_base64_image",
        "_extract_compare_telemetry",
        "_extract_update_zip_bounded",
        "_generate_chat_followups",
        "_generate_local_openai_api_key",
        "_is_ephemeral_request",
        "_is_gguf_sidecar_model",
        "_is_headroom_or_sidecar_failure",
        "_is_ollama_bool_only_think_error",
        "_is_posix_parent_alive",
        "_is_unsupported_reasoning_param_error",
        "_is_version_newer",
        "_load_apply_pending_update",
        "_map_openai_response_format_to_ollama",
        "_mask_local_openai_api_key",
        "_normalize_inference_telemetry",
        "_normalize_openai_tool_calls",
        "_parse_followup_suggestions",
        "_parse_inference_params",
        "_parse_semver_tuple",
        "_persist_chat_turn_and_enrich",
        "_preflight_local_ollama_embeddings",
        "_prepare_openai_chat_messages",
        "_rank_local_fallback_candidates",
        "_redact_openai_request_headers",
        "_resolve_active_release_dir_from_pointer",
        "_resolve_followup_model",
        "_resolve_install_root_for_releases",
        "_safe_nonneg_int",
        "_safe_pos_float",
        "_sanitize_context_overflow_policy",
        "_sanitize_min_p",
        "_sanitize_reasoning_effort",
        "_sanitize_repeat_penalty",
        "_sanitize_seed",
        "_sanitize_stop_sequences",
        "_sanitize_temperature",
        "_sanitize_top_k",
        "_sanitize_top_p",
        "_scrub_openai_secrets_in_text",
        "_semver_sort_key",
        "_should_queue_local_compare_models",
        "_start_parent_watchdog",
        "_strip_followup_item",
        "_strip_v_prefix",
        "_validate_strict_semver",
        "get_pai_version",
        "run_local_model_fusion",
    ),
    "updater": (
        "PAIUpdateManager",
        "_PinnedReleaseRedirectHandler",
        "_is_simulated_update_allowed",
        "_resolve_ui_dir",
        "_update_manager",
    ),
    "openai_local": (
        "OpenAILocalHandler",
        "OpenAILocalServer",
        "_LoopbackOpenAIHTTPServer",
        "_OPENAI_LOOPBACK_HOSTS",
        "_extract_anthropic_base64_image",
        "_find_free_loopback_port",
        "_format_openai_messages_to_prompt",
        "_is_anthropic_messages_path",
        "_is_loopback_origin",
        "_is_valid_openai_host",
        "_is_valid_openai_origin",
        "_map_finish_reason_to_anthropic",
        "_openai_local_server",
        "_parse_http_origin",
        "_prepare_anthropic_messages",
        "_sanitize_and_bound_openai_payload",
        "_sanitize_openai_payload_value",
        "_translate_anthropic_tool_choice",
        "_translate_anthropic_tools",
    ),
}

_SYMBOL_TO_MODULE: dict[str, str] = {}
for _mod_key, _sym_list in _LAZY_MODULE_EXPORTS.items():
    for _sym_item in _sym_list:
        if _sym_item in RUNTIME_STATE_ATTR_MAP:
            continue
        if _sym_item not in _SYMBOL_TO_MODULE:
            _SYMBOL_TO_MODULE[_sym_item] = _mod_key

_MISSING = object()
_LOAD_LOCK = threading.RLock()
_LOADED_MODULES: dict[str, ModuleType] = {
    "state": state,
    "logging_store": logging_store,
    "lazy": lazy,
    "auth": auth,
    "router": router,
    "routes": routes,
    "handler": handler,
    "server": server,
}
_LOADED_ROUTE_MODULES: dict[str, ModuleType] = {}
_PATCHED_ATTRS: dict[str, Any] = {}
_DELETED_ATTRS: set[str] = set()
_LAZY_PATCH_ORIGINALS: dict[str, list[tuple[ModuleType, Any]]] = {}
_SUPERSEDED_MODULES: weakref.WeakSet[ModuleType] = weakref.WeakSet()


def _sync_side_effect_imports() -> None:
    """Register any lazy modules imported transitively via explicit imports."""
    prefix = f"{__name__}."
    for lazy_name in _LAZY_MODULE_NAMES:
        side_mod = sys.modules.get(prefix + lazy_name)
        if side_mod is None:
            continue
        prev_mod = _LOADED_MODULES.get(lazy_name)
        if prev_mod is not side_mod:
            if prev_mod is not None:
                _SUPERSEDED_MODULES.add(prev_mod)
            _register_loaded_domain_module(lazy_name, side_mod)
    route_prefix = f"{__name__}.routes."
    for route_name in getattr(routes, "_ROUTE_MODULE_NAMES", ()):
        side_route = sys.modules.get(route_prefix + route_name)
        if side_route is None:
            continue
        prev_route = _LOADED_ROUTE_MODULES.get(route_name)
        if prev_route is not side_route:
            if prev_route is not None:
                _SUPERSEDED_MODULES.add(prev_route)
            _register_loaded_route_module(route_name, side_route)
    ctrl_prefix = f"{__name__}.controllers."
    for ctrl_name in _CONTROLLER_MODULE_NAMES:
        ctrl_key = f"controllers.{ctrl_name}"
        side_ctrl = sys.modules.get(ctrl_prefix + ctrl_name)
        if side_ctrl is None:
            continue
        prev_ctrl = _LOADED_ROUTE_MODULES.get(ctrl_key)
        if prev_ctrl is not side_ctrl:
            if prev_ctrl is not None:
                _SUPERSEDED_MODULES.add(prev_ctrl)
            _register_loaded_route_module(ctrl_key, side_ctrl)


def _iter_loaded_modules() -> list[ModuleType]:
    _sync_side_effect_imports()
    seen: set[int] = set()
    result: list[ModuleType] = []
    for mod in (
        *_LOADED_MODULES.values(),
        *_LOADED_ROUTE_MODULES.values(),
        *list(_SUPERSEDED_MODULES),
    ):
        mod_id = id(mod)
        if mod_id not in seen:
            seen.add(mod_id)
            result.append(mod)
    return result


def _resolve_unpatched_original(
    name: str,
    patched_val: Any,
    originals: list[tuple[ModuleType, Any]],
) -> Any:
    """Recover the true unpatched binding when ``mod`` imported an already-patched symbol."""
    owner_name = _SYMBOL_TO_MODULE.get(name)
    owner_mod = _LOADED_MODULES.get(owner_name) if owner_name else None
    if owner_mod is not None:
        for other_mod, orig_val in originals:
            if other_mod is owner_mod and orig_val is not patched_val:
                return orig_val
    for _, orig_val in originals:
        if orig_val is not patched_val:
            return orig_val
    lazy_original = lazy.__dict__.get(name, _MISSING)
    if lazy_original is not _MISSING and lazy_original is not patched_val:
        return lazy_original
    return _MISSING


def _replay_patches_onto_module(mod: ModuleType) -> None:
    """Replay active patches onto ``mod`` only for symbols already bound in ``mod``."""
    mod_dict = mod.__dict__
    for name, val in _PATCHED_ATTRS.items():
        if name in mod_dict:
            originals = _LAZY_PATCH_ORIGINALS.setdefault(name, [])
            if not any(m is mod for m, _ in originals):
                current_val = mod_dict[name]
                if current_val is val:
                    true_orig = _resolve_unpatched_original(name, val, originals)
                    if true_orig is not _MISSING:
                        originals.append((mod, true_orig))
                else:
                    originals.append((mod, current_val))
            mod_dict[name] = val
    for name in _DELETED_ATTRS:
        mod_dict.pop(name, None)


def _register_loaded_domain_module(mod_name: str, mod: ModuleType) -> None:
    """Record a loaded domain module and replay active test patches without flooding."""
    _LOADED_MODULES[mod_name] = mod
    globals()[mod_name] = mod
    _replay_patches_onto_module(mod)


def _register_loaded_route_module(namespace: str, mod: ModuleType) -> None:
    """Record a loaded route module and replay active test patches without flooding."""
    _LOADED_ROUTE_MODULES[namespace] = mod
    _replay_patches_onto_module(mod)


def load_domain_module(mod_name: str) -> ModuleType:
    """Load a bridge domain module on demand (thread-safe)."""
    loaded = _LOADED_MODULES.get(mod_name)
    if loaded is not None:
        if mod_name not in _LAZY_MODULE_NAMES:
            return loaded
        live_mod = sys.modules.get(f"{__name__}.{mod_name}")
        if live_mod is None or live_mod is loaded:
            return loaded
    with _LOAD_LOCK:
        _sync_side_effect_imports()
        loaded = _LOADED_MODULES.get(mod_name)
        if loaded is not None:
            return loaded
        mod = importlib.import_module(f".{mod_name}", __name__)
        _register_loaded_domain_module(mod_name, mod)
        _sync_side_effect_imports()
        return mod


def ensure_domain_modules(*names: str) -> None:
    """Ensure each named domain module is loaded."""
    for name in names:
        if name not in _LOADED_MODULES and name in _LAZY_MODULE_NAMES:
            load_domain_module(name)


def get_loaded_module(mod_name: str) -> ModuleType | None:
    """Return a bridge domain module if already loaded, else None without importing."""
    _sync_side_effect_imports()
    return _LOADED_MODULES.get(mod_name)


def bind_route_module(namespace: str, mod: ModuleType) -> None:
    """Register a lazily loaded route module and replay active patches."""
    with _LOAD_LOCK:
        _register_loaded_route_module(namespace, mod)
        _sync_side_effect_imports()


def resolve_attr(name: str) -> Any:
    """Resolve a bridge symbol from ``BridgeRuntimeState`` or its owning domain module."""
    state_attr = RUNTIME_STATE_ATTR_MAP.get(name)
    if state_attr is not None:
        return getattr(runtime_state, state_attr)
    if name in _PATCHED_ATTRS:
        return _PATCHED_ATTRS[name]
    if name in _DELETED_ATTRS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "VaultSecurityError":
        return lazy._attachment_vault_mod.VaultSecurityError
    if name == "webbrowser":
        import webbrowser as _webbrowser

        return _webbrowser
    if name in _LAZY_MODULE_NAMES:
        return load_domain_module(name)
    for mod in BOOT_MODULES:
        val = mod.__dict__.get(name, _MISSING)
        if val is not _MISSING:
            return val
    owner = _SYMBOL_TO_MODULE.get(name)
    if owner is not None:
        mod = load_domain_module(owner)
        if name in _PATCHED_ATTRS:
            return _PATCHED_ATTRS[name]
        return getattr(mod, name)
    _sync_side_effect_imports()
    for mod in _LOADED_MODULES.values():
        val = mod.__dict__.get(name, _MISSING)
        if val is not _MISSING:
            return val
    if name == "DOMAIN_MODULES":
        for lazy_name in _LAZY_MODULE_NAMES:
            load_domain_module(lazy_name)
        return tuple(
            _LOADED_MODULES[n] for n in (*_BOOT_MODULE_NAMES, *_LAZY_MODULE_NAMES)
        )
    if name == "ALL_BRIDGE_MODULES":
        domain_mods = resolve_attr("DOMAIN_MODULES")
        return (*domain_mods, *routes.ROUTE_MODULES)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def snapshot_attr_bindings(name: str) -> list[tuple[ModuleType, Any]]:
    """Capture current per-module bindings of ``name`` across loaded bridge modules."""
    with _LOAD_LOCK:
        bindings: list[tuple[ModuleType, Any]] = []
        for mod in _iter_loaded_modules():
            if name in mod.__dict__:
                bindings.append((mod, mod.__dict__[name]))
        return bindings


def restore_attr_bindings(name: str, bindings: list[tuple[ModuleType, Any]]) -> None:
    """Restore previously snapshotted bindings of ``name`` across bridge modules."""
    with _LOAD_LOCK:
        _sync_side_effect_imports()
        _PATCHED_ATTRS.pop(name, None)
        _DELETED_ATTRS.discard(name)
        lazy_originals = _LAZY_PATCH_ORIGINALS.pop(name, [])
        restored_mods: set[ModuleType] = set()
        for mod, orig_val in bindings:
            mod.__dict__[name] = orig_val
            restored_mods.add(mod)
        for mod, orig_val in lazy_originals:
            if mod not in restored_mods:
                mod.__dict__[name] = orig_val
                restored_mods.add(mod)
        for mod in _iter_loaded_modules():
            if mod not in restored_mods:
                mod.__dict__.pop(name, None)
        if name in globals():
            if bindings:
                globals()[name] = bindings[0][1]
            elif lazy_originals:
                globals()[name] = lazy_originals[0][1]
            else:
                globals().pop(name, None)


def propagate_attr(name: str, value: Any) -> None:
    """Propagate a patched attribute (e.g. from unit tests) across loaded and future lazy modules."""
    state_attr = RUNTIME_STATE_ATTR_MAP.get(name)
    if state_attr is not None:
        setattr(runtime_state, state_attr, value)
        return
    with _LOAD_LOCK:
        _sync_side_effect_imports()
        _DELETED_ATTRS.discard(name)
        _PATCHED_ATTRS[name] = value
        if name in globals():
            globals()[name] = value
        for mod in _iter_loaded_modules():
            if name in mod.__dict__:
                originals = _LAZY_PATCH_ORIGINALS.setdefault(name, [])
                if not any(m is mod for m, _ in originals):
                    originals.append((mod, mod.__dict__[name]))
                mod.__dict__[name] = value


def delete_propagated_attr(name: str) -> None:
    """Remove a dynamically added attribute (or restore lazy originals) across bridge modules."""
    if name in RUNTIME_STATE_ATTR_MAP:
        return
    with _LOAD_LOCK:
        _sync_side_effect_imports()
        _PATCHED_ATTRS.pop(name, None)
        lazy_originals = _LAZY_PATCH_ORIGINALS.pop(name, [])
        if lazy_originals:
            _DELETED_ATTRS.discard(name)
            for mod, orig_val in lazy_originals:
                mod.__dict__[name] = orig_val
            if name in globals():
                globals()[name] = lazy_originals[0][1]
            return
        _DELETED_ATTRS.add(name)
        globals().pop(name, None)
        for mod in _iter_loaded_modules():
            mod.__dict__.pop(name, None)


def __getattr__(name: str) -> Any:
    """Support lazy domain resolution and backward-compatible lookups on ``desktop.bridge``."""
    return resolve_attr(name)


def __dir__() -> list[str]:
    return sorted(
        set(globals().keys())
        | set(_LAZY_MODULE_NAMES)
        | set(_SYMBOL_TO_MODULE.keys())
        | set(RUNTIME_STATE_ATTR_MAP.keys())
        | {"VaultSecurityError", "webbrowser", "DOMAIN_MODULES", "ALL_BRIDGE_MODULES"}
    )


# Explicit boot-critical public surface re-exports (non-boot classes resolve via __getattr__).
HOST = lazy.HOST
PAI_BRIDGE_TOKEN = lazy.PAI_BRIDGE_TOKEN
PAIBridgeHandler = handler.PAIBridgeHandler
BRIDGE_ROUTER = routes.BRIDGE_ROUTER
RouteRegistry = router.RouteRegistry
RouteContext = router.RouteContext
RouteSpec = router.RouteSpec
run_bridge_server = server.run_bridge_server

__all__ = [
    "ALL_BRIDGE_MODULES",
    "BOOT_MODULES",
    "BRIDGE_ROUTER",
    "DOMAIN_MODULES",
    "HOST",
    "PAI_BRIDGE_TOKEN",
    "AssistantPresetStore",
    "BridgeEventBus",
    "BridgeRuntimeState",
    "ChatJobManager",
    "OpenAILocalHandler",
    "OpenAILocalServer",
    "PAIBridgeHandler",
    "PAIUpdateManager",
    "PromptTemplateStore",
    "RouteContext",
    "RouteRegistry",
    "RouteSpec",
    "RuntimeTelemetryBroadcaster",
    "bind_route_module",
    "delete_propagated_attr",
    "ensure_domain_modules",
    "get_loaded_module",
    "load_domain_module",
    "propagate_attr",
    "resolve_attr",
    "restore_attr_bindings",
    "run_bridge_server",
    "runtime_state",
    "snapshot_attr_bindings",
]
