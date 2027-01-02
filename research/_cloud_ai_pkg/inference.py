"""Internal inference submodule for research.cloud_ai."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from research._cloud_ai_pkg.catalog import CLOUD_PROVIDERS
from research._cloud_ai_pkg.config import get_provider_keys, load_cloud_config
from research._cloud_ai_pkg.egress import (
    _OFFLINE_MODE_ERROR,
    USER_AGENT,
    _guarded_urlopen,
    _is_gemini_endpoint,
    _is_vetted_loopback_candidate,
    _is_vetted_loopback_url,
    _resolve_provider_endpoint,
    _validate_cloud_endpoint_url,
    get_allowed_loopback_ports,
)
from research._cloud_ai_pkg.models import (
    get_active_cloud_model,
    get_active_cloud_provider,
)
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
)
from research.net_guard import (
    read_bounded as _read_bounded,
)
from research.quota_engine import QuotaLedger
from research.reasoning_effort import (
    is_unsupported_reasoning_param_error,
    normalize_openai_reasoning_effort,
)

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


# -----------------------------------------------------------------------------
# Resilient Fallback Chain & Query Execution Engine
# -----------------------------------------------------------------------------
def _resolve_candidate_chain(
    requested_model: str, requested_prov: str | None = None
) -> list[dict[str, Any]]:
    """Build a prioritized candidate list of (provider, model, key) for fallback execution."""
    candidates: list[dict[str, Any]] = []
    cfg = load_cloud_config()
    req_m = (requested_model or "").strip()
    req_p = (requested_prov or "").strip().lower()

    # 1. Check configured custom models first
    for cm in cfg.get("configured_models", []):
        if cm.get("model_name") == req_m:
            cm_prov = cm.get("provider", "custom")
            cm_ep, cm_ep_err = _resolve_provider_endpoint(
                cm.get("provider_url") or "", provider=cm_prov
            )
            if not cm_ep_err:
                candidates.append(
                    {
                        "provider": cm_prov,
                        "model": cm.get("model_name"),
                        "endpoint": cm_ep,
                        "key": cm.get("api_key"),
                        "rpm_cap": 60,
                        "rpd_cap": 10000,
                    }
                )
            return candidates

    # 2. Virtual model routing
    if req_m in ("auto", "auto:fast", "auto:smart", ""):
        # Prioritize keyed providers by strategy, with FreeLLMAPI-sourced zero-key providers as fallback
        preferred_provs = [
            "cerebras",
            "groq",
            "gemini",
            "nvidia",
            "openrouter",
            "huggingface",
            "cohere",
            "mistral",
            "zhipu",
            "siliconflow",
            "ollama_cloud",
            "deepseek",
            "kilo",
            "llm7",
            "ovh",
            "pollinations",
        ]
        if req_m == "auto:fast":
            preferred_provs = [
                "cerebras",
                "groq",
                "gemini",
                "nvidia",
                "zhipu",
                "llm7",
                "kilo",
            ]
        elif req_m == "auto:smart":
            preferred_provs = [
                "gemini",
                "deepseek",
                "nvidia",
                "huggingface",
                "openrouter",
                "ollama_cloud",
                "cohere",
                "groq",
                "kilo",
                "ovh",
            ]

        for prov in preferred_provs:
            meta = CLOUD_PROVIDERS.get(prov, {})
            keys = get_provider_keys(prov, cfg=cfg)
            if keys:
                prov_ep, prov_ep_err = _resolve_provider_endpoint(
                    meta.get("endpoint") or "", provider=prov
                )
                if prov_ep_err:
                    continue
                def_m = meta.get("default_model") or (meta.get("models", [""])[0])
                for k in keys:
                    candidates.append(
                        {
                            "provider": prov,
                            "model": def_m,
                            "endpoint": prov_ep,
                            "key": k,
                            "rpm_cap": meta.get("rpm_cap", 30),
                            "rpd_cap": meta.get("rpd_cap", 10000),
                            "extra_headers": meta.get("extra_headers"),
                            "anon_bearer": meta.get("anon_bearer"),
                            "min_max_tokens": meta.get("min_max_tokens"),
                        }
                    )
        return candidates

    # 3. Explicit model requested
    target_prov = req_p
    if not target_prov:
        for prov, meta in CLOUD_PROVIDERS.items():
            if req_m.lower() in [m.lower() for m in meta.get("models", [])]:
                target_prov = prov
                break
    if not target_prov:
        target_prov = get_active_cloud_provider(cfg=cfg) or "custom"

    meta = CLOUD_PROVIDERS.get(target_prov, {})
    keys = get_provider_keys(target_prov, cfg=cfg)
    raw_endpoint = (
        meta.get("endpoint")
        or cfg.get("custom_endpoint")
        or os.environ.get("PAI_API_BASE", "")
    )
    endpoint, ep_err = _resolve_provider_endpoint(raw_endpoint, provider=target_prov)

    # Add primary candidates only if endpoint resolved cleanly and keys exist or provider supports zero-key access
    is_zero_key_prov = bool(meta.get("zero_key", False))
    is_custom_loopback = (
        target_prov == "custom"
        and not ep_err
        and _is_vetted_loopback_candidate(endpoint)
    )
    if not ep_err:
        if keys:
            for k in keys:
                candidates.append(
                    {
                        "provider": target_prov,
                        "model": req_m,
                        "endpoint": endpoint,
                        "key": k,
                        "rpm_cap": meta.get("rpm_cap", 30),
                        "rpd_cap": meta.get("rpd_cap", 10000),
                    }
                )
            # If user selected a specific preview/heavy model, also add reliable default_model as secondary fallback on same key
            def_m = meta.get("default_model")
            if def_m and def_m != req_m:
                for k in keys:
                    candidates.append(
                        {
                            "provider": target_prov,
                            "model": def_m,
                            "endpoint": endpoint,
                            "key": k,
                            "rpm_cap": meta.get("rpm_cap", 30),
                            "rpd_cap": meta.get("rpd_cap", 10000),
                        }
                    )
        elif is_zero_key_prov or is_custom_loopback:
            candidates.append(
                {
                    "provider": target_prov,
                    "model": req_m,
                    "endpoint": endpoint,
                    "key": "zero-key-open",
                    "rpm_cap": meta.get("rpm_cap", 30),
                    "rpd_cap": meta.get("rpd_cap", 10000),
                }
            )

    # Add fallback providers in chain (Groq, Cerebras, Gemini, OpenRouter, NVIDIA, Kilo)
    for alt_prov in (
        "gemini",
        "groq",
        "cerebras",
        "nvidia",
        "openrouter",
        "kilo",
        "llm7",
    ):
        if alt_prov != target_prov:
            alt_meta = CLOUD_PROVIDERS.get(alt_prov, {})
            alt_keys = get_provider_keys(alt_prov, cfg=cfg)
            if alt_keys:
                alt_ep, alt_ep_err = _resolve_provider_endpoint(
                    alt_meta.get("endpoint") or "", provider=alt_prov
                )
                if alt_ep_err:
                    continue
                alt_m = alt_meta.get("default_model") or alt_meta.get("models", [""])[0]
                for k in alt_keys:
                    candidates.append(
                        {
                            "provider": alt_prov,
                            "model": alt_m,
                            "endpoint": alt_ep,
                            "key": k,
                            "rpm_cap": alt_meta.get("rpm_cap", 30),
                            "rpd_cap": alt_meta.get("rpd_cap", 10000),
                            "extra_headers": alt_meta.get("extra_headers"),
                            "anon_bearer": alt_meta.get("anon_bearer"),
                            "min_max_tokens": alt_meta.get("min_max_tokens"),
                        }
                    )

    return candidates


def _filter_candidates_for_offline(
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter candidate chain in Offline Mode to vetted loopback endpoints without DNS or quota mutations."""
    filtered: list[dict[str, Any]] = []
    for cand in candidates:
        raw_ep = cand.get("endpoint") or ""
        prov = cand.get("provider") or "custom"
        resolved_ep, ep_err = _resolve_provider_endpoint(raw_ep, provider=prov)
        if ep_err:
            continue
        allow_private = bool(cand.get("allow_private", False))
        try:
            validated_ep = _validate_cloud_endpoint_url(
                resolved_ep, allow_private=allow_private
            )
        except UrlRejected:
            continue
        if validated_ep != raw_ep:
            updated_cand = dict(cand)
            updated_cand["endpoint"] = validated_ep
            filtered.append(updated_cand)
        else:
            filtered.append(cand)
    return filtered


def _check_explicit_provider_endpoint_error(
    target_model: str, requested_prov: str | None = None
) -> str | None:
    """Return a configuration error if an explicitly targeted provider has an unresolvable endpoint template."""
    req_m = (target_model or "").strip()
    req_p = (requested_prov or "").strip().lower()
    if req_m.lower() in ("auto", "auto:fast", "auto:smart", "fusion", "") and not req_p:
        return None

    cfg = load_cloud_config()
    if not req_p:
        for cm in cfg.get("configured_models", []):
            if cm.get("model_name") == req_m:
                _, cm_err = _resolve_provider_endpoint(
                    cm.get("provider_url") or "",
                    provider=cm.get("provider", "custom"),
                )
                return cm_err
        for prov, meta in CLOUD_PROVIDERS.items():
            if req_m.lower() in [m.lower() for m in meta.get("models", [])]:
                req_p = prov
                break

    if not req_p:
        return None

    meta = CLOUD_PROVIDERS.get(req_p, {})
    raw_ep = meta.get("endpoint") or ""
    if not raw_ep:
        return None
    _, ep_err = _resolve_provider_endpoint(raw_ep, provider=req_p)
    return ep_err


_MAX_RESPONSE_FORMAT_SCHEMA_BYTES = 32768

_MAX_RESPONSE_FORMAT_SCHEMA_DEPTH = 16


def _json_nesting_depth(obj: Any, current: int = 0) -> int:
    """Return maximum nesting depth of a JSON-compatible object, bounded early."""
    if current > _MAX_RESPONSE_FORMAT_SCHEMA_DEPTH:
        return current
    if isinstance(obj, dict):
        if not obj:
            return current + 1
        return max(_json_nesting_depth(v, current + 1) for v in obj.values())
    if isinstance(obj, list):
        if not obj:
            return current + 1
        return max(_json_nesting_depth(v, current + 1) for v in obj)
    return current


def sanitize_response_format(response_format: Any) -> dict[str, Any] | None:
    """Validate and normalize OpenAI-compatible response_format (json_object or json_schema)."""
    if not isinstance(response_format, dict):
        return None
    rf_type = str(response_format.get("type") or "").strip().lower()
    if rf_type == "json_object":
        return {"type": "json_object"}
    if rf_type != "json_schema":
        return None

    js = response_format.get("json_schema")
    if isinstance(js, dict):
        schema_obj = js.get("schema")
        raw_name = js.get("name")
        strict_val = js.get("strict", True)
    else:
        schema_obj = response_format.get("schema")
        raw_name = response_format.get("name")
        strict_val = response_format.get("strict", True)

    if not isinstance(schema_obj, dict):
        return None
    if _json_nesting_depth(schema_obj) > _MAX_RESPONSE_FORMAT_SCHEMA_DEPTH:
        return None
    try:
        encoded = json.dumps(schema_obj, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
    except (TypeError, ValueError):
        return None
    if len(encoded) > _MAX_RESPONSE_FORMAT_SCHEMA_BYTES:
        return None

    clean_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw_name or "").strip())[:64]
    if not clean_name:
        clean_name = "response_schema"

    return {
        "type": "json_schema",
        "json_schema": {
            "name": clean_name,
            "strict": bool(strict_val) if isinstance(strict_val, bool) else True,
            "schema": schema_obj,
        },
    }


def _map_response_format_to_gemini_config(
    response_format: dict[str, Any],
) -> dict[str, Any]:
    """Map normalized OpenAI response_format to Gemini generationConfig fields."""
    cfg: dict[str, Any] = {"responseMimeType": "application/json"}
    if response_format.get("type") == "json_schema":
        js = response_format.get("json_schema")
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            cfg["responseSchema"] = js["schema"]
    return cfg


def _execute_single_cloud_request(
    candidate: dict[str, Any],
    prompt: str,
    system_prompt: str,
    temperature: float = 0.3,
    max_tokens: int = 2048,
    timeout: float = 45.0,
    images: list[str] | None = None,
    on_token: Any | None = None,
    abort_fn: Any | None = None,
    top_p: float | None = None,
    response_format: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str, int]:
    """Execute raw HTTP request against one candidate provider endpoint."""
    prov = candidate["provider"]
    model = candidate["model"]
    key = candidate.get("key") or ""
    endpoint = candidate.get("endpoint") or ""
    allow_private = bool(candidate.get("allow_private", False))
    meta = CLOUD_PROVIDERS.get(prov, {})
    anon_bearer = candidate.get("anon_bearer") or meta.get("anon_bearer") or ""
    extra_headers = candidate.get("extra_headers") or meta.get("extra_headers") or {}
    min_max_tokens = candidate.get("min_max_tokens") or meta.get("min_max_tokens") or 1

    endpoint, ep_err = _resolve_provider_endpoint(endpoint, provider=prov)
    if ep_err:
        return False, ep_err, 400

    is_gemini = _is_gemini_endpoint(endpoint)
    if not endpoint.endswith("/chat/completions") and not is_gemini:
        endpoint = endpoint.rstrip("/") + "/chat/completions"

    try:
        target_url = _validate_cloud_endpoint_url(endpoint, allow_private=allow_private)
    except OfflineModeRejected:
        return False, _OFFLINE_MODE_ERROR, 403
    except UrlRejected as exc:
        return False, f"URL rejected by outbound policy: {exc}", 400

    user_content: Any = prompt
    if images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img_b64 in images[:3]:
            clean_b64 = (img_b64 or "").strip()
            if not clean_b64:
                continue
            url_val = (
                clean_b64
                if clean_b64.startswith("data:")
                else f"data:image/png;base64,{clean_b64}"
            )
            parts.append({"type": "image_url", "image_url": {"url": url_val}})
        if len(parts) > 1:
            user_content = parts

    safe_temp = 0.3
    if temperature is not None and not isinstance(temperature, bool):
        try:
            t_val = float(temperature)
            if math.isfinite(t_val):
                safe_temp = round(max(0.0, min(2.0, t_val)), 4)
        except (TypeError, ValueError, OverflowError):
            safe_temp = 0.3

    safe_top_p: float | None = None
    if top_p is not None and not isinstance(top_p, bool):
        try:
            p_val = float(top_p)
            if math.isfinite(p_val) and p_val > 0.0:
                safe_top_p = round(min(1.0, p_val), 4)
        except (TypeError, ValueError, OverflowError):
            safe_top_p = None

    safe_max_tokens = 2048
    if (
        max_tokens is not None
        and not isinstance(max_tokens, bool)
        and not (isinstance(max_tokens, float) and not math.isfinite(max_tokens))
    ):
        try:
            m_val = int(max_tokens)
            if m_val > 0:
                safe_max_tokens = min(m_val, 131072)
        except (TypeError, ValueError, OverflowError):
            safe_max_tokens = 2048

    effective_max_tokens = min(131072, max(safe_max_tokens, int(min_max_tokens or 1)))
    use_stream = callable(on_token)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": safe_temp,
        "max_tokens": effective_max_tokens,
    }
    safe_response_format = sanitize_response_format(response_format)
    safe_reasoning_effort = normalize_openai_reasoning_effort(reasoning_effort)
    if safe_top_p is not None:
        payload["top_p"] = safe_top_p
    if safe_reasoning_effort is not None and not (
        is_gemini and "/openai/" not in endpoint.lower()
    ):
        payload["reasoning_effort"] = safe_reasoning_effort
    if safe_response_format is not None:
        if is_gemini and "/openai/" not in endpoint.lower():
            raw_gen_cfg = payload.get("generationConfig")
            gen_cfg = dict(raw_gen_cfg) if isinstance(raw_gen_cfg, dict) else {}
            gen_cfg.update(_map_response_format_to_gemini_config(safe_response_format))
            payload["generationConfig"] = gen_cfg
        else:
            payload["response_format"] = safe_response_format
    if use_stream:
        payload["stream"] = True

    req_headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if isinstance(extra_headers, dict):
        for hk, hv in extra_headers.items():
            if hk and hv and hk.lower() != "authorization":
                req_headers[str(hk)] = str(hv)

    auth_token = key if (key and key != "zero-key-open") else anon_bearer
    if auth_token:
        req_headers["Authorization"] = f"Bearer {auth_token}"
        if is_gemini:
            req_headers["x-goog-api-key"] = auth_token

    allowed_ports = get_allowed_loopback_ports()
    is_vetted_loopback = _is_vetted_loopback_url(
        target_url, allowed_ports=allowed_ports
    )
    for _reasoning_attempt in range(2):
        req = urllib.request.Request(
            target_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=req_headers,
            method="POST",
        )
        try:
            with _guarded_urlopen(
                req,
                timeout=timeout,
                allow_private=allow_private or is_vetted_loopback,
                redirect_allow_private=False,
                allow_loopback=is_vetted_loopback,
                redirect_allow_loopback=is_vetted_loopback,
                allowed_loopback_ports=allowed_ports if is_vetted_loopback else None,
            ) as resp:
                ctype = str(
                    getattr(resp, "headers", {}).get("Content-Type") or ""
                ).lower()
                if use_stream and "event-stream" in ctype and hasattr(resp, "readline"):
                    pieces: list[str] = []
                    total_bytes = 0
                    max_stream_bytes = 4 * 1024 * 1024
                    while True:
                        if callable(abort_fn) and abort_fn():
                            return False, "Generation cancelled by user", 499
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        total_bytes += len(raw_line)
                        if total_bytes > max_stream_bytes:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            ev = json.loads(data_str)
                            choices_list = ev.get("choices")
                            ch0 = (
                                choices_list[0]
                                if (
                                    isinstance(choices_list, list)
                                    and choices_list
                                    and isinstance(choices_list[0], dict)
                                )
                                else {}
                            )
                            raw_delta = ch0.get("delta")
                            delta: dict[str, Any] = (
                                raw_delta if isinstance(raw_delta, dict) else {}
                            )
                            tok = delta.get("content") or ""
                            if tok:
                                pieces.append(tok)
                                if callable(on_token):
                                    try:
                                        on_token(tok)
                                    except Exception as cb_exc:
                                        _log.debug(
                                            "on_token callback error: %s", cb_exc
                                        )
                            elif not pieces:
                                raw_msg = ch0.get("message")
                                msg_obj: dict[str, Any] = (
                                    raw_msg if isinstance(raw_msg, dict) else {}
                                )
                                msg_c = msg_obj.get("content") or ""
                                if msg_c:
                                    pieces.append(msg_c)
                                    if callable(on_token):
                                        try:
                                            on_token(msg_c)
                                        except Exception as cb_exc:
                                            _log.debug(
                                                "on_token callback error: %s", cb_exc
                                            )
                        except Exception as parse_exc:
                            _log.debug("Skipping malformed SSE chunk: %s", parse_exc)
                    full_text = "".join(pieces).strip()
                    if full_text:
                        return True, full_text, 200
                    return False, "Provider stream returned empty content.", 200

                raw_bytes, truncated = _read_bounded(resp, 4 * 1024 * 1024)
                if truncated:
                    return False, "Provider response exceeded maximum size limit.", 502
                data = json.loads(raw_bytes.decode("utf-8"))
                choices = data.get("choices", [])
                if choices:
                    first = choices[0]
                    msg = first.get("message", {})
                    content = (msg.get("content") or "").strip()
                    if content:
                        if use_stream and callable(on_token):
                            try:
                                on_token(content)
                            except Exception as cb_exc:
                                _log.debug("on_token callback error: %s", cb_exc)
                        return True, content, 200
                return False, "Provider returned empty choices array.", 200
        except UrlRejected as exc:
            return False, f"URL rejected by outbound policy: {exc}", 400
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_bytes, _ = _read_bounded(exc, 64 * 1024)
                err_body = err_bytes.decode("utf-8", errors="replace")
            except Exception as read_exc:
                _log.debug("Failed reading HTTP error body: %s", read_exc)
            if (
                _reasoning_attempt == 0
                and "reasoning_effort" in payload
                and is_unsupported_reasoning_param_error(exc.code, err_body)
            ):
                dropped_val = payload.pop("reasoning_effort", None)
                _log.warning(
                    "_execute_single_cloud_request (%s/%s): endpoint rejected reasoning_effort=%r with HTTP 400; retrying once without it",
                    prov,
                    model,
                    dropped_val,
                )
                continue
            return False, f"HTTP {exc.code}: {err_body[:300] or exc.reason}", exc.code
        except urllib.error.URLError as exc:
            return False, f"Connection failed: {exc.reason}", 503
        except Exception as exc:
            return False, f"Request failed: {exc}", 500
    return False, "Request failed after reasoning parameter fallback.", 500


def run_model_fusion(
    prompt: str,
    system_prompt: str = "You are a helpful, accurate engineering AI assistant. Answer the user's request directly.",
    temperature: float = 0.3,
    max_tokens: int = 2048,
    timeout: float = 45.0,
    top_p: float | None = None,
    response_format: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str]:
    """Execute multi-model fusion: concurrently query 2-3 free models and synthesize with a judge model."""
    if not is_internet_enabled():
        return False, "Internet access is disabled in settings (Offline Mode active)."

    candidates = _resolve_candidate_chain("auto")
    unique_provs: dict[str, dict[str, Any]] = {}
    for c in candidates:
        if c["provider"] not in unique_provs and c.get("key"):
            unique_provs[c["provider"]] = c

    if len(unique_provs) < 2:
        # Fall back to single auto request if less than 2 providers configured
        return query_cloud_ai(
            prompt,
            system_prompt,
            model="auto",
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            response_format=response_format,
            reasoning_effort=reasoning_effort,
        )

    panel_candidates = list(unique_provs.values())[:3]
    draft_responses: list[tuple[str, str]] = []

    def _worker(cand):
        ok, res, _ = _execute_single_cloud_request(
            cand,
            prompt,
            system_prompt,
            temperature,
            max_tokens,
            timeout,
            top_p=top_p,
            reasoning_effort=reasoning_effort,
        )
        return cand["provider"], cand["model"], ok, res

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=len(panel_candidates)
    ) as executor:
        futures = [executor.submit(_worker, c) for c in panel_candidates]
        for f in concurrent.futures.as_completed(futures):
            prov, mod, ok, text = f.result()
            if ok and text:
                draft_responses.append((f"{prov} ({mod})", text))

    if not draft_responses:
        return (
            False,
            "All panel models in multi-model fusion failed to generate answers.",
        )

    if len(draft_responses) == 1:
        return True, draft_responses[0][1]

    # Judge synthesis prompt
    draft_blocks = []
    for idx, (source, content) in enumerate(draft_responses, 1):
        draft_blocks.append(f"### Draft {idx} [From {source}]:\n{content}\n")

    judge_prompt = (
        f"You are the Chief Intelligence Judge of HUGUR AI.\n"
        f'The user asked:\n"{prompt}"\n\n'
        f"A panel of independent free AI models provided the following candidate drafts:\n\n"
        f"{chr(10).join(draft_blocks)}\n\n"
        f"Synthesize the single best, most accurate, comprehensive, and well-structured final response. "
        f"Resolve any factual disagreements, eliminate fluff, and present the final polished solution directly."
    )

    judge_cand = panel_candidates[0]
    ok_j, judge_text, _ = _execute_single_cloud_request(
        judge_cand,
        judge_prompt,
        system_prompt,
        0.2,
        max_tokens,
        timeout,
        top_p=top_p,
        reasoning_effort=reasoning_effort,
    )
    if ok_j and judge_text:
        return True, judge_text

    # If judge synthesis fails, return the longest draft
    draft_responses.sort(key=lambda x: len(x[1]), reverse=True)
    return True, draft_responses[0][1]


def query_cloud_ai(
    prompt: str,
    system_prompt: str = "You are a helpful, accurate engineering AI assistant. Answer the user's request directly.",
    model: str | None = None,
    provider: str | None = None,
    temperature: float = 0.3,
    max_tokens: int = 2048,
    timeout: float = 45.0,
    images: list[str] | None = None,
    on_token: Any | None = None,
    on_reset: Any | None = None,
    abort_fn: Any | None = None,
    top_p: float | None = None,
    response_format: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str]:
    """Execute a chat completion with 4D quota management, in-flight leases, and automatic failover."""
    target_model = model or get_active_cloud_model() or "auto"

    # Virtual 'fusion' model delegation
    if target_model.lower() == "fusion" and not images:
        return run_model_fusion(
            prompt,
            system_prompt,
            temperature,
            max_tokens,
            timeout,
            top_p=top_p,
            response_format=response_format,
            reasoning_effort=reasoning_effort,
        )

    explicit_ep_err = _check_explicit_provider_endpoint_error(
        target_model, requested_prov=provider
    )
    if explicit_ep_err:
        return False, explicit_ep_err

    candidates = _resolve_candidate_chain(target_model, requested_prov=provider)
    if not is_internet_enabled():
        candidates = _filter_candidates_for_offline(candidates)
        if not candidates:
            return False, _OFFLINE_MODE_ERROR

    if not candidates:
        return (
            False,
            f"No cloud AI provider or API key configured for '{target_model}'. Add one in the Cloud AI tab.",
        )

    ledger = QuotaLedger.get_instance()
    attempt_errors: list[str] = []

    for _attempt_idx, candidate in enumerate(candidates):
        if callable(abort_fn) and abort_fn():
            return False, "Generation cancelled by user"
        prov = candidate["provider"]
        m_name = candidate["model"]
        key = candidate.get("key") or ""
        rpm = candidate.get("rpm_cap", 30)
        rpd = candidate.get("rpd_cap", 10000)

        # Quota and cooldown pre-check
        avail, reason = ledger.is_available(prov, key, rpm_cap=rpm, rpd_cap=rpd)
        if not avail:
            attempt_errors.append(f"{prov}/{m_name}: {reason}")
            continue

        emitted_in_attempt = False

        def _wrapped_on_token(tok: str) -> None:
            nonlocal emitted_in_attempt
            emitted_in_attempt = True
            if callable(on_token):
                on_token(tok)

        # In-flight lease
        lease_id = ledger.acquire_lease(prov, key, estimated_tokens=max_tokens // 2)
        try:
            ok, resp_text, status_code = _execute_single_cloud_request(
                candidate=candidate,
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                images=images,
                on_token=_wrapped_on_token if callable(on_token) else None,
                abort_fn=abort_fn,
                top_p=top_p,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
            )
            if ok:
                est_toks = len(prompt.split()) + len(resp_text.split())
                ledger.release_lease(
                    lease_id, success=True, status_code=200, actual_tokens=est_toks
                )
                return True, resp_text
            else:
                if emitted_in_attempt and callable(on_reset):
                    try:
                        on_reset()
                    except Exception as reset_exc:
                        _log.debug("on_reset callback error: %s", reset_exc)
                # If 503 (model-specific capacity spike), release lease without key cooldown so other models can run
                if status_code == 503:
                    ledger.release_lease(lease_id, success=False, status_code=200)
                else:
                    ledger.release_lease(
                        lease_id, success=False, status_code=status_code
                    )
                attempt_errors.append(
                    f"{prov}/{m_name} (HTTP {status_code}): {resp_text}"
                )
        except Exception as exc:
            if emitted_in_attempt and callable(on_reset):
                try:
                    on_reset()
                except Exception as reset_exc:
                    _log.debug("on_reset callback error: %s", reset_exc)
            ledger.release_lease(lease_id, success=False, status_code=200)
            attempt_errors.append(f"{prov}/{m_name}: {exc}")

    # All candidates in fallback chain exhausted
    summary_err = (
        "; ".join(attempt_errors[-3:])
        if attempt_errors
        else "All cloud endpoints were throttled or in cooldown."
    )
    return False, f"Cloud AI fallback chain exhausted: {summary_err}"
