"""Shared reasoning effort validation, provider mapping, and HTTP 400 error matching helpers."""

from __future__ import annotations

from typing import Any

VALID_REASONING_EFFORT_LEVELS: tuple[str, ...] = (
    "auto",
    "off",
    "low",
    "medium",
    "high",
)

UNSUPPORTED_REASONING_ERROR_TOKENS: tuple[str, ...] = (
    "reasoning_effort",
    "reasoning",
    "unknown field",
    "unrecognized",
    "unsupported",
    "unexpected",
    "additional properties",
    "invalid param",
)

OLLAMA_UNSUPPORTED_THINK_TOKENS: tuple[str, ...] = (
    "think",
    "does not support thinking",
)


def sanitize_reasoning_effort(val: Any, default: str = "auto") -> str:
    """Validate reasoning_effort against the allowlist; fall back to default ('auto')."""
    if not isinstance(val, str):
        return default
    cleaned = val.strip().lower()
    if cleaned in VALID_REASONING_EFFORT_LEVELS:
        return cleaned
    return default


def normalize_openai_reasoning_effort(raw: Any) -> str | None:
    """Normalize reasoning_effort for OpenAI-compatible and llama-server endpoints.

    Returns None on empty/invalid/'auto', maps 'off'/'none' to 'none', and
    returns 'low'/'medium'/'high' unchanged.
    """
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    if val in ("", "auto"):
        return None
    if val in ("off", "none"):
        return "none"
    if val in ("low", "medium", "high"):
        return val
    return None


def build_provider_reasoning_params(
    reasoning_effort: str | None,
    provider: str,
) -> dict[str, Any]:
    """Map canonical reasoning_effort to provider-specific request fields.

    Returns an empty dict when reasoning_effort is 'auto' or invalid so non-reasoning
    models and older runtimes never receive unknown keys.
    """
    level = sanitize_reasoning_effort(reasoning_effort, default="auto")
    if level == "auto":
        return {}
    prov = (provider or "").strip().lower()
    if prov == "ollama":
        if level == "off":
            return {"think": False}
        return {"think": level}
    if prov in ("llama_cpp", "llama-server", "openai", "cloud"):
        if level == "off":
            return {"reasoning_effort": "none"}
        return {"reasoning_effort": level}
    return {}


def is_unsupported_reasoning_param_error(
    status_code: int,
    err_text: str,
    *,
    include_ollama_tokens: bool = False,
) -> bool:
    """Detect HTTP 400 errors indicating the endpoint/model rejected a reasoning parameter."""
    if status_code != 400:
        return False
    low = (err_text or "").lower()
    if not low:
        return False
    tokens = (
        UNSUPPORTED_REASONING_ERROR_TOKENS + OLLAMA_UNSUPPORTED_THINK_TOKENS
        if include_ollama_tokens
        else UNSUPPORTED_REASONING_ERROR_TOKENS
    )
    return any(tok in low for tok in tokens)
