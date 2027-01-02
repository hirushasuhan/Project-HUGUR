"""Inference parameter sanitizers, reasoning-param builders, and OpenAI secret redactors."""

from __future__ import annotations

import base64
import json
import math
import re
import secrets
import sys
import uuid
from typing import Any

sys.dont_write_bytecode = True

from .lazy import (  # noqa: E402
    _LazyModuleProxy,
    _LazySymbolProxy,
    _sanitize_response_format,
    ephemeral_policy,
)
from .logging_store import _log  # noqa: E402


def _sanitize_bounded_int(
    raw: Any, *, cap: int, default: int | None = None
) -> int | None:
    """Return a positive finite int <= cap, or default (Auto) for None/auto/invalid/non-finite."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned or cleaned == "auto":
            return default
        raw = cleaned
    if isinstance(raw, float) and not math.isfinite(raw):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if val <= 0:
        return default
    return min(val, cap)


def _sanitize_temperature(raw: Any, *, default: float = 0.3) -> float:
    """Return a finite temperature clamped to [0.0, 2.0], or default on invalid/non-finite."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return default
    try:
        t_val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(t_val):
        return default
    return round(max(0.0, min(2.0, t_val)), 4)


def _sanitize_top_p(raw: Any, *, default: float | None = 0.9) -> float | None:
    """Return a finite top_p in (0.0, 1.0], or default on invalid/non-finite/non-positive."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return default
    try:
        p_val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(p_val) or p_val <= 0.0:
        return default
    return round(min(1.0, p_val), 4)


def _sanitize_repeat_penalty(raw: Any, *, default: float | None = None) -> float | None:
    """Return a finite repeat_penalty clamped to [0.5, 2.0], or default on Auto/invalid."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned or cleaned == "auto":
            return default
        raw = cleaned
    try:
        rp_val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(rp_val):
        return default
    return round(max(0.5, min(2.0, rp_val)), 4)


def _sanitize_min_p(raw: Any, *, default: float | None = None) -> float | None:
    """Return a finite min_p clamped to [0.0, 1.0], or default on Auto/invalid."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned or cleaned == "auto":
            return default
        raw = cleaned
    try:
        mp_val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(mp_val):
        return default
    return round(max(0.0, min(1.0, mp_val)), 4)


def _sanitize_top_k(raw: Any, *, default: int | None = None) -> int | None:
    """Return a positive finite top_k clamped to [1, 1000], or default on Auto/invalid."""
    return _sanitize_bounded_int(raw, cap=1000, default=default)


def _sanitize_seed(raw: Any, *, default: int | None = None) -> int | None:
    """Return a signed 64-bit integer seed, or default on Random/Auto/invalid."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned or cleaned in ("random", "auto"):
            return default
        raw = cleaned
    if isinstance(raw, float) and not math.isfinite(raw):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if val < -(2**63) or val > (2**63 - 1):
        return default
    return val


def _sanitize_stop_sequences(raw: Any) -> list[str] | None:
    """Return up to 8 non-empty stop sequences (max 64 chars each), or None if empty."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        candidates: list[Any] = re.split(r"[,\r\n]+", raw)
    elif isinstance(raw, (list, tuple)):
        candidates = list(raw)
    else:
        return None
    cleaned: list[str] = []
    for item in candidates:
        if not isinstance(item, str):
            continue
        seq = item.strip()[:64]
        if seq:
            cleaned.append(seq)
            if len(cleaned) >= 8:
                break
    return cleaned or None


_reasoning_effort_mod = _LazyModuleProxy("reasoning_effort")
VALID_REASONING_EFFORT_LEVELS = _LazySymbolProxy(
    _reasoning_effort_mod, "VALID_REASONING_EFFORT_LEVELS"
)
_sanitize_reasoning_effort = _LazySymbolProxy(
    _reasoning_effort_mod, "sanitize_reasoning_effort"
)
_build_provider_reasoning_params = _LazySymbolProxy(
    _reasoning_effort_mod, "build_provider_reasoning_params"
)
VALID_CONTEXT_OVERFLOW_POLICIES = (
    "truncate_middle",
    "rolling_window",
    "stop_at_limit",
)


def _sanitize_context_overflow_policy(
    val: Any, default: str = "truncate_middle"
) -> str:
    """Validate context_overflow_policy against the allowlist; fall back to default ('truncate_middle')."""
    if not isinstance(val, str):
        return default
    cleaned = val.strip().lower()
    if cleaned in VALID_CONTEXT_OVERFLOW_POLICIES:
        return cleaned
    return default


def _is_ollama_bool_only_think_error(status_code: int, err_text: str) -> bool:
    """Detect Ollama HTTP 400 errors where the model/runtime only accepts boolean `think`."""
    if status_code != 400:
        return False
    low = (err_text or "").lower()
    if "think" not in low:
        return False
    return any(
        tok in low
        for tok in (
            "bool",
            "boolean",
            "cannot unmarshal string",
            "invalid think",
            "true or false",
            "must be a boolean",
        )
    )


def _is_unsupported_reasoning_param_error(status_code: int, err_text: str) -> bool:
    """Detect HTTP 400 errors indicating the endpoint/model rejected a reasoning parameter."""
    return bool(
        _reasoning_effort_mod.is_unsupported_reasoning_param_error(
            status_code,
            err_text,
            include_ollama_tokens=True,
        )
    )


def _parse_inference_params(body: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize per-chat inference overrides from API request payload.

    Bounds:
      - 0.0 <= temperature <= 2.0 (default 0.3)
      - 0.0 < top_p <= 1.0 (default 0.9)
      - max_tokens: positive integer <= 131072 or None (Auto)
      - num_ctx: positive integer <= 262144 or None (Auto)
      - 0.5 <= repeat_penalty <= 2.0 or None (Auto)
      - 0.0 <= min_p <= 1.0 or None (Auto)
      - 1 <= top_k <= 1000 or None (Auto)
      - seed: signed 64-bit integer or None (Random)
      - stop: list of up to 8 non-empty strings (max 64 chars each) or None
      - reasoning_effort: one of 'auto', 'off', 'low', 'medium', 'high' (default 'auto')
      - context_overflow_policy: one of 'truncate_middle', 'rolling_window', 'stop_at_limit' (default 'truncate_middle')
      - custom_system_prompt: trimmed string up to 8000 chars
      - response_format: validated json_object or json_schema dict (schema <= 32 KiB, depth <= 16) or None
    """
    src = body if isinstance(body, dict) else {}

    temperature = _sanitize_temperature(src.get("temperature"), default=0.3)
    top_p = _sanitize_top_p(src.get("top_p"), default=0.9)
    max_tokens = _sanitize_bounded_int(src.get("max_tokens"), cap=131072, default=None)
    num_ctx = _sanitize_bounded_int(src.get("num_ctx"), cap=262144, default=None)
    repeat_penalty = _sanitize_repeat_penalty(src.get("repeat_penalty"), default=None)
    min_p = _sanitize_min_p(src.get("min_p"), default=None)
    top_k = _sanitize_top_k(src.get("top_k"), default=None)
    seed = _sanitize_seed(src.get("seed"), default=None)
    stop = _sanitize_stop_sequences(src.get("stop"))
    reasoning_effort = _sanitize_reasoning_effort(
        src.get("reasoning_effort"), default="auto"
    )
    context_overflow_policy = _sanitize_context_overflow_policy(
        src.get("context_overflow_policy"), default="truncate_middle"
    )

    raw_sys = src.get("custom_system_prompt")
    custom_system_prompt = raw_sys.strip()[:8000] if isinstance(raw_sys, str) else ""
    raw_response_format = src.get("response_format")
    response_format = (
        _sanitize_response_format(raw_response_format)
        if raw_response_format is not None
        else None
    )

    return {
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_tokens,
        "num_ctx": num_ctx,
        "repeat_penalty": repeat_penalty,
        "min_p": min_p,
        "top_k": top_k,
        "seed": seed,
        "stop": stop,
        "reasoning_effort": reasoning_effort,
        "answer_profile": src.get("answer_profile")
        if src.get("answer_profile") in ("chat", "grounded", "research")
        else "chat",
        "context_overflow_policy": context_overflow_policy,
        "custom_system_prompt": custom_system_prompt,
        "response_format": response_format,
    }


_DATA_IMAGE_BASE64_RE = re.compile(
    r"^data:image/[a-z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)


def _is_gguf_sidecar_model(model_name: str, active_sc: Any) -> bool:
    """Return True if model_name targets the local llama.cpp GGUF sidecar."""
    low_m = (model_name or "").strip().lower()
    if not low_m:
        return False
    if low_m.startswith("ternary-bonsai"):
        return True
    try:
        installed = active_sc.list_installed_gguf_models()
    except Exception:
        _log.debug(
            "_is_gguf_sidecar_model: failed to list installed GGUF models",
            exc_info=True,
        )
        return False
    return low_m in {
        str(m.get("name") or "").strip().lower()
        for m in installed
        if isinstance(m, dict)
    }


def _normalize_openai_tool_calls(raw_tool_calls: Any) -> list[dict[str, Any]]:
    """Translate Ollama or llama-server tool_calls into OpenAI tool_calls with stable call_<id> IDs."""
    if not isinstance(raw_tool_calls, list):
        return []
    normalized: list[dict[str, Any]] = []
    for tc in raw_tool_calls:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function")
        if not isinstance(fn, dict):
            continue
        fn_name = str(fn.get("name") or "").strip()
        if not fn_name:
            continue
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, str):
            args_str = raw_args
        else:
            try:
                args_str = json.dumps(
                    raw_args if raw_args is not None else {}, ensure_ascii=False
                )
            except Exception:
                _log.debug(
                    "_normalize_openai_tool_calls: failed serializing arguments",
                    exc_info=True,
                )
                args_str = "{}"
        raw_id = str(tc.get("id") or "").strip()
        call_id = raw_id if raw_id else f"call_{uuid.uuid4().hex[:16]}"
        normalized.append(
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": fn_name,
                    "arguments": args_str,
                },
            }
        )
    return normalized


def _extract_and_validate_base64_image(raw_url: str) -> str:
    """Validate that an image_url is a base64 data:image/... URI (SSRF guard) and return raw base64."""
    url_str = str(raw_url or "").strip()
    if not url_str:
        raise ValueError("image_url must be a non-empty base64 data:image/... URI.")
    m = _DATA_IMAGE_BASE64_RE.match(url_str)
    if not m:
        raise ValueError(
            "Remote or non-base64 image_url values are rejected to prevent SSRF. "
            "Only base64 data:image/... URIs are accepted."
        )
    b64_clean = re.sub(r"\s+", "", m.group(1))
    if not b64_clean:
        raise ValueError("Empty base64 payload in data:image/... URI.")
    try:
        decoded = base64.b64decode(b64_clean, validate=True)
    except Exception as exc:
        raise ValueError(f"Invalid base64 image_url payload: {exc}") from exc
    if not decoded:
        raise ValueError("Decoded image_url payload is empty.")
    return b64_clean


def _map_openai_response_format_to_ollama(response_format: Any) -> Any:
    """Map OpenAI response_format (json_object or json_schema) to Ollama /api/chat format field."""
    if not isinstance(response_format, dict):
        return None
    rf_type = str(response_format.get("type") or "").strip().lower()
    if rf_type == "json_object":
        return "json"
    if rf_type == "json_schema":
        js = response_format.get("json_schema")
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            return js["schema"]
        if isinstance(response_format.get("schema"), dict):
            return response_format["schema"]
        return "json"
    return None


def _is_headroom_or_sidecar_failure(msg: str) -> bool:
    low = (msg or "").lower()
    return any(
        tok in low
        for tok in (
            "low_headroom_warn",
            "admission blocked",
            "not installed in ~/.pai/models/gguf",
            "llama-server",
            "insufficient memory",
            "out of memory",
            "exceed free ram/vram",
        )
    )


def _safe_pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0.0:
        return None
    return num


def _safe_nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = int(val)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def _normalize_inference_telemetry(
    raw_metrics: dict[str, Any] | None,
    *,
    fallback_elapsed_ms: float | None = None,
    model: str = "",
    engine: str = "",
) -> dict[str, Any] | None:
    """Normalize raw Ollama/llama.cpp timing metrics into a consistent inference_telemetry payload."""
    raw = raw_metrics if isinstance(raw_metrics, dict) else {}
    resolved_engine = str(raw.get("engine") or engine or "").strip()
    resolved_model = str(raw.get("model") or model or "").strip()

    tokens_per_sec: float | None = None
    ttft_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    load_duration_ms: float | None = None
    total_duration_ms: float | None = None

    wall_ms = _safe_pos_float(raw.get("wall_elapsed_ms"))
    fb_ms = _safe_pos_float(fallback_elapsed_ms)

    if resolved_engine == "ollama" or any(
        k in raw for k in ("eval_count", "eval_duration", "total_duration")
    ):
        resolved_engine = resolved_engine or "ollama"
        eval_count = _safe_nonneg_int(raw.get("eval_count"))
        prompt_eval_count = _safe_nonneg_int(raw.get("prompt_eval_count"))
        eval_dur_ns = _safe_pos_float(raw.get("eval_duration"))
        prompt_dur_ns = _safe_pos_float(raw.get("prompt_eval_duration"))
        load_dur_ns = _safe_pos_float(raw.get("load_duration"))
        total_dur_ns = _safe_pos_float(raw.get("total_duration"))

        if eval_count is not None and eval_count > 0:
            completion_tokens = eval_count
        if prompt_eval_count is not None:
            prompt_tokens = prompt_eval_count
        if completion_tokens is not None and eval_dur_ns is not None:
            tps = completion_tokens / (eval_dur_ns / 1e9)
            if math.isfinite(tps) and tps > 0.0:
                tokens_per_sec = round(tps, 1)
        if load_dur_ns is not None:
            load_duration_ms = round(load_dur_ns / 1e6, 1)
        if total_dur_ns is not None:
            total_duration_ms = round(total_dur_ns / 1e6, 1)
        elif wall_ms is not None:
            total_duration_ms = round(wall_ms, 1)

        raw_ttft = _safe_pos_float(raw.get("ttft_ms"))
        if raw_ttft is not None:
            ttft_ms = round(raw_ttft, 1)
        elif prompt_dur_ns is not None or load_dur_ns is not None:
            ttft_ms = round(((prompt_dur_ns or 0.0) + (load_dur_ns or 0.0)) / 1e6, 1)

    elif resolved_engine == "llama.cpp" or "timings" in raw or "usage" in raw:
        resolved_engine = resolved_engine or "llama.cpp"
        raw_timings = raw.get("timings")
        timings: dict[str, Any] = raw_timings if isinstance(raw_timings, dict) else {}
        raw_usage = raw.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}

        u_comp = _safe_nonneg_int(usage.get("completion_tokens"))
        t_pred = _safe_nonneg_int(timings.get("predicted_n"))
        comp_tok = (
            u_comp
            if (u_comp is not None and u_comp > 0)
            else (t_pred if (t_pred is not None and t_pred > 0) else None)
        )
        completion_tokens = comp_tok

        u_prompt = _safe_nonneg_int(usage.get("prompt_tokens"))
        t_prompt = _safe_nonneg_int(timings.get("prompt_n"))
        prompt_tokens = u_prompt if u_prompt is not None else t_prompt

        tps_direct = _safe_pos_float(timings.get("predicted_per_second"))
        pred_ms = _safe_pos_float(timings.get("predicted_ms"))
        prompt_ms = _safe_pos_float(timings.get("prompt_ms"))
        if tps_direct is not None:
            tokens_per_sec = round(tps_direct, 1)
        elif completion_tokens is not None and pred_ms is not None:
            tps_calc = completion_tokens / (pred_ms / 1000.0)
            if math.isfinite(tps_calc) and tps_calc > 0.0:
                tokens_per_sec = round(tps_calc, 1)

        raw_ttft = _safe_pos_float(raw.get("ttft_ms"))
        if raw_ttft is not None:
            ttft_ms = round(raw_ttft, 1)
        elif prompt_ms is not None:
            ttft_ms = round(prompt_ms, 1)

        if wall_ms is not None:
            total_duration_ms = round(wall_ms, 1)
        elif prompt_ms is not None or pred_ms is not None:
            total_duration_ms = round((prompt_ms or 0.0) + (pred_ms or 0.0), 1)

    if total_duration_ms is None:
        if wall_ms is not None:
            total_duration_ms = round(wall_ms, 1)
        elif fb_ms is not None:
            total_duration_ms = round(fb_ms, 1)

    if (
        tokens_per_sec is None
        and ttft_ms is None
        and completion_tokens is None
        and prompt_tokens is None
        and total_duration_ms is None
    ):
        return None

    result: dict[str, Any] = {
        "tokens_per_sec": tokens_per_sec,
        "ttft_ms": ttft_ms,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "load_duration_ms": load_duration_ms,
        "total_duration_ms": total_duration_ms,
        "engine": resolved_engine or "unknown",
        "model": resolved_model,
    }
    raw_finish_reason = str(raw.get("finish_reason") or "").strip().lower()
    if raw_finish_reason:
        result["finish_reason"] = raw_finish_reason
    return result


def _extract_compare_telemetry(res: dict[str, Any], elapsed_ms: int) -> dict[str, Any]:
    """Derives compact latency_ms and tokens_per_sec telemetry for a compare column."""
    inf_tel = res.get("inference_telemetry")
    tps: float | None = None
    if isinstance(inf_tel, dict):
        for k in ("tokens_per_sec", "eval_tps", "decode_tps", "tok_per_sec"):
            val = inf_tel.get(k)
            if val is not None:
                try:
                    fval = float(val)
                    if fval > 0:
                        tps = round(fval, 1)
                        break
                except (TypeError, ValueError):
                    pass
    if tps is None:
        resp_txt = str(res.get("response") or "")
        approx_tokens = max(1, len(resp_txt) // 4)
        elapsed_s = max(0.05, elapsed_ms / 1000.0)
        tps = round(approx_tokens / elapsed_s, 1)
    return {
        "latency_ms": int(elapsed_ms),
        "tokens_per_sec": tps,
    }


def _is_ephemeral_request(body: Any) -> bool:
    """Return True when a request opts into ephemeral mode or targets a registered ephemeral session."""
    if not isinstance(body, dict):
        return ephemeral_policy.is_ephemeral_active()
    if body.get("ephemeral") is True:
        return True
    sid = str(body.get("session_id") or "").strip()
    return ephemeral_policy.is_ephemeral_active(sid)


_OPENAI_DEFAULT_PORT = 1234
_OPENAI_LOG_BUFFER_MAX = 500
_OPENAI_PAYLOAD_CACHE_MAX = 100
_OPENAI_PAYLOAD_MAX_BYTES = 65536
_OPENAI_BEARER_SECRET_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{4,}")
_OPENAI_HUGUR_KEY_RE = re.compile(r"sk-hugur-[A-Za-z0-9_-]+")
_OPENAI_DATA_URI_BASE64_RE = re.compile(
    r"^data:([a-zA-Z0-9.+/-]+);base64,(.+)$", re.DOTALL
)
_OPENAI_LARGE_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=_-]{4096,}$")
_OPENAI_SENSITIVE_FIELD_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "x-api-key",
        "x-pai-token",
        "x-hugur-token",
    }
)
_OPENAI_HTTP_STATUS_TEXT = {
    200: "200 OK",
    204: "204 No Content",
    400: "400 Bad Request",
    401: "401 Unauthorized",
    403: "403 Forbidden",
    404: "404 Not Found",
    409: "409 Conflict",
    413: "413 Payload Too Large",
    415: "415 Unsupported Media Type",
    500: "500 Internal Server Error",
    502: "502 Bad Gateway",
}


def _generate_local_openai_api_key() -> str:
    """Generate a local-only Bearer key separate from PAI_BRIDGE_TOKEN."""
    return "sk-hugur-" + secrets.token_urlsafe(24)


def _mask_local_openai_api_key(key: str) -> str:
    """Return a display-safe masked preview of the local Bearer key."""
    if not key:
        return ""
    if len(key) <= 4:
        return "••••••••"
    prefix = "sk-hugur-" if key.startswith("sk-hugur-") else ""
    return f"{prefix}••••••••{key[-4:]}"


def _redact_openai_request_headers(headers: Any) -> dict[str, str]:
    """Extract safe request headers for logging, always redacting Authorization and x-api-key."""
    redacted: dict[str, str] = {}
    if not headers:
        return redacted
    for key in (
        "Host",
        "Origin",
        "User-Agent",
        "Content-Type",
        "Authorization",
        "x-api-key",
        "anthropic-version",
    ):
        val = headers.get(key)
        if not val:
            continue
        if key == "Authorization":
            val_str = str(val).strip()
            if val_str.lower().startswith("bearer "):
                redacted[key] = "Bearer [REDACTED]"
            else:
                redacted[key] = "[REDACTED]"
        elif key == "x-api-key":
            redacted[key] = "[REDACTED]"
        else:
            redacted[key] = _scrub_openai_secrets_in_text(str(val)[:256])
    return redacted


def _scrub_openai_secrets_in_text(text: str) -> str:
    """Scrub Bearer tokens and sk-hugur- keys from arbitrary text."""
    if not text:
        return text
    cleaned = _OPENAI_BEARER_SECRET_RE.sub("Bearer [REDACTED]", text)
    cleaned = _OPENAI_HUGUR_KEY_RE.sub("sk-hugur-[REDACTED]", cleaned)
    return cleaned
