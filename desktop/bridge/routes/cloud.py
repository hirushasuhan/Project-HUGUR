# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `cloud` domain namespace."""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..lazy import (
    CLOUD_PROVIDERS,
    LOCAL_IMAGE_MODEL_CATALOG,
    add_configured_model,
    add_provider_key,
    discover_provider_models,
    find_sd_cpp_binary,
    finetune_studio,
    generate_image_cloud,
    get_allowed_loopback_ports,
    get_provider_keys,
    github_tools,
    is_forbidden_loopback_port,
    is_internet_enabled,
    remove_configured_model,
    remove_provider_key,
    test_provider_connection,
    trajectory_evals,
)
from ..logging_store import _log
from ..models_service import _get_active_sidecar_manager
from ..router import RouteContext, RouteRegistry
from ..system_service import (
    _detect_local_audio_capabilities,
    _synthesize_local_speech,
    _transcribe_local_audio,
)


def _get_route_2(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(_detect_local_audio_capabilities())


def _get_route_7(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_get_cloud_config()


def _get_route_29(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    rid = query_params.get("recipe", ["gemma3-270m"])[0] or "gemma3-270m"
    self._send_json(finetune_studio.assess_finetune_readiness(recipe_id=rid))


def _get_route_38(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, **github_tools.get_github_token_status()})


def _get_route_39(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    proj = query_params.get("project_path", [""])[0].strip()
    self._send_json(github_tools.get_git_status_report(proj))


def _get_route_40(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    proj = query_params.get("project_path", [""])[0].strip()
    self._send_json(github_tools.get_github_ci_report(proj))


def _get_route_41(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    proj = query_params.get("project_path", [""])[0].strip()
    self._send_json(github_tools.get_github_prs_report(proj))


def _get_route_49(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    job_q = query_params.get("job_dir", [""])[0].strip()
    if not job_q:
        self._send_json(
            {"success": False, "error": "Missing job_dir parameter"}, status=400
        )
    else:
        ft_root = finetune_studio.get_finetune_root().resolve()
        cand = Path(job_q).resolve()
        if not cand.is_dir() or os.path.commonpath([str(cand), str(ft_root)]) != str(
            ft_root
        ):
            self._send_json(
                {
                    "success": False,
                    "error": "job_dir must reside inside HUGUR finetune root",
                },
                status=403,
            )
        else:
            self._send_json(finetune_studio.read_finetune_telemetry(cand))


def _post_route_100(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body

    b64_audio = body.get("audio_base64") or body.get("audio") or ""
    if not isinstance(b64_audio, str) or not b64_audio.strip():
        self._send_json(
            {"success": False, "error": "Missing audio_base64 payload."},
            status=400,
        )
        return
    if "," in b64_audio:
        b64_audio = b64_audio.split(",", 1)[1]
    try:
        raw_audio = base64.b64decode(b64_audio, validate=True)
    except Exception as exc:
        self._send_json(
            {"success": False, "error": f"Invalid base64 audio payload: {exc}"},
            status=400,
        )
        return
    mime_type = str(body.get("mime_type") or "audio/webm")
    model_size = str(body.get("model") or "base")
    language = str(body.get("language") or "")
    status_code, payload = _transcribe_local_audio(
        raw_audio,
        mime_type=mime_type,
        model_size=model_size,
        language=language,
    )
    self._send_json(payload, status=status_code)
    return


def _post_route_101(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    text_val = body.get("text")
    if not isinstance(text_val, str) or not text_val.strip():
        self._send_json(
            {"success": False, "error": "Missing text to synthesize."},
            status=400,
        )
        return
    voice_val = str(body.get("voice") or "system:default")
    speed_val = body.get("speed", 1.0)
    status_code, wav_bytes, meta = _synthesize_local_speech(
        text_val, voice=voice_val, speed=speed_val
    )
    if status_code == 200 and wav_bytes:
        self._send_bytes(wav_bytes, content_type="audio/wav", status=200)
    else:
        self._send_json(meta, status=status_code)
    return


def _post_route_117(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m_name = body.get("model_name", "").strip()
    p_url = body.get("provider_url", "").strip()
    key = body.get("api_key", "").strip()
    m_type = body.get("model_type", "chat").strip()
    prov = (body.get("provider") or "").strip().lower()
    trust_loopback_port = body.get("trust_loopback_port") is True
    if not prov or prov == "custom":
        try:
            from research.cloud_ai import _infer_provider_from_url

            prov = _infer_provider_from_url(p_url)
        except Exception:
            try:
                from cloud_ai import _infer_provider_from_url

                prov = _infer_provider_from_url(p_url)
            except Exception:
                prov = "custom"
    prov = prov or "custom"
    is_zero = bool(CLOUD_PROVIDERS.get(prov, {}).get("zero_key", False))
    if not key and is_zero:
        key = "zero-key-open"
    if p_url:
        try:
            from urllib.parse import urlsplit as _usplit

            _up = _usplit(p_url)
            if _up.hostname in ("127.0.0.1", "localhost", "::1"):
                _lport = (
                    _up.port
                    if _up.port is not None
                    else (443 if (_up.scheme or "").lower() == "https" else 80)
                )
                _forbid, _forbid_reason = is_forbidden_loopback_port(_lport)
                if _forbid:
                    self._send_json(
                        {"success": False, "error": _forbid_reason},
                        status=403,
                    )
                    return
                if not key and (
                    _lport in get_allowed_loopback_ports() or trust_loopback_port
                ):
                    key = "zero-key-open"
        except Exception:
            _log.debug(
                "PAIBridgeHandler.do_POST /api/cloud/save_model loopback check suppressed exception",
                exc_info=True,
            )
    if m_name and p_url and key:
        try:
            saved = add_configured_model(
                m_name,
                p_url,
                key,
                m_type,
                prov,
                trust_loopback_port=trust_loopback_port,
            )
            safe_model = {k: v for k, v in saved.items() if k != "api_key"}
            safe_model["has_key"] = bool(saved.get("api_key"))
            self._send_json({"success": True, "model": safe_model})
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
    else:
        self._send_json(
            {
                "success": False,
                "error": "Model name, provider URL, and API key are required.",
            },
            status=400,
        )


def _post_route_118(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m_name = str(body.get("model_name") or "").strip()
    if not m_name:
        self._send_json(
            {
                "success": False,
                "model_name": m_name,
                "error": "Model name is required.",
            },
            status=400,
        )
        return
    ok_del = remove_configured_model(m_name)
    if ok_del:
        self._send_json({"success": True, "model_name": m_name})
    else:
        self._send_json(
            {
                "success": False,
                "model_name": m_name,
                "error": f"Configured model '{m_name}' was not found or could not be removed.",
            },
            status=404,
        )


def _post_route_119(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    prov = body.get("provider", "").strip().lower()
    key = (body.get("key") or body.get("api_key") or "").strip()
    if prov and key:
        existing_keys = [k for k in get_provider_keys(prov) if k != "zero-key-open"]
        if key in existing_keys:
            self._send_json(
                {
                    "success": True,
                    "provider": prov,
                    "key_count": len(existing_keys),
                    "message": f"API key is already active in {prov.upper()} pool.",
                }
            )
        else:
            ok_key = add_provider_key(prov, key)
            updated_keys = [k for k in get_provider_keys(prov) if k != "zero-key-open"]
            if ok_key:
                self._send_json(
                    {
                        "success": True,
                        "provider": prov,
                        "key_count": len(updated_keys),
                        "message": f"API key added to {prov.upper()} pool ({len(updated_keys)} keys active).",
                    }
                )
            else:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Failed to register key for provider '{prov}'.",
                    },
                    status=400,
                )
    else:
        self._send_json(
            {"success": False, "error": "Provider and API key are required."},
            status=400,
        )


def _post_route_120(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    prov = body.get("provider", "").strip().lower()
    key = (body.get("key") or body.get("api_key") or "").strip()
    key_idx = body.get("key_index")
    if prov:
        keys_list = [k for k in get_provider_keys(prov) if k != "zero-key-open"]
        if not key and key_idx is not None and keys_list:
            try:
                idx_num = int(key_idx)
                if 0 <= idx_num < len(keys_list):
                    key = keys_list[idx_num]
                elif idx_num == -1:
                    key = keys_list[-1]
            except Exception:
                _log.debug(
                    "PAIBridgeHandler.do_POST (line 5044) suppressed exception",
                    exc_info=True,
                )
        if not key and keys_list:
            key = keys_list[-1]
        if key:
            ok_rem = remove_provider_key(prov, key)
            rem_count = len(
                [k for k in get_provider_keys(prov) if k != "zero-key-open"]
            )
            if ok_rem:
                self._send_json(
                    {
                        "success": True,
                        "provider": prov,
                        "remaining_keys": rem_count,
                    }
                )
            else:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Failed to remove specified key from provider '{prov}'.",
                    },
                    status=400,
                )
        else:
            self._send_json(
                {
                    "success": False,
                    "error": f"No active keys found for provider '{prov}' to remove.",
                },
                status=400,
            )
    else:
        self._send_json(
            {"success": False, "error": "Provider is required."}, status=400
        )


def _post_route_121(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    prov = (body.get("provider") or "").strip().lower()
    key = (body.get("key") or body.get("api_key") or "").strip() or None
    provider_url = (body.get("provider_url") or "").strip() or None
    model_name = (body.get("model_name") or "").strip() or None
    model_type = (body.get("model_type") or "chat").strip().lower()
    trust_loopback_port = body.get("trust_loopback_port") is True
    ok_test, test_msg, test_sec = test_provider_connection(
        prov,
        key,
        provider_url=provider_url,
        model_name=model_name,
        model_type=model_type,
        trust_loopback_port=trust_loopback_port,
    )
    self._send_json(
        {
            "success": ok_test,
            "message": test_msg,
            "error": test_msg if not ok_test else None,
            "latency_sec": test_sec,
            "provider": prov or "custom",
        }
    )


def _post_route_122(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    provider_url = (body.get("provider_url") or "").strip()
    key = (body.get("api_key") or body.get("key") or "").strip() or None
    prov = (body.get("provider") or "").strip().lower()
    trust_loopback_port = body.get("trust_loopback_port") is True
    disc = discover_provider_models(
        provider_url=provider_url,
        api_key=key,
        provider=prov,
        trust_loopback_port=trust_loopback_port,
    )
    status_code = 403 if disc.get("code") == "forbidden_port" else 200
    self._send_json(disc, status=status_code)


def _post_route_123(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    prompt = body.get("prompt", "").strip()
    model = body.get("model", "")
    sc_mgr = _get_active_sidecar_manager()
    local_img_tags = {m["name"].lower() for m in LOCAL_IMAGE_MODEL_CATALOG}
    has_local_sdcpp = bool(
        find_sd_cpp_binary() is not None and sc_mgr.list_installed_local_image_models()
    )
    if not is_internet_enabled():
        if has_local_sdcpp and model.lower() in local_img_tags:
            ok_img, data_url_or_err, fpath, fname = sc_mgr.generate_image_local_sdcpp(
                prompt, model_tag=model
            )
        else:
            self._send_json(
                {
                    "success": False,
                    "error": "Internet access is disabled in settings (Offline Mode active).",
                },
                status=400,
            )
            return
    elif has_local_sdcpp and model.lower() in local_img_tags:
        ok_img, data_url_or_err, fpath, fname = sc_mgr.generate_image_local_sdcpp(
            prompt, model_tag=model
        )
        if (
            not ok_img
            and "Admission blocked" in str(data_url_or_err)
            and is_internet_enabled()
        ):
            ok_fb, uri_fb, fp_fb, fn_fb = generate_image_cloud(prompt, model="")
            if ok_fb:
                ok_img, data_url_or_err, fpath, fname = (
                    ok_fb,
                    uri_fb,
                    fp_fb,
                    fn_fb,
                )
                model = f"{model} -> Cloud Fallback"
    else:
        ok_img, data_url_or_err, fpath, fname = generate_image_cloud(
            prompt, model=model
        )
    if ok_img:
        self._send_json(
            {
                "success": True,
                "is_image": True,
                "image_url": data_url_or_err,
                "image_path": fpath,
                "filename": fname,
                "prompt": prompt,
                "model": model,
            }
        )
    else:
        self._send_json({"success": False, "error": data_url_or_err}, status=500)


def _post_route_124(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_image_save_as(body)


def _post_route_170(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    max_ex = max(5, min(int(body.get("max_examples") or 200), 1000))
    extra_pairs = (
        body.get("extra_pairs") if isinstance(body.get("extra_pairs"), list) else None
    )
    self._send_json(
        finetune_studio.build_safe_sharegpt_dataset(
            extra_pairs=extra_pairs, max_examples=max_ex
        )
    )


def _post_route_171(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    max_ex = max(5, min(int(body.get("max_examples") or 400), 2000))
    extra_pairs = (
        body.get("extra_pairs") if isinstance(body.get("extra_pairs"), list) else None
    )
    self._send_json(
        finetune_studio.build_group_safe_splits(
            extra_pairs=extra_pairs, max_examples=max_ex
        )
    )


def _post_route_172(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    rid = str(body.get("recipe_id") or "gemma3-270m").strip()
    ds_path = "" if body.get("dataset_path") is None else str(body.get("dataset_path"))
    out_name = str(body.get("output_name") or "hugur-custom-lora").strip()
    steps = int(body.get("max_steps") or 60)
    lora_r = int(body.get("lora_r") or 16)
    enable_grpo = bool(body.get("enable_grpo_stage"))
    res_ft = finetune_studio.generate_finetune_artifacts(
        recipe_id=rid,
        dataset_path=ds_path,
        output_name=out_name,
        max_steps=steps,
        lora_r=lora_r,
        enable_grpo_stage=enable_grpo,
    )
    self._send_json(res_ft, status=200 if res_ft.get("success") else 400)


def _post_route_173(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    sp = str(body.get("script_path") or "").strip()
    confirmed = bool(body.get("confirm") or body.get("confirmed"))
    res_run = finetune_studio.launch_local_finetune(script_path=sp, confirmed=confirmed)
    self._send_json(
        res_run,
        status=200
        if res_run.get("success")
        else (403 if res_run.get("needs_confirmation") else 400),
    )


def _post_route_175(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    base_rows = (
        body.get("baseline_rows") if isinstance(body.get("baseline_rows"), dict) else {}
    )
    cand_rows = (
        body.get("candidate_rows")
        if isinstance(body.get("candidate_rows"), dict)
        else {}
    )
    b_lbl = str(body.get("baseline_label") or "baseline")[:64]
    c_lbl = str(body.get("candidate_label") or "candidate")[:64]
    comp = trajectory_evals.compare_eval_runs(
        base_rows, cand_rows, baseline_label=b_lbl, candidate_label=c_lbl
    )
    self._send_json({"success": True, "comparison": comp})


def _post_route_196(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    tok = str(body.get("token") or "")
    ok_tok, msg_tok = github_tools.save_github_token(tok)
    self._send_json(
        {
            "success": ok_tok,
            "message": msg_tok,
            **github_tools.get_github_token_status(),
        },
        status=200 if ok_tok else 400,
    )


def register_routes(registry: RouteRegistry) -> None:
    """Register all `cloud` routes on the central RouteRegistry."""
    registry.register("GET", "/api/audio/status", _get_route_2, namespace="cloud")
    registry.register("GET", "/api/cloud/config", _get_route_7, namespace="cloud")
    registry.register("GET", "/api/finetune/status", _get_route_29, namespace="cloud")
    registry.register("GET", "/api/github/config", _get_route_38, namespace="cloud")
    registry.register("GET", "/api/github/status", _get_route_39, namespace="cloud")
    registry.register("GET", "/api/github/ci", _get_route_40, namespace="cloud")
    registry.register("GET", "/api/github/prs", _get_route_41, namespace="cloud")
    registry.register(
        "GET", "/api/finetune/telemetry", _get_route_49, namespace="cloud"
    )
    registry.register(
        "POST", "/api/audio/transcriptions", _post_route_100, namespace="cloud"
    )
    registry.register("POST", "/api/audio/speech", _post_route_101, namespace="cloud")
    registry.register(
        "POST", "/api/cloud/save_model", _post_route_117, namespace="cloud"
    )
    registry.register(
        "POST", "/api/cloud/delete_model", _post_route_118, namespace="cloud"
    )
    registry.register("POST", "/api/cloud/add_key", _post_route_119, namespace="cloud")
    registry.register(
        "POST", "/api/cloud/remove_key", _post_route_120, namespace="cloud"
    )
    registry.register(
        "POST", "/api/cloud/test_connection", _post_route_121, namespace="cloud"
    )
    registry.register(
        "POST", "/api/cloud/discover_models", _post_route_122, namespace="cloud"
    )
    registry.register("POST", "/api/image/generate", _post_route_123, namespace="cloud")
    registry.register("POST", "/api/image/save_as", _post_route_124, namespace="cloud")
    registry.register(
        "POST", "/api/finetune/dataset", _post_route_170, namespace="cloud"
    )
    registry.register(
        "POST", "/api/finetune/build_splits", _post_route_171, namespace="cloud"
    )
    registry.register(
        "POST", "/api/finetune/generate", _post_route_172, namespace="cloud"
    )
    registry.register("POST", "/api/finetune/run", _post_route_173, namespace="cloud")
    registry.register(
        "POST", "/api/eval/replay_compare", _post_route_175, namespace="cloud"
    )
    registry.register("POST", "/api/github/token", _post_route_196, namespace="cloud")
