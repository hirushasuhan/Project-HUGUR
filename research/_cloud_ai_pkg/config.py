"""Internal config submodule for research.cloud_ai."""

from __future__ import annotations

import copy
import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any

from research._cloud_ai_pkg.catalog import CLOUD_PROVIDERS
from research.credential_store import (
    CredentialStoreError,
    harden_secret_file,
    is_dpapi_protected,
    protect_secret,
    unprotect_secret,
    write_secret_file,
)
from research.net_guard import (
    SENSITIVE_REDIRECT_HEADERS as _SENSITIVE_REDIRECT_HEADERS,  # noqa: F401
)
from research.net_guard import (
    NoRedirect as _NoRedirect,  # noqa: F401
)
from research.net_guard import (
    _get_blocked_bridge_port,  # noqa: F401
)
from research.quota_engine import QuotaLedger

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


def get_cloud_credentials_path() -> Path:
    """Return path to dedicated cloud credentials store (~/.pai/cloud_ai.json)."""
    cfg_dir = os.environ.get("PAI_CONFIG_DIR")
    base = Path(cfg_dir) if cfg_dir else Path.home() / ".pai"
    base.mkdir(parents=True, exist_ok=True)
    return base / "cloud_ai.json"


def _unprotect_stored_secret(raw_val: str, context: str) -> tuple[str | None, bool]:
    """Decrypt a stored credential; returns (plaintext_or_None, needs_migration)."""
    s = str(raw_val or "").strip()
    if not s:
        return "", False
    needs_migration = sys.platform == "win32" and not is_dpapi_protected(s)
    try:
        return unprotect_secret(s), needs_migration
    except CredentialStoreError as exc:
        print(
            f"[cloud_ai] Warning: unable to decrypt stored credential ({context}): {exc}",
            file=sys.stderr,
        )
        return None, False


_CLOUD_CONFIG_CACHE_LOCK = threading.RLock()

_CLOUD_CONFIG_CACHE_KEY: tuple[str, int, int, int] | None = None

_CLOUD_CONFIG_CACHE_DATA: dict[str, Any] | None = None


def _invalidate_cloud_config_cache() -> None:
    """Clear the in-process stat-validated cloud configuration cache."""
    global _CLOUD_CONFIG_CACHE_KEY, _CLOUD_CONFIG_CACHE_DATA
    with _CLOUD_CONFIG_CACHE_LOCK:
        _CLOUD_CONFIG_CACHE_KEY = None
        _CLOUD_CONFIG_CACHE_DATA = None


def load_cloud_config() -> dict[str, Any]:
    """Load cloud AI provider configuration, decrypting keys and migrating legacy plaintext."""
    global _CLOUD_CONFIG_CACHE_KEY, _CLOUD_CONFIG_CACHE_DATA
    p = get_cloud_credentials_path()
    default_cfg: dict[str, Any] = {
        "active_provider": "",
        "active_model": "",
        "keys": {},
        "custom_endpoint": "",
        "configured_models": [],
        "key_rotation_strategy": "round-robin",
    }
    with _CLOUD_CONFIG_CACHE_LOCK:
        try:
            st = p.stat()
        except OSError:
            _invalidate_cloud_config_cache()
            return default_cfg
        if not stat.S_ISREG(st.st_mode):
            _invalidate_cloud_config_cache()
            return default_cfg
        try:
            resolved_path = str(p.resolve())
        except OSError:
            resolved_path = str(p)
        cache_key: tuple[str, int, int, int] | None = (
            resolved_path,
            st.st_mtime_ns,
            st.st_size,
            st.st_ino,
        )
        if (
            _CLOUD_CONFIG_CACHE_KEY == cache_key
            and _CLOUD_CONFIG_CACHE_DATA is not None
        ):
            return copy.deepcopy(_CLOUD_CONFIG_CACHE_DATA)

        harden_secret_file(p)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                _invalidate_cloud_config_cache()
                return default_cfg
            if "configured_models" not in data or not isinstance(
                data["configured_models"], list
            ):
                data["configured_models"] = []
            if "keys" not in data or not isinstance(data["keys"], dict):
                data["keys"] = {}
            if "trusted_loopback_ports" not in data or not isinstance(
                data["trusted_loopback_ports"], list
            ):
                data["trusted_loopback_ports"] = []

            needs_migration = False
            decrypted_keys: dict[str, Any] = {}
            for prov, val in data["keys"].items():
                if isinstance(val, list):
                    items: list[str] = []
                    for idx, entry in enumerate(val):
                        if not entry or not str(entry).strip():
                            continue
                        plain, mig = _unprotect_stored_secret(
                            str(entry), f"keys.{prov}[{idx}]"
                        )
                        needs_migration = needs_migration or mig
                        if plain:
                            items.append(plain)
                    decrypted_keys[prov] = items
                elif isinstance(val, str):
                    if not val.strip():
                        decrypted_keys[prov] = ""
                    else:
                        plain, mig = _unprotect_stored_secret(val, f"keys.{prov}")
                        needs_migration = needs_migration or mig
                        if plain:
                            decrypted_keys[prov] = plain
            data["keys"] = decrypted_keys

            for idx, cm in enumerate(data["configured_models"]):
                if not isinstance(cm, dict):
                    continue
                raw_k = cm.get("api_key")
                if raw_k and str(raw_k).strip():
                    plain, mig = _unprotect_stored_secret(
                        str(raw_k), f"configured_models[{idx}]"
                    )
                    needs_migration = needs_migration or mig
                    cm["api_key"] = plain if plain is not None else ""

            if needs_migration:
                save_cloud_config(data)
                try:
                    st_after = p.stat()
                    cache_key = (
                        resolved_path,
                        st_after.st_mtime_ns,
                        st_after.st_size,
                        st_after.st_ino,
                    )
                except OSError:
                    cache_key = None

            if cache_key is not None:
                _CLOUD_CONFIG_CACHE_KEY = cache_key
                _CLOUD_CONFIG_CACHE_DATA = copy.deepcopy(data)
            return data
        except Exception:
            _invalidate_cloud_config_cache()
            return default_cfg


def save_cloud_config(cfg: dict[str, Any]) -> None:
    """Persist cloud AI provider configuration with DPAPI/0o600 secret protection."""
    p = get_cloud_credentials_path()
    try:
        out_cfg = copy.deepcopy(cfg)
        keys = out_cfg.get("keys")
        if isinstance(keys, dict):
            protected_keys: dict[str, Any] = {}
            for prov, val in keys.items():
                if isinstance(val, list):
                    protected_keys[prov] = [
                        v
                        if (not v or is_dpapi_protected(str(v)))
                        else protect_secret(str(v).strip())
                        for v in val
                        if str(v).strip()
                    ]
                elif isinstance(val, str):
                    clean_v = val.strip()
                    if not clean_v:
                        protected_keys[prov] = ""
                    elif is_dpapi_protected(clean_v):
                        protected_keys[prov] = clean_v
                    else:
                        protected_keys[prov] = protect_secret(clean_v)
                else:
                    protected_keys[prov] = val
            out_cfg["keys"] = protected_keys

        configured = out_cfg.get("configured_models")
        if isinstance(configured, list):
            for cm in configured:
                if isinstance(cm, dict) and cm.get("api_key"):
                    raw_k = str(cm["api_key"]).strip()
                    if raw_k and not is_dpapi_protected(raw_k):
                        cm["api_key"] = protect_secret(raw_k)

        with _CLOUD_CONFIG_CACHE_LOCK:
            write_secret_file(p, json.dumps(out_cfg, indent=2))
            _invalidate_cloud_config_cache()
    except Exception as exc:
        _log.debug("Failed to persist cloud config: %s", exc)


def _mask_secret_preview(val: str) -> str:
    clean = str(val or "").strip()
    if not clean:
        return ""
    if len(clean) > 10:
        return f"{clean[:6]}...{clean[-4:]}"
    return "***"


def mask_cloud_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of cloud config with raw API keys masked or stripped."""
    masked = copy.deepcopy(cfg)
    raw_keys = masked.get("keys")
    if isinstance(raw_keys, dict):
        new_keys: dict[str, Any] = {}
        for prov, val in raw_keys.items():
            if isinstance(val, list):
                new_keys[prov] = [
                    _mask_secret_preview(str(v)) for v in val if str(v).strip()
                ]
            elif isinstance(val, str):
                new_keys[prov] = _mask_secret_preview(val)
            else:
                new_keys[prov] = val
        masked["keys"] = new_keys

    configured = masked.get("configured_models")
    if isinstance(configured, list):
        for cm in configured:
            if isinstance(cm, dict):
                raw_k = str(cm.pop("api_key", "") or "").strip()
                cm["has_key"] = bool(raw_k)
    return masked


def get_provider_keys(provider: str, cfg: dict[str, Any] | None = None) -> list[str]:
    """Retrieve all API keys registered for a provider (environment + config store)."""
    prov = (provider or "").strip().lower()
    keys: list[str] = []

    # 1. Environment variables
    entry = CLOUD_PROVIDERS.get(prov)
    if entry:
        env_val = os.environ.get(entry.get("env_var", ""))
        if env_val and env_val.strip() and env_val.strip() not in keys:
            keys.append(env_val.strip())

    if prov == "gemini":
        g_env = os.environ.get("GOOGLE_API_KEY")
        if g_env and g_env.strip() and g_env.strip() not in keys:
            keys.append(g_env.strip())

    # 2. Configured keys in store
    if cfg is None:
        cfg = load_cloud_config()
    raw_k = cfg.get("keys", {}).get(prov)
    if isinstance(raw_k, list):
        for k in raw_k:
            if k and str(k).strip() and str(k).strip() not in keys:
                keys.append(str(k).strip())
    elif isinstance(raw_k, str) and raw_k.strip() and raw_k.strip() not in keys:
        keys.append(raw_k.strip())

    # 3. If zero-key provider, return a dummy placeholder if no key
    if entry and entry.get("zero_key", False) and not keys:
        keys.append("zero-key-open")

    return keys


def get_provider_key(provider: str) -> str | None:
    """Retrieve the primary or next healthy available API key for given provider."""
    keys = get_provider_keys(provider)
    if not keys:
        return None

    # Check with QuotaLedger to pick first non-cooldown key
    ledger = QuotaLedger.get_instance()
    for k in keys:
        if ledger.get_cooldown_remaining(provider, k) == 0.0:
            return k
    return keys[0]  # Return first if all are in cooldown


def set_provider_key(provider: str, key: str) -> None:
    """Save or set an API key for a provider (backward compatible single-key setter)."""
    prov = (provider or "").strip().lower()
    clean_k = key.strip()
    cfg = load_cloud_config()
    keys = cfg.get("keys", {})
    keys[prov] = clean_k
    cfg["keys"] = keys
    if not cfg.get("active_provider"):
        cfg["active_provider"] = prov
    save_cloud_config(cfg)


def add_provider_key(provider: str, key: str) -> bool:
    """Append a key to the provider's multi-key pool."""
    prov = (provider or "").strip().lower()
    clean_k = key.strip()
    if not clean_k:
        return False
    cfg = load_cloud_config()
    keys = cfg.get("keys", {})
    existing = keys.get(prov, [])
    if isinstance(existing, str):
        existing = [existing] if existing else []
    elif not isinstance(existing, list):
        existing = []

    if clean_k not in existing:
        existing.append(clean_k)
        keys[prov] = existing
        cfg["keys"] = keys
        if not cfg.get("active_provider"):
            cfg["active_provider"] = prov
        save_cloud_config(cfg)
        return True
    return False


def remove_provider_key(provider: str, key: str) -> bool:
    """Remove a specific key from the provider's multi-key pool."""
    prov = (provider or "").strip().lower()
    clean_k = key.strip()
    cfg = load_cloud_config()
    keys = cfg.get("keys", {})
    existing = keys.get(prov)
    if not existing:
        return False
    if isinstance(existing, str):
        if existing == clean_k:
            keys.pop(prov, None)
            cfg["keys"] = keys
            save_cloud_config(cfg)
            return True
        return False
    elif isinstance(existing, list):
        if clean_k in existing:
            existing.remove(clean_k)
            keys[prov] = existing
            cfg["keys"] = keys
            save_cloud_config(cfg)
            return True
    return False
