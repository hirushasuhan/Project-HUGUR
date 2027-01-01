# ruff: noqa: E402
"""Local multi-turn OpenAI-compatible chat execution and follow-up suggestion helpers."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

sys.dont_write_bytecode = True

from .inference_params import (
    _build_provider_reasoning_params,
    _extract_and_validate_base64_image,
    _is_gguf_sidecar_model,
    _is_ollama_bool_only_think_error,
    _is_unsupported_reasoning_param_error,
    _map_openai_response_format_to_ollama,
    _normalize_openai_tool_calls,
    _sanitize_min_p,
    _sanitize_reasoning_effort,
    _sanitize_repeat_penalty,
    _sanitize_seed,
    _sanitize_stop_sequences,
    _sanitize_top_k,
)
from .lazy import (
    _open_ollama_loopback,
    check_runtime_admission,
    memory_optimizer,
)
from .logging_store import _log
from .models_ollama import ensure_ollama_server
from .singletons import _get_active_sidecar_manager


def _prepare_openai_chat_messages(
    messages: list[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate OpenAI chat messages and build both Ollama /api/chat and OpenAI passthrough lists.

    Raises ValueError on malformed messages or disallowed remote image_url values (SSRF guard).
    """
    ollama_msgs: list[dict[str, Any]] = []
    passthrough_msgs: list[dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("Each item in 'messages' must be a JSON object.")
        raw_role = str(msg.get("role") or "user").strip().lower() or "user"
        ollama_role = "system" if raw_role == "developer" else raw_role
        raw_content = msg.get("content")

        text_parts: list[str] = []
        image_b64s: list[str] = []
        passthrough_content: Any

        if isinstance(raw_content, list):
            clean_parts: list[dict[str, Any]] = []
            for part in raw_content:
                if isinstance(part, str):
                    text_parts.append(part)
                    clean_parts.append({"type": "text", "text": part})
                elif isinstance(part, dict):
                    ptype = str(part.get("type") or "").strip().lower()
                    if ptype == "text":
                        txt = str(part.get("text") or "")
                        text_parts.append(txt)
                        clean_parts.append({"type": "text", "text": txt})
                    elif ptype == "image_url":
                        img_field = part.get("image_url")
                        img_url = (
                            img_field.get("url", "")
                            if isinstance(img_field, dict)
                            else str(img_field or "")
                        )
                        b64_raw = _extract_and_validate_base64_image(img_url)
                        image_b64s.append(b64_raw)
                        clean_parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": str(img_url).strip()},
                            }
                        )
                    else:
                        clean_parts.append(part)
                else:
                    raise ValueError(
                        "Message content parts must be strings or objects."
                    )
            ollama_content = "\n".join(p for p in text_parts if p)
            passthrough_content = clean_parts
        elif raw_content is None:
            ollama_content = ""
            passthrough_content = None
        else:
            ollama_content = str(raw_content)
            passthrough_content = ollama_content

        o_msg: dict[str, Any] = {
            "role": ollama_role,
            "content": ollama_content,
        }
        p_msg: dict[str, Any] = {
            "role": raw_role,
            "content": passthrough_content,
        }

        if image_b64s:
            o_msg["images"] = image_b64s

        if raw_role == "assistant" and isinstance(msg.get("tool_calls"), list):
            ollama_tcs: list[dict[str, Any]] = []
            passthrough_tcs: list[dict[str, Any]] = []
            for tc in msg["tool_calls"]:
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
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                        if not isinstance(parsed_args, dict):
                            parsed_args = {"value": parsed_args}
                    except Exception:
                        _log.debug(
                            "_prepare_openai_chat_messages: non-JSON tool arguments string",
                            exc_info=True,
                        )
                        parsed_args = {"raw": raw_args}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                    args_str = json.dumps(raw_args, ensure_ascii=False)
                else:
                    parsed_args = {}
                    args_str = "{}"
                tc_id = (
                    str(tc.get("id") or "").strip() or f"call_{uuid.uuid4().hex[:16]}"
                )
                o_tc: dict[str, Any] = {
                    "id": tc_id,
                    "type": "function",
                    "function": {
                        "name": fn_name,
                        "arguments": parsed_args,
                    },
                }
                p_tc: dict[str, Any] = {
                    "id": tc_id,
                    "type": "function",
                    "function": {
                        "name": fn_name,
                        "arguments": args_str,
                    },
                }
                ollama_tcs.append(o_tc)
                passthrough_tcs.append(p_tc)
            if ollama_tcs:
                o_msg["tool_calls"] = ollama_tcs
                p_msg["tool_calls"] = passthrough_tcs

        if raw_role == "tool":
            if msg.get("tool_call_id") is not None:
                tc_id_str = str(msg.get("tool_call_id"))
                o_msg["tool_call_id"] = tc_id_str
                p_msg["tool_call_id"] = tc_id_str
            if msg.get("name") is not None:
                name_str = str(msg.get("name"))
                o_msg["name"] = name_str
                o_msg["tool_name"] = name_str
                p_msg["name"] = name_str

        ollama_msgs.append(o_msg)
        passthrough_msgs.append(p_msg)

    return ollama_msgs, passthrough_msgs


def _execute_llama_cpp_openai_chat(
    active_sc: Any,
    model_name: str,
    passthrough_messages: list[dict[str, Any]],
    *,
    temperature: float,
    max_tokens: int | None,
    top_p: float | None,
    safe_stop: list[str] | None,
    safe_seed: int | None,
    safe_repeat_penalty: float | None,
    safe_min_p: float | None,
    safe_top_k: int | None,
    presence_penalty: float | None,
    frequency_penalty: float | None,
    tools: list[dict[str, Any]] | None,
    tool_choice: Any | None,
    response_format: dict[str, Any] | None,
    safe_reasoning_effort: str,
    stream: bool,
    include_usage: bool,
    timeout: float,
    on_delta: Any | None,
    abort_fn: Any | None,
) -> tuple[bool, dict[str, Any]]:
    """Execute structured chat completion against llama-server /v1/chat/completions."""
    llama_payload: dict[str, Any] = {
        "model": model_name,
        "messages": passthrough_messages,
        "temperature": temperature,
        "stream": bool(stream),
    }
    if max_tokens is not None:
        llama_payload["max_tokens"] = int(max_tokens)
    if top_p is not None:
        llama_payload["top_p"] = float(top_p)
    if safe_stop:
        llama_payload["stop"] = safe_stop
    if safe_seed is not None:
        llama_payload["seed"] = safe_seed
    if safe_repeat_penalty is not None:
        llama_payload["repeat_penalty"] = safe_repeat_penalty
    if safe_min_p is not None:
        llama_payload["min_p"] = safe_min_p
    if safe_top_k is not None:
        llama_payload["top_k"] = safe_top_k
    if presence_penalty is not None:
        llama_payload["presence_penalty"] = float(presence_penalty)
    if frequency_penalty is not None:
        llama_payload["frequency_penalty"] = float(frequency_penalty)
    if tools:
        llama_payload["tools"] = tools
    if tool_choice is not None:
        llama_payload["tool_choice"] = tool_choice
    if response_format is not None:
        llama_payload["response_format"] = response_format
    llama_reasoning = _build_provider_reasoning_params(
        safe_reasoning_effort, "llama_cpp"
    )
    if llama_reasoning:
        llama_payload.update(llama_reasoning)
    if stream and include_usage:
        llama_payload["stream_options"] = {"include_usage": True}

    ok_l, res_l = active_sc.query_llama_cpp_openai_chat(
        payload=llama_payload,
        model_name=model_name,
        timeout=timeout,
        on_delta=on_delta,
        abort_fn=abort_fn,
    )
    if (
        not ok_l
        and "reasoning_effort" in llama_payload
        and isinstance(res_l, dict)
        and _is_unsupported_reasoning_param_error(
            int(res_l.get("status") or 0),
            str(res_l.get("error") or ""),
        )
    ):
        dropped_effort = llama_payload.pop("reasoning_effort", None)
        _log.warning(
            "_execute_local_ollama_chat (%s): llama-server rejected reasoning_effort=%r with HTTP 400; retrying once without it",
            model_name,
            dropped_effort,
        )
        ok_l, res_l = active_sc.query_llama_cpp_openai_chat(
            payload=llama_payload,
            model_name=model_name,
            timeout=timeout,
            on_delta=on_delta,
            abort_fn=abort_fn,
        )
    if not ok_l:
        return False, res_l
    norm_tcs = _normalize_openai_tool_calls(res_l.get("tool_calls"))
    finish_reason = str(
        res_l.get("finish_reason") or ("tool_calls" if norm_tcs else "stop")
    )
    if norm_tcs and finish_reason == "stop":
        finish_reason = "tool_calls"
    return True, {
        "content": str(res_l.get("content") or ""),
        "reasoning": str(
            res_l.get("reasoning") or res_l.get("reasoning_content") or ""
        ),
        "tool_calls": norm_tcs,
        "finish_reason": finish_reason,
        "usage": res_l.get("usage"),
    }


def _read_ollama_chat_stream(
    resp: Any,
    on_delta: Any | None,
    abort_fn: Any | None,
) -> tuple[bool, dict[str, Any]]:
    """Read an Ollama /api/chat NDJSON stream and aggregate content, reasoning, tool_calls, and usage."""
    content_chunks: list[str] = []
    reasoning_chunks: list[str] = []
    all_tool_calls: list[dict[str, Any]] = []
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    done_reason: str | None = None
    while True:
        if callable(abort_fn) and abort_fn():
            return False, {
                "error": "Generation cancelled by user",
                "status": 499,
            }
        raw_ln = resp.readline()
        if not raw_ln:
            break
        ln = raw_ln.decode("utf-8", errors="replace").strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except Exception as exc:
            _log.debug(
                "_execute_local_ollama_chat: malformed NDJSON line: %s",
                exc,
            )
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        think_tok = msg.get("thinking") or msg.get("reasoning_content") or ""
        if isinstance(think_tok, str) and think_tok:
            reasoning_chunks.append(think_tok)
            if callable(on_delta):
                try:
                    on_delta({"reasoning": think_tok})
                except Exception:
                    _log.debug(
                        "_execute_local_ollama_chat: on_delta reasoning error",
                        exc_info=True,
                    )
        tok = msg.get("content") or ""
        if isinstance(tok, str) and tok:
            content_chunks.append(tok)
            if callable(on_delta):
                try:
                    on_delta({"content": tok})
                except Exception:
                    _log.debug(
                        "_execute_local_ollama_chat: on_delta content error",
                        exc_info=True,
                    )
        raw_tcs = msg.get("tool_calls")
        if isinstance(raw_tcs, list) and raw_tcs:
            norm_chunk_tcs = _normalize_openai_tool_calls(raw_tcs)
            if norm_chunk_tcs:
                base_idx = len(all_tool_calls)
                indexed_deltas = []
                for offset, tc in enumerate(norm_chunk_tcs):
                    all_tool_calls.append(tc)
                    indexed_deltas.append({"index": base_idx + offset, **tc})
                if callable(on_delta):
                    try:
                        on_delta({"tool_calls": indexed_deltas})
                    except Exception:
                        _log.debug(
                            "_execute_local_ollama_chat: on_delta tool_calls error",
                            exc_info=True,
                        )
        if isinstance(obj.get("prompt_eval_count"), int):
            prompt_eval_count = max(0, int(obj["prompt_eval_count"]))
        if isinstance(obj.get("eval_count"), int):
            eval_count = max(0, int(obj["eval_count"]))
        if obj.get("done_reason"):
            done_reason = str(obj["done_reason"]).strip().lower()
        if obj.get("done"):
            break

    finish_reason = (
        "tool_calls"
        if all_tool_calls
        else ("length" if done_reason == "length" else "stop")
    )
    usage: dict[str, int] | None = None
    if prompt_eval_count is not None or eval_count is not None:
        pt = prompt_eval_count or 0
        ct = eval_count or 0
        usage = {
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
        }
    return True, {
        "content": "".join(content_chunks),
        "reasoning": "".join(reasoning_chunks),
        "tool_calls": all_tool_calls,
        "finish_reason": finish_reason,
        "usage": usage,
    }


def _parse_ollama_chat_response(
    d: dict[str, Any],
    use_stream: bool,
    on_delta: Any | None,
) -> tuple[bool, dict[str, Any]]:
    """Parse a non-streaming Ollama /api/chat JSON response."""
    raw_msg = d.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
    content_str = str(msg.get("content") or "")
    reasoning_str = str(msg.get("thinking") or msg.get("reasoning_content") or "")
    norm_tcs = _normalize_openai_tool_calls(msg.get("tool_calls"))
    done_reason = str(d.get("done_reason") or "").strip().lower()
    finish_reason = (
        "tool_calls" if norm_tcs else ("length" if done_reason == "length" else "stop")
    )
    usage: dict[str, int] | None = None
    pt_raw = d.get("prompt_eval_count")
    ct_raw = d.get("eval_count")
    if isinstance(pt_raw, int) or isinstance(ct_raw, int):
        pt = max(0, int(pt_raw)) if isinstance(pt_raw, int) else 0
        ct = max(0, int(ct_raw)) if isinstance(ct_raw, int) else 0
        usage = {
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
        }
    if use_stream and callable(on_delta):
        if reasoning_str:
            try:
                on_delta({"reasoning": reasoning_str})
            except Exception:
                _log.debug(
                    "_execute_local_ollama_chat: fallback on_delta reasoning error",
                    exc_info=True,
                )
        if content_str:
            try:
                on_delta({"content": content_str})
            except Exception:
                _log.debug(
                    "_execute_local_ollama_chat: fallback on_delta content error",
                    exc_info=True,
                )
        if norm_tcs:
            try:
                on_delta(
                    {
                        "tool_calls": [
                            {"index": i, **tc} for i, tc in enumerate(norm_tcs)
                        ]
                    }
                )
            except Exception:
                _log.debug(
                    "_execute_local_ollama_chat: fallback on_delta tool_calls error",
                    exc_info=True,
                )
    return True, {
        "content": content_str,
        "reasoning": reasoning_str,
        "tool_calls": norm_tcs,
        "finish_reason": finish_reason,
        "usage": usage,
    }


def _execute_local_ollama_chat(
    model_name: str,
    ollama_messages: list[dict[str, Any]],
    passthrough_messages: list[dict[str, Any]],
    temperature: float = 0.7,
    num_ctx: int = 4096,
    max_tokens: int | None = None,
    top_p: float | None = None,
    stop: list[str] | None = None,
    seed: int | None = None,
    presence_penalty: float | None = None,
    frequency_penalty: float | None = None,
    repeat_penalty: float | None = None,
    min_p: float | None = None,
    top_k: int | None = None,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any | None = None,
    response_format: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
    stream: bool = False,
    include_usage: bool = False,
    timeout: float = 150.0,
    on_delta: Any | None = None,
    abort_fn: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Execute structured chat completion against Ollama /api/chat or llama-server /v1/chat/completions."""
    safe_reasoning_effort = _sanitize_reasoning_effort(reasoning_effort, default="auto")
    active_sc = _get_active_sidecar_manager()
    safe_repeat_penalty = _sanitize_repeat_penalty(repeat_penalty, default=None)
    safe_min_p = _sanitize_min_p(min_p, default=None)
    safe_top_k = _sanitize_top_k(top_k, default=None)
    safe_seed = _sanitize_seed(seed, default=None)
    safe_stop = _sanitize_stop_sequences(stop)
    if _is_gguf_sidecar_model(model_name, active_sc):
        return _execute_llama_cpp_openai_chat(
            active_sc,
            model_name,
            passthrough_messages,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            safe_stop=safe_stop,
            safe_seed=safe_seed,
            safe_repeat_penalty=safe_repeat_penalty,
            safe_min_p=safe_min_p,
            safe_top_k=safe_top_k,
            presence_penalty=presence_penalty,
            frequency_penalty=frequency_penalty,
            tools=tools,
            tool_choice=tool_choice,
            response_format=response_format,
            safe_reasoning_effort=safe_reasoning_effort,
            stream=stream,
            include_usage=include_usage,
            timeout=timeout,
            on_delta=on_delta,
            abort_fn=abort_fn,
        )

    ollama_online = False
    try:
        prep_res = memory_optimizer.prepare_memory_for_engine(
            "ollama",
            sidecar_mgr=active_sc,
            target_model=model_name,
            include_post_telemetry=False,
            preserve_embedding_models=True,
        )
        ollama_online = bool(
            isinstance(prep_res, dict) and prep_res.get("ollama_online")
        )
    except Exception:
        _log.debug(
            "_execute_local_ollama_chat: memory_optimizer.prepare_memory_for_engine failed",
            exc_info=True,
        )

    adm = check_runtime_admission(model_name, size_gb=0.0)
    if not adm["allowed"]:
        return False, {"error": adm["reason"], "status": 503}
    num_ctx = min(num_ctx, int(adm["recommended_ctx_size"]))
    if not ollama_online:
        ensure_ollama_server(timeout=8.0)

    ollama_url = "http://127.0.0.1:11434/api/chat"
    options: dict[str, Any] = {
        "temperature": temperature,
        "num_ctx": num_ctx,
    }
    if max_tokens is not None:
        options["num_predict"] = int(max_tokens)
    if top_p is not None:
        options["top_p"] = float(top_p)
    if safe_stop:
        options["stop"] = safe_stop
    if safe_seed is not None:
        options["seed"] = safe_seed
    if safe_repeat_penalty is not None:
        options["repeat_penalty"] = safe_repeat_penalty
    if safe_min_p is not None:
        options["min_p"] = safe_min_p
    if safe_top_k is not None:
        options["top_k"] = safe_top_k
    if presence_penalty is not None:
        options["presence_penalty"] = float(presence_penalty)
    if frequency_penalty is not None:
        options["frequency_penalty"] = float(frequency_penalty)

    payload: dict[str, Any] = {
        "model": model_name,
        "messages": ollama_messages,
        "stream": bool(stream),
        "options": options,
    }
    if tools and tool_choice != "none":
        payload["tools"] = tools
    ollama_fmt = _map_openai_response_format_to_ollama(response_format)
    if ollama_fmt is not None:
        payload["format"] = ollama_fmt
    ollama_reasoning = _build_provider_reasoning_params(safe_reasoning_effort, "ollama")
    if ollama_reasoning:
        payload.update(ollama_reasoning)

    use_stream = bool(stream)
    think_bool_fallback_done = False
    think_stripped = False
    attempt = 0

    while attempt < 2:
        req_data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            ollama_url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _open_ollama_loopback(req, timeout=timeout) as resp:
                if use_stream and hasattr(resp, "readline"):
                    return _read_ollama_chat_stream(resp, on_delta, abort_fn)
                d = json.loads(resp.read().decode("utf-8"))
                return _parse_ollama_chat_response(d, use_stream, on_delta)
        except urllib.error.HTTPError as exc:
            err_detail = ""
            try:
                raw_b = exc.read().decode("utf-8", errors="replace")
                err_detail = json.loads(raw_b).get("error", raw_b)
            except Exception as read_exc:
                _log.debug(
                    "_execute_local_ollama_chat: failed reading HTTPError body: %s",
                    read_exc,
                )
                err_detail = str(exc)
            err_detail_str = str(err_detail)
            if (
                "think" in payload
                and isinstance(payload.get("think"), str)
                and not think_bool_fallback_done
                and _is_ollama_bool_only_think_error(exc.code, err_detail_str)
            ):
                think_bool_fallback_done = True
                prev_think = payload["think"]
                payload["think"] = True
                _log.warning(
                    "_execute_local_ollama_chat (%s): Ollama rejected string think=%r with HTTP 400; retrying with think=True",
                    model_name,
                    prev_think,
                )
                continue
            if (
                "think" in payload
                and not think_stripped
                and _is_unsupported_reasoning_param_error(exc.code, err_detail_str)
            ):
                think_stripped = True
                dropped_think = payload.pop("think", None)
                _log.warning(
                    "_execute_local_ollama_chat (%s): Ollama rejected think=%r with HTTP 400; retrying once without think",
                    model_name,
                    dropped_think,
                )
                continue
            if exc.code in (400, 404) or attempt == 1:
                status = (
                    404
                    if (exc.code == 404 or "not found" in err_detail_str.lower())
                    else (400 if exc.code == 400 else 502)
                )
                return False, {
                    "error": f"Local model error ({model_name}): {err_detail}",
                    "status": status,
                }
            attempt += 1
            time.sleep(1.0)
        except urllib.error.URLError as exc:
            reason_s = str(exc.reason).strip() if getattr(exc, "reason", None) else ""
            if "timed out" in reason_s.lower():
                return False, {
                    "error": f"Local model connection timed out ({model_name}). The model was loading into memory; please retry in a moment.",
                    "status": 502,
                }
            if attempt == 1:
                return False, {
                    "error": f"Local model connection error ({model_name}): {reason_s or exc}",
                    "status": 502,
                }
            attempt += 1
            time.sleep(1.0)
        except Exception as exc:
            _log.debug("_execute_local_ollama_chat: unexpected error", exc_info=True)
            if attempt == 1:
                return False, {
                    "error": f"Local model execution error ({model_name}): {exc}",
                    "status": 502,
                }
            attempt += 1
            time.sleep(1.0)
    return False, {
        "error": f"Local model ({model_name}) request failed after retries.",
        "status": 502,
    }
