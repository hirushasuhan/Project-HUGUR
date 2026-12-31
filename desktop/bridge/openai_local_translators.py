# ruff: noqa: E402
"""Payload sanitizers, loopback origin checks, and Anthropic/Responses protocol translators."""

from __future__ import annotations

import copy
import json
import os
import socket
import sys
import urllib.parse
import uuid
from http.server import ThreadingHTTPServer
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _OPENAI_DATA_URI_BASE64_RE,
    _OPENAI_LARGE_BASE64_RE,
    _OPENAI_PAYLOAD_MAX_BYTES,
    _OPENAI_SENSITIVE_FIELD_KEYS,
    _extract_and_validate_base64_image,
    _scrub_openai_secrets_in_text,
)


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
        owner: Any,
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
