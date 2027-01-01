# ruff: noqa: E402, F401
"""System domain service facade (acyclic re-exports over hardware, media, titles, and cowork)."""

from __future__ import annotations

import copy
import gzip
import math
import subprocess
import sys
from collections import OrderedDict
from functools import partial
from http.server import SimpleHTTPRequestHandler

sys.dont_write_bytecode = True

from .inference_params import _sanitize_bounded_int
from .singletons import _TEAM_RUNS, _TEAM_RUNS_LOCK
from .state import runtime_state
from .static_cache import (
    _STATIC_COMPRESSIBLE_MEDIA_TYPES,
    _STATIC_GZIP_CACHE,
    _STATIC_GZIP_CACHE_LOCK,
    _STATIC_GZIP_CACHE_MAX_BYTES,
    _STATIC_GZIP_CACHE_MAX_ENTRIES,
    _STATIC_GZIP_CACHE_MAX_ENTRY_BYTES,
    _STATIC_IMMUTABLE_CACHE_CONTROL,
    _accepts_gzip,
    _etag_matches,
    _get_cached_gzip_bytes,
)
from .system_cowork import (
    _run_cowork_background_loop,
    _run_cowork_step_llm,
)
from .system_hardware import (
    _EXCLUDED_FIRST_MODEL_CATEGORIES,
    _FIRST_MODEL_PRIORITY,
    _ZERO_KEY_PREFLIGHT_ORDER,
    _collect_zero_key_chat_providers,
    _extract_vram_mb_from_hw,
    _get_ollama_install_info,
    _get_zero_key_cloud_recommendation,
    _parse_model_size_bytes,
    _strip_chat_completions_suffix,
    detect_system_hardware,
    get_system_capabilities,
    get_system_hardware_info,
    get_system_preflight,
    select_recommended_first_model,
)
from .system_media import (
    _AUDIO_MIME_TO_EXT,
    _BRIDGE_MAX_XLSX_SHEETS,
    _DEFAULT_OPEN_NATIVE_FOLDER_DIALOG,
    _FASTER_WHISPER_LOCK,
    _FASTER_WHISPER_MODELS,
    _IMAGE_ACTION_VERB_RE,
    _IMAGE_ADVISORY_RE,
    _IMAGE_NON_VISUAL_EXCLUSION_RE,
    _IMAGE_VISUAL_NOUN_RE,
    _MAX_AUDIO_DECODED_BYTES,
    _MAX_TTS_TEXT_CHARS,
    _VALID_STT_MODEL_SIZES,
    _detect_local_audio_capabilities,
    _estimate_image_tokens,
    _estimate_text_tokens,
    _extract_image_dimensions,
    _extract_llm_image_action_json,
    _extract_natural_image_prompt,
    _get_or_compile_windows_folder_picker,
    _looks_like_image_generation_request,
    _module_available,
    _open_native_folder_dialog_result,
    _strip_markdown_for_speech,
    _synthesize_local_speech,
    _transcribe_local_audio,
    open_native_file_dialog,
    open_native_folder_dialog,
    parse_uploaded_file_content,
)
from .system_titles import (
    _OFFICE_DELIVERABLE_KEYS,
    _OFFICE_DELTA_SCALAR_KEYS,
    _SSE_BG_KEEPALIVE_SEC,
    _SSE_FG_KEEPALIVE_SEC,
    _SSE_PERIODIC_REFRESH_SEC,
    _SSE_WAIT_SLICE_SEC,
    _build_desktop_model_callbacks,
    _build_idle_office_state,
    _build_update_verification_snapshot,
    _call_cloud_chat_with_fallback,
    _can_route_model_via_cloud,
    _canonical_office_json,
    _default_update_verification,
    _generate_chat_title_with_llm,
    _get_enriched_mcp_servers,
    _get_resident_local_model_name,
    _get_vault_storage_metadata,
    _record_resolved_hitl,
    _resolve_static_preview_entry,
    _resolve_title_generation_model,
    _start_or_reuse_static_preview,
    _store_pending_hitl,
    _store_team_run_snapshot,
)
from .title_utils import (
    _TITLE_BOILERPLATE_LINE_RE,
    _TITLE_ERROR_LINE_RE,
    _TITLE_GENERATION_TIMEOUT_S,
    _TITLE_MAX_LEN,
    _TITLE_PLACEHOLDER_TITLES,
    _TITLE_PREFIX_RE,
    _TITLE_PROMPT_MSG_MAX_CHARS,
    _build_heuristic_chat_title,
    _build_title_generation_prompt,
    _clamp_title_words,
    _sanitize_generated_title,
    _truncate_title_context_message,
)
