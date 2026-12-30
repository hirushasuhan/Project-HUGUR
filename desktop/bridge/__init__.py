"""HUGUR Desktop Loopback API Bridge Package.

Decomposes the HUGUR Studio loopback backend into domain-focused Python modules
with a centralized declarative ``RouteRegistry`` and per-namespace route modules.

Every package entrypoint enforces ``sys.dont_write_bytecode = True`` so Python
never writes unlisted ``__pycache__`` artifacts into Ed25519-signed release slots.

Only boot-critical modules (``logging_store``, ``lazy``, ``auth``, ``router``,
``routes``, ``handler``, ``server``) load eagerly at import time. Non-boot
domain modules and non-boot route namespaces load lazily on first access, with
deferred monkeypatch replay for test compatibility.
"""

from __future__ import annotations

import importlib
import sys
import threading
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
)

# Boot-critical modules loaded synchronously at import time.
BOOT_MODULES: tuple[ModuleType, ...] = (
    logging_store,
    lazy,
    auth,
    router,
    routes,
    handler,
    server,
)

# Ordered non-boot domain modules loaded lazily on first symbol or route access.
LAZY_DOMAIN_MODULE_NAMES: tuple[str, ...] = (
    "models_service",
    "presets",
    "prompts",
    "system_service",
    "events",
    "chat_jobs",
    "chat_pipeline",
    "updater",
    "openai_local",
    "handler_methods",
)
_LAZY_DOMAIN_MODULE_SET = frozenset(LAZY_DOMAIN_MODULE_NAMES)

_SKIP_EXPORT_NAMES = frozenset(
    {
        "__builtins__",
        "__cached__",
        "__doc__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__path__",
        "__spec__",
        "register_routes",
        "ROUTE_MODULES",
    }
)

# Static symbol-to-module ownership map for lazy domain modules.
_LAZY_MODULE_EXPORTS: dict[str, tuple[str, ...]] = {
    "chat_jobs": (
        "ChatJobManager",
        "_CachedSessionEntry",
        "_agent_executor",
        "_chat_job_manager",
        "_extract_cowork_str",
        "_extract_cowork_str_list",
        "_publish_cowork_event",
    ),
    "chat_pipeline": (
        "GITHUB_REPO_NAME",
        "GITHUB_REPO_OWNER",
        "PAI_CURRENT_VERSION",
        "VALID_CONTEXT_OVERFLOW_POLICIES",
        "VALID_REASONING_EFFORT_LEVELS",
        "_ChatPipelineHandlerMixin",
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
        "_curr_dir",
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
        "_installed_root",
        "_is_ephemeral_request",
        "_is_gguf_sidecar_model",
        "_is_headroom_or_sidecar_failure",
        "_is_ollama_bool_only_think_error",
        "_is_posix_parent_alive",
        "_is_unsupported_reasoning_param_error",
        "_is_version_newer",
        "_local_app",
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
        "_v_candidates",
        "_validate_strict_semver",
        "get_pai_version",
        "run_local_model_fusion",
    ),
    "events": (
        "BridgeEventBus",
        "RuntimeTelemetryBroadcaster",
        "_ACTIVE_CHAT_SSE_CLIENTS",
        "_ACTIVE_HUB_QUEUE_SSE_CLIENTS",
        "_ACTIVE_RUNTIME_SSE_CLIENTS",
        "_CHAT_SSE_LOCK",
        "_DEEP_HW_SNAPSHOT_COORDINATOR",
        "_DeepHardwareSnapshotCoordinator",
        "_GRAPH_BRIDGE_CACHE",
        "_GRAPH_BRIDGE_LOCK",
        "_HUB_QUEUE_SSE_LOCK",
        "_MAX_CHAT_SSE_CLIENTS",
        "_MAX_HUB_QUEUE_SSE_CLIENTS",
        "_MAX_RUNTIME_SSE_CLIENTS",
        "_MODEL_SWITCH_SEQ",
        "_MODEL_SWITCH_SEQ_LOCK",
        "_RUNTIME_SSE_LOCK",
        "_RUNTIME_SSE_WAIT_SLICE_SEC",
        "_bridge_event_bus",
        "_flush_graph_bridge_cache_on_shutdown",
        "_get_shared_deep_hardware_snapshot",
        "_is_cloud_or_auto_model_name",
        "_is_socket_closed",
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
        "_HARDWARE_CACHE",
        "_HARDWARE_CACHE_TS",
        "_HARDWARE_CACHE_TTL",
        "_HF_MAX_API_BYTES",
        "_HF_REPO_ID_RE",
        "_IMAGE_GEN_MODEL_TOKENS",
        "_LAST_OLLAMA_STATUS_MESSAGE",
        "_LAST_OLLAMA_SWITCH_RESULT",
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
    "presets": (
        "AssistantPresetStore",
        "_DynamicGGUFIndexerProxy",
        "_PRESET_SEED_DONE",
        "_PRESET_SEED_LOCK",
        "_STATIC_PREVIEW_LOCK",
        "_STATIC_PREVIEW_SERVERS",
        "_SUPERVISOR_CANCEL_EVENTS",
        "_SUPERVISOR_LATEST_RUN_ID",
        "_SUPERVISOR_MAX_LINE_CHARS",
        "_SUPERVISOR_MAX_LOG_LINES",
        "_SUPERVISOR_MAX_RUNS",
        "_SUPERVISOR_RUNS",
        "_SUPERVISOR_RUNS_LOCK",
        "_TEAM_CANCEL_EVENTS",
        "_TEAM_LATEST_RUN_ID",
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
        "_MAX_STATUS_SSE_CLIENTS",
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
    "updater": (
        "PAIUpdateManager",
        "_PinnedReleaseRedirectHandler",
        "_is_simulated_update_allowed",
        "_resolve_ui_dir",
        "_update_manager",
    ),
}

_LAZY_SYMBOL_TO_MODULE: dict[str, str] = {}
for _mod_name, _sym_names in _LAZY_MODULE_EXPORTS.items():
    for _sym in _sym_names:
        _LAZY_SYMBOL_TO_MODULE[_sym] = _mod_name


class _LazyDomainSymbolProxy:
    """Placeholder injected into loaded bridge/route globals for unloaded lazy domain symbols.

    On first operation, loads the owning domain module via ``ensure_module_loaded``,
    replaces all placeholders for that module across loaded bridge modules with the
    real (or patched) objects, and delegates the operation.
    """

    __slots__ = ("_mod_name", "_sym_name")

    def __init__(self, mod_name: str, sym_name: str) -> None:
        object.__setattr__(self, "_mod_name", mod_name)
        object.__setattr__(self, "_sym_name", sym_name)

    def _lazy_resolve(self) -> Any:
        mod_name = object.__getattribute__(self, "_mod_name")
        sym_name = object.__getattribute__(self, "_sym_name")
        if sym_name in _PENDING_PATCHES:
            return _PENDING_PATCHES[sym_name]
        mod = ensure_module_loaded(mod_name)
        if sym_name in _PENDING_PATCHES:
            return _PENDING_PATCHES[sym_name]
        return getattr(mod, sym_name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._lazy_resolve()(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lazy_resolve(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._lazy_resolve(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self._lazy_resolve(), name)

    def __dir__(self) -> list[str]:
        return dir(self._lazy_resolve())

    def __instancecheck__(self, instance: Any) -> bool:
        return isinstance(instance, self._lazy_resolve())

    def __subclasscheck__(self, subclass: Any) -> bool:
        return issubclass(subclass, self._lazy_resolve())

    def __getitem__(self, key: Any) -> Any:
        return self._lazy_resolve()[key]

    def __setitem__(self, key: Any, value: Any) -> None:
        self._lazy_resolve()[key] = value

    def __delitem__(self, key: Any) -> None:
        del self._lazy_resolve()[key]

    def __iter__(self) -> Any:
        return iter(self._lazy_resolve())

    def __len__(self) -> int:
        return len(self._lazy_resolve())

    def __contains__(self, item: Any) -> bool:
        return item in self._lazy_resolve()

    def __bool__(self) -> bool:
        return bool(self._lazy_resolve())

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, _LazyDomainSymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() == other

    def __ne__(self, other: Any) -> bool:
        return not self.__eq__(other)

    def __hash__(self) -> int:
        return hash(self._lazy_resolve())

    def __str__(self) -> str:
        return str(self._lazy_resolve())

    def __int__(self) -> int:
        return int(self._lazy_resolve())

    def __float__(self) -> float:
        return float(self._lazy_resolve())

    def __add__(self, other: Any) -> Any:
        return self._lazy_resolve() + other

    def __radd__(self, other: Any) -> Any:
        return other + self._lazy_resolve()

    def __sub__(self, other: Any) -> Any:
        return self._lazy_resolve() - other

    def __rsub__(self, other: Any) -> Any:
        return other - self._lazy_resolve()

    def __mul__(self, other: Any) -> Any:
        return self._lazy_resolve() * other

    def __rmul__(self, other: Any) -> Any:
        return other * self._lazy_resolve()

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, _LazyDomainSymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() < other

    def __le__(self, other: Any) -> bool:
        if isinstance(other, _LazyDomainSymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() <= other

    def __gt__(self, other: Any) -> bool:
        if isinstance(other, _LazyDomainSymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() > other

    def __ge__(self, other: Any) -> bool:
        if isinstance(other, _LazyDomainSymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() >= other

    def __enter__(self) -> Any:
        return self._lazy_resolve().__enter__()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return self._lazy_resolve().__exit__(exc_type, exc_val, exc_tb)

    def __repr__(self) -> str:
        mod_name = object.__getattribute__(self, "_mod_name")
        sym_name = object.__getattribute__(self, "_sym_name")
        return f"<_LazyDomainSymbolProxy {mod_name}.{sym_name}>"


_LOAD_LOCK = threading.RLock()
_LOADED_DOMAIN_MODULES: dict[str, ModuleType] = {
    mod.__name__.rsplit(".", 1)[-1]: mod for mod in BOOT_MODULES
}
_LOADED_ALL_MODULES: list[ModuleType] = list(BOOT_MODULES)
_LOADED_ALL_MODULE_IDS: set[int] = {id(m) for m in BOOT_MODULES}

_EXPORTED_SYMBOLS: dict[str, Any] = {}
_ORIGINAL_SYMBOLS: dict[str, Any] = {}
_PENDING_PATCHES: dict[str, Any] = {}
_LAZY_PROXIES: dict[str, _LazyDomainSymbolProxy] = {
    sym: _LazyDomainSymbolProxy(mod_name, sym)
    for sym, mod_name in _LAZY_SYMBOL_TO_MODULE.items()
}


def _track_loaded_module(mod: ModuleType) -> None:
    mid = id(mod)
    if mid not in _LOADED_ALL_MODULE_IDS:
        _LOADED_ALL_MODULE_IDS.add(mid)
        _LOADED_ALL_MODULES.append(mod)


def _bind_boot_symbols() -> None:
    """Collect boot exports and bind boot globals + lazy placeholders across boot modules."""
    for mod in BOOT_MODULES:
        for name, val in vars(mod).items():
            if name in _SKIP_EXPORT_NAMES:
                continue
            if name not in _EXPORTED_SYMBOLS:
                _EXPORTED_SYMBOLS[name] = val
                _ORIGINAL_SYMBOLS[name] = val

    for mod in BOOT_MODULES:
        mod_dict = mod.__dict__
        for name, val in _EXPORTED_SYMBOLS.items():
            if name not in mod_dict:
                mod_dict[name] = val
        for name, proxy in _LAZY_PROXIES.items():
            if name not in mod_dict:
                mod_dict[name] = proxy

    pkg_globals = globals()
    for sym_name, sym_val in _EXPORTED_SYMBOLS.items():
        if sym_name not in pkg_globals:
            pkg_globals[sym_name] = sym_val


_bind_boot_symbols()


def _bind_newly_loaded_domain_module(mod_name: str, mod: ModuleType) -> None:
    """Bind cross-module globals into a newly loaded lazy domain module and replace proxies."""
    _track_loaded_module(mod)
    mod_dict = mod.__dict__
    pkg_globals = globals()

    # 1. Collect newly owned symbols from this module and replace lazy placeholders
    # across all already-loaded bridge and route modules.
    newly_owned: dict[str, Any] = {}
    for name, val in list(mod_dict.items()):
        if name in _SKIP_EXPORT_NAMES or isinstance(val, _LazyDomainSymbolProxy):
            continue
        if name not in _ORIGINAL_SYMBOLS:
            _ORIGINAL_SYMBOLS[name] = val
        if (
            name not in _EXPORTED_SYMBOLS
            or _LAZY_SYMBOL_TO_MODULE.get(name) == mod_name
        ):
            effective = _PENDING_PATCHES.get(name, val)
            _EXPORTED_SYMBOLS[name] = effective
            newly_owned[name] = effective
            if name not in _LAZY_DOMAIN_MODULE_SET:
                pkg_globals[name] = effective

    # 2. Populate cross-domain globals into the newly loaded module.
    for name, val in _EXPORTED_SYMBOLS.items():
        if name not in mod_dict:
            mod_dict[name] = val
    for name, proxy in _LAZY_PROXIES.items():
        if name not in mod_dict and name not in _EXPORTED_SYMBOLS:
            mod_dict[name] = proxy

    # 3. Replace proxies (and fill missing names) across all other loaded modules.
    if newly_owned:
        for other_mod in _LOADED_ALL_MODULES:
            if other_mod is mod:
                continue
            other_dict = other_mod.__dict__
            for name, effective in newly_owned.items():
                existing = other_dict.get(name)
                if name not in other_dict or isinstance(
                    existing, _LazyDomainSymbolProxy
                ):
                    other_dict[name] = effective

    # 4. Replay active test/runtime monkeypatches onto the newly loaded module.
    for patch_name, patch_val in _PENDING_PATCHES.items():
        if patch_name in mod_dict or patch_name in _EXPORTED_SYMBOLS:
            mod_dict[patch_name] = patch_val

    # Publish to unlocked fast-path lookup only after binding and patch replay finish.
    _LOADED_DOMAIN_MODULES[mod_name] = mod


def ensure_module_loaded(mod_name: str) -> ModuleType:
    """Thread-safely import and bind a lazy bridge domain module on first access."""
    existing = _LOADED_DOMAIN_MODULES.get(mod_name)
    if existing is not None:
        return existing
    if mod_name not in _LAZY_DOMAIN_MODULE_SET:
        raise ImportError(f"Unknown bridge domain module: {mod_name!r}")

    with _LOAD_LOCK:
        existing = _LOADED_DOMAIN_MODULES.get(mod_name)
        if existing is not None:
            return existing
        mod = importlib.import_module(f".{mod_name}", __name__)
        _bind_newly_loaded_domain_module(mod_name, mod)

        # Also bind any sibling lazy domain modules imported transitively during
        # top-level execution (e.g. updater -> chat_pipeline, events -> system_service).
        for sibling in LAZY_DOMAIN_MODULE_NAMES:
            if sibling in _LOADED_DOMAIN_MODULES:
                continue
            sib_mod = sys.modules.get(f"{__name__}.{sibling}")
            if sib_mod is not None:
                _bind_newly_loaded_domain_module(sibling, sib_mod)

        return mod


def get_loaded_module(mod_name: str) -> ModuleType | None:
    """Return a bridge domain module if already loaded, without triggering import."""
    return _LOADED_DOMAIN_MODULES.get(mod_name)


def register_loaded_route_module(mod: ModuleType) -> None:
    """Bind shared bridge exports, lazy proxies, and active patches into a newly loaded route module."""
    with _LOAD_LOCK:
        _track_loaded_module(mod)
        mod_dict = mod.__dict__
        for name, val in _EXPORTED_SYMBOLS.items():
            if name not in mod_dict:
                mod_dict[name] = val
        for name, proxy in _LAZY_PROXIES.items():
            if name not in mod_dict and name not in _EXPORTED_SYMBOLS:
                mod_dict[name] = proxy
        for patch_name, patch_val in _PENDING_PATCHES.items():
            if patch_name in mod_dict or patch_name in _EXPORTED_SYMBOLS:
                mod_dict[patch_name] = patch_val


def propagate_attr(name: str, value: Any) -> None:
    """Propagate a patched attribute across loaded bridge modules and queue replay for unloaded modules."""
    with _LOAD_LOCK:
        _PENDING_PATCHES[name] = value
        _EXPORTED_SYMBOLS[name] = value
        globals()[name] = value
        for mod in _LOADED_ALL_MODULES:
            if name in mod.__dict__:
                mod.__dict__[name] = value


def delete_propagated_attr(name: str) -> None:
    """Undo a propagated attribute patch, restoring the original symbol when one exists."""
    with _LOAD_LOCK:
        _PENDING_PATCHES.pop(name, None)
        if name in _ORIGINAL_SYMBOLS:
            orig = _ORIGINAL_SYMBOLS[name]
            _EXPORTED_SYMBOLS[name] = orig
            globals()[name] = orig
            for mod in _LOADED_ALL_MODULES:
                if name in mod.__dict__:
                    mod.__dict__[name] = orig
        else:
            _EXPORTED_SYMBOLS.pop(name, None)
            globals().pop(name, None)
            for mod in _LOADED_ALL_MODULES:
                mod.__dict__.pop(name, None)


def __getattr__(name: str) -> Any:
    if name in _LAZY_DOMAIN_MODULE_SET:
        return ensure_module_loaded(name)
    if name == "VaultSecurityError":
        cls = lazy.VaultSecurityError
        globals()[name] = cls
        return cls
    if name == "webbrowser":
        import webbrowser as _webbrowser

        globals()[name] = _webbrowser
        return _webbrowser
    if name == "DOMAIN_MODULES":
        return (
            *BOOT_MODULES,
            *(ensure_module_loaded(m) for m in LAZY_DOMAIN_MODULE_NAMES),
        )
    if name == "ALL_BRIDGE_MODULES":
        return (
            *__getattr__("DOMAIN_MODULES"),
            *routes.ROUTE_MODULES,
        )
    owner = _LAZY_SYMBOL_TO_MODULE.get(name)
    if owner is not None:
        if name in _PENDING_PATCHES:
            return _PENDING_PATCHES[name]
        mod = ensure_module_loaded(owner)
        val = _PENDING_PATCHES.get(name, getattr(mod, name))
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(
        set(globals().keys())
        | _LAZY_DOMAIN_MODULE_SET
        | set(_LAZY_SYMBOL_TO_MODULE.keys())
        | {"VaultSecurityError", "webbrowser", "DOMAIN_MODULES", "ALL_BRIDGE_MODULES"}
    )


# Explicit boot-critical public surface re-exports (no lazy domain imports).
HOST = lazy.HOST
PORT = lazy.PORT
PAI_BRIDGE_TOKEN = lazy.PAI_BRIDGE_TOKEN
PAIBridgeHandler = handler.PAIBridgeHandler
BRIDGE_ROUTER = routes.BRIDGE_ROUTER
RouteRegistry = router.RouteRegistry
RouteContext = router.RouteContext
RouteSpec = router.RouteSpec
run_bridge_server = server.run_bridge_server
