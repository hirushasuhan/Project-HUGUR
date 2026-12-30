# ruff: noqa: E402
"""Local OpenAI-compatible loopback HTTP server."""

from __future__ import annotations

import base64
import copy
import errno
import hmac
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict, deque
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _OPENAI_DATA_URI_BASE64_RE,
    _OPENAI_DEFAULT_PORT,
    _OPENAI_HTTP_STATUS_TEXT,
    _OPENAI_LARGE_BASE64_RE,
    _OPENAI_LOG_BUFFER_MAX,
    _OPENAI_PAYLOAD_CACHE_MAX,
    _OPENAI_PAYLOAD_MAX_BYTES,
    _OPENAI_SENSITIVE_FIELD_KEYS,
    _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY,
    _execute_local_ollama_chat,
    _execute_local_ollama_embeddings,
    _execute_local_ollama_query,
    _extract_and_validate_base64_image,
    _generate_local_openai_api_key,
    _mask_local_openai_api_key,
    _prepare_openai_chat_messages,
    _redact_openai_request_headers,
    _sanitize_reasoning_effort,
    _scrub_openai_secrets_in_text,
)
from .lazy import _MAX_REQUEST_BODY, HOST, _atomic_io_mod, _LazySingletonProxy
from .logging_store import _log
from .models_service import _get_active_sidecar_manager, get_all_installed_local_models

_OPENAI_RESPONSES_STORE_MAX = 200
_OPENAI_RESPONSES_STORE_MAX_BYTES = 16 * 1024 * 1024
_OPENAI_RESPONSES_STORE_TTL_SECONDS = 3600.0


def _sanitize_openai_payload_value(value: Any, _depth: int = 0) -> Any:
    """Recursively redact secrets and replace base64/binary blobs with size placeholders."""
    if _depth >= 24:
        return "[max depth reached]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        m = _OPENAI_DATA_URI_BASE64_RE.match(value.strip())
        if m:
            mime = m.group(1)
            b64_body = m.group(2)
            raw_len = len(b64_body.encode("utf-8", errors="ignore"))
            return f"[base64 {mime} omitted: {raw_len:,} bytes]"
        if len(value) >= 4096 and _OPENAI_LARGE_BASE64_RE.match(value):
            return f"[base64 data omitted: {len(value):,} bytes]"
        return _scrub_openai_secrets_in_text(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.strip().lower() in _OPENAI_SENSITIVE_FIELD_KEYS:
                if isinstance(v, str) and v.strip().lower().startswith("bearer "):
                    out[key_str] = "Bearer [REDACTED]"
                else:
                    out[key_str] = "[REDACTED]"
            else:
                out[key_str] = _sanitize_openai_payload_value(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize_openai_payload_value(item, _depth + 1) for item in value]
    return _scrub_openai_secrets_in_text(str(value))


def _sanitize_and_bound_openai_payload(
    payload: Any,
    max_bytes: int = _OPENAI_PAYLOAD_MAX_BYTES,
    force_truncated: bool = False,
) -> tuple[Any, bool, int]:
    """Sanitize an OpenAI payload and enforce a hard UTF-8 byte cap."""
    if payload is None:
        return None, bool(force_truncated), 0
    sanitized = _sanitize_openai_payload_value(payload)
    try:
        encoded = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        fallback_text = _scrub_openai_secrets_in_text(str(sanitized))
        encoded = fallback_text.encode("utf-8", errors="ignore")
        sanitized = fallback_text
    raw_bytes = len(encoded)
    cap = max(256, int(max_bytes))
    if raw_bytes <= cap:
        return sanitized, bool(force_truncated), raw_bytes
    preview = encoded[:cap].decode("utf-8", errors="ignore")
    return (
        f"{preview}\n... [truncated at {cap:,} bytes; original {raw_bytes:,} bytes]",
        True,
        raw_bytes,
    )


def _format_openai_messages_to_prompt(messages: list[dict[str, Any]]) -> str:
    """Convert OpenAI chat messages array into a structured prompt for local inference."""
    lines: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "user")).strip().lower() or "user"
        raw_content = msg.get("content", "")
        if isinstance(raw_content, list):
            parts: list[str] = []
            for item in raw_content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif isinstance(item, str):
                    parts.append(item)
            content = "\n".join(p for p in parts if p)
        else:
            content = str(raw_content or "")
        if role == "system":
            lines.append(f"System: {content}")
        elif role == "assistant":
            lines.append(f"Assistant: {content}")
        elif role == "tool":
            lines.append(f"Tool: {content}")
        else:
            lines.append(f"User: {content}")
    if len(lines) == 1 and lines[0].startswith("User: "):
        return lines[0][len("User: ") :]
    lines.append("Assistant:")
    return "\n\n".join(lines)


def _is_valid_openai_host(host_header: str, bound_port: int) -> bool:
    """Validate Host header matches loopback binding (DNS rebinding guard)."""
    if not host_header:
        return False
    h = host_header.strip().lower()
    allowed = {
        f"127.0.0.1:{bound_port}",
        "127.0.0.1",
        f"localhost:{bound_port}",
        "localhost",
        f"[::1]:{bound_port}",
        "[::1]",
    }
    return h in allowed


def _is_loopback_origin(origin: str) -> bool:
    """Return True if origin is strictly an http(s) loopback origin with no credentials, path, or query."""
    if not origin or not isinstance(origin, str):
        return False
    if any(ch.isspace() or ord(ch) < 0x20 for ch in origin):
        return False
    if "?" in origin or "#" in origin or ";" in origin:
        return False
    try:
        parsed = urllib.parse.urlparse(origin)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        return False
    if parsed.netloc.endswith(":"):
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    return not (parsed.path or parsed.params or parsed.query or parsed.fragment)


_OPENAI_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _parse_http_origin(origin_header: str) -> tuple[str, str, int | None] | None:
    """Parse an HTTP(S) Origin header into (scheme, hostname, port) or None if invalid."""
    raw = (origin_header or "").strip()
    if not raw or raw == "*" or raw.lower() == "null":
        return None
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        return None
    try:
        parsed = urllib.parse.urlparse(raw)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    if not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        return None
    return (parsed.scheme, parsed.hostname.lower(), port)


def _is_valid_openai_origin(
    origin_header: str,
    allowed_origins: list[str] | None = None,
) -> bool:
    """Allow only loopback http(s) origins (127.0.0.1, localhost, ::1) or explicit allowlist."""
    parsed = _parse_http_origin(origin_header)
    if parsed is None:
        return False
    _scheme, hostname, _port = parsed
    if hostname in _OPENAI_LOOPBACK_HOSTS:
        return _is_loopback_origin(origin_header)
    if allowed_origins:
        for candidate in allowed_origins:
            cand_parsed = _parse_http_origin(str(candidate or ""))
            if cand_parsed is not None and cand_parsed == parsed:
                return True
    return False


def _find_free_loopback_port(preferred: int) -> int:
    """Find an available loopback port near preferred, falling back to OS ephemeral."""
    start = max(1024, min(65500, preferred + 1))
    for cand in range(start, min(65535, start + 25)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", cand))
                return cand
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LoopbackOpenAIHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer bound strictly to 127.0.0.1 for OpenAI-compatible API."""

    # On Windows, SO_REUSEADDR allows binding over an actively listening socket
    # instead of raising WSAEADDRINUSE, breaking port-conflict detection.
    # Enable SO_REUSEADDR only on POSIX where it only permits TIME_WAIT reuse.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: Any,
        owner: OpenAILocalServer,
    ):
        self.openai_server = owner
        super().__init__(server_address, handler_cls)

    def server_bind(self) -> None:
        self.allow_reuse_address = os.name != "nt"
        super().server_bind()


def _is_anthropic_messages_path(path: str) -> bool:
    """Return True if path targets the Anthropic-compatible /v1/messages endpoint."""
    return path in ("/v1/messages", "/v1/messages/")


def _extract_anthropic_base64_image(source: Any) -> tuple[str, str]:
    """Validate an Anthropic image block source (base64 only, SSRF guard) and return (media_type, raw_b64)."""
    if not isinstance(source, dict):
        raise ValueError("Anthropic image block 'source' must be a JSON object.")
    src_type = str(source.get("type") or "").strip().lower()
    if src_type != "base64":
        raise ValueError(
            "Remote or non-base64 image sources are rejected to prevent SSRF. "
            "Only base64 image sources are accepted."
        )
    media_type = str(source.get("media_type") or "").strip().lower()
    if not media_type.startswith("image/"):
        raise ValueError(
            "Anthropic image source 'media_type' must be a valid image/* MIME type."
        )
    raw_data = str(source.get("data") or "").strip()
    data_uri = f"data:{media_type};base64,{raw_data}"
    b64_clean = _extract_and_validate_base64_image(data_uri)
    return media_type, b64_clean


def _prepare_anthropic_messages(
    system: Any,
    messages: list[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Translate Anthropic Messages API payload into Ollama and OpenAI-passthrough message lists.

    Raises ValueError on malformed blocks or disallowed remote image sources (SSRF guard).
    """
    ollama_msgs: list[dict[str, Any]] = []
    passthrough_msgs: list[dict[str, Any]] = []

    if system is not None:
        sys_parts: list[str] = []
        if isinstance(system, str):
            if system.strip():
                sys_parts.append(system)
        elif isinstance(system, list):
            for blk in system:
                if isinstance(blk, str) and blk:
                    sys_parts.append(blk)
                elif isinstance(blk, dict):
                    btype = str(blk.get("type") or "").strip().lower()
                    if btype == "text":
                        txt = str(blk.get("text") or "")
                        if txt:
                            sys_parts.append(txt)
                else:
                    raise ValueError(
                        "Anthropic 'system' blocks must be strings or objects."
                    )
        else:
            raise ValueError("Anthropic 'system' must be a string or list of blocks.")
        sys_text = "\n".join(sys_parts).strip()
        if sys_text:
            ollama_msgs.append({"role": "system", "content": sys_text})
            passthrough_msgs.append({"role": "system", "content": sys_text})

    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("Each item in 'messages' must be a JSON object.")
        raw_role = str(msg.get("role") or "").strip().lower()
        if raw_role not in ("user", "assistant"):
            raise ValueError(
                "Anthropic message 'role' must be either 'user' or 'assistant'."
            )
        raw_content = msg.get("content")
        if isinstance(raw_content, str):
            ollama_msgs.append({"role": raw_role, "content": raw_content})
            passthrough_msgs.append({"role": raw_role, "content": raw_content})
            continue
        if not isinstance(raw_content, list):
            raise ValueError(
                "Anthropic message 'content' must be a string or a list of content blocks."
            )

        text_parts: list[str] = []
        image_b64s: list[str] = []
        passthrough_parts: list[dict[str, Any]] = []
        ollama_tcs: list[dict[str, Any]] = []
        passthrough_tcs: list[dict[str, Any]] = []
        tool_result_msgs: list[tuple[dict[str, Any], dict[str, Any]]] = []

        for blk in raw_content:
            if isinstance(blk, str):
                text_parts.append(blk)
                passthrough_parts.append({"type": "text", "text": blk})
                continue
            if not isinstance(blk, dict):
                raise ValueError(
                    "Anthropic message content blocks must be strings or objects."
                )
            btype = str(blk.get("type") or "").strip().lower()
            if btype == "text":
                txt = str(blk.get("text") or "")
                text_parts.append(txt)
                passthrough_parts.append({"type": "text", "text": txt})
            elif btype == "image":
                media_type, b64_clean = _extract_anthropic_base64_image(
                    blk.get("source")
                )
                image_b64s.append(b64_clean)
                passthrough_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{b64_clean}"},
                    }
                )
            elif btype == "tool_use":
                tc_id = (
                    str(blk.get("id") or "").strip() or f"toolu_{uuid.uuid4().hex[:24]}"
                )
                fn_name = str(blk.get("name") or "").strip()
                if not fn_name:
                    raise ValueError(
                        "Anthropic 'tool_use' block requires a non-empty 'name'."
                    )
                raw_input = blk.get("input", {})
                if isinstance(raw_input, dict):
                    parsed_args = raw_input
                    args_str = json.dumps(raw_input, ensure_ascii=False)
                elif isinstance(raw_input, str):
                    args_str = raw_input
                    try:
                        decoded = json.loads(raw_input) if raw_input.strip() else {}
                        parsed_args = (
                            decoded if isinstance(decoded, dict) else {"value": decoded}
                        )
                    except Exception:
                        parsed_args = {"raw": raw_input}
                else:
                    parsed_args = {}
                    args_str = "{}"
                ollama_tcs.append(
                    {
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": fn_name, "arguments": parsed_args},
                    }
                )
                passthrough_tcs.append(
                    {
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": fn_name, "arguments": args_str},
                    }
                )
            elif btype == "tool_result":
                tool_use_id = str(blk.get("tool_use_id") or "").strip()
                if not tool_use_id:
                    raise ValueError(
                        "Anthropic 'tool_result' block requires 'tool_use_id'."
                    )
                tr_raw = blk.get("content", "")
                tr_texts: list[str] = []
                tr_images: list[str] = []
                if isinstance(tr_raw, str):
                    tr_texts.append(tr_raw)
                elif isinstance(tr_raw, list):
                    for sub in tr_raw:
                        if isinstance(sub, str):
                            tr_texts.append(sub)
                        elif isinstance(sub, dict):
                            stype = str(sub.get("type") or "").strip().lower()
                            if stype == "text":
                                tr_texts.append(str(sub.get("text") or ""))
                            elif stype == "image":
                                _mt, sub_b64 = _extract_anthropic_base64_image(
                                    sub.get("source")
                                )
                                tr_images.append(sub_b64)
                        else:
                            raise ValueError(
                                "Anthropic 'tool_result' content items must be strings or objects."
                            )
                elif tr_raw is not None:
                    tr_texts.append(str(tr_raw))
                tr_text = "\n".join(t for t in tr_texts if t)
                o_tr: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": tool_use_id,
                    "content": tr_text,
                }
                if tr_images:
                    o_tr["images"] = tr_images
                p_tr: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": tool_use_id,
                    "content": tr_text,
                }
                tool_result_msgs.append((o_tr, p_tr))
            elif btype in ("thinking", "redacted_thinking"):
                continue

        if tool_result_msgs:
            for o_tr, p_tr in tool_result_msgs:
                ollama_msgs.append(o_tr)
                passthrough_msgs.append(p_tr)
            if text_parts or image_b64s:
                o_extra: dict[str, Any] = {
                    "role": raw_role,
                    "content": "\n".join(p for p in text_parts if p),
                }
                if image_b64s:
                    o_extra["images"] = image_b64s
                ollama_msgs.append(o_extra)
                passthrough_msgs.append(
                    {
                        "role": raw_role,
                        "content": passthrough_parts
                        if image_b64s
                        else o_extra["content"],
                    }
                )
            continue

        o_msg: dict[str, Any] = {
            "role": raw_role,
            "content": "\n".join(p for p in text_parts if p),
        }
        if image_b64s:
            o_msg["images"] = image_b64s
        if raw_role == "assistant" and ollama_tcs:
            o_msg["tool_calls"] = ollama_tcs

        p_content: Any
        if image_b64s:
            p_content = passthrough_parts
        elif raw_role == "assistant" and passthrough_tcs and not o_msg["content"]:
            p_content = None
        else:
            p_content = o_msg["content"]
        p_msg: dict[str, Any] = {
            "role": raw_role,
            "content": p_content,
        }
        if raw_role == "assistant" and passthrough_tcs:
            p_msg["tool_calls"] = passthrough_tcs

        ollama_msgs.append(o_msg)
        passthrough_msgs.append(p_msg)

    return ollama_msgs, passthrough_msgs


def _translate_anthropic_tools(raw_tools: Any) -> list[dict[str, Any]] | None:
    """Convert Anthropic tools array (with input_schema) to OpenAI/Ollama function tools."""
    if not isinstance(raw_tools, list) or not raw_tools:
        return None
    out: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        schema = item.get("input_schema")
        params = (
            schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        )
        fn_def: dict[str, Any] = {
            "name": name,
            "parameters": params,
        }
        desc = item.get("description")
        if isinstance(desc, str) and desc:
            fn_def["description"] = desc
        out.append({"type": "function", "function": fn_def})
    return out or None


def _translate_anthropic_tool_choice(raw_choice: Any) -> Any | None:
    """Convert Anthropic tool_choice object into OpenAI/Ollama tool_choice value."""
    if not isinstance(raw_choice, dict):
        return None
    ctype = str(raw_choice.get("type") or "").strip().lower()
    if ctype == "auto":
        return "auto"
    if ctype == "any":
        return "required"
    if ctype == "none":
        return "none"
    if ctype == "tool":
        name = str(raw_choice.get("name") or "").strip()
        if name:
            return {"type": "function", "function": {"name": name}}
    return None


def _map_finish_reason_to_anthropic(finish_reason: str, has_tool_calls: bool) -> str:
    """Map OpenAI/Ollama finish_reason to Anthropic Messages API stop_reason."""
    if has_tool_calls:
        return "tool_use"
    norm = str(finish_reason or "").strip().lower()
    if norm in ("tool_calls", "tool_use"):
        return "tool_use"
    if norm in ("length", "max_tokens"):
        return "max_tokens"
    return "end_turn"


def _extract_responses_image_url(item: dict[str, Any]) -> tuple[str, str]:
    """Validate an OpenAI Responses input_image / image_url block (base64 data URI only, SSRF guard)."""
    raw_url = item.get("image_url")
    if isinstance(raw_url, dict):
        raw_url = raw_url.get("url")
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError(
            "Responses 'input_image' item requires a non-empty base64 data URI in 'image_url'."
        )
    data_uri = raw_url.strip()
    b64_clean = _extract_and_validate_base64_image(data_uri)
    return data_uri, b64_clean


def _prepare_responses_input(
    raw_input: Any,
    instructions: str | None = None,
    prior_ollama_msgs: list[dict[str, Any]] | None = None,
    prior_passthrough_msgs: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Translate OpenAI Responses API input + instructions + prior history into Ollama & passthrough message lists.

    Raises ValueError on malformed items or disallowed remote image URLs (SSRF guard).
    """
    ollama_msgs: list[dict[str, Any]] = copy.deepcopy(prior_ollama_msgs or [])
    passthrough_msgs: list[dict[str, Any]] = copy.deepcopy(prior_passthrough_msgs or [])

    if instructions is not None:
        if not isinstance(instructions, str):
            raise ValueError("Invalid parameter: 'instructions' must be a string.")
        inst_text = instructions.strip()
        if inst_text:
            sys_msg = {"role": "system", "content": inst_text}
            if ollama_msgs and ollama_msgs[0].get("role") == "system":
                ollama_msgs[0] = dict(sys_msg)
            else:
                ollama_msgs.insert(0, dict(sys_msg))
            if passthrough_msgs and passthrough_msgs[0].get("role") == "system":
                passthrough_msgs[0] = dict(sys_msg)
            else:
                passthrough_msgs.insert(0, dict(sys_msg))

    if raw_input is None:
        if not ollama_msgs:
            raise ValueError("Missing required parameter: 'input'.")
        return ollama_msgs, passthrough_msgs

    if isinstance(raw_input, str):
        ollama_msgs.append({"role": "user", "content": raw_input})
        passthrough_msgs.append({"role": "user", "content": raw_input})
        return ollama_msgs, passthrough_msgs

    if not isinstance(raw_input, list):
        raise ValueError(
            "Invalid parameter: 'input' must be a string or a list of input items."
        )

    for item in raw_input:
        if isinstance(item, str):
            ollama_msgs.append({"role": "user", "content": item})
            passthrough_msgs.append({"role": "user", "content": item})
            continue
        if not isinstance(item, dict):
            raise ValueError("Each item in 'input' must be a string or a JSON object.")

        item_type = str(item.get("type") or "").strip().lower()

        if item_type == "reasoning":
            continue

        if item_type == "function_call_output":
            call_id = str(item.get("call_id") or "").strip()
            if not call_id:
                raise ValueError(
                    "Responses 'function_call_output' item requires a non-empty 'call_id'."
                )
            raw_out = item.get("output", "")
            if isinstance(raw_out, str):
                out_str = raw_out
            elif raw_out is None:
                out_str = ""
            else:
                out_str = json.dumps(raw_out, ensure_ascii=False)
            tool_msg = {
                "role": "tool",
                "tool_call_id": call_id,
                "content": out_str,
            }
            ollama_msgs.append(dict(tool_msg))
            passthrough_msgs.append(dict(tool_msg))
            continue

        if item_type == "function_call":
            fn_name = str(item.get("name") or "").strip()
            if not fn_name:
                raise ValueError(
                    "Responses 'function_call' item requires a non-empty 'name'."
                )
            call_id = (
                str(item.get("call_id") or item.get("id") or "").strip()
                or f"call_{uuid.uuid4().hex[:24]}"
            )
            raw_args = item.get("arguments", "{}")
            if isinstance(raw_args, dict):
                parsed_args = raw_args
                args_str = json.dumps(raw_args, ensure_ascii=False)
            elif isinstance(raw_args, str):
                args_str = raw_args
                try:
                    decoded = json.loads(raw_args) if raw_args.strip() else {}
                    parsed_args = (
                        decoded if isinstance(decoded, dict) else {"value": decoded}
                    )
                except Exception:
                    parsed_args = {"raw": raw_args}
            else:
                parsed_args = {}
                args_str = "{}"
            ollama_msgs.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": fn_name, "arguments": parsed_args},
                        }
                    ],
                }
            )
            passthrough_msgs.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": fn_name, "arguments": args_str},
                        }
                    ],
                }
            )
            continue

        # Standard message item (type == "message" or role-bearing dict)
        raw_role = str(item.get("role") or "user").strip().lower()
        if raw_role == "developer":
            role = "system"
        elif raw_role in ("system", "user", "assistant", "tool"):
            role = raw_role
        else:
            raise ValueError(
                f"Unsupported message role in Responses 'input': {raw_role!r}."
            )

        raw_content = item.get("content", "")
        if isinstance(raw_content, str):
            ollama_msgs.append({"role": role, "content": raw_content})
            passthrough_msgs.append({"role": role, "content": raw_content})
            continue
        if not isinstance(raw_content, list):
            raise ValueError(
                "Responses message 'content' must be a string or a list of content parts."
            )

        text_parts: list[str] = []
        image_b64s: list[str] = []
        passthrough_parts: list[dict[str, Any]] = []

        for part in raw_content:
            if isinstance(part, str):
                text_parts.append(part)
                passthrough_parts.append({"type": "text", "text": part})
                continue
            if not isinstance(part, dict):
                raise ValueError(
                    "Responses message content parts must be strings or objects."
                )
            ptype = str(part.get("type") or "").strip().lower()
            if ptype in ("input_text", "output_text", "text"):
                txt = str(part.get("text") or "")
                text_parts.append(txt)
                passthrough_parts.append({"type": "text", "text": txt})
            elif ptype in ("input_image", "image_url"):
                data_uri, b64_clean = _extract_responses_image_url(part)
                image_b64s.append(b64_clean)
                passthrough_parts.append(
                    {"type": "image_url", "image_url": {"url": data_uri}}
                )
            elif ptype == "refusal":
                ref = str(part.get("refusal") or "")
                if ref:
                    text_parts.append(ref)
                    passthrough_parts.append({"type": "text", "text": ref})

        joined_text = "\n".join(p for p in text_parts if p)
        o_msg: dict[str, Any] = {"role": role, "content": joined_text}
        if image_b64s:
            o_msg["images"] = image_b64s
        ollama_msgs.append(o_msg)
        passthrough_msgs.append(
            {
                "role": role,
                "content": passthrough_parts if image_b64s else joined_text,
            }
        )

    if not ollama_msgs:
        raise ValueError("Invalid parameter: 'input' produced no messages.")
    return ollama_msgs, passthrough_msgs


def _translate_responses_tools(raw_tools: Any) -> list[dict[str, Any]] | None:
    """Convert Responses API tools array (flat or nested function defs) to OpenAI/Ollama tools."""
    if not isinstance(raw_tools, list) or not raw_tools:
        return None
    out: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, dict):
            continue
        ttype = str(item.get("type") or "function").strip().lower()
        if ttype != "function":
            continue
        fn_block = item.get("function")
        if isinstance(fn_block, dict):
            name = str(fn_block.get("name") or "").strip()
            if not name:
                continue
            fn_def: dict[str, Any] = {
                "name": name,
                "parameters": fn_block.get("parameters")
                if isinstance(fn_block.get("parameters"), dict)
                else {"type": "object", "properties": {}},
            }
            if isinstance(fn_block.get("description"), str) and fn_block["description"]:
                fn_def["description"] = fn_block["description"]
            out.append({"type": "function", "function": fn_def})
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        params = (
            item.get("parameters")
            if isinstance(item.get("parameters"), dict)
            else {"type": "object", "properties": {}}
        )
        fn_def = {"name": name, "parameters": params}
        desc = item.get("description")
        if isinstance(desc, str) and desc:
            fn_def["description"] = desc
        out.append({"type": "function", "function": fn_def})
    return out or None


def _translate_responses_tool_choice(raw_choice: Any) -> Any | None:
    """Convert Responses API tool_choice to OpenAI/Ollama tool_choice value."""
    if raw_choice is None:
        return None
    if isinstance(raw_choice, str):
        norm = raw_choice.strip().lower()
        if norm in ("auto", "none", "required"):
            return norm
        return None
    if isinstance(raw_choice, dict):
        ctype = str(raw_choice.get("type") or "").strip().lower()
        if ctype == "function":
            if isinstance(raw_choice.get("function"), dict):
                name = str(raw_choice["function"].get("name") or "").strip()
            else:
                name = str(raw_choice.get("name") or "").strip()
            if name:
                return {"type": "function", "function": {"name": name}}
        elif ctype in ("auto", "none", "required"):
            return ctype
    return None


def _translate_responses_text_format(raw_text: Any) -> dict[str, Any] | None:
    """Convert Responses API text.format to Chat Completions response_format."""
    if not isinstance(raw_text, dict):
        return None
    fmt = raw_text.get("format")
    if not isinstance(fmt, dict):
        return None
    ftype = str(fmt.get("type") or "").strip().lower()
    if ftype == "json_object":
        return {"type": "json_object"}
    if ftype == "json_schema":
        schema = fmt.get("schema")
        if isinstance(schema, dict):
            js_obj: dict[str, Any] = {
                "name": str(fmt.get("name") or "response_schema"),
                "schema": schema,
            }
            if isinstance(fmt.get("strict"), bool):
                js_obj["strict"] = fmt["strict"]
            return {"type": "json_schema", "json_schema": js_obj}
        return {"type": "json_object"}
    return None


def _build_responses_output_items(
    reply_text: str,
    reasoning_text: str,
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build spec-compliant Responses API output items for reasoning, message, and function_call."""
    output_items: list[dict[str, Any]] = []
    if reasoning_text:
        output_items.append(
            {
                "id": f"rs_{uuid.uuid4().hex[:24]}",
                "type": "reasoning",
                "status": "completed",
                "summary": [{"type": "summary_text", "text": reasoning_text}],
            }
        )
    if reply_text or (not tool_calls and not reasoning_text):
        output_items.append(
            {
                "id": f"msg_{uuid.uuid4().hex[:24]}",
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [
                    {
                        "type": "output_text",
                        "text": reply_text,
                        "annotations": [],
                    }
                ],
            }
        )
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        raw_fn = tc.get("function")
        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
        fn_name = str(fn.get("name") or "").strip()
        if not fn_name:
            continue
        call_id = str(tc.get("id") or "").strip() or f"call_{uuid.uuid4().hex[:24]}"
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, str):
            args_str = raw_args
        else:
            args_str = json.dumps(raw_args, ensure_ascii=False)
        output_items.append(
            {
                "id": f"fc_{uuid.uuid4().hex[:24]}",
                "type": "function_call",
                "status": "completed",
                "call_id": call_id,
                "name": fn_name,
                "arguments": args_str,
            }
        )
    return output_items


def _append_assistant_turn_to_history(
    ollama_msgs: list[dict[str, Any]],
    passthrough_msgs: list[dict[str, Any]],
    reply_text: str,
    tool_calls: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return new message histories with the assistant turn appended (non-mutating)."""
    next_ollama = copy.deepcopy(ollama_msgs)
    next_passthrough = copy.deepcopy(passthrough_msgs)
    o_tcs: list[dict[str, Any]] = []
    p_tcs: list[dict[str, Any]] = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        raw_fn = tc.get("function")
        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
        fn_name = str(fn.get("name") or "").strip()
        if not fn_name:
            continue
        call_id = str(tc.get("id") or "").strip() or f"call_{uuid.uuid4().hex[:24]}"
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, dict):
            parsed_args = raw_args
            args_str = json.dumps(raw_args, ensure_ascii=False)
        elif isinstance(raw_args, str):
            args_str = raw_args
            try:
                decoded = json.loads(raw_args) if raw_args.strip() else {}
                parsed_args = (
                    decoded if isinstance(decoded, dict) else {"value": decoded}
                )
            except Exception:
                parsed_args = {"raw": raw_args}
        else:
            parsed_args = {}
            args_str = "{}"
        o_tcs.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": fn_name, "arguments": parsed_args},
            }
        )
        p_tcs.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": fn_name, "arguments": args_str},
            }
        )

    o_msg: dict[str, Any] = {"role": "assistant", "content": reply_text}
    if o_tcs:
        o_msg["tool_calls"] = o_tcs
    next_ollama.append(o_msg)

    p_msg: dict[str, Any] = {
        "role": "assistant",
        "content": reply_text if reply_text else (None if p_tcs else ""),
    }
    if p_tcs:
        p_msg["tool_calls"] = p_tcs
    next_passthrough.append(p_msg)
    return next_ollama, next_passthrough


class OpenAILocalHandler(BaseHTTPRequestHandler):
    """Isolated HTTP handler serving /v1/models, /v1/chat/completions, /v1/responses, /v1/embeddings, and /v1/messages.

    Never exposes internal /api/* routes, PAI_BRIDGE_TOKEN, or desktop filesystem actions.
    """

    def log_message(self, format: str, *args: Any) -> None:
        return  # Logged structurally into OpenAILocalServer's bounded ring buffer

    @property
    def _owner(self) -> OpenAILocalServer:
        return self.server.openai_server  # type: ignore[attr-defined]

    def _emit_cors_headers(self) -> None:
        if not self._owner.cors_enabled:
            return
        origin = (self.headers.get("Origin") or "").strip()
        if not origin or not _is_valid_openai_origin(
            origin, getattr(self._owner, "cors_allowed_origins", None)
        ):
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Authorization, Content-Type, X-Requested-With, x-api-key, anthropic-version",
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")

    def _graceful_close_after_error(self) -> None:
        """Half-close write side and briefly drain bounded unread POST bytes to prevent TCP RST on Windows."""
        conn = getattr(self, "connection", None)
        if conn is None:
            return
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            return
        prev_timeout = None
        try:
            prev_timeout = conn.gettimeout()
            conn.settimeout(0.05)
            drained = 0
            while drained < 8192:
                chunk = conn.recv(min(4096, 8192 - drained))
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            return
        finally:
            try:
                conn.settimeout(prev_timeout)
            except OSError:
                pass

    def _send_openai_json(self, payload: dict[str, Any], status: int = 200) -> None:
        try:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
            if status >= 400 and getattr(self, "command", "") == "POST":
                self._graceful_close_after_error()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_openai_error(
        self,
        status: int,
        message: str,
        err_type: str = "invalid_request_error",
        code: str | None = None,
        param: str | None = None,
    ) -> None:
        if getattr(self, "command", "") in ("POST", "PUT", "PATCH") and status != 413:
            self._drain_small_request_body()
        self._send_openai_json(
            {
                "error": {
                    "message": message,
                    "type": err_type,
                    "param": param,
                    "code": code,
                }
            },
            status=status,
        )

    def _send_anthropic_error(
        self,
        status: int,
        message: str,
        err_type: str = "invalid_request_error",
    ) -> None:
        if getattr(self, "command", "") in ("POST", "PUT", "PATCH") and status != 413:
            self._drain_small_request_body()
        self._send_openai_json(
            {
                "type": "error",
                "error": {
                    "type": err_type,
                    "message": message,
                },
            },
            status=status,
        )

    def _drain_small_request_body(self, max_bytes: int = 65536) -> None:
        """Drain small unread POST bodies before closing so Windows clients receive 401/403/404 instead of TCP RST."""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if 0 < length <= max_bytes:
            prev_timeout = None
            try:
                prev_timeout = self.connection.gettimeout()
                self.connection.settimeout(1.0)
                self.rfile.read(length)
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                TimeoutError,
                OSError,
            ):
                _log.debug(
                    "OpenAILocalHandler: failed draining small request body",
                    exc_info=True,
                )
            finally:
                try:
                    self.connection.settimeout(prev_timeout)
                except OSError:
                    _log.debug(
                        "OpenAILocalHandler: failed restoring socket timeout",
                        exc_info=True,
                    )

    def _validate_host(self, started: float, method: str, path: str) -> bool:
        bound_port = self.server.server_address[1]
        host_hdr = self.headers.get("Host", "")
        if not _is_valid_openai_host(host_hdr, bound_port):
            self._drain_small_request_body()
            msg = "Forbidden: invalid Host header"
            self._owner.record_log(
                method=method,
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(403, msg, err_type="permission_error")
            else:
                self._send_openai_error(
                    403, msg, err_type="permission_error", code="invalid_host"
                )
            return False
        return True

    def _validate_origin(self, started: float, method: str, path: str) -> bool:
        raw_origin = self.headers.get("Origin")
        origin = raw_origin.strip() if raw_origin is not None else ""
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if self._owner.cors_enabled:
            bad_origin = raw_origin is not None and not _is_valid_openai_origin(
                origin, getattr(self._owner, "cors_allowed_origins", None)
            )
            cross_site_without_origin = (
                raw_origin is None and sec_fetch_site == "cross-site"
            )
            if bad_origin or cross_site_without_origin:
                msg = "Forbidden: Origin is not an allowed loopback origin."
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=403,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Origin not allowed",
                    headers=self.headers,
                )
                if _is_anthropic_messages_path(path):
                    self._send_anthropic_error(403, msg, err_type="permission_error")
                else:
                    self._send_openai_error(
                        403,
                        msg,
                        err_type="permission_error",
                        code="origin_not_allowed",
                    )
                return False
            return True

        bound_port = self.server.server_address[1]
        allowed_same_origins = {
            f"http://127.0.0.1:{bound_port}",
            f"http://localhost:{bound_port}",
            f"http://[::1]:{bound_port}",
        }
        origin_rejected = (
            raw_origin is not None and origin.lower() not in allowed_same_origins
        )
        if origin_rejected or sec_fetch_site == "cross-site":
            msg = "CORS is disabled on the HUGUR Local OpenAI Server."
            self._owner.record_log(
                method=method,
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="CORS disabled",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(403, msg, err_type="permission_error")
            else:
                self._send_openai_error(
                    403, msg, err_type="permission_error", code="cors_disabled"
                )
            return False
        return True

    def _validate_json_content_type(
        self, started: float, method: str, path: str
    ) -> bool:
        content_type_raw = self.headers.get("Content-Type") or ""
        media_type = content_type_raw.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            msg = "Unsupported Media Type: Content-Type must be application/json."
            self._owner.record_log(
                method=method,
                path=path,
                status=415,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="Unsupported Media Type",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(415, msg, err_type="invalid_request_error")
            else:
                self._send_openai_error(
                    415,
                    msg,
                    err_type="invalid_request_error",
                    code="unsupported_media_type",
                )
            return False
        return True

    def _validate_bearer_auth(self, started: float, method: str, path: str) -> bool:
        if not self._owner.require_auth:
            return True
        auth_hdr = (self.headers.get("Authorization") or "").strip()
        x_api_key = (self.headers.get("x-api-key") or "").strip()
        expected = self._owner.api_key
        bearer_token = ""
        if auth_hdr.lower().startswith("bearer "):
            bearer_token = auth_hdr[7:].strip()
        bearer_ok = (
            bool(bearer_token)
            and bool(expected)
            and hmac.compare_digest(bearer_token, expected)
        )
        x_api_key_ok = (
            bool(x_api_key)
            and bool(expected)
            and hmac.compare_digest(x_api_key, expected)
        )
        if not (bearer_ok or x_api_key_ok):
            self._drain_small_request_body()
            if _is_anthropic_messages_path(path):
                msg = (
                    "Invalid or missing API key. Provide a valid x-api-key "
                    "or Authorization: Bearer header."
                )
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=401,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Invalid or missing API key",
                    headers=self.headers,
                )
                self._send_anthropic_error(401, msg, err_type="authentication_error")
            else:
                msg = (
                    "Incorrect API key provided or missing Authorization: Bearer "
                    "or x-api-key header."
                )
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=401,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Invalid or missing Bearer token",
                    headers=self.headers,
                )
                self._send_openai_error(
                    401, msg, err_type="invalid_request_error", code="invalid_api_key"
                )
            return False
        return True

    def do_OPTIONS(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "OPTIONS", path):
            return
        if not self._validate_origin(started, "OPTIONS", path):
            return
        if not path.startswith("/v1/"):
            msg = f"Unknown endpoint: {path}"
            self._owner.record_log(
                method="OPTIONS",
                path=path,
                status=404,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(404, msg, code="not_found")
            return
        if not self._owner.cors_enabled:
            msg = "CORS is disabled on the HUGUR Local OpenAI Server."
            self._owner.record_log(
                method="OPTIONS",
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="CORS disabled",
                headers=self.headers,
            )
            self._send_openai_error(
                403, msg, err_type="permission_error", code="cors_disabled"
            )
            return
        if not self._validate_origin(started, "OPTIONS", path):
            return
        self._owner.record_log(
            method="OPTIONS",
            path=path,
            status=204,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            headers=self.headers,
        )
        try:
            self.send_response(204)
            self._emit_cors_headers()
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "GET", path):
            return
        if path in ("/v1/models", "/v1/models/"):
            if not self._validate_bearer_auth(started, "GET", path):
                return
            if not self._validate_origin(started, "GET", path):
                return
            models_payload = self._owner.list_openai_models()
            self._owner.record_log(
                method="GET",
                path="/v1/models",
                status=200,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                headers=self.headers,
                response_payload=models_payload,
            )
            self._send_openai_json(models_payload, status=200)
            return
        if path.startswith("/v1/models/"):
            if not self._validate_bearer_auth(started, "GET", path):
                return
            if not self._validate_origin(started, "GET", path):
                return
            requested_id = urllib.parse.unquote(path[len("/v1/models/") :]).strip()
            models_payload = self._owner.list_openai_models()
            matched = next(
                (
                    m
                    for m in models_payload.get("data", [])
                    if m.get("id", "").lower() == requested_id.lower()
                ),
                None,
            )
            if matched:
                self._owner.record_log(
                    method="GET",
                    path=path,
                    model=matched.get("id", ""),
                    status=200,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    headers=self.headers,
                )
                self._send_openai_json(matched, status=200)
            else:
                msg = f"The model '{requested_id}' does not exist."
                self._owner.record_log(
                    method="GET",
                    path=path,
                    model=requested_id,
                    status=404,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                )
                self._send_openai_error(404, msg, code="model_not_found")
            return
        if path.startswith("/v1/responses/"):
            raw_id = path[len("/v1/responses/") :].rstrip("/")
            response_id = urllib.parse.unquote(raw_id).strip()
            if response_id and "/" not in response_id:
                if not self._validate_bearer_auth(started, "GET", path):
                    return
                if not self._validate_origin(started, "GET", path):
                    return
                stored = self._owner.get_stored_response(response_id)
                if stored is not None:
                    resp_obj = stored["response"]
                    self._owner.record_log(
                        method="GET",
                        path=path,
                        model=str(resp_obj.get("model") or ""),
                        status=200,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        headers=self.headers,
                        response_payload=resp_obj,
                    )
                    self._send_openai_json(resp_obj, status=200)
                else:
                    msg = f"Response '{response_id}' not found."
                    err_payload = {
                        "error": {
                            "message": msg,
                            "type": "invalid_request_error",
                            "param": "response_id",
                            "code": "response_not_found",
                        }
                    }
                    self._owner.record_log(
                        method="GET",
                        path=path,
                        status=404,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error=msg,
                        headers=self.headers,
                        response_payload=err_payload,
                    )
                    self._send_openai_error(
                        404, msg, param="response_id", code="response_not_found"
                    )
                return

        msg = f"Unknown endpoint: {path}"
        self._owner.record_log(
            method="GET",
            path=path,
            status=404,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg,
            headers=self.headers,
        )
        self._send_openai_error(404, msg, code="not_found")

    def do_DELETE(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "DELETE", path):
            return
        if path.startswith("/v1/responses/"):
            raw_id = path[len("/v1/responses/") :].rstrip("/")
            response_id = urllib.parse.unquote(raw_id).strip()
            if response_id and "/" not in response_id:
                if not self._validate_bearer_auth(started, "DELETE", path):
                    return
                if not self._validate_origin(started, "DELETE", path):
                    return
                deleted = self._owner.delete_stored_response(response_id)
                if deleted:
                    del_payload = {
                        "id": response_id,
                        "object": "response.deleted",
                        "deleted": True,
                    }
                    self._owner.record_log(
                        method="DELETE",
                        path=path,
                        status=200,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        headers=self.headers,
                        response_payload=del_payload,
                    )
                    self._send_openai_json(del_payload, status=200)
                else:
                    msg = f"Response '{response_id}' not found."
                    err_payload = {
                        "error": {
                            "message": msg,
                            "type": "invalid_request_error",
                            "param": "response_id",
                            "code": "response_not_found",
                        }
                    }
                    self._owner.record_log(
                        method="DELETE",
                        path=path,
                        status=404,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error=msg,
                        headers=self.headers,
                        response_payload=err_payload,
                    )
                    self._send_openai_error(
                        404, msg, param="response_id", code="response_not_found"
                    )
                return

        msg = f"Unknown endpoint: {path}"
        self._owner.record_log(
            method="DELETE",
            path=path,
            status=404,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg,
            headers=self.headers,
        )
        self._send_openai_error(404, msg, code="not_found")

    def do_POST(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "POST", path):
            return
        if path in ("/v1/chat/completions", "/v1/chat/completions/"):
            norm_path = "/v1/chat/completions"
        elif path in ("/v1/responses", "/v1/responses/"):
            norm_path = "/v1/responses"
        elif path in ("/v1/embeddings", "/v1/embeddings/"):
            norm_path = "/v1/embeddings"
        elif path in ("/v1/messages", "/v1/messages/"):
            norm_path = "/v1/messages"
        else:
            self._drain_small_request_body()
            msg = f"Unknown endpoint: {path}"
            self._owner.record_log(
                method="POST",
                path=path,
                status=404,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(404, msg, code="not_found")
            return
        if not self._validate_bearer_auth(started, "POST", norm_path):
            return
        if not self._validate_origin(started, "POST", norm_path):
            return
        if not self._validate_json_content_type(started, "POST", norm_path):
            return

        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length > _MAX_REQUEST_BODY:
            msg = "Request body exceeds maximum allowed size."
            self._owner.record_log(
                method="POST",
                path=norm_path,
                status=413,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            if _is_anthropic_messages_path(norm_path):
                self._send_anthropic_error(413, msg, err_type="request_too_large")
            else:
                self._send_openai_error(413, msg, code="payload_too_large")
            return

        try:
            self._body_consumed = True
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            body = json.loads(raw_body)
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as exc:
            msg = f"Invalid JSON payload: {exc}"
            self._owner.record_log(
                method="POST",
                path=norm_path,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="Invalid JSON payload",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(norm_path):
                self._send_anthropic_error(400, msg, err_type="invalid_request_error")
            else:
                self._send_openai_error(400, msg, code="invalid_json")
            return

        if norm_path == "/v1/embeddings":
            self._handle_embeddings(started, body)
            return
        if norm_path == "/v1/messages":
            self._handle_anthropic_messages(started, body)
            return
        if norm_path == "/v1/responses":
            self._handle_responses(started, body)
            return
        self._handle_chat_completions(started, body)

    def _handle_embeddings(self, started: float, body: dict[str, Any]) -> None:
        model_name = str(body.get("model") or "").strip()
        if not model_name:
            msg = "Missing required parameter: 'model'."
            self._owner.record_log(
                method="POST",
                path="/v1/embeddings",
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(400, msg, param="model", code="missing_model")
            return

        raw_input = body.get("input")
        inputs: list[str] = []
        if isinstance(raw_input, str):
            if not raw_input:
                msg = "Invalid parameter: 'input' must be a non-empty string or list of non-empty strings."
                self._owner.record_log(
                    method="POST",
                    path="/v1/embeddings",
                    model=model_name,
                    status=400,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                )
                self._send_openai_error(400, msg, param="input", code="invalid_input")
                return
            inputs = [raw_input]
        elif (
            isinstance(raw_input, list)
            and len(raw_input) > 0
            and all(isinstance(x, str) and len(x) > 0 for x in raw_input)
        ):
            inputs = list(raw_input)
        else:
            msg = "Invalid parameter: 'input' must be a non-empty string or list of non-empty strings."
            self._owner.record_log(
                method="POST",
                path="/v1/embeddings",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(400, msg, param="input", code="invalid_input")
            return

        encoding_format = str(body.get("encoding_format") or "float").strip().lower()
        if encoding_format not in ("float", "base64"):
            msg = "Invalid parameter: 'encoding_format' must be 'float' or 'base64'."
            self._owner.record_log(
                method="POST",
                path="/v1/embeddings",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(
                400, msg, param="encoding_format", code="invalid_encoding_format"
            )
            return

        dimensions: int | None = None
        if "dimensions" in body and body.get("dimensions") is not None:
            raw_dim = body.get("dimensions")
            if (
                isinstance(raw_dim, bool)
                or not isinstance(raw_dim, int)
                or raw_dim <= 0
            ):
                msg = "Invalid parameter: 'dimensions' must be a positive integer."
                self._owner.record_log(
                    method="POST",
                    path="/v1/embeddings",
                    model=model_name,
                    status=400,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                )
                self._send_openai_error(
                    400, msg, param="dimensions", code="invalid_dimensions"
                )
                return
            dimensions = raw_dim

        ok, res = _execute_local_ollama_embeddings(
            model_name=model_name,
            inputs=inputs,
            dimensions=dimensions,
        )
        if not ok:
            err_msg = str(
                res.get("error") or "Local embeddings backend returned an error."
            )
            status_code = int(res.get("status") or 502)
            self._owner.record_log(
                method="POST",
                path="/v1/embeddings",
                model=model_name,
                stream=False,
                status=status_code,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=err_msg[:240],
                headers=self.headers,
            )
            self._send_openai_error(
                status_code,
                err_msg,
                err_type="server_error"
                if status_code >= 500
                else "invalid_request_error",
                code="model_not_found" if status_code == 404 else "backend_error",
            )
            return

        embeddings_list = res.get("embeddings") or []
        data_items: list[dict[str, Any]] = []
        if encoding_format == "base64":
            import struct

            for idx, vec in enumerate(embeddings_list):
                packed = struct.pack(f"<{len(vec)}f", *[float(v) for v in vec])
                data_items.append(
                    {
                        "object": "embedding",
                        "index": idx,
                        "embedding": base64.b64encode(packed).decode("ascii"),
                    }
                )
        else:
            for idx, vec in enumerate(embeddings_list):
                data_items.append(
                    {
                        "object": "embedding",
                        "index": idx,
                        "embedding": vec,
                    }
                )

        prompt_tokens = int(res.get("prompt_tokens", 0))
        total_tokens = int(res.get("total_tokens", prompt_tokens))
        resp_payload = {
            "object": "list",
            "data": data_items,
            "model": model_name,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "total_tokens": total_tokens,
            },
        }
        self._owner.record_log(
            method="POST",
            path="/v1/embeddings",
            model=model_name,
            stream=False,
            status=200,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=total_tokens,
            prompt_tokens=prompt_tokens,
            completion_tokens=0,
            total_tokens=total_tokens,
            headers=self.headers,
            request_payload=body,
            response_payload=resp_payload,
        )
        self._send_openai_json(resp_payload, status=200)

    def _handle_chat_completions(self, started: float, body: dict[str, Any]) -> None:
        model_name = str(body.get("model") or "").strip()
        messages = body.get("messages")
        if not model_name:
            msg = "Missing required parameter: 'model'."
            err_body = {
                "error": {
                    "message": msg,
                    "type": "invalid_request_error",
                    "param": "model",
                    "code": "missing_model",
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/chat/completions",
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_openai_error(400, msg, param="model", code="missing_model")
            return
        if not isinstance(messages, list) or len(messages) == 0:
            msg = "Missing or invalid required parameter: 'messages' must be a non-empty list."
            err_body = {
                "error": {
                    "message": msg,
                    "type": "invalid_request_error",
                    "param": "messages",
                    "code": "invalid_messages",
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/chat/completions",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_openai_error(400, msg, param="messages", code="invalid_messages")
            return

        try:
            ollama_messages, passthrough_messages = _prepare_openai_chat_messages(
                messages
            )
        except ValueError as exc:
            msg = str(exc)
            err_code = (
                "invalid_image_url"
                if "image_url" in msg.lower()
                else "invalid_messages"
            )
            err_body = {
                "error": {
                    "message": msg,
                    "type": "invalid_request_error",
                    "param": "messages",
                    "code": err_code,
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/chat/completions",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_openai_error(400, msg, param="messages", code=err_code)
            return

        try:
            temperature = float(body.get("temperature", 0.7))
        except (TypeError, ValueError):
            temperature = 0.7
        temperature = max(0.0, min(2.0, temperature))

        max_tokens_raw = body.get("max_completion_tokens")
        if max_tokens_raw is None:
            max_tokens_raw = body.get("max_tokens")
        max_tokens: int | None = None
        num_ctx = 4096
        if max_tokens_raw is not None:
            try:
                if not isinstance(max_tokens_raw, bool):
                    req_max = max(1, min(32768, int(max_tokens_raw)))
                    max_tokens = req_max
                    num_ctx = max(num_ctx, min(32768, req_max * 2))
            except (TypeError, ValueError):
                _log.debug(
                    "_handle_chat_completions: ignoring invalid max_tokens=%r",
                    max_tokens_raw,
                )

        top_p: float | None = None
        if body.get("top_p") is not None:
            try:
                top_p = max(0.0, min(1.0, float(body.get("top_p"))))
            except (TypeError, ValueError):
                _log.debug("_handle_chat_completions: ignoring invalid top_p")

        stop: list[str] | None = None
        raw_stop = body.get("stop")
        if isinstance(raw_stop, str) and raw_stop:
            stop = [raw_stop]
        elif isinstance(raw_stop, list):
            stop_list = [str(s) for s in raw_stop if isinstance(s, str) and s]
            if stop_list:
                stop = stop_list

        seed: int | None = None
        if body.get("seed") is not None and not isinstance(body.get("seed"), bool):
            try:
                seed = int(body.get("seed"))
            except (TypeError, ValueError):
                _log.debug("_handle_chat_completions: ignoring invalid seed")

        presence_penalty: float | None = None
        if body.get("presence_penalty") is not None:
            try:
                presence_penalty = max(
                    -2.0, min(2.0, float(body.get("presence_penalty")))
                )
            except (TypeError, ValueError):
                _log.debug(
                    "_handle_chat_completions: ignoring invalid presence_penalty"
                )

        frequency_penalty: float | None = None
        if body.get("frequency_penalty") is not None:
            try:
                frequency_penalty = max(
                    -2.0, min(2.0, float(body.get("frequency_penalty")))
                )
            except (TypeError, ValueError):
                _log.debug(
                    "_handle_chat_completions: ignoring invalid frequency_penalty"
                )

        tools = body.get("tools") if isinstance(body.get("tools"), list) else None
        tool_choice = body.get("tool_choice")
        response_format = (
            body.get("response_format")
            if isinstance(body.get("response_format"), dict)
            else None
        )
        raw_re = body.get("reasoning_effort")
        if isinstance(raw_re, str) and raw_re.strip().lower() == "none":
            reasoning_effort = "off"
        else:
            reasoning_effort = _sanitize_reasoning_effort(raw_re, default="auto")
        stream_options = (
            body.get("stream_options")
            if isinstance(body.get("stream_options"), dict)
            else None
        )
        include_usage = bool(stream_options and stream_options.get("include_usage"))

        stream = bool(body.get("stream", False))
        prompt_text = _format_openai_messages_to_prompt(messages)
        est_prompt_tokens = max(1, len(prompt_text) // 4)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created_ts = int(time.time())

        if stream:
            self._handle_streaming_completion(
                started=started,
                completion_id=completion_id,
                created_ts=created_ts,
                model_name=model_name,
                prompt_text=prompt_text,
                prompt_tokens=est_prompt_tokens,
                temperature=temperature,
                num_ctx=num_ctx,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                max_tokens=max_tokens,
                top_p=top_p,
                stop=stop,
                seed=seed,
                presence_penalty=presence_penalty,
                frequency_penalty=frequency_penalty,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                include_usage=include_usage,
                request_body=body,
            )
            return

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, reply_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
            )
            if not ok:
                err_msg = str(
                    reply_text or "Local inference backend returned an error."
                )
                status_code = (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
                res_obj: dict[str, Any] = {"error": err_msg, "status": status_code}
            else:
                res_obj = {
                    "content": str(reply_text or ""),
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                stop=stop,
                seed=seed,
                presence_penalty=presence_penalty,
                frequency_penalty=frequency_penalty,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                stream=False,
                include_usage=False,
            )

        if not ok:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            status_code = int(
                res_obj.get("status")
                or (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
            )
            err_type = "server_error" if status_code >= 500 else "invalid_request_error"
            err_code = "model_not_found" if status_code == 404 else "backend_error"
            err_payload = {
                "error": {
                    "message": err_msg,
                    "type": err_type,
                    "param": None,
                    "code": err_code,
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/chat/completions",
                model=model_name,
                stream=False,
                status=status_code,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                token_estimate=est_prompt_tokens,
                prompt_tokens=est_prompt_tokens,
                completion_tokens=0,
                total_tokens=est_prompt_tokens,
                error=err_msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_payload,
            )
            self._send_openai_error(
                status_code,
                err_msg,
                err_type=err_type,
                code=err_code,
            )
            return

        reply_text = str(res_obj.get("content") or "")
        tool_calls = res_obj.get("tool_calls") or []
        finish_reason = str(
            res_obj.get("finish_reason") or ("tool_calls" if tool_calls else "stop")
        )
        backend_usage = res_obj.get("usage")
        if isinstance(backend_usage, dict):
            prompt_tokens = int(backend_usage.get("prompt_tokens", est_prompt_tokens))
            completion_tokens = int(backend_usage.get("completion_tokens", 0))
            total_tokens = int(
                backend_usage.get("total_tokens", prompt_tokens + completion_tokens)
            )
        else:
            prompt_tokens = est_prompt_tokens
            completion_tokens = max(1, len(reply_text) // 4) if reply_text else 0
            total_tokens = prompt_tokens + completion_tokens

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": reply_text if reply_text else (None if tool_calls else ""),
        }
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls

        resp_payload = {
            "id": completion_id,
            "object": "chat.completion",
            "created": created_ts,
            "model": model_name,
            "choices": [
                {
                    "index": 0,
                    "message": assistant_msg,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
        }
        self._owner.record_log(
            method="POST",
            path="/v1/chat/completions",
            model=model_name,
            stream=False,
            status=200,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=total_tokens,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
            tool_call_count=len(tool_calls),
            headers=self.headers,
            request_payload=body,
            response_payload=resp_payload,
        )
        self._send_openai_json(resp_payload, status=200)

    def _handle_streaming_completion(
        self,
        started: float,
        completion_id: str,
        created_ts: int,
        model_name: str,
        prompt_text: str,
        prompt_tokens: int,
        temperature: float,
        num_ctx: int,
        ollama_messages: list[dict[str, Any]] | None = None,
        passthrough_messages: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        stop: list[str] | None = None,
        seed: int | None = None,
        presence_penalty: float | None = None,
        frequency_penalty: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any | None = None,
        response_format: dict[str, Any] | None = None,
        reasoning_effort: str | None = None,
        include_usage: bool = False,
        request_body: dict[str, Any] | None = None,
    ) -> None:
        disconnected = [False]
        emitted_chars = [0]
        emitted_tool_calls = [False]
        payload_byte_cap = max(
            256,
            int(getattr(self._owner, "_payload_max_bytes", _OPENAI_PAYLOAD_MAX_BYTES)),
        )
        acc_content_parts: list[str] = []
        acc_content_bytes = [0]
        acc_tool_calls: dict[int, dict[str, Any]] = {}
        acc_tool_bytes = [0]
        stream_truncated = [False]

        def _write_sse_chunk(chunk_obj: dict[str, Any]) -> None:
            if disconnected[0]:
                return
            try:
                line = f"data: {json.dumps(chunk_obj, ensure_ascii=False)}\n\n".encode()
                self.wfile.write(line)
                self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                disconnected[0] = True

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            disconnected[0] = True
            return

        # Emit initial role delta per OpenAI SSE specification
        _write_sse_chunk(
            {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created_ts,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
            }
        )

        def _on_token(tok: str) -> None:
            if not tok or disconnected[0]:
                return
            emitted_chars[0] += len(tok)
            if acc_content_bytes[0] < payload_byte_cap:
                tok_bytes = tok.encode("utf-8", errors="ignore")
                remaining = payload_byte_cap - acc_content_bytes[0]
                if len(tok_bytes) <= remaining:
                    acc_content_parts.append(tok)
                    acc_content_bytes[0] += len(tok_bytes)
                else:
                    acc_content_parts.append(
                        tok_bytes[:remaining].decode("utf-8", errors="ignore")
                    )
                    acc_content_bytes[0] = payload_byte_cap
                    stream_truncated[0] = True
            else:
                stream_truncated[0] = True
            _write_sse_chunk(
                {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created_ts,
                    "model": model_name,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": tok},
                            "finish_reason": None,
                        }
                    ],
                }
            )

        def _on_delta(delta_obj: dict[str, Any]) -> None:
            if disconnected[0] or not isinstance(delta_obj, dict):
                return
            tok = delta_obj.get("content")
            if isinstance(tok, str) and tok:
                _on_token(tok)
            tc_deltas = delta_obj.get("tool_calls")
            if isinstance(tc_deltas, list) and tc_deltas:
                emitted_tool_calls[0] = True
                for pos, tc_delta in enumerate(tc_deltas):
                    if not isinstance(tc_delta, dict):
                        continue
                    raw_idx = tc_delta.get("index", pos)
                    try:
                        tc_idx = int(raw_idx)
                    except (TypeError, ValueError):
                        tc_idx = pos
                    slot = acc_tool_calls.get(tc_idx)
                    if slot is None:
                        slot = {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        }
                        acc_tool_calls[tc_idx] = slot
                    if isinstance(tc_delta.get("id"), str) and tc_delta["id"]:
                        slot["id"] = tc_delta["id"]
                    if isinstance(tc_delta.get("type"), str) and tc_delta["type"]:
                        slot["type"] = tc_delta["type"]
                    fn_delta = tc_delta.get("function")
                    if isinstance(fn_delta, dict):
                        if isinstance(fn_delta.get("name"), str) and fn_delta["name"]:
                            slot["function"]["name"] += fn_delta["name"]
                        args_chunk = fn_delta.get("arguments")
                        if isinstance(args_chunk, str) and args_chunk:
                            if acc_tool_bytes[0] < payload_byte_cap:
                                chunk_b = args_chunk.encode("utf-8", errors="ignore")
                                rem = payload_byte_cap - acc_tool_bytes[0]
                                if len(chunk_b) <= rem:
                                    slot["function"]["arguments"] += args_chunk
                                    acc_tool_bytes[0] += len(chunk_b)
                                else:
                                    slot["function"]["arguments"] += chunk_b[
                                        :rem
                                    ].decode("utf-8", errors="ignore")
                                    acc_tool_bytes[0] = payload_byte_cap
                                    stream_truncated[0] = True
                            else:
                                stream_truncated[0] = True
                _write_sse_chunk(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created_ts,
                        "model": model_name,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"tool_calls": tc_deltas},
                                "finish_reason": None,
                            }
                        ],
                    }
                )

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, full_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
                on_token=_on_token,
                abort_fn=lambda: disconnected[0],
            )
            res_obj: dict[str, Any] = (
                {
                    "content": str(full_text or ""),
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
                if ok
                else {
                    "error": str(
                        full_text or "Local inference backend returned an error."
                    ),
                    "status": 502,
                }
            )
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages or [],
                passthrough_messages=passthrough_messages or [],
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                stop=stop,
                seed=seed,
                presence_penalty=presence_penalty,
                frequency_penalty=frequency_penalty,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                stream=True,
                include_usage=include_usage,
                on_delta=_on_delta,
                abort_fn=lambda: disconnected[0],
            )

        err_msg = ""
        finish_reason = "stop"
        if ok:
            full_text = str(res_obj.get("content") or "")
            tool_calls = res_obj.get("tool_calls") or []
            if emitted_chars[0] == 0 and full_text:
                _on_token(full_text)
            if not emitted_tool_calls[0] and tool_calls:
                _on_delta(
                    {
                        "tool_calls": [
                            {"index": i, **tc} for i, tc in enumerate(tool_calls)
                        ]
                    }
                )
            finish_reason = str(
                res_obj.get("finish_reason")
                or ("tool_calls" if (emitted_tool_calls[0] or tool_calls) else "stop")
            )
        else:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            if not disconnected[0]:
                _write_sse_chunk(
                    {
                        "error": {
                            "message": err_msg,
                            "type": "server_error",
                            "param": None,
                            "code": "backend_error",
                        }
                    }
                )

        backend_usage = res_obj.get("usage") if ok else None
        if isinstance(backend_usage, dict):
            final_prompt_tokens = int(backend_usage.get("prompt_tokens", prompt_tokens))
            final_completion_tokens = int(backend_usage.get("completion_tokens", 0))
            final_total_tokens = int(
                backend_usage.get(
                    "total_tokens", final_prompt_tokens + final_completion_tokens
                )
            )
        else:
            final_prompt_tokens = prompt_tokens
            final_completion_tokens = (
                max(1, emitted_chars[0] // 4) if emitted_chars[0] > 0 else 0
            )
            final_total_tokens = final_prompt_tokens + final_completion_tokens

        reconstructed_tool_calls: list[dict[str, Any]] = []
        if acc_tool_calls:
            for tc_idx in sorted(acc_tool_calls.keys()):
                reconstructed_tool_calls.append(acc_tool_calls[tc_idx])
        elif ok and isinstance(res_obj.get("tool_calls"), list):
            reconstructed_tool_calls = list(res_obj.get("tool_calls") or [])

        if ok:
            acc_text = "".join(acc_content_parts)
            stream_assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": acc_text
                if acc_text
                else (None if reconstructed_tool_calls else ""),
            }
            if reconstructed_tool_calls:
                stream_assistant_msg["tool_calls"] = reconstructed_tool_calls
            stream_resp_payload: dict[str, Any] = {
                "id": completion_id,
                "object": "chat.completion",
                "created": created_ts,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "message": stream_assistant_msg,
                        "finish_reason": finish_reason,
                    }
                ],
                "usage": {
                    "prompt_tokens": final_prompt_tokens,
                    "completion_tokens": final_completion_tokens,
                    "total_tokens": final_total_tokens,
                },
            }
        else:
            stream_resp_payload = {
                "error": {
                    "message": err_msg,
                    "type": "server_error",
                    "param": None,
                    "code": "backend_error",
                }
            }

        self._owner.record_log(
            method="POST",
            path="/v1/chat/completions",
            model=model_name,
            stream=True,
            status=200 if ok else int(res_obj.get("status") or 502),
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=final_total_tokens,
            prompt_tokens=final_prompt_tokens,
            completion_tokens=final_completion_tokens,
            total_tokens=final_total_tokens,
            finish_reason=finish_reason if ok else "",
            tool_call_count=len(reconstructed_tool_calls),
            error=err_msg[:240] if err_msg else "",
            headers=self.headers,
            request_payload=request_body,
            response_payload=stream_resp_payload,
            response_truncated_hint=stream_truncated[0],
        )

        if not disconnected[0]:
            if ok:
                _write_sse_chunk(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created_ts,
                        "model": model_name,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": finish_reason,
                            }
                        ],
                    }
                )
                if include_usage:
                    _write_sse_chunk(
                        {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": model_name,
                            "choices": [],
                            "usage": {
                                "prompt_tokens": final_prompt_tokens,
                                "completion_tokens": final_completion_tokens,
                                "total_tokens": final_total_tokens,
                            },
                        }
                    )
            try:
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                disconnected[0] = True

    def _handle_anthropic_messages(self, started: float, body: dict[str, Any]) -> None:
        model_name = str(body.get("model") or "").strip()
        messages = body.get("messages")
        if not model_name:
            msg = "Missing required parameter: 'model'."
            err_body = {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": msg},
            }
            self._owner.record_log(
                method="POST",
                path="/v1/messages",
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_anthropic_error(400, msg, err_type="invalid_request_error")
            return
        if not isinstance(messages, list) or len(messages) == 0:
            msg = "Missing or invalid required parameter: 'messages' must be a non-empty list."
            err_body = {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": msg},
            }
            self._owner.record_log(
                method="POST",
                path="/v1/messages",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_anthropic_error(400, msg, err_type="invalid_request_error")
            return

        try:
            ollama_messages, passthrough_messages = _prepare_anthropic_messages(
                body.get("system"), messages
            )
        except ValueError as exc:
            msg = str(exc)
            err_body = {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": msg},
            }
            self._owner.record_log(
                method="POST",
                path="/v1/messages",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_anthropic_error(400, msg, err_type="invalid_request_error")
            return

        max_tokens: int | None = None
        num_ctx = 4096
        if "max_tokens" in body and body.get("max_tokens") is not None:
            raw_mt = body.get("max_tokens")
            if isinstance(raw_mt, bool) or not isinstance(raw_mt, int) or raw_mt <= 0:
                msg = "Invalid parameter: 'max_tokens' must be a positive integer."
                err_body = {
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": msg},
                }
                self._owner.record_log(
                    method="POST",
                    path="/v1/messages",
                    model=model_name,
                    status=400,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                    request_payload=body,
                    response_payload=err_body,
                )
                self._send_anthropic_error(400, msg, err_type="invalid_request_error")
                return
            req_max = max(1, min(32768, int(raw_mt)))
            max_tokens = req_max
            num_ctx = max(num_ctx, min(32768, req_max * 2))

        try:
            temperature = float(body.get("temperature", 0.7))
        except (TypeError, ValueError):
            temperature = 0.7
        temperature = max(0.0, min(2.0, temperature))

        top_p: float | None = None
        if body.get("top_p") is not None:
            try:
                top_p = max(0.0, min(1.0, float(body.get("top_p"))))
            except (TypeError, ValueError):
                _log.debug("_handle_anthropic_messages: ignoring invalid top_p")

        top_k: int | None = None
        if body.get("top_k") is not None and not isinstance(body.get("top_k"), bool):
            try:
                parsed_tk = int(body.get("top_k"))
                if parsed_tk > 0:
                    top_k = parsed_tk
            except (TypeError, ValueError):
                _log.debug("_handle_anthropic_messages: ignoring invalid top_k")

        stop: list[str] | None = None
        raw_stop = body.get("stop_sequences")
        if isinstance(raw_stop, list):
            stop_list = [str(s) for s in raw_stop if isinstance(s, str) and s]
            if stop_list:
                stop = stop_list

        tools = _translate_anthropic_tools(body.get("tools"))
        tool_choice = _translate_anthropic_tool_choice(body.get("tool_choice"))
        stream = bool(body.get("stream", False))

        prompt_text = _format_openai_messages_to_prompt(ollama_messages)
        est_input_tokens = max(1, len(prompt_text) // 4)
        message_id = f"msg_{uuid.uuid4().hex[:24]}"

        if stream:
            self._handle_anthropic_streaming_messages(
                started=started,
                message_id=message_id,
                model_name=model_name,
                prompt_text=prompt_text,
                est_input_tokens=est_input_tokens,
                temperature=temperature,
                num_ctx=num_ctx,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                max_tokens=max_tokens,
                top_p=top_p,
                top_k=top_k,
                stop=stop,
                tools=tools,
                tool_choice=tool_choice,
                request_body=body,
            )
            return

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, reply_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
            )
            if not ok:
                err_msg = str(
                    reply_text or "Local inference backend returned an error."
                )
                status_code = (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
                res_obj: dict[str, Any] = {"error": err_msg, "status": status_code}
            else:
                res_obj = {
                    "content": str(reply_text or ""),
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                top_k=top_k,
                stop=stop,
                tools=tools,
                tool_choice=tool_choice,
                stream=False,
                include_usage=False,
            )

        if not ok:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            status_code = int(
                res_obj.get("status")
                or (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
            )
            err_type = (
                "not_found_error"
                if status_code == 404
                else ("api_error" if status_code >= 500 else "invalid_request_error")
            )
            err_payload = {
                "type": "error",
                "error": {"type": err_type, "message": err_msg},
            }
            self._owner.record_log(
                method="POST",
                path="/v1/messages",
                model=model_name,
                stream=False,
                status=status_code,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                token_estimate=est_input_tokens,
                prompt_tokens=est_input_tokens,
                completion_tokens=0,
                total_tokens=est_input_tokens,
                error=err_msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_payload,
            )
            self._send_anthropic_error(status_code, err_msg, err_type=err_type)
            return

        reply_text = str(res_obj.get("content") or "")
        tool_calls = res_obj.get("tool_calls") or []
        stop_reason = _map_finish_reason_to_anthropic(
            str(res_obj.get("finish_reason") or "stop"), bool(tool_calls)
        )

        content_blocks: list[dict[str, Any]] = []
        if reply_text:
            content_blocks.append({"type": "text", "text": reply_text})
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            fn_name = str(fn.get("name") or "").strip()
            if not fn_name:
                continue
            tc_id = str(tc.get("id") or "").strip() or f"toolu_{uuid.uuid4().hex[:24]}"
            raw_args = fn.get("arguments", {})
            if isinstance(raw_args, dict):
                parsed_input = raw_args
            elif isinstance(raw_args, str):
                try:
                    decoded = json.loads(raw_args) if raw_args.strip() else {}
                    parsed_input = (
                        decoded if isinstance(decoded, dict) else {"value": decoded}
                    )
                except Exception:
                    parsed_input = {"raw": raw_args}
            else:
                parsed_input = {}
            content_blocks.append(
                {
                    "type": "tool_use",
                    "id": tc_id,
                    "name": fn_name,
                    "input": parsed_input,
                }
            )
        if not content_blocks:
            content_blocks.append({"type": "text", "text": ""})

        backend_usage = res_obj.get("usage")
        if isinstance(backend_usage, dict):
            input_tokens = int(backend_usage.get("prompt_tokens", est_input_tokens))
            output_tokens = int(backend_usage.get("completion_tokens", 0))
        else:
            input_tokens = est_input_tokens
            output_tokens = max(1, len(reply_text) // 4) if reply_text else 0
        total_tokens = input_tokens + output_tokens

        resp_payload = {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "model": model_name,
            "content": content_blocks,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        }
        self._owner.record_log(
            method="POST",
            path="/v1/messages",
            model=model_name,
            stream=False,
            status=200,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=total_tokens,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=total_tokens,
            finish_reason=stop_reason,
            tool_call_count=len(tool_calls),
            headers=self.headers,
            request_payload=body,
            response_payload=resp_payload,
        )
        self._send_openai_json(resp_payload, status=200)

    def _handle_anthropic_streaming_messages(
        self,
        started: float,
        message_id: str,
        model_name: str,
        prompt_text: str,
        est_input_tokens: int,
        temperature: float,
        num_ctx: int,
        ollama_messages: list[dict[str, Any]],
        passthrough_messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        stop: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any | None = None,
        request_body: dict[str, Any] | None = None,
    ) -> None:
        disconnected = [False]
        emitted_chars = [0]
        emitted_tool_calls = [False]
        payload_byte_cap = max(
            256,
            int(getattr(self._owner, "_payload_max_bytes", _OPENAI_PAYLOAD_MAX_BYTES)),
        )
        acc_content_parts: list[str] = []
        acc_content_bytes = [0]
        acc_tool_calls: dict[int, dict[str, Any]] = {}
        acc_tool_bytes = [0]
        stream_truncated = [False]

        next_block_index = [0]
        text_block_idx: list[int | None] = [None]
        started_tool_blocks: dict[int, int] = {}
        open_tool_blocks: dict[int, int] = {}

        def _write_anthropic_sse(event_name: str, data_obj: dict[str, Any]) -> None:
            if disconnected[0]:
                return
            try:
                frame = (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(data_obj, ensure_ascii=False)}\n\n"
                ).encode()
                self.wfile.write(frame)
                self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                disconnected[0] = True

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            disconnected[0] = True
            return

        _write_anthropic_sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": message_id,
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": model_name,
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {
                        "input_tokens": est_input_tokens,
                        "output_tokens": 0,
                    },
                },
            },
        )

        def _on_token(tok: str) -> None:
            if not tok or disconnected[0]:
                return
            emitted_chars[0] += len(tok)
            if acc_content_bytes[0] < payload_byte_cap:
                tok_bytes = tok.encode("utf-8", errors="ignore")
                remaining = payload_byte_cap - acc_content_bytes[0]
                if len(tok_bytes) <= remaining:
                    acc_content_parts.append(tok)
                    acc_content_bytes[0] += len(tok_bytes)
                else:
                    acc_content_parts.append(
                        tok_bytes[:remaining].decode("utf-8", errors="ignore")
                    )
                    acc_content_bytes[0] = payload_byte_cap
                    stream_truncated[0] = True
            else:
                stream_truncated[0] = True

            if text_block_idx[0] is None:
                b_idx = next_block_index[0]
                next_block_index[0] += 1
                text_block_idx[0] = b_idx
                _write_anthropic_sse(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": b_idx,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            _write_anthropic_sse(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": text_block_idx[0],
                    "delta": {"type": "text_delta", "text": tok},
                },
            )

        def _on_delta(delta_obj: dict[str, Any]) -> None:
            if disconnected[0] or not isinstance(delta_obj, dict):
                return
            tok = delta_obj.get("content")
            if isinstance(tok, str) and tok:
                _on_token(tok)
            tc_deltas = delta_obj.get("tool_calls")
            if isinstance(tc_deltas, list) and tc_deltas:
                if text_block_idx[0] is not None:
                    _write_anthropic_sse(
                        "content_block_stop",
                        {
                            "type": "content_block_stop",
                            "index": text_block_idx[0],
                        },
                    )
                    text_block_idx[0] = None
                emitted_tool_calls[0] = True
                for pos, tc_delta in enumerate(tc_deltas):
                    if not isinstance(tc_delta, dict):
                        continue
                    raw_idx = tc_delta.get("index", pos)
                    try:
                        tc_idx = int(raw_idx)
                    except (TypeError, ValueError):
                        tc_idx = pos
                    fn_delta = (
                        tc_delta.get("function")
                        if isinstance(tc_delta.get("function"), dict)
                        else {}
                    )
                    slot = acc_tool_calls.get(tc_idx)
                    if slot is None:
                        tc_id = (
                            str(tc_delta.get("id") or "").strip()
                            or f"toolu_{uuid.uuid4().hex[:24]}"
                        )
                        fn_name = str(fn_delta.get("name") or "").strip()
                        slot = {
                            "id": tc_id,
                            "name": fn_name,
                            "arguments": "",
                        }
                        acc_tool_calls[tc_idx] = slot
                    else:
                        if isinstance(tc_delta.get("id"), str) and tc_delta["id"]:
                            slot["id"] = tc_delta["id"]
                        if isinstance(fn_delta.get("name"), str) and fn_delta["name"]:
                            slot["name"] += fn_delta["name"]

                    if tc_idx not in started_tool_blocks:
                        b_idx = next_block_index[0]
                        next_block_index[0] += 1
                        started_tool_blocks[tc_idx] = b_idx
                        open_tool_blocks[tc_idx] = b_idx
                        _write_anthropic_sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": b_idx,
                                "content_block": {
                                    "type": "tool_use",
                                    "id": slot["id"],
                                    "name": slot["name"],
                                    "input": {},
                                },
                            },
                        )

                    args_chunk = fn_delta.get("arguments")
                    if isinstance(args_chunk, dict):
                        args_chunk = json.dumps(args_chunk, ensure_ascii=False)
                    if isinstance(args_chunk, str) and args_chunk:
                        if acc_tool_bytes[0] < payload_byte_cap:
                            chunk_b = args_chunk.encode("utf-8", errors="ignore")
                            rem = payload_byte_cap - acc_tool_bytes[0]
                            if len(chunk_b) <= rem:
                                slot["arguments"] += args_chunk
                                acc_tool_bytes[0] += len(chunk_b)
                            else:
                                slot["arguments"] += chunk_b[:rem].decode(
                                    "utf-8", errors="ignore"
                                )
                                acc_tool_bytes[0] = payload_byte_cap
                                stream_truncated[0] = True
                        else:
                            stream_truncated[0] = True
                        _write_anthropic_sse(
                            "content_block_delta",
                            {
                                "type": "content_block_delta",
                                "index": started_tool_blocks[tc_idx],
                                "delta": {
                                    "type": "input_json_delta",
                                    "partial_json": args_chunk,
                                },
                            },
                        )

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, full_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
                on_token=_on_token,
                abort_fn=lambda: disconnected[0],
            )
            res_obj: dict[str, Any] = (
                {
                    "content": str(full_text or ""),
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
                if ok
                else {
                    "error": str(
                        full_text or "Local inference backend returned an error."
                    ),
                    "status": 502,
                }
            )
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                top_k=top_k,
                stop=stop,
                tools=tools,
                tool_choice=tool_choice,
                stream=True,
                include_usage=True,
                on_delta=_on_delta,
                abort_fn=lambda: disconnected[0],
            )

        err_msg = ""
        stop_reason = "end_turn"
        if ok:
            full_text = str(res_obj.get("content") or "")
            tool_calls = res_obj.get("tool_calls") or []
            if emitted_chars[0] == 0 and full_text:
                _on_token(full_text)
            if not emitted_tool_calls[0] and tool_calls:
                _on_delta(
                    {
                        "tool_calls": [
                            {"index": i, **tc} for i, tc in enumerate(tool_calls)
                        ]
                    }
                )
            stop_reason = _map_finish_reason_to_anthropic(
                str(res_obj.get("finish_reason") or "stop"),
                bool(emitted_tool_calls[0] or tool_calls),
            )
        else:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            if not disconnected[0]:
                _write_anthropic_sse(
                    "error",
                    {
                        "type": "error",
                        "error": {"type": "api_error", "message": err_msg},
                    },
                )

        backend_usage = res_obj.get("usage") if ok else None
        if isinstance(backend_usage, dict):
            final_input_tokens = int(
                backend_usage.get("prompt_tokens", est_input_tokens)
            )
            final_output_tokens = int(backend_usage.get("completion_tokens", 0))
        else:
            final_input_tokens = est_input_tokens
            final_output_tokens = (
                max(1, emitted_chars[0] // 4) if emitted_chars[0] > 0 else 0
            )
        final_total_tokens = final_input_tokens + final_output_tokens

        reconstructed_blocks: list[dict[str, Any]] = []
        acc_text = "".join(acc_content_parts)
        if acc_text:
            reconstructed_blocks.append({"type": "text", "text": acc_text})
        for tc_idx in sorted(acc_tool_calls.keys()):
            slot = acc_tool_calls[tc_idx]
            raw_a = slot.get("arguments", "")
            try:
                parsed_a = json.loads(raw_a) if raw_a.strip() else {}
                if not isinstance(parsed_a, dict):
                    parsed_a = {"value": parsed_a}
            except Exception:
                parsed_a = {"raw": raw_a} if raw_a else {}
            reconstructed_blocks.append(
                {
                    "type": "tool_use",
                    "id": slot.get("id", ""),
                    "name": slot.get("name", ""),
                    "input": parsed_a,
                }
            )

        if ok:
            stream_resp_payload: dict[str, Any] = {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": model_name,
                "content": reconstructed_blocks,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": final_input_tokens,
                    "output_tokens": final_output_tokens,
                },
            }
        else:
            stream_resp_payload = {
                "type": "error",
                "error": {"type": "api_error", "message": err_msg},
            }

        self._owner.record_log(
            method="POST",
            path="/v1/messages",
            model=model_name,
            stream=True,
            status=200 if ok else int(res_obj.get("status") or 502),
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=final_total_tokens,
            prompt_tokens=final_input_tokens,
            completion_tokens=final_output_tokens,
            total_tokens=final_total_tokens,
            finish_reason=stop_reason if ok else "",
            tool_call_count=len(acc_tool_calls),
            error=err_msg[:240] if err_msg else "",
            headers=self.headers,
            request_payload=request_body,
            response_payload=stream_resp_payload,
            response_truncated_hint=stream_truncated[0],
        )

        if not disconnected[0] and ok:
            if text_block_idx[0] is not None:
                _write_anthropic_sse(
                    "content_block_stop",
                    {"type": "content_block_stop", "index": text_block_idx[0]},
                )
                text_block_idx[0] = None
            for tc_idx in sorted(open_tool_blocks.keys()):
                _write_anthropic_sse(
                    "content_block_stop",
                    {"type": "content_block_stop", "index": open_tool_blocks[tc_idx]},
                )
            open_tool_blocks.clear()
            _write_anthropic_sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {
                        "stop_reason": stop_reason,
                        "stop_sequence": None,
                    },
                    "usage": {"output_tokens": final_output_tokens},
                },
            )
            _write_anthropic_sse("message_stop", {"type": "message_stop"})

    def _handle_responses(self, started: float, body: dict[str, Any]) -> None:
        model_name = str(body.get("model") or "").strip()
        if not model_name:
            msg = "Missing required parameter: 'model'."
            err_body = {
                "error": {
                    "message": msg,
                    "type": "invalid_request_error",
                    "param": "model",
                    "code": "missing_model",
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/responses",
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_openai_error(400, msg, param="model", code="missing_model")
            return

        prev_response_id: str | None = None
        prior_ollama_msgs: list[dict[str, Any]] | None = None
        prior_passthrough_msgs: list[dict[str, Any]] | None = None
        if (
            "previous_response_id" in body
            and body.get("previous_response_id") is not None
        ):
            raw_prev = body.get("previous_response_id")
            if not isinstance(raw_prev, str) or not raw_prev.strip():
                msg = "Invalid parameter: 'previous_response_id' must be a non-empty string."
                err_body = {
                    "error": {
                        "message": msg,
                        "type": "invalid_request_error",
                        "param": "previous_response_id",
                        "code": "invalid_previous_response_id",
                    }
                }
                self._owner.record_log(
                    method="POST",
                    path="/v1/responses",
                    model=model_name,
                    status=400,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                    request_payload=body,
                    response_payload=err_body,
                )
                self._send_openai_error(
                    400,
                    msg,
                    param="previous_response_id",
                    code="invalid_previous_response_id",
                )
                return
            prev_response_id = raw_prev.strip()
            stored_prev = self._owner.get_stored_response(prev_response_id)
            if stored_prev is None:
                msg = f"Previous response '{prev_response_id}' not found or expired."
                err_body = {
                    "error": {
                        "message": msg,
                        "type": "invalid_request_error",
                        "param": "previous_response_id",
                        "code": "response_not_found",
                    }
                }
                self._owner.record_log(
                    method="POST",
                    path="/v1/responses",
                    model=model_name,
                    status=404,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                    request_payload=body,
                    response_payload=err_body,
                )
                self._send_openai_error(
                    404,
                    msg,
                    param="previous_response_id",
                    code="response_not_found",
                )
                return
            prior_ollama_msgs = stored_prev.get("ollama_messages") or []
            prior_passthrough_msgs = stored_prev.get("passthrough_messages") or []

        instructions = body.get("instructions")
        try:
            ollama_messages, passthrough_messages = _prepare_responses_input(
                raw_input=body.get("input"),
                instructions=instructions,
                prior_ollama_msgs=prior_ollama_msgs,
                prior_passthrough_msgs=prior_passthrough_msgs,
            )
        except ValueError as exc:
            msg = str(exc)
            err_body = {
                "error": {
                    "message": msg,
                    "type": "invalid_request_error",
                    "param": "input",
                    "code": "invalid_input",
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/responses",
                model=model_name,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_body,
            )
            self._send_openai_error(400, msg, param="input", code="invalid_input")
            return

        max_tokens: int | None = None
        num_ctx = 4096
        if "max_output_tokens" in body and body.get("max_output_tokens") is not None:
            raw_mt = body.get("max_output_tokens")
            if isinstance(raw_mt, bool) or not isinstance(raw_mt, int) or raw_mt <= 0:
                msg = (
                    "Invalid parameter: 'max_output_tokens' must be a positive integer."
                )
                err_body = {
                    "error": {
                        "message": msg,
                        "type": "invalid_request_error",
                        "param": "max_output_tokens",
                        "code": "invalid_max_output_tokens",
                    }
                }
                self._owner.record_log(
                    method="POST",
                    path="/v1/responses",
                    model=model_name,
                    status=400,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                    request_payload=body,
                    response_payload=err_body,
                )
                self._send_openai_error(
                    400,
                    msg,
                    param="max_output_tokens",
                    code="invalid_max_output_tokens",
                )
                return
            req_max = max(1, min(32768, int(raw_mt)))
            max_tokens = req_max
            num_ctx = max(num_ctx, min(32768, req_max * 2))

        try:
            temperature = float(body.get("temperature", 0.7))
        except (TypeError, ValueError):
            temperature = 0.7
        temperature = max(0.0, min(2.0, temperature))

        top_p: float | None = None
        raw_top_p = body.get("top_p")
        if raw_top_p is not None:
            try:
                top_p = max(0.0, min(1.0, float(raw_top_p)))
            except (TypeError, ValueError):
                _log.debug("_handle_responses: ignoring invalid top_p")

        raw_reasoning = body.get("reasoning")
        raw_effort = (
            raw_reasoning.get("effort")
            if isinstance(raw_reasoning, dict)
            else body.get("reasoning_effort")
        )
        if isinstance(raw_effort, str) and raw_effort.strip().lower() == "none":
            reasoning_effort = "off"
        else:
            reasoning_effort = _sanitize_reasoning_effort(raw_effort, default="auto")

        tools = _translate_responses_tools(body.get("tools"))
        tool_choice = _translate_responses_tool_choice(body.get("tool_choice"))
        response_format = _translate_responses_text_format(body.get("text"))
        stream = bool(body.get("stream", False))
        store = bool(body.get("store", True))

        prompt_text = _format_openai_messages_to_prompt(ollama_messages)
        est_input_tokens = max(1, len(prompt_text) // 4)
        response_id = f"resp_{uuid.uuid4().hex[:24]}"
        created_at = int(time.time())

        if stream:
            self._handle_responses_streaming(
                started=started,
                response_id=response_id,
                created_at=created_at,
                model_name=model_name,
                prompt_text=prompt_text,
                est_input_tokens=est_input_tokens,
                temperature=temperature,
                num_ctx=num_ctx,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                max_tokens=max_tokens,
                top_p=top_p,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                previous_response_id=prev_response_id,
                instructions=instructions if isinstance(instructions, str) else None,
                store=store,
                request_body=body,
            )
            return

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, reply_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
            )
            if not ok:
                err_msg = str(
                    reply_text or "Local inference backend returned an error."
                )
                status_code = (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
                res_obj: dict[str, Any] = {"error": err_msg, "status": status_code}
            else:
                res_obj = {
                    "content": str(reply_text or ""),
                    "reasoning": "",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                stream=False,
                include_usage=False,
            )

        if not ok:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            status_code = int(
                res_obj.get("status")
                or (
                    404
                    if "not found" in err_msg.lower()
                    or "not installed" in err_msg.lower()
                    else 502
                )
            )
            err_type = "server_error" if status_code >= 500 else "invalid_request_error"
            err_code = "model_not_found" if status_code == 404 else "backend_error"
            err_payload = {
                "error": {
                    "message": err_msg,
                    "type": err_type,
                    "param": None,
                    "code": err_code,
                }
            }
            self._owner.record_log(
                method="POST",
                path="/v1/responses",
                model=model_name,
                stream=False,
                status=status_code,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                token_estimate=est_input_tokens,
                prompt_tokens=est_input_tokens,
                completion_tokens=0,
                total_tokens=est_input_tokens,
                error=err_msg[:240],
                headers=self.headers,
                request_payload=body,
                response_payload=err_payload,
            )
            self._send_openai_error(
                status_code,
                err_msg,
                err_type=err_type,
                code=err_code,
            )
            return

        reply_text = str(res_obj.get("content") or "")
        reasoning_text = str(
            res_obj.get("reasoning") or res_obj.get("reasoning_content") or ""
        )
        tool_calls = res_obj.get("tool_calls") or []
        finish_reason = str(
            res_obj.get("finish_reason") or ("tool_calls" if tool_calls else "stop")
        )
        resp_status = "incomplete" if finish_reason == "length" else "completed"

        output_items = _build_responses_output_items(
            reply_text=reply_text,
            reasoning_text=reasoning_text,
            tool_calls=tool_calls,
        )

        backend_usage = res_obj.get("usage")
        if isinstance(backend_usage, dict):
            input_tokens = int(backend_usage.get("prompt_tokens", est_input_tokens))
            output_tokens = int(backend_usage.get("completion_tokens", 0))
            total_tokens = int(
                backend_usage.get("total_tokens", input_tokens + output_tokens)
            )
        else:
            input_tokens = est_input_tokens
            output_tokens = (
                max(1, (len(reply_text) + len(reasoning_text)) // 4)
                if (reply_text or reasoning_text)
                else 0
            )
            total_tokens = input_tokens + output_tokens

        resp_payload: dict[str, Any] = {
            "id": response_id,
            "object": "response",
            "created_at": created_at,
            "status": resp_status,
            "model": model_name,
            "previous_response_id": prev_response_id,
            "instructions": instructions if isinstance(instructions, str) else None,
            "output": output_items,
            "output_text": reply_text,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
            },
            "store": store,
            "error": None,
            "incomplete_details": (
                {"reason": "max_output_tokens"} if resp_status == "incomplete" else None
            ),
        }

        if store:
            next_ollama, next_passthrough = _append_assistant_turn_to_history(
                ollama_messages, passthrough_messages, reply_text, tool_calls
            )
            self._owner.store_response(
                response_id=response_id,
                response_obj=resp_payload,
                ollama_messages=next_ollama,
                passthrough_messages=next_passthrough,
            )

        self._owner.record_log(
            method="POST",
            path="/v1/responses",
            model=model_name,
            stream=False,
            status=200,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            token_estimate=total_tokens,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=total_tokens,
            finish_reason=finish_reason,
            tool_call_count=len(tool_calls),
            headers=self.headers,
            request_payload=body,
            response_payload=resp_payload,
        )
        self._send_openai_json(resp_payload, status=200)

    def _handle_responses_streaming(
        self,
        started: float,
        response_id: str,
        created_at: int,
        model_name: str,
        prompt_text: str,
        est_input_tokens: int,
        temperature: float,
        num_ctx: int,
        ollama_messages: list[dict[str, Any]],
        passthrough_messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        top_p: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any | None = None,
        response_format: dict[str, Any] | None = None,
        reasoning_effort: str | None = None,
        previous_response_id: str | None = None,
        instructions: str | None = None,
        store: bool = True,
        request_body: dict[str, Any] | None = None,
    ) -> None:
        disconnected = [False]
        emitted_chars = [0]
        seq_counter = [0]
        payload_byte_cap = max(
            256,
            int(getattr(self._owner, "_payload_max_bytes", _OPENAI_PAYLOAD_MAX_BYTES)),
        )
        acc_content_parts: list[str] = []
        acc_content_bytes = [0]
        acc_reasoning_parts: list[str] = []
        acc_tool_calls: dict[int, dict[str, Any]] = {}
        stream_truncated = [False]

        output_index_counter = [0]
        reasoning_item_id: list[str | None] = [None]
        reasoning_output_index: list[int | None] = [None]
        reasoning_closed = [False]
        message_item_id: list[str | None] = [None]
        message_output_index: list[int | None] = [None]
        message_closed = [False]
        open_tool_items: dict[int, dict[str, Any]] = {}

        def _base_response_skeleton(
            status: str,
            output: list[dict[str, Any]],
            usage: dict[str, int] | None = None,
            output_text: str = "",
            error_obj: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "id": response_id,
                "object": "response",
                "created_at": created_at,
                "status": status,
                "model": model_name,
                "previous_response_id": previous_response_id,
                "instructions": instructions,
                "output": output,
                "output_text": output_text,
                "usage": usage,
                "store": store,
                "error": error_obj,
                "incomplete_details": (
                    {"reason": "max_output_tokens"} if status == "incomplete" else None
                ),
            }

        def _write_responses_sse(event_name: str, payload: dict[str, Any]) -> None:
            if disconnected[0]:
                return
            try:
                out_payload = dict(payload)
                out_payload["sequence_number"] = seq_counter[0]
                seq_counter[0] += 1
                frame = (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(out_payload, ensure_ascii=False)}\n\n"
                ).encode()
                self.wfile.write(frame)
                self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                disconnected[0] = True

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            disconnected[0] = True
            return

        _write_responses_sse(
            "response.created",
            {
                "type": "response.created",
                "response": _base_response_skeleton("in_progress", []),
            },
        )
        _write_responses_sse(
            "response.in_progress",
            {
                "type": "response.in_progress",
                "response": _base_response_skeleton("in_progress", []),
            },
        )

        def _close_reasoning_item() -> None:
            if reasoning_item_id[0] is None or reasoning_closed[0]:
                return
            reasoning_closed[0] = True
            full_r = "".join(acc_reasoning_parts)
            r_idx = reasoning_output_index[0] or 0
            r_item = {
                "id": reasoning_item_id[0],
                "type": "reasoning",
                "status": "completed",
                "summary": [{"type": "summary_text", "text": full_r}],
            }
            _write_responses_sse(
                "response.reasoning_summary_text.done",
                {
                    "type": "response.reasoning_summary_text.done",
                    "item_id": reasoning_item_id[0],
                    "output_index": r_idx,
                    "summary_index": 0,
                    "text": full_r,
                },
            )
            _write_responses_sse(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": r_idx,
                    "item": r_item,
                },
            )

        def _close_message_item() -> None:
            if message_item_id[0] is None or message_closed[0]:
                return
            message_closed[0] = True
            full_txt = "".join(acc_content_parts)
            m_idx = message_output_index[0] or 0
            part_obj = {
                "type": "output_text",
                "text": full_txt,
                "annotations": [],
            }
            _write_responses_sse(
                "response.output_text.done",
                {
                    "type": "response.output_text.done",
                    "item_id": message_item_id[0],
                    "output_index": m_idx,
                    "content_index": 0,
                    "text": full_txt,
                },
            )
            _write_responses_sse(
                "response.content_part.done",
                {
                    "type": "response.content_part.done",
                    "item_id": message_item_id[0],
                    "output_index": m_idx,
                    "content_index": 0,
                    "part": part_obj,
                },
            )
            _write_responses_sse(
                "response.output_item.done",
                {
                    "type": "response.output_item.done",
                    "output_index": m_idx,
                    "item": {
                        "id": message_item_id[0],
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [part_obj],
                    },
                },
            )

        def _on_reasoning(tok: str) -> None:
            if not tok or disconnected[0]:
                return
            emitted_chars[0] += len(tok)
            acc_reasoning_parts.append(tok)
            if reasoning_item_id[0] is None:
                r_id = f"rs_{uuid.uuid4().hex[:24]}"
                r_idx = output_index_counter[0]
                output_index_counter[0] += 1
                reasoning_item_id[0] = r_id
                reasoning_output_index[0] = r_idx
                _write_responses_sse(
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": r_idx,
                        "item": {
                            "id": r_id,
                            "type": "reasoning",
                            "status": "in_progress",
                            "summary": [],
                        },
                    },
                )
            _write_responses_sse(
                "response.reasoning_summary_text.delta",
                {
                    "type": "response.reasoning_summary_text.delta",
                    "item_id": reasoning_item_id[0],
                    "output_index": reasoning_output_index[0] or 0,
                    "summary_index": 0,
                    "delta": tok,
                },
            )

        def _on_token(tok: str) -> None:
            if not tok or disconnected[0]:
                return
            _close_reasoning_item()
            emitted_chars[0] += len(tok)
            if acc_content_bytes[0] < payload_byte_cap:
                tok_bytes = tok.encode("utf-8", errors="ignore")
                remaining = payload_byte_cap - acc_content_bytes[0]
                if len(tok_bytes) <= remaining:
                    acc_content_parts.append(tok)
                    acc_content_bytes[0] += len(tok_bytes)
                else:
                    acc_content_parts.append(
                        tok_bytes[:remaining].decode("utf-8", errors="ignore")
                    )
                    acc_content_bytes[0] = payload_byte_cap
                    stream_truncated[0] = True
            else:
                stream_truncated[0] = True

            if message_item_id[0] is None:
                m_id = f"msg_{uuid.uuid4().hex[:24]}"
                m_idx = output_index_counter[0]
                output_index_counter[0] += 1
                message_item_id[0] = m_id
                message_output_index[0] = m_idx
                _write_responses_sse(
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": m_idx,
                        "item": {
                            "id": m_id,
                            "type": "message",
                            "status": "in_progress",
                            "role": "assistant",
                            "content": [],
                        },
                    },
                )
                _write_responses_sse(
                    "response.content_part.added",
                    {
                        "type": "response.content_part.added",
                        "item_id": m_id,
                        "output_index": m_idx,
                        "content_index": 0,
                        "part": {
                            "type": "output_text",
                            "text": "",
                            "annotations": [],
                        },
                    },
                )
            _write_responses_sse(
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": message_item_id[0],
                    "output_index": message_output_index[0] or 0,
                    "content_index": 0,
                    "delta": tok,
                },
            )

        def _on_delta(delta_obj: dict[str, Any]) -> None:
            if disconnected[0] or not isinstance(delta_obj, dict):
                return
            r_tok = delta_obj.get("reasoning") or delta_obj.get("reasoning_content")
            if isinstance(r_tok, str) and r_tok:
                _on_reasoning(r_tok)
            tok = delta_obj.get("content")
            if isinstance(tok, str) and tok:
                _on_token(tok)
            tc_deltas = delta_obj.get("tool_calls")
            if isinstance(tc_deltas, list) and tc_deltas:
                _close_reasoning_item()
                _close_message_item()
                for pos, tc_delta in enumerate(tc_deltas):
                    if not isinstance(tc_delta, dict):
                        continue
                    raw_idx = tc_delta.get("index", pos)
                    try:
                        tc_idx = int(raw_idx)
                    except (TypeError, ValueError):
                        tc_idx = pos
                    slot = acc_tool_calls.get(tc_idx)
                    if slot is None:
                        call_id = (
                            str(tc_delta.get("id") or "").strip()
                            or f"call_{uuid.uuid4().hex[:24]}"
                        )
                        fc_id = f"fc_{uuid.uuid4().hex[:24]}"
                        out_idx = output_index_counter[0]
                        output_index_counter[0] += 1
                        raw_fn_delta = tc_delta.get("function")
                        fn_delta: dict[str, Any] = (
                            raw_fn_delta if isinstance(raw_fn_delta, dict) else {}
                        )
                        fn_name = str(fn_delta.get("name") or "")
                        slot = {
                            "item_id": fc_id,
                            "output_index": out_idx,
                            "call_id": call_id,
                            "name": fn_name,
                            "arguments": "",
                        }
                        acc_tool_calls[tc_idx] = slot
                        open_tool_items[tc_idx] = slot
                        _write_responses_sse(
                            "response.output_item.added",
                            {
                                "type": "response.output_item.added",
                                "output_index": out_idx,
                                "item": {
                                    "id": fc_id,
                                    "type": "function_call",
                                    "status": "in_progress",
                                    "call_id": call_id,
                                    "name": fn_name,
                                    "arguments": "",
                                },
                            },
                        )
                    else:
                        if isinstance(tc_delta.get("id"), str) and tc_delta["id"]:
                            slot["call_id"] = tc_delta["id"]
                    raw_fn_chunk = tc_delta.get("function")
                    if isinstance(raw_fn_chunk, dict):
                        if (
                            isinstance(raw_fn_chunk.get("name"), str)
                            and raw_fn_chunk["name"]
                        ):
                            slot["name"] = raw_fn_chunk["name"]
                        arg_part = raw_fn_chunk.get("arguments")
                        if isinstance(arg_part, dict):
                            arg_part = json.dumps(arg_part, ensure_ascii=False)
                        if isinstance(arg_part, str) and arg_part:
                            slot["arguments"] += arg_part
                            emitted_chars[0] += len(arg_part)
                            _write_responses_sse(
                                "response.function_call_arguments.delta",
                                {
                                    "type": "response.function_call_arguments.delta",
                                    "item_id": slot["item_id"],
                                    "output_index": slot["output_index"],
                                    "delta": arg_part,
                                },
                            )

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, reply_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
            )
            if ok:
                _on_token(str(reply_text or ""))
                res_obj: dict[str, Any] = {
                    "content": str(reply_text or ""),
                    "reasoning": "",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": None,
                }
            else:
                res_obj = {
                    "error": str(
                        reply_text or "Local inference backend returned an error."
                    ),
                    "status": 502,
                }
        else:
            ok, res_obj = _execute_local_ollama_chat(
                model_name=model_name,
                ollama_messages=ollama_messages,
                passthrough_messages=passthrough_messages,
                temperature=temperature,
                num_ctx=num_ctx,
                max_tokens=max_tokens,
                top_p=top_p,
                tools=tools,
                tool_choice=tool_choice,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
                stream=True,
                include_usage=True,
                on_delta=_on_delta,
                abort_fn=lambda: disconnected[0],
            )

        err_msg = ""
        finish_reason = "stop"
        if not ok:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
        else:
            finish_reason = str(
                res_obj.get("finish_reason")
                or ("tool_calls" if acc_tool_calls else "stop")
            )

        backend_usage = res_obj.get("usage") if ok else None
        if isinstance(backend_usage, dict):
            final_input_tokens = int(
                backend_usage.get("prompt_tokens", est_input_tokens)
            )
            final_output_tokens = int(backend_usage.get("completion_tokens", 0))
            final_total_tokens = int(
                backend_usage.get(
                    "total_tokens", final_input_tokens + final_output_tokens
                )
            )
        else:
            final_input_tokens = est_input_tokens
            final_output_tokens = (
                max(1, emitted_chars[0] // 4) if emitted_chars[0] > 0 else 0
            )
            final_total_tokens = final_input_tokens + final_output_tokens

        usage_obj = {
            "input_tokens": final_input_tokens,
            "output_tokens": final_output_tokens,
            "total_tokens": final_total_tokens,
        }

        acc_text = "".join(acc_content_parts)
        acc_reasoning = "".join(acc_reasoning_parts)
        reconstructed_output: list[dict[str, Any]] = []
        history_tool_calls: list[dict[str, Any]] = []

        if ok:
            if not disconnected[0]:
                _close_reasoning_item()
                _close_message_item()
                for tc_idx in sorted(open_tool_items.keys()):
                    slot = open_tool_items[tc_idx]
                    _write_responses_sse(
                        "response.function_call_arguments.done",
                        {
                            "type": "response.function_call_arguments.done",
                            "item_id": slot["item_id"],
                            "output_index": slot["output_index"],
                            "arguments": slot["arguments"],
                        },
                    )
                    _write_responses_sse(
                        "response.output_item.done",
                        {
                            "type": "response.output_item.done",
                            "output_index": slot["output_index"],
                            "item": {
                                "id": slot["item_id"],
                                "type": "function_call",
                                "status": "completed",
                                "call_id": slot["call_id"],
                                "name": slot["name"],
                                "arguments": slot["arguments"],
                            },
                        },
                    )
                open_tool_items.clear()

            if reasoning_item_id[0] is not None:
                reconstructed_output.append(
                    {
                        "id": reasoning_item_id[0],
                        "type": "reasoning",
                        "status": "completed",
                        "summary": [{"type": "summary_text", "text": acc_reasoning}],
                    }
                )
            if message_item_id[0] is not None:
                reconstructed_output.append(
                    {
                        "id": message_item_id[0],
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {
                                "type": "output_text",
                                "text": acc_text,
                                "annotations": [],
                            }
                        ],
                    }
                )
            for tc_idx in sorted(acc_tool_calls.keys()):
                slot = acc_tool_calls[tc_idx]
                reconstructed_output.append(
                    {
                        "id": slot["item_id"],
                        "type": "function_call",
                        "status": "completed",
                        "call_id": slot["call_id"],
                        "name": slot["name"],
                        "arguments": slot["arguments"],
                    }
                )
                history_tool_calls.append(
                    {
                        "id": slot["call_id"],
                        "type": "function",
                        "function": {
                            "name": slot["name"],
                            "arguments": slot["arguments"],
                        },
                    }
                )

            final_status = "incomplete" if finish_reason == "length" else "completed"
            final_resp_payload = _base_response_skeleton(
                status=final_status,
                output=reconstructed_output,
                usage=usage_obj,
                output_text=acc_text,
            )

            if store:
                next_ollama, next_passthrough = _append_assistant_turn_to_history(
                    ollama_messages,
                    passthrough_messages,
                    acc_text,
                    history_tool_calls,
                )
                self._owner.store_response(
                    response_id=response_id,
                    response_obj=final_resp_payload,
                    ollama_messages=next_ollama,
                    passthrough_messages=next_passthrough,
                )

            self._owner.record_log(
                method="POST",
                path="/v1/responses",
                model=model_name,
                stream=True,
                status=200,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                token_estimate=final_total_tokens,
                prompt_tokens=final_input_tokens,
                completion_tokens=final_output_tokens,
                total_tokens=final_total_tokens,
                finish_reason=finish_reason,
                tool_call_count=len(acc_tool_calls),
                headers=self.headers,
                request_payload=request_body,
                response_payload=final_resp_payload,
                response_truncated_hint=stream_truncated[0],
            )

            if not disconnected[0]:
                _write_responses_sse(
                    "response.completed",
                    {
                        "type": "response.completed",
                        "response": final_resp_payload,
                    },
                )
        else:
            err_obj = {"code": "backend_error", "message": err_msg}
            failed_resp = _base_response_skeleton(
                status="failed",
                output=reconstructed_output,
                usage=usage_obj,
                output_text=acc_text,
                error_obj=err_obj,
            )
            self._owner.record_log(
                method="POST",
                path="/v1/responses",
                model=model_name,
                stream=True,
                status=int(res_obj.get("status") or 502),
                latency_ms=(time.perf_counter() - started) * 1000.0,
                token_estimate=final_total_tokens,
                prompt_tokens=final_input_tokens,
                completion_tokens=final_output_tokens,
                total_tokens=final_total_tokens,
                error=err_msg[:240],
                headers=self.headers,
                request_payload=request_body,
                response_payload=failed_resp,
                response_truncated_hint=stream_truncated[0],
            )
            if not disconnected[0]:
                _write_responses_sse(
                    "response.failed",
                    {
                        "type": "response.failed",
                        "response": failed_resp,
                    },
                )


class OpenAILocalServer:
    """Lifecycle-managed loopback OpenAI-compatible HTTP server (127.0.0.1)."""

    def __init__(
        self,
        config_path: Path | None = None,
        payload_cache_max: int = _OPENAI_PAYLOAD_CACHE_MAX,
        payload_max_bytes: int = _OPENAI_PAYLOAD_MAX_BYTES,
        responses_store_max: int = _OPENAI_RESPONSES_STORE_MAX,
        responses_store_max_bytes: int = _OPENAI_RESPONSES_STORE_MAX_BYTES,
        responses_store_ttl: float = _OPENAI_RESPONSES_STORE_TTL_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._logs_lock = threading.Lock()
        self._responses_lock = threading.Lock()
        self._config_path = config_path or (
            Path.home() / ".pai" / "local_server_config.json"
        )
        self._logs: deque = deque(maxlen=_OPENAI_LOG_BUFFER_MAX)
        self._payloads: OrderedDict[int, dict[str, Any]] = OrderedDict()
        self._payload_cache_max: int = max(1, int(payload_cache_max))
        self._payload_max_bytes: int = max(256, int(payload_max_bytes))
        self._responses_store: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._responses_store_max: int = max(1, int(responses_store_max))
        self._responses_store_max_bytes: int = max(1024, int(responses_store_max_bytes))
        self._responses_store_ttl: float = max(0.05, float(responses_store_ttl))
        self._responses_store_bytes: int = 0
        self._log_seq: int = 0
        self._cleared_at_seq: int = 0
        self._httpd: _LoopbackOpenAIHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._bound_port: int | None = None
        self._last_error: str = ""
        self._suggested_port: int | None = None

        self.host: str = HOST  # Strictly 127.0.0.1 (Threat T21)
        self.port: int = _OPENAI_DEFAULT_PORT
        self.require_auth: bool = True
        self.api_key: str = _generate_local_openai_api_key()
        self.cors_enabled: bool = False
        self.cors_allowed_origins: list[str] = []
        self.auto_start: bool = False
        self._load_config()

    def _load_config(self) -> None:
        try:
            if self._config_path.is_file():
                raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    p = int(raw.get("port", _OPENAI_DEFAULT_PORT))
                    if 1024 <= p <= 65535:
                        self.port = p
                    self.require_auth = bool(raw.get("require_auth", True))
                    key = str(raw.get("api_key") or "").strip()
                    if key:
                        self.api_key = key
                    self.cors_enabled = bool(raw.get("cors_enabled", False))
                    raw_origins = raw.get("cors_allowed_origins")
                    if isinstance(raw_origins, list):
                        self.cors_allowed_origins = [
                            str(o).strip()
                            for o in raw_origins
                            if isinstance(o, str) and _parse_http_origin(o) is not None
                        ]
                    self.auto_start = bool(raw.get("auto_start", False))
        except Exception:
            _log.debug(
                "OpenAILocalServer._load_config fallback to defaults", exc_info=True
            )

    def _save_config(self) -> None:
        try:
            payload = {
                "port": self.port,
                "require_auth": self.require_auth,
                "api_key": self.api_key,
                "cors_enabled": self.cors_enabled,
                "cors_allowed_origins": list(self.cors_allowed_origins),
                "auto_start": self.auto_start,
            }
            _atomic_io_mod.atomic_write_json(
                self._config_path,
                payload,
                indent=2,
                ensure_ascii=True,
                mode=0o600,
            )
        except Exception:
            _log.warning("OpenAILocalServer._save_config failed", exc_info=True)

    @property
    def is_running(self) -> bool:
        return (
            self._httpd is not None
            and self._thread is not None
            and self._thread.is_alive()
        )

    def list_openai_models(self) -> dict[str, Any]:
        """Return OpenAI /v1/models payload from Ollama + installed GGUF sidecar models."""
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        now_ts = int(time.time())

        try:
            installed_local, _ = get_all_installed_local_models()
        except Exception:
            installed_local = []

        for m in installed_local:
            if not isinstance(m, dict):
                continue
            if m.get("model_type") == "image" or m.get("runtime") == "sd.cpp":
                continue
            name = str(m.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            items.append(
                {
                    "id": name,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "hugur-local",
                }
            )

        try:
            gguf_models = _get_active_sidecar_manager().list_installed_gguf_models()
        except Exception:
            gguf_models = []

        for gm in gguf_models:
            if not isinstance(gm, dict):
                continue
            name = str(gm.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            items.append(
                {
                    "id": name,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "hugur-llama-cpp",
                }
            )

        return {"object": "list", "data": items}

    def _evict_expired_responses_locked(self, now: float) -> None:
        """Evict expired entries from the in-memory Responses store (caller holds _responses_lock)."""
        expired_ids = [
            rid
            for rid, rec in self._responses_store.items()
            if rec.get("expires_at", 0.0) <= now
        ]
        for rid in expired_ids:
            removed = self._responses_store.pop(rid, None)
            if removed is not None:
                self._responses_store_bytes = max(
                    0, self._responses_store_bytes - int(removed.get("size_bytes", 0))
                )

    def store_response(
        self,
        response_id: str,
        response_obj: dict[str, Any],
        ollama_messages: list[dict[str, Any]],
        passthrough_messages: list[dict[str, Any]],
    ) -> bool:
        """Store a Responses API turn strictly in memory with LRU, entry-count, byte-cap, and TTL bounds."""
        rid = str(response_id or "").strip()
        if not rid:
            return False
        record_payload: dict[str, Any] = {
            "response": copy.deepcopy(response_obj),
            "ollama_messages": copy.deepcopy(ollama_messages),
            "passthrough_messages": copy.deepcopy(passthrough_messages),
        }
        try:
            entry_bytes = len(
                json.dumps(record_payload, ensure_ascii=False).encode("utf-8")
            )
        except (TypeError, ValueError):
            return False
        if entry_bytes > self._responses_store_max_bytes:
            return False

        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            existing = self._responses_store.pop(rid, None)
            if existing is not None:
                self._responses_store_bytes = max(
                    0, self._responses_store_bytes - int(existing.get("size_bytes", 0))
                )
            while self._responses_store and (
                len(self._responses_store) >= self._responses_store_max
                or self._responses_store_bytes + entry_bytes
                > self._responses_store_max_bytes
            ):
                _evicted_id, evicted_rec = self._responses_store.popitem(last=False)
                self._responses_store_bytes = max(
                    0,
                    self._responses_store_bytes - int(evicted_rec.get("size_bytes", 0)),
                )
            record_payload["expires_at"] = now + self._responses_store_ttl
            record_payload["size_bytes"] = entry_bytes
            self._responses_store[rid] = record_payload
            self._responses_store.move_to_end(rid)
            self._responses_store_bytes += entry_bytes
            return True

    def get_stored_response(self, response_id: str) -> dict[str, Any] | None:
        """Retrieve a non-expired response record by ID, touching LRU order."""
        rid = str(response_id or "").strip()
        if not rid:
            return None
        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            rec = self._responses_store.get(rid)
            if rec is None:
                return None
            self._responses_store.move_to_end(rid)
            return {
                "response": copy.deepcopy(rec["response"]),
                "ollama_messages": copy.deepcopy(rec["ollama_messages"]),
                "passthrough_messages": copy.deepcopy(rec["passthrough_messages"]),
            }

    def delete_stored_response(self, response_id: str) -> bool:
        """Delete a stored response record by ID, returning True if it existed."""
        rid = str(response_id or "").strip()
        if not rid:
            return False
        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            removed = self._responses_store.pop(rid, None)
            if removed is None:
                return False
            self._responses_store_bytes = max(
                0, self._responses_store_bytes - int(removed.get("size_bytes", 0))
            )
            return True

    def record_log(
        self,
        method: str,
        path: str,
        status: int,
        latency_ms: float,
        model: str = "",
        stream: bool = False,
        token_estimate: int = 0,
        error: str = "",
        headers: Any = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int | None = None,
        finish_reason: str = "",
        tool_call_count: int = 0,
        request_payload: Any = None,
        response_payload: Any = None,
        response_truncated_hint: bool = False,
    ) -> dict[str, Any]:
        p_tokens = max(0, int(prompt_tokens or 0))
        c_tokens = max(0, int(completion_tokens or 0))
        if total_tokens is not None:
            t_tokens = max(0, int(total_tokens))
        elif p_tokens > 0 or c_tokens > 0:
            t_tokens = p_tokens + c_tokens
        else:
            t_tokens = max(0, int(token_estimate or 0))
        est_tokens = max(0, int(token_estimate or t_tokens))

        has_payload = request_payload is not None or response_payload is not None
        payload_record: dict[str, Any] | None = None
        if has_payload:
            req_val, req_trunc, req_bytes = _sanitize_and_bound_openai_payload(
                request_payload, max_bytes=self._payload_max_bytes
            )
            resp_val, resp_trunc, resp_bytes = _sanitize_and_bound_openai_payload(
                response_payload,
                max_bytes=self._payload_max_bytes,
                force_truncated=response_truncated_hint,
            )
            payload_record = {
                "request_payload": req_val,
                "response_payload": resp_val,
                "request_truncated": req_trunc,
                "response_truncated": resp_trunc,
                "request_bytes": req_bytes,
                "response_bytes": resp_bytes,
            }

        with self._logs_lock:
            self._log_seq += 1
            entry_id = self._log_seq
            entry = {
                "id": entry_id,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "time_display": time.strftime("%H:%M:%S"),
                "method": method,
                "path": path,
                "model": model or "",
                "stream": bool(stream),
                "status": int(status),
                "status_text": _OPENAI_HTTP_STATUS_TEXT.get(int(status), str(status)),
                "latency_ms": round(max(0.0, float(latency_ms)), 1),
                "token_estimate": est_tokens,
                "prompt_tokens": p_tokens,
                "completion_tokens": c_tokens,
                "total_tokens": t_tokens,
                "finish_reason": str(finish_reason or ""),
                "tool_call_count": max(0, int(tool_call_count or 0)),
                "has_payload": has_payload,
                "error": _scrub_openai_secrets_in_text(error or ""),
                "headers": _redact_openai_request_headers(headers),
            }
            self._logs.append(entry)
            if payload_record is not None:
                self._payloads[entry_id] = payload_record
                self._payloads.move_to_end(entry_id)
                while len(self._payloads) > self._payload_cache_max:
                    self._payloads.popitem(last=False)
            return entry

    def get_log_detail(self, log_id: int) -> dict[str, Any] | None:
        """Return full metadata, redacted headers, and cached payloads for a single log ID."""
        target_id = int(log_id)
        with self._logs_lock:
            entry = next((e for e in self._logs if e["id"] == target_id), None)
            if entry is None:
                return None
            detail = dict(entry)
            cached = self._payloads.get(target_id)
            if cached is not None:
                self._payloads.move_to_end(target_id)
                detail["payload_evicted"] = False
                detail["request_payload"] = cached["request_payload"]
                detail["response_payload"] = cached["response_payload"]
                detail["request_truncated"] = cached["request_truncated"]
                detail["response_truncated"] = cached["response_truncated"]
                detail["request_bytes"] = cached["request_bytes"]
                detail["response_bytes"] = cached["response_bytes"]
            else:
                detail["payload_evicted"] = bool(entry.get("has_payload", False))
                detail["request_payload"] = None
                detail["response_payload"] = None
                detail["request_truncated"] = False
                detail["response_truncated"] = False
                detail["request_bytes"] = 0
                detail["response_bytes"] = 0
            return detail

    def get_logs(
        self,
        status_filter: str = "all",
        limit: int = 200,
        after_id: int | None = None,
        include_headers: bool = True,
    ) -> dict[str, Any]:
        with self._logs_lock:
            latest_id = self._log_seq
            total = len(self._logs)
            if after_id is not None and after_id == latest_id:
                return {
                    "success": True,
                    "total": total,
                    "count": 0,
                    "latest_id": latest_id,
                    "reset": False,
                    "logs": [],
                }
            cleared_at_seq = self._cleared_at_seq
            all_entries = list(self._logs)
        reset = after_id is not None and (
            after_id > latest_id or (cleared_at_seq > 0 and after_id <= cleared_at_seq)
        )
        effective_after_id = None if reset else after_id
        max_items = max(0, int(limit))
        filtered: list[dict[str, Any]] = []
        if max_items > 0:
            # Newest first for live log table
            for entry in reversed(all_entries):
                if effective_after_id is not None and entry["id"] <= effective_after_id:
                    break
                if status_filter == "2xx":
                    if not (200 <= entry["status"] < 300):
                        continue
                elif status_filter in ("err", "error", "4xx", "5xx", "4xx/5xx"):
                    if entry["status"] < 400:
                        continue
                filtered.append(entry)
                if len(filtered) >= max_items:
                    break
        if not include_headers:
            filtered = [
                {k: v for k, v in entry.items() if k != "headers"} for entry in filtered
            ]
        return {
            "success": True,
            "total": total,
            "count": len(filtered),
            "latest_id": latest_id,
            "reset": reset,
            "logs": filtered,
        }

    def clear_logs(self) -> dict[str, Any]:
        with self._logs_lock:
            self._logs.clear()
            self._payloads.clear()
            self._cleared_at_seq = self._log_seq
        return {"success": True, "total": 0}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            running = self.is_running
            active_port = (
                self._bound_port if running and self._bound_port else self.port
            )
            return {
                "success": True,
                "running": running,
                "host": self.host,
                "port": active_port,
                "configured_port": self.port,
                "base_url": f"http://{self.host}:{active_port}/v1",
                "require_auth": self.require_auth,
                "api_key": self.api_key,
                "api_key_masked": _mask_local_openai_api_key(self.api_key),
                "cors_enabled": self.cors_enabled,
                "auto_start": self.auto_start,
                "last_error": self._last_error,
                "suggested_port": self._suggested_port,
                "log_count": len(self._logs),
            }

    @staticmethod
    def _stop_listener(
        httpd: _LoopbackOpenAIHTTPServer | None,
        thread: threading.Thread | None,
    ) -> None:
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                _log.debug(
                    "OpenAILocalServer._stop_listener: httpd.shutdown failed",
                    exc_info=True,
                )
            try:
                httpd.server_close()
            except Exception:
                _log.debug(
                    "OpenAILocalServer._stop_listener: httpd.server_close failed",
                    exc_info=True,
                )
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=2.0)

    def _apply_staged_config(self, staged_config: dict[str, Any]) -> None:
        if "require_auth" in staged_config:
            self.require_auth = bool(staged_config["require_auth"])
        if "cors_enabled" in staged_config:
            self.cors_enabled = bool(staged_config["cors_enabled"])
        if "cors_allowed_origins" in staged_config:
            self.cors_allowed_origins = list(staged_config["cors_allowed_origins"])
        if "auto_start" in staged_config:
            self.auto_start = bool(staged_config["auto_start"])
        if "api_key" in staged_config:
            self.api_key = str(staged_config["api_key"])

    def _unlocked_start(
        self,
        target_port: int,
        staged_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bind target_port before stopping any active listener (caller holds self._lock)."""
        if self.is_running and self._bound_port == target_port:
            if staged_config is not None:
                self._apply_staged_config(staged_config)
                self._save_config()
            self._last_error = ""
            self._suggested_port = None
            return self._unlocked_status()

        try:
            new_httpd = _LoopbackOpenAIHTTPServer(
                (self.host, target_port), OpenAILocalHandler, self
            )
        except OSError as exc:
            is_conflict = (
                exc.errno in (errno.EADDRINUSE, 10048, 10013)
                or getattr(exc, "winerror", None) in (10048, 10013)
                or "address already in use" in str(exc).lower()
            )
            alt_port = _find_free_loopback_port(target_port) if is_conflict else None
            err_msg = (
                f"Port {target_port} is already in use on {self.host}. Switch to port {alt_port}?"
                if is_conflict and alt_port
                else f"Failed to bind {self.host}:{target_port}: {exc}"
            )
            self._last_error = err_msg
            self._suggested_port = alt_port
            status = self._unlocked_status()
            status.update(
                {
                    "success": False,
                    "port_conflict": is_conflict,
                    "suggested_port": alt_port,
                    "error": err_msg,
                }
            )
            return status

        old_httpd = self._httpd
        old_thread = self._thread

        if staged_config is not None:
            self._apply_staged_config(staged_config)
        self.port = target_port
        self._bound_port = int(new_httpd.server_address[1])
        self._httpd = new_httpd
        self._last_error = ""
        self._suggested_port = None
        new_thread = threading.Thread(
            target=new_httpd.serve_forever,
            name=f"hugur-openai-loopback-{self._bound_port}",
            daemon=True,
        )
        self._thread = new_thread
        new_thread.start()
        self._save_config()

        # Close the superseded listener cleanly after swapping references
        self._stop_listener(old_httpd, old_thread)
        return self._unlocked_status()

    def start(self, port: Any | None = None) -> dict[str, Any]:
        with self._lock:
            target_port = self.port
            if port is not None and str(port).strip() != "":
                try:
                    parsed = int(port)
                    if not (1024 <= parsed <= 65535):
                        return {
                            "success": False,
                            "running": self.is_running,
                            "error": "Port must be between 1024 and 65535.",
                        }
                    target_port = parsed
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "running": self.is_running,
                        "error": "Port must be a valid integer.",
                    }

            return self._unlocked_start(target_port)

    def _unlocked_stop(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        self._bound_port = None
        self._stop_listener(httpd, thread)

    def _unlocked_status(self) -> dict[str, Any]:
        running = self.is_running
        active_port = self._bound_port if running and self._bound_port else self.port
        return {
            "success": True,
            "running": running,
            "host": self.host,
            "port": active_port,
            "configured_port": self.port,
            "base_url": f"http://{self.host}:{active_port}/v1",
            "require_auth": self.require_auth,
            "api_key": self.api_key,
            "api_key_masked": _mask_local_openai_api_key(self.api_key),
            "cors_enabled": self.cors_enabled,
            "auto_start": self.auto_start,
            "last_error": self._last_error,
            "suggested_port": self._suggested_port,
            "log_count": len(self._logs),
        }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._unlocked_stop()
            self._last_error = ""
            self._suggested_port = None
            return self._unlocked_status()

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            was_running = self.is_running
            new_port = self.port
            port_changed = False
            if (
                "port" in updates
                and updates["port"] is not None
                and str(updates["port"]).strip() != ""
            ):
                try:
                    parsed = int(updates["port"])
                    if not (1024 <= parsed <= 65535):
                        return {
                            "success": False,
                            "running": was_running,
                            "error": "Port must be between 1024 and 65535.",
                        }
                    if parsed != self.port:
                        new_port = parsed
                        port_changed = True
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "running": was_running,
                        "error": "Port must be a valid integer.",
                    }

            staged_config: dict[str, Any] = {}
            if "require_auth" in updates:
                staged_config["require_auth"] = bool(updates["require_auth"])
            if "cors_enabled" in updates:
                staged_config["cors_enabled"] = bool(updates["cors_enabled"])
            if "cors_allowed_origins" in updates and isinstance(
                updates["cors_allowed_origins"], list
            ):
                staged_config["cors_allowed_origins"] = [
                    str(o).strip()
                    for o in updates["cors_allowed_origins"]
                    if isinstance(o, str) and _parse_http_origin(o) is not None
                ]
            if "auto_start" in updates:
                staged_config["auto_start"] = bool(updates["auto_start"])
            if updates.get("rotate_key"):
                staged_config["api_key"] = _generate_local_openai_api_key()

            if was_running and port_changed:
                # Bind-before-swap under the same lock; commit staged fields only on bind success
                return self._unlocked_start(new_port, staged_config=staged_config)

            self._apply_staged_config(staged_config)
            if port_changed:
                self.port = new_port
                self._last_error = ""
                self._suggested_port = None
            self._save_config()
            return self._unlocked_status()


_openai_local_server = _LazySingletonProxy(lambda: OpenAILocalServer())
