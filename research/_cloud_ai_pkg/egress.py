"""Internal egress submodule for research.cloud_ai."""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from research._cloud_ai_pkg.catalog import CLOUD_PROVIDERS
from research._cloud_ai_pkg.config import load_cloud_config, save_cloud_config
from research.net_guard import (
    SENSITIVE_REDIRECT_HEADERS as _SENSITIVE_REDIRECT_HEADERS,  # noqa: F401
)
from research.net_guard import (
    NoRedirect as _NoRedirect,  # noqa: F401
)
from research.net_guard import (
    OfflineModeRejected,
    UrlRejected,
    _get_blocked_bridge_port,  # noqa: F401
    guarded_urlopen,
    is_forbidden_loopback_port,
    is_loopback_url,
    validate_url,
)

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


USER_AGENT = "PersonalAgenticAI/1.2 (Universal Cloud LLM Pool; Windows x64)"

_IPV4_THIS_HOST_NET = ipaddress.ip_network("0.0.0.0/8")

_CLOUDFLARE_ACCOUNT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")

_ENDPOINT_PLACEHOLDER_RE = re.compile(r"\{([^{}]+)\}")

_OFFLINE_MODE_ERROR = "Internet access is disabled in settings (Offline Mode active)."


def _guarded_urlopen(
    req_or_url: Any,
    timeout: float = 45.0,
    allow_private: bool = False,
    allow_redirects: bool = True,
    redirect_allow_private: bool | None = None,
    allow_loopback: bool = False,
    *,
    redirect_allow_loopback: bool = False,
    allowed_loopback_ports: Iterable[int] | None = None,
) -> Any:
    """Validate URL via net_guard and enforce offline air-gap policy before opening."""
    return guarded_urlopen(
        req_or_url,
        timeout=timeout,
        allow_private=allow_private,
        allow_redirects=allow_redirects,
        redirect_allow_private=redirect_allow_private,
        allow_loopback=allow_loopback,
        validator=validate_url,
        redirect_allow_loopback=redirect_allow_loopback,
        allowed_loopback_ports=allowed_loopback_ports,
    )


def _is_gemini_endpoint(endpoint: str) -> bool:
    return (
        urlsplit(endpoint or "").hostname or ""
    ).lower() == "generativelanguage.googleapis.com"


def _is_openai_image_endpoint(endpoint: str) -> bool:
    parsed = urlsplit(endpoint or "")
    host = (parsed.hostname or "").lower()
    return (
        host == "openai.com"
        or host.endswith(".openai.com")
        or parsed.path.rstrip("/").endswith("/images/generations")
    )


def _is_unconditionally_blocked_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return _is_unconditionally_blocked_ip(ip.ipv4_mapped)
    if ip.is_link_local or ip.is_unspecified:
        return True
    if ip.version == 4 and ip in _IPV4_THIS_HOST_NET:
        return True
    return False


DEFAULT_VETTED_LOOPBACK_PORTS: tuple[int, ...] = (
    11434,
    3001,
    1234,
    1337,
    8000,
    8080,
    10000,
)

_DISCOVER_MODELS_MAX_BYTES = 1024 * 1024  # 1 MiB cap for /models responses

_DISCOVER_MODELS_TIMEOUT_SEC = 12.0


def _extract_loopback_port(url: str) -> int | None:
    """Extract canonical port if URL syntactically targets loopback, else None."""
    clean = (url or "").strip()
    if not clean or not is_loopback_url(clean):
        return None
    try:
        parts = urlsplit(clean)
        return (
            parts.port
            if parts.port is not None
            else (443 if parts.scheme.lower() == "https" else 80)
        )
    except ValueError:
        return None


def get_trusted_loopback_ports(cfg: dict[str, Any] | None = None) -> list[int]:
    """Return sanitized list of user-approved custom loopback ports from cloud_ai.json."""
    if cfg is None:
        cfg = load_cloud_config()
    raw = cfg.get("trusted_loopback_ports", []) if isinstance(cfg, dict) else []
    if not isinstance(raw, list):
        return []
    trusted: list[int] = []
    for item in raw:
        try:
            p = int(item)
        except (TypeError, ValueError):
            continue
        forbidden, _ = is_forbidden_loopback_port(p)
        if not forbidden and p not in trusted:
            trusted.append(p)
    trusted.sort()
    return trusted


def add_trusted_loopback_port(port: int) -> list[int]:
    """Persist a user-approved custom non-privileged loopback port in cloud_ai.json."""
    forbidden, reason = is_forbidden_loopback_port(port)
    if forbidden:
        raise UrlRejected(reason)
    p = int(port)
    cfg = load_cloud_config()
    trusted = get_trusted_loopback_ports(cfg=cfg)
    if p not in trusted:
        trusted.append(p)
        trusted.sort()
        cfg["trusted_loopback_ports"] = trusted
        save_cloud_config(cfg)
    return trusted


def get_allowed_loopback_ports(
    cfg: dict[str, Any] | None = None,
    extra_port: int | None = None,
) -> tuple[int, ...]:
    """Return effective allowlist of standard vetted + user-trusted loopback ports."""
    ports: list[int] = []
    for p in DEFAULT_VETTED_LOOPBACK_PORTS:
        forbidden, _ = is_forbidden_loopback_port(p)
        if not forbidden and p not in ports:
            ports.append(p)
    for p in get_trusted_loopback_ports(cfg=cfg):
        if p not in ports:
            ports.append(p)
    if extra_port is not None:
        forbidden, _ = is_forbidden_loopback_port(extra_port)
        if not forbidden and int(extra_port) not in ports:
            ports.append(int(extra_port))
    return tuple(ports)


def _is_vetted_loopback_candidate(
    url: str,
    allowed_ports: Iterable[int] | None = None,
) -> bool:
    """Return True if URL syntactically targets loopback on vetted or user-trusted inference ports."""
    port = _extract_loopback_port(url)
    if port is None:
        return False
    forbidden, _ = is_forbidden_loopback_port(port)
    if forbidden:
        return False
    ports = (
        tuple(allowed_ports)
        if allowed_ports is not None
        else get_allowed_loopback_ports()
    )
    return port in ports


def _is_vetted_loopback_url(
    url: str,
    allowed_ports: Iterable[int] | None = None,
) -> bool:
    """Return True only if URL resolves strictly to loopback on vetted or user-trusted inference ports."""
    clean = (url or "").strip()
    ports = (
        tuple(allowed_ports)
        if allowed_ports is not None
        else get_allowed_loopback_ports()
    )
    allow_loopback = _is_vetted_loopback_candidate(clean, allowed_ports=ports)
    try:
        parts, raw_ips = (
            validate_url(clean, allow_private=True, allow_loopback=True)
            if allow_loopback
            else validate_url(clean, allow_private=True)
        )
        resolved_ips = [ipaddress.ip_address(ip_str) for ip_str in raw_ips]
        port = (
            parts.port
            if parts.port is not None
            else (443 if parts.scheme.lower() == "https" else 80)
        )
        forbidden, _ = is_forbidden_loopback_port(port)
        return (
            bool(resolved_ips)
            and all(ip.is_loopback for ip in resolved_ips)
            and not forbidden
            and port in ports
        )
    except Exception:
        return False


def _validate_cloud_endpoint_url(
    url: str,
    allow_private: bool = False,
    trust_loopback_port: bool = False,
) -> str:
    """Validate a cloud or vetted local inference endpoint URL against SSRF rules."""
    clean = (url or "").strip()
    if not clean:
        raise UrlRejected("empty URL")

    loopback_port = _extract_loopback_port(clean)
    if loopback_port is not None:
        forbidden, reason = is_forbidden_loopback_port(loopback_port)
        if forbidden:
            raise UrlRejected(reason)

    allowed_ports = get_allowed_loopback_ports(
        extra_port=loopback_port
        if (trust_loopback_port and loopback_port is not None)
        else None
    )
    allow_loopback = _is_vetted_loopback_candidate(clean, allowed_ports=allowed_ports)
    parts, raw_ips = (
        validate_url(clean, allow_private=True, allow_loopback=True)
        if allow_loopback
        else validate_url(clean, allow_private=True)
    )
    resolved_ips = [ipaddress.ip_address(ip_str) for ip_str in raw_ips]
    for ip in resolved_ips:
        if _is_unconditionally_blocked_ip(ip):
            raise UrlRejected(f"address {ip} is blocked by outbound policy")

    port = (
        parts.port
        if parts.port is not None
        else (443 if parts.scheme.lower() == "https" else 80)
    )
    if all(ip.is_loopback for ip in resolved_ips):
        forbidden, reason = is_forbidden_loopback_port(port)
        if forbidden:
            raise UrlRejected(reason)

    is_vetted_loopback = (
        all(ip.is_loopback for ip in resolved_ips) and port in allowed_ports
    )

    if not is_vetted_loopback and not is_internet_enabled():
        raise OfflineModeRejected(
            "Internet access is disabled (offline mode): outbound request blocked"
        )

    if not is_vetted_loopback and not allow_private:
        validate_url(clean, allow_private=False)
        if parts.scheme.lower() != "https":
            raise UrlRejected("remote cloud endpoints must use https://")

    return clean


def _resolve_provider_endpoint(
    endpoint: str, provider: str = ""
) -> tuple[str, str | None]:
    """Format provider endpoint templates (e.g. Cloudflare {account_id}) and reject unresolved placeholders."""
    clean = (endpoint or "").strip()
    prov_label = (provider or "").strip().lower() or "custom"
    if not clean:
        return "", f"Missing endpoint for provider '{prov_label}'."

    if "{account_id}" in clean:
        cf_acct = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
        if not cf_acct:
            return (
                "",
                "Cloudflare Workers AI requires CLOUDFLARE_ACCOUNT_ID to be set.",
            )
        if not _CLOUDFLARE_ACCOUNT_ID_RE.fullmatch(cf_acct):
            return (
                "",
                "Invalid CLOUDFLARE_ACCOUNT_ID format (expected 8-64 alphanumeric, '_' or '-' characters).",
            )
        clean = clean.replace("{account_id}", cf_acct)

    unresolved = _ENDPOINT_PLACEHOLDER_RE.search(clean)
    if unresolved:
        return (
            "",
            f"Endpoint for provider '{prov_label}' contains unresolved placeholder '{unresolved.group(0)}'.",
        )

    return clean, None


def _effective_url_port(parts: urllib.parse.SplitResult) -> int | None:
    """Return explicit port or default HTTP/HTTPS port for a parsed URL."""
    try:
        if parts.port is not None:
            return parts.port
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _endpoint_matches_canonical_provider(ep: str, prov: str) -> bool:
    """Return True only when ep strictly matches the canonical scheme, host, and port of prov."""
    prov_id = (prov or "").strip().lower()
    if not prov_id or prov_id == "custom" or prov_id not in CLOUD_PROVIDERS:
        return False

    canonical_raw = (CLOUD_PROVIDERS[prov_id].get("endpoint") or "").strip()
    if not canonical_raw:
        return False

    canonical_ep, ep_err = _resolve_provider_endpoint(canonical_raw, provider=prov_id)
    if ep_err or not canonical_ep:
        return False

    try:
        ep_parts = urlsplit((ep or "").strip())
        can_parts = urlsplit(canonical_ep)
    except ValueError:
        return False

    if ep_parts.username is not None or ep_parts.password is not None:
        return False

    ep_scheme = (ep_parts.scheme or "").lower()
    can_scheme = (can_parts.scheme or "").lower()
    ep_host = (ep_parts.hostname or "").lower()
    can_host = (can_parts.hostname or "").lower()
    ep_port = _effective_url_port(ep_parts)
    can_port = _effective_url_port(can_parts)

    return bool(
        ep_scheme
        and can_scheme
        and ep_host
        and can_host
        and ep_port is not None
        and can_port is not None
        and ep_scheme == can_scheme
        and ep_host == can_host
        and ep_port == can_port
    )
