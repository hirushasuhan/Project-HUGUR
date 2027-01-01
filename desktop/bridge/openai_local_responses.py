# ruff: noqa: E402
"""OpenAI /v1/responses compatibility handlers for OpenAILocalHandler."""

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
from .inference_params import _sanitize_reasoning_effort
from .logging_store import _log
from .openai_local_translators import (
    _append_assistant_turn_to_history,
    _build_responses_output_items,
    _format_openai_messages_to_prompt,
    _prepare_responses_input,
    _translate_responses_text_format,
    _translate_responses_tool_choice,
    _translate_responses_tools,
)


class _ResponsesStreamTracker:
    """Tracks incremental SSE items and payload state for /v1/responses streaming."""

    def __init__(
        self,
        *,
        response_id: str,
        created_at: int,
        model_name: str,
        previous_response_id: str | None,
        instructions: str | None,
        store: bool,
        payload_byte_cap: int,
        write_raw: Callable[[bytes], None],
    ) -> None:
        self.response_id = response_id
        self.created_at = created_at
        self.model_name = model_name
        self.previous_response_id = previous_response_id
        self.instructions = instructions
        self.store = store
        self.payload_byte_cap = payload_byte_cap
        self._write_raw = write_raw

        self.disconnected = False
        self.emitted_chars = 0
        self.seq_counter = 0
        self.acc_content_parts: list[str] = []
        self.acc_content_bytes = 0
        self.acc_reasoning_parts: list[str] = []
        self.acc_tool_calls: dict[int, dict[str, Any]] = {}
        self.stream_truncated = False

        self.output_index_counter = 0
        self.reasoning_item_id: str | None = None
        self.reasoning_output_index: int | None = None
        self.reasoning_closed = False
        self.message_item_id: str | None = None
        self.message_output_index: int | None = None
        self.message_closed = False
        self.open_tool_items: dict[int, dict[str, Any]] = {}

    def base_skeleton(
        self,
        status: str,
        output: list[dict[str, Any]],
        usage: dict[str, int] | None = None,
        output_text: str = "",
        error_obj: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": self.response_id,
            "object": "response",
            "created_at": self.created_at,
            "status": status,
            "model": self.model_name,
            "previous_response_id": self.previous_response_id,
            "instructions": self.instructions,
            "output": output,
            "output_text": output_text,
            "usage": usage,
            "store": self.store,
            "error": error_obj,
            "incomplete_details": (
                {"reason": "max_output_tokens"} if status == "incomplete" else None
            ),
        }

    def write_sse(self, event_name: str, payload: dict[str, Any]) -> None:
        if self.disconnected:
            return
        try:
            out_payload = dict(payload)
            out_payload["sequence_number"] = self.seq_counter
            self.seq_counter += 1
            frame = (
                f"event: {event_name}\n"
                f"data: {json.dumps(out_payload, ensure_ascii=False)}\n\n"
            ).encode()
            self._write_raw(frame)
        except (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
            OSError,
        ):
            self.disconnected = True

    def close_reasoning_item(self) -> None:
        if self.reasoning_item_id is None or self.reasoning_closed:
            return
        self.reasoning_closed = True
        full_r = "".join(self.acc_reasoning_parts)
        r_idx = self.reasoning_output_index or 0
        r_item = {
            "id": self.reasoning_item_id,
            "type": "reasoning",
            "status": "completed",
            "summary": [{"type": "summary_text", "text": full_r}],
        }
        self.write_sse(
            "response.reasoning_summary_text.done",
            {
                "type": "response.reasoning_summary_text.done",
                "item_id": self.reasoning_item_id,
                "output_index": r_idx,
                "summary_index": 0,
                "text": full_r,
            },
        )
        self.write_sse(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": r_idx,
                "item": r_item,
            },
        )

    def close_message_item(self) -> None:
        if self.message_item_id is None or self.message_closed:
            return
        self.message_closed = True
        full_txt = "".join(self.acc_content_parts)
        m_idx = self.message_output_index or 0
        part_obj = {"type": "output_text", "text": full_txt, "annotations": []}
        self.write_sse(
            "response.output_text.done",
            {
                "type": "response.output_text.done",
                "item_id": self.message_item_id,
                "output_index": m_idx,
                "content_index": 0,
                "text": full_txt,
            },
        )
        self.write_sse(
            "response.content_part.done",
            {
                "type": "response.content_part.done",
                "item_id": self.message_item_id,
                "output_index": m_idx,
                "content_index": 0,
                "part": part_obj,
            },
        )
        self.write_sse(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": m_idx,
                "item": {
                    "id": self.message_item_id,
                    "type": "message",
                    "status": "completed",
                    "role": "assistant",
                    "content": [part_obj],
                },
            },
        )

    def on_reasoning(self, tok: str) -> None:
        if not tok or self.disconnected:
            return
        self.emitted_chars += len(tok)
        self.acc_reasoning_parts.append(tok)
        if self.reasoning_item_id is None:
            r_id = f"rs_{uuid.uuid4().hex[:24]}"
            r_idx = self.output_index_counter
            self.output_index_counter += 1
            self.reasoning_item_id = r_id
            self.reasoning_output_index = r_idx
            self.write_sse(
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
        self.write_sse(
            "response.reasoning_summary_text.delta",
            {
                "type": "response.reasoning_summary_text.delta",
                "item_id": self.reasoning_item_id,
                "output_index": self.reasoning_output_index or 0,
                "summary_index": 0,
                "delta": tok,
            },
        )

    def on_token(self, tok: str) -> None:
        if not tok or self.disconnected:
            return
        self.close_reasoning_item()
        self.emitted_chars += len(tok)
        if self.acc_content_bytes < self.payload_byte_cap:
            tok_bytes = tok.encode("utf-8", errors="ignore")
            remaining = self.payload_byte_cap - self.acc_content_bytes
            if len(tok_bytes) <= remaining:
                self.acc_content_parts.append(tok)
                self.acc_content_bytes += len(tok_bytes)
            else:
                self.acc_content_parts.append(
                    tok_bytes[:remaining].decode("utf-8", errors="ignore")
                )
                self.acc_content_bytes = self.payload_byte_cap
                self.stream_truncated = True
        else:
            self.stream_truncated = True

        if self.message_item_id is None:
            m_id = f"msg_{uuid.uuid4().hex[:24]}"
            m_idx = self.output_index_counter
            self.output_index_counter += 1
            self.message_item_id = m_id
            self.message_output_index = m_idx
            self.write_sse(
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
            self.write_sse(
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    "item_id": m_id,
                    "output_index": m_idx,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            )
        self.write_sse(
            "response.output_text.delta",
            {
                "type": "response.output_text.delta",
                "item_id": self.message_item_id,
                "output_index": self.message_output_index or 0,
                "content_index": 0,
                "delta": tok,
            },
        )

    def on_delta(self, delta_obj: dict[str, Any]) -> None:
        if self.disconnected or not isinstance(delta_obj, dict):
            return
        r_tok = delta_obj.get("reasoning") or delta_obj.get("reasoning_content")
        if isinstance(r_tok, str) and r_tok:
            self.on_reasoning(r_tok)
        tok = delta_obj.get("content")
        if isinstance(tok, str) and tok:
            self.on_token(tok)
        tc_deltas = delta_obj.get("tool_calls")
        if isinstance(tc_deltas, list) and tc_deltas:
            self.close_reasoning_item()
            self.close_message_item()
            self._handle_tool_deltas(tc_deltas)

    def _handle_tool_deltas(self, tc_deltas: list[Any]) -> None:
        for pos, tc_delta in enumerate(tc_deltas):
            if not isinstance(tc_delta, dict):
                continue
            raw_idx = tc_delta.get("index", pos)
            try:
                tc_idx = int(raw_idx)
            except (TypeError, ValueError):
                tc_idx = pos
            slot = self.acc_tool_calls.get(tc_idx)
            if slot is None:
                call_id = (
                    str(tc_delta.get("id") or "").strip()
                    or f"call_{uuid.uuid4().hex[:24]}"
                )
                fc_id = f"fc_{uuid.uuid4().hex[:24]}"
                out_idx = self.output_index_counter
                self.output_index_counter += 1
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
                self.acc_tool_calls[tc_idx] = slot
                self.open_tool_items[tc_idx] = slot
                self.write_sse(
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
            elif isinstance(tc_delta.get("id"), str) and tc_delta["id"]:
                slot["call_id"] = tc_delta["id"]

            raw_fn_chunk = tc_delta.get("function")
            if isinstance(raw_fn_chunk, dict):
                if isinstance(raw_fn_chunk.get("name"), str) and raw_fn_chunk["name"]:
                    slot["name"] = raw_fn_chunk["name"]
                arg_part = raw_fn_chunk.get("arguments")
                if isinstance(arg_part, dict):
                    arg_part = json.dumps(arg_part, ensure_ascii=False)
                if isinstance(arg_part, str) and arg_part:
                    slot["arguments"] += arg_part
                    self.emitted_chars += len(arg_part)
                    self.write_sse(
                        "response.function_call_arguments.delta",
                        {
                            "type": "response.function_call_arguments.delta",
                            "item_id": slot["item_id"],
                            "output_index": slot["output_index"],
                            "delta": arg_part,
                        },
                    )

    def close_all_open_items(self) -> None:
        if self.disconnected:
            return
        self.close_reasoning_item()
        self.close_message_item()
        for tc_idx in sorted(self.open_tool_items.keys()):
            slot = self.open_tool_items[tc_idx]
            self.write_sse(
                "response.function_call_arguments.done",
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": slot["item_id"],
                    "output_index": slot["output_index"],
                    "arguments": slot["arguments"],
                },
            )
            self.write_sse(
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
        self.open_tool_items.clear()

    def build_reconstructed_output(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        acc_text = "".join(self.acc_content_parts)
        acc_reasoning = "".join(self.acc_reasoning_parts)
        reconstructed_output: list[dict[str, Any]] = []
        history_tool_calls: list[dict[str, Any]] = []
        if self.reasoning_item_id is not None:
            reconstructed_output.append(
                {
                    "id": self.reasoning_item_id,
                    "type": "reasoning",
                    "status": "completed",
                    "summary": [{"type": "summary_text", "text": acc_reasoning}],
                }
            )
        if self.message_item_id is not None:
            reconstructed_output.append(
                {
                    "id": self.message_item_id,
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
        for tc_idx in sorted(self.acc_tool_calls.keys()):
            slot = self.acc_tool_calls[tc_idx]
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
        return reconstructed_output, history_tool_calls, acc_text


class _OpenAILocalResponsesMixin:
    """Mixin implementing OpenAI Responses API handlers."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def _reject_responses_request(
        self,
        started: float,
        body: dict[str, Any],
        msg: str,
        *,
        status: int = 400,
        model_name: str = "",
        param: str | None = None,
        code: str | None = None,
    ) -> None:
        err_body = {
            "error": {
                "message": msg,
                "type": "invalid_request_error",
                "param": param,
                "code": code,
            }
        }
        self._owner.record_log(
            method="POST",
            path="/v1/responses",
            model=model_name,
            status=status,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg[:240],
            headers=self.headers,
            request_payload=body,
            response_payload=err_body,
        )
        self._send_openai_error(status, msg, param=param, code=code)

    def _parse_responses_request(
        self,
        started: float,
        body: dict[str, Any],
    ) -> dict[str, Any] | None:
        model_name = str(body.get("model") or "").strip()
        if not model_name:
            self._reject_responses_request(
                started,
                body,
                "Missing required parameter: 'model'.",
                param="model",
                code="missing_model",
            )
            return None

        prev_response_id: str | None = None
        prior_ollama_msgs: list[dict[str, Any]] | None = None
        prior_passthrough_msgs: list[dict[str, Any]] | None = None
        if (
            "previous_response_id" in body
            and body.get("previous_response_id") is not None
        ):
            raw_prev = body.get("previous_response_id")
            if not isinstance(raw_prev, str) or not raw_prev.strip():
                self._reject_responses_request(
                    started,
                    body,
                    "Invalid parameter: 'previous_response_id' must be a non-empty string.",
                    model_name=model_name,
                    param="previous_response_id",
                    code="invalid_previous_response_id",
                )
                return None
            prev_response_id = raw_prev.strip()
            stored_prev = self._owner.get_stored_response(prev_response_id)
            if stored_prev is None:
                self._reject_responses_request(
                    started,
                    body,
                    f"Previous response '{prev_response_id}' not found or expired.",
                    status=404,
                    model_name=model_name,
                    param="previous_response_id",
                    code="response_not_found",
                )
                return None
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
            self._reject_responses_request(
                started,
                body,
                str(exc),
                model_name=model_name,
                param="input",
                code="invalid_input",
            )
            return None

        max_tokens: int | None = None
        num_ctx = 4096
        if "max_output_tokens" in body and body.get("max_output_tokens") is not None:
            raw_mt = body.get("max_output_tokens")
            if isinstance(raw_mt, bool) or not isinstance(raw_mt, int) or raw_mt <= 0:
                self._reject_responses_request(
                    started,
                    body,
                    "Invalid parameter: 'max_output_tokens' must be a positive integer.",
                    model_name=model_name,
                    param="max_output_tokens",
                    code="invalid_max_output_tokens",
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

        prompt_text = _format_openai_messages_to_prompt(ollama_messages)
        return {
            "model_name": model_name,
            "prev_response_id": prev_response_id,
            "instructions": instructions if isinstance(instructions, str) else None,
            "ollama_messages": ollama_messages,
            "passthrough_messages": passthrough_messages,
            "max_tokens": max_tokens,
            "num_ctx": num_ctx,
            "temperature": temperature,
            "top_p": top_p,
            "reasoning_effort": reasoning_effort,
            "tools": _translate_responses_tools(body.get("tools")),
            "tool_choice": _translate_responses_tool_choice(body.get("tool_choice")),
            "response_format": _translate_responses_text_format(body.get("text")),
            "stream": bool(body.get("stream", False)),
            "store": bool(body.get("store", True)),
            "prompt_text": prompt_text,
            "est_input_tokens": max(1, len(prompt_text) // 4),
            "response_id": f"resp_{uuid.uuid4().hex[:24]}",
            "created_at": int(time.time()),
        }

    def _handle_responses(self, started: float, body: dict[str, Any]) -> None:
        req = self._parse_responses_request(started, body)
        if req is None:
            return

        model_name: str = req["model_name"]
        prev_response_id: str | None = req["prev_response_id"]
        instructions: str | None = req["instructions"]
        ollama_messages: list[dict[str, Any]] = req["ollama_messages"]
        passthrough_messages: list[dict[str, Any]] = req["passthrough_messages"]
        max_tokens: int | None = req["max_tokens"]
        num_ctx: int = req["num_ctx"]
        temperature: float = req["temperature"]
        top_p: float | None = req["top_p"]
        reasoning_effort: str = req["reasoning_effort"]
        tools: list[dict[str, Any]] | None = req["tools"]
        tool_choice: Any = req["tool_choice"]
        response_format: dict[str, Any] | None = req["response_format"]
        store: bool = req["store"]
        prompt_text: str = req["prompt_text"]
        est_input_tokens: int = req["est_input_tokens"]
        response_id: str = req["response_id"]
        created_at: int = req["created_at"]

        if req["stream"]:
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
                instructions=instructions,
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
                status_code, err_msg, err_type=err_type, code=err_code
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
            "instructions": instructions,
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
        payload_byte_cap = max(
            256,
            int(getattr(self._owner, "_payload_max_bytes", _OPENAI_PAYLOAD_MAX_BYTES)),
        )

        def _write_raw(frame: bytes) -> None:
            self.wfile.write(frame)
            self.wfile.flush()

        tracker = _ResponsesStreamTracker(
            response_id=response_id,
            created_at=created_at,
            model_name=model_name,
            previous_response_id=previous_response_id,
            instructions=instructions,
            store=store,
            payload_byte_cap=payload_byte_cap,
            write_raw=_write_raw,
        )

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            tracker.disconnected = True
            return

        tracker.write_sse(
            "response.created",
            {
                "type": "response.created",
                "response": tracker.base_skeleton("in_progress", []),
            },
        )
        tracker.write_sse(
            "response.in_progress",
            {
                "type": "response.in_progress",
                "response": tracker.base_skeleton("in_progress", []),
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
                tracker.on_token(str(reply_text or ""))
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
                on_delta=tracker.on_delta,
                abort_fn=lambda: tracker.disconnected,
            )

        err_msg = (
            ""
            if ok
            else str(
                res_obj.get("error") or "Local inference backend returned an error."
            )
        )
        finish_reason = (
            str(
                res_obj.get("finish_reason")
                or ("tool_calls" if tracker.acc_tool_calls else "stop")
            )
            if ok
            else "stop"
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
                max(1, tracker.emitted_chars // 4) if tracker.emitted_chars > 0 else 0
            )
            final_total_tokens = final_input_tokens + final_output_tokens

        usage_obj = {
            "input_tokens": final_input_tokens,
            "output_tokens": final_output_tokens,
            "total_tokens": final_total_tokens,
        }

        if ok:
            tracker.close_all_open_items()
            reconstructed_output, history_tool_calls, acc_text = (
                tracker.build_reconstructed_output()
            )
            final_status = "incomplete" if finish_reason == "length" else "completed"
            final_resp_payload = tracker.base_skeleton(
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
                tool_call_count=len(tracker.acc_tool_calls),
                headers=self.headers,
                request_payload=request_body,
                response_payload=final_resp_payload,
                response_truncated_hint=tracker.stream_truncated,
            )
            if not tracker.disconnected:
                tracker.write_sse(
                    "response.completed",
                    {
                        "type": "response.completed",
                        "response": final_resp_payload,
                    },
                )
        else:
            acc_text = "".join(tracker.acc_content_parts)
            failed_resp = tracker.base_skeleton(
                status="failed",
                output=[],
                usage=usage_obj,
                output_text=acc_text,
                error_obj={"code": "backend_error", "message": err_msg},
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
                response_truncated_hint=tracker.stream_truncated,
            )
            if not tracker.disconnected:
                tracker.write_sse(
                    "response.failed",
                    {"type": "response.failed", "response": failed_resp},
                )
