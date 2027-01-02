"""Internal inference submodule for research.local_sidecars."""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from research import (
    ingest,
    net_guard,  # noqa: F401
)
from research._local_sidecars_pkg.catalog import (
    LOCAL_IMAGE_MODEL_CATALOG,
    _get_pai_home,
    _validate_loopback_url,
    find_llama_server_binary,
    find_sd_cpp_binary,
)
from research._local_sidecars_pkg.hardware import (
    assess_model_hardware_fit,
    check_runtime_admission,
    probe_hardware_fit_inputs,
)
from research.gguf_utils import (
    _GGUF_QUANT_RE as _GGUF_QUANT_RE,
)
from research.gguf_utils import (
    _GGUF_SHARD_STEM_RE as _GGUF_SHARD_STEM_RE,
)
from research.gguf_utils import (
    GGUF_SHARD_RE as GGUF_SHARD_RE,
)
from research.gguf_utils import (
    GGUFBundle as GGUFBundle,
)
from research.gguf_utils import (
    _iter_safe_gguf_files as _iter_safe_gguf_files,
)
from research.gguf_utils import (
    _normalize_gguf_base_name as _normalize_gguf_base_name,
)
from research.gguf_utils import (
    _select_companion_mmproj as _select_companion_mmproj,
)
from research.gguf_utils import (
    _walk_safe_gguf_files as _walk_safe_gguf_files,
)
from research.gguf_utils import (
    group_gguf_bundles as group_gguf_bundles,
)
from research.gguf_utils import (
    parse_gguf_quantization as parse_gguf_quantization,
)
from research.reasoning_effort import (
    is_unsupported_reasoning_param_error,
    normalize_openai_reasoning_effort,
)
from research.subprocess_win32 import no_window_kwargs

_log = logging.getLogger("research.local_sidecars")


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


class _SidecarInferenceMixin:
    """LLM completion, embeddings, and sd.cpp image generation mixin for SidecarRuntimeManager."""

    if TYPE_CHECKING:
        llama_endpoint: str
        _llama_lock: threading.RLock
        _llama_proc: Any
        _llama_model_path: str | None
        _llama_port: int
        _llama_ctx_size: int
        _llama_last_used: float
        _active_requests: int
        _idle_reaper_started: bool
        _last_ensure_error: str
        _last_loaded_draft_path: str | None
        _last_n_gpu_layers: int | None
        _last_batch_size: int | None
        _last_ubatch_size: int | None
        _last_flash_attn: bool | None
        _last_kv_cache_type: str | None
        _last_threads: int | None
        _last_speculative_enabled: bool

        def _active_llama_request(self) -> Any: ...
        def ensure_llama_server(
            self, *args: Any, **kwargs: Any
        ) -> tuple[bool, str]: ...
        def is_llama_server_running(self, timeout: float = 0.8) -> bool: ...
        def stop_llama_server(self) -> None: ...
        def list_installed_gguf_models(self) -> list[dict[str, Any]]: ...
        def list_installed_local_image_models(self) -> list[dict[str, Any]]: ...
        def get_llama_runtime_telemetry(
            self, *args: Any, **kwargs: Any
        ) -> dict[str, Any]: ...

    @staticmethod
    def _extract_first_choice(payload: Any) -> dict[str, Any]:
        """Safely extracts the first choice dict from an OpenAI-compatible payload."""
        if not isinstance(payload, dict):
            return {}
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return {}
        first = choices[0]
        return first if isinstance(first, dict) else {}

    @staticmethod
    def _clamp_prompt_for_ctx(prompt: str, max_chars: int = 9200) -> str:
        text = (prompt or "").strip()
        if len(text) <= max_chars:
            return text
        head = max_chars // 3
        tail = max_chars - head - 32
        return text[:head] + "\n...[context truncated for KV fit]...\n" + text[-tail:]

    def query_llama_cpp(
        self,
        prompt: str,
        model_name: str = "ternary-bonsai-2.5-27b-q2_0",
        temperature: float = 0.3,
        max_tokens: int = 2400,
        min_p: float | None = None,
        timeout: float = 45.0,
        on_token: Any | None = None,
        on_reasoning: Any | None = None,
        abort_fn: Any | None = None,
        metrics_out: dict[str, Any] | None = None,
        model_path: Path | None = None,
        mmproj_path: Path | None = None,
        top_p: float | None = None,
        repeat_penalty: float | None = None,
        top_k: int | None = None,
        seed: int | None = None,
        stop: list[str] | None = None,
        reasoning_effort: str | None = None,
    ) -> tuple[bool, str]:
        """Queries loopback llama.cpp via SSE streaming with per-token stall tolerance & 503/500 resilience."""
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/chat/completions"
        ok_up, msg_up = self._ensure_llama_server_for_model(
            model_name,
            timeout=50.0,
            model_path=model_path,
            mmproj_path=mmproj_path,
        )
        if not ok_up:
            return False, msg_up

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        safe_max_tokens = 2400
        if (
            max_tokens is not None
            and not isinstance(max_tokens, bool)
            and not (isinstance(max_tokens, float) and not math.isfinite(max_tokens))
        ):
            try:
                m_val = int(max_tokens)
                if m_val > 0:
                    safe_max_tokens = max(1, min(m_val, 32768))
            except (TypeError, ValueError, OverflowError):
                safe_max_tokens = 2400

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

        safe_min_p: float | None = None
        if min_p is not None and not isinstance(min_p, bool):
            try:
                mp_val = float(min_p)
                if math.isfinite(mp_val):
                    safe_min_p = round(max(0.0, min(1.0, mp_val)), 4)
            except (TypeError, ValueError, OverflowError):
                safe_min_p = None

        safe_repeat_penalty: float | None = None
        if repeat_penalty is not None and not isinstance(repeat_penalty, bool):
            try:
                rp_val = float(repeat_penalty)
                if math.isfinite(rp_val):
                    safe_repeat_penalty = round(max(0.5, min(2.0, rp_val)), 4)
            except (TypeError, ValueError, OverflowError):
                safe_repeat_penalty = None

        safe_top_k: int | None = None
        if (
            top_k is not None
            and not isinstance(top_k, bool)
            and not (isinstance(top_k, float) and not math.isfinite(top_k))
        ):
            try:
                tk_val = int(top_k)
                if tk_val >= 1:
                    safe_top_k = min(tk_val, 1000)
            except (TypeError, ValueError, OverflowError):
                safe_top_k = None

        safe_seed: int | None = None
        if (
            seed is not None
            and not isinstance(seed, bool)
            and not (isinstance(seed, float) and not math.isfinite(seed))
        ):
            try:
                sd_val = int(seed)
                if -(2**63) <= sd_val <= (2**63 - 1):
                    safe_seed = sd_val
            except (TypeError, ValueError, OverflowError):
                safe_seed = None

        safe_stop: list[str] | None = None
        if isinstance(stop, (list, tuple)):
            cleaned_stops: list[str] = []
            for item in stop:
                if isinstance(item, str):
                    seq = item.strip()[:64]
                    if seq:
                        cleaned_stops.append(seq)
                        if len(cleaned_stops) >= 8:
                            break
            if cleaned_stops:
                safe_stop = cleaned_stops
        safe_reasoning_effort = normalize_openai_reasoning_effort(reasoning_effort)
        stripped_reasoning_effort = False

        cur_prompt = self._clamp_prompt_for_ctx(prompt, max_chars=9200)
        trimmed_on_err = False
        per_token_timeout = 45.0
        if timeout is not None and not isinstance(timeout, bool):
            try:
                to_val = float(timeout)
                if math.isfinite(to_val):
                    per_token_timeout = max(20.0, min(to_val, 60.0))
            except (TypeError, ValueError, OverflowError):
                per_token_timeout = 45.0

        with self._active_llama_request():
            for attempt in range(4):
                if isinstance(metrics_out, dict):
                    metrics_out.clear()
                payload: dict[str, Any] = {
                    "model": model_name,
                    "messages": [{"role": "user", "content": cur_prompt}],
                    "temperature": safe_temp,
                    "max_tokens": safe_max_tokens,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                if safe_top_p is not None:
                    payload["top_p"] = safe_top_p
                if safe_min_p is not None:
                    payload["min_p"] = safe_min_p
                if safe_repeat_penalty is not None:
                    payload["repeat_penalty"] = safe_repeat_penalty
                if safe_top_k is not None:
                    payload["top_k"] = safe_top_k
                if safe_seed is not None:
                    payload["seed"] = safe_seed
                if safe_stop:
                    payload["stop"] = safe_stop
                if safe_reasoning_effort is not None and not stripped_reasoning_effort:
                    payload["reasoning_effort"] = safe_reasoning_effort
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                pieces: list[str] = []
                reasoning_pieces: list[str] = []
                captured_timings: dict[str, Any] | None = None
                captured_usage: dict[str, Any] | None = None
                t_start = time.monotonic()
                first_token_ts: float | None = None
                try:
                    with opener.open(req, timeout=per_token_timeout) as resp:
                        hdrs = getattr(resp, "headers", None) or {}
                        ctype = str(hdrs.get("Content-Type") or "").lower()
                        if ("event-stream" in ctype or not ctype) and hasattr(
                            resp, "readline"
                        ):
                            while True:
                                if callable(abort_fn) and abort_fn():
                                    return False, "Generation cancelled by user"
                                raw_line = resp.readline()
                                if not raw_line:
                                    break
                                line = raw_line.decode(
                                    "utf-8", errors="replace"
                                ).strip()
                                if not line:
                                    continue
                                if line.startswith("{"):
                                    obj = json.loads(line)
                                    if isinstance(obj, dict):
                                        if isinstance(obj.get("timings"), dict):
                                            captured_timings = obj["timings"]
                                        if isinstance(obj.get("usage"), dict):
                                            captured_usage = obj["usage"]
                                    ch0 = self._extract_first_choice(obj)
                                    msg_obj = _as_dict(ch0.get("message"))
                                    full_c = msg_obj.get("content") or ""
                                    full_r = msg_obj.get("reasoning_content") or ""
                                    if full_c:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(full_c)
                                    if full_r:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        reasoning_pieces.append(full_r)
                                    break
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data_str)
                                    if isinstance(ev, dict):
                                        if isinstance(ev.get("timings"), dict):
                                            captured_timings = ev["timings"]
                                        if isinstance(ev.get("usage"), dict):
                                            captured_usage = ev["usage"]
                                    ch0 = self._extract_first_choice(ev)
                                    delta = _as_dict(ch0.get("delta"))
                                    tok = delta.get("content") or ""
                                    rtok = delta.get("reasoning_content") or ""
                                    if tok:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(tok)
                                        if callable(on_token):
                                            try:
                                                on_token(tok)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_token callback error",
                                                    exc_info=True,
                                                )
                                    if rtok:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        reasoning_pieces.append(rtok)
                                        if callable(on_reasoning):
                                            try:
                                                on_reasoning(rtok)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_reasoning callback error",
                                                    exc_info=True,
                                                )
                                    msg_obj = _as_dict(ch0.get("message"))
                                    msg_full = msg_obj.get("content") or ""
                                    if msg_full and not pieces:
                                        if first_token_ts is None:
                                            first_token_ts = time.monotonic()
                                        pieces.append(msg_full)
                                        if callable(on_token):
                                            try:
                                                on_token(msg_full)
                                            except Exception:
                                                _log.debug(
                                                    "query_llama_cpp on_token full-message callback error",
                                                    exc_info=True,
                                                )
                                except Exception:
                                    _log.debug(
                                        "query_llama_cpp SSE chunk parse error",
                                        exc_info=True,
                                    )
                        else:
                            raw_txt = (
                                resp.read(8 * 1024 * 1024)
                                .decode("utf-8", errors="replace")
                                .strip()
                            )
                            if raw_txt.startswith("data:"):
                                for raw_line in raw_txt.splitlines():
                                    line = raw_line.strip()
                                    if not line.startswith("data:"):
                                        continue
                                    data_str = line[5:].strip()
                                    if data_str == "[DONE]":
                                        break
                                    try:
                                        ev = json.loads(data_str)
                                        if isinstance(ev, dict):
                                            if isinstance(ev.get("timings"), dict):
                                                captured_timings = ev["timings"]
                                            if isinstance(ev.get("usage"), dict):
                                                captured_usage = ev["usage"]
                                        ch0 = self._extract_first_choice(ev)
                                        delta = _as_dict(ch0.get("delta"))
                                        tok = delta.get("content") or ""
                                        rtok = delta.get("reasoning_content") or ""
                                        if tok:
                                            if first_token_ts is None:
                                                first_token_ts = time.monotonic()
                                            pieces.append(tok)
                                        if rtok:
                                            if first_token_ts is None:
                                                first_token_ts = time.monotonic()
                                            reasoning_pieces.append(rtok)
                                    except Exception:
                                        _log.debug(
                                            "query_llama_cpp buffered SSE chunk parse error",
                                            exc_info=True,
                                        )
                            elif raw_txt:
                                obj = json.loads(raw_txt)
                                if isinstance(obj, dict):
                                    if isinstance(obj.get("timings"), dict):
                                        captured_timings = obj["timings"]
                                    if isinstance(obj.get("usage"), dict):
                                        captured_usage = obj["usage"]
                                ch0 = self._extract_first_choice(obj)
                                msg_obj = _as_dict(ch0.get("message"))
                                full_c = msg_obj.get("content") or ""
                                full_r = msg_obj.get("reasoning_content") or ""
                                if full_c:
                                    if first_token_ts is None:
                                        first_token_ts = time.monotonic()
                                    pieces.append(full_c)
                                if full_r:
                                    if first_token_ts is None:
                                        first_token_ts = time.monotonic()
                                    reasoning_pieces.append(full_r)

                    wall_elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 2)
                    if isinstance(metrics_out, dict):
                        metrics_out["engine"] = "llama.cpp"
                        metrics_out["model"] = model_name
                        metrics_out["wall_elapsed_ms"] = wall_elapsed_ms
                        if first_token_ts is not None:
                            metrics_out["ttft_ms"] = round(
                                (first_token_ts - t_start) * 1000.0, 2
                            )
                        if captured_timings is not None:
                            metrics_out["timings"] = captured_timings
                        if captured_usage is not None:
                            metrics_out["usage"] = captured_usage

                    self._last_llama_used_ts = time.time()
                    content = "".join(pieces).strip()
                    if content:
                        return True, content
                    reasoning_txt = "".join(reasoning_pieces).strip()
                    if reasoning_txt:
                        return True, reasoning_txt
                    return False, "Empty response from llama-server."
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(1024).decode("utf-8", errors="replace").strip()
                        )
                    except Exception as read_exc:
                        _log.debug("Ignoring HTTP error body read error: %s", read_exc)
                    if exc.code == 503 and attempt < 3:
                        time.sleep(2.5)
                        continue
                    if (
                        safe_reasoning_effort is not None
                        and not stripped_reasoning_effort
                        and is_unsupported_reasoning_param_error(exc.code, err_body)
                    ):
                        stripped_reasoning_effort = True
                        _log.warning(
                            "query_llama_cpp: endpoint rejected reasoning_effort=%r with HTTP 400; retrying once without it",
                            safe_reasoning_effort,
                        )
                        continue
                    if exc.code in (400, 500) and not trimmed_on_err:
                        trimmed_on_err = True
                        cur_prompt = self._clamp_prompt_for_ctx(prompt, max_chars=4800)
                        safe_max_tokens = min(safe_max_tokens, 768)
                        continue
                    detail = f" ({err_body[:180]})" if err_body else ""
                    return (
                        False,
                        f"llama.cpp sidecar query error: HTTP {exc.code}{detail}",
                    )
                except Exception as exc:
                    partial = (
                        "".join(pieces).strip() or "".join(reasoning_pieces).strip()
                    )
                    if len(partial) >= 60:
                        return (
                            True,
                            partial
                            + "\n\n*(Stream ended early after generating partial response)*",
                        )
                    return False, f"llama.cpp sidecar query error: {exc}"
        return False, "llama.cpp sidecar did not return a valid completion."

    def _ensure_llama_server_for_model(
        self,
        model_name: str,
        timeout: float = 50.0,
        model_path: Path | None = None,
        mmproj_path: Path | None = None,
    ) -> tuple[bool, str]:
        """Ensure loopback llama-server is running for the requested GGUF model."""
        resolved_model_path = Path(model_path) if model_path is not None else None
        resolved_mmproj_path = Path(mmproj_path) if mmproj_path is not None else None
        if resolved_model_path is None:
            installed = self.list_installed_gguf_models()
            low_m = (model_name or "").strip().lower()
            matched = next(
                (m for m in installed if m["name"].lower() == low_m),
                installed[0] if installed else None,
            )
            if not matched:
                return (
                    False,
                    f"Model '{model_name}' not installed in ~/.pai/models/gguf/ or indexed watch folders.",
                )
            resolved_model_path = Path(matched["path"])
            if resolved_mmproj_path is None and matched.get("mmproj_path"):
                resolved_mmproj_path = Path(str(matched["mmproj_path"]))
        return self.ensure_llama_server(
            model_path=resolved_model_path,
            mmproj_path=resolved_mmproj_path,
            timeout=timeout,
        )

    def query_llama_cpp_openai_chat(
        self,
        payload: dict[str, Any],
        model_name: str,
        timeout: float = 150.0,
        on_delta: Callable[[dict[str, Any]], None] | None = None,
        abort_fn: Callable[[], bool] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Send a structured OpenAI /v1/chat/completions payload directly to loopback llama-server.

        Preserves full messages, tools, tool_choice, response_format, images, sampling parameters,
        and real token usage without flattening messages or clamping prompt length at 9200 chars.
        """
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/chat/completions"
        ok_up, msg_up = self._ensure_llama_server_for_model(model_name, timeout=50.0)
        if not ok_up:
            status = 404 if "not installed" in msg_up.lower() else 502
            return False, {"error": msg_up, "status": status}

        self._last_llama_used_ts = time.time()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req_payload = dict(payload)
        req_payload["model"] = model_name
        use_stream = bool(req_payload.get("stream", False))
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")
        req_timeout = max(20.0, float(timeout))

        with self._active_llama_request():
            for attempt in range(3):
                req = urllib.request.Request(
                    endpoint,
                    data=req_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                content_pieces: list[str] = []
                tool_calls_by_idx: dict[int, dict[str, Any]] = {}
                finish_reason: str | None = None
                usage: dict[str, int] | None = None
                try:
                    with opener.open(req, timeout=req_timeout) as resp:
                        hdrs = getattr(resp, "headers", None) or {}
                        ctype = str(hdrs.get("Content-Type") or "").lower()
                        if (
                            use_stream
                            and ("event-stream" in ctype or not ctype)
                            and hasattr(resp, "readline")
                        ):
                            while True:
                                if callable(abort_fn) and abort_fn():
                                    return False, {
                                        "error": "Generation cancelled by user",
                                        "status": 499,
                                    }
                                raw_line = resp.readline()
                                if not raw_line:
                                    break
                                line = raw_line.decode(
                                    "utf-8", errors="replace"
                                ).strip()
                                if not line:
                                    continue
                                if line.startswith("{"):
                                    try:
                                        obj = json.loads(line)
                                    except Exception as exc:
                                        _log.debug(
                                            "query_llama_cpp_openai_chat: invalid JSON line: %s",
                                            exc,
                                        )
                                        continue
                                    return True, self._extract_openai_chat_json(obj)
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(data_str)
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: malformed SSE chunk: %s",
                                        exc,
                                    )
                                    continue
                                if isinstance(ev.get("usage"), dict):
                                    u = ev["usage"]
                                    pt = u.get("prompt_tokens")
                                    ct = u.get("completion_tokens")
                                    tt = u.get("total_tokens")
                                    if isinstance(pt, int) and isinstance(ct, int):
                                        usage = {
                                            "prompt_tokens": max(0, pt),
                                            "completion_tokens": max(0, ct),
                                            "total_tokens": max(
                                                0,
                                                tt if isinstance(tt, int) else pt + ct,
                                            ),
                                        }
                                choices = ev.get("choices")
                                if not isinstance(choices, list) or not choices:
                                    continue
                                ch0 = choices[0] if isinstance(choices[0], dict) else {}
                                if ch0.get("finish_reason"):
                                    finish_reason = str(ch0["finish_reason"])
                                delta = ch0.get("delta")
                                if isinstance(delta, dict):
                                    tok = delta.get("content")
                                    if isinstance(tok, str) and tok:
                                        content_pieces.append(tok)
                                    tc_deltas = delta.get("tool_calls")
                                    if isinstance(tc_deltas, list) and tc_deltas:
                                        for tc_d in tc_deltas:
                                            if not isinstance(tc_d, dict):
                                                continue
                                            idx = int(tc_d.get("index", 0))
                                            entry = tool_calls_by_idx.setdefault(
                                                idx,
                                                {
                                                    "id": "",
                                                    "type": "function",
                                                    "function": {
                                                        "name": "",
                                                        "arguments": "",
                                                    },
                                                },
                                            )
                                            if tc_d.get("id"):
                                                entry["id"] = str(tc_d["id"])
                                            if tc_d.get("type"):
                                                entry["type"] = str(tc_d["type"])
                                            fn = tc_d.get("function")
                                            if isinstance(fn, dict):
                                                if fn.get("name"):
                                                    entry["function"]["name"] += str(
                                                        fn["name"]
                                                    )
                                                if fn.get("arguments"):
                                                    entry["function"]["arguments"] += (
                                                        str(fn["arguments"])
                                                    )
                                    if callable(on_delta) and (tok or tc_deltas):
                                        out_delta: dict[str, Any] = {}
                                        if isinstance(tok, str) and tok:
                                            out_delta["content"] = tok
                                        if isinstance(tc_deltas, list) and tc_deltas:
                                            out_delta["tool_calls"] = tc_deltas
                                        try:
                                            on_delta(out_delta)
                                        except Exception as exc:
                                            _log.debug(
                                                "query_llama_cpp_openai_chat: on_delta callback error: %s",
                                                exc,
                                            )
                            self._last_llama_used_ts = time.time()
                            assembled_tcs = [
                                tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)
                            ]
                            final_reason = finish_reason or (
                                "tool_calls" if assembled_tcs else "stop"
                            )
                            return True, {
                                "content": "".join(content_pieces),
                                "tool_calls": assembled_tcs,
                                "finish_reason": final_reason,
                                "usage": usage,
                            }

                        raw_txt = (
                            resp.read(16 * 1024 * 1024)
                            .decode("utf-8", errors="replace")
                            .strip()
                        )
                        obj = json.loads(raw_txt) if raw_txt else {}
                        self._last_llama_used_ts = time.time()
                        result = self._extract_openai_chat_json(obj)
                        if use_stream and callable(on_delta):
                            if result.get("content"):
                                try:
                                    on_delta({"content": result["content"]})
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: on_delta fallback content error: %s",
                                        exc,
                                    )
                            if result.get("tool_calls"):
                                tc_list = [
                                    {"index": idx, **tc}
                                    for idx, tc in enumerate(result["tool_calls"])
                                ]
                                try:
                                    on_delta({"tool_calls": tc_list})
                                except Exception as exc:
                                    _log.debug(
                                        "query_llama_cpp_openai_chat: on_delta fallback tool_calls error: %s",
                                        exc,
                                    )
                        return True, result
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(2048).decode("utf-8", errors="replace").strip()
                        )
                    except Exception as read_exc:
                        _log.debug(
                            "query_llama_cpp_openai_chat: failed reading HTTPError body: %s",
                            read_exc,
                        )
                    if exc.code == 503 and attempt < 2:
                        time.sleep(2.0)
                        continue
                    detail = f" ({err_body[:240]})" if err_body else ""
                    return False, {
                        "error": f"llama.cpp sidecar query error: HTTP {exc.code}{detail}",
                        "status": 400 if exc.code == 400 else 502,
                    }
                except Exception as exc:
                    _log.debug(
                        "query_llama_cpp_openai_chat: request error: %s",
                        exc,
                        exc_info=True,
                    )
                    return False, {
                        "error": f"llama.cpp sidecar query error: {exc}",
                        "status": 502,
                    }
        return False, {
            "error": "llama.cpp sidecar did not return a valid completion.",
            "status": 502,
        }

    @staticmethod
    def _extract_openai_chat_json(obj: dict[str, Any]) -> dict[str, Any]:
        choices = obj.get("choices") if isinstance(obj, dict) else None
        ch0 = (
            choices[0]
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else {}
        )
        msg = _as_dict(ch0.get("message"))
        content = msg.get("content")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = str(content)
        tool_calls = (
            msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
        )
        finish_reason = ch0.get("finish_reason")
        if not finish_reason:
            finish_reason = "tool_calls" if tool_calls else "stop"
        usage: dict[str, int] | None = None
        raw_usage = obj.get("usage") if isinstance(obj, dict) else None
        if isinstance(raw_usage, dict):
            pt = raw_usage.get("prompt_tokens")
            ct = raw_usage.get("completion_tokens")
            tt = raw_usage.get("total_tokens")
            if isinstance(pt, int) and isinstance(ct, int):
                usage = {
                    "prompt_tokens": max(0, pt),
                    "completion_tokens": max(0, ct),
                    "total_tokens": max(0, tt if isinstance(tt, int) else pt + ct),
                }
        return {
            "content": content,
            "tool_calls": tool_calls,
            "finish_reason": str(finish_reason),
            "usage": usage,
        }

    def query_llama_cpp_embeddings(
        self,
        model_name: str,
        inputs: list[str],
        dimensions: int | None = None,
        timeout: float = 120.0,
    ) -> tuple[bool, dict[str, Any]]:
        """Send OpenAI /v1/embeddings request directly to loopback llama-server."""
        endpoint = _validate_loopback_url(self.llama_endpoint) + "/v1/embeddings"
        ok_up, msg_up = self._ensure_llama_server_for_model(model_name, timeout=50.0)
        if not ok_up:
            status = 404 if "not installed" in msg_up.lower() else 502
            return False, {"error": msg_up, "status": status}

        self._last_llama_used_ts = time.time()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req_payload: dict[str, Any] = {
            "model": model_name,
            "input": inputs,
        }
        if dimensions is not None:
            req_payload["dimensions"] = int(dimensions)
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")

        with self._active_llama_request():
            for attempt in range(3):
                req = urllib.request.Request(
                    endpoint,
                    data=req_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "PAI-Sidecar/1.0",
                    },
                    method="POST",
                )
                try:
                    with opener.open(req, timeout=max(20.0, float(timeout))) as resp:
                        raw_txt = (
                            resp.read(16 * 1024 * 1024)
                            .decode("utf-8", errors="replace")
                            .strip()
                        )
                        obj = json.loads(raw_txt) if raw_txt else {}
                    self._last_llama_used_ts = time.time()
                    raw_data = obj.get("data")
                    if not isinstance(raw_data, list):
                        return False, {
                            "error": "llama-server returned malformed embeddings response.",
                            "status": 502,
                        }
                    sorted_data = sorted(
                        (d for d in raw_data if isinstance(d, dict)),
                        key=lambda item: int(item.get("index", 0)),
                    )
                    embeddings: list[list[float]] = []
                    for item in sorted_data:
                        vec = item.get("embedding")
                        if not isinstance(vec, list):
                            return False, {
                                "error": "llama-server returned non-vector embedding.",
                                "status": 502,
                            }
                        float_vec = [float(x) for x in vec]
                        if dimensions is not None and len(float_vec) > dimensions:
                            float_vec = float_vec[:dimensions]
                        embeddings.append(float_vec)
                    raw_usage = _as_dict(obj.get("usage"))
                    pt = raw_usage.get("prompt_tokens")
                    tt = raw_usage.get("total_tokens")
                    if not isinstance(pt, int) or pt < 0:
                        pt = sum(max(1, len(s) // 4) for s in inputs)
                    if not isinstance(tt, int) or tt < 0:
                        tt = pt
                    return True, {
                        "embeddings": embeddings,
                        "prompt_tokens": pt,
                        "total_tokens": tt,
                    }
                except urllib.error.HTTPError as exc:
                    err_body = ""
                    try:
                        err_body = (
                            exc.read(2048).decode("utf-8", errors="replace").strip()
                        )
                    except Exception as read_exc:
                        _log.debug(
                            "query_llama_cpp_embeddings: failed reading HTTPError body: %s",
                            read_exc,
                        )
                    if exc.code == 503 and attempt < 2:
                        time.sleep(2.0)
                        continue
                    detail = f" ({err_body[:240]})" if err_body else ""
                    return False, {
                        "error": f"llama.cpp sidecar embeddings error: HTTP {exc.code}{detail}",
                        "status": 400 if exc.code == 400 else 502,
                    }
                except Exception as exc:
                    _log.debug(
                        "query_llama_cpp_embeddings: request error: %s",
                        exc,
                        exc_info=True,
                    )
                    return False, {
                        "error": f"llama.cpp sidecar embeddings error: {exc}",
                        "status": 502,
                    }
        return False, {
            "error": "llama.cpp sidecar did not return valid embeddings.",
            "status": 502,
        }

    def generate_image_local_sdcpp(
        self,
        prompt: str,
        model_tag: str = "flux-1-schnell-q4",
        timeout: float = 300.0,
    ) -> tuple[bool, str, str | None, str | None]:
        """Runs low-VRAM sequential offline image synthesis via stable-diffusion.cpp `sd-cli`."""
        clean_prompt = re.sub(r"[\x00-\x1f\x7f]", " ", (prompt or "").strip())
        if not clean_prompt:
            return False, "Prompt cannot be empty.", None, None

        bin_path = find_sd_cpp_binary()
        if bin_path is None:
            return (
                False,
                (
                    "stable-diffusion.cpp binary (sd-cli.exe) not found under ~/.pai/bin/stable-diffusion.cpp/. "
                    "Place a stable-diffusion.cpp release binary there or enable Internet for Free Cloud FLUX."
                ),
                None,
                None,
            )

        installed = self.list_installed_local_image_models()
        chosen = next(
            (m for m in installed if m["name"] == model_tag.lower()),
            installed[0] if installed else None,
        )
        if not chosen:
            return (
                False,
                "No local image model found in ~/.pai/models/image/.",
                None,
                None,
            )

        meta = next(
            (m for m in LOCAL_IMAGE_MODEL_CATALOG if m["name"] == chosen["name"]), {}
        )
        steps = int(meta.get("steps", 4))
        width = int(
            meta.get(
                "width",
                1024
                if "flux" in chosen["name"] or "z-image" in chosen["name"]
                else 512,
            )
        )
        height = int(meta.get("height", width))

        images_dir = _get_pai_home() / "generated_images"
        images_dir.mkdir(parents=True, exist_ok=True)
        fname = f"pai_sdcpp_{int(time.time())}.png"
        out_path = images_dir / fname

        model_file = Path(chosen["path"])
        if not model_file.is_file() or ingest._is_symlink_or_reparse(str(model_file)):
            return (
                False,
                "Rejected invalid or symlinked local image model path.",
                None,
                None,
            )

        cfg_scale = str(meta.get("cfg_scale", 1.0))
        is_flux = "flux" in chosen["name"]
        vae_f = clip_f = t5_f = None
        if is_flux:
            parent_dir = model_file.parent
            vae_f = parent_dir / "ae.safetensors"
            clip_f = parent_dir / "clip_l.safetensors"
            t5_f = next(
                (
                    parent_dir / n
                    for n in (
                        "t5xxl_fp8_e4m3fn.safetensors",
                        "t5xxl-Q4_K.gguf",
                        "t5xxl_fp16.safetensors",
                    )
                    if (parent_dir / n).is_file()
                ),
                None,
            )
            missing_parts = []
            if not vae_f.is_file() or ingest._is_symlink_or_reparse(str(vae_f)):
                missing_parts.append("ae.safetensors")
            if not clip_f.is_file() or ingest._is_symlink_or_reparse(str(clip_f)):
                missing_parts.append("clip_l.safetensors")
            if t5_f is None or ingest._is_symlink_or_reparse(str(t5_f)):
                missing_parts.append("t5xxl_fp8_e4m3fn.safetensors")
            if missing_parts:
                return (
                    False,
                    f"Missing required FLUX companion weights ({', '.join(missing_parts)}) in {parent_dir}. Click Install Model on FLUX to complete download.",
                    None,
                    None,
                )

        # Pre-inference reclaim: stop resident llama.cpp/Ollama engines so 100% VRAM + freed RAM go to sd-cli
        try:
            from research.sidecar_memory_hooks import prepare_memory_for_engine_hook

            prepare_memory_for_engine_hook("sd.cpp", sidecar_mgr=self)
        except Exception as exc:
            _log.debug("Ignoring sd.cpp memory hook error: %s", exc)

        adm = check_runtime_admission(
            chosen["name"], float(chosen.get("size_gb") or 4.0), streaming_image=True
        )
        if not adm["allowed"]:
            return False, adm["reason"], None, None

        phys_threads = max(2, min(8, (os.cpu_count() or 4) // 2))
        low_vram_flags = [
            "--offload-to-cpu",
            "--diffusion-fa",
            "--vae-tiling",
            "--threads",
            str(phys_threads),
        ]
        if (adm.get("vram_mb") or 0) <= 8192:
            low_vram_flags.append("--clip-on-cpu")

        if is_flux:
            cmd = [
                str(bin_path),
                "--diffusion-model",
                str(model_file),
                "--vae",
                str(vae_f),
                "--clip_l",
                str(clip_f),
                "--t5xxl",
                str(t5_f),
                "-p",
                clean_prompt,
                "-o",
                str(out_path),
                "--steps",
                str(steps),
                "--cfg-scale",
                cfg_scale,
                "--sampling-method",
                "euler",
                "-W",
                str(width),
                "-H",
                str(height),
                *low_vram_flags,
            ]
        else:
            cmd = [
                str(bin_path),
                "-m",
                str(model_file),
                "-p",
                clean_prompt,
                "-o",
                str(out_path),
                "--steps",
                str(steps),
                "--cfg-scale",
                cfg_scale,
                "-W",
                str(width),
                "-H",
                str(height),
                *low_vram_flags,
            ]
        try:
            proc = subprocess.run(
                cmd,
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "capture_output": True,
                        "text": True,
                        "timeout": timeout,
                    }
                ),
                check=False,
            )
            if proc.returncode != 0 or not out_path.is_file():
                raw_log = (proc.stderr or "") + "\n" + (proc.stdout or "")
                return (
                    False,
                    _format_sdcpp_friendly_error(raw_log, chosen["name"]),
                    None,
                    None,
                )
            img_bytes = out_path.read_bytes()
            if not (
                img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                or img_bytes.startswith(b"\xff\xd8\xff")
            ):
                out_path.unlink(missing_ok=True)
                return (
                    False,
                    "Generated output failed PNG/JPEG header validation.",
                    None,
                    None,
                )
            b64 = base64.b64encode(img_bytes).decode("ascii")
            mime = "image/png" if img_bytes.startswith(b"\x89PNG") else "image/jpeg"
            return True, f"data:{mime};base64,{b64}", str(out_path), fname
        except Exception as exc:
            return (
                False,
                f"Local image generation error: {re.sub(r'[A-Za-z]:\\\\Users\\\\[^\\\\\\s]+', '<user>', str(exc))}",
                None,
                None,
            )

    def sidecar_status_summary(self) -> dict[str, Any]:
        """Returns clean hardware fit + installed binary + model summary for UI & Router."""
        llama_bin = find_llama_server_binary()
        sd_bin = find_sd_cpp_binary()
        ggufs = self.list_installed_gguf_models()
        img_models = self.list_installed_local_image_models()
        avail_ram_mb, vram_mb = probe_hardware_fit_inputs()
        bonsai_fit = assess_model_hardware_fit(
            "ternary-bonsai-2.5-27b-q2_0",
            7.67,
            avail_ram_mb=avail_ram_mb,
            vram_mb=vram_mb,
        ).to_dict()
        flux_fit = assess_model_hardware_fit(
            "flux-1-schnell-q4",
            6.8,
            avail_ram_mb=avail_ram_mb,
            vram_mb=vram_mb,
        ).to_dict()
        return {
            "llama_cpp_available": llama_bin is not None,
            "llama_cpp_running": self.is_llama_server_running(timeout=0.3),
            "sd_cpp_available": sd_bin is not None,
            "installed_gguf": ggufs,
            "installed_local_image": img_models,
            "hardware_fit": {
                "ternary_bonsai_2_5": bonsai_fit,
                "flux_1_schnell_q4": flux_fit,
            },
        }


def _format_sdcpp_friendly_error(raw_log: str, model_tag: str = "") -> str:
    """Extracts user-friendly actionable error from sd-cli output without exposing raw CUDA/DLL paths."""
    txt = (raw_log or "").strip()
    low = txt.lower()
    if (
        "ram graph capacity exceeded" in low
        or "out of memory" in low
        or "bad_alloc" in low
        or "failed to allocate" in low
    ):
        return (
            f"Not enough free memory (RAM/VRAM) to run '{model_tag or 'local image model'}' right now. "
            "Try clicking 'RAM' in the top bar -> 'Optimize & Free Memory Now', switch to lighter 'sd-turbo', "
            "or turn Internet ON to generate via Free Cloud FLUX."
        )
    if "unknown argument" in low or "invalid argument" in low:
        return f"Incompatible runtime option for '{model_tag or 'local image model'}'. Try updating or reinstalling the image runtime."
    err_lines = [
        ln.strip()
        for ln in txt.splitlines()
        if ln.strip().startswith("[E]")
        or (
            "error:" in ln.lower()
            and "load_backend" not in ln.lower()
            and "ggml_cuda_init" not in ln.lower()
        )
    ]
    cleaned_line = (
        err_lines[0] if err_lines else "Local image engine stopped unexpectedly."
    )
    cleaned_line = re.sub(r"^\[E\]\s*", "", cleaned_line)
    cleaned_line = re.sub(
        r"\s*---\s*[A-Za-z0-9_.-]+\.(?:cpp|hpp):\d+$", "", cleaned_line
    )
    cleaned_line = re.sub(
        r"(?:[A-Za-z]:)?(?:\\\\|/)?(?:Users|home)(?:\\\\|/)[^\\\\/\s]+",
        "<user>",
        cleaned_line,
    )
    return f"Could not generate image with '{model_tag or 'local engine'}': {cleaned_line[:180]}"
