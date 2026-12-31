# ruff: noqa: E402
"""Local Ollama & llama-server sidecar query, embedding, failover, and fusion execution."""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

sys.dont_write_bytecode = True

from .inference_params import (
    _build_provider_reasoning_params,
    _is_gguf_sidecar_model,
    _is_headroom_or_sidecar_failure,
    _is_ollama_bool_only_think_error,
    _is_unsupported_reasoning_param_error,
    _map_openai_response_format_to_ollama,
    _safe_nonneg_int,
    _sanitize_bounded_int,
    _sanitize_min_p,
    _sanitize_reasoning_effort,
    _sanitize_repeat_penalty,
    _sanitize_response_format,
    _sanitize_seed,
    _sanitize_stop_sequences,
    _sanitize_temperature,
    _sanitize_top_k,
    _sanitize_top_p,
)
from .lazy import (
    OLLAMA_LOOPBACK_ENDPOINT,
    _open_ollama_loopback,
    append_log,
    check_runtime_admission,
    fetch_ollama_tags,
    is_cloud_model,
    memory_optimizer,
    resolve_local_virtual_model,
)
from .local_inference_chat import _execute_local_ollama_chat
from .logging_store import Path, _log
from .models_ollama import ensure_ollama_server
from .singletons import _get_active_sidecar_manager, _gguf_indexer

_OLLAMA_METRIC_KEYS = (
    "eval_count",
    "eval_duration",
    "prompt_eval_count",
    "prompt_eval_duration",
    "load_duration",
    "total_duration",
)


def _record_ollama_query_metrics(
    metrics_out: dict[str, Any] | None,
    model_name: str,
    done_obj: dict[str, Any],
    t_start: float,
    *,
    streamed: bool,
    first_token_ts: float | None = None,
) -> None:
    """Populate metrics_out dict from an Ollama /api/generate completion payload."""
    if not isinstance(metrics_out, dict):
        return
    metrics_out["engine"] = "ollama"
    metrics_out["model"] = model_name
    metrics_out["streamed"] = streamed
    metrics_out["wall_elapsed_ms"] = round((time.monotonic() - t_start) * 1000.0, 2)
    if streamed and first_token_ts is not None:
        metrics_out["ttft_ms"] = round((first_token_ts - t_start) * 1000.0, 2)
    for mk in _OLLAMA_METRIC_KEYS:
        if mk in done_obj and done_obj[mk] is not None:
            metrics_out[mk] = done_obj[mk]
    raw_done_reason = str(done_obj.get("done_reason") or "").strip().lower()
    if raw_done_reason:
        metrics_out["done_reason"] = raw_done_reason
    metrics_out["finish_reason"] = "length" if raw_done_reason == "length" else "stop"


def _execute_llama_cpp_query(
    active_sc: Any,
    matched_gguf: dict[str, Any] | None,
    model_name: str,
    prompt: str,
    *,
    safe_temp: float,
    safe_num_ctx: int,
    safe_top_p: float | None,
    safe_max_tokens: int | None,
    safe_response_format: dict[str, Any] | None,
    safe_repeat_penalty: float | None,
    safe_min_p: float | None,
    safe_top_k: int | None,
    safe_seed: int | None,
    safe_stop: list[str] | None,
    safe_reasoning_effort: str,
    timeout: float,
    on_token: Any | None,
    abort_fn: Any | None,
    metrics_out: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Run a single-prompt query against the llama.cpp sidecar."""
    m_path = (
        Path(matched_gguf["path"])
        if matched_gguf and matched_gguf.get("path")
        else None
    )
    mm_path = (
        Path(matched_gguf["mmproj_path"])
        if matched_gguf and matched_gguf.get("mmproj_path")
        else None
    )
    llama_max_tokens = (
        min(safe_max_tokens, 32768)
        if safe_max_tokens is not None
        else min(1200, max(512, safe_num_ctx // 2))
    )
    if safe_response_format is not None:
        chat_msg = [{"role": "user", "content": prompt}]

        def _delta_to_token(delta_obj: Any) -> None:
            if not callable(on_token):
                return
            piece = (
                delta_obj.get("content") or ""
                if isinstance(delta_obj, dict)
                else str(delta_obj or "")
            )
            if piece:
                on_token(piece)

        ok_c, res_c = _execute_local_ollama_chat(
            model_name=model_name,
            ollama_messages=chat_msg,
            passthrough_messages=chat_msg,
            temperature=safe_temp,
            num_ctx=safe_num_ctx,
            max_tokens=llama_max_tokens,
            top_p=safe_top_p,
            repeat_penalty=safe_repeat_penalty,
            min_p=safe_min_p,
            top_k=safe_top_k,
            seed=safe_seed,
            stop=safe_stop,
            response_format=safe_response_format,
            reasoning_effort=safe_reasoning_effort,
            stream=callable(on_token),
            timeout=timeout,
            on_delta=_delta_to_token if callable(on_token) else None,
            abort_fn=abort_fn,
        )
        if ok_c and isinstance(res_c, dict):
            if isinstance(metrics_out, dict):
                metrics_out["engine"] = "llama.cpp"
                metrics_out["model"] = model_name
                metrics_out["finish_reason"] = (
                    str(res_c.get("finish_reason") or "stop").strip().lower()
                )
            return True, str(res_c.get("content") or "")
        err_detail = (
            str(res_c.get("error") or "llama-server structured output failed")
            if isinstance(res_c, dict)
            else str(res_c or "llama-server structured output failed")
        )
        return False, err_detail

    ok_lc, text_lc = active_sc.query_llama_cpp(
        prompt=prompt,
        model_name=model_name,
        temperature=safe_temp,
        max_tokens=llama_max_tokens,
        min_p=safe_min_p,
        timeout=timeout,
        on_token=on_token,
        abort_fn=abort_fn,
        metrics_out=metrics_out,
        model_path=m_path,
        mmproj_path=mm_path,
        top_p=safe_top_p,
        repeat_penalty=safe_repeat_penalty,
        top_k=safe_top_k,
        seed=safe_seed,
        stop=safe_stop,
        reasoning_effort=safe_reasoning_effort,
    )
    if ok_lc and isinstance(metrics_out, dict) and not metrics_out.get("finish_reason"):
        raw_usage_m = metrics_out.get("usage")
        usage_m: dict[str, Any] = raw_usage_m if isinstance(raw_usage_m, dict) else {}
        raw_timings_m = metrics_out.get("timings")
        timings_m: dict[str, Any] = (
            raw_timings_m if isinstance(raw_timings_m, dict) else {}
        )
        comp_n = _safe_nonneg_int(usage_m.get("completion_tokens"))
        if comp_n is None:
            comp_n = _safe_nonneg_int(timings_m.get("predicted_n"))
        if comp_n is not None and llama_max_tokens > 0 and comp_n >= llama_max_tokens:
            metrics_out["finish_reason"] = "length"
        else:
            metrics_out["finish_reason"] = "stop"
    return ok_lc, text_lc


def _read_ollama_generate_stream(
    resp: Any,
    model_name: str,
    t_start: float,
    on_token: Any | None,
    abort_fn: Any | None,
    metrics_out: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Read an Ollama /api/generate NDJSON stream and record metrics."""
    chunks: list[str] = []
    done_obj: dict[str, Any] = {}
    first_token_ts: float | None = None
    while True:
        if callable(abort_fn) and abort_fn():
            return False, "Generation cancelled by user"
        raw_ln = resp.readline()
        if not raw_ln:
            break
        ln = raw_ln.decode("utf-8", errors="replace").strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except Exception:
            _log.debug(
                "_execute_local_ollama_query stream line JSON parse failed",
                exc_info=True,
            )
            continue
        tok = obj.get("response") or ""
        if tok:
            if first_token_ts is None:
                first_token_ts = time.monotonic()
            chunks.append(tok)
            if on_token is not None:
                try:
                    on_token(tok)
                except Exception:
                    _log.debug(
                        "_execute_local_ollama_query (line 3091) suppressed exception",
                        exc_info=True,
                    )
        if obj.get("done"):
            done_obj = obj
            break
    _record_ollama_query_metrics(
        metrics_out,
        model_name,
        done_obj,
        t_start,
        streamed=True,
        first_token_ts=first_token_ts,
    )
    return True, "".join(chunks)


def _execute_local_ollama_query(
    model_name: str,
    prompt: str,
    temperature: float = 0.3,
    images: list[str] | None = None,
    num_ctx: int | None = 4096,
    timeout: float = 150.0,
    on_token: Any | None = None,
    abort_fn: Any | None = None,
    metrics_out: dict[str, Any] | None = None,
    top_p: float | None = None,
    max_tokens: int | None = None,
    response_format: dict[str, Any] | None = None,
    repeat_penalty: float | None = None,
    min_p: float | None = None,
    top_k: int | None = None,
    seed: int | None = None,
    stop: list[str] | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str]:
    """Execute inference against local Ollama server on 127.0.0.1:11434 or llama.cpp sidecar for GGUF models."""
    low_m = (model_name or "").strip().lower()
    active_sc = _get_active_sidecar_manager()
    adm = check_runtime_admission(model_name, size_gb=0.0)
    if not adm["allowed"]:
        return False, adm["reason"]
    recommended_ctx = max(1, int(adm["recommended_ctx_size"]))
    safe_temp = _sanitize_temperature(temperature, default=0.3)
    safe_top_p = _sanitize_top_p(top_p, default=None)
    safe_max_tokens = _sanitize_bounded_int(max_tokens, cap=131072, default=None)
    safe_response_format = (
        _sanitize_response_format(response_format)
        if response_format is not None
        else None
    )
    safe_repeat_penalty = _sanitize_repeat_penalty(repeat_penalty, default=None)
    safe_min_p = _sanitize_min_p(min_p, default=None)
    safe_top_k = _sanitize_top_k(top_k, default=None)
    safe_seed = _sanitize_seed(seed, default=None)
    safe_stop = _sanitize_stop_sequences(stop)
    safe_reasoning_effort = _sanitize_reasoning_effort(reasoning_effort, default="auto")
    requested_ctx = _sanitize_bounded_int(num_ctx, cap=262144, default=None)
    safe_num_ctx = (
        min(requested_ctx, recommended_ctx)
        if requested_ctx is not None
        else recommended_ctx
    )
    gguf_models = active_sc.list_installed_gguf_models()
    matched_gguf = next((m for m in gguf_models if m["name"].lower() == low_m), None)
    preferred_rt = _gguf_indexer.get_model_runtime(low_m, default="llama.cpp")
    use_llama_cpp = low_m.startswith("ternary-bonsai") or (
        matched_gguf is not None and preferred_rt != "ollama"
    )
    if use_llama_cpp:
        return _execute_llama_cpp_query(
            active_sc,
            matched_gguf,
            model_name,
            prompt,
            safe_temp=safe_temp,
            safe_num_ctx=safe_num_ctx,
            safe_top_p=safe_top_p,
            safe_max_tokens=safe_max_tokens,
            safe_response_format=safe_response_format,
            safe_repeat_penalty=safe_repeat_penalty,
            safe_min_p=safe_min_p,
            safe_top_k=safe_top_k,
            safe_seed=safe_seed,
            safe_stop=safe_stop,
            safe_reasoning_effort=safe_reasoning_effort,
            timeout=timeout,
            on_token=on_token,
            abort_fn=abort_fn,
            metrics_out=metrics_out,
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
            "_execute_local_ollama_query (line 3039) suppressed exception",
            exc_info=True,
        )
    if not ollama_online:
        server_ok = ensure_ollama_server(timeout=8.0)
        if server_ok is False:
            return (
                False,
                "Local AI service (Ollama) is not running on 127.0.0.1:11434 and could not be started automatically. "
                "Please ensure Ollama is running, or switch to a Cloud AI model in the Cloud AI tab.",
            )
    ollama_url = "http://127.0.0.1:11434/api/generate"
    use_stream = callable(on_token)
    options: dict[str, Any] = {
        "temperature": safe_temp,
        "num_ctx": safe_num_ctx,
    }
    if safe_top_p is not None:
        options["top_p"] = safe_top_p
    if safe_max_tokens is not None:
        options["num_predict"] = safe_max_tokens
    if safe_repeat_penalty is not None:
        options["repeat_penalty"] = safe_repeat_penalty
    if safe_min_p is not None:
        options["min_p"] = safe_min_p
    if safe_top_k is not None:
        options["top_k"] = safe_top_k
    if safe_seed is not None:
        options["seed"] = safe_seed
    if safe_stop:
        options["stop"] = safe_stop
    payload: dict[str, Any] = {
        "model": model_name,
        "prompt": prompt,
        "stream": use_stream,
        "options": options,
    }
    ollama_fmt = _map_openai_response_format_to_ollama(safe_response_format)
    if ollama_fmt is not None:
        payload["format"] = ollama_fmt
    ollama_reasoning = _build_provider_reasoning_params(safe_reasoning_effort, "ollama")
    if ollama_reasoning:
        payload.update(ollama_reasoning)
    if images:
        payload["images"] = images

    think_bool_fallback_done = False
    think_stripped = False
    attempt = 0
    while attempt < 2:
        req_data = json.dumps(payload).encode("utf-8")
        if isinstance(metrics_out, dict):
            metrics_out.clear()
        req = urllib.request.Request(
            ollama_url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        t_start = time.monotonic()
        try:
            with _open_ollama_loopback(req, timeout=timeout) as resp:
                if use_stream and hasattr(resp, "readline"):
                    return _read_ollama_generate_stream(
                        resp, model_name, t_start, on_token, abort_fn, metrics_out
                    )
                d = json.loads(resp.read().decode("utf-8"))
                _record_ollama_query_metrics(
                    metrics_out, model_name, d, t_start, streamed=False
                )
                return True, d.get("response", "")
        except urllib.error.HTTPError as exc:
            err_detail = ""
            try:
                raw_b = exc.read().decode("utf-8", errors="replace")
                err_detail = json.loads(raw_b).get("error", raw_b)
            except Exception:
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
                    "_execute_local_ollama_query (%s): Ollama rejected string think=%r with HTTP 400; retrying with think=True",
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
                    "_execute_local_ollama_query (%s): Ollama rejected think=%r with HTTP 400; retrying once without think",
                    model_name,
                    dropped_think,
                )
                continue
            if attempt == 1:
                return False, f"Local model error ({model_name}): {err_detail}"
            attempt += 1
            time.sleep(1.0)
        except urllib.error.URLError as exc:
            reason_s = str(exc.reason).strip() if getattr(exc, "reason", None) else ""
            if "timed out" in reason_s.lower():
                return (
                    False,
                    f"Local model connection timed out ({model_name}). The model was loading into memory; please retry in a moment.",
                )
            if attempt == 1:
                return (
                    False,
                    f"Local model connection error ({model_name}): {reason_s or exc}",
                )
            attempt += 1
            time.sleep(1.0)
        except Exception as exc:
            if attempt == 1:
                return False, f"Local model execution error ({model_name}): {exc}"
            attempt += 1
            time.sleep(1.0)
    return False, f"Local model ({model_name}) request failed after retries."


_ORIGINAL_EXECUTE_LOCAL_OLLAMA_QUERY = _execute_local_ollama_query


def _preflight_local_ollama_embeddings(
    model_name: str,
    active_sc: Any,
) -> tuple[bool, dict[str, Any]]:
    """Run memory preparation (co-resident for embedding models), admission check, and daemon ensure."""
    ollama_online = False
    try:
        prep_res = memory_optimizer.prepare_memory_for_engine(
            "ollama",
            sidecar_mgr=active_sc,
            target_model=model_name,
            include_post_telemetry=False,
            allow_embedding_coresidency=memory_optimizer.is_embedding_model_name(
                model_name
            ),
        )
        ollama_online = bool(
            isinstance(prep_res, dict) and prep_res.get("ollama_online")
        )
    except Exception:
        _log.debug(
            "_execute_local_ollama_embeddings: memory_optimizer.prepare_memory_for_engine failed",
            exc_info=True,
        )

    adm = check_runtime_admission(model_name, size_gb=0.0)
    if not adm["allowed"]:
        return False, {"error": adm["reason"], "status": 503}
    if not ollama_online:
        ensure_ollama_server(timeout=8.0)
    return True, {}


def _execute_local_ollama_embeddings(
    model_name: str,
    inputs: list[str],
    dimensions: int | None = None,
    timeout: float = 120.0,
    skip_preflight: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Generate embeddings via Ollama /api/embed (with /api/embeddings 404 fallback) or llama-server."""
    if not skip_preflight:
        active_sc = _get_active_sidecar_manager()
        if _is_gguf_sidecar_model(model_name, active_sc):
            return active_sc.query_llama_cpp_embeddings(
                model_name=model_name,
                inputs=inputs,
                dimensions=dimensions,
                timeout=timeout,
            )

        # Pre-inference memory swapper & runtime admission gate before loading Ollama embedding model
        ok_pre, pre_err = _preflight_local_ollama_embeddings(model_name, active_sc)
        if not ok_pre:
            return False, pre_err

    embed_url = "http://127.0.0.1:11434/api/embed"
    payload: dict[str, Any] = {
        "model": model_name,
        "input": inputs,
    }
    if dimensions is not None:
        payload["dimensions"] = int(dimensions)
    req_data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    try:
        req = urllib.request.Request(
            embed_url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _open_ollama_loopback(req, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        raw_embeddings = d.get("embeddings")
        if not isinstance(raw_embeddings, list):
            return False, {
                "error": "Ollama /api/embed returned malformed embeddings.",
                "status": 502,
            }
        embeddings: list[list[float]] = []
        for vec in raw_embeddings:
            if not isinstance(vec, list):
                return False, {
                    "error": "Ollama /api/embed returned non-vector embedding.",
                    "status": 502,
                }
            float_vec = [float(x) for x in vec]
            if dimensions is not None and len(float_vec) > dimensions:
                float_vec = float_vec[:dimensions]
            embeddings.append(float_vec)
        pt_raw = d.get("prompt_eval_count")
        prompt_tokens = (
            max(0, int(pt_raw))
            if isinstance(pt_raw, int)
            else sum(max(1, len(s) // 4) for s in inputs)
        )
        return True, {
            "embeddings": embeddings,
            "prompt_tokens": prompt_tokens,
            "total_tokens": prompt_tokens,
        }
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            err_detail = ""
            try:
                raw_b = exc.read().decode("utf-8", errors="replace")
                err_detail = json.loads(raw_b).get("error", raw_b)
            except Exception as read_exc:
                _log.debug(
                    "_execute_local_ollama_embeddings: failed reading HTTPError body: %s",
                    read_exc,
                )
                err_detail = str(exc)
            status = (
                404
                if "not found" in str(err_detail).lower()
                else (400 if exc.code == 400 else 502)
            )
            return False, {
                "error": f"Local embeddings error ({model_name}): {err_detail}",
                "status": status,
            }
        # HTTP 404 from /api/embed: check if model not found vs older Ollama lacking /api/embed
        err_404_body = ""
        try:
            err_404_body = exc.read().decode("utf-8", errors="replace")
        except Exception as read_exc:
            _log.debug(
                "_execute_local_ollama_embeddings: failed reading 404 body: %s",
                read_exc,
            )
        if "model" in err_404_body.lower() and "not found" in err_404_body.lower():
            return False, {
                "error": f"Local embeddings error ({model_name}): {err_404_body}",
                "status": 404,
            }
        _log.debug(
            "_execute_local_ollama_embeddings: /api/embed returned 404, falling back to /api/embeddings"
        )
    except urllib.error.URLError as exc:
        reason_s = str(exc.reason).strip() if getattr(exc, "reason", None) else ""
        return False, {
            "error": f"Local embeddings connection error ({model_name}): {reason_s or exc}",
            "status": 502,
        }
    except Exception as exc:
        _log.debug("_execute_local_ollama_embeddings: unexpected error", exc_info=True)
        return False, {
            "error": f"Local embeddings error ({model_name}): {exc}",
            "status": 502,
        }

    # Legacy Ollama fallback: POST /api/embeddings per input string
    legacy_url = "http://127.0.0.1:11434/api/embeddings"
    fallback_embeddings: list[list[float]] = []
    for text in inputs:
        legacy_req = urllib.request.Request(
            legacy_url,
            data=json.dumps(
                {"model": model_name, "prompt": text}, ensure_ascii=False
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _open_ollama_loopback(legacy_req, timeout=timeout) as resp:
                d = json.loads(resp.read().decode("utf-8"))
            vec = d.get("embedding")
            if not isinstance(vec, list):
                return False, {
                    "error": "Ollama /api/embeddings returned malformed embedding.",
                    "status": 502,
                }
            float_vec = [float(x) for x in vec]
            if dimensions is not None and len(float_vec) > dimensions:
                float_vec = float_vec[:dimensions]
            fallback_embeddings.append(float_vec)
        except urllib.error.HTTPError as exc:
            err_detail = ""
            try:
                raw_b = exc.read().decode("utf-8", errors="replace")
                err_detail = json.loads(raw_b).get("error", raw_b)
            except Exception as read_exc:
                _log.debug(
                    "_execute_local_ollama_embeddings(legacy): failed reading HTTPError body: %s",
                    read_exc,
                )
                err_detail = str(exc)
            status = (
                404
                if (exc.code == 404 or "not found" in str(err_detail).lower())
                else 502
            )
            return False, {
                "error": f"Local embeddings error ({model_name}): {err_detail}",
                "status": status,
            }
        except Exception as exc:
            _log.debug(
                "_execute_local_ollama_embeddings(legacy): unexpected error",
                exc_info=True,
            )
            return False, {
                "error": f"Local embeddings error ({model_name}): {exc}",
                "status": 502,
            }

    est_tokens = sum(max(1, len(s) // 4) for s in inputs)
    return True, {
        "embeddings": fallback_embeddings,
        "prompt_tokens": est_tokens,
        "total_tokens": est_tokens,
    }


def _rank_local_fallback_candidates(
    primary_model: str,
    installed_names: list[str],
    has_images: bool = False,
) -> list[str]:
    """Order remaining local models from balanced to fast, skipping vision-only models unless needed."""
    pri_low = (primary_model or "").strip().lower()
    vision_or_img = (
        "llava",
        "moondream",
        "bakllava",
        "minicpm-v",
        "flux",
        "sdxl",
        "sd-",
    )
    remaining: list[str] = []
    seen = {pri_low} if pri_low else set()
    for name in installed_names or []:
        low = (name or "").strip().lower()
        if not low or low in seen:
            continue
        if not has_images and any(v in low for v in vision_or_img):
            continue
        seen.add(low)
        remaining.append(name)

    ordered: list[str] = []
    pool = list(remaining)
    while pool:
        pick = resolve_local_virtual_model("auto", pool)
        if pick in pool:
            ordered.append(pick)
            pool = [x for x in pool if x != pick]
        else:
            ordered.append(pool.pop(0))
    return ordered


def _execute_local_with_failover(
    primary_model: str,
    installed_names: list[str],
    prompt: str,
    *,
    temperature: float = 0.3,
    top_p: float | None = None,
    max_tokens: int | None = None,
    images: list[str] | None = None,
    num_ctx: int = 4096,
    timeout: float = 150.0,
    on_token: Any | None = None,
    on_reset: Any | None = None,
    abort_fn: Any | None = None,
    virtual_route: bool = True,
    metrics_out: dict[str, Any] | None = None,
    response_format: dict[str, Any] | None = None,
    repeat_penalty: float | None = None,
    min_p: float | None = None,
    top_k: int | None = None,
    seed: int | None = None,
    stop: list[str] | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str, str]:
    """Run local inference and seamlessly fail over to fitting models on RAM/VRAM headroom blocks."""
    if isinstance(metrics_out, dict):
        metrics_out.clear()
    ok, res = _execute_local_ollama_query(
        primary_model,
        prompt,
        temperature=temperature,
        top_p=top_p,
        max_tokens=max_tokens,
        images=images,
        num_ctx=num_ctx,
        timeout=timeout,
        on_token=on_token,
        abort_fn=abort_fn,
        metrics_out=metrics_out,
        response_format=response_format,
        repeat_penalty=repeat_penalty,
        min_p=min_p,
        top_k=top_k,
        seed=seed,
        stop=stop,
        reasoning_effort=reasoning_effort,
    )
    if ok:
        return True, res, primary_model
    if callable(abort_fn) and abort_fn():
        return False, res, primary_model

    should_failover = bool(installed_names) and (
        virtual_route or _is_headroom_or_sidecar_failure(res)
    )
    if should_failover:
        candidates = _rank_local_fallback_candidates(
            primary_model,
            installed_names,
            has_images=bool(images),
        )
        for cand in candidates:
            if callable(abort_fn) and abort_fn():
                return False, "Generation cancelled by user", cand
            try:
                if cand.lower().startswith("ternary-bonsai"):
                    adm_c = check_runtime_admission(cand, size_gb=0.0)
                    if not adm_c.get("allowed", True):
                        append_log(
                            f"[Local Failover] Skipping '{cand}' ({str(adm_c.get('reason', 'low headroom'))[:90]})."
                        )
                        continue
            except Exception:
                _log.debug(
                    "_execute_local_with_failover (line 3215) suppressed exception",
                    exc_info=True,
                )
            append_log(
                f"[Local Failover] '{primary_model}' unavailable ({str(res)[:100]}). Falling back to '{cand}'."
            )
            if callable(on_reset):
                try:
                    on_reset()
                except Exception:
                    _log.debug(
                        "_execute_local_with_failover (line 3221) suppressed exception",
                        exc_info=True,
                    )
            if isinstance(metrics_out, dict):
                metrics_out.clear()
            ok_fb, res_fb = _execute_local_ollama_query(
                cand,
                prompt,
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                images=images,
                num_ctx=num_ctx,
                timeout=timeout,
                on_token=on_token,
                abort_fn=abort_fn,
                metrics_out=metrics_out,
                response_format=response_format,
                repeat_penalty=repeat_penalty,
                min_p=min_p,
                top_k=top_k,
                seed=seed,
                stop=stop,
                reasoning_effort=reasoning_effort,
            )
            if ok_fb:
                label = (
                    f"{cand} (headroom fallback from {primary_model})"
                    if cand.lower() != (primary_model or "").lower()
                    else cand
                )
                return True, res_fb, label
            res = res_fb

    if _is_headroom_or_sidecar_failure(res):
        res = (
            f"Not enough free RAM/VRAM right now to load `{primary_model}` ({res}). "
            "Close heavy background apps, pick a smaller local model (such as `qwen3.5:4b` or `llama3.2:3b`), or enable Cloud AI."
        )
    return False, res, primary_model


def run_local_model_fusion(
    fast_model: str,
    smart_model: str,
    prompt: str,
    temperature: float = 0.3,
    num_ctx: int = 4096,
    top_p: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> tuple[bool, str]:
    """
    Execute multi-model fusion using locally installed models:
    1. fast_model (e.g. llama3.2:1b) generates a rapid preliminary response draft.
    2. smart_model (e.g. deepseek-r1:7b) critically analyzes, verifies, and synthesizes the definitive answer.
    """
    ok_fast, fast_text = _execute_local_ollama_query(
        fast_model,
        prompt,
        temperature=temperature,
        num_ctx=num_ctx,
        timeout=90.0,
        top_p=top_p,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )
    if not ok_fast or not fast_text:
        return _execute_local_ollama_query(
            smart_model,
            prompt,
            temperature=temperature,
            num_ctx=num_ctx,
            timeout=180.0,
            top_p=top_p,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )

    synthesis_prompt = (
        f"You are the senior deliberative AI judge in HUGUR Multi-Model Fusion.\n"
        f"A fast assistant model provided the following draft answer:\n"
        f"--- PRELIMINARY DRAFT ---\n{fast_text}\n--- END PRELIMINARY DRAFT ---\n\n"
        f"User Query:\n{prompt}\n\n"
        f"Task: Verify accuracy, correct any factual mistakes or missing details in the draft, "
        f"and output a comprehensive, highly accurate, well-structured final response directly to the user."
    )
    ok_smart, smart_text = _execute_local_ollama_query(
        smart_model,
        synthesis_prompt,
        temperature=0.2,
        num_ctx=num_ctx,
        timeout=180.0,
        top_p=top_p,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )
    if ok_smart and smart_text:
        return True, smart_text
    return True, fast_text


def _estimate_local_model_vram_gb(
    model_name: str, installed_sizes_gb: dict[str, float] | None = None
) -> float:
    """Estimates resident VRAM footprint (GB) for a local Ollama model."""
    if installed_sizes_gb:
        key = model_name.strip().lower()
        if key in installed_sizes_gb and installed_sizes_gb[key] > 0:
            return float(installed_sizes_gb[key]) * 1.2
    m = model_name.lower()
    size_match = re.search(r"(\d+(?:\.\d+)?)b", m)
    if size_match:
        try:
            params_b = float(size_match.group(1))
            return max(1.2, round(params_b * 0.75 + 0.8, 2))
        except ValueError:
            pass
    return 4.5


def _should_queue_local_compare_models(
    models: list[str],
    *,
    vram_free_gb: float | None = None,
    installed_sizes_gb: dict[str, float] | None = None,
) -> bool:
    """Returns True when local Ollama models should run sequentially to avoid GPU VRAM OOM.

    Cloud models never require local serialization. If >= 2 local models are requested,
    checks available GPU VRAM headroom against estimated combined model footprint + 1.5 GB
    safety margin, failing safe to sequential queueing when VRAM headroom cannot be verified.
    """
    local_models = [m for m in models if m and not is_cloud_model(m)]
    if len(local_models) < 2:
        return False

    free_gb = vram_free_gb
    if free_gb is None:
        try:
            try:
                from research.hardware_deep_probe import probe_gpus
            except ImportError:
                from hardware_deep_probe import probe_gpus  # type: ignore[no-redef]
            gpu_info = probe_gpus()
            gpus = gpu_info.get("gpus") if isinstance(gpu_info, dict) else None
            if isinstance(gpus, list) and gpus:
                best_free = 0.0
                for g in gpus:
                    if isinstance(g, dict):
                        fg = g.get("vram_free_gb")
                        if fg is None and g.get("vram_free_mb") is not None:
                            fg = float(g["vram_free_mb"]) / 1024.0
                        if fg is not None:
                            best_free = max(best_free, float(fg))
                if best_free > 0:
                    free_gb = best_free
        except Exception:
            free_gb = None

    if free_gb is None or free_gb <= 0:
        # Fail-safe: unknown or CPU-only GPU VRAM -> serialize local models
        return True

    sizes_map = installed_sizes_gb
    if sizes_map is None:
        sizes_map = {}
        try:
            tags_data = fetch_ollama_tags(OLLAMA_LOOPBACK_ENDPOINT, timeout=1.0)
            for item in tags_data.get("models") or []:
                if isinstance(item, dict) and item.get("name") and item.get("size"):
                    sizes_map[str(item["name"]).strip().lower()] = float(
                        item["size"]
                    ) / (1024.0**3)
        except Exception as exc:
            _log.debug(
                "Failed to fetch Ollama model sizes for compare VRAM estimate: %s",
                exc,
            )

    total_required_gb = (
        sum(_estimate_local_model_vram_gb(m, sizes_map) for m in local_models) + 1.5
    )
    return free_gb < total_required_gb
