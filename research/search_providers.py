"""Pluggable Web Search Provider Registry & Encrypted Credential Store for HUGUR AI.

Supports:
  - duckduckgo (default, zero-config built-in DuckDuckGo Lite)
  - searxng (self-hosted SearXNG JSON API with optional private/local network opt-in)
  - brave (Brave Search API)
  - tavily (Tavily Search API)
  - exa (Exa Neural Search API)
  - kagi (Kagi Search API)
  - custom_http (Open WebUI external search provider POST contract with Bearer auth)

Security Properties (Threats T22, T220):
  - Non-secret search settings persist in `config.json` under `web_search`.
  - API keys / Bearer tokens are encrypted via `credential_store.protect_secret` and
    stored in an owner-only file (`search_credentials.json`).
  - `GET /api/search/config` exposes only boolean `has_api_key` flags, never plaintext.
  - All outbound HTTP calls respect `net_guard.is_internet_enabled()` air-gap mode,
    bounded reads, and `net_guard.validate_url`.
  - `allow_private=True` is permitted ONLY for `searxng` or `custom_http` when the user
    explicitly opts in via `allow_private_endpoint=True`, and never targets HUGUR's own
    bridge port.
"""

from __future__ import annotations

import importlib
import ipaddress
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from research import config as _config
from research import credential_store, net_guard

_duckduckgo_search_fn: Callable[..., list[dict[str, str]]] | None = None


def register_duckduckgo_search_fn(
    fn: Callable[..., list[dict[str, str]]],
) -> None:
    """Register the built-in DuckDuckGo Lite search callable."""
    global _duckduckgo_search_fn
    _duckduckgo_search_fn = fn


USER_AGENT = "PAIAssistantApp/1.1 (Interactive AI Assistant; Windows x64; contact: pai-dev@localdomain.org)"
MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MiB bounded response read
MIN_RESULT_COUNT = 1
MAX_RESULT_COUNT = 20
DEFAULT_RESULT_COUNT = 5

DEFAULT_WEB_SEARCH_CONFIG: dict[str, Any] = {
    "provider": "duckduckgo",
    "endpoint_url": "",
    "result_count": DEFAULT_RESULT_COUNT,
    "domain_allowlist": [],
    "domain_blocklist": [],
    "allow_private_endpoint": False,
    "fallback_to_builtin": True,
}

_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def origin_of(endpoint_url: str) -> str:
    """Return a normalized ``scheme://hostname[:port]`` origin for an endpoint URL.

    Returns ``""`` for empty or unparseable URLs. Default ports (80/443) are
    stripped so ``https://example.com`` and ``https://example.com:443`` match.
    """
    ep = (endpoint_url or "").strip()
    if not ep:
        return ""
    try:
        parsed = urllib.parse.urlsplit(ep)
    except ValueError:
        return ""
    scheme = (parsed.scheme or "https").lower().strip()
    host = (parsed.hostname or "").lower().strip()
    if not host:
        return ""
    port = parsed.port
    default_port = 443 if scheme == "https" else 80
    if port and port != default_port:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


class SearchProviderError(RuntimeError):
    """Raised when a search provider fails validation, authentication, or network I/O."""


def _search_credentials_file(config_dir: str | None = None) -> Path:
    base = Path(config_dir) if config_dir else Path(_config.get_default_config_dir())
    return base / "search_credentials.json"


def _load_raw_credentials_map(config_dir: str | None = None) -> dict[str, str]:
    """Return provider -> protected_key (backward-compatible str view)."""
    records = _load_credential_records(config_dir)
    return {prov: rec["key"] for prov, rec in records.items()}


def _load_credential_records(
    config_dir: str | None = None,
) -> dict[str, dict[str, str]]:
    """Return provider -> {"key": protected_key, "origin": bound_origin}.

    Backward compatible: legacy files store provider -> protected_key (str),
    which is read as {"key": <str>, "origin": ""}.
    """
    cred_file = _search_credentials_file(config_dir)
    if not cred_file.is_file():
        return {}
    try:
        data = json.loads(cred_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for k, v in data.items():
            if not isinstance(k, str):
                continue
            prov = k.strip().lower()
            if isinstance(v, str) and v.strip():
                out[prov] = {"key": v.strip(), "origin": ""}
            elif isinstance(v, dict):
                key = str(v.get("key", "")).strip()
                origin = str(v.get("origin", "")).strip()
                if key:
                    out[prov] = {"key": key, "origin": origin}
        return out
    except Exception:
        return {}


def _write_raw_credentials_map(
    mapping: dict[str, dict[str, str]], config_dir: str | None = None
) -> None:
    cred_file = _search_credentials_file(config_dir)
    if not mapping:
        try:
            cred_file.unlink(missing_ok=True)
        except OSError:
            pass
        return
    payload = json.dumps(mapping, indent=2, sort_keys=True)
    credential_store.write_secret_file(cred_file, payload)


def save_search_api_key(
    provider: str,
    api_key: str,
    config_dir: str | None = None,
    bound_origin: str | None = None,
) -> tuple[bool, str]:
    """Encrypt and store (or clear) a search provider API key in search_credentials.json.

    When ``bound_origin`` is provided, the credential is bound to that normalized
    origin so it is never sent to a different endpoint (origin-mismatch send guard).
    """
    prov = (provider or "").strip().lower()
    if prov not in SEARCH_PROVIDER_REGISTRY:
        return False, f"Unknown search provider: {provider!r}"
    key_clean = (api_key or "").strip()
    mapping = _load_credential_records(config_dir)
    if not key_clean:
        if prov in mapping:
            mapping.pop(prov, None)
            _write_raw_credentials_map(mapping, config_dir)
        return True, f"API key cleared for {prov}."
    if any(ch.isspace() for ch in key_clean):
        return False, "API key must not contain whitespace."
    protected = credential_store.protect_secret(key_clean)
    mapping[prov] = {"key": protected, "origin": bound_origin or ""}
    _write_raw_credentials_map(mapping, config_dir)
    return True, f"API key encrypted and saved for {prov}."


def clear_search_api_key(
    provider: str, config_dir: str | None = None
) -> tuple[bool, str]:
    """Remove any stored API key for the given search provider."""
    return save_search_api_key(provider, "", config_dir=config_dir)


def get_search_api_key(
    provider: str,
    config_dir: str | None = None,
    endpoint_origin: str | None = None,
) -> str:
    """Decrypt and return the stored API key for a search provider (empty if unset).

    If ``endpoint_origin`` is provided and the stored credential is bound to a
    different origin, the key is withheld (origin-mismatch send guard).
    """
    prov = (provider or "").strip().lower()
    if prov not in SEARCH_PROVIDER_REGISTRY:
        return ""
    records = _load_credential_records(config_dir)
    rec = records.get(prov)
    if not rec:
        return ""
    protected = rec["key"]
    stored_origin = rec.get("origin", "")
    if endpoint_origin and stored_origin and stored_origin != endpoint_origin:
        # Origin mismatch: never send a credential bound to a different origin.
        return ""
    try:
        return credential_store.unprotect_secret(protected).strip()
    except Exception:
        return ""


def has_search_api_key(provider: str, config_dir: str | None = None) -> bool:
    """Return True if a non-empty encrypted API key exists for the provider."""
    return bool(get_search_api_key(provider, config_dir=config_dir))


def get_search_credentials_status(
    config_dir: str | None = None,
) -> dict[str, bool]:
    """Return a map of provider_id -> boolean has_api_key (never exposes plaintext)."""
    mapping = _load_raw_credentials_map(config_dir)
    status: dict[str, bool] = {}
    for prov_id in SEARCH_PROVIDER_REGISTRY:
        blob = mapping.get(prov_id, "")
        if not blob:
            status[prov_id] = False
            continue
        try:
            status[prov_id] = bool(credential_store.unprotect_secret(blob).strip())
        except Exception:
            status[prov_id] = False
    return status


# -----------------------------------------------------------------------------
# Domain Allowlist & Blocklist Normalization and Filtering
# -----------------------------------------------------------------------------
def normalize_domain_entry(raw: str) -> str:
    """Normalize a single domain string (strip scheme, path, port, leading wildcard)."""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if "://" in s:
        s = urllib.parse.urlsplit(s).hostname or ""
    else:
        s = s.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if ":" in s and not s.startswith("["):
            s = s.split(":", 1)[0]
    s = s.strip().lstrip("*.").rstrip(".")
    if not s or len(s) > 253:
        return ""
    labels = s.split(".")
    if not all(_DOMAIN_LABEL_RE.match(lbl) for lbl in labels):
        return ""
    return s


def parse_domain_filter_list(raw: str) -> tuple[list[str], list[str]]:
    """Parse comma/newline-separated domain filters into (allowlist, blocklist).

    Entries prefixed with '-' are added to blocklist; all others go to allowlist.
    """
    allowlist: list[str] = []
    blocklist: list[str] = []
    seen_allow: set[str] = set()
    seen_block: set[str] = set()
    for token in re.split(r"[,\n;]+", str(raw or "")):
        item = token.strip()
        if not item:
            continue
        is_block = item.startswith("-")
        if is_block:
            item = item[1:].strip()
        norm = normalize_domain_entry(item)
        if not norm:
            continue
        if is_block:
            if norm not in seen_block:
                seen_block.add(norm)
                blocklist.append(norm)
        else:
            if norm not in seen_allow:
                seen_allow.add(norm)
                allowlist.append(norm)
    return allowlist, blocklist


def format_domain_filter_list(
    allowlist: list[str] | None, blocklist: list[str] | None
) -> str:
    """Format allowlist and blocklist into a single comma-separated display string."""
    parts: list[str] = []
    for d in allowlist or []:
        norm = normalize_domain_entry(str(d))
        if norm:
            parts.append(norm)
    for d in blocklist or []:
        norm = normalize_domain_entry(str(d))
        if norm:
            parts.append(f"-{norm}")
    return ", ".join(parts)


def _domain_matches(host: str, rule: str) -> bool:
    return host == rule or host.endswith(f".{rule}")


def filter_results_by_domains(
    results: list[dict[str, str]],
    domain_allowlist: list[str] | None = None,
    domain_blocklist: list[str] | None = None,
) -> list[dict[str, str]]:
    """Filter search result dicts by domain allowlist and blocklist rules."""
    allow = [
        d for d in (normalize_domain_entry(x) for x in (domain_allowlist or [])) if d
    ]
    block = [
        d for d in (normalize_domain_entry(x) for x in (domain_blocklist or [])) if d
    ]
    if not allow and not block:
        return list(results)

    filtered: list[dict[str, str]] = []
    for item in results:
        url = str(item.get("url") or "").strip()
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower().rstrip(".")
        if not host:
            continue
        if block and any(_domain_matches(host, b) for b in block):
            continue
        if allow and not any(_domain_matches(host, a) for a in allow):
            continue
        filtered.append(item)
    return filtered


# -----------------------------------------------------------------------------
# Non-Secret Web Search Config Persistence (`config.json` -> `web_search`)
# -----------------------------------------------------------------------------
def _normalize_web_search_dict(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = dict(DEFAULT_WEB_SEARCH_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    prov = str(raw.get("provider") or "duckduckgo").strip().lower()
    cfg["provider"] = prov if prov in SEARCH_PROVIDER_REGISTRY else "duckduckgo"
    cfg["endpoint_url"] = str(raw.get("endpoint_url") or "").strip()
    try:
        rc = int(raw.get("result_count", DEFAULT_RESULT_COUNT))
    except (TypeError, ValueError):
        rc = DEFAULT_RESULT_COUNT
    cfg["result_count"] = max(MIN_RESULT_COUNT, min(MAX_RESULT_COUNT, rc))
    allow_raw = raw.get("domain_allowlist")
    block_raw = raw.get("domain_blocklist")
    cfg["domain_allowlist"] = (
        [d for d in (normalize_domain_entry(str(x)) for x in allow_raw) if d]
        if isinstance(allow_raw, list)
        else []
    )
    cfg["domain_blocklist"] = (
        [d for d in (normalize_domain_entry(str(x)) for x in block_raw) if d]
        if isinstance(block_raw, list)
        else []
    )
    cfg["allow_private_endpoint"] = bool(raw.get("allow_private_endpoint", False))
    cfg["fallback_to_builtin"] = bool(raw.get("fallback_to_builtin", True))
    return cfg


def get_web_search_config(config_path: str | None = None) -> dict[str, Any]:
    """Load persisted non-secret web_search settings from config.json (or defaults)."""
    try:
        user_cfg = _config.load_user_config(config_path)
        return _normalize_web_search_dict(user_cfg.get("web_search"))
    except Exception:
        return dict(DEFAULT_WEB_SEARCH_CONFIG)


_ALWAYS_BLOCKED_IPV4_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),  # RFC 1122 Unspecified / "this host"
    ipaddress.ip_network("169.254.0.0/16"),  # RFC 3927 Link-Local / Cloud Metadata
)

_ALWAYS_BLOCKED_IPV6_NETWORKS = (
    ipaddress.ip_network("::/128"),  # RFC 4291 Unspecified
    ipaddress.ip_network("fe80::/10"),  # RFC 4291 Link-Local
)


def _validate_search_resolved_ips(
    parts: urllib.parse.SplitResult,
    validated_ips: list[str],
) -> None:
    """Enforce link-local/metadata, unspecified, and loopback port rules on resolved IPs."""
    if not validated_ips:
        raise net_guard.UrlRejected("no validated IP addresses resolved")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    for raw_ip in validated_ips:
        cleaned = str(raw_ip).strip("[]").split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(cleaned)
        except ValueError as exc:
            raise net_guard.UrlRejected(
                f"invalid resolved IP '{raw_ip}': {exc}"
            ) from exc

        if isinstance(ip_obj, ipaddress.IPv6Address):
            if any(ip_obj in net for net in _ALWAYS_BLOCKED_IPV6_NETWORKS):
                raise net_guard.UrlRejected(
                    f"address {ip_obj} is link-local or unspecified and is blocked by outbound policy"
                )
            effective_ip: ipaddress.IPv4Address | ipaddress.IPv6Address = (
                ip_obj.ipv4_mapped if ip_obj.ipv4_mapped is not None else ip_obj
            )
        else:
            effective_ip = ip_obj

        if isinstance(effective_ip, ipaddress.IPv4Address) and any(
            effective_ip in net for net in _ALWAYS_BLOCKED_IPV4_NETWORKS
        ):
            raise net_guard.UrlRejected(
                f"address {ip_obj} is link-local, metadata, or unspecified and is blocked by outbound policy"
            )

        if effective_ip.is_loopback:
            forbidden, reason = net_guard.is_forbidden_loopback_port(port)
            if forbidden:
                raise net_guard.UrlRejected(reason)


def _validate_search_request_url(
    url: str,
    allow_private: bool = False,
    *,
    allow_loopback: bool = False,
    allowed_loopback_ports: Iterable[int] | None = None,
) -> tuple[urllib.parse.SplitResult, list[str]]:
    """Validate search provider URLs and resolved IPs for initial requests and redirects."""
    parts, validated_ips = net_guard.validate_url(
        url,
        allow_private=allow_private,
        allow_loopback=allow_loopback,
        allowed_loopback_ports=allowed_loopback_ports,
    )
    _validate_search_resolved_ips(parts, validated_ips)
    return parts, validated_ips


def _normalize_endpoint_origin(url: str) -> tuple[str, str, int] | None:
    """Normalize an HTTP(S) endpoint URL to (scheme, hostname, effective_port)."""
    raw = (url or "").strip()
    if not raw:
        return None
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    scheme = (parts.scheme or "").strip().lower()
    if scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").strip().lower()
    if not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, host, effective_port)


def _endpoint_matches_saved_origin(
    prov_id: str,
    target_endpoint_url: str,
    saved_cfg: dict[str, Any],
) -> bool:
    """Return True iff saved_cfg is for prov_id and target_endpoint_url shares its origin."""
    saved_prov = str(saved_cfg.get("provider") or "").strip().lower()
    if saved_prov != (prov_id or "").strip().lower():
        return False
    saved_origin = _normalize_endpoint_origin(str(saved_cfg.get("endpoint_url") or ""))
    target_origin = _normalize_endpoint_origin(target_endpoint_url)
    if saved_origin is None or target_origin is None:
        return False
    return saved_origin == target_origin


def _validate_endpoint_for_provider(
    provider_id: str,
    endpoint_url: str,
    allow_private_endpoint: bool,
) -> tuple[bool, str]:
    """Validate endpoint URL syntax and SSRF / private-network opt-in rules."""
    prov_cls = SEARCH_PROVIDER_REGISTRY.get(provider_id)
    if prov_cls is None:
        return False, f"Unknown search provider: {provider_id!r}"
    if not prov_cls.supports_endpoint_url:
        return True, ""

    ep = (endpoint_url or "").strip()
    if not ep:
        return False, f"{prov_cls.label} requires an Endpoint URL."
    if not ep.lower().startswith(("http://", "https://")):
        return False, "Endpoint URL must start with http:// or https://."

    parts = urllib.parse.urlsplit(ep)
    host = (parts.hostname or "").strip().lower()
    if not host:
        return False, "Endpoint URL must include a valid host."
    try:
        if net_guard.is_internet_enabled():
            _validate_search_request_url(ep, allow_private=allow_private_endpoint)
        else:
            parsed, ips = net_guard.validate_url_syntax_and_literal_ip(
                ep, allow_private=allow_private_endpoint
            )
            if ips:
                _validate_search_resolved_ips(parsed, ips)
            else:
                hostname = (parsed.hostname or "").rstrip(".").lower()
                if hostname == "localhost" or hostname.endswith(".localhost"):
                    port = parsed.port or (443 if parsed.scheme == "https" else 80)
                    blocked, reason = net_guard.is_forbidden_loopback_port(port)
                    if blocked:
                        raise net_guard.UrlRejected(reason)
    except net_guard.UrlRejected as exc:
        if not allow_private_endpoint:
            return (
                False,
                f"Endpoint URL '{ep}' points to a local or private network address ({exc}). "
                "Enable 'Allow local or private network endpoint' to opt in.",
            )
        return False, f"Invalid endpoint URL: {exc}"

    return True, ""


def save_web_search_config(
    settings: dict[str, Any],
    *,
    api_key: str | None = None,
    clear_api_key: bool = False,
    config_path: str | None = None,
    config_dir: str | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Validate and persist non-secret web_search config to config.json and optional secret to credential_store."""
    if not isinstance(settings, dict):
        return False, "Search settings payload must be a JSON object.", {}

    # Reject any secret keys placed directly inside settings before normalization (Threat T22)
    for k in settings:
        k_low = str(k).lower()
        for forbidden in _config.FORBIDDEN_SECRET_SUBSTRINGS:
            if forbidden in k_low:
                return (
                    False,
                    f"Forbidden secret key '{k}' rejected in search config (T22).",
                    {},
                )

    prov = str(settings.get("provider") or "duckduckgo").strip().lower()
    if prov not in SEARCH_PROVIDER_REGISTRY:
        return False, f"Unsupported search provider: {prov!r}", {}

    endpoint_url = str(settings.get("endpoint_url") or "").strip()
    allow_private = bool(settings.get("allow_private_endpoint", False))
    fallback_to_builtin = bool(settings.get("fallback_to_builtin", True))

    raw_rc = settings.get("result_count", DEFAULT_RESULT_COUNT)
    if isinstance(raw_rc, bool):
        return False, "'result_count' must be an integer between 1 and 20.", {}
    try:
        result_count = int(raw_rc)
    except (TypeError, ValueError):
        return False, "'result_count' must be an integer between 1 and 20.", {}
    if result_count < MIN_RESULT_COUNT or result_count > MAX_RESULT_COUNT:
        return (
            False,
            f"'result_count' must be between {MIN_RESULT_COUNT} and {MAX_RESULT_COUNT}.",
            {},
        )

    # Support either domain_filter_text OR explicit domain_allowlist / domain_blocklist
    if "domain_filter_text" in settings and isinstance(
        settings.get("domain_filter_text"), str
    ):
        allowlist, blocklist = parse_domain_filter_list(settings["domain_filter_text"])
    else:
        allow_raw = settings.get("domain_allowlist") or []
        block_raw = settings.get("domain_blocklist") or []
        if not isinstance(allow_raw, list) or not isinstance(block_raw, list):
            return False, "'domain_allowlist' and 'domain_blocklist' must be lists.", {}
        allowlist = [
            d for d in (normalize_domain_entry(str(x)) for x in allow_raw) if d
        ]
        blocklist = [
            d for d in (normalize_domain_entry(str(x)) for x in block_raw) if d
        ]

    prov_cls = SEARCH_PROVIDER_REGISTRY[prov]
    # Only searxng and custom_http may carry allow_private_endpoint=True
    if not prov_cls.supports_endpoint_url:
        endpoint_url = ""
        allow_private = False

    ok_ep, err_ep = _validate_endpoint_for_provider(prov, endpoint_url, allow_private)
    if not ok_ep:
        return False, err_ep, {}

    non_secret_cfg: dict[str, Any] = {
        "provider": prov,
        "endpoint_url": endpoint_url,
        "result_count": result_count,
        "domain_allowlist": allowlist,
        "domain_blocklist": blocklist,
        "allow_private_endpoint": allow_private,
        "fallback_to_builtin": fallback_to_builtin,
    }

    # Where config.json lives (computed early so we can read the previous origin).
    resolved_cfg_path = config_path or (
        os.path.join(config_dir, "config.json") if config_dir else None
    )
    try:
        user_cfg = _config.load_user_config(resolved_cfg_path)
    except Exception:
        user_cfg = {
            "schema_version": _config.SCHEMA_VERSION,
            "allowed_models": [],
            "preferred_models": {},
            "privacy_mode": "local-only",
        }
    prev_web_search = _normalize_web_search_dict(user_cfg.get("web_search"))

    # Decide whether the origin changed BEFORE writing config.json (T242).
    origin_changed = (
        prov_cls.supports_endpoint_url
        and bool(endpoint_url)
        and not _endpoint_matches_saved_origin(prov, endpoint_url, prev_web_search)
    )

    # ------------------------------------------------------------------
    # CREDENTIALS FIRST (fail fast before touching config.json, T242).
    # If any credential step fails, config.json is left untouched so the old
    # origin is never paired with a new endpoint while still holding its key.
    # ------------------------------------------------------------------
    cleared_for_origin_change = False
    if clear_api_key:
        ok_k, msg_k = clear_search_api_key(prov, config_dir=config_dir)
        if not ok_k:
            return False, msg_k, {}
    elif api_key is not None and str(api_key).strip():
        ok_k, msg_k = save_search_api_key(
            prov,
            str(api_key),
            config_dir=config_dir,
            bound_origin=origin_of(endpoint_url) if endpoint_url else None,
        )
        if not ok_k:
            return False, msg_k, {}
    elif origin_changed and bool(
        get_search_credentials_status(config_dir=config_dir).get(prov, False)
    ):
        # Origin changed with no new key: clear the old key so it cannot be
        # replayed against the new origin (T242).
        ok_k, msg_k = clear_search_api_key(prov, config_dir=config_dir)
        if not ok_k:
            return False, msg_k, {}
        cleared_for_origin_change = True

    # ------------------------------------------------------------------
    # ONLY NOW persist the new config.json (T242).
    # ------------------------------------------------------------------
    user_cfg["web_search"] = non_secret_cfg
    try:
        _config.save_user_config(user_cfg, config_path=resolved_cfg_path)
    except ValueError as exc:
        return False, str(exc), {}

    msg = f"Web search settings saved ({prov_cls.label})."
    if cleared_for_origin_change:
        msg += (
            " Previous stored API key was cleared because the endpoint origin changed."
        )

    return (
        True,
        msg,
        get_public_search_config(config_path=resolved_cfg_path, config_dir=config_dir),
    )


def get_public_search_config(
    config_path: str | None = None, config_dir: str | None = None
) -> dict[str, Any]:
    """Return UI-safe search config with boolean has_api_key flags (never plaintext secrets)."""
    resolved_cfg_path = config_path or (
        os.path.join(config_dir, "config.json") if config_dir else None
    )
    cfg = get_web_search_config(config_path=resolved_cfg_path)
    prov = cfg["provider"]
    prov_cls = SEARCH_PROVIDER_REGISTRY[prov]
    cred_status = get_search_credentials_status(config_dir=config_dir)
    return {
        **cfg,
        "provider_label": prov_cls.label,
        "requires_api_key": prov_cls.requires_api_key,
        "supports_endpoint_url": prov_cls.supports_endpoint_url,
        "domain_filter_text": format_domain_filter_list(
            cfg["domain_allowlist"], cfg["domain_blocklist"]
        ),
        "has_api_key": bool(cred_status.get(prov, False)),
        "provider_keys": cred_status,
    }


# -----------------------------------------------------------------------------
# SearchProvider Interface & Implementations
# -----------------------------------------------------------------------------
def _guarded_json_request(
    req: urllib.request.Request,
    *,
    timeout: float,
    allow_private: bool,
    allow_redirects: bool = False,
) -> Any:
    """Execute an HTTP request through net_guard with bounded JSON decoding."""
    if not net_guard.is_internet_enabled():
        raise SearchProviderError(
            "Internet access is disabled in HUGUR settings (offline air-gap mode)."
        )
    effective_allow_redirects = False if allow_private else bool(allow_redirects)
    try:
        with net_guard.guarded_urlopen(
            req,
            timeout=timeout,
            allow_private=allow_private,
            allow_redirects=effective_allow_redirects,
            allow_loopback=False,
            validator=_validate_search_request_url,
        ) as resp:
            raw_bytes, truncated = net_guard.read_bounded(
                resp, max_bytes=MAX_RESPONSE_BYTES
            )
            if truncated:
                raise SearchProviderError(
                    f"Search response exceeded maximum size ({MAX_RESPONSE_BYTES} bytes)."
                )
            text = raw_bytes.decode("utf-8", errors="replace").strip()
            if not text:
                return {}
            return json.loads(text)
    except net_guard.OfflineModeRejected as exc:
        raise SearchProviderError(str(exc)) from exc
    except net_guard.UrlRejected as exc:
        raise SearchProviderError(f"Blocked by outbound URL policy: {exc}") from exc
    except urllib.error.HTTPError as exc:
        status = getattr(exc, "code", 0)
        if status in (401, 403):
            raise SearchProviderError(
                f"Authentication failed (HTTP {status}). Verify your API key."
            ) from exc
        if status == 429:
            raise SearchProviderError(
                "Search provider rate limit reached (HTTP 429)."
            ) from exc
        raise SearchProviderError(f"Search provider returned HTTP {status}.") from exc
    except urllib.error.URLError as exc:
        raise SearchProviderError(
            f"Unable to reach search provider: {exc.reason}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise SearchProviderError(
            f"Search provider returned invalid JSON: {exc}"
        ) from exc


def _normalize_result(
    title: Any, url: Any, snippet: Any, source: str
) -> dict[str, str] | None:
    u = str(url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return None
    t = re.sub(r"\s+", " ", str(title or "")).strip() or u
    s = re.sub(r"\s+", " ", str(snippet or "")).strip()
    if not s:
        s = t
    return {
        "title": t[:300],
        "url": u,
        "snippet": s[:800],
        "source": source,
    }


class SearchProvider(ABC):
    """Abstract base class for pluggable HUGUR web search providers."""

    name: str = ""
    label: str = ""
    requires_api_key: bool = False
    supports_endpoint_url: bool = False
    endpoint_placeholder: str = ""

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        """Execute a search query and return normalized result dicts."""


class DuckDuckGoLiteProvider(SearchProvider):
    name = "duckduckgo"
    label = "DuckDuckGo Lite (Built-in)"
    requires_api_key = False
    supports_endpoint_url = False

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        if not net_guard.is_internet_enabled():
            raise SearchProviderError(
                "Internet access is disabled in HUGUR settings (offline air-gap mode)."
            )
        fn = _duckduckgo_search_fn
        if fn is None:
            mod = importlib.import_module("research.internet_service")
            fn = mod.search_duckduckgo_lite
        return fn(query, max_results=max_results, timeout=timeout)


class SearXNGProvider(SearchProvider):
    name = "searxng"
    label = "SearXNG (Self-Hosted)"
    requires_api_key = False
    supports_endpoint_url = True
    endpoint_placeholder = "http://127.0.0.1:8080/search"

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        cfg = config or {}
        ep = str(cfg.get("endpoint_url") or "").strip()
        allow_private = bool(cfg.get("allow_private_endpoint", False))
        ok_ep, err_ep = _validate_endpoint_for_provider(self.name, ep, allow_private)
        if not ok_ep:
            raise SearchProviderError(err_ep)

        parsed = urllib.parse.urlsplit(ep)
        path = parsed.path or "/search"
        if path == "/":
            path = "/search"
        q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        q_dict = dict(q_pairs)
        q_dict["q"] = query
        q_dict["format"] = "json"
        target_url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, path, urllib.parse.urlencode(q_dict), "")
        )

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(target_url, headers=headers, method="GET")
        data = _guarded_json_request(req, timeout=timeout, allow_private=allow_private)
        raw_items = data.get("results", []) if isinstance(data, dict) else []
        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            norm = _normalize_result(
                item.get("title"),
                item.get("url"),
                item.get("content") or item.get("snippet") or "",
                "SearXNG",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


class BraveSearchProvider(SearchProvider):
    name = "brave"
    label = "Brave Search"
    requires_api_key = True
    supports_endpoint_url = False

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        if not api_key:
            raise SearchProviderError("Brave Search requires an API key.")
        params = urllib.parse.urlencode(
            {"q": query, "count": max(1, min(max_results, MAX_RESULT_COUNT))}
        )
        url = f"https://api.search.brave.com/res/v1/web/search?{params}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "X-Subscription-Token": api_key,
            },
            method="GET",
        )
        data = _guarded_json_request(req, timeout=timeout, allow_private=False)
        raw_items = (
            data.get("web", {}).get("results", []) if isinstance(data, dict) else []
        )
        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            norm = _normalize_result(
                item.get("title"),
                item.get("url"),
                item.get("description") or item.get("snippet") or "",
                "Brave Search",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


class TavilySearchProvider(SearchProvider):
    name = "tavily"
    label = "Tavily"
    requires_api_key = True
    supports_endpoint_url = False

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        if not api_key:
            raise SearchProviderError("Tavily requires an API key.")
        payload = json.dumps(
            {
                "api_key": api_key,
                "query": query,
                "max_results": max(1, min(max_results, MAX_RESULT_COUNT)),
                "search_depth": "basic",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.tavily.com/search",
            data=payload,
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        data = _guarded_json_request(req, timeout=timeout, allow_private=False)
        raw_items = data.get("results", []) if isinstance(data, dict) else []
        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            norm = _normalize_result(
                item.get("title"),
                item.get("url"),
                item.get("content") or item.get("snippet") or "",
                "Tavily",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


class ExaSearchProvider(SearchProvider):
    name = "exa"
    label = "Exa"
    requires_api_key = True
    supports_endpoint_url = False

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        if not api_key:
            raise SearchProviderError("Exa requires an API key.")
        payload = json.dumps(
            {
                "query": query,
                "numResults": max(1, min(max_results, MAX_RESULT_COUNT)),
                "contents": {"text": {"maxCharacters": 800}},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.exa.ai/search",
            data=payload,
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-api-key": api_key,
            },
            method="POST",
        )
        data = _guarded_json_request(req, timeout=timeout, allow_private=False)
        raw_items = data.get("results", []) if isinstance(data, dict) else []
        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            highlights = item.get("highlights")
            hl_text = (
                " ".join(str(h) for h in highlights if h)
                if isinstance(highlights, list)
                else ""
            )
            snippet = item.get("text") or item.get("summary") or hl_text or ""
            norm = _normalize_result(
                item.get("title"),
                item.get("url"),
                snippet,
                "Exa",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


class KagiSearchProvider(SearchProvider):
    name = "kagi"
    label = "Kagi"
    requires_api_key = True
    supports_endpoint_url = False

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        if not api_key:
            raise SearchProviderError("Kagi requires an API key.")
        params = urllib.parse.urlencode(
            {"q": query, "limit": max(1, min(max_results, MAX_RESULT_COUNT))}
        )
        url = f"https://kagi.com/api/v0/search?{params}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Authorization": f"Bot {api_key}",
            },
            method="GET",
        )
        data = _guarded_json_request(req, timeout=timeout, allow_private=False)
        raw_items = data.get("data", []) if isinstance(data, dict) else []
        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            if item.get("t", 0) != 0:
                continue
            norm = _normalize_result(
                item.get("title"),
                item.get("url"),
                item.get("snippet") or "",
                "Kagi",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


class CustomHTTPSearchProvider(SearchProvider):
    """Open WebUI external search provider POST contract with optional Bearer auth."""

    name = "custom_http"
    label = "Custom HTTP"
    requires_api_key = False
    supports_endpoint_url = True
    endpoint_placeholder = "https://search.example.com/api/search"

    def search(
        self,
        query: str,
        *,
        max_results: int = DEFAULT_RESULT_COUNT,
        timeout: float = 6.0,
        config: dict[str, Any] | None = None,
        api_key: str = "",
    ) -> list[dict[str, str]]:
        cfg = config or {}
        ep = str(cfg.get("endpoint_url") or "").strip()
        allow_private = bool(cfg.get("allow_private_endpoint", False))
        ok_ep, err_ep = _validate_endpoint_for_provider(self.name, ep, allow_private)
        if not ok_ep:
            raise SearchProviderError(err_ep)

        payload = json.dumps(
            {
                "query": query,
                "count": max(1, min(max_results, MAX_RESULT_COUNT)),
            }
        ).encode("utf-8")
        headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(ep, data=payload, headers=headers, method="POST")
        data = _guarded_json_request(req, timeout=timeout, allow_private=allow_private)
        if isinstance(data, list):
            raw_items = data
        elif isinstance(data, dict):
            raw_items = (
                data.get("results") or data.get("items") or data.get("data") or []
            )
        else:
            raw_items = []

        results: list[dict[str, str]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            norm = _normalize_result(
                item.get("title"),
                item.get("link") or item.get("url"),
                item.get("snippet")
                or item.get("content")
                or item.get("description")
                or "",
                "Custom HTTP Search",
            )
            if norm:
                results.append(norm)
            if len(results) >= max_results:
                break
        return results


SEARCH_PROVIDER_REGISTRY: dict[str, type[SearchProvider]] = {
    "duckduckgo": DuckDuckGoLiteProvider,
    "searxng": SearXNGProvider,
    "brave": BraveSearchProvider,
    "tavily": TavilySearchProvider,
    "exa": ExaSearchProvider,
    "kagi": KagiSearchProvider,
    "custom_http": CustomHTTPSearchProvider,
}


def get_search_provider(name: str) -> SearchProvider:
    """Instantiate a registered SearchProvider by name."""
    key = (name or "duckduckgo").strip().lower()
    cls = SEARCH_PROVIDER_REGISTRY.get(key)
    if cls is None:
        raise SearchProviderError(f"Unknown search provider: {name!r}")
    return cls()


def list_search_providers() -> list[dict[str, Any]]:
    """Return UI metadata for all registered search providers."""
    out: list[dict[str, Any]] = []
    for key, cls in SEARCH_PROVIDER_REGISTRY.items():
        out.append(
            {
                "id": key,
                "label": cls.label,
                "requires_api_key": cls.requires_api_key,
                "supports_endpoint_url": cls.supports_endpoint_url,
                "endpoint_placeholder": cls.endpoint_placeholder,
            }
        )
    return out


def execute_provider_search(
    query: str,
    *,
    max_results: int | None = None,
    timeout: float = 6.0,
    config: dict[str, Any] | None = None,
    api_key: str | None = None,
    allow_stored_key: bool = True,
    config_path: str | None = None,
    config_dir: str | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Dispatch a search query through the configured provider and apply domain filters."""
    cfg = (
        _normalize_web_search_dict(config)
        if config is not None
        else get_web_search_config(config_path=config_path)
    )
    prov_id = cfg["provider"]
    provider = get_search_provider(prov_id)
    effective_max = (
        max(MIN_RESULT_COUNT, min(MAX_RESULT_COUNT, int(max_results)))
        if max_results is not None
        else cfg["result_count"]
    )
    explicit_key = api_key.strip() if isinstance(api_key, str) else ""
    if explicit_key:
        resolved_key = explicit_key
    elif allow_stored_key:
        resolved_key = get_search_api_key(
            prov_id,
            config_dir=config_dir,
            endpoint_origin=origin_of(cfg.get("endpoint_url", "")),
        )
    else:
        resolved_key = ""

    # Fetch slightly more if domain filtering is active so we can still fill effective_max
    fetch_count = (
        min(MAX_RESULT_COUNT, max(effective_max, effective_max * 2))
        if (cfg["domain_allowlist"] or cfg["domain_blocklist"])
        else effective_max
    )
    raw_results = provider.search(
        query,
        max_results=fetch_count,
        timeout=timeout,
        config=cfg,
        api_key=resolved_key,
    )
    filtered = filter_results_by_domains(
        raw_results,
        domain_allowlist=cfg["domain_allowlist"],
        domain_blocklist=cfg["domain_blocklist"],
    )
    return filtered[:effective_max], cfg


def test_search_provider(
    settings: dict[str, Any] | None = None,
    *,
    api_key: str | None = None,
    query: str = "python documentation",
    timeout: float = 6.0,
    config_path: str | None = None,
    config_dir: str | None = None,
) -> dict[str, Any]:
    """Run a bounded live test query against unsaved or saved search settings."""
    if not net_guard.is_internet_enabled():
        return {
            "success": False,
            "provider": (settings or {}).get("provider") or "duckduckgo",
            "provider_label": "",
            "latency_ms": 0,
            "result_count": 0,
            "sample_results": [],
            "error": "Internet access is disabled in HUGUR settings (offline air-gap mode).",
        }

    resolved_cfg_path = config_path or (
        os.path.join(config_dir, "config.json") if config_dir else None
    )
    base_cfg = get_web_search_config(config_path=resolved_cfg_path)
    merged = dict(base_cfg)
    if isinstance(settings, dict):
        if "provider" in settings:
            merged["provider"] = (
                str(settings.get("provider") or "duckduckgo").strip().lower()
            )
        if "endpoint_url" in settings:
            merged["endpoint_url"] = str(settings.get("endpoint_url") or "").strip()
        if "result_count" in settings:
            try:
                merged["result_count"] = max(
                    MIN_RESULT_COUNT,
                    min(
                        MAX_RESULT_COUNT,
                        int(settings.get("result_count") or DEFAULT_RESULT_COUNT),
                    ),
                )
            except (TypeError, ValueError):
                pass
        if "allow_private_endpoint" in settings:
            merged["allow_private_endpoint"] = bool(
                settings.get("allow_private_endpoint")
            )
        if "fallback_to_builtin" in settings:
            merged["fallback_to_builtin"] = bool(settings.get("fallback_to_builtin"))
        if "domain_filter_text" in settings and isinstance(
            settings.get("domain_filter_text"), str
        ):
            al, bl = parse_domain_filter_list(settings["domain_filter_text"])
            merged["domain_allowlist"] = al
            merged["domain_blocklist"] = bl
        else:
            if isinstance(settings.get("domain_allowlist"), list):
                merged["domain_allowlist"] = settings["domain_allowlist"]
            if isinstance(settings.get("domain_blocklist"), list):
                merged["domain_blocklist"] = settings["domain_blocklist"]

    prov_id = merged["provider"]
    if prov_id not in SEARCH_PROVIDER_REGISTRY:
        return {
            "success": False,
            "provider": prov_id,
            "provider_label": prov_id,
            "latency_ms": 0,
            "result_count": 0,
            "sample_results": [],
            "error": f"Unsupported search provider: {prov_id!r}",
        }

    prov_cls = SEARCH_PROVIDER_REGISTRY[prov_id]
    explicit_key = api_key.strip() if isinstance(api_key, str) else ""
    allow_stored_key = True
    if prov_cls.supports_endpoint_url and not explicit_key:
        allow_stored_key = _endpoint_matches_saved_origin(
            prov_id, str(merged.get("endpoint_url") or ""), base_cfg
        )

    test_query = (query or "").strip() or "python documentation"
    test_count = min(merged["result_count"], 5)
    t0 = time.monotonic()
    try:
        results, _ = execute_provider_search(
            test_query,
            max_results=test_count,
            timeout=timeout,
            config=merged,
            api_key=api_key,
            allow_stored_key=allow_stored_key,
            config_path=resolved_cfg_path,
            config_dir=config_dir,
        )
        latency_ms = max(1, int(round((time.monotonic() - t0) * 1000)))
        return {
            "success": True,
            "provider": prov_id,
            "provider_label": prov_cls.label,
            "latency_ms": latency_ms,
            "result_count": len(results),
            "sample_results": results[:3],
            "message": f"{prov_cls.label} verified ({len(results)} result{'s' if len(results) != 1 else ''}, {latency_ms} ms).",
        }
    except SearchProviderError as exc:
        latency_ms = max(1, int(round((time.monotonic() - t0) * 1000)))
        return {
            "success": False,
            "provider": prov_id,
            "provider_label": prov_cls.label,
            "latency_ms": latency_ms,
            "result_count": 0,
            "sample_results": [],
            "error": str(exc),
        }
