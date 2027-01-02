"""Internal discovery submodule for research.cloud_ai."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from research._cloud_ai_pkg.catalog import CLOUD_PROVIDERS, VIRTUAL_MODELS
from research._cloud_ai_pkg.config import (
    get_provider_key,
    get_provider_keys,
    load_cloud_config,
)
from research._cloud_ai_pkg.egress import (
    _DISCOVER_MODELS_MAX_BYTES,
    _DISCOVER_MODELS_TIMEOUT_SEC,
    _OFFLINE_MODE_ERROR,
    USER_AGENT,
    _endpoint_matches_canonical_provider,
    _extract_loopback_port,
    _guarded_urlopen,
    _is_gemini_endpoint,
    _is_openai_image_endpoint,
    _is_vetted_loopback_candidate,
    _is_vetted_loopback_url,
    _resolve_provider_endpoint,
    _validate_cloud_endpoint_url,
    add_trusted_loopback_port,
    get_allowed_loopback_ports,
)
from research._cloud_ai_pkg.inference import _execute_single_cloud_request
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
    is_forbidden_loopback_port,
)
from research.net_guard import (
    read_bounded as _read_bounded,
)
from research.quota_engine import QuotaLedger

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


def _infer_provider_from_url(provider_url: str) -> str:
    """Infer known provider key from an endpoint URL host if possible."""
    host = (urlsplit(provider_url or "").hostname or "").lower()
    if not host:
        return "custom"
    for p_id, meta in CLOUD_PROVIDERS.items():
        ep = meta.get("endpoint") or ""
        if ep and (urlsplit(ep).hostname or "").lower() == host:
            return p_id
    return "custom"


def _normalize_models_url(endpoint: str) -> str:
    """Normalize an OpenAI-compatible or Gemini base/completions URL to its /models endpoint."""
    base = (endpoint or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base[: -len("/chat/completions")] + "/models"
    if base.endswith("/images/generations"):
        return base[: -len("/images/generations")] + "/models"
    if base.endswith("/models"):
        return base
    return base + "/models"


def _parse_discovered_models_payload(payload: Any) -> list[str]:
    """Extract sorted unique model IDs from OpenAI `data[].id` or Gemini `models[].name` payloads."""
    found: set[str] = set()
    if isinstance(payload, dict):
        data_items = payload.get("data")
        if isinstance(data_items, list):
            for item in data_items:
                if isinstance(item, dict):
                    mid = str(item.get("id") or item.get("name") or "").strip()
                    if mid:
                        found.add(mid)
                elif isinstance(item, str) and item.strip():
                    found.add(item.strip())
        models_items = payload.get("models")
        if isinstance(models_items, list):
            for item in models_items:
                if isinstance(item, dict):
                    raw_name = str(item.get("name") or item.get("id") or "").strip()
                    if raw_name.startswith("models/"):
                        raw_name = raw_name[len("models/") :].strip()
                    if raw_name:
                        found.add(raw_name)
                elif isinstance(item, str) and item.strip():
                    raw_name = item.strip()
                    if raw_name.startswith("models/"):
                        raw_name = raw_name[len("models/") :].strip()
                    if raw_name:
                        found.add(raw_name)
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
                if mid:
                    found.add(mid)
            elif isinstance(item, str) and item.strip():
                found.add(item.strip())
    return sorted(found)


def discover_provider_models(
    provider_url: str,
    api_key: str | None = None,
    provider: str = "",
    trust_loopback_port: bool = False,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Query GET <base>/models to discover available models from a cloud or local server."""
    raw_url = (provider_url or "").strip()
    prov = (provider or "").strip().lower()
    if not raw_url:
        return {
            "success": False,
            "error": "Provider / Base URL is required.",
            "models": [],
            "latency_sec": 0.0,
        }

    ep, ep_err = _resolve_provider_endpoint(raw_url, provider=prov)
    if ep_err:
        return {
            "success": False,
            "error": ep_err,
            "models": [],
            "latency_sec": 0.0,
        }

    loopback_port = _extract_loopback_port(ep)
    trusted_port_added: int | None = None
    if loopback_port is not None:
        forbidden, reason = is_forbidden_loopback_port(loopback_port)
        if forbidden:
            return {
                "success": False,
                "error": reason,
                "code": "forbidden_port",
                "loopback_port": loopback_port,
                "models": [],
                "latency_sec": 0.0,
            }
        current_allowed = get_allowed_loopback_ports()
        if loopback_port not in current_allowed:
            if not trust_loopback_port:
                return {
                    "success": False,
                    "error": (
                        f"Loopback port {loopback_port} is not in the default local server allowlist. "
                        f"Enable 'Trust custom localhost port' to connect to port {loopback_port}."
                    ),
                    "needs_loopback_trust": True,
                    "loopback_port": loopback_port,
                    "models": [],
                    "latency_sec": 0.0,
                }
            add_trusted_loopback_port(loopback_port)
            trusted_port_added = loopback_port

    models_url = _normalize_models_url(ep)
    try:
        target_url = _validate_cloud_endpoint_url(
            models_url,
            allow_private=allow_private,
            trust_loopback_port=trust_loopback_port,
        )
    except OfflineModeRejected:
        return {
            "success": False,
            "error": _OFFLINE_MODE_ERROR,
            "models": [],
            "latency_sec": 0.0,
        }
    except UrlRejected as exc:
        return {
            "success": False,
            "error": f"URL rejected by outbound policy: {exc}",
            "models": [],
            "latency_sec": 0.0,
        }

    if not prov or prov == "custom":
        inferred = _infer_provider_from_url(target_url)
        prov = inferred if inferred != "custom" else "custom"

    is_canonical_endpoint = _endpoint_matches_canonical_provider(target_url, prov)
    is_loopback_gateway = _is_vetted_loopback_candidate(target_url)
    explicit_key = (api_key or "").strip()
    can_use_stored_key = (
        not explicit_key
        and not is_loopback_gateway
        and is_canonical_endpoint
        and prov in CLOUD_PROVIDERS
    )
    if (
        not explicit_key
        and not is_loopback_gateway
        and not is_canonical_endpoint
        and prov in CLOUD_PROVIDERS
        and prov != "custom"
    ):
        return {
            "success": False,
            "error": (
                f"Refusing to send stored '{prov}' API key to non-canonical endpoint '{target_url}'. "
                "Provide an explicit API key to discover models on a custom endpoint."
            ),
            "models": [],
            "latency_sec": 0.0,
        }

    k = explicit_key or (
        (get_provider_key(prov) or "").strip() if can_use_stored_key else ""
    )
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    is_gemini = _is_gemini_endpoint(target_url)
    if k and k != "zero-key-open":
        if is_gemini:
            req_headers["x-goog-api-key"] = k
        else:
            req_headers["Authorization"] = f"Bearer {k}"

    req = urllib.request.Request(target_url, headers=req_headers, method="GET")
    allowed_ports = get_allowed_loopback_ports()
    is_vetted_loopback = _is_vetted_loopback_url(
        target_url, allowed_ports=allowed_ports
    )
    t0 = time.time()
    try:
        with _guarded_urlopen(
            req,
            timeout=_DISCOVER_MODELS_TIMEOUT_SEC,
            allow_private=allow_private or is_vetted_loopback,
            redirect_allow_private=False,
            allow_loopback=is_vetted_loopback,
            redirect_allow_loopback=is_vetted_loopback,
            allowed_loopback_ports=allowed_ports if is_vetted_loopback else None,
        ) as resp:
            raw_bytes, truncated = _read_bounded(resp, _DISCOVER_MODELS_MAX_BYTES)
            elapsed = round(time.time() - t0, 3)
            if truncated:
                return {
                    "success": False,
                    "error": "Model discovery response exceeded 1 MiB limit. Enter the model ID manually.",
                    "models": [],
                    "latency_sec": elapsed,
                }
            try:
                parsed_json = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                return {
                    "success": False,
                    "error": "Endpoint did not return valid JSON for /models. Enter the model ID manually.",
                    "unsupported": True,
                    "models": [],
                    "latency_sec": elapsed,
                }
            models = _parse_discovered_models_payload(parsed_json)
            result: dict[str, Any] = {
                "success": True,
                "models": models,
                "count": len(models),
                "latency_sec": elapsed,
                "models_url": target_url,
            }
            if trusted_port_added is not None:
                result["trusted_port"] = trusted_port_added
            return result
    except urllib.error.HTTPError as exc:
        elapsed = round(time.time() - t0, 3)
        if exc.code in (401, 403):
            return {
                "success": False,
                "error": f"Authentication failed (HTTP {exc.code}): Check your API key.",
                "models": [],
                "latency_sec": elapsed,
            }
        if exc.code in (404, 405, 501):
            return {
                "success": False,
                "error": f"Provider does not expose a /models discovery endpoint (HTTP {exc.code}). You can still type the model ID manually.",
                "unsupported": True,
                "models": [],
                "latency_sec": elapsed,
            }
        return {
            "success": False,
            "error": f"Model discovery failed (HTTP {exc.code}): {exc.reason}",
            "models": [],
            "latency_sec": elapsed,
        }
    except urllib.error.URLError as exc:
        elapsed = round(time.time() - t0, 3)
        return {
            "success": False,
            "error": f"Connection failed: {exc.reason}",
            "models": [],
            "latency_sec": elapsed,
        }
    except Exception as exc:
        elapsed = round(time.time() - t0, 3)
        return {
            "success": False,
            "error": f"Model discovery failed: {exc}",
            "models": [],
            "latency_sec": elapsed,
        }


def _probe_image_or_models_endpoint(
    endpoint: str,
    key: str,
    disp: str,
    allow_private: bool = False,
) -> tuple[bool, str, float]:
    """Perform a lightweight GET /models reachability & auth check for image or model-list endpoints."""
    parsed = urlsplit(endpoint)
    models_url = _normalize_models_url(endpoint)

    try:
        target_url = _validate_cloud_endpoint_url(
            models_url, allow_private=allow_private
        )
    except OfflineModeRejected:
        return False, _OFFLINE_MODE_ERROR, 0.0
    except UrlRejected as exc:
        return False, f"URL rejected by outbound policy: {exc}", 0.0

    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    is_gemini = (parsed.hostname or "").lower() == "generativelanguage.googleapis.com"
    if key and key != "zero-key-open":
        if is_gemini:
            req_headers["x-goog-api-key"] = key
        else:
            req_headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(target_url, headers=req_headers, method="GET")
    allowed_ports = get_allowed_loopback_ports()
    is_vetted_loopback = _is_vetted_loopback_url(
        target_url, allowed_ports=allowed_ports
    )
    t0 = time.time()
    try:
        with _guarded_urlopen(
            req,
            timeout=12.0,
            allow_private=allow_private or is_vetted_loopback,
            redirect_allow_private=False,
            allow_loopback=is_vetted_loopback,
            redirect_allow_loopback=is_vetted_loopback,
            allowed_loopback_ports=allowed_ports if is_vetted_loopback else None,
        ) as resp:
            _read_bounded(resp, 128 * 1024)
            elapsed = round(time.time() - t0, 3)
            return (
                True,
                f"Connection verified in {elapsed}s ({disp} models reachable)",
                elapsed,
            )
    except urllib.error.HTTPError as exc:
        elapsed = round(time.time() - t0, 3)
        if exc.code in (401, 403):
            return (
                False,
                f"Authentication failed (HTTP {exc.code}): Invalid API key for {disp}.",
                elapsed,
            )
        return False, f"{disp} ping failed (HTTP {exc.code}): {exc.reason}", elapsed
    except urllib.error.URLError as exc:
        elapsed = round(time.time() - t0, 3)
        return False, f"Connection failed: {exc.reason}", elapsed
    except Exception as exc:
        elapsed = round(time.time() - t0, 3)
        return False, f"{disp} ping failed: {exc}", elapsed


def test_provider_connection(
    provider: str = "",
    key: str | None = None,
    provider_url: str | None = None,
    model_name: str | None = None,
    model_type: str = "chat",
    allow_private: bool = False,
    trust_loopback_port: bool = False,
) -> tuple[bool, str, float]:
    """Test ping a cloud provider or custom model endpoint to verify connectivity, auth key, and latency."""
    prov = (provider or "").strip().lower()
    raw_url = (provider_url or "").strip()
    used_custom_endpoint = False
    if raw_url:
        raw_ep = raw_url
    else:
        meta_init = CLOUD_PROVIDERS.get(prov, {})
        raw_ep = (meta_init.get("endpoint") or "").strip()
        if not raw_ep and prov == "custom":
            raw_ep = load_cloud_config().get("custom_endpoint", "").strip()
            used_custom_endpoint = bool(raw_ep)

    if not raw_ep:
        return False, f"Unknown provider '{prov}'", 0.0

    ep, ep_err = _resolve_provider_endpoint(raw_ep, provider=prov)
    if ep_err:
        return False, ep_err, 0.0

    loopback_port = _extract_loopback_port(ep)
    if loopback_port is not None:
        forbidden, reason = is_forbidden_loopback_port(loopback_port)
        if forbidden:
            return False, f"URL rejected by outbound policy: {reason}", 0.0
        if trust_loopback_port and loopback_port not in get_allowed_loopback_ports():
            try:
                add_trusted_loopback_port(loopback_port)
            except UrlRejected as exc:
                return False, f"URL rejected by outbound policy: {exc}", 0.0

    if raw_url or used_custom_endpoint or not is_internet_enabled():
        try:
            ep = _validate_cloud_endpoint_url(
                ep,
                allow_private=allow_private,
                trust_loopback_port=trust_loopback_port,
            )
        except OfflineModeRejected:
            return False, _OFFLINE_MODE_ERROR, 0.0
        except UrlRejected as exc:
            return False, f"URL rejected by outbound policy: {exc}", 0.0
        if raw_url and (not prov or prov == "custom"):
            inferred = _infer_provider_from_url(ep)
            prov = inferred if inferred != "custom" else "custom"

    meta = CLOUD_PROVIDERS.get(prov, {})
    is_canonical_endpoint = (not raw_url) or _endpoint_matches_canonical_provider(
        ep, prov
    )
    effective_meta = meta if is_canonical_endpoint else {}
    disp = (
        effective_meta.get("display_name")
        or (urlsplit(ep).hostname if ep else "")
        or (prov.title() if prov and is_canonical_endpoint else "Custom Endpoint")
    )

    is_loopback_gateway = _is_vetted_loopback_candidate(ep)
    explicit_key = (key or "").strip()
    can_use_stored_key = (
        not explicit_key
        and not is_loopback_gateway
        and is_canonical_endpoint
        and prov in CLOUD_PROVIDERS
    )
    k = explicit_key or (get_provider_key(prov) if can_use_stored_key else None)
    is_zero_key = (
        bool(effective_meta.get("zero_key", False))
        or k == "zero-key-open"
        or is_loopback_gateway
    )
    if not k and not is_zero_key:
        if (
            raw_url
            and not is_canonical_endpoint
            and prov in CLOUD_PROVIDERS
            and prov != "custom"
        ):
            return (
                False,
                f"Refusing to send stored '{prov}' API key to non-canonical endpoint '{ep}'. "
                "Provide an explicit API key to test a custom endpoint.",
                0.0,
            )
        return (
            False,
            f"No API key configured for {disp}. Please add an API key first.",
            0.0,
        )
    if not k and is_zero_key:
        k = "zero-key-open"

    if not (raw_url or used_custom_endpoint or not is_internet_enabled()):
        try:
            ep = _validate_cloud_endpoint_url(
                ep,
                allow_private=allow_private,
                trust_loopback_port=trust_loopback_port,
            )
        except OfflineModeRejected:
            return False, _OFFLINE_MODE_ERROR, 0.0
        except UrlRejected as exc:
            return False, f"URL rejected by outbound policy: {exc}", 0.0

    req_type = (model_type or effective_meta.get("type") or "chat").strip().lower()
    explicit_model = (model_name or "").strip()
    if req_type == "image" or _is_openai_image_endpoint(ep):
        return _probe_image_or_models_endpoint(
            ep, k or "", disp, allow_private=allow_private
        )
    if (
        prov == "custom"
        and not is_canonical_endpoint
        and not explicit_model
        and (raw_url or not effective_meta.get("default_model"))
    ):
        return _probe_image_or_models_endpoint(
            ep, k or "", disp, allow_private=allow_private
        )

    m = explicit_model or effective_meta.get("default_model") or "test"
    models_to_try = [m]
    if prov == "gemini" and is_canonical_endpoint and not (model_name or "").strip():
        for alt_m in [
            "gemini-3.1-flash-lite",
            "gemini-3-flash-preview",
            "gemini-3.5-flash",
        ]:
            if alt_m not in models_to_try:
                models_to_try.append(alt_m)

    t0 = time.time()
    last_reply = ""
    last_status = 0
    ping_tokens = max(16, int(effective_meta.get("min_max_tokens", 16) or 16))
    effective_prov = (prov if is_canonical_endpoint else "custom") or "custom"
    for try_model in models_to_try:
        cand = {
            "provider": effective_prov,
            "model": try_model,
            "endpoint": ep,
            "key": k,
            "allow_private": allow_private,
            "extra_headers": effective_meta.get("extra_headers"),
            "anon_bearer": effective_meta.get("anon_bearer"),
            "min_max_tokens": ping_tokens,
        }
        ok, reply, status_code = _execute_single_cloud_request(
            candidate=cand,
            prompt="Ping. Reply with exactly 'PONG'.",
            system_prompt="Be concise.",
            max_tokens=ping_tokens,
            timeout=15.0,
        )
        elapsed = round(time.time() - t0, 3)
        if ok:
            return True, f"Connection verified in {elapsed}s: {reply[:50]}", elapsed
        last_reply = reply
        last_status = status_code
        if status_code in (401, 403):
            # Auth failure is deterministic; no need to retry with other models
            return (
                False,
                f"Authentication failed (HTTP {status_code}): Invalid API key for {disp}.",
                elapsed,
            )

    elapsed = round(time.time() - t0, 3)
    if last_status == 429:
        return (
            False,
            f"Rate limit reached (HTTP 429) for {disp}. Please try again shortly.",
            elapsed,
        )
    return False, f"{disp} ping failed (HTTP {last_status}): {last_reply}", elapsed


def format_cloud_status() -> str:
    """Format a readable status report of configured cloud AI providers and quota health."""
    cfg = load_cloud_config()
    ledger = QuotaLedger.get_instance()
    lines = [
        "Cloud AI & Multi-Provider Free LLM Pool Status (/api):",
        f"  Active Provider: {cfg.get('active_provider') or '(none selected)'}",
        f"  Active Model   : {cfg.get('active_model') or 'auto'}",
        "Available Providers & Quota Health:",
    ]
    for prov, meta in CLOUD_PROVIDERS.items():
        if prov == "custom" and not cfg.get("custom_endpoint"):
            continue
        keys = get_provider_keys(prov, cfg=cfg)
        key_count = len(keys)
        has_k = key_count > 0 or meta.get("zero_key", False)

        q_stat = ledger.get_provider_status(prov, keys)
        badge = "âœ… READY"
        if not has_k:
            badge = "â Œ No API Key"
        elif q_stat["status"] == "ALL_KEYS_COOLED_DOWN":
            badge = "âš ï¸  RATE LIMITED (In Cooldown)"
        elif q_stat["status"] == "PARTIAL_COOLDOWN":
            badge = "âœ… READY (Key Rotated)"

        free_tag = "[FREE TIER]" if meta.get("is_free") else ""
        lines.append(f"  â€¢ {meta['display_name']} ({prov}): {badge} {free_tag}")
        lines.append(
            f"      Keys Registered: {key_count} | Today's Reqs: {q_stat['daily_requests']}"
        )
        models_str = ", ".join(meta.get("models", [])[:3])
        if models_str:
            lines.append(f"      Models: {models_str}")

    lines.append("\nVirtual Models:")
    for vm, desc in VIRTUAL_MODELS.items():
        lines.append(f"  â€¢ {vm}: {desc}")

    lines.append("\nCommands:")
    lines.append("  /api set <provider> <key>  - Add API key to provider pool")
    lines.append("  /api model <model|auto>    - Switch active model")
    lines.append("  /api test <provider>       - Test provider connectivity & latency")
    lines.append("  /api status                - Show this report")
    return "\n".join(lines)
