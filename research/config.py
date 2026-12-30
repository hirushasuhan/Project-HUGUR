"""
Personal Agentic AI (PAI) - Configuration and Machine Profile Management
Milestone M1c / ADR-010.

Security Properties (Threats T22, T26):
1. T22 (No API Keys / Secrets in Config): User configuration is strictly non-secret.
   Any keys resembling credentials (key, secret, token, password) are rejected immediately.
2. T26 (Profile Tampering Protection): Machine profiles are schema-validated.
   Values must be positive numbers. Calibrated RAM is cross-checked against live total RAM.
   Unknown keys are strictly rejected.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime
from typing import Any

SCHEMA_VERSION = 1


def get_default_config_dir() -> str:
    """
    Returns the user configuration directory path:
    1. HUGUR_CONFIG_DIR or PAI_CONFIG_DIR env override
    2. ~/.hugur (or existing legacy ~/.pai if ~/.hugur does not exist yet)
    """
    override = os.environ.get("HUGUR_CONFIG_DIR") or os.environ.get("PAI_CONFIG_DIR")
    if override:
        return os.path.abspath(override)
    home = os.path.expanduser("~")
    hugur_dir = os.path.join(home, ".hugur")
    pai_dir = os.path.join(home, ".pai")
    if not os.path.exists(hugur_dir) and os.path.exists(pai_dir):
        return pai_dir
    return hugur_dir


def get_machine_profile_path(config_dir: str | None = None) -> str:
    cd = config_dir or get_default_config_dir()
    return os.path.join(cd, "machine_profile.json")


def get_user_config_path(config_dir: str | None = None) -> str:
    cd = config_dir or get_default_config_dir()
    return os.path.join(cd, "config.json")


# -----------------------------------------------------------------------------
# User Configuration Schema & Validation (Non-secret only)
# -----------------------------------------------------------------------------
ALLOWED_USER_CONFIG_KEYS = {
    "schema_version",
    "allowed_models",
    "preferred_models",
    "privacy_mode",
    "spend_caps",
    "enabled_providers",
    "ollama_start_consent",
    "hw_resource_profile",
    "model_load_configs",
    "default_idle_ttl_minutes",
    "default_auto_evict",
    "web_search",
}

ALLOWED_SEARCH_PROVIDERS = (
    "duckduckgo",
    "searxng",
    "brave",
    "tavily",
    "exa",
    "kagi",
    "custom_http",
)

ALLOWED_WEB_SEARCH_KEYS = {
    "provider",
    "endpoint_url",
    "result_count",
    "domain_allowlist",
    "domain_blocklist",
    "allow_private_endpoint",
    "fallback_to_builtin",
}

MAX_WEB_SEARCH_RESULTS = 20
MAX_WEB_SEARCH_DOMAINS = 100

ALLOWED_HW_RESOURCE_PROFILES = (
    "auto_balanced",
    "max_context",
    "max_speed",
    "qlora_training_guard",
)

ALLOWED_KV_CACHE_TYPES = ("f16", "q8_0", "q4_0")

ALLOWED_MODEL_LOAD_CONFIG_KEYS = {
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

MIN_DRAFT_MAX_TOKENS = 1
MAX_DRAFT_MAX_TOKENS = 64
DEFAULT_DRAFT_MAX_TOKENS = 16
DEFAULT_DRAFT_P_MIN = 0.25

MAX_IDLE_TTL_MINUTES = 10080  # 7 days
DEFAULT_IDLE_TTL_SECONDS = 300.0

FORBIDDEN_SECRET_SUBSTRINGS = [
    "key",
    "secret",
    "token",
    "password",
    "credential",
    "auth",
]

SECRET_VALUE_PATTERNS = [
    re.compile(r"^sk-[a-zA-Z0-9_\-]{16,}$"),
    re.compile(r"^Bearer\s+[a-zA-Z0-9._\-]{16,}$", re.IGNORECASE),
    re.compile(r"^ghp_[a-zA-Z0-9]{20,}$"),
    re.compile(r"^xox[baprs]-[a-zA-Z0-9]{10,}$"),
    re.compile(r"^[A-Za-z0-9+/=_\-]{32,}$"),  # Long high-entropy token without spaces
]


def validate_user_config(data: dict[str, Any]) -> tuple[bool, str]:
    """
    Validates user configuration dictionary against strict schema.
    Rejects unknown keys, any secret-like fields (in keys or values) (T22).
    """
    if not isinstance(data, dict):
        return False, "Configuration must be a JSON object"

    # Reject unknown keys
    unknown_keys = set(data.keys()) - ALLOWED_USER_CONFIG_KEYS
    if unknown_keys:
        return (
            False,
            f"Unknown configuration keys rejected (T26): {sorted(list(unknown_keys))}",
        )

    # Verify no secrets in keys or values (T22)
    def scan_for_secrets(obj: Any, prefix: str = "") -> str | None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                is_allowed_load_cfg_key = (
                    prefix.startswith("model_load_configs.")
                    and str(k) in ALLOWED_MODEL_LOAD_CONFIG_KEYS
                )
                if prefix != "model_load_configs." and not is_allowed_load_cfg_key:
                    k_lower = str(k).lower()
                    for forbidden in FORBIDDEN_SECRET_SUBSTRINGS:
                        if forbidden in k_lower:
                            return f"Forbidden secret key '{prefix}{k}' detected in config (T22)"
                sub = scan_for_secrets(v, prefix=f"{prefix}{k}.")
                if sub:
                    return sub
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                sub = scan_for_secrets(item, prefix=f"{prefix}[{i}].")
                if sub:
                    return sub
        elif isinstance(obj, str):
            s = obj.strip()
            # Check substrings in string value
            s_lower = s.lower()
            for forbidden in ("api_key=", "secret=", "password=", "bearer "):
                if forbidden in s_lower:
                    return f"Forbidden secret pattern '{forbidden}' detected in config value at '{prefix[:-1]}' (T22)"
            # Check regex token patterns
            for pat in SECRET_VALUE_PATTERNS:
                if pat.match(s):
                    return f"Forbidden secret credential/token pattern detected in config value at '{prefix[:-1]}' (T22)"
        return None

    secret_err = scan_for_secrets(data)
    if secret_err:
        return False, secret_err

    # Validate allowed_models
    if "allowed_models" in data:
        if not isinstance(data["allowed_models"], list):
            return False, "'allowed_models' must be a list of model names"
        if not all(isinstance(m, str) for m in data["allowed_models"]):
            return False, "All items in 'allowed_models' must be strings"

    # Validate preferred_models
    if "preferred_models" in data:
        if not isinstance(data["preferred_models"], dict):
            return (
                False,
                "'preferred_models' must be a dictionary mapping task_class -> model_name",
            )
        for k, v in data["preferred_models"].items():
            if not isinstance(k, str) or not isinstance(v, str):
                return False, "'preferred_models' keys and values must be strings"

    # Validate privacy_mode (allow-cloud rejected until M1d)
    if "privacy_mode" in data:
        pm = data["privacy_mode"]
        if pm == "allow-cloud":
            return (
                False,
                "privacy_mode 'allow-cloud' is rejected: cloud providers not implemented until Milestone M1d; must be 'local-only'",
            )
        elif pm != "local-only":
            return False, f"Invalid privacy_mode '{pm}'; must be 'local-only'"

    # Validate spend_caps
    if "spend_caps" in data:
        if not isinstance(data["spend_caps"], dict):
            return False, "'spend_caps' must be a dictionary mapping provider -> limit"
        for cap_key, cap_val in data["spend_caps"].items():
            if not isinstance(cap_key, str):
                return False, "'spend_caps' keys must be strings"
            if not isinstance(cap_val, (int, float)) or cap_val < 0:
                return (
                    False,
                    f"'spend_caps' value for '{cap_key}' must be a non-negative number",
                )

    # Validate enabled_providers
    if "enabled_providers" in data:
        if not isinstance(data["enabled_providers"], list):
            return False, "'enabled_providers' must be a list of provider names"
        if not all(isinstance(p, str) for p in data["enabled_providers"]):
            return False, "All items in 'enabled_providers' must be strings"

    # Validate ollama_start_consent (ADR-014)
    if "ollama_start_consent" in data:
        val = data["ollama_start_consent"]
        if val not in ("ask", "always", "never"):
            return (
                False,
                f"'ollama_start_consent' must be one of 'ask', 'always', 'never' (got {val!r})",
            )

    # Validate hw_resource_profile (Plan 03)
    if "hw_resource_profile" in data:
        prof = data["hw_resource_profile"]
        if prof not in ALLOWED_HW_RESOURCE_PROFILES:
            return (
                False,
                f"'hw_resource_profile' must be a valid profile (got {prof!r})",
            )

    # Validate default_idle_ttl_minutes
    if "default_idle_ttl_minutes" in data:
        ttl = data["default_idle_ttl_minutes"]
        if (
            isinstance(ttl, bool)
            or not isinstance(ttl, int)
            or ttl < 0
            or ttl > MAX_IDLE_TTL_MINUTES
        ):
            return (
                False,
                f"'default_idle_ttl_minutes' must be an integer between 0 and {MAX_IDLE_TTL_MINUTES}",
            )

    # Validate default_auto_evict
    if "default_auto_evict" in data:
        if not isinstance(data["default_auto_evict"], bool):
            return False, "'default_auto_evict' must be a boolean"

    # Validate model_load_configs
    if "model_load_configs" in data:
        mlc = data["model_load_configs"]
        if not isinstance(mlc, dict):
            return False, "'model_load_configs' must be a dictionary"
        for m_name, m_cfg in mlc.items():
            if not isinstance(m_name, str) or not m_name.strip() or len(m_name) > 200:
                return False, "Invalid model name key in 'model_load_configs'"
            if not isinstance(m_cfg, dict):
                return (
                    False,
                    f"'model_load_configs[{m_name!r}]' must be a JSON object",
                )
            ok_entry, err_entry = validate_model_load_config_entry(m_cfg)
            if not ok_entry:
                return False, f"model_load_configs[{m_name!r}]: {err_entry}"

    # Validate web_search (non-secret search provider settings only; API keys stay in credential_store)
    if "web_search" in data:
        ok_ws, err_ws = validate_web_search_config(data["web_search"])
        if not ok_ws:
            return False, f"web_search: {err_ws}"

    return True, "Valid"


def validate_web_search_config(entry: dict[str, Any]) -> tuple[bool, str]:
    """Validates non-secret web_search configuration dictionary (T22/T26/T220)."""
    if not isinstance(entry, dict):
        return False, "'web_search' must be a JSON object"
    unknown = set(entry.keys()) - ALLOWED_WEB_SEARCH_KEYS
    if unknown:
        return (
            False,
            f"Unknown web_search config keys rejected (T26): {sorted(list(unknown))}",
        )
    if "provider" in entry:
        prov = entry["provider"]
        if (
            not isinstance(prov, str)
            or prov.strip().lower() not in ALLOWED_SEARCH_PROVIDERS
        ):
            return (
                False,
                f"'provider' must be one of {ALLOWED_SEARCH_PROVIDERS} (got {prov!r})",
            )
    if "endpoint_url" in entry and entry["endpoint_url"] is not None:
        ep = entry["endpoint_url"]
        if not isinstance(ep, str) or len(ep) > 512:
            return False, "'endpoint_url' must be a string up to 512 characters"
        ep_clean = ep.strip()
        if ep_clean:
            if not ep_clean.lower().startswith(("http://", "https://")):
                return False, "'endpoint_url' must start with http:// or https://"
            authority = ep_clean.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0]
            if "@" in authority:
                return (
                    False,
                    "'endpoint_url' must not contain embedded credentials (T22)",
                )
    if "result_count" in entry and entry["result_count"] is not None:
        rc = entry["result_count"]
        if (
            isinstance(rc, bool)
            or not isinstance(rc, int)
            or rc < 1
            or rc > MAX_WEB_SEARCH_RESULTS
        ):
            return (
                False,
                f"'result_count' must be an integer between 1 and {MAX_WEB_SEARCH_RESULTS}",
            )
    for list_field in ("domain_allowlist", "domain_blocklist"):
        if list_field in entry and entry[list_field] is not None:
            vals = entry[list_field]
            if not isinstance(vals, list) or len(vals) > MAX_WEB_SEARCH_DOMAINS:
                return (
                    False,
                    f"'{list_field}' must be a list of up to {MAX_WEB_SEARCH_DOMAINS} domain strings",
                )
            if not all(isinstance(d, str) and len(d) <= 253 for d in vals):
                return (
                    False,
                    f"All entries in '{list_field}' must be valid domain strings",
                )
    for bool_field in ("allow_private_endpoint", "fallback_to_builtin"):
        if bool_field in entry and entry[bool_field] is not None:
            if not isinstance(entry[bool_field], bool):
                return False, f"'{bool_field}' must be a boolean"
    return True, "Valid"


def validate_model_load_config_entry(entry: dict[str, Any]) -> tuple[bool, str]:
    """Validates a single per-model load configuration dictionary (T26/T109)."""
    if not isinstance(entry, dict):
        return False, "Model load config must be a JSON object"
    unknown = set(entry.keys()) - ALLOWED_MODEL_LOAD_CONFIG_KEYS
    if unknown:
        return (
            False,
            f"Unknown model load config keys rejected (T26): {sorted(list(unknown))}",
        )
    if "ctx_size" in entry and entry["ctx_size"] is not None:
        v = entry["ctx_size"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 512 or v > 2097152:
            return False, "'ctx_size' must be an integer between 512 and 2097152"
    if "n_gpu_layers" in entry and entry["n_gpu_layers"] is not None:
        v = entry["n_gpu_layers"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 999:
            return False, "'n_gpu_layers' must be an integer between 0 and 999"
    for kv_field in ("kv_cache_k", "kv_cache_v"):
        if kv_field in entry and entry[kv_field] is not None:
            v = entry[kv_field]
            if (
                not isinstance(v, str)
                or v.strip().lower() not in ALLOWED_KV_CACHE_TYPES
            ):
                return (
                    False,
                    f"'{kv_field}' must be one of {ALLOWED_KV_CACHE_TYPES} (got {v!r})",
                )
    for bool_field in ("flash_attention", "offload_kv_cache_to_gpu", "auto_evict"):
        if bool_field in entry and entry[bool_field] is not None:
            if not isinstance(entry[bool_field], bool):
                return False, f"'{bool_field}' must be a boolean"
    if "idle_ttl_minutes" in entry and entry["idle_ttl_minutes"] is not None:
        v = entry["idle_ttl_minutes"]
        if (
            isinstance(v, bool)
            or not isinstance(v, int)
            or v < 0
            or v > MAX_IDLE_TTL_MINUTES
        ):
            return (
                False,
                f"'idle_ttl_minutes' must be an integer between 0 and {MAX_IDLE_TTL_MINUTES}",
            )
    if "draft_model" in entry and entry["draft_model"] is not None:
        v = entry["draft_model"]
        if not isinstance(v, str):
            return False, "'draft_model' must be a string"
        clean_draft = v.strip()
        if (
            not clean_draft
            or len(clean_draft) > 200
            or ".." in clean_draft
            or "/" in clean_draft
            or "\\" in clean_draft
            or any(ord(ch) < 32 for ch in clean_draft)
        ):
            return (
                False,
                "'draft_model' must be a valid local model name without path traversal",
            )
    if "draft_max_tokens" in entry and entry["draft_max_tokens"] is not None:
        v = entry["draft_max_tokens"]
        if (
            isinstance(v, bool)
            or not isinstance(v, int)
            or v < MIN_DRAFT_MAX_TOKENS
            or v > MAX_DRAFT_MAX_TOKENS
        ):
            return (
                False,
                f"'draft_max_tokens' must be an integer between {MIN_DRAFT_MAX_TOKENS} and {MAX_DRAFT_MAX_TOKENS}",
            )
    if "draft_p_min" in entry and entry["draft_p_min"] is not None:
        v = entry["draft_p_min"]
        if (
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(float(v))
            or float(v) < 0.0
            or float(v) > 1.0
        ):
            return False, "'draft_p_min' must be a number between 0.0 and 1.0"
    return True, "Valid"


def get_saved_hw_resource_profile(config_path: str | None = None) -> str:
    """Returns the persisted hw_resource_profile or 'auto_balanced'."""
    try:
        cfg = load_user_config(config_path)
        prof = str(cfg.get("hw_resource_profile") or "auto_balanced").strip().lower()
        return prof if prof in ALLOWED_HW_RESOURCE_PROFILES else "auto_balanced"
    except Exception:
        return "auto_balanced"


def get_model_load_config(
    model_name: str, config_path: str | None = None
) -> dict[str, Any]:
    """Returns a copy of the saved per-model load override dict, or {} if unset."""
    clean = str(model_name or "").strip()
    if not clean:
        return {}
    try:
        cfg = load_user_config(config_path)
        mlc = cfg.get("model_load_configs")
        if not isinstance(mlc, dict):
            return {}
        if clean in mlc and isinstance(mlc[clean], dict):
            return dict(mlc[clean])
        clean_low = clean.lower()
        stem_low = clean_low[:-5] if clean_low.endswith(".gguf") else clean_low
        for k, v in mlc.items():
            if not isinstance(v, dict):
                continue
            k_low = str(k).strip().lower()
            k_stem = k_low[:-5] if k_low.endswith(".gguf") else k_low
            if k_low == clean_low or k_stem == stem_low:
                return dict(v)
    except Exception:
        return {}
    return {}


def get_effective_idle_ttl_seconds(
    model_name: str | None = None, config_path: str | None = None
) -> float:
    """Returns effective idle TTL in seconds (0.0 means Never; defaults to 300.0s when unset)."""
    try:
        cfg = load_user_config(config_path)
    except Exception:
        return DEFAULT_IDLE_TTL_SECONDS
    if model_name:
        m_cfg = get_model_load_config(model_name, config_path=config_path)
        if "idle_ttl_minutes" in m_cfg and m_cfg["idle_ttl_minutes"] is not None:
            mins = int(m_cfg["idle_ttl_minutes"])
            return 0.0 if mins <= 0 else float(mins) * 60.0
    if (
        "default_idle_ttl_minutes" in cfg
        and cfg["default_idle_ttl_minutes"] is not None
    ):
        mins = int(cfg["default_idle_ttl_minutes"])
        return 0.0 if mins <= 0 else float(mins) * 60.0
    return DEFAULT_IDLE_TTL_SECONDS


def get_effective_auto_evict(
    model_name: str | None = None, config_path: str | None = None
) -> bool:
    """Returns effective auto_evict policy (defaults to True when unset)."""
    try:
        cfg = load_user_config(config_path)
    except Exception:
        return True
    if model_name:
        m_cfg = get_model_load_config(model_name, config_path=config_path)
        if "auto_evict" in m_cfg and m_cfg["auto_evict"] is not None:
            return bool(m_cfg["auto_evict"])
    if "default_auto_evict" in cfg and cfg["default_auto_evict"] is not None:
        return bool(cfg["default_auto_evict"])
    return True


def load_user_config(config_path: str | None = None) -> dict[str, Any]:
    """Loads and validates user configuration. Returns empty dict if file does not exist."""
    path = config_path or get_user_config_path()
    if not os.path.exists(path):
        return {
            "schema_version": SCHEMA_VERSION,
            "allowed_models": [],
            "preferred_models": {},
            "privacy_mode": "local-only",
        }

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        raise ValueError(f"Failed to read user configuration file '{path}': {e}") from e

    valid, err = validate_user_config(data)
    if not valid:
        raise ValueError(f"User configuration rejected: {err}")

    return data


def save_user_config(data: dict[str, Any], config_path: str | None = None) -> None:
    """Saves user configuration to disk after validating schema."""
    valid, err = validate_user_config(data)
    if not valid:
        raise ValueError(f"Cannot save invalid user configuration: {err}")

    path = config_path or get_user_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


# -----------------------------------------------------------------------------
# Machine Profile Schema & Validation (Hardware calibration)
# -----------------------------------------------------------------------------
ALLOWED_MACHINE_PROFILE_KEYS = {
    "_comment",
    "schema_version",
    "machine_id",
    "calibrated_on",
    "expires_at",
    "os",
    "total_ram_gb",
    "cpu_cores",
    "calibrated_profiles",
}


def _canonical_os(s: str | None) -> str:
    """Normalizes OS string to canonical base ('windows', 'linux', 'darwin') to ignore kernel versions."""
    if not s:
        return ""
    val = str(s).strip().lower()
    if "win" in val:
        return "windows"
    if "linux" in val:
        return "linux"
    if "darwin" in val or "mac" in val:
        return "darwin"
    return val


def validate_machine_profile(
    data: dict[str, Any],
    live_total_ram_gb: float | None = None,
    live_machine_id: str | None = None,
    live_os: str | None = None,
) -> tuple[bool, str]:
    """
    Validates machine profile numbers against strict schema, live hardware,
    machine_id identity, OS compatibility, and expiration (T26).
    """
    if not isinstance(data, dict):
        return False, "Machine profile must be a JSON object"

    # Reject unknown keys
    unknown_keys = set(data.keys()) - ALLOWED_MACHINE_PROFILE_KEYS
    if unknown_keys:
        return (
            False,
            f"Unknown machine profile keys rejected (T26): {sorted(list(unknown_keys))}",
        )

    # Check numeric total_ram_gb
    total_ram = data.get("total_ram_gb")
    if not isinstance(total_ram, (int, float)) or total_ram <= 0:
        return False, "'total_ram_gb' must be a positive number"

    # Verify live hardware sanity if available
    if live_total_ram_gb is not None and live_total_ram_gb > 0:
        diff_pct = abs(total_ram - live_total_ram_gb) / live_total_ram_gb
        if (
            diff_pct > 0.35
        ):  # Over 35% difference indicates tampered or migrated profile
            return (
                False,
                f"Tampered machine profile detected: claims {total_ram} GB RAM, live system has {live_total_ram_gb:.1f} GB (diff {diff_pct * 100:.1f}%)",
            )

    # Verify machine_id identity (detect foreign profile from another PC)
    if live_machine_id:
        prof_mid = data.get("machine_id")
        if prof_mid and prof_mid != live_machine_id:
            return (
                False,
                f"Foreign machine profile detected: profile calibrated on '{prof_mid}', current machine is '{live_machine_id}'",
            )

    # Verify OS identity using canonical base OS (detect foreign profile from another operating system)
    if live_os:
        prof_os = _canonical_os(data.get("os"))
        curr_os = _canonical_os(live_os)
        if prof_os and curr_os and prof_os != curr_os:
            return (
                False,
                f"Foreign OS machine profile detected: profile calibrated for '{data.get('os')}', current OS is '{live_os}'",
            )

    # Check expiration (valid for 30 days; do not accept indefinitely if expires_at is missing)
    now_ts = time.time()
    calibrated_on = data.get("calibrated_on")
    expires_at = data.get("expires_at")

    if not calibrated_on and not expires_at:
        return (
            False,
            "Machine profile missing timestamp: must have 'calibrated_on' or 'expires_at'",
        )

    if expires_at:
        try:
            dt_exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if now_ts > dt_exp.timestamp():
                return False, f"Machine profile has expired: expired at '{expires_at}'"
        except Exception:
            return False, f"Invalid 'expires_at' timestamp format: '{expires_at}'"

    if calibrated_on:
        try:
            dt_cal = datetime.fromisoformat(str(calibrated_on).replace("Z", "+00:00"))
            cal_ts = dt_cal.timestamp()
            exp_ts = cal_ts + (30 * 86400)
            if now_ts > exp_ts:
                return (
                    False,
                    f"Machine profile has expired: calibrated on '{calibrated_on}' (> 30 days ago)",
                )
        except Exception:
            return False, f"Invalid 'calibrated_on' timestamp format: '{calibrated_on}'"

    # Check calibrated profiles
    profiles = data.get("calibrated_profiles", {})
    if not isinstance(profiles, dict):
        return False, "'calibrated_profiles' must be a dictionary"

    for m_name, p in profiles.items():
        if not isinstance(p, dict):
            return False, f"Profile for '{m_name}' must be an object"
        delta = p.get("host_delta_mb")
        if not isinstance(delta, (int, float)) or delta <= 0:
            return False, f"Model '{m_name}' host_delta_mb must be a positive number"
        if delta > (total_ram * 1024):
            return (
                False,
                f"Model '{m_name}' host_delta_mb ({delta} MB) exceeds machine total RAM ({total_ram * 1024} MB)",
            )

    return True, "Valid"


def load_machine_profile(
    profile_path: str | None = None,
    live_total_ram_gb: float | None = None,
    live_machine_id: str | None = None,
    live_os: str | None = None,
) -> dict[str, Any] | None:
    """
    Loads and validates machine profile.
    Returns None if profile file does not exist or fails validation (foreign/tampered/expired).
    """
    path = profile_path or get_machine_profile_path()
    if not os.path.exists(path):
        return None

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None

    valid, _ = validate_machine_profile(
        data,
        live_total_ram_gb=live_total_ram_gb,
        live_machine_id=live_machine_id,
        live_os=live_os,
    )
    if not valid:
        return None

    return data


def save_machine_profile(data: dict[str, Any], profile_path: str | None = None) -> None:
    """Saves validated machine profile to user config directory."""
    valid, err = validate_machine_profile(data)
    if not valid:
        raise ValueError(f"Cannot save invalid machine profile: {err}")

    path = profile_path or get_machine_profile_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
