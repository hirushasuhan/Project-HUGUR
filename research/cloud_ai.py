"""Enhanced 3rd-Party Cloud LLM API Integration & Multi-Provider Pooling facade.

Delegates implementation to cohesive internal submodules under ``research._cloud_ai_pkg``
while preserving full public and internal symbol compatibility on ``research.cloud_ai``.
"""

from __future__ import annotations

import concurrent.futures as concurrent_futures  # noqa: F401
import json as json
import os as os
import sys as sys
import time as time
import urllib.error as urllib_error  # noqa: F401
import urllib.request as urllib_request  # noqa: F401
from pathlib import Path as Path

from research._cloud_ai_pkg import (
    catalog as _ca_catalog,
)
from research._cloud_ai_pkg import (
    config as _ca_config,
)
from research._cloud_ai_pkg import (
    discovery as _ca_discovery,
)
from research._cloud_ai_pkg import (
    egress as _ca_egress,
)
from research._cloud_ai_pkg import (
    image as _ca_image,
)
from research._cloud_ai_pkg import (
    inference as _ca_inference,
)
from research._cloud_ai_pkg import (
    models as _ca_models,
)
from research._cloud_ai_pkg.catalog import (
    CLOUD_PROVIDERS as CLOUD_PROVIDERS,
)
from research._cloud_ai_pkg.catalog import (
    VIRTUAL_MODELS as VIRTUAL_MODELS,
)
from research._cloud_ai_pkg.config import (
    _CLOUD_CONFIG_CACHE_DATA as _CLOUD_CONFIG_CACHE_DATA,
)
from research._cloud_ai_pkg.config import (
    _CLOUD_CONFIG_CACHE_KEY as _CLOUD_CONFIG_CACHE_KEY,
)
from research._cloud_ai_pkg.config import (
    _CLOUD_CONFIG_CACHE_LOCK as _CLOUD_CONFIG_CACHE_LOCK,
)
from research._cloud_ai_pkg.config import (
    _invalidate_cloud_config_cache as _invalidate_cloud_config_cache,
)
from research._cloud_ai_pkg.config import (
    _mask_secret_preview as _mask_secret_preview,
)
from research._cloud_ai_pkg.config import (
    _unprotect_stored_secret as _unprotect_stored_secret,
)
from research._cloud_ai_pkg.config import (
    add_provider_key as add_provider_key,
)
from research._cloud_ai_pkg.config import (
    get_cloud_credentials_path as get_cloud_credentials_path,
)
from research._cloud_ai_pkg.config import (
    get_provider_key as get_provider_key,
)
from research._cloud_ai_pkg.config import (
    get_provider_keys as get_provider_keys,
)
from research._cloud_ai_pkg.config import (
    load_cloud_config as load_cloud_config,
)
from research._cloud_ai_pkg.config import (
    mask_cloud_config as mask_cloud_config,
)
from research._cloud_ai_pkg.config import (
    remove_provider_key as remove_provider_key,
)
from research._cloud_ai_pkg.config import (
    save_cloud_config as save_cloud_config,
)
from research._cloud_ai_pkg.config import (
    set_provider_key as set_provider_key,
)
from research._cloud_ai_pkg.discovery import (
    _infer_provider_from_url as _infer_provider_from_url,
)
from research._cloud_ai_pkg.discovery import (
    _normalize_models_url as _normalize_models_url,
)
from research._cloud_ai_pkg.discovery import (
    _parse_discovered_models_payload as _parse_discovered_models_payload,
)
from research._cloud_ai_pkg.discovery import (
    _probe_image_or_models_endpoint as _probe_image_or_models_endpoint,
)
from research._cloud_ai_pkg.discovery import (
    discover_provider_models as discover_provider_models,
)
from research._cloud_ai_pkg.discovery import (
    format_cloud_status as format_cloud_status,
)
from research._cloud_ai_pkg.discovery import (
    test_provider_connection as test_provider_connection,
)
from research._cloud_ai_pkg.egress import (
    _CLOUDFLARE_ACCOUNT_ID_RE as _CLOUDFLARE_ACCOUNT_ID_RE,
)
from research._cloud_ai_pkg.egress import (
    _DISCOVER_MODELS_MAX_BYTES as _DISCOVER_MODELS_MAX_BYTES,
)
from research._cloud_ai_pkg.egress import (
    _DISCOVER_MODELS_TIMEOUT_SEC as _DISCOVER_MODELS_TIMEOUT_SEC,
)
from research._cloud_ai_pkg.egress import (
    _ENDPOINT_PLACEHOLDER_RE as _ENDPOINT_PLACEHOLDER_RE,
)
from research._cloud_ai_pkg.egress import (
    _IPV4_THIS_HOST_NET as _IPV4_THIS_HOST_NET,
)
from research._cloud_ai_pkg.egress import (
    _OFFLINE_MODE_ERROR as _OFFLINE_MODE_ERROR,
)
from research._cloud_ai_pkg.egress import (
    DEFAULT_VETTED_LOOPBACK_PORTS as DEFAULT_VETTED_LOOPBACK_PORTS,
)
from research._cloud_ai_pkg.egress import (
    USER_AGENT as USER_AGENT,
)
from research._cloud_ai_pkg.egress import (
    _effective_url_port as _effective_url_port,
)
from research._cloud_ai_pkg.egress import (
    _endpoint_matches_canonical_provider as _endpoint_matches_canonical_provider,
)
from research._cloud_ai_pkg.egress import (
    _extract_loopback_port as _extract_loopback_port,
)
from research._cloud_ai_pkg.egress import (
    _guarded_urlopen as _guarded_urlopen,
)
from research._cloud_ai_pkg.egress import (
    _is_gemini_endpoint as _is_gemini_endpoint,
)
from research._cloud_ai_pkg.egress import (
    _is_openai_image_endpoint as _is_openai_image_endpoint,
)
from research._cloud_ai_pkg.egress import (
    _is_unconditionally_blocked_ip as _is_unconditionally_blocked_ip,
)
from research._cloud_ai_pkg.egress import (
    _is_vetted_loopback_candidate as _is_vetted_loopback_candidate,
)
from research._cloud_ai_pkg.egress import (
    _is_vetted_loopback_url as _is_vetted_loopback_url,
)
from research._cloud_ai_pkg.egress import _log as _log
from research._cloud_ai_pkg.egress import (
    _resolve_provider_endpoint as _resolve_provider_endpoint,
)
from research._cloud_ai_pkg.egress import (
    _validate_cloud_endpoint_url as _validate_cloud_endpoint_url,
)
from research._cloud_ai_pkg.egress import (
    add_trusted_loopback_port as add_trusted_loopback_port,
)
from research._cloud_ai_pkg.egress import (
    get_allowed_loopback_ports as get_allowed_loopback_ports,
)
from research._cloud_ai_pkg.egress import (
    get_trusted_loopback_ports as get_trusted_loopback_ports,
)
from research._cloud_ai_pkg.egress import is_internet_enabled as is_internet_enabled
from research._cloud_ai_pkg.image import (
    generate_image_cloud as generate_image_cloud,
)
from research._cloud_ai_pkg.inference import (
    _MAX_RESPONSE_FORMAT_SCHEMA_BYTES as _MAX_RESPONSE_FORMAT_SCHEMA_BYTES,
)
from research._cloud_ai_pkg.inference import (
    _MAX_RESPONSE_FORMAT_SCHEMA_DEPTH as _MAX_RESPONSE_FORMAT_SCHEMA_DEPTH,
)
from research._cloud_ai_pkg.inference import (
    _check_explicit_provider_endpoint_error as _check_explicit_provider_endpoint_error,
)
from research._cloud_ai_pkg.inference import (
    _execute_single_cloud_request as _execute_single_cloud_request,
)
from research._cloud_ai_pkg.inference import (
    _filter_candidates_for_offline as _filter_candidates_for_offline,
)
from research._cloud_ai_pkg.inference import (
    _json_nesting_depth as _json_nesting_depth,
)
from research._cloud_ai_pkg.inference import (
    _map_response_format_to_gemini_config as _map_response_format_to_gemini_config,
)
from research._cloud_ai_pkg.inference import (
    _resolve_candidate_chain as _resolve_candidate_chain,
)
from research._cloud_ai_pkg.inference import (
    query_cloud_ai as query_cloud_ai,
)
from research._cloud_ai_pkg.inference import (
    run_model_fusion as run_model_fusion,
)
from research._cloud_ai_pkg.inference import (
    sanitize_response_format as sanitize_response_format,
)
from research._cloud_ai_pkg.models import (
    add_configured_model as add_configured_model,
)
from research._cloud_ai_pkg.models import (
    get_active_cloud_model as get_active_cloud_model,
)
from research._cloud_ai_pkg.models import (
    get_active_cloud_provider as get_active_cloud_provider,
)
from research._cloud_ai_pkg.models import (
    get_configured_models as get_configured_models,
)
from research._cloud_ai_pkg.models import (
    has_usable_cloud_keys as has_usable_cloud_keys,
)
from research._cloud_ai_pkg.models import (
    is_cloud_model as is_cloud_model,
)
from research._cloud_ai_pkg.models import (
    list_available_cloud_models as list_available_cloud_models,
)
from research._cloud_ai_pkg.models import (
    remove_configured_model as remove_configured_model,
)
from research._cloud_ai_pkg.models import (
    resolve_local_virtual_model as resolve_local_virtual_model,
)
from research._cloud_ai_pkg.models import (
    set_active_cloud_model as set_active_cloud_model,
)
from research._cloud_ai_pkg.models import (
    set_custom_endpoint as set_custom_endpoint,
)
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research.credential_store import (
    CredentialStoreError as CredentialStoreError,
)
from research.credential_store import (
    harden_secret_file as harden_secret_file,
)
from research.credential_store import (
    is_dpapi_protected as is_dpapi_protected,
)
from research.credential_store import (
    protect_secret as protect_secret,
)
from research.credential_store import (
    unprotect_secret as unprotect_secret,
)
from research.credential_store import (
    write_secret_file as write_secret_file,
)
from research.net_guard import (
    OfflineModeRejected as OfflineModeRejected,
)
from research.net_guard import (
    UrlRejected as UrlRejected,
)
from research.net_guard import (
    _get_blocked_bridge_port as _get_blocked_bridge_port,
)
from research.net_guard import (
    guarded_urlopen as guarded_urlopen,
)
from research.net_guard import (
    is_forbidden_loopback_port as is_forbidden_loopback_port,
)
from research.net_guard import (
    is_loopback_url as is_loopback_url,
)
from research.net_guard import (
    validate_url as validate_url,
)
from research.quota_engine import QuotaLedger as QuotaLedger
from research.reasoning_effort import (
    is_unsupported_reasoning_param_error as is_unsupported_reasoning_param_error,
)
from research.reasoning_effort import (
    normalize_openai_reasoning_effort as normalize_openai_reasoning_effort,
)

_enable_facade_sync(
    __name__,
    (
        _ca_catalog,
        _ca_config,
        _ca_egress,
        _ca_models,
        _ca_image,
        _ca_inference,
        _ca_discovery,
    ),
    live_attrs={
        "_CLOUD_CONFIG_CACHE_LOCK": _ca_config,
        "_CLOUD_CONFIG_CACHE_KEY": _ca_config,
        "_CLOUD_CONFIG_CACHE_DATA": _ca_config,
    },
)
