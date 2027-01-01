# ruff: noqa: E402
"""Chat pipeline orchestrator facade and backward-compatible inference re-exports."""

from __future__ import annotations

import sys
from typing import Any

sys.dont_write_bytecode = True

from .chat_jobs import _chat_job_manager
from .chat_pipeline_context import (
    assemble_memory_and_history,
    assemble_system_and_rag_context,
    assemble_web_grounding,
    is_ephemeral_request,
    try_handle_council_mode,
)
from .chat_pipeline_exec import execute_model_routing
from .chat_pipeline_post import (
    _FOLLOWUP_DEFAULT_TIMEOUT_SEC,
    _FOLLOWUP_MAX_ASSISTANT_CHARS,
    _FOLLOWUP_MAX_ITEM_CHARS,
    _FOLLOWUP_MAX_SUGGESTIONS,
    _FOLLOWUP_MAX_TIMEOUT_SEC,
    _FOLLOWUP_MAX_USER_CHARS,
    _FOLLOWUP_MIN_ITEM_CHARS,
    _FOLLOWUP_MIN_SUGGESTIONS,
    _FOLLOWUP_MIN_TIMEOUT_SEC,
    _FOLLOWUP_RESPONSE_FORMAT,
    _FOLLOWUP_SYSTEM_PROMPT,
    _estimate_local_model_vram_gb,
    _extract_compare_telemetry,
    _generate_chat_followups,
    _is_posix_parent_alive,
    _parse_followup_suggestions,
    _persist_chat_turn_and_enrich,
    _resolve_followup_model,
    _should_queue_local_compare_models,
    _start_parent_watchdog,
    _strip_followup_item,
    run_post_llm_safeguards_and_finalize,
)
from .chat_pipeline_prep import (
    check_image_generation_availability,
    compact_and_align_conversation_history,
    normalize_chat_request,
    run_pc_diagnostic_action,
    try_handle_git_and_terminal,
    try_handle_image_synthesis,
    try_handle_pc_automation,
    try_handle_team_mode,
)
from .inference_params import (
    _DATA_IMAGE_BASE64_RE,
    _OPENAI_BEARER_SECRET_RE,
    _OPENAI_DATA_URI_BASE64_RE,
    _OPENAI_DEFAULT_PORT,
    _OPENAI_HTTP_STATUS_TEXT,
    _OPENAI_HUGUR_KEY_RE,
    _OPENAI_LARGE_BASE64_RE,
    _OPENAI_LOG_BUFFER_MAX,
    _OPENAI_PAYLOAD_CACHE_MAX,
    _OPENAI_PAYLOAD_MAX_BYTES,
    _OPENAI_SENSITIVE_FIELD_KEYS,
    VALID_CONTEXT_OVERFLOW_POLICIES,
    VALID_REASONING_EFFORT_LEVELS,
    _build_provider_reasoning_params,
    _extract_and_validate_base64_image,
    _generate_local_openai_api_key,
    _is_gguf_sidecar_model,
    _is_ollama_bool_only_think_error,
    _is_unsupported_reasoning_param_error,
    _map_openai_response_format_to_ollama,
    _mask_local_openai_api_key,
    _normalize_inference_telemetry,
    _normalize_openai_tool_calls,
    _parse_inference_params,
    _redact_openai_request_headers,
    _safe_pos_float,
    _sanitize_context_overflow_policy,
    _sanitize_min_p,
    _sanitize_reasoning_effort,
    _sanitize_repeat_penalty,
    _sanitize_seed,
    _sanitize_stop_sequences,
    _sanitize_temperature,
    _sanitize_top_k,
    _sanitize_top_p,
    _scrub_openai_secrets_in_text,
)
from .lazy import ephemeral_policy
from .local_inference import (
    _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY,
    _execute_local_ollama_embeddings,
    _execute_local_ollama_query,
    _execute_local_with_failover,
    _is_headroom_or_sidecar_failure,
    _preflight_local_ollama_embeddings,
    _rank_local_fallback_candidates,
    _safe_nonneg_int,
    run_local_model_fusion,
)
from .local_inference_chat import (
    _execute_local_ollama_chat,
    _prepare_openai_chat_messages,
)
from .presets import _sync_chat_abort_event
from .release_helpers import (
    _MAX_UPDATE_ZIP_BYTES,
    _STRICT_SEMVER_RE,
    _TRUSTED_UPDATE_RELEASE_HOSTS,
    GITHUB_REPO_NAME,
    GITHUB_REPO_OWNER,
    PAI_CURRENT_VERSION,
    _apu,
    _apu_find_trust_root,
    _apu_get_pai_install_dir,
    _apu_is_valid_semver,
    _apu_read_legacy_version,
    _apu_resolve_active_release_dir,
    _apu_validate_zip_safety,
    _defang_release_text,
    _extract_update_zip_bounded,
    _is_version_newer,
    _load_apply_pending_update,
    _load_apply_pending_update_from_file,
    _parse_semver_tuple,
    _resolve_active_release_dir_from_pointer,
    _resolve_install_root_for_releases,
    _semver_sort_key,
    _strip_v_prefix,
    _validate_strict_semver,
    get_pai_version,
)
from .state import runtime_state

_is_ephemeral_request = is_ephemeral_request


def execute_chat_pipeline_sync_impl(
    body: dict[str, Any],
    task_id: str | None = None,
) -> dict[str, Any]:
    """Execute the 4-stage chat pipeline (prep -> context -> exec -> post)."""
    # Stage 1: Request normalization & early-return fast paths
    req, early_err = normalize_chat_request(body)
    if early_err is not None or req is None:
        return early_err or {"success": False, "error": "Invalid chat request"}

    for fast_res in (
        try_handle_team_mode(req),
        try_handle_image_synthesis(req, body),
        try_handle_pc_automation(req, body, task_id=task_id),
        try_handle_git_and_terminal(req, body, diag_fn=run_pc_diagnostic_action),
    ):
        if fast_res is not None:
            return fast_res

    # Stage 2: Memory, DAG history, web grounding, council, RAG & prompt assembly
    mem_ctx = assemble_memory_and_history(req, body)
    ground_ctx = assemble_web_grounding(req, mem_ctx)

    council_res = try_handle_council_mode(req, mem_ctx, ground_ctx, body)
    if council_res is not None:
        return council_res

    def _is_job_aborted() -> bool:
        if task_id:
            return _chat_job_manager.is_job_aborted(task_id)
        return _sync_chat_abort_event.is_set()

    asm, early_ctx = assemble_system_and_rag_context(
        req,
        mem_ctx,
        ground_ctx,
        body,
        is_job_aborted=_is_job_aborted,
        task_id=task_id,
    )
    if early_ctx is not None or asm is None:
        return early_ctx or {"success": False, "error": "Context assembly halted"}

    # Stage 3: Model routing & inference execution
    exec_res, early_exec = execute_model_routing(
        req,
        mem_ctx,
        ground_ctx,
        asm,
        task_id=task_id,
        is_job_aborted=_is_job_aborted,
    )
    if early_exec is not None or exec_res is None:
        return early_exec or {"success": False, "error": "Inference execution failed"}

    # Stage 4: Post-processing, fact-check, truth arbiter, safeguards & response shaping
    return run_post_llm_safeguards_and_finalize(req, mem_ctx, ground_ctx, asm, exec_res)


def execute_chat_pipeline_sync(
    body: dict[str, Any],
    task_id: str | None = None,
) -> dict[str, Any]:
    """Execute chat completion with propagated ephemeral session policy."""
    req_sid = (
        str(body.get("session_id") or "").strip() if isinstance(body, dict) else ""
    )
    is_eph = is_ephemeral_request(body)
    with ephemeral_policy.ephemeral_context(is_eph, req_sid):
        return execute_chat_pipeline_sync_impl(body, task_id=task_id)


__all__ = [
    "GITHUB_REPO_NAME",
    "GITHUB_REPO_OWNER",
    "PAI_CURRENT_VERSION",
    "VALID_CONTEXT_OVERFLOW_POLICIES",
    "VALID_REASONING_EFFORT_LEVELS",
    "runtime_state",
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
    "_load_apply_pending_update_from_file",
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
    "check_image_generation_availability",
    "compact_and_align_conversation_history",
    "execute_chat_pipeline_sync",
    "execute_chat_pipeline_sync_impl",
    "get_pai_version",
    "is_ephemeral_request",
    "run_local_model_fusion",
    "run_pc_diagnostic_action",
]
