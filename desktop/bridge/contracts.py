"""Stdlib-only declarative HTTP route and SSE contract validation for the HUGUR Bridge.

Uses Python 3.12 ``dataclasses`` and ``typing`` annotations exclusively (zero
third-party runtime dependencies) to validate:
  - Required fields, scalar types (strict bool vs int/float separation, finite floats)
  - Numeric bounds (``min_value`` / ``max_value``) and sequence/string lengths
  - Enum / Literal / explicit ``choices`` constraints
  - Nested lists and nested dataclass objects
  - ``BridgeEventBus`` event types (``chat_job``, ``cowork``, ``memory``,
    ``office``, ``update``, plus ``health``) and all 6 desktop SSE streams
    (``/api/events/stream``, ``/api/system/runtime_stream``, ``/api/chat/stream``,
    ``/api/logs/stream``, ``/api/hub/queue/stream``, ``/api/models/pull``).

Also exports a deterministic JSON contract manifest and sample SSE wire fixtures
for cross-layer Python and Node.js contract tests.
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import math
import os
import sys
import types
import typing
from typing import Any, Literal, get_args, get_origin, get_type_hints

sys.dont_write_bytecode = True

_CONTRACT_META_KEY = "hugur_contract"


@dataclasses.dataclass(frozen=True)
class FieldError:
    """Single structured validation error for a request, query, or SSE field."""

    field: str
    message: str
    code: str = "invalid_value"

    def to_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "message": self.message,
            "code": self.code,
        }


class ContractValidationError(ValueError):
    """Raised when an HTTP request, query, or SSE event violates its contract."""

    def __init__(
        self,
        message: str,
        field_errors: list[FieldError] | None = None,
        *,
        error_code: str = "validation_error",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.field_errors: list[FieldError] = list(field_errors or [])
        self.error_code = error_code

    def to_response_dict(self) -> dict[str, Any]:
        return {
            "success": False,
            "error": self.message,
            "error_code": self.error_code,
            "field_errors": [fe.to_dict() for fe in self.field_errors],
        }


def contract_field(
    *,
    default: Any = dataclasses.MISSING,
    default_factory: Any = dataclasses.MISSING,
    min_value: int | float | None = None,
    max_value: int | float | None = None,
    min_length: int | None = None,
    max_length: int | None = None,
    choices: tuple[Any, ...] | None = None,
    allow_none_default: bool = False,
    description: str = "",
) -> Any:
    """Declare a dataclass field with stdlib contract validation metadata."""
    meta: dict[str, Any] = {
        _CONTRACT_META_KEY: {
            "min_value": min_value,
            "max_value": max_value,
            "min_length": min_length,
            "max_length": max_length,
            "choices": choices,
            "allow_none_default": allow_none_default,
            "description": description,
        }
    }
    if default is not dataclasses.MISSING:
        return dataclasses.field(default=default, metadata=meta)
    if default_factory is not dataclasses.MISSING:
        return dataclasses.field(default_factory=default_factory, metadata=meta)
    return dataclasses.field(metadata=meta)


def _get_field_rules(f: dataclasses.Field[Any]) -> dict[str, Any]:
    raw = f.metadata.get(_CONTRACT_META_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _unwrap_optional(annotation: Any) -> tuple[Any, bool]:
    origin = get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        allows_none = len(non_none) != len(args)
        if len(non_none) == 1:
            return non_none[0], allows_none
        return annotation, allows_none
    return annotation, False


def _field_has_default(f: dataclasses.Field[Any]) -> bool:
    return (
        f.default is not dataclasses.MISSING
        or f.default_factory is not dataclasses.MISSING
    )


def _get_field_default(f: dataclasses.Field[Any]) -> Any:
    if f.default is not dataclasses.MISSING:
        return f.default
    if f.default_factory is not dataclasses.MISSING:
        return f.default_factory()
    return None


def _validate_value(
    value: Any,
    expected_type: Any,
    field_path: str,
    rules: dict[str, Any],
    errors: list[FieldError],
) -> Any:
    base_type, allows_none = _unwrap_optional(expected_type)

    if base_type is Any:
        return value

    if value is None:
        if allows_none:
            return None
        errors.append(
            FieldError(field_path, "Value cannot be null.", code="null_not_allowed")
        )
        return None

    origin = get_origin(base_type)

    # Literal[...]
    if origin is Literal:
        allowed = get_args(base_type)
        if value not in allowed:
            errors.append(
                FieldError(
                    field_path,
                    f"Value must be one of {list(allowed)!r}.",
                    code="invalid_choice",
                )
            )
            return value
        return value

    # Union of non-None types (e.g. int | float)
    if origin in (typing.Union, types.UnionType):
        union_args = [a for a in get_args(base_type) if a is not type(None)]
        for candidate in union_args:
            probe_errors: list[FieldError] = []
            coerced = _validate_value(value, candidate, field_path, rules, probe_errors)
            if not probe_errors:
                return coerced
        errors.append(
            FieldError(
                field_path,
                f"Value does not match any allowed type for {field_path}.",
                code="invalid_type",
            )
        )
        return value

    # Enum subclass
    if isinstance(base_type, type) and issubclass(base_type, enum.Enum):
        try:
            return base_type(value)
        except ValueError:
            allowed_vals = [m.value for m in base_type]
            errors.append(
                FieldError(
                    field_path,
                    f"Value must be one of {allowed_vals!r}.",
                    code="invalid_choice",
                )
            )
            return value

    # Scalar bool (checked before int because bool is a subclass of int)
    if base_type is bool:
        if not isinstance(value, bool):
            errors.append(
                FieldError(field_path, "Expected a boolean.", code="invalid_type")
            )
            return value
        return value

    # Scalar int (strict: reject bool, float, str, list, dict)
    if base_type is int:
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(
                FieldError(field_path, "Expected an integer.", code="invalid_type")
            )
            return value
        _check_numeric_bounds(value, field_path, rules, errors)
        _check_choices(value, field_path, rules, errors)
        return value

    # Scalar float (accepts finite int/float, rejects bool/str/NaN/Inf)
    if base_type is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(
                FieldError(field_path, "Expected a number.", code="invalid_type")
            )
            return value
        fval = float(value)
        if not math.isfinite(fval):
            errors.append(
                FieldError(
                    field_path,
                    "Expected a finite number.",
                    code="non_finite_number",
                )
            )
            return fval
        _check_numeric_bounds(fval, field_path, rules, errors)
        _check_choices(fval, field_path, rules, errors)
        return fval

    # Scalar str
    if base_type is str:
        if not isinstance(value, str):
            errors.append(
                FieldError(field_path, "Expected a string.", code="invalid_type")
            )
            return value
        min_len = rules.get("min_length")
        max_len = rules.get("max_length")
        if min_len is not None and len(value) < min_len:
            errors.append(
                FieldError(
                    field_path,
                    f"String length must be at least {min_len}.",
                    code="min_length",
                )
            )
        if max_len is not None and len(value) > max_len:
            errors.append(
                FieldError(
                    field_path,
                    f"String length must be at most {max_len}.",
                    code="max_length",
                )
            )
        _check_choices(value, field_path, rules, errors)
        return value

    # list[ItemType]
    if base_type is list or origin is list:
        if not isinstance(value, list):
            errors.append(
                FieldError(field_path, "Expected a list.", code="invalid_type")
            )
            return value
        min_len = rules.get("min_length")
        max_len = rules.get("max_length")
        if min_len is not None and len(value) < min_len:
            errors.append(
                FieldError(
                    field_path,
                    f"List must contain at least {min_len} item(s).",
                    code="min_length",
                )
            )
        if max_len is not None and len(value) > max_len:
            errors.append(
                FieldError(
                    field_path,
                    f"List must contain at most {max_len} item(s).",
                    code="max_length",
                )
            )
        item_args = get_args(base_type)
        item_type = item_args[0] if item_args else Any
        validated_items: list[Any] = []
        for idx, elem in enumerate(value):
            validated_items.append(
                _validate_value(elem, item_type, f"{field_path}[{idx}]", {}, errors)
            )
        return validated_items

    # dict[K, V]
    if base_type is dict or origin is dict:
        if not isinstance(value, dict):
            errors.append(
                FieldError(field_path, "Expected an object.", code="invalid_type")
            )
            return value
        kv_args = get_args(base_type)
        if len(kv_args) == 2 and (kv_args[0] is not Any or kv_args[1] is not Any):
            k_type, v_type = kv_args
            out_dict: dict[Any, Any] = {}
            for k, v in value.items():
                vk = _validate_value(k, k_type, f"{field_path}.<key>", {}, errors)
                vv = _validate_value(v, v_type, f"{field_path}.{k}", {}, errors)
                out_dict[vk] = vv
            return out_dict
        return value

    # Nested dataclass
    if dataclasses.is_dataclass(base_type) and isinstance(base_type, type):
        if not isinstance(value, dict):
            errors.append(
                FieldError(field_path, "Expected an object.", code="invalid_type")
            )
            return value
        try:
            return validate_payload(base_type, value, _prefix=field_path)
        except ContractValidationError as exc:
            errors.extend(exc.field_errors)
            return value

    return value


def _check_numeric_bounds(
    value: int | float,
    field_path: str,
    rules: dict[str, Any],
    errors: list[FieldError],
) -> None:
    min_val = rules.get("min_value")
    max_val = rules.get("max_value")
    if min_val is not None and value < min_val:
        errors.append(
            FieldError(
                field_path,
                f"Value must be >= {min_val}.",
                code="min_value",
            )
        )
    if max_val is not None and value > max_val:
        errors.append(
            FieldError(
                field_path,
                f"Value must be <= {max_val}.",
                code="max_value",
            )
        )


def _check_choices(
    value: Any,
    field_path: str,
    rules: dict[str, Any],
    errors: list[FieldError],
) -> None:
    choices = rules.get("choices")
    if choices is not None and value not in choices:
        errors.append(
            FieldError(
                field_path,
                f"Value must be one of {list(choices)!r}.",
                code="invalid_choice",
            )
        )


def validate_payload[T](
    schema: type[T],
    raw: Any,
    *,
    allow_extra: bool = True,
    _prefix: str = "",
) -> T:
    """Validate a JSON-decoded dict against a dataclass schema and return an instance."""
    if not dataclasses.is_dataclass(schema):
        raise TypeError(f"Schema must be a dataclass type, got {schema!r}")

    if not isinstance(raw, dict):
        field_name = _prefix or "$body"
        raise ContractValidationError(
            "Request body must be a JSON object.",
            [FieldError(field_name, "Expected a JSON object.", code="invalid_type")],
        )

    hints = get_type_hints(schema)
    schema_fields = dataclasses.fields(schema)
    known_names = {f.name for f in schema_fields}
    errors: list[FieldError] = []
    kwargs: dict[str, Any] = {}

    if not allow_extra:
        for extra_key in sorted(set(raw.keys()) - known_names):
            fpath = f"{_prefix}.{extra_key}" if _prefix else extra_key
            errors.append(
                FieldError(
                    fpath,
                    f"Unexpected field '{extra_key}'.",
                    code="unexpected_field",
                )
            )

    for f in schema_fields:
        fpath = f"{_prefix}.{f.name}" if _prefix else f.name
        expected_type = hints.get(f.name, Any)
        rules = _get_field_rules(f)
        has_default = _field_has_default(f)

        if f.name not in raw:
            if has_default:
                kwargs[f.name] = _get_field_default(f)
            else:
                errors.append(
                    FieldError(fpath, "Field is required.", code="required_field")
                )
            continue

        val = raw[f.name]
        if val is None and rules.get("allow_none_default") and has_default:
            kwargs[f.name] = _get_field_default(f)
            continue

        kwargs[f.name] = _validate_value(val, expected_type, fpath, rules, errors)

    if errors:
        first = errors[0]
        summary = (
            f"Validation failed for '{first.field}': {first.message}"
            if len(errors) == 1
            else f"Validation failed ({len(errors)} field errors; first: '{first.field}': {first.message})"
        )
        raise ContractValidationError(summary, errors)

    return schema(**kwargs)


def validate_query_params[T](
    schema: type[T],
    query_params: dict[str, list[str]],
) -> T:
    """Validate URL query parameters (dict[str, list[str]]) against a dataclass schema."""
    if not dataclasses.is_dataclass(schema):
        raise TypeError(f"{schema!r} is not a dataclass")
    hints = get_type_hints(schema)
    normalized: dict[str, Any] = {}
    errors: list[FieldError] = []

    for f in dataclasses.fields(schema):
        if f.name not in query_params:
            continue
        raw_vals = query_params.get(f.name) or []
        if not raw_vals:
            continue
        raw_str = raw_vals[0]
        base_type, _ = _unwrap_optional(hints.get(f.name, Any))
        origin = get_origin(base_type)
        if base_type is list or origin is list:
            normalized[f.name] = list(raw_vals)
        elif base_type is int:
            try:
                normalized[f.name] = int(raw_str)
            except ValueError:
                errors.append(
                    FieldError(f.name, "Expected an integer.", code="invalid_type")
                )
        elif base_type is float:
            try:
                normalized[f.name] = float(raw_str)
            except ValueError:
                errors.append(
                    FieldError(f.name, "Expected a number.", code="invalid_type")
                )
        elif base_type is bool:
            low = raw_str.strip().lower()
            if low in ("1", "true", "yes"):
                normalized[f.name] = True
            elif low in ("0", "false", "no"):
                normalized[f.name] = False
            else:
                errors.append(
                    FieldError(f.name, "Expected a boolean.", code="invalid_type")
                )
        else:
            normalized[f.name] = raw_str

    if errors:
        first = errors[0]
        raise ContractValidationError(
            f"Validation failed for query parameter '{first.field}': {first.message}",
            errors,
        )

    return validate_payload(schema, normalized)


# ---------------------------------------------------------------------------
# Route request schemas (8 high-risk numeric-cast routes migrated first)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SkillsOptimizeRequest:
    """Request contract for POST /api/skills/optimize."""

    skill_id: str = contract_field(default="", allow_none_default=True)
    project_path: str = contract_field(default="", allow_none_default=True)
    scenarios: list[Any] | None = None
    criteria: list[Any] | None = None
    held_out_scenarios: list[Any] | None = None
    max_rounds: int = contract_field(
        default=2, min_value=1, max_value=4, allow_none_default=True
    )
    max_model_calls: int = contract_field(
        default=64, min_value=1, max_value=128, allow_none_default=True
    )
    apply_changes: bool = contract_field(default=False, allow_none_default=True)
    ephemeral: bool = contract_field(default=False, allow_none_default=True)
    session_id: str | None = None


@dataclasses.dataclass(frozen=True)
class FinetuneDatasetRequest:
    """Request contract for POST /api/finetune/dataset."""

    max_examples: int = contract_field(
        default=200, min_value=5, max_value=1000, allow_none_default=True
    )
    extra_pairs: list[dict[str, Any]] | None = None


@dataclasses.dataclass(frozen=True)
class FinetuneBuildSplitsRequest:
    """Request contract for POST /api/finetune/build_splits."""

    max_examples: int = contract_field(
        default=400, min_value=5, max_value=2000, allow_none_default=True
    )
    extra_pairs: list[dict[str, Any]] | None = None


@dataclasses.dataclass(frozen=True)
class FinetuneGenerateRequest:
    """Request contract for POST /api/finetune/generate."""

    recipe_id: str = contract_field(default="gemma3-270m", allow_none_default=True)
    dataset_path: str | None = None
    output_name: str = contract_field(
        default="hugur-custom-lora", allow_none_default=True
    )
    max_steps: int = contract_field(
        default=60, min_value=1, max_value=100000, allow_none_default=True
    )
    lora_r: int = contract_field(
        default=16, min_value=1, max_value=512, allow_none_default=True
    )
    enable_grpo_stage: bool = contract_field(default=False, allow_none_default=True)


@dataclasses.dataclass(frozen=True)
class GraphQueryRequest:
    """Request contract for POST /api/graph/query."""

    project_path: str = contract_field(default="", allow_none_default=True)
    question: str = contract_field(default="", allow_none_default=True)
    mode: str = contract_field(
        default="bfs",
        choices=("bfs", "dfs", "hybrid", "semantic", "auto"),
        allow_none_default=True,
    )
    depth: int = contract_field(
        default=2, min_value=1, max_value=16, allow_none_default=True
    )
    token_budget: int = contract_field(
        default=1800, min_value=64, max_value=128000, allow_none_default=True
    )
    seeds: list[str] | None = None


@dataclasses.dataclass(frozen=True)
class GraphAffectedRequest:
    """Request contract for POST /api/graph/affected."""

    project_path: str = contract_field(default="", allow_none_default=True)
    changed_files: list[str] = contract_field(
        default_factory=list, allow_none_default=True
    )
    hops: int = contract_field(
        default=2, min_value=1, max_value=16, allow_none_default=True
    )


@dataclasses.dataclass(frozen=True)
class DesktopStateRequest:
    """Request contract for POST /api/desktop/state."""

    confirm: bool = contract_field(default=False, allow_none_default=True)
    max_nodes: int = contract_field(
        default=80, min_value=1, max_value=5000, allow_none_default=True
    )


@dataclasses.dataclass(frozen=True)
class DesktopVerifyWebappRequest:
    """Request contract for POST /api/desktop/verify_webapp."""

    url: str = contract_field(default="", allow_none_default=True)
    timeout_sec: float = contract_field(
        default=8.0, min_value=0.1, max_value=120.0, allow_none_default=True
    )
    capture_screenshot: bool = contract_field(default=False, allow_none_default=True)


# ---------------------------------------------------------------------------
# SSE Event Schemas (5 BridgeEventBus types + 6 desktop SSE streams)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ChatJobSseEvent:
    """BridgeEventBus 'chat_job' event payload."""

    task_id: str = contract_field(min_length=1)
    session_id: str = contract_field(default="", allow_none_default=True)
    status: str = contract_field(default="", allow_none_default=True)
    phase: str = contract_field(default="", allow_none_default=True)
    model: str = contract_field(default="", allow_none_default=True)
    prompt: str = contract_field(default="", allow_none_default=True)
    error: str | None = None


@dataclasses.dataclass(frozen=True)
class CoworkSseEvent:
    """BridgeEventBus 'cowork' event payload."""

    task_id: str = contract_field(min_length=1)
    status: str = contract_field(min_length=1)
    action: str = contract_field(default="", allow_none_default=True)
    title: str = contract_field(default="", allow_none_default=True)
    task: dict[str, Any] | None = None


@dataclasses.dataclass(frozen=True)
class MemorySseEvent:
    """BridgeEventBus 'memory' event payload."""

    success: bool = True
    state: str | None = None
    active_model: str | None = None
    loading_model: str | None = None
    preload_error: dict[str, Any] | None = None
    vram_used_mb: int | float | None = None
    vram_total_mb: int | float | None = None


@dataclasses.dataclass(frozen=True)
class OfficeSseEvent:
    """BridgeEventBus 'office' event payload."""

    run_id: str = contract_field(min_length=1)
    success: bool = True
    status: str | None = None
    active_role: str | None = None
    delta: bool = False


@dataclasses.dataclass(frozen=True)
class UpdateSseEvent:
    """BridgeEventBus 'update' event payload."""

    current_version: str | None = None
    download_state: dict[str, Any] | None = None
    status: str | None = None


@dataclasses.dataclass(frozen=True)
class HealthSseEvent:
    """Raw 'health' SSE frame on /api/events/stream."""

    status: str = contract_field(default="ready", allow_none_default=True)
    online: bool | None = None
    ollama_online: bool | None = None
    active_model: str | None = None


@dataclasses.dataclass(frozen=True)
class SnapshotSseEvent:
    """Initial 'snapshot' SSE frame on /api/events/stream."""

    health: dict[str, Any]
    memory: dict[str, Any]
    office: dict[str, Any]
    update: dict[str, Any]
    cowork: dict[str, Any]
    mode: str = contract_field(choices=("foreground", "background"))


@dataclasses.dataclass(frozen=True)
class TelemetrySseEvent:
    """Raw 'telemetry' SSE frame on /api/system/runtime_stream."""

    state: str = contract_field(min_length=1)
    version: int | None = None
    active_model: str | None = None
    progress_pct: int | float | None = None
    vram_used_mb: int | float | None = None
    vram_total_mb: int | float | None = None
    avail_ram_mb: int | float | None = None
    active_engines: list[str] | None = None
    loading_model: str | None = None
    preload_error: dict[str, Any] | None = None


@dataclasses.dataclass(frozen=True)
class ChatStreamDeltaEvent:
    """Chat stream 'token' / 'thinking' / 'think' / 'status' frame payload."""

    delta: str | None = None
    text: str | None = None
    phase: str | None = None
    message: str | None = None


@dataclasses.dataclass(frozen=True)
class ChatStreamDoneEvent:
    """Chat stream 'done' terminal frame payload."""

    result: dict[str, Any] | None = None
    response: str | None = None
    assistant_turn_id: str | None = None


@dataclasses.dataclass(frozen=True)
class ChatStreamAbortedEvent:
    """Chat stream 'aborted' terminal frame payload."""

    error: str = contract_field(default="Task stopped by user", allow_none_default=True)
    partial_text: str = contract_field(default="", allow_none_default=True)
    partial_thinking: str = contract_field(default="", allow_none_default=True)


@dataclasses.dataclass(frozen=True)
class ChatStreamErrorEvent:
    """Chat stream 'error' terminal frame payload."""

    error: str = contract_field(min_length=1)


@dataclasses.dataclass(frozen=True)
class LogStreamEntryEvent:
    """Developer log stream (/api/logs/stream) default 'message' frame payload."""

    id: int = contract_field(min_value=0)
    level: str = contract_field(min_length=1)
    message: str = contract_field(default="", allow_none_default=True)
    source: str | None = None
    ts: float | int | str | None = None


@dataclasses.dataclass(frozen=True)
class HubQueueSseEvent:
    """Hub download queue stream (/api/hub/queue/stream) frame payload."""

    type: str = contract_field(min_length=1)
    jobs: list[dict[str, Any]] | None = None
    job: dict[str, Any] | None = None
    ts: float | int | None = None


@dataclasses.dataclass(frozen=True)
class ModelPullSseEvent:
    """Model pull stream (/api/models/pull) frame payload."""

    status: str = contract_field(min_length=1)
    message: str | None = None
    error: str | None = None
    completed: int | float | None = None
    total: int | float | None = None


# Canonical registries of SSE event schemas
BRIDGE_EVENT_BUS_SCHEMAS: dict[str, type[Any]] = {
    "chat_job": ChatJobSseEvent,
    "cowork": CoworkSseEvent,
    "memory": MemorySseEvent,
    "office": OfficeSseEvent,
    "update": UpdateSseEvent,
    "health": HealthSseEvent,
}

EVENTS_STREAM_SCHEMAS: dict[str, type[Any]] = {
    **BRIDGE_EVENT_BUS_SCHEMAS,
    "snapshot": SnapshotSseEvent,
}

CHAT_STREAM_SCHEMAS: dict[str, type[Any]] = {
    "token": ChatStreamDeltaEvent,
    "thinking": ChatStreamDeltaEvent,
    "think": ChatStreamDeltaEvent,
    "status": ChatStreamDeltaEvent,
    "phase": ChatStreamDeltaEvent,
    "tool_start": ChatStreamDeltaEvent,
    "tool_end": ChatStreamDeltaEvent,
    "reset": ChatStreamDeltaEvent,
    "message": ChatStreamDeltaEvent,
    "done": ChatStreamDoneEvent,
    "aborted": ChatStreamAbortedEvent,
    "error": ChatStreamErrorEvent,
}

SSE_STREAM_CONTRACTS: dict[str, dict[str, type[Any]]] = {
    "/api/events/stream": EVENTS_STREAM_SCHEMAS,
    "/api/system/runtime_stream": {"telemetry": TelemetrySseEvent},
    "/api/chat/stream": CHAT_STREAM_SCHEMAS,
    "/api/logs/stream": {"message": LogStreamEntryEvent},
    "/api/hub/queue/stream": {"message": HubQueueSseEvent},
    "/api/models/pull": {"message": ModelPullSseEvent},
}


def is_strict_sse_validation_enabled() -> bool:
    """Return True when strict SSE payload validation should raise on schema violations."""
    env_flag = os.environ.get("HUGUR_STRICT_CONTRACTS", "").strip().lower()
    if env_flag in ("1", "true", "yes", "strict"):
        return True
    if env_flag in ("0", "false", "no", "off"):
        return False
    # Automatically strict when running under unittest or pytest
    return "unittest" in sys.modules or "pytest" in sys.modules


def validate_sse_event(
    ev_type: str,
    payload: Any,
    *,
    stream: str | None = None,
    strict: bool | None = None,
) -> Any | None:
    """Validate an SSE event payload against its registered contract.

    In strict mode (tests or ``HUGUR_STRICT_CONTRACTS=1``), raises
    ``ContractValidationError`` on unknown event types or invalid payloads.
    In non-strict mode, returns ``None`` on violation so live runtime streams
    remain resilient while logging diagnostics at the caller.
    """
    use_strict = is_strict_sse_validation_enabled() if strict is None else strict
    if stream is not None:
        registry = SSE_STREAM_CONTRACTS.get(stream, {})
    else:
        registry = BRIDGE_EVENT_BUS_SCHEMAS

    schema = registry.get(ev_type)
    if schema is None:
        err = ContractValidationError(
            f"Unknown SSE event type '{ev_type}'"
            + (f" for stream '{stream}'." if stream else " on BridgeEventBus."),
            [
                FieldError(
                    "event", f"Unknown event type '{ev_type}'.", code="unknown_event"
                )
            ],
        )
        if use_strict:
            raise err
        return None

    try:
        return validate_payload(schema, payload, allow_extra=True)
    except ContractValidationError:
        if use_strict:
            raise
        return None


# ---------------------------------------------------------------------------
# Deterministic JSON contract manifest & SSE fixture export
# ---------------------------------------------------------------------------


def _type_to_manifest_name(annotation: Any) -> str:
    base, allows_none = _unwrap_optional(annotation)
    origin = get_origin(base)
    if base is Any:
        name = "any"
    elif base is str:
        name = "string"
    elif base is bool:
        name = "boolean"
    elif base is int:
        name = "integer"
    elif base is float:
        name = "number"
    elif base is list or origin is list:
        args = get_args(base)
        inner = _type_to_manifest_name(args[0]) if args else "any"
        name = f"array<{inner}>"
    elif base is dict or origin is dict:
        name = "object"
    elif origin is Literal:
        name = "literal"
    elif origin in (typing.Union, types.UnionType):
        parts = [
            _type_to_manifest_name(a) for a in get_args(base) if a is not type(None)
        ]
        name = "|".join(parts)
    elif dataclasses.is_dataclass(base) and isinstance(base, type):
        name = base.__name__
    else:
        name = getattr(base, "__name__", str(base))
    return f"{name}|null" if allows_none else name


def schema_to_manifest(schema: type[Any]) -> dict[str, Any]:
    """Serialize a dataclass schema into a deterministic JSON-compatible dict."""
    hints = get_type_hints(schema)
    fields_out: dict[str, dict[str, Any]] = {}
    required: list[str] = []

    for f in dataclasses.fields(schema):
        ann = hints.get(f.name, Any)
        rules = _get_field_rules(f)
        has_def = _field_has_default(f)
        if not has_def:
            required.append(f.name)
        entry: dict[str, Any] = {
            "type": _type_to_manifest_name(ann),
            "required": not has_def,
        }
        if rules.get("min_value") is not None:
            entry["min_value"] = rules["min_value"]
        if rules.get("max_value") is not None:
            entry["max_value"] = rules["max_value"]
        if rules.get("min_length") is not None:
            entry["min_length"] = rules["min_length"]
        if rules.get("max_length") is not None:
            entry["max_length"] = rules["max_length"]
        if rules.get("choices") is not None:
            entry["choices"] = list(rules["choices"])
        if f.default is not dataclasses.MISSING:
            entry["default"] = f.default
        fields_out[f.name] = entry

    return {
        "name": schema.__name__,
        "required": sorted(required),
        "fields": fields_out,
    }


def _format_sse_wire(
    event_name: str | None,
    payload: dict[str, Any],
    *,
    event_id: int | None = None,
) -> str:
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event_name is not None:
        lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(payload, sort_keys=True, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


def export_sse_fixtures() -> dict[str, Any]:
    """Generate deterministic, contract-validated SSE fixtures for all 6 streams and 5 bus types."""
    bus_samples: dict[str, dict[str, Any]] = {
        "chat_job": {
            "task_id": "task-contract-1",
            "session_id": "sess-contract-1",
            "status": "completed",
            "phase": "Done",
            "model": "qwen2.5-coder:7b",
            "prompt": "Summarize contract status",
            "error": None,
        },
        "cowork": {
            "action": "updated",
            "task_id": "cw-contract-1",
            "status": "RUNNING",
            "title": "Audit bridge contracts",
            "task": {
                "task_id": "cw-contract-1",
                "status": "RUNNING",
                "title": "Audit bridge contracts",
            },
        },
        "memory": {
            "success": True,
            "state": "IDLE",
            "active_model": "qwen2.5-coder:7b",
            "vram_used_mb": 2048,
            "vram_total_mb": 8192,
            "loading_model": None,
            "preload_error": None,
        },
        "office": {
            "success": True,
            "run_id": "office-contract-1",
            "status": "RUNNING",
            "active_role": "qa_engineer",
            "delta": True,
        },
        "update": {
            "current_version": "1.5.4-beta.9",
            "download_state": {"status": "downloading", "progress_pct": 45},
        },
        "health": {
            "status": "ready",
            "online": True,
            "ollama_online": True,
            "active_model": "qwen2.5-coder:7b",
        },
    }

    # Validate every bus sample against its strict Python contract
    for ev_name, sample in bus_samples.items():
        validate_sse_event(ev_name, sample, strict=True)

    snapshot_payload: dict[str, Any] = {
        "mode": "foreground",
        "health": bus_samples["health"],
        "memory": bus_samples["memory"],
        "office": bus_samples["office"],
        "update": bus_samples["update"],
        "cowork": {
            "success": True,
            "tasks": [
                {
                    "task_id": "cw-contract-1",
                    "status": "RUNNING",
                    "title": "Audit bridge contracts",
                }
            ],
        },
    }
    validate_sse_event(
        "snapshot", snapshot_payload, stream="/api/events/stream", strict=True
    )

    telemetry_payload: dict[str, Any] = {
        "state": "BUSY",
        "version": 3,
        "active_model": "qwen2.5-coder:7b",
        "progress_pct": 100,
        "vram_used_mb": 4096,
        "vram_total_mb": 8192,
        "avail_ram_mb": 16384.0,
        "active_engines": ["ollama"],
        "loading_model": None,
        "preload_error": None,
    }
    validate_sse_event(
        "telemetry", telemetry_payload, stream="/api/system/runtime_stream", strict=True
    )

    chat_token_payload = {"delta": "Hello "}
    chat_done_payload = {
        "result": {"response": "Hello world", "assistant_turn_id": "turn-contract-1"}
    }
    chat_aborted_payload = {
        "error": "Task stopped by user",
        "partial_text": "Hello",
        "partial_thinking": "",
    }
    chat_error_payload = {"error": "Model backend unavailable"}
    for ev_name, sample in (
        ("token", chat_token_payload),
        ("done", chat_done_payload),
        ("aborted", chat_aborted_payload),
        ("error", chat_error_payload),
    ):
        validate_sse_event(ev_name, sample, stream="/api/chat/stream", strict=True)

    log_payload = {
        "id": 1,
        "level": "INFO",
        "source": "bridge",
        "message": "Bridge contract stream ready",
        "ts": 1700000000.0,
    }
    validate_sse_event("message", log_payload, stream="/api/logs/stream", strict=True)

    hub_payload = {
        "type": "snapshot",
        "jobs": [{"id": "hub-job-1", "status": "queued"}],
        "ts": 1700000000.0,
    }
    validate_sse_event(
        "message", hub_payload, stream="/api/hub/queue/stream", strict=True
    )

    pull_progress_payload = {
        "status": "Downloading weights",
        "completed": 5242880,
        "total": 10485760,
    }
    pull_success_payload = {
        "status": "success",
        "message": "Model ready",
    }
    validate_sse_event(
        "message", pull_progress_payload, stream="/api/models/pull", strict=True
    )
    validate_sse_event(
        "message", pull_success_payload, stream="/api/models/pull", strict=True
    )

    streams: dict[str, list[dict[str, Any]]] = {
        "/api/events/stream": [
            {
                "event": "snapshot",
                "payload": snapshot_payload,
                "wire": _format_sse_wire("snapshot", snapshot_payload, event_id=1),
            },
            *[
                {
                    "event": ev_name,
                    "payload": bus_samples[ev_name],
                    "wire": _format_sse_wire(
                        ev_name, bus_samples[ev_name], event_id=idx + 2
                    ),
                }
                for idx, ev_name in enumerate(
                    ("health", "memory", "office", "update", "cowork", "chat_job")
                )
            ],
        ],
        "/api/system/runtime_stream": [
            {
                "event": "telemetry",
                "payload": telemetry_payload,
                "wire": _format_sse_wire("telemetry", telemetry_payload),
            }
        ],
        "/api/chat/stream": [
            {
                "event": "token",
                "payload": chat_token_payload,
                "wire": _format_sse_wire("token", chat_token_payload, event_id=0),
            },
            {
                "event": "done",
                "payload": chat_done_payload,
                "wire": _format_sse_wire("done", chat_done_payload, event_id=1),
            },
            {
                "event": "aborted",
                "payload": chat_aborted_payload,
                "wire": _format_sse_wire("aborted", chat_aborted_payload, event_id=2),
            },
            {
                "event": "error",
                "payload": chat_error_payload,
                "wire": _format_sse_wire("error", chat_error_payload, event_id=3),
            },
        ],
        "/api/logs/stream": [
            {
                "event": "message",
                "payload": log_payload,
                "wire": _format_sse_wire(None, log_payload),
            }
        ],
        "/api/hub/queue/stream": [
            {
                "event": "message",
                "payload": hub_payload,
                "wire": _format_sse_wire(None, hub_payload),
            }
        ],
        "/api/models/pull": [
            {
                "event": "message",
                "payload": pull_progress_payload,
                "wire": _format_sse_wire(None, pull_progress_payload),
            },
            {
                "event": "message",
                "payload": pull_success_payload,
                "wire": _format_sse_wire(None, pull_success_payload),
            },
        ],
    }

    return {
        "schema_version": 1,
        "event_bus_types": sorted(BRIDGE_EVENT_BUS_SCHEMAS.keys()),
        "event_schemas": {
            stream: {
                ev_name: schema_to_manifest(schema_cls)
                for ev_name, schema_cls in sorted(ev_map.items())
            }
            for stream, ev_map in sorted(SSE_STREAM_CONTRACTS.items())
        },
        "streams": streams,
    }


def export_contract_manifest(router: Any | None = None) -> dict[str, Any]:
    """Export a deterministic JSON manifest of typed routes and SSE contracts."""
    routes_manifest: list[dict[str, Any]] = []
    if router is not None:
        all_specs = sorted(
            router.list_routes(),
            key=lambda s: (s.namespace, s.method, s.pattern),
        )
        for spec in all_specs:
            req_s = getattr(spec, "request_schema", None)
            qry_s = getattr(spec, "query_schema", None)
            res_s = getattr(spec, "response_schema", None)
            if req_s is None and qry_s is None and res_s is None:
                continue
            routes_manifest.append(
                {
                    "method": spec.method,
                    "pattern": spec.pattern,
                    "namespace": spec.namespace,
                    "exact": spec.exact,
                    "request_schema": schema_to_manifest(req_s) if req_s else None,
                    "query_schema": schema_to_manifest(qry_s) if qry_s else None,
                    "response_schema": schema_to_manifest(res_s) if res_s else None,
                }
            )

    return {
        "schema_version": 1,
        "error_envelope": {
            "required": ["error", "success"],
            "validation_required": ["error", "error_code", "field_errors", "success"],
            "validation_error_code": "validation_error",
        },
        "typed_routes": routes_manifest,
        "sse": export_sse_fixtures(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export HUGUR Bridge declarative route & SSE contract manifest."
    )
    parser.add_argument(
        "--sse-fixtures",
        action="store_true",
        help="Emit only the SSE contract schemas and deterministic wire fixtures.",
    )
    parser.add_argument(
        "--manifest",
        action="store_true",
        help="Emit the full route + SSE contract manifest (default).",
    )
    args = parser.parse_args(argv)

    if args.sse_fixtures:
        payload = export_sse_fixtures()
    else:
        from .routes import BRIDGE_ROUTER

        payload = export_contract_manifest(BRIDGE_ROUTER)

    sys.stdout.write(json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
