# ruff: noqa: E402
"""OpenAI /v1/embeddings and /v1/chat/completions handlers for OpenAILocalHandler."""

from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _OPENAI_PAYLOAD_MAX_BYTES,
    _ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY,
    _execute_local_ollama_chat,
    _execute_local_ollama_embeddings,
    _execute_local_ollama_query,
    _prepare_openai_chat_messages,
)
from .inference_params import _sanitize_reasoning_effort
from .logging_store import _log
from .openai_local_translators import _format_openai_messages_to_prompt


class _OpenAILocalChatMixin:
    """Mixin implementing OpenAI embeddings and chat completion handlers."""

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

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

    def _parse_chat_completions_request(
        self, started: float, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Validate and parse POST /v1/chat/completions parameters, sending 400 on failure."""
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
            return None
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
            return None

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
            return None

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
        raw_top_p = body.get("top_p")
        if raw_top_p is not None:
            try:
                top_p = max(0.0, min(1.0, float(raw_top_p)))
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
        raw_seed = body.get("seed")
        if raw_seed is not None and not isinstance(raw_seed, bool):
            try:
                seed = int(raw_seed)
            except (TypeError, ValueError):
                _log.debug("_handle_chat_completions: ignoring invalid seed")

        presence_penalty: float | None = None
        raw_pp = body.get("presence_penalty")
        if raw_pp is not None:
            try:
                presence_penalty = max(-2.0, min(2.0, float(raw_pp)))
            except (TypeError, ValueError):
                _log.debug(
                    "_handle_chat_completions: ignoring invalid presence_penalty"
                )

        frequency_penalty: float | None = None
        raw_fp = body.get("frequency_penalty")
        if raw_fp is not None:
            try:
                frequency_penalty = max(-2.0, min(2.0, float(raw_fp)))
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
        return {
            "model_name": model_name,
            "messages": messages,
            "ollama_messages": ollama_messages,
            "passthrough_messages": passthrough_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "num_ctx": num_ctx,
            "top_p": top_p,
            "stop": stop,
            "seed": seed,
            "presence_penalty": presence_penalty,
            "frequency_penalty": frequency_penalty,
            "tools": tools,
            "tool_choice": tool_choice,
            "response_format": response_format,
            "reasoning_effort": reasoning_effort,
            "include_usage": bool(
                stream_options and stream_options.get("include_usage")
            ),
            "stream": bool(body.get("stream", False)),
        }

    def _handle_chat_completions(self, started: float, body: dict[str, Any]) -> None:
        parsed = self._parse_chat_completions_request(started, body)
        if parsed is None:
            return
        model_name = parsed["model_name"]
        messages = parsed["messages"]
        ollama_messages = parsed["ollama_messages"]
        passthrough_messages = parsed["passthrough_messages"]
        temperature = parsed["temperature"]
        max_tokens = parsed["max_tokens"]
        num_ctx = parsed["num_ctx"]
        top_p = parsed["top_p"]
        stop = parsed["stop"]
        seed = parsed["seed"]
        presence_penalty = parsed["presence_penalty"]
        frequency_penalty = parsed["frequency_penalty"]
        tools = parsed["tools"]
        tool_choice = parsed["tool_choice"]
        response_format = parsed["response_format"]
        reasoning_effort = parsed["reasoning_effort"]
        include_usage = parsed["include_usage"]
        stream = parsed["stream"]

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

    def _finalize_streaming_completion(
        self,
        *,
        started: float,
        completion_id: str,
        created_ts: int,
        model_name: str,
        prompt_tokens: int,
        include_usage: bool,
        request_body: dict[str, Any] | None,
        ok: bool,
        res_obj: dict[str, Any],
        disconnected: list[bool],
        emitted_chars: list[int],
        emitted_tool_calls: list[bool],
        acc_content_parts: list[str],
        acc_tool_calls: dict[int, dict[str, Any]],
        stream_truncated: list[bool],
        write_sse_chunk: Any,
        on_token: Any,
        on_delta: Any,
    ) -> None:
        """Emit terminal SSE frames, record telemetry log, and close stream."""
        err_msg = ""
        finish_reason = "stop"
        if ok:
            full_text = str(res_obj.get("content") or "")
            tool_calls = res_obj.get("tool_calls") or []
            if emitted_chars[0] == 0 and full_text:
                on_token(full_text)
            if not emitted_tool_calls[0] and tool_calls:
                on_delta(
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
                write_sse_chunk(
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
                write_sse_chunk(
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
                    write_sse_chunk(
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

        self._finalize_streaming_completion(
            started=started,
            completion_id=completion_id,
            created_ts=created_ts,
            model_name=model_name,
            prompt_tokens=prompt_tokens,
            include_usage=include_usage,
            request_body=request_body,
            ok=ok,
            res_obj=res_obj,
            disconnected=disconnected,
            emitted_chars=emitted_chars,
            emitted_tool_calls=emitted_tool_calls,
            acc_content_parts=acc_content_parts,
            acc_tool_calls=acc_tool_calls,
            stream_truncated=stream_truncated,
            write_sse_chunk=_write_sse_chunk,
            on_token=_on_token,
            on_delta=_on_delta,
        )
