# ruff: noqa: E402
"""Anthropic /v1/messages compatibility handlers for OpenAILocalHandler."""

from __future__ import annotations

import json
import sys
import time
import uuid
from collections.abc import Callable
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _OPENAI_PAYLOAD_MAX_BYTES,
    _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY,
    _execute_local_ollama_chat,
    _execute_local_ollama_query,
)
from .logging_store import _log
from .openai_local_translators import (
    _format_openai_messages_to_prompt,
    _map_finish_reason_to_anthropic,
    _prepare_anthropic_messages,
    _translate_anthropic_tool_choice,
    _translate_anthropic_tools,
)


def _build_anthropic_content_blocks(
    reply_text: str,
    tool_calls: list[Any],
) -> list[dict[str, Any]]:
    content_blocks: list[dict[str, Any]] = []
    if reply_text:
        content_blocks.append({"type": "text", "text": reply_text})
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        raw_fn = tc.get("function")
        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
        fn_name = str(fn.get("name") or "").strip()
        if not fn_name:
            continue
        tc_id = str(tc.get("id") or "").strip() or f"toolu_{uuid.uuid4().hex[:24]}"
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, dict):
            parsed_input: dict[str, Any] = raw_args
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
    return content_blocks


def _reconstruct_anthropic_stream_blocks(
    acc_content_parts: list[str],
    acc_tool_calls: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    reconstructed_blocks: list[dict[str, Any]] = []
    acc_text = "".join(acc_content_parts)
    if acc_text:
        reconstructed_blocks.append({"type": "text", "text": acc_text})
    for tc_idx in sorted(acc_tool_calls.keys()):
        slot = acc_tool_calls[tc_idx]
        raw_a = str(slot.get("arguments", ""))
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
    return reconstructed_blocks


class _OpenAILocalAnthropicMixin:
    """Mixin implementing Anthropic Messages API compatibility handlers."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def _reject_anthropic_request(
        self,
        started: float,
        body: dict[str, Any],
        msg: str,
        *,
        model_name: str = "",
        status: int = 400,
        err_type: str = "invalid_request_error",
    ) -> None:
        err_body = {
            "type": "error",
            "error": {"type": err_type, "message": msg},
        }
        self._owner.record_log(
            method="POST",
            path="/v1/messages",
            model=model_name,
            status=status,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg[:240],
            headers=self.headers,
            request_payload=body,
            response_payload=err_body,
        )
        self._send_anthropic_error(status, msg, err_type=err_type)

    def _parse_anthropic_messages_request(
        self,
        started: float,
        body: dict[str, Any],
    ) -> dict[str, Any] | None:
        model_name = str(body.get("model") or "").strip()
        messages = body.get("messages")
        if not model_name:
            self._reject_anthropic_request(
                started, body, "Missing required parameter: 'model'."
            )
            return None
        if not isinstance(messages, list) or len(messages) == 0:
            self._reject_anthropic_request(
                started,
                body,
                "Missing or invalid required parameter: 'messages' must be a non-empty list.",
                model_name=model_name,
            )
            return None

        try:
            ollama_messages, passthrough_messages = _prepare_anthropic_messages(
                body.get("system"), messages
            )
        except ValueError as exc:
            self._reject_anthropic_request(
                started, body, str(exc), model_name=model_name
            )
            return None

        max_tokens: int | None = None
        num_ctx = 4096
        if "max_tokens" in body and body.get("max_tokens") is not None:
            raw_mt = body.get("max_tokens")
            if isinstance(raw_mt, bool) or not isinstance(raw_mt, int) or raw_mt <= 0:
                self._reject_anthropic_request(
                    started,
                    body,
                    "Invalid parameter: 'max_tokens' must be a positive integer.",
                    model_name=model_name,
                )
                return None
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
                _log.debug("_handle_anthropic_messages: ignoring invalid top_p")

        top_k: int | None = None
        raw_tk = body.get("top_k")
        if raw_tk is not None and not isinstance(raw_tk, bool):
            try:
                parsed_tk = int(raw_tk)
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

        prompt_text = _format_openai_messages_to_prompt(ollama_messages)
        return {
            "model_name": model_name,
            "ollama_messages": ollama_messages,
            "passthrough_messages": passthrough_messages,
            "max_tokens": max_tokens,
            "num_ctx": num_ctx,
            "temperature": temperature,
            "top_p": top_p,
            "top_k": top_k,
            "stop": stop,
            "tools": _translate_anthropic_tools(body.get("tools")),
            "tool_choice": _translate_anthropic_tool_choice(body.get("tool_choice")),
            "stream": bool(body.get("stream", False)),
            "prompt_text": prompt_text,
            "est_input_tokens": max(1, len(prompt_text) // 4),
            "message_id": f"msg_{uuid.uuid4().hex[:24]}",
        }

    def _handle_anthropic_messages(self, started: float, body: dict[str, Any]) -> None:
        req = self._parse_anthropic_messages_request(started, body)
        if req is None:
            return

        model_name: str = req["model_name"]
        ollama_messages: list[dict[str, Any]] = req["ollama_messages"]
        passthrough_messages: list[dict[str, Any]] = req["passthrough_messages"]
        max_tokens: int | None = req["max_tokens"]
        num_ctx: int = req["num_ctx"]
        temperature: float = req["temperature"]
        top_p: float | None = req["top_p"]
        top_k: int | None = req["top_k"]
        stop: list[str] | None = req["stop"]
        tools: list[dict[str, Any]] | None = req["tools"]
        tool_choice: Any = req["tool_choice"]
        prompt_text: str = req["prompt_text"]
        est_input_tokens: int = req["est_input_tokens"]
        message_id: str = req["message_id"]

        if req["stream"]:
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
        content_blocks = _build_anthropic_content_blocks(reply_text, tool_calls)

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

    def _emit_anthropic_tool_deltas(
        self,
        tc_deltas: list[Any],
        state: dict[str, Any],
        write_sse: Callable[[str, dict[str, Any]], None],
    ) -> None:
        if state["text_block_idx"] is not None:
            write_sse(
                "content_block_stop",
                {"type": "content_block_stop", "index": state["text_block_idx"]},
            )
            state["text_block_idx"] = None
        state["emitted_tool_calls"] = True
        acc_tool_calls: dict[int, dict[str, Any]] = state["acc_tool_calls"]
        started_tool_blocks: dict[int, int] = state["started_tool_blocks"]
        open_tool_blocks: dict[int, int] = state["open_tool_blocks"]
        payload_byte_cap: int = state["payload_byte_cap"]

        for pos, tc_delta in enumerate(tc_deltas):
            if not isinstance(tc_delta, dict):
                continue
            raw_idx = tc_delta.get("index", pos)
            try:
                tc_idx = int(raw_idx)
            except (TypeError, ValueError):
                tc_idx = pos
            raw_fn_delta = tc_delta.get("function")
            fn_delta: dict[str, Any] = (
                raw_fn_delta if isinstance(raw_fn_delta, dict) else {}
            )
            slot = acc_tool_calls.get(tc_idx)
            if slot is None:
                tc_id = (
                    str(tc_delta.get("id") or "").strip()
                    or f"toolu_{uuid.uuid4().hex[:24]}"
                )
                fn_name = str(fn_delta.get("name") or "").strip()
                slot = {"id": tc_id, "name": fn_name, "arguments": ""}
                acc_tool_calls[tc_idx] = slot
            else:
                if isinstance(tc_delta.get("id"), str) and tc_delta["id"]:
                    slot["id"] = tc_delta["id"]
                fn_name_chunk = fn_delta.get("name")
                if isinstance(fn_name_chunk, str) and fn_name_chunk:
                    slot["name"] += fn_name_chunk

            if tc_idx not in started_tool_blocks:
                b_idx = state["next_block_index"]
                state["next_block_index"] += 1
                started_tool_blocks[tc_idx] = b_idx
                open_tool_blocks[tc_idx] = b_idx
                write_sse(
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
                if state["acc_tool_bytes"] < payload_byte_cap:
                    chunk_b = args_chunk.encode("utf-8", errors="ignore")
                    rem = payload_byte_cap - state["acc_tool_bytes"]
                    if len(chunk_b) <= rem:
                        slot["arguments"] += args_chunk
                        state["acc_tool_bytes"] += len(chunk_b)
                    else:
                        slot["arguments"] += chunk_b[:rem].decode(
                            "utf-8", errors="ignore"
                        )
                        state["acc_tool_bytes"] = payload_byte_cap
                        state["stream_truncated"] = True
                else:
                    state["stream_truncated"] = True
                write_sse(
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

    def _finalize_anthropic_stream(
        self,
        *,
        started: float,
        message_id: str,
        model_name: str,
        est_input_tokens: int,
        ok: bool,
        res_obj: dict[str, Any],
        stop_reason: str,
        err_msg: str,
        state: dict[str, Any],
        request_body: dict[str, Any] | None,
        write_sse: Callable[[str, dict[str, Any]], None],
    ) -> None:
        backend_usage = res_obj.get("usage") if ok else None
        if isinstance(backend_usage, dict):
            final_input_tokens = int(
                backend_usage.get("prompt_tokens", est_input_tokens)
            )
            final_output_tokens = int(backend_usage.get("completion_tokens", 0))
        else:
            final_input_tokens = est_input_tokens
            final_output_tokens = (
                max(1, state["emitted_chars"] // 4) if state["emitted_chars"] > 0 else 0
            )
        final_total_tokens = final_input_tokens + final_output_tokens

        reconstructed_blocks = _reconstruct_anthropic_stream_blocks(
            state["acc_content_parts"], state["acc_tool_calls"]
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
            tool_call_count=len(state["acc_tool_calls"]),
            error=err_msg[:240] if err_msg else "",
            headers=self.headers,
            request_payload=request_body,
            response_payload=stream_resp_payload,
            response_truncated_hint=state["stream_truncated"],
        )

        if not state["disconnected"] and ok:
            if state["text_block_idx"] is not None:
                write_sse(
                    "content_block_stop",
                    {"type": "content_block_stop", "index": state["text_block_idx"]},
                )
                state["text_block_idx"] = None
            open_tool_blocks: dict[int, int] = state["open_tool_blocks"]
            for tc_idx in sorted(open_tool_blocks.keys()):
                write_sse(
                    "content_block_stop",
                    {"type": "content_block_stop", "index": open_tool_blocks[tc_idx]},
                )
            open_tool_blocks.clear()
            write_sse(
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
            write_sse("message_stop", {"type": "message_stop"})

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
        payload_byte_cap = max(
            256,
            int(getattr(self._owner, "_payload_max_bytes", _OPENAI_PAYLOAD_MAX_BYTES)),
        )
        state: dict[str, Any] = {
            "disconnected": False,
            "emitted_chars": 0,
            "emitted_tool_calls": False,
            "payload_byte_cap": payload_byte_cap,
            "acc_content_parts": [],
            "acc_content_bytes": 0,
            "acc_tool_calls": {},
            "acc_tool_bytes": 0,
            "stream_truncated": False,
            "next_block_index": 0,
            "text_block_idx": None,
            "started_tool_blocks": {},
            "open_tool_blocks": {},
        }

        def _write_anthropic_sse(event_name: str, data_obj: dict[str, Any]) -> None:
            if state["disconnected"]:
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
                state["disconnected"] = True

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            state["disconnected"] = True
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
                    "usage": {"input_tokens": est_input_tokens, "output_tokens": 0},
                },
            },
        )

        def _on_token(tok: str) -> None:
            if not tok or state["disconnected"]:
                return
            state["emitted_chars"] += len(tok)
            if state["acc_content_bytes"] < payload_byte_cap:
                tok_bytes = tok.encode("utf-8", errors="ignore")
                remaining = payload_byte_cap - state["acc_content_bytes"]
                if len(tok_bytes) <= remaining:
                    state["acc_content_parts"].append(tok)
                    state["acc_content_bytes"] += len(tok_bytes)
                else:
                    state["acc_content_parts"].append(
                        tok_bytes[:remaining].decode("utf-8", errors="ignore")
                    )
                    state["acc_content_bytes"] = payload_byte_cap
                    state["stream_truncated"] = True
            else:
                state["stream_truncated"] = True

            if state["text_block_idx"] is None:
                b_idx = state["next_block_index"]
                state["next_block_index"] += 1
                state["text_block_idx"] = b_idx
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
                    "index": state["text_block_idx"],
                    "delta": {"type": "text_delta", "text": tok},
                },
            )

        def _on_delta(delta_obj: dict[str, Any]) -> None:
            if state["disconnected"] or not isinstance(delta_obj, dict):
                return
            tok = delta_obj.get("content")
            if isinstance(tok, str) and tok:
                _on_token(tok)
            tc_deltas = delta_obj.get("tool_calls")
            if isinstance(tc_deltas, list) and tc_deltas:
                self._emit_anthropic_tool_deltas(tc_deltas, state, _write_anthropic_sse)

        if _execute_local_ollama_query is not _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY:
            ok, full_text = _execute_local_ollama_query(
                model_name=model_name,
                prompt=prompt_text,
                temperature=temperature,
                num_ctx=num_ctx,
                on_token=_on_token,
                abort_fn=lambda: bool(state["disconnected"]),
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
                abort_fn=lambda: bool(state["disconnected"]),
            )

        err_msg = ""
        stop_reason = "end_turn"
        if ok:
            full_text = str(res_obj.get("content") or "")
            tool_calls = res_obj.get("tool_calls") or []
            if state["emitted_chars"] == 0 and full_text:
                _on_token(full_text)
            if not state["emitted_tool_calls"] and tool_calls:
                _on_delta(
                    {
                        "tool_calls": [
                            {"index": i, **tc} for i, tc in enumerate(tool_calls)
                        ]
                    }
                )
            stop_reason = _map_finish_reason_to_anthropic(
                str(res_obj.get("finish_reason") or "stop"),
                bool(state["emitted_tool_calls"] or tool_calls),
            )
        else:
            err_msg = str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
            if not state["disconnected"]:
                _write_anthropic_sse(
                    "error",
                    {
                        "type": "error",
                        "error": {"type": "api_error", "message": err_msg},
                    },
                )

        self._finalize_anthropic_stream(
            started=started,
            message_id=message_id,
            model_name=model_name,
            est_input_tokens=est_input_tokens,
            ok=ok,
            res_obj=res_obj,
            stop_reason=stop_reason,
            err_msg=err_msg,
            state=state,
            request_body=request_body,
            write_sse=_write_anthropic_sse,
        )
